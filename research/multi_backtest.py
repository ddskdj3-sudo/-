"""m1의 '기술 분석 투표'만 켠 백테스트. 나머지 투표는 과거 자료가 없어 0점으로 둔다. 결과로 규칙을 조정하지 않는다."""
import json, os
from select_strategy_util import *
from nexus import multi, tech
import backtest as B
p = json.load(open(os.path.join(os.path.dirname(__file__), "../strategies/m1.json"), encoding="utf-8"))["params"]
F = S.Features(load())
orig = S.decide
S.decide = lambda F, i, pos, _: multi.rule(F, i, pos, p, {"tech": tech.vote(F, i)}, True, "")
out = {}
for k, (a, b) in splits(F).items():
    m = run(F, p, a, b); h = hold(F, a, b)
    out[k] = {x: round(v, 4) for x, v in m.items()}; out[k]["hold_ret"] = round(h["ret"], 4); out[k]["hold_mdd"] = round(h["mdd"], 4)
    print(k, out[k])
S.decide = orig
json.dump(out, open(os.path.join(os.path.dirname(__file__), "results/multi_tech_only.json"), "w"), indent=1)
