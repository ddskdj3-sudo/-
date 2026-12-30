"""가벼운 상시 감시. 엔진이 실행될 때마다(약 15분) 저장된 시세·뉴스·지표만으로 판정하며 언어 모델을 쓰지 않는다.
실시간이 아니다. 실제 간격은 interval()이 실행 기록에서 계산한다."""
import re, statistics, time
from .agents import important

H = 3600
COOL = {"high": 6 * H, "info": 12 * H}


def add(db, now, kind, level, text, price, k):
    """같은 종류는 쉬는 시간 안에 한 번만. 새로 기록했으면 True."""
    last = db.one("SELECT MAX(ts) FROM watch WHERE kind=? AND level=?", kind, level)
    if last and now - last < COOL[level]:
        return False
    return db.db.execute("INSERT OR IGNORE INTO watch(ts,kind,level,text,price,k) VALUES(?,?,?,?,?,?)", (now, kind, level, text, price, k)).rowcount > 0


def scan(h):
    db, s, now = h.db, h.bench.s, h.now()
    q = s.q("SELECT ts,price FROM equity ORDER BY ts DESC LIMIT 1")
    if not q or now - q[0]["ts"] > 1800:
        return
    px, slot = q[0]["price"], int(now // 900)
    for hrs, lim, lo, hi in ((1, .03, .6, 1.5), (4, .05, 3.5, 4.8), (24, .08, 22, 26)):
        r = s.q("SELECT ts,price FROM equity WHERE ts BETWEEN ? AND ? ORDER BY ABS(ts-?) LIMIT 1", now - hi * H, now - lo * H, now - hrs * H)
        if r:
            m = px / r[0]["price"] - 1
            if abs(m) >= lim:
                add(db, now, f"가격 {hrs}시간 {'급등' if m > 0 else '급락'}", "high", f"약 {(now - r[0]['ts']) / H:.1f}시간 동안 가격이 {m:+.1%} 움직였습니다({px:,.0f}원).", px, f"px{hrs}:{slot}")
    F = h._features()
    if F:
        i, c = len(F) - 1, F.c[-1]
        if now - F.t[i] < 8 * H:
            atr, vm = F.get("atr", 14)[i - 1], F.get("volma", 30)[i - 1]
            if atr and (F.h[i] - F.l[i]) > 3 * atr:
                add(db, now, "비정상 변동성", "high", f"최근 4시간봉의 고저 폭이 평소의 {(F.h[i] - F.l[i]) / atr:.1f}배입니다.", px, f"vol:{F.t[i]}")
            if vm and F.v[i] > 3 * vm:
                add(db, now, "거래량 급증", "info", f"최근 4시간 거래량이 평소의 {F.v[i] / vm:.1f}배입니다.", px, f"volume:{F.t[i]}")
            hh, ll = F.get("hh", 30)[i], F.get("ll", 30)[i]
            if c > hh or c < ll:
                add(db, now, "저항 돌파" if c > hh else "지지 이탈", "info", f"4시간 종가 {c:,.0f}원이 최근 5일 {'고점 ' + format(hh, ',.0f') if c > hh else '저점 ' + format(ll, ',.0f')}원을 {'넘었' if c > hh else '밑돌았'}습니다.", px, f"sr:{F.t[i]}")
    for r in important(db.q("SELECT * FROM news WHERE ts>? ORDER BY ts DESC", now - 3 * H)):
        big = "거래소 사고" in r["cats"].split("|") and r["also"]
        add(db, now, "거래소 사고" if big else "주요 뉴스", "high" if big else "info", f"{r['source']}{' 외 여러 매체' if r['also'] else ''}: {r['title'][:120]}", px, "news:" + r["id"])
    # 경제 지표가 새로 발표되거나 에이전트 의견이 뒤집힌 때
    R, old = h.reports(), db.get("watch_state") or {}
    new = {"view:" + k: R[k]["view"] for k in ("macro", "whale", "senti") if k in R and R[k]["status"] == "ok"}
    if "macro" in R:
        new.update({"m:" + e[0]: f"{e[1]} {e[2]}" for e in R["macro"]["evidence"] if e[0] in ("미국 소비자물가", "미국 실업률", "미국 비농업 고용", "미국 기준금리(실효)")})
    for k, v in new.items():
        if k in old and old[k] != v:
            if k.startswith("m:") and re.sub(r"\d{4}-\d\d-\d\d", "", str(old[k])) != re.sub(r"\d{4}-\d\d-\d\d", "", str(v)):
                add(db, now, k[2:], "info", f"{k[2:]} 새 값: {v}", px, f"{k}:{v}")
            elif k.startswith("view:") and None not in (v, old[k]):
                add(db, now, R[k[5:]]["name"] + " 의견", "info", f"{R[k[5:]]['name']} 의견이 {R[k[5:]]['view_label']}(으)로 바뀌었습니다.", px, f"{k}:{slot}")
    db.set("watch_state", {**old, **new})


def interval(h):
    """최근 24시간의 실제 감시 간격(분)과 자료별 지연."""
    now = h.now(); T = [r[0] for r in h.db.q("SELECT ts FROM runs WHERE ts>? ORDER BY ts", now - 86400)]
    g = [(b - a) / 60 for a, b in zip(T, T[1:])]
    R = h.reports()
    return {"runs": len(T), "median": round(statistics.median(g), 1) if g else None, "max": round(max(g), 1) if g else None, "last": T[-1] if T else None,
            "sources": [{"name": n, "every": e, "age": round((now - R[k]["ts"]) / 60) if k in R else None} for k, n, e in (("news", "뉴스 RSS", "30분"), ("whale", "거래소 유출입·대량 거래", "2시간"), ("macro", "경제 지표", "4시간"), ("senti", "심리 지수", "4시간"))],
            "events": [dict(r) for r in h.db.q("SELECT ts,kind,level,text FROM watch ORDER BY ts DESC LIMIT 30")]}
