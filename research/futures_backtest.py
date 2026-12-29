"""선물 규칙 과거 검증(OKX 4시간봉, 2021년부터). 학습 구간에서만 설정을 고르고 나머지는 그대로 평가한다.
펀딩: 실제 자료가 있는 최근 약 100일은 실제 값, 그 전은 자료가 없어 방향과 상관없이 8시간마다 0.01%를 낸다고 가정(불리한 가정)."""
import csv, json, math, os, sys
sys.path[:0] = [os.path.join(os.path.dirname(__file__), "..")]
from futures import model as M, strategy as FS
from trader import strategy as S
from safety import load_limits
from nexus import tech
D = os.path.join(os.path.dirname(__file__), "..", "data")
MMR, SLIP = .004, .0003


def load():
    with open(os.path.join(D, "okx_btc_usdt_swap_4h.csv")) as f:
        R = list(csv.DictReader(f))
    with open(os.path.join(D, "okx_funding_8h.csv")) as f:
        fund = {int(r["ts"]): float(r["rate"]) for r in csv.DictReader(f)}
    F = S.Features([(int(r["ts"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))) for r in R])
    F.mark = [(float(r["mark_high"]), float(r["mark_low"])) for r in R]
    return F, fund


def run(F, fund, p, a, b, L, fee=M.FEE, slip=SLIP, curve=False):
    eq0 = wal = 1000.0; pos = order = None; eq, T = [], []; fees = fnd = 0.0; liqs = 0; wait = 0; last_day = None; entries = 0
    for i in range(a, b):
        o, t = F.o[i], F.t[i]
        def close(px, why):
            nonlocal wal, pos, fees, wait, liqs
            g = M.upl(pos["dir"], pos["entry"], px, pos["sat"]); f = pos["sat"] / 1e8 * px * fee
            wal = max(0.0, wal + g - f); fees += f
            T.append((g - f - pos["fee0"] + pos["fund"], why, pos["dir"]))
            wait = t + (L["cooldown_liq_h"] if why == "LIQ" else L["cooldown_loss_h"] if g < 0 else 0) * 3600
            liqs += why == "LIQ"; pos = None
        if order and pos and order[0] == "EXIT":
            close(o * (1 - pos["dir"] * slip), "CLOSE")
        elif order and not pos and order[0] in ("LONG", "SHORT") and t >= wait and wal > 100:
            d = 1 if order[0] == "LONG" else -1
            px = o * (1 + d * slip); sd = min(p["stop_atr"] * F.get("atr", 14)[i - 1] / px, .12)
            n, lev = M.size(wal, wal, px, sd, F.get("vol", 60)[i - 1], p, L, L["exposure_max"])
            sat = math.floor(n / px * 1e8)     # 검증에서는 최소 단위 반올림을 뺀다
            if sat > 0:
                mg = n / lev; f = n * fee; wal -= f; fees += f
                pos = {"dir": d, "entry": px, "sat": sat, "margin": mg, "stop": px * (1 - d * sd), "best": px, "fee0": f, "fund": 0.0, "liq": M.liq_price(d, px, sat, mg, MMR)}
        order = None
        if pos:
            h = M.hit(pos["dir"], F.mark[i], pos["stop"], pos["liq"])
            if h:
                lv = pos["liq"] if h[0] == "LIQ" else pos["stop"]
                lv = min(lv, o) if pos["dir"] > 0 else max(lv, o)
                close(M.bad_fill(pos["dir"], lv, h[1], .25 if h[0] == "STOP" else .5), h[0])   # 4시간봉이라 극단값의 1/4만 반영
        if pos and (t + 14400) % M.FUND == 0:
            r = fund.get(t + 14400)
            x = M.funding(pos["dir"], pos["sat"], F.c[i], r) if r is not None else -pos["sat"] / 1e8 * F.c[i] * .0001
            wal += x; fnd += x; pos["fund"] += x
            if x < 0:
                pos["margin"] += x; pos["liq"] = M.liq_price(pos["dir"], pos["entry"], pos["sat"], pos["margin"], MMR)
        if pos:
            pos["best"] = (max if pos["dir"] > 0 else min)(pos["best"], F.c[i])
        eq.append(wal + (M.upl(pos["dir"], pos["entry"], F.c[i], pos["sat"]) if pos else 0))
        w, _ = FS.want(F, i, pos, p)
        if w in ("LONG", "SHORT", "EXIT"):
            order = (w,)
    pk = dd = 0; r = []; pv = eq0
    for e in eq:
        pk = max(pk, e, eq0); dd = max(dd, 1 - e / pk); r.append(e / pv - 1); pv = e
    mu = sum(r) / len(r); sd = math.sqrt(sum((x - mu) ** 2 for x in r) / len(r))
    w = [x[0] for x in T]; g, l = sum(x for x in w if x > 0), -sum(x for x in w if x < 0)
    m = {"ret": eq[-1] / eq0 - 1, "mdd": dd, "sharpe": mu / sd * math.sqrt(2190) if sd else 0, "trades": len(T), "long": sum(x[2] > 0 for x in T), "win": sum(x > 0 for x in w) / len(w) if w else None, "pf": g / l if l else None, "liqs": liqs, "stops": sum(x[1] == "STOP" for x in T), "fees": fees / eq0, "funding": fnd / eq0, "hold": F.c[b - 1] / F.o[a] - 1}
    return {**m, "eq": eq} if curve else m


GRID = [{"family": "breakout", "look": lk, "slow": sl, "atr_k": k, "stop_atr": 3.0, "target_vol": .5, "lev": 2} for lk in (20, 30, 60) for sl in (200, 600) for k in (3.0, 5.0)]
W1 = {"tech": 2, "macro": 1, "news": 1, "whale": 1, "senti": 1}

if __name__ == "__main__":
    import calendar
    F, fund = load(); L = load_limits()[0]["futures"]
    ix = lambda y: next((i for i, t in enumerate(F.t) if t >= calendar.timegm((y, 1, 1, 0, 0, 0))), len(F))
    P = {"학습 2021-2023": (FS.WARMUP, ix(2024)), "검증 2024-2025": (ix(2024), ix(2026)), "시험 2026": (ix(2026), len(F))}
    a, b = P["학습 2021-2023"]
    R = sorted(((run(F, fund, p, a, b, L), p) for p in GRID), key=lambda x: -x[0]["sharpe"])
    for m, p in R:
        print(f"look{p['look']} slow{p['slow']} k{p['atr_k']:g} 수익 {m['ret']:+.1%} 샤프 {m['sharpe']:.2f} 낙폭 {m['mdd']:.1%} 거래 {m['trades']}")
    best = R[0][1]
    with open(os.path.join(os.path.dirname(__file__), "..", "strategies", "m1.json"), encoding="utf-8") as f:
        w = json.load(f)["params"]["weights"]
    mt = {"family": "votes", "weights": w, "enter": 2, "leave": -2, "atr_k": 4.5, "stop_atr": 3.0, "target_vol": .35, "lev": 2}   # 현물 B(m1)의 값을 그대로 양방향으로. 결과를 보고 고르지 않음
    out = {"grid": [{"p": p, **m} for m, p in R], "best": best}
    for n, p in (("G", best), ("H 기술 투표만", mt)):
        out[n] = {}
        for k, (a, b) in {**P, "전체": (FS.WARMUP, len(F))}.items():
            m = out[n][k] = run(F, fund, p, a, b, L)
            print(n, k, {x: round(v, 3) if isinstance(v, float) else v for x, v in m.items()})
        m = out[n]["비용 2배"] = run(F, fund, p, FS.WARMUP, len(F), L, .001, .0006); print(n, "비용 2배", round(m["ret"], 3), round(m["mdd"], 3))
        e = run(F, fund, p, FS.WARMUP, len(F), L, curve=True)["eq"]
        w = [e[i + 180] / e[i] - 1 for i in range(0, len(e) - 180, 30)]
        d = [1 - min(e[i:i + 181]) / max(e[i], 1e-9) for i in range(0, len(e) - 180, 30)]
        w.sort(); out[n]["30일 구간"] = {"n": len(w), "plus": sum(x > 0 for x in w) / len(w), "median": w[len(w) // 2], "best": w[-1], "worst": w[0], "double": sum(x >= 1 for x in w), "hard_total": sum(x >= L["total"][1] for x in d) / len(d)}
        print(n, "30일", out[n]["30일 구간"])
    json.dump(out, open(os.path.join(os.path.dirname(__file__), "results", "futures.json"), "w"), indent=1, ensure_ascii=False)
