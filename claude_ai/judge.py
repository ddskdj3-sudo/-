"""Claude의 판단을 실제 결과와 비교한다. 언어 모델을 쓰지 않으며, 한 번 적은 평가는 바꾸지 않는다.
기준은 모두에게 같다: 정한 시간 뒤 가격이 왕복 비용(0.22%)보다 더 올랐으면 '보유'가, 아니면 '현금'이 맞은 것으로 본다."""
import json
from .schema import BAR

COST = .0022
NAMES = {"tech": "기술", "macro": "경제", "news": "뉴스", "whale": "고래", "senti": "심리", "vote": "투표 합계"}
FEW = 30


def held(d, x):
    """이 판단이 처리된 직후 Claude 계좌가 비트코인을 들고 있었는지."""
    r = d.e.s.q("SELECT side FROM trades WHERE ts<=? ORDER BY id DESC LIMIT 1", x + 1)
    return bool(r) and r[0]["side"] == "BUY"


def settle(d):
    """채점이 끝난 예측마다 평가를 한 줄 남긴다. 에이전트 의견은 그 시각 회의 기록에 있던 그대로 쓴다."""
    for r in d.db.q("SELECT o.id,o.hours,o.ret,r.cycle,e.ts x FROM outcomes o JOIN reports r ON r.id=o.id JOIN execs e ON e.id=o.id WHERE NOT EXISTS(SELECT 1 FROM evals v WHERE v.id=o.id AND v.hours=o.hours)"):
        c = r["cycle"] // BAR * BAR; m = d.h.db.one("SELECT body FROM meetings WHERE bar_ts=?", c - BAR); V = {}
        if m:
            f = json.loads(m)["final"]; V = {k: v for k, v in f["votes"].items() if k in NAMES}
            V["vote"] = 1 if f["total"] >= 2 else -1 if f["total"] <= -2 else 0
        h, up = held(d, r["x"]), r["ret"] > COST
        b = {"held": h, "ret": r["ret"], "net": r["ret"] - COST, "right": h == up, "agents": {k: {"view": v, "right": None if not v else (v > 0) == up} for k, v in V.items()}}
        d.db.db.execute("INSERT OR IGNORE INTO evals VALUES(?,?,?,?)", (r["id"], r["hours"], d.h.now(), json.dumps(b, ensure_ascii=False)))


def path(d, price=None):
    """판단과 판단 사이의 가격 변화를 이어 붙인 값. 기간이 겹치지 않아 이중으로 세지 않는다."""
    R = d.db.q("SELECT r.ts,r.price,e.ts x FROM reports r JOIN execs e ON e.id=r.id WHERE r.status='accepted' ORDER BY r.ts"); up = down = net = 1.0
    P = [(r["price"], held(d, r["x"])) for r in R] + ([(price, None)] if price else [])
    for (a, h), (b, _) in zip(P, P[1:]):
        if not h:
            net *= b / a; up *= max(b / a, 1); down *= min(b / a, 1)
    return {"steps": max(0, len(P) - 1), "missed": up - 1, "avoided": 1 - down, "net": net - 1}


def summary(d, price=None):
    o = {"path": path(d, price), "hours": {}}
    for t in (24, 72):
        E = [json.loads(r["body"]) for r in d.db.q("SELECT body FROM evals WHERE hours=? ORDER BY ts", t)]
        C = [x for x in E if not x["held"]]; miss = [x["net"] for x in C if not x["right"]]; av = [-x["ret"] for x in C if x["ret"] < 0]
        A = {}
        for k in NAMES:
            Z = [x for x in E if k in x["agents"] and x["agents"][k]["view"]]; D = [x for x in Z if (x["agents"][k]["view"] > 0) != x["held"]]
            A[k] = {"n": len(Z), "right": sum(x["agents"][k]["right"] for x in Z), "differ": len(D), "claude": sum(x["right"] for x in D), "agent": sum(x["agents"][k]["right"] for x in D)}
        o["hours"][str(t)] = {"n": len(E), "right": sum(x["right"] for x in E), "cash": len(C), "cash_right": sum(x["right"] for x in C), "avoided_n": len(av), "avoided_avg": sum(av) / len(av) if av else 0, "missed_n": len(miss), "missed_avg": sum(miss) / len(miss) if miss else 0, "agents": A}
    return o


def lines(d, price=None):
    """텔레그램과 다음 분석에 넣을 짧은 글."""
    s, p = summary(d, price), path(d, price); L = []
    if p["steps"]:
        L.append(f"현금으로 있던 구간의 비트코인 변화 {p['net']:+.1%} (놓친 상승 합계 {p['missed']:.1%}, 피한 하락 합계 {p['avoided']:.1%})")
    for t, v in s["hours"].items():
        if v["n"]:
            L.append(f"{t}시간 뒤 평가 {v['n']}건 중 {v['right']}건 맞음. 현금 판단 {v['cash']}건: 하락을 피함 {v['avoided_n']}건(평균 {v['avoided_avg']:.1%}), 비용을 넘는 상승을 놓침 {v['missed_n']}건(평균 {v['missed_avg']:.1%})")
            D = [f"{NAMES[k]} {a['claude']}:{a['agent']}" for k, a in v["agents"].items() if a["differ"]]
            if D:
                L.append(f"{t}시간, 의견이 달랐을 때 Claude:에이전트 적중 " + ", ".join(D))
    if L:
        L.append(f"{FEW}건 전에는 우열을 말할 수 없고, 4시간 간격 판단은 기간이 겹쳐 실제 표본은 더 적음")
    return L
