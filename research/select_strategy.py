"""전략 선택 절차(결과를 보기 전에 고정한 규칙):
 1) 학습(2021-04~2023-12)에서 모든 후보를 평가. 점수 = 자신과 '이웃 파라미터'의 샤프 중앙값(뾰족한 최고점 배제).
 2) 전략군마다 1위만 검증(2024-01~2025-06)으로 보낸다.
 3) 검증 샤프가 가장 높은 하나를 채택한다. 단, 학습·검증 샤프가 모두 0보다 커야 한다.
 4) 테스트(2025-07~)는 채택 후 한 번만 본다. 테스트 결과로 전략을 바꾸지 않는다.
"""
import datetime as dt, itertools, json, os, statistics as st
from backtest import *

GRID = {
    "trend": {"fast": [20, 40, 60], "slow": [120, 200, 300], "atr_k": [3, 4.5, 6]},
    "breakout": {"look": [30, 60, 120], "slow": [200, 400], "volx": [0.8, 1.2], "atr_k": [3, 4.5, 6]},
    "reversion": {"rsi": [25, 30, 35], "slow": [200, 400, 600], "atr_k": [3]},
    "momentum": {"look": [42, 84, 180], "hot": [70, 80, 101], "atr_k": [3, 4.5, 6]},
}
FIX = {"target_vol": 0.35, "hard_stop": 0.08}
ts = lambda s: int(dt.datetime.fromisoformat(s + "T00:00:00+00:00").timestamp())
fmt = lambda m: f"수익 {m['ret']:+7.1%}  MDD {m['mdd']:5.1%}  샤프 {m['sharpe']:+.2f}" + (f"  거래 {m['trades']:3d}  승률 {m['win']:.0%}  투자시간 {m['exposure']:.0%}" if "trades" in m else "")

F = S.Features(load())
ix = lambda s: next(i for i, t in enumerate(F.t) if t >= ts(s))
SP = {"train": (ix("2021-04-05"), ix("2024-01-01")), "valid": (ix("2024-01-01"), ix("2025-07-01")), "test": (ix("2025-07-01"), len(F))}
assert SP["train"][0] >= S.WARMUP - 1

rows, champs = [], []
for fam, g in GRID.items():
    keys = list(g); idx = list(itertools.product(*[range(len(g[k])) for k in keys])); res = {}
    for ii in idx:
        p = {"family": fam, **{k: g[k][j] for k, j in zip(keys, ii)}, **FIX}
        res[ii] = (p, run(F, p, *SP["train"]))
    for ii in idx:
        nb = [res[jj][1]["sharpe"] for jj in idx if sum(abs(x - y) for x, y in zip(ii, jj)) <= 1]
        rows.append({"params": res[ii][0], "train": res[ii][1], "score": st.median(nb)})
    champs.append(max((r for r in rows if r["params"]["family"] == fam and r["train"]["trades"] >= 15), key=lambda r: r["score"]))
print("시험한 조합 수:", len(rows))
for r in champs:
    r["valid"] = run(F, r["params"], *SP["valid"])
    print(r["params"]); print("  학습", fmt(r["train"]), f"(이웃 점수 {r['score']:+.2f})"); print("  검증", fmt(r["valid"]))
for n in ("train", "valid"):
    print("  단순보유", n, fmt(hold(F, *SP[n])))
ok = [r for r in champs if r["valid"]["sharpe"] > 0 and r["score"] > 0]
best = max(ok, key=lambda r: r["valid"]["sharpe"])
print("\n채택:", best["params"])
t = run(F, best["params"], *SP["test"], detail=True); bh = hold(F, *SP["test"])
print("  테스트", fmt(t)); print("  단순보유", fmt(bh))
costs = {x: run(F, best["params"], *SP["test"], fee=FEE * x, slip=SLIP * x) for x in (2, 3)}
for x, m in costs.items(): print(f"  비용 {x}배", fmt(m))
W = 180
roll = sorted(run(F, best["params"], a, a + W)["ret"] for a in range(SP["valid"][0], len(F) - W, 30))
q = lambda f: roll[int(f * (len(roll) - 1))]
print(f"  30일 구간 {len(roll)}개: 하위5% {q(.05):+.1%} 중앙 {q(.5):+.1%} 상위5% {q(.95):+.1%} 거래없음 {sum(r == 0 for r in roll) / len(roll):.0%}")
strip = lambda m: {k: round(v, 5) for k, v in m.items() if k not in ("eq", "list")}
rep = {"created": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "data_first": F.t[0], "data_last": F.t[-1], "bars": len(F),
       "trials": len(rows), "fee": FEE, "slip": SLIP, "chosen": best["params"],
       "splits": {k: [F.t[a], F.t[b - 1]] for k, (a, b) in SP.items()},
       "champions": [{"params": r["params"], "score": round(r["score"], 3), "train": strip(r["train"]), "valid": strip(r["valid"])} for r in champs],
       "result": {"train": strip(best["train"]), "valid": strip(best["valid"]), "test": strip(t)},
       "hold": {k: strip(hold(F, *SP[k])) for k in SP}, "cost_x": {str(k): strip(v) for k, v in costs.items()},
       "roll30": {"n": len(roll), "p5": q(.05), "p50": q(.5), "p95": q(.95), "flat": sum(r == 0 for r in roll) / len(roll)}}
out = os.path.join(os.path.dirname(__file__), "results"); os.makedirs(out, exist_ok=True)
n = len([f for f in os.listdir(out) if f.startswith("run_")]) + 1   # 이전 결과는 덮어쓰지 않는다
json.dump(rep, open(f"{out}/run_{n:03d}.json", "w"), ensure_ascii=False, indent=1)
