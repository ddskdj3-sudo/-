"""에이전트 기억과 거래 복기. 한 번 적은 기록은 고치거나 지우지 못한다(DB 트리거)."""
import json, statistics as st
from trader import config as C, strategy as S
from . import families as FM

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory(id INTEGER PRIMARY KEY, bar_ts INTEGER, agent TEXT, ts REAL, view INTEGER, regime TEXT, price REAL, body TEXT, UNIQUE(bar_ts, agent));
CREATE TABLE IF NOT EXISTS outcomes(mem_id INTEGER, hours INTEGER, ts REAL, price REAL, ret REAL, hit INTEGER, PRIMARY KEY(mem_id, hours));
CREATE TABLE IF NOT EXISTS lessons(id INTEGER PRIMARY KEY, ts REAL, agent TEXT, kind TEXT, text TEXT, ref TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS reviews(key TEXT PRIMARY KEY, ts REAL, acct TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS followups(key TEXT PRIMARY KEY, ts REAL, body TEXT);
CREATE TABLE IF NOT EXISTS outbox(k TEXT PRIMARY KEY, first_ts REAL, tries INTEGER, last_ts REAL, sent_ts REAL);
"""
KEEP = ("memory", "outcomes", "lessons", "reviews", "followups")
HOURS = (24, 72, 168)
VOTERS = ("tech", "macro", "news", "whale", "senti")


def setup(db):
    db.db.executescript(SCHEMA)
    for t in KEEP:
        for op in ("UPDATE", "DELETE"):
            db.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{t} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append-only'); END")


def lesson(db, ts, agent, kind, text, ref):
    db.db.execute("INSERT OR IGNORE INTO lessons(ts,agent,kind,text,ref) VALUES(?,?,?,?,?)", (ts, agent, kind, text, ref))


def remember(db, F):
    """회의마다 에이전트별 관측을 남긴다. 이전에 열린 회의도 당시 내용 그대로 옮긴다."""
    ix = {t: i for i, t in enumerate(F.t)}
    for r in db.q("SELECT bar_ts,ts,body FROM meetings WHERE bar_ts NOT IN (SELECT bar_ts FROM memory) ORDER BY bar_ts"):
        m, i = json.loads(r["body"]), ix.get(r["bar_ts"])
        g = FM.regime(F, i) if i is not None else None
        for a in m["reports"]:
            v = m["final"]["votes"].get(a["id"]) if a["id"] in VOTERS else a["view"]
            db.db.execute("INSERT OR IGNORE INTO memory(bar_ts,agent,ts,view,regime,price,body) VALUES(?,?,?,?,?,?,?)", (r["bar_ts"], a["id"], r["ts"], v, g[0] if g else None, m["price"],
                          json.dumps({"summary": a["summary"], "evidence": a["evidence"][:4], "status": a["status"], "action": m["final"]["action"] if a["id"] == "ceo" else None}, ensure_ascii=False)))


def settle(db, candles, now):
    """예측 기간이 지난 관측의 실제 결과를 4시간봉 종가로 채점한다."""
    px = {t + C.BAR: c for t, c in candles}     # 봉이 끝난 시각 → 종가
    for h in HOURS:
        for r in db.q("SELECT * FROM memory WHERE agent IN ('tech','macro','news','whale','senti','ceo','risk') AND bar_ts+?+?*3600<=? AND id NOT IN (SELECT mem_id FROM outcomes WHERE hours=?)", C.BAR, h, now, h):
            t = r["bar_ts"] + C.BAR + h * 3600
            if t not in px:
                continue
            ret = px[t] / r["price"] - 1
            hit = None if r["view"] in (None, 0) else int((ret > 0) == (r["view"] > 0))
            db.db.execute("INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?,?,?)", (r["id"], h, t, px[t], ret, hit))


def live_score(db, agent, hours=72):
    """실시간 성적. 4시간마다 같은 의견이 반복되므로 '의견이 바뀐 횟수'를 독립 표본으로 센다."""
    R = db.q("SELECT m.view,m.regime,o.ret,o.hit FROM memory m JOIN outcomes o ON o.mem_id=m.id WHERE m.agent=? AND o.hours=? ORDER BY m.bar_ts", agent, hours)
    d = [r for r in R if r["hit"] is not None]
    ep = sum(1 for a, b in zip([None] + [r["view"] for r in R], R) if b["view"] in (1, -1) and b["view"] != a)
    up, dn = [r for r in d if r["view"] == 1], [r for r in d if r["view"] == -1]
    n = db.one("SELECT COUNT(*) FROM memory WHERE agent=?", agent)
    return {"seen": n, "scored": len(R), "directional": len(d), "episodes": ep, "hit": sum(r["hit"] for r in d) / len(d) if d else None, "false_pos": sum(not r["hit"] for r in up), "false_neg": sum(not r["hit"] for r in dn), "up": len(up), "dn": len(dn), "enough": ep >= 30}


def recall(db, agent, view, regime):
    """지금과 같은 의견·국면이었던 과거 관측의 3일 뒤 결과."""
    R = db.q("SELECT o.ret FROM memory m JOIN outcomes o ON o.mem_id=m.id WHERE m.agent=? AND m.view IS ? AND m.regime IS ? AND o.hours=72", agent, view, regime)
    return (len(R), st.fmean(r["ret"] for r in R)) if R else (0, None)


# ── 거래 복기 ─────────────────────────────────────
def review(k, name, e, sell, votes=None, expect=None):
    """완료된 거래 1건. 당시에 알 수 있었던 정보로 과정을, 실제 가격으로 결과를 따로 평가한다."""
    s = e.s
    buy = s.q("SELECT * FROM trades WHERE side='BUY' AND id<? ORDER BY id DESC LIMIT 1", sell["id"])[0]
    cost, net = -buy["d_cent"] / 100, sell["d_cent"] / 100
    pnl, qty = net - cost, buy["sat"] / 1e8
    px = [r["price"] for r in s.q("SELECT price FROM equity WHERE ts>=? AND ts<=?", buy["ts"], sell["ts"])] + [buy["price"], sell["price"]]
    full = s.q("SELECT * FROM candles WHERE ts>=? AND ts+?<=? ORDER BY ts", buy["ts"], C.BAR, sell["ts"])   # 온전히 보유한 봉만
    hi, lo = max(px + [r["h"] for r in full]), min(px + [r["l"] for r in full])
    db = s.q("SELECT * FROM decisions WHERE ts=? AND action='BUY'", buy["ts"])
    wait = (buy["ts"] - db[0]["bar_ts"] - C.BAR) / 60 if db else None
    ds = s.q("SELECT * FROM decisions WHERE ts=? AND action='SELL'", sell["ts"])
    wait2 = (sell["ts"] - ds[0]["bar_ts"] - C.BAR) / 60 if ds else None
    br, sr = json.loads(buy["reasons"]), json.loads(sell["reasons"])
    s1, s2 = buy["price"] / buy["ref_price"] - 1, 1 - sell["price"] / sell["ref_price"]
    bars = [tuple(r) for r in s.q("SELECT ts,o,h,l,c,v FROM candles WHERE ts+?<=? ORDER BY ts", C.BAR, buy["ts"])]
    F = S.Features(bars); g = FM.regime(F, len(F) - 1) if len(bars) > 725 else None
    issue = []
    if wait is not None and wait > 60: issue.append(f"봉 완성 후 {wait:.0f}분 뒤에 매수")
    if wait2 is not None and wait2 > 60: issue.append(f"매도 신호 후 {wait2:.0f}분 뒤에 매도")
    if max(s1, s2) > .001: issue.append(f"체결 비용이 큼(편도 최대 {max(s1, s2):.3%})")
    if not all(x[1] for x in br): issue.append("충족하지 않은 매수 조건이 있음")
    ok = not issue
    win = pnl > 0
    quad = {(1, 1): "좋은 과정, 좋은 결과", (1, 0): "좋은 과정, 나쁜 결과. 규칙대로 했고 손실은 감수한 위험 안의 비용", (0, 1): "아쉬운 과정, 좋은 결과. 운이 도왔을 수 있어 성공으로 배우지 않음", (0, 0): "아쉬운 과정, 나쁜 결과. 고칠 점이 있음"}[(int(ok), int(win))]
    mfe, mae, ret = hi / buy["price"] - 1, lo / buy["price"] - 1, pnl / cost
    imp = []
    if mfe > .03 and ret < mfe * .3: imp.append("최대 평가이익의 70% 이상을 돌려줬습니다. 추적 손절 폭을 좁히는 가설을 과거 자료로 시험할 만합니다.")
    if any(x[0] == "비상 손절" and x[1] for x in sr): imp.append("비상 손절로 끝났습니다. 확인 간격 때문에 기준보다 더 내려간 폭을 점검해야 합니다.")
    if (sell["ts"] - buy["ts"]) < 86400 and not win: imp.append("하루 안에 손절했습니다. 돌파 실패가 반복되는지 지켜봅니다.")
    if issue: imp.append("실행 지연과 체결 비용을 줄이는 것이 전략 변경보다 먼저입니다.")
    h = [f"{x[0]}: {x[2]}" for x in br if x[1] and x[0] != "주문 비중"]
    return {"key": f"{k}:{sell['id']}", "acct": k, "name": name, "version": sell["version"], "buy_ts": buy["ts"], "sell_ts": sell["ts"], "hours": (sell["ts"] - buy["ts"]) / 3600, "buy": buy["price"], "sell": sell["price"], "qty": qty, "cost": cost, "net": net, "pnl": pnl, "ret": ret,
            "fees": (buy["fee_cent"] + sell["fee_cent"]) / 100, "slip": [s1, s2], "mfe": mfe, "mae": mae, "mfe_krw": (hi - buy["price"]) * qty, "mae_krw": (lo - buy["price"]) * qty, "entry_delay": wait, "exit_delay": wait2,
            "hypothesis": h, "expect": expect, "exit_why": [f"{x[0]}: {x[2]}" for x in sr if x[1]], "regime": g[0] if g else None, "regime_note": g[1] if g else None, "votes": votes, "sound": ok, "issues": issue, "verdict": quad, "improve": imp or ["한 건만으로 바꿀 이유가 없습니다."],
            "limits": "최대 평가손익은 온전히 보유한 4시간봉의 고가·저가와 실행 시점 가격으로 계산했습니다. 진입·청산 봉 일부는 빠질 수 있습니다."}


def run_reviews(db, accts, F, now, expect):
    """새로 끝난 거래를 복기하고, 매도 하루 뒤 가격으로 청산 시점을 다시 본다."""
    new = []
    for k, n, e in accts:
        for r in e.s.q("SELECT * FROM trades WHERE side='SELL' ORDER BY id"):
            key = f"{k}:{r['id']}"
            if not db.one("SELECT 1 FROM reviews WHERE key=?", key):
                b = e.s.one("SELECT ts FROM trades WHERE side='BUY' AND id<? ORDER BY id DESC LIMIT 1", r["id"])
                m = db.q("SELECT body FROM meetings WHERE ts<=? AND ts>=? ORDER BY ts DESC LIMIT 1", b + 900, b - 18000)
                v = review(k, n, e, r, json.loads(m[0]["body"])["final"]["votes"] if m else None, expect.get(k))
                db.db.execute("INSERT INTO reviews VALUES(?,?,?,?)", (key, now, k, json.dumps(v, ensure_ascii=False)))
                lesson(db, now, "perf", "복기", f"{n} {v['ret']:+.2%}: {v['verdict']}", "review:" + key)
                new.append(v)
    px = {t + C.BAR: c for t, c in zip(F.t, F.c)}
    for r in db.q("SELECT key,body FROM reviews WHERE key NOT IN (SELECT key FROM followups)"):
        v = json.loads(r["body"]); t = (int(v["sell_ts"] // C.BAR) + 7) * C.BAR
        if t in px:
            x = px[t] / v["sell"] - 1
            db.db.execute("INSERT INTO followups VALUES(?,?,?)", (r["key"], now, json.dumps({"ret": x, "text": f"매도 약 하루 뒤 가격은 {x:+.2%}. " + ("더 들고 있었다면 유리했지만 당시에는 알 수 없었습니다." if x > .01 else "매도 뒤 더 내려 손실을 피했습니다." if x < -.01 else "큰 차이가 없었습니다.")}, ensure_ascii=False)))
    return new
