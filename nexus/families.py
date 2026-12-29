"""추가 전략군. 모두 i봉까지의 자료만 사용한다. 실시간 계좌와 연구가 같은 함수를 쓴다."""
import math
from trader import indicators as I, strategy as S
from . import tech
won = S.won


def buy(F, i, p, R):
    if not all(x[1] for x in R):
        return "WAIT", 0.0, R
    f, vol = S.size(F, i, p)
    return "BUY", f, R + [("주문 비중", True, f"연환산 변동성 {vol:.0%} → 자산의 {f:.0%} 투입")]


def out(R):
    return ("SELL" if any(x[1] for x in R) else "HOLD"), 0.0, R


def trail(F, i, pos, p):
    t = pos["peak"] - p["atr_k"] * F.get("atr", 14)[i]
    return ("추적 손절", F.c[i] < t, f"종가 {won(F.c[i])} / 추적 손절선 {won(t)}")


def f_tech(F, i, pos, p):
    v, n = tech.vote(F, i), sum(x[1] for x in tech.checks(F, i))
    if pos:
        return out([trail(F, i, pos, p), ("기술 점검 악화", v == -1, f"5개 중 {n}개 충족 (1개 이하면 매도)")])
    return buy(F, i, p, [("기술 점검", v == 1, f"5개 중 {n}개 충족 (4개 이상이면 매수)")])


def f_hold(F, i, pos, p):
    return ("HOLD", 0.0, [("계속 보유", False, "단순 보유 기준 계좌라 팔지 않습니다")]) if pos else ("BUY", 1.0, [("시작 매수", True, "비교 기준이라 전액 매수합니다")])


def f_riskalloc(F, i, pos, p):
    c, m = F.c[i], F.get("sma", p["slow"])[i]
    if pos:
        return out([("장기 평균 이탈", c < m * (1 - p["band"]), f"종가 {won(c)} / SMA{p['slow']} {won(m)}")])
    return buy(F, i, p, [("장기 평균 위", c > m * (1 + p["band"]), f"종가 {won(c)} / SMA{p['slow']} {won(m)}")])


def f_volbreak(F, i, pos, p):
    """하루 변동폭 돌파: 당일 시가 + 전일 폭×k 를 넘으면 매수, 하루 끝에 매도."""
    d = F.t[i] // 86400
    if "_days" not in F._m:
        D = {}
        for j, t in enumerate(F.t):
            x = D.setdefault(t // 86400, [F.o[j], F.h[j], F.l[j]]); x[1] = max(x[1], F.h[j]); x[2] = min(x[2], F.l[j])
        F._m["_days"] = D
    D = F._m["_days"]
    if pos:
        return out([("하루 종료", F.t[i] % 86400 == 72000, "매일 한국시간 09시에 정리"), trail(F, i, pos, p)])
    y = D.get(d - 1)
    if not y or F.t[i] % 86400 == 72000:
        return "WAIT", 0.0, [("진입 시간", False, "하루 마지막 봉에는 사지 않음")]
    x, s = D[d][0] + p["k"] * (y[1] - y[2]), F.get("sma", p["slow"])[i]
    return buy(F, i, p, [("변동폭 돌파", F.c[i] > x, f"종가 {won(F.c[i])} / 기준 {won(x)}"), ("장기 추세", F.c[i] > s, f"SMA{p['slow']} {won(s)}")])


def f_squeeze(F, i, pos, p):
    m, sd = F.get("sma", 20), F.get("std", 20)
    if pos:
        return out([trail(F, i, pos, p), ("중심선 이탈", F.c[i] < m[i], f"20봉 평균 {won(m[i])}")])
    w = [sd[j] / m[j] for j in range(i - 119, i + 1)]
    q = sorted(w)[int(p["q"] * 119)]
    return buy(F, i, p, [("변동성 수축", min(w[-7:-1]) <= q, f"최근 밴드 폭 {min(w[-7:-1]):.2%} (120봉 하위 {p['q']:.0%} 기준 {q:.2%})"), ("상단 돌파", F.c[i] > m[i] + 2 * sd[i], f"상단 {won(m[i] + 2 * sd[i])}")])


def er(F, i, n):
    """추세 효율: 1에 가까우면 한 방향, 0에 가까우면 횡보."""
    if ("_abs",) not in F._m:
        s, A = 0.0, [0.0]
        for j in range(1, len(F.c)):
            s += abs(F.c[j] - F.c[j - 1]); A.append(s)
        F._m[("_abs",)] = A
    A = F._m[("_abs",)]
    return abs(F.c[i] - F.c[i - n]) / ((A[i] - A[i - n]) or 1)


def f_regime(F, i, pos, p):
    e = er(F, i, 60)
    q = {"family": "breakout", "look": 30, "slow": 200, "volx": 1.0, **{k: p[k] for k in ("atr_k", "target_vol", "hard_stop")}} if e > p["er"] else \
        {"family": "reversion", "rsi": 30, "slow": 200, **{k: p[k] for k in ("atr_k", "target_vol", "hard_stop")}}
    if pos:
        return out([trail(F, i, pos, p), ("지지선 이탈", F.c[i] < F.get("ll", 15)[i], f"직전 15봉 저점 {won(F.get('ll', 15)[i])}")])
    a, f, R = S.decide(F, i, None, q)
    return a, f, [("시장 상태", True, f"추세 효율 {e:.2f} → {'돌파' if e > p['er'] else '반등'} 규칙")] + R


def f_senti(F, i, pos, p):
    x = F.ext["fng"][i]
    if x is None:
        return ("HOLD" if pos else "WAIT"), 0.0, [("심리 자료", False, "자료 없음")]
    if pos:
        return out([trail(F, i, pos, p), ("탐욕 구간", x >= p["hi"], f"지수 {x:.0f}")])
    return buy(F, i, p, [("공포 구간", x <= p["lo"], f"지수 {x:.0f}"), ("단기 회복", F.c[i] > F.get("ema", 20)[i], "EMA20 위")])


# ── 적응형: 후보들의 가상 성적을 보고 하나를 따라간다 ──────────────
def prepare(F, p, a):
    """후보마다 a봉부터 가상으로 돌린 보유 상태와 누적 수익(앞에서부터만 계산)."""
    key = ("_adapt", a, tuple(e["id"] for e in p["experts"]))
    if key not in F._m:
        import os, sys
        from trader import config as C
        sys.path.insert(0, os.path.join(C.ROOT, "research"))
        import backtest as B
        out = {}
        for e in p["experts"]:
            m = B.run(F, e, a, len(F), detail=True, decide=decide)
            r = [0.0] + [y / x - 1 for x, y in zip(m["eq"], m["eq"][1:])]
            s1, s2 = [0.0], [0.0]
            for x in r:
                s1.append(s1[-1] + x); s2.append(s2[-1] + x * x)
            out[e["id"]] = (m["want"], s1, s2, e)
        F._m[key] = out
    return F._m[key]


def score(X, k, n):
    """k번째(포함)까지 최근 n봉의 연환산 샤프. 자료가 모자라면 None."""
    _, s1, s2, _ = X
    if k + 1 < n:
        return None
    m, v = (s1[k + 1] - s1[k + 1 - n]) / n, (s2[k + 1] - s2[k + 1 - n]) / n
    sd = math.sqrt(max(v - m * m, 0))
    return m / sd * math.sqrt(2190) if sd > 1e-9 else 0.0


def best(E, k, n):
    r = [(score(x, k, n), i) for i, x in E.items()]
    r = [x for x in r if x[0] is not None and x[0] > 0]
    return max(r) if r else None


def f_adaptive(F, i, pos, p, a=S.WARMUP - 1):
    E, n = prepare(F, p, a), p["window"]
    k = i - a
    if k + 1 < n:
        return "WAIT", 0.0, [("학습 자료", False, f"{k + 1}/{n}봉")]
    if pos:
        if "_ix" not in F._m:
            F._m["_ix"] = {t: j for j, t in enumerate(F.t)}
        j = F._m["_ix"].get(int(pos["ts"] // 14400) * 14400, i + 1) - 1 - a   # 매수 판단을 내린 봉
        b = best(E, max(j, 0), n)
        if not b:
            return out([("선택 근거 없음", True, "매수 당시의 후보를 확인할 수 없어 정리")])
        x = E[b[1]]; sc = score(x, k, n)
        return out([("따르던 후보의 매도", not x[0][k], x[3]["name"]), ("따르던 후보의 부진", sc <= 0, f"{x[3]['name']} 최근 90일 샤프 {sc:+.2f}")])
    b = best(E, k, n)
    if not b:
        return "WAIT", 0.0, [("성적이 좋은 후보", False, "최근 90일 성적이 0보다 큰 후보가 없음")]
    x = E[b[1]]
    return buy(F, i, p, [("성적이 좋은 후보", True, f"{x[3]['name']}, 최근 90일 샤프 {b[0]:+.2f}"), ("후보의 보유 상태", x[0][k], "후보가 보유 중" if x[0][k] else "후보도 현금 대기 중")])


NEW = {"tech": f_tech, "hold": f_hold, "riskalloc": f_riskalloc, "volbreak": f_volbreak, "squeeze": f_squeeze, "regime": f_regime, "senti": f_senti, "adaptive": f_adaptive}


def decide(F, i, pos, p):
    f = NEW.get(p["family"])
    if not f:
        return S.decide(F, i, pos, p)
    if i < S.WARMUP - 1:
        return "WAIT", 0.0, [("데이터 부족", False, f"완성봉 {i + 1}/{S.WARMUP}개")]
    return f(F, i, pos, p)


# ── 시장 국면 ─────────────────────────────────────
def regime(F, i):
    """완성된 일봉만으로 정한 고정 규칙. (이름, 설명, 고변동 여부)"""
    from bisect import bisect_right
    ix, dc, _, _ = tech.daily(F)
    k = bisect_right(ix, i) - 1
    if k < 120:
        return None
    if "_d120" not in F._m:
        F._m["_d120"] = I.sma(dc, 120)
    c, m = dc[k], F._m["_d120"][k]
    r7, r30 = c / dc[k - 7] - 1, c / dc[k - 30] - 1
    r = [math.log(dc[j] / dc[j - 1]) for j in range(k - 19, k + 1)]
    mu = sum(r) / 20; vol = math.sqrt(sum((x - mu) ** 2 for x in r) / 20 * 365)
    n = "급락" if r7 <= -.20 else "강세" if c > m and r30 > .05 else "약세" if c < m and r30 < -.05 else "횡보"
    return n, f"120일 평균 대비 {c / m - 1:+.1%}, 30일 {r30:+.1%}, 7일 {r7:+.1%}, 변동성 {vol:.0%}", vol > .8
