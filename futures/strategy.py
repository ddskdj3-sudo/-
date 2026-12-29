"""롱·숏 규칙. want(F, i, pos, p) → (LONG|SHORT|EXIT|HOLD|WAIT, 근거). i봉까지의 자료만 쓴다."""
from trader import strategy as S
from nexus import tech
from nexus.multi import LABEL, tally

usd = lambda x: f"{x:,.0f} USDT"
WARMUP = S.WARMUP


def trail(F, i, pos, p):
    a = p["atr_k"] * F.get("atr", 14)[i]
    t = pos["best"] - pos["dir"] * a
    return ("추적 손절", (F.c[i] - t) * pos["dir"] < 0, f"종가 {usd(F.c[i])} / 추적선 {usd(t)}")


def breakout(F, i, pos, p):
    c, s, n = F.c[i], F.get("sma", p["slow"])[i], p["look"]
    if pos:
        x = F.get("ll" if pos["dir"] > 0 else "hh", n // 2)[i]
        R = [trail(F, i, pos, p), ("반대 돌파", (c - x) * pos["dir"] < 0, f"직전 {n // 2}봉 {'저점' if pos['dir'] > 0 else '고점'} {usd(x)}")]
        return ("EXIT" if any(r[1] for r in R) else "HOLD"), R
    hi, lo = F.get("hh", n)[i], F.get("ll", n)[i]
    up = c > s
    R = [("장기 추세", True, f"SMA{p['slow']} {usd(s)}보다 {'위 → 롱만' if up else '아래 → 숏만'} 검토"),
         ("상단 돌파" if up else "하단 이탈", c > hi if up else c < lo, f"종가 {usd(c)} / 직전 {n}봉 {'고점 ' + usd(hi) if up else '저점 ' + usd(lo)}")]
    return (("LONG" if up else "SHORT") if R[1][1] else "WAIT"), R


def votes(F, i, pos, p, v):
    """멀티 에이전트: 현물 B와 같은 투표를 양방향으로 쓴다."""
    t = tally(v, p["weights"])
    vt = lambda k: "자료 없음" if v.get(k) is None else f"{v[k] * p['weights'][k]:+d}점"
    det = f"합계 {t:+d}점. " + ", ".join(f"{LABEL[k].split()[0]} {vt(k)}" for k in p["weights"])
    if pos:
        d = pos["dir"]
        R = [trail(F, i, pos, p), ("기술 분석 반전", v.get("tech") == -d, vt("tech")), ("투표 악화", t * d <= p["leave"], det)]
        return ("EXIT" if any(r[1] for r in R) else "HOLD"), R
    d = v.get("tech") or 0
    R = [("기술 분석 방향", d != 0, {1: "긍정 → 롱 검토", -1: "부정 → 숏 검토", 0: "중립"}[d]), ("투표 합계", d != 0 and t * d >= p["enter"], det + f" (기준 {p['enter']}점)")]
    return (("LONG" if d > 0 else "SHORT") if all(r[1] for r in R) else "WAIT"), R


def want(F, i, pos, p, v=None):
    if i < WARMUP - 1:
        return "WAIT", [("데이터 부족", False, f"완성봉 {i + 1}/{WARMUP}개")]
    return breakout(F, i, pos, p) if p["family"] == "breakout" else votes(F, i, pos, p, v if v is not None else {"tech": tech.vote(F, i)})
