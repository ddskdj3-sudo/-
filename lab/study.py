"""연구 계산. 모든 함수는 시간 순서를 지키며, 무작위 계산은 씨앗을 고정해 다시 돌려도 같은 결과가 나온다."""
import bisect, csv, itertools, math, os, random, statistics as st, time
from calendar import timegm
from multiprocessing import Pool
import sys
sys.path[:0] = [os.path.join(os.path.dirname(__file__), "..", "research")]
import backtest as B
from nexus import families as FM, multi, tech
from trader import strategy as S
from . import collect, hypotheses as HY

BAR, YEAR = 14400, 2190
ND = st.NormalDist()
day = lambda s: timegm(time.strptime(s, "%Y-%m-%d"))
ds = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))


def table(d, name):
    p = os.path.join(d, name)
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return [r for r in csv.reader(f)][1:]


def lagged(rows, lag_days, T):
    """(날짜, 값) 자료를 '공개된 뒤에만' 보이도록 늦춰 각 봉이 끝난 시각에 맞춘다."""
    t = [day(r[0]) + lag_days * 86400 for r in rows]
    out = []
    for x in T:
        k = bisect.bisect_right(t, x + BAR) - 1
        out.append(rows[k][1] if k >= 0 else None)
    return out


def features(d):
    b = [r for r in collect.load(d, 240)]
    F = S.Features(b)
    fg = [(r[0], float(r[1])) for r in table(d, "fear_greed.csv")]
    F.ext = {"fng": lagged(fg, 1, F.t)}     # 그날 지수는 다음 날부터 사용
    return F


# ── 통계 ─────────────────────────────────────────
def rets(eq):
    return [0.0] + [b / a - 1 for a, b in zip(eq, eq[1:])]


def sharpe(r):
    if len(r) < 2:
        return 0.0
    s = st.pstdev(r)
    return st.fmean(r) / s * math.sqrt(YEAR) if s > 1e-12 else 0.0


def curve(r):
    e, pk, dd = 1.0, 1.0, 0.0
    for x in r:
        e *= 1 + x; pk = max(pk, e); dd = max(dd, 1 - e / pk)
    return e - 1, dd


def deflated(r, trials, var):
    """여러 번 시험해서 우연히 좋아 보일 확률을 반영한 샤프(Deflated Sharpe Ratio)."""
    n, sd = len(r), st.pstdev(r)
    if sd < 1e-12 or trials < 2:
        return 0.0
    m = st.fmean(r); sr = m / sd
    sk = sum(((x - m) / sd) ** 3 for x in r) / n; ku = sum(((x - m) / sd) ** 4 for x in r) / n
    g = .5772156649
    s0 = math.sqrt(var) * ((1 - g) * ND.inv_cdf(1 - 1 / trials) + g * ND.inv_cdf(1 - 1 / (trials * math.e)))
    return ND.cdf((sr - s0) * math.sqrt(n - 1) / math.sqrt(max(1e-9, 1 - sk * sr + (ku - 1) / 4 * sr * sr)))


def bootstrap(r, n=180, reps=2000, block=30, seed=7):
    """5일 단위 덩어리를 무작위로 이어 붙인 30일 수익 분포(몬테카를로)."""
    R, out = random.Random(seed), []
    if len(r) < 10 * block:
        return None
    for _ in range(reps):
        e = 1.0
        for _ in range(n // block):
            k = R.randrange(len(r) - block)
            for x in r[k:k + block]:
                e *= 1 + x
        out.append(e - 1)
    out.sort()
    q = lambda f: round(out[int(f * (len(out) - 1))], 4)
    return {"p5": q(.05), "p50": q(.5), "p95": q(.95), "loss": round(sum(x < 0 for x in out) / reps, 3), "double": round(sum(x >= 1 for x in out) / reps, 4), "reps": reps}


def month_dist(F, r, a):
    m = {}
    for i, x in enumerate(r):
        k = ds(F.t[a + i] + 32400)[:7]; m[k] = m.get(k, 1.0) * (1 + x)
    v = sorted((x - 1, k) for k, x in m.items())
    return {"n": len(v), "best": [v[-1][1], round(v[-1][0], 4)], "worst": [v[0][1], round(v[0][0], 4)], "median": round(st.median(x for x, _ in v), 4), "double": sum(x >= 1 for x, _ in v), "pos": round(sum(x > 0 for x, _ in v) / len(v), 3)}


# ── 병렬 실행 ─────────────────────────────────────
_F = None


def _init(d):
    global _F
    _F = features(d)


def _one(job):
    p, a, cost, fill = job
    m = B.run(_F, p, a, len(_F), fee=B.FEE * cost, slip=B.SLIP * cost, detail=True, decide=FM.decide, fill=fill)
    return m["eq"], [(t[0], t[1], t[2], t[3]) for t in m["list"]], m["exposure"]


def pool_run(d, jobs):
    with Pool(min(4, os.cpu_count() or 1), _init, (d,)) as P:
        return P.map(_one, jobs, chunksize=1)


# ── 전진 분석(walk-forward) ──────────────────────────
def folds(F):
    """2020-01부터 6개월씩. 각 구간의 설정은 그 이전 자료만 보고 고른다."""
    e, y, h = [], 2020, 0
    while True:
        s = timegm((y, 1 if h == 0 else 7, 1, 0, 0, 0)); h += 1
        if h == 2: y, h = y + 1, 0
        n = timegm((y, 1 if h == 0 else 7, 1, 0, 0, 0))
        a, b = bisect.bisect_left(F.t, s), bisect.bisect_left(F.t, n)
        if a >= len(F) - 180:
            return e
        e.append((a, min(b, len(F)), ds(s)[:7]))


def grid(h):
    _, _, _, fam, fix, g = h
    ks = list(g)
    ix = list(itertools.product(*[range(len(g[k])) for k in ks]))
    return ix, [{"family": fam, **fix, **{k: g[k][j] for k, j in zip(ks, ii)}} for ii in ix]


def experiment(d, F, h, prior):
    a = S.WARMUP - 1
    ix, P = grid(h)
    R = pool_run(d, [(p, a, 1, None) for p in P])
    r = [rets(x[0]) for x in R]
    at = lambda i: i - a
    pick, oos, fr = [], [], []
    for s, e, name in folds(F):
        sc = [sharpe(x[at(a):at(s)]) for x in r]
        nb = [st.median(sc[j] for j, jj in enumerate(ix) if sum(abs(u - v) for u, v in zip(ii, jj)) <= 1) for ii in ix]
        k = max(range(len(ix)), key=lambda j: nb[j])
        x = r[k][at(s):at(e)]
        if pick and pick[-1] != k:      # 설정을 바꿀 때 왕복 비용을 추가로 뺀다
            x = [x[0] - 2 * (B.FEE + B.SLIP)] + x[1:]
        pick.append(k); oos += x
        ret, dd = curve(x); fr.append({"from": name, "ret": round(ret, 4), "mdd": round(dd, 4), "params": {k2: P[k][k2] for k2 in h[5]}})
    s0 = folds(F)[0][0]
    hold = rets([F.c[i] for i in range(s0, len(F))])
    ret, dd = curve(oos); hret, hdd = curve(hold)
    T = set()
    for (s, e, _), k in zip(folds(F), pick):
        T |= {(k, t[0]) for t in R[k][1] if F.t[s] <= t[0] < F.t[e - 1]}
    c3 = pool_run(d, [(P[k], a, 3, None) for k in sorted(set(pick))]); c3 = dict(zip(sorted(set(pick)), (rets(x[0]) for x in c3)))
    r3 = [x for (s, e, _), k in zip(folds(F), pick) for x in c3[k][at(s):at(e)]]
    trials = prior + len(P)
    var = st.pvariance([sharpe(x) / math.sqrt(YEAR) for x in r]) if len(r) > 1 else 0
    m = {"ret": round(ret, 4), "mdd": round(dd, 4), "sharpe": round(sharpe(oos), 3), "hold_ret": round(hret, 4), "hold_mdd": round(hdd, 4), "hold_sharpe": round(sharpe(hold), 3), "trades": len(T),
         "folds_pos": round(sum(f["ret"] > 0 for f in fr) / len(fr), 3), "cost3": round(curve(r3)[0], 4), "dsr": round(deflated(oos, trials, max(var, 1e-7)), 3), "configs": len(P), "trials": trials,
         "folds": fr, "mc": bootstrap(oos), "regimes": by_regime(F, oos, s0), "insample_best": round(max(sharpe(x) for x in r), 3)}
    G, bad = HY.GATES, []
    chk = [(m["sharpe"] >= G["sharpe"], f"샤프 {m['sharpe']:.2f} (기준 {G['sharpe']})"), (m["sharpe"] > m["hold_sharpe"], f"단순보유 샤프 {m['hold_sharpe']:.2f}보다 낮음"), (m["folds_pos"] >= G["folds"], f"수익 구간 {m['folds_pos']:.0%} (기준 {G['folds']:.0%})"),
           (m["trades"] >= G["trades"], f"거래 {m['trades']}회 (기준 {G['trades']}회)"), (m["cost3"] > 0, f"비용 3배 수익 {m['cost3']:+.1%}"), (m["mdd"] <= G["mdd"], f"최대 낙폭 {m['mdd']:.0%} (한도 {G['mdd']:.0%})"), (m["dsr"] >= G["dsr"], f"우연 보정 확률 {m['dsr']:.0%} (기준 {G['dsr']:.0%})")]
    bad = [t for ok, t in chk if not ok]
    m["last"] = P[pick[-1]]
    return m, ("통과" if not bad else "기각"), bad


def by_regime(F, r, a):
    o = {}
    for i, x in enumerate(r):
        g = FM.regime(F, a + i - 1)
        if g:
            o.setdefault(g[0], []).append(x)
            if g[2]: o.setdefault("고변동", []).append(x)
    return {k: {"days": round(len(v) / 6), "ret": round(curve(v)[0], 4), "sharpe": round(sharpe(v), 2)} for k, v in o.items()}


# ── 에이전트 과거 투표 재현 ─────────────────────────────
def votes(d, F):
    """실시간과 같은 규칙을 과거에 적용. 자료마다 실제로 알 수 있었던 날까지 늦춘다."""
    T, V = F.t, {}
    V["senti"] = [None if x is None else 1 if x <= 20 else -1 if x >= 80 else 0 for x in F.ext["fng"]]
    cm = [(r[0], float(r[2]), float(r[3])) for r in table(d, "coinmetrics_daily.csv") if r[2] and r[3]]
    w = []
    for i in range(6, len(cm)):
        a, b = sum(x[1] for x in cm[i - 6:i + 1]), sum(x[2] for x in cm[i - 6:i + 1])
        q = (a - b) / a if a else 0
        w.append((cm[i][0], 1 if q <= -.05 else -1 if q >= .05 else 0))
    V["whale"] = lagged(w, 2, T) if w else [None] * len(T)
    fr = lambda s: [(r[0], float(r[1])) for r in table(d, f"fred_{s}.csv") if len(r) > 1 and r[1] not in ("", ".")]
    def ch(x, up, dn, sg, diff=False):
        o = []
        for i in range(20, len(x)):
            v = x[i][1] - x[i - 20][1] if diff else x[i][1] / x[i - 20][1] - 1
            o.append((x[i][0], sg if v > up else -sg if v < dn else 0))
        return o
    parts = [(ch(fr("DTWEXBGS"), .01, -.01, -1), 8), (ch(fr("DGS10"), .15, -.15, -1, True), 2), (ch(fr("SP500"), .02, -.02, 1), 2), ([(a, -1 if v > 25 else 0) for a, v in fr("VIXCLS")], 2)]
    L = [lagged(x, lag, T) if x else [None] * len(T) for x, lag in parts]
    V["macro"] = []
    for q in zip(*L):
        k = [x for x in q if x is not None]
        V["macro"].append(None if len(k) < 3 else 1 if sum(k) >= 2 else -1 if sum(k) <= -2 else 0)
    V["tech"] = [None if i < S.WARMUP - 1 else tech.vote(F, i) for i in range(len(T))]
    return V


def agent_scores(F, V):
    """하루 한 번 표본으로 투표 뒤 실제 수익을 비교. 겹치는 표본이 많으므로 '투표가 바뀐 횟수'를 독립 표본으로 본다."""
    out, J = {}, [i for i, t in enumerate(F.t) if t % 86400 == 72000 and S.WARMUP <= i < len(F) - 1]
    for k, v in V.items():
        res = {}
        for hz, n in (("1일", 6), ("3일", 18), ("7일", 42)):
            X = [(i, v[i], F.c[i + n] / F.o[i + 1] - 1) for i in J if v[i] is not None and i + n < len(F)]
            if len(X) < 200:
                continue
            up, dn = [x for x in X if x[1] == 1], [x for x in X if x[1] == -1]
            base = sum(x[2] > 0 for x in X) / len(X)
            ep = sum(1 for a, b in zip([(0, 0, 0)] + X, X) if b[1] != 0 and b[1] != a[1])
            diff = (st.fmean(x[2] for x in up) if up else 0) - (st.fmean(x[2] for x in dn) if dn else st.fmean(x[2] for x in X))
            R, bs, blk = random.Random(11), [], 30
            for _ in range(600):
                s = [x for _ in range(len(X) // blk) for x in (lambda q: X[q:q + blk])(R.randrange(len(X) - blk))]
                u = [x[2] for x in s if x[1] == 1]; w = [x[2] for x in s if x[1] == -1] or [x[2] for x in s]
                if u: bs.append(st.fmean(u) - st.fmean(w))
            bs.sort()
            ci = [round(bs[int(.025 * len(bs))], 4), round(bs[int(.975 * len(bs)) - 1], 4)] if len(bs) > 100 else None
            hit = lambda a, sg: round(sum((x[2] > 0) == (sg > 0) for x in a) / len(a), 3) if a else None
            res[hz] = {"n": len(X), "episodes": ep, "up_n": len(up), "dn_n": len(dn), "up_hit": hit(up, 1), "dn_hit": hit(dn, -1), "base_up": round(base, 3), "false_pos": None if not up else round(1 - hit(up, 1), 3), "false_neg": None if not dn else round(1 - hit(dn, -1), 3),
                       "up_ret": round(st.fmean(x[2] for x in up), 4) if up else None, "dn_ret": round(st.fmean(x[2] for x in dn), 4) if dn else None, "diff": round(diff, 4), "ci": ci,
                       "verdict": "표본 부족" if ep < 30 or not ci else "유의한 효과" if ci[0] > 0 else "반대로 작동" if ci[1] < 0 else "효과 불분명"}
        rg = {}
        for i in J:
            if v[i] in (1, -1) and i + 18 < len(F):
                g = FM.regime(F, i)
                if g: rg.setdefault(g[0], []).append((F.c[i + 18] / F.o[i + 1] - 1 > 0) == (v[i] > 0))
        out[k] = {"horizons": res, "regimes": {g: {"n": len(x), "hit": round(sum(x) / len(x), 3)} for g, x in rg.items()}}
    return out


def ablation(F, V, p):
    """멀티 에이전트 규칙에서 한 명씩 빼고 같은 기간을 다시 계산."""
    a = next(i for i, x in enumerate(F.ext["fng"]) if x is not None and i >= S.WARMUP)
    def risk(F, i):
        v = F.get("vol", 12); w = sorted(x for x in v[max(0, i - 180):i] if x)
        return not w or v[i] <= 2.5 * w[len(w) // 2]
    def go(drop):
        f = lambda F, i, pos, _: multi.rule(F, i, pos, p, {k: (None if k == drop else V[k][i]) for k in V}, drop == "risk" or risk(F, i), "")
        m = B.run(F, p, a, len(F), decide=f)
        return {k: round(m[k], 4) for k in ("ret", "mdd", "sharpe", "trades")}
    full = go(None)
    return {"from": F.t[a], "full": full, "without": {k: go(k) for k in ("macro", "whale", "senti", "risk")}, "tech_only": {k: round(v, 4) for k, v in B.run(F, p, a, len(F), decide=lambda F, i, pos, _: multi.rule(F, i, pos, p, {"tech": V["tech"][i]}, True, "")).items() if k in ("ret", "mdd", "sharpe", "trades")},
            "note": "뉴스는 과거 자료가 없어 제외. 기술 투표는 매수의 필수 조건이라 뺄 수 없음."}


# ── 계좌 전략, 실행 지연, 시장사 ─────────────────────────
def portfolios(d, F, P):
    out, a, n = {}, S.WARMUP - 1, len(F)
    full = pool_run(d, [(p, a, 1, None) for p in P.values()])
    for (k, p), (eq, tr, ex) in zip(P.items(), full):
        r = rets(eq); o = {}
        for lab, s in (("전체", a), ("3년", n - 6570), ("1년", n - 2190), ("180일", n - 1080), ("90일", n - 540)):
            x = r[s - a + 1:]; q, dd = curve(x); h, hd = curve(rets(F.c[s:n]))
            w = [t for t in tr if t[0] >= F.t[s]]; g = sum(t[2] for t in w if t[2] > 0); l = -sum(t[2] for t in w if t[2] < 0)
            o[lab] = {"ret": round(q, 4), "mdd": round(dd, 4), "sharpe": round(sharpe(x), 2), "trades": len(w), "win": round(sum(t[2] > 0 for t in w) / len(w), 3) if w else None, "pf": round(g / l, 2) if l else None, "hold_ret": round(h, 4), "hold_mdd": round(hd, 4)}
        w = [t[2] for t in tr if t[2] > 0]; l = [t[2] for t in tr if t[2] <= 0]
        out[k] = {"windows": o, "from": F.t[a], "exposure": round(ex, 3), "avg_win": round(st.fmean(w), 4) if w else None, "avg_loss": round(st.fmean(l), 4) if l else None, "mc": bootstrap(r[-6570:]), "months": month_dist(F, r, a), "regimes": by_regime(F, r[1:], a + 1),
                  "curve": [[F.t[a + i], round(eq[i] / B.START, 4)] for i in range(0, len(eq), 42)]}
    return out


def delays(d, F, p):
    """판단 뒤 체결이 늦어질 때의 영향(15분봉 전체)과, 확인 간격 사이의 급락 폭(5분봉 1년, 1분봉 60일)."""
    m15 = {r[0]: r[1] for r in collect.load(d, 15)}
    a = S.WARMUP - 1; o = {}
    jobs = [(p, a, 1, [m15.get(t + k * 60, x) for t, x in zip(F.t, F.o)]) for k in (0, 15, 30, 60, 120)]
    for k, (eq, tr, _) in zip((0, 15, 30, 60, 120), pool_run(d, jobs)):
        r = rets(eq); o[str(k)] = {"ret": round(curve(r)[0], 4), "sharpe": round(sharpe(r), 2), "trades": len(tr)}
    m5 = collect.load(d, 5); fall = {}
    for k in (15, 60, 150):
        n = k // 5
        x = sorted(min(r[3] for r in m5[i:i + n]) / m5[i][1] - 1 for i in range(0, len(m5) - n, n))
        if x: fall[str(k)] = {"p01": round(x[int(.01 * len(x))], 4), "worst": round(x[0], 4)}
    m1 = collect.load(d, 1); mv = {}
    ix = {r[0]: i for i, r in enumerate(m1)}
    for k in (1, 5, 15):
        x = [abs(m1[ix[t] + k - 1][4] / m1[ix[t]][1] - 1) for t in F.t[-400:] if t in ix and ix[t] + k - 1 < len(m1)]
        if x: mv[str(k)] = round(st.fmean(x), 5)
    return {"fill": o, "fall": fall, "after_close": mv}


def history(d, F):
    px = [(day(r[0]), float(r[1])) for r in table(d, "coinmetrics_daily.csv") if r[1]]
    T, C = [x[0] for x in px], [x[1] for x in px]
    ix = lambda t: bisect.bisect_left(T, t)
    def after(s, ns):
        i = ix(day(s)); i0 = max(0, i - 1)    # 사건 전날 종가 기준
        return {str(n): round(C[i0 + n] / C[i0] - 1, 4) for n in ns if i0 + n < len(C)}
    H = [{"date": h, **after(h, (180, 365, 540))} for h in HY.HALVINGS]
    E = [{"date": a, "name": b, **after(a, (1, 7, 30))} for a, b in HY.EVENTS]
    dff = [(r[0], float(r[1])) for r in table(d, "fred_DFF.csv") if r[1] not in ("", ".")]
    mv = [(dff[i][0], dff[i][1] - dff[i - 1][1]) for i in range(1, len(dff)) if abs(dff[i][1] - dff[i - 1][1]) >= .15]
    def grp(sg):
        x = [after(a, (7, 30)) for a, v in mv if v * sg > 0]; x = [q for q in x if "30" in q]
        return {"n": len(x), "7": round(st.fmean(q["7"] for q in x), 4), "30": round(st.fmean(q["30"] for q in x), 4)} if x else {"n": 0}
    base = {str(n): round(st.fmean(C[i + n] / C[i] - 1 for i in range(ix(day("2016-06-01")), len(C) - n)), 4) for n in (7, 30)}
    reg = {}
    prev, seq = None, []
    for i, t in enumerate(F.t):
        if t % 86400 == 72000:
            g = FM.regime(F, i)
            if g:
                reg[g[0]] = reg.get(g[0], 0) + 1
                if g[0] != prev: seq.append([t, g[0]]); prev = g[0]
    dd, pk, worst = 0, 0, None
    for t, c in px:
        pk = max(pk, c)
        if 1 - c / pk > dd and t > day("2013-01-01"): dd, worst = 1 - c / pk, ds(t)
    return {"halvings": H, "events": E, "rates": {"hike": grp(1), "cut": grp(-1), "base": base}, "regime_days": reg, "regime_changes": seq[-12:], "worst_drawdown": [worst, round(dd, 3)], "usd_from": ds(T[0]), "usd_days": len(px),
            "limits": ["반감기는 4번뿐이라 통계로 볼 수 없습니다.", "사건 목록은 지나고 나서 고른 것이라 큰 움직임에 치우쳐 있습니다.", "물가 발표 당일의 반응은 정확한 발표 시각 자료가 없어 분석하지 않았습니다."]}
