"""학습·계좌 리그·복기 계산을 손으로 검산할 수 있는 거래로 확인한다."""
import json, math, os, random, sqlite3, sys, time
import pytest
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "research"), os.path.dirname(__file__)]
import backtest as B
from test_nexus import BARS, FakeWeb, env, hub, tg, tghub   # noqa: F401
from lab import hypotheses as HY, study as X
from nexus import families as FM, league, memory as MEM
from trader import config as C, strategy as S
from trader.engine import Engine
from trader.market import Replay
from trader.store import Store

P = {k: json.load(open(os.path.join(ROOT, "strategies", v + ".json")))["params"] for k, v in {"A": "v1", **league.FILES}.items()}


def test_six_independent_accounts(tmp_path):
    h, m = hub(tmp_path); assert h.run() == "ok" and not h.lab_err
    A = h.accts
    assert [k for k, _, _ in A] == list("ABCDEF") and len({e.s.path for _, _, e in A}) == 6
    E = h.lab["E"]
    assert E.s.one("SELECT COUNT(*) FROM trades") == 1 and E.s.balance(C.START_KRW * 100)[0] == 0
    ends = [e.s.meta("end") for _, _, e in A]; assert max(ends) - min(ends) < 2
    h.control("stop", "x"); m.t += 60; h.run()
    assert E.position() and h.lab["C"].halted()
    h.control("close", "y"); m.t += 60; h.run(); assert E.position()      # 비교 기준은 정리 명령에서도 팔지 않는다
    assert h.export()["accounts"].keys() == set("ABCDEF")


def test_hold_account_equals_benchmark_line(tmp_path):
    h, m = hub(tmp_path)
    for b in BARS[-200:-180]:
        m.t = b[0] + 30; h.run()
    s = league.metrics(h.lab["E"]); assert abs(s["ret"] - s["hold_ret"]) < 1e-5


def test_restart_adds_accounts_without_touching_old(tmp_path):
    """계좌 A, B만 있던 상태에서 올라와도 A, B의 원장은 그대로다."""
    h, m = hub(tmp_path); h.run()
    old = {k: [tuple(r) for r in e.s.q("SELECT * FROM decisions")] for k, _, e in h.accts if k in "AB"}
    for f in ("c1", "d1", "e1", "f1"):
        for x in ("", ".bak"): os.path.exists(tmp_path / f"{f}.db{x}") and os.remove(tmp_path / f"{f}.db{x}")
    h2, m2 = hub(tmp_path, -198); h2.run()
    for k, _, e in h2.accts:
        if k in "AB": assert [tuple(r) for r in e.s.q("SELECT * FROM decisions")][:len(old[k])] == old[k]
        else: assert e.s.meta("start") == pytest.approx(m2.t, abs=1)


def test_no_lookahead_new_families():
    F = S.Features(BARS)
    for i in (2500, 6001, 9998):
        G = S.Features(BARS[:i + 1])
        for p in (P["D"], P["F"], P["E"], {"family": "riskalloc", "slow": 300, "band": .02, "target_vol": .35}, {"family": "volbreak", "k": .5, "slow": 200, "target_vol": .35, "atr_k": 4}, {"family": "squeeze", "q": .2, "target_vol": .35, "atr_k": 4},
                  {"family": "regime", "er": .3, "target_vol": .35, "atr_k": 4, "hard_stop": .08}, P["C"]):
            assert FM.decide(G, i, None, p) == FM.decide(F, i, None, p), p["family"]
        assert FM.regime(G, i) == FM.regime(F, i)


def test_adaptive_live_equals_backtest(tmp_path):
    """실시간 적응형 계좌가 같은 자료의 백테스트와 같은 판단을 해야 한다."""
    G = S.Features([b for b in BARS if b[0] >= league.ANCHOR])
    n = len(G); a = n - 240
    r = B.run(G, P["C"], a, n, detail=True, decide=FM.decide)
    h, m = hub(tmp_path, -240)
    for b in BARS[-240:]:
        m.t = b[0] + 30; h._tick(h.bench, [])
        e = h.lab["C"]; e.duration = 90 * 86400; e.tick()
    T = [(x["side"], int(x["ts"] // C.BAR * C.BAR)) for x in h.lab["C"].s.q("SELECT side,ts FROM trades ORDER BY id")]
    exp = [y for t in r["list"] for y in (("BUY", t[0]), ("SELL", t[1]))]
    assert T[:len(exp)] == exp and len(T) - len(exp) in (0, 1)


def sample(tmp_path, sell_px=110.0, late=30):
    """1억 원에 사서 1억 1천만 원에 판 거래. 수수료와 체결 비용을 손으로 계산할 수 있다."""
    t0 = BARS[-100][0]
    s = Store(str(tmp_path / "s.db"))
    e = Engine(s, Replay(BARS), {"version": "v1", "params": P["A"]})
    s.set_meta("start", t0)
    q, px, fee = Engine.fill_buy(200_000, [(100_000_000, 9)], 0)
    why = json.dumps([["저항선 돌파", True, "근거"]], ensure_ascii=False)
    s.add_trade(key="b", ts=t0 + late, side="BUY", version="v1", price=px, ref_price=99_950_000, sat=q, d_cent=-200_000 * 100, fee_cent=round(fee * 100), pnl_cent=None, reasons=why)
    s.add_decision(bar_ts=t0 - C.BAR, ts=t0 + late, version="v1", action="BUY", price=px, reasons=why)
    for k, (lo, hi) in enumerate([(97, 104), (101, 125), (108, 113)]):
        s.db.execute("INSERT INTO candles VALUES(?,?,?,?,?,?)", (t0 + (k + 1) * C.BAR, 1e8, hi * 1e6, lo * 1e6, 1e8, 1))
    ts = t0 + 5 * C.BAR + 30
    krw, p2, f2 = Engine.fill_sell(q, [(sell_px * 1e6, 9)], 0)
    net = math.floor((krw - f2) * 100)
    s.add_trade(key="s", ts=ts, side="SELL", version="v1", price=p2, ref_price=sell_px * 1e6, sat=-q, d_cent=net, fee_cent=round(f2 * 100), pnl_cent=net - 200_000 * 100, reasons=json.dumps([["추적 손절", True, "근거"]], ensure_ascii=False))
    s.add_decision(bar_ts=ts - 30 - C.BAR, ts=ts, version="v1", action="SELL", price=p2, reasons="[]")
    return e, s


def test_review_math_by_hand(tmp_path):
    e, s = sample(tmp_path)
    v = MEM.review("A", "기존 전략", e, s.q("SELECT * FROM trades WHERE side='SELL'")[0])
    gross = 200_000 / 1.0005                      # 수수료 0.05%를 뺀 실제 매수액
    qty = math.floor(gross / 1e8 * 1e8) / 1e8
    net = qty * 110e6 * (1 - .0005)
    assert abs(v["pnl"] - (net - 200_000)) < .02 and abs(v["ret"] - .0989) < 1e-4
    assert abs(v["fees"] - (200_000 - gross + qty * 110e6 * .0005)) < .02
    assert v["mfe"] == pytest.approx(.25) and v["mae"] == pytest.approx(-.03) and v["hours"] == pytest.approx(20)
    assert v["slip"][0] == pytest.approx(1e8 / 99_950_000 - 1) and v["entry_delay"] == pytest.approx(.5) and v["sound"]
    assert v["verdict"].startswith("좋은 과정, 좋은 결과")


@pytest.mark.parametrize("px,late,word", [(90.0, 30, "좋은 과정, 나쁜 결과"), (110.0, 7200, "아쉬운 과정, 좋은 결과"), (90.0, 7200, "아쉬운 과정, 나쁜 결과")])
def test_profit_is_not_always_good_decision(tmp_path, px, late, word):
    e, s = sample(tmp_path, px, late)
    assert MEM.review("A", "x", e, s.q("SELECT * FROM trades WHERE side='SELL'")[0])["verdict"].startswith(word)


def test_league_profit_factor_and_common_window(tmp_path):
    e, s = sample(tmp_path)
    m = league.metrics(e); assert m["closed"] == 1 and m["win_rate"] == 1 and m["pf"] is None and m["sharpe"] is None   # 손실이 없으면 손익비를 지어내지 않는다
    h, mk = hub(tmp_path, name="trader.db"); h.run(); T = league.table(h.accts)
    assert not T["enough"] and {r["id"] for r in T["rows"]} == set("ABCDEF") and all(r["common"]["ret"] == 0 for r in T["rows"])


def closing_hub(tmp_path, monkeypatch):
    """실제 엔진이 매수와 매도를 모두 마치는 구간을 찾아 재생."""
    F = S.Features(BARS); r = B.run(F, P["A"], len(BARS) - 700, len(BARS), detail=True)
    t = r["list"][0]; i = F.t.index(t[0]); j = F.t.index(t[1])
    h, m = tghub(tmp_path, monkeypatch, i - 2); s = tg(h, [])
    for b in BARS[i - 2:j + 9]:
        m.t = b[0] + 30; h.run()
    return h, m, s


def test_sell_notice_review_and_followup(tmp_path, monkeypatch):
    h, m, s = closing_hub(tmp_path, monkeypatch)
    t = [x for _, x in s if "모의매매 매도 체결\n계좌: A" in x]; assert len(t) == 1
    for w in ("매수가", "체결가(매도)", "보유 기간", "순손익", "수수료", "총자산", "누적 손익", "이유", "평가:", "알림번호 trade:v:"):
        assert w in t[0], w
    ids = [x.split("알림번호 ")[-1] for _, x in s if "알림번호" in x]; assert len(ids) == len(set(ids))
    n = h.db.one("SELECT COUNT(*) FROM reviews WHERE acct='A'"); assert n == 1 and h.db.one("SELECT COUNT(*) FROM followups WHERE key LIKE 'A:%'") == 1
    for c in ("lasttrade", "mistakes", "memory", "ranking", "compare", "drawdown", "report"):
        assert len(h.talk.answer(c)) > 20
    assert h.db.get("last_error") is None


def test_failed_notice_retries_until_sent(tmp_path, monkeypatch):
    h, m = tghub(tmp_path, monkeypatch, -200); tg(h, []); h.run()
    good = h.bot.call
    h.bot.call = lambda method, data=None, photo=None: [] if method == "getUpdates" else None
    h.bot.once("trade:test", "시험"); h.bot.once("trade:test", "시험")
    assert h.db.q("SELECT tries,sent_ts FROM outbox WHERE k='trade:test'")[0]["tries"] == 2
    assert [x for x in h.health() if x["id"] == "telegram"][0]["state"] != "ok"
    h.bot.call = good
    assert h.bot.once("trade:test", "시험") and not h.bot.once("trade:test", "시험")
    assert h.db.one("SELECT sent_ts FROM outbox WHERE k='trade:test'")


def test_memory_scores_with_real_prices_and_is_permanent(tmp_path):
    h, m = hub(tmp_path, -200)
    for b in BARS[-200:-150]:
        m.t = b[0] + 30; h.run()
    r = h.db.q("SELECT m.*,o.ret,o.hit,o.price p2 FROM memory m JOIN outcomes o ON o.mem_id=m.id WHERE m.agent='tech' AND o.hours=72 ORDER BY m.id")
    px = {b[0] + C.BAR: b[4] for b in BARS}
    assert len(r) > 25
    for x in r:
        assert x["p2"] == px[x["bar_ts"] + C.BAR + 72 * 3600] and x["ret"] == pytest.approx(x["p2"] / x["price"] - 1)
        assert x["hit"] == (None if x["view"] in (None, 0) else int((x["ret"] > 0) == (x["view"] > 0)))
    assert h.db.one("SELECT MAX(ts) FROM outcomes") <= m.t      # 아직 오지 않은 결과를 채점하지 않는다
    for t in MEM.KEEP:
        if h.db.one(f"SELECT COUNT(*) FROM {t}"):
            with pytest.raises(sqlite3.DatabaseError): h.db.db.execute(f"DELETE FROM {t}")
    assert any(e[0] == "실시간 기억" for e in h.reports()["tech"]["evidence"])
    h2, _ = hub(tmp_path, -149); assert h2.db.one("SELECT COUNT(*) FROM memory") == h.db.one("SELECT COUNT(*) FROM memory")


def test_statistics_functions():
    assert X.curve([.1, -.5, .2]) == (pytest.approx(1.1 * .5 * 1.2 - 1), pytest.approx(.5))
    R = random.Random(1); noise = [R.gauss(0, .01) for _ in range(6000)]; edge = [x + .0008 for x in noise]
    assert X.deflated(noise, 100, 1e-4) < .5 < .95 < X.deflated(edge, 2, 1e-7)
    assert X.deflated(edge, 1000, 4e-4) < X.deflated(edge, 10, 4e-4)     # 많이 시험할수록 기준이 엄격해진다
    b = X.bootstrap(edge); assert b == X.bootstrap(edge) and b["p5"] < b["p50"] < b["p95"]


def test_lag_hides_unpublished_data():
    T = [X.day("2024-01-10") + k * 14400 for k in range(12)]
    v = X.lagged([("2024-01-08", 1), ("2024-01-09", 2), ("2024-01-10", 3)], 2, T)
    for t, x in zip(T, v):
        assert X.day("2024-01-10") + 2 * 86400 > t + 14400 or x == 3
        assert x != 3 or t + 14400 >= X.day("2024-01-12")


def test_gates_and_queue_fixed():
    assert len({h[0] for h in HY.HYP}) == len(HY.HYP) and all(len(X.grid(h)[1]) >= 4 for h in HY.HYP)
    assert HY.GATES == {"sharpe": .8, "folds": .6, "trades": 40, "dsr": .95, "mdd": .35}


def test_history_votes_match_live_rules(tmp_path):
    """과거 재현 투표와 실시간 에이전트의 규칙이 같은지 같은 숫자로 비교."""
    from nexus import agents as A
    h, m = hub(tmp_path); now = h.now(); d = str(tmp_path / "d"); os.makedirs(d)
    w = json.loads(h.web.get("x", "coinmetrics"))["data"]
    with open(d + "/coinmetrics_daily.csv", "w") as f: f.write("h\n" + "".join(f"{x['time'][:10]},1,{x['FlowInExNtv']},{x['FlowOutExNtv']}\n" for x in w))
    for s in ("DTWEXBGS", "DGS10", "SP500", "VIXCLS"):
        with open(f"{d}/fred_{s}.csv", "wb") as f: f.write(h.web.get("x", f"fredgraph?id={s}&"))
    F = S.Features([(int(now // 14400) * 14400 + k * 14400, 1, 1, 1, 1, 1) for k in range(-6, 60)]); F.ext = {"fng": [16] * len(F)}
    V = X.votes(d, F)
    assert V["whale"][-1] == A.whale(h.web, now)["view"] and V["macro"][-1] == A.macro(h.web, now)["view"] and V["senti"][-1] == A.senti(h.web, now, None)["view"]


def test_research_cycle_records_failures_and_skips_when_recent(tmp_path, monkeypatch):
    """짧은 자료로 연구 주기 전체를 돌려 기록이 지워지지 않고 중복 실행되지 않는지 확인."""
    from lab import collect, cycle
    d, o = str(tmp_path / "d"), str(tmp_path / "o"); os.makedirs(d)
    collect.write(d + "/upbit_240m.csv.gz", [(b[0], *b[1:]) for b in BARS])
    collect.write(d + "/upbit_15m_2026.csv.gz", [(b[0], *b[1:]) for b in BARS[-2000:]]); collect.write(d + "/upbit_5m.csv.gz", [(BARS[-1][0] + 300 * k, 1e8, 1e8, .99e8, 1e8, 1) for k in range(300)]); collect.write(d + "/upbit_1m.csv.gz", [])
    days = sorted({X.ds(b[0]) for b in BARS})
    open(d + "/fear_greed.csv", "w").write("h\n" + "".join(f"{x},{10 + (k * 7) % 80}\n" for k, x in enumerate(days)))
    open(d + "/coinmetrics_daily.csv", "w").write("h\n" + "".join(f"{x},{100 + k},10,{9 + k % 3}\n" for k, x in enumerate(days)))
    for s in ("DFF", "DGS10", "DTWEXBGS", "SP500", "VIXCLS"): open(f"{d}/fred_{s}.csv", "w").write("h\n" + "".join(f"{x},{100 + (k // 200) % 3}\n" for k, x in enumerate(days)))
    json.dump({"extra": {}}, open(d + "/coverage.json", "w"))
    monkeypatch.setattr(HY, "HALVINGS", []); monkeypatch.setattr(HY, "EVENTS", [])
    assert cycle.due(o); cycle.main(d, o, per_day=1); assert not cycle.due(o)
    s = json.load(open(o + "/summary.json")); assert len(s["experiments"]) == 1 and s["trials"] == 99 + s["experiments"][0]["m"]["configs"]
    c = sqlite3.connect(o + "/research.db")
    with pytest.raises(sqlite3.DatabaseError): c.execute("DELETE FROM experiments")
    c.close(); cycle.main(d, o, per_day=1)
    s2 = json.load(open(o + "/summary.json")); assert [e["hyp"] for e in s2["experiments"]] == ["H01", "H02"] and s2["experiments"][0] == s["experiments"][0]
