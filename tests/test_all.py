import json, os, re, sys, threading, time, urllib.request
import pytest
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "research")]
import backtest as B
from replay import replay
from trader import config as C, strategy as S
from trader.engine import Engine, load_strategy
from trader.export import snapshot
from trader.market import DataError, Replay, Upbit
from trader.store import Store

BARS = B.load()
P = load_strategy()["params"]


def make(tmp_path, k=-200, name="t.db", dur=C.DURATION):
    m = Replay(BARS); m.extra_slip = 0.0
    m.t = BARS[k][0] + 30
    return Engine(Store(str(tmp_path / name)), m, duration=dur), m


def buy_bar():
    F = S.Features(BARS)
    return next(i for i in range(len(BARS) - 700, len(BARS)) if S.decide(F, i, None, P)[0] == "BUY")


def test_no_lookahead():
    """미래 봉을 지워도, 또는 바꿔도 과거 판단이 같아야 한다."""
    F = S.Features(BARS)
    for i in (700, 3000, 7777, 12000):
        for p in (P, {**P, "family": "trend", "fast": 40}, {**P, "family": "reversion", "rsi": 30}, {**P, "family": "momentum", "look": 42, "hot": 70}):
            assert S.decide(S.Features(BARS[:i + 1]), i, None, p) == S.decide(F, i, None, p)


def test_live_window_matches_full_history():
    """실시간 엔진은 최근 1000봉만 쓰므로 전체 이력과 판단이 같아야 한다."""
    F = S.Features(BARS)
    for i in range(5000, 13000, 97):
        a, b = S.decide(F, i, None, P), S.decide(S.Features(BARS[i - 999:i + 1]), 999, None, P)
        assert a[0] == b[0] and abs(a[1] - b[1]) < 1e-6


def test_engine_matches_backtest(tmp_path):
    """같은 기간을 실제 엔진과 백테스트로 돌리면 결과가 같아야 한다."""
    days = 400
    e, a = replay(days, str(tmp_path / "p.db"), BARS)
    r = B.run(S.Features(BARS), P, a, len(BARS), detail=True)
    assert not any(t[3] == "hard_stop" for t in r["list"])
    sells = e.s.q("SELECT ts,pnl_cent FROM trades WHERE side='SELL' ORDER BY id")
    assert len(sells) == len(r["list"]) >= 10
    for s, t in zip(sells, r["list"]):
        assert int(s["ts"] // C.BAR * C.BAR) == t[1] and abs(s["pnl_cent"] / 100 - t[4]) < 5
    v = e.s.q("SELECT value FROM equity ORDER BY ts DESC LIMIT 1")[0][0]
    assert abs(v / (B.START * (1 + r["ret"])) - 1) < 0.001


def test_duplicate_ticks_and_restart(tmp_path):
    k = buy_bar() + 1
    e, m = make(tmp_path, k)
    for _ in range(5):
        e.tick()
    e2 = Engine(Store(e.s.path), m)   # 재시작
    e2.tick()
    assert e2.s.one("SELECT COUNT(*) FROM trades") == 1
    assert e2.s.one("SELECT COUNT(*) FROM decisions") == 1
    assert e2.position()["sat"] > 0


def test_concurrent_processes(tmp_path):
    k = buy_bar() + 1
    make(tmp_path, k)
    es = [make(tmp_path, k)[0] for _ in range(4)]
    th = [threading.Thread(target=e.tick) for e in es]
    [t.start() for t in th]; [t.join() for t in th]
    assert es[0].s.one("SELECT COUNT(*) FROM trades") == 1


def test_money_conservation_and_fee(tmp_path):
    e, m = make(tmp_path, buy_bar() + 1)
    e.tick()
    cash, sat, fee = e.s.balance(C.START_KRW * 100)
    t = e.s.q("SELECT * FROM trades")[0]
    spend = -t["d_cent"] / 100
    assert cash / 100 + spend == C.START_KRW and spend <= C.START_KRW
    assert abs(t["fee_cent"] / 100 - spend * C.FEE / (1 + C.FEE)) < 0.02
    assert abs(sat / 1e8 * t["price"] + t["fee_cent"] / 100 - spend) < 1.5


def test_orderbook_walk():
    q, px, fee = Engine.fill_buy(300_150, [(100_000_000, 0.001), (110_000_000, 1)], 0)
    assert abs(fee - 150) < 1e-6 and q == int((0.001 + 200_000 / 110e6) * 1e8)
    with pytest.raises(DataError):
        Engine.fill_buy(500_000, [(100_000_000, 0.0001)])
    with pytest.raises(DataError):
        Engine.fill_sell(10 ** 8, [(100_000_000, 0.1)])


def test_append_only(tmp_path):
    e, _ = make(tmp_path, buy_bar() + 1)
    e.tick()
    for t in ("trades", "decisions", "equity", "meta", "strategy_versions"):
        with pytest.raises(Exception, match="append-only"):
            e.s.db.execute(f"DELETE FROM {t}")
    with pytest.raises(Exception, match="append-only"):
        e.s.db.execute("UPDATE trades SET d_cent=0")


def test_tamper_detected(tmp_path):
    e, m = make(tmp_path, buy_bar() + 1)
    e.tick()
    e.s.db.execute("DROP TRIGGER no_UPDATE_trades")
    e.s.db.execute("UPDATE trades SET d_cent=0")
    with pytest.raises(RuntimeError):
        Engine(e.s, m)


def test_corruption_recovers_from_backup(tmp_path):
    e, m = make(tmp_path, buy_bar() + 1)
    e.tick(); e.s.db.close()
    with open(e.s.path, "r+b") as f:
        f.write(b"garbage" * 500)
    e2 = Engine(Store(e.s.path), m)
    e2.tick()
    assert e2.s.one("SELECT COUNT(*) FROM trades") == 1
    e2.s.db.close(); os.remove(e.s.path + ".bak")
    with open(e.s.path, "r+b") as f:
        f.write(b"garbage" * 500)
    with pytest.raises(RuntimeError):
        Store(e.s.path)


@pytest.mark.parametrize("bad", ["old", "spread", "down", "crossed", "nobar"])
def test_bad_data_pauses(tmp_path, bad):
    e, m = make(tmp_path, buy_bar() + 1)
    ob, tk = m.orderbook, m.ticker
    def boom(*a, **k): raise DataError("연결 실패")
    if bad == "old": m.ticker = lambda: {**tk(), "ts": m.t - 9999}
    if bad == "spread": m.orderbook = lambda: {**ob(), "asks": [(tk()["price"] * 1.05, 9)]}
    if bad == "crossed": m.orderbook = lambda: {**ob(), "asks": [(1.0, 9)]}
    if bad == "down": m.orderbook = boom
    if bad == "nobar": m.candles = lambda *a, **k: BARS[-900:-700]
    assert e.tick() == "paused"
    assert e.s.one("SELECT COUNT(*) FROM trades") == 0 and e.s.meta("start") is None
    assert e.s.one("SELECT COUNT(*) FROM events WHERE kind='data_pause'") == 1
    m.orderbook, m.ticker = ob, tk
    if bad == "nobar": del m.candles
    assert e.tick() == "ok" and e.s.one("SELECT COUNT(*) FROM trades") == 1


def test_missed_bars_not_backfilled(tmp_path):
    e, m = make(tmp_path)
    e.tick(); m.t += 5 * C.BAR; e.tick()
    assert e.s.one("SELECT COUNT(*) FROM decisions") == 2
    assert e.s.one("SELECT COUNT(*) FROM events WHERE kind='missed'") == 1


def test_emergency_stop(tmp_path):
    e, m = make(tmp_path, buy_bar() + 1)
    e.tick(); assert e.position()
    e.control("stop", "a"); m.t += 60; e.tick(); e.tick()
    assert e.position() and e.s.one("SELECT COUNT(*) FROM trades") == 1      # 정지는 보유분을 몰래 팔지 않는다
    e.safety.close_all("c", "시험"); e.tick(); e.tick()
    assert e.position() is None and e.s.one("SELECT COUNT(*) FROM trades") == 2      # 확인된 정리 명령으로만 정리
    n = e.s.one("SELECT COUNT(*) FROM decisions")
    m.t += C.BAR; e.tick(); assert e.s.one("SELECT COUNT(*) FROM decisions") == n
    assert snapshot(e)["status"] == "stopped"
    e.control("resume", "b"); e.control("stop", "a")   # 오래된 정지 명령이 다시 와도 무시
    e.tick(); assert e.s.one("SELECT COUNT(*) FROM decisions") == n + 1


def test_hard_stop(tmp_path):
    e, m = make(tmp_path, buy_bar() + 1)
    e.tick(); buy = e.position()["price"]
    m.t += 60
    m.ticker = lambda: {"price": buy * 0.9, "ts": m.t}
    e.tick()
    r = e.s.q("SELECT * FROM trades ORDER BY id DESC LIMIT 1")[0]
    assert r["key"].startswith("hardstop") and r["pnl_cent"] < 0


def test_finish_and_reports(tmp_path):
    e, m = make(tmp_path, -40, dur=3 * 86400)
    for b in BARS[-40:-10]:
        m.t = b[0] + 30; e.tick()
    assert e.tick() == "finished"
    days = [r[0] for r in e.s.q("SELECT day FROM reports")]
    assert days[-1] == "최종" and len(days) == 4 and len(set(days)) == 4
    n = e.s.one("SELECT COUNT(*) FROM equity"); e.tick()
    assert e.s.one("SELECT COUNT(*) FROM equity") == n


def test_report_time_and_no_future(tmp_path):
    e, m = make(tmp_path)
    for b in BARS[-200:-150]:
        m.t = b[0] + 30; e.tick()
    for r in e.s.q("SELECT day,ts,data FROM reports"):
        import calendar
        due = calendar.timegm(time.strptime(r["day"], "%Y-%m-%d")) - C.KST + 22 * 3600
        assert r["ts"] >= due and json.loads(r["data"])["ts"] <= r["ts"]


def test_changed_strategy_requires_new_version(tmp_path):
    e, m = make(tmp_path); e.tick()
    st = json.loads(json.dumps(e.st)); st["params"]["look"] = 60
    with pytest.raises(RuntimeError):
        Engine(e.s, m, st).tick()
    st["version"] = "v2"
    Engine(e.s, m, st).tick()
    assert e.s.one("SELECT COUNT(*) FROM strategy_versions") == 2


def test_no_real_trading_code():
    src = "".join(open(os.path.join(ROOT, "trader", f), encoding="utf-8").read() for f in os.listdir(os.path.join(ROOT, "trader")) if f.endswith(".py"))
    src += "".join(open(os.path.join(ROOT, "nexus", f), encoding="utf-8").read() for f in os.listdir(os.path.join(ROOT, "nexus")) if f.endswith(".py"))
    src += "".join(open(os.path.join(ROOT, d, f), encoding="utf-8").read() for d in ("safety", "futures", "lab", "claude_ai") for f in os.listdir(os.path.join(ROOT, d)) if f.endswith(".py"))
    src = src.replace('h["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]', "").replace('"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]', "")   # GitHub 자체 토큰 두 곳만 예외
    # Claude 예약 추가 실행 한 곳만 예외. 주소가 Anthropic 예약 API가 아니면 보내지 않는 검사가 바로 앞에 있어야 한다
    assert src.count("CLAUDE_FIRE_TOKEN") <= 1 and r'fullmatch(r"https://api\.anthropic\.com/v1/claude_code/routines/trig_\w+/fire", url)' in src
    src = src.replace('{"Authorization": "Bearer " + tok, "anthropic-beta"', "", 1)
    for w in (r"v1/orders?\b", r"Authorization", r"access_key", r"secret_key", r"\bjwt\b", r"v1/withdraws", r"v1/accounts"):
        assert not re.search(w, src), w
    with pytest.raises(PermissionError):
        Upbit()._get("orders")


def test_server(tmp_path):
    from trader.server import serve
    from nexus.hub import Hub
    os.environ["NEXUS_OFFLINE"] = "1"
    m = Replay(BARS); m.extra_slip = 0.0; m.t = BARS[buy_bar() + 1][0] + 30
    e = Hub(str(tmp_path / "s.db"), m)
    threading.Thread(target=serve, args=(e, "127.0.0.1", 8799, 0.2), daemon=True).start()
    u = "http://127.0.0.1:8799"
    for _ in range(120):      # 첫 실행이 끝날 때까지 기다린다(느린 서버 대비)
        time.sleep(.5)
        try: d = json.load(urllib.request.urlopen(u + "/data.json"))
        except OSError: continue
        if d["status"] == "running": break
    assert d["status"] == "running" and d["accounts"]["A"]["position"]
    assert "모의투자" in urllib.request.urlopen(u + "/").read().decode()
    with pytest.raises(urllib.error.HTTPError):   # 헤더 없는 외부 요청 거부
        urllib.request.urlopen(urllib.request.Request(u + "/api/control", b'{"action":"stop"}'))
    r = urllib.request.Request(u + "/api/control", b'{"action":"stop"}', {"X-Paper-Trader": "1"})
    d = json.load(urllib.request.urlopen(r))
    assert d["status"] == "stopped" and d["accounts"]["A"]["position"]
    call = lambda b: json.load(urllib.request.urlopen(urllib.request.Request(u + "/api/control", b.encode(), {"X-Paper-Trader": "1"})))
    with pytest.raises(urllib.error.HTTPError):      # 확인 없는 정리 거부
        call('{"action":"close"}')
    assert call('{"action":"close","confirm":"확인"}')["accounts"]["A"]["position"] is None
    with pytest.raises(SystemExit):
        serve(e, "0.0.0.0", 1)


def test_client_parses_real_upbit_responses(monkeypatch):
    """2026-12-27 16:54 KST에 실제로 받은 업비트 응답(일부 필드)으로 파싱을 확인한다."""
    R = {"ticker": [{"market": "KRW-BTC", "trade_price": 66903000, "trade_timestamp": 1798358086759, "timestamp": 1798358092162}],
         "orderbook": [{"timestamp": 1798358094562, "orderbook_units": [{"ask_price": 66950000, "ask_size": 0.56194008, "bid_price": 66903000, "bid_size": 0.02519639},
                                                                       {"ask_price": 66959000, "ask_size": 0.02986903, "bid_price": 66901000, "bid_size": 0.05940874}]}],
         "candles/minutes/240": [{"candle_date_time_utc": "2026-10-17T00:00:00", "opening_price": 110244000.0, "high_price": 110279000.0, "low_price": 110198000.0, "trade_price": 110278000.0, "candle_acc_trade_volume": 14.02},
                                 {"candle_date_time_utc": "2026-10-16T20:00:00", "opening_price": 110300000.0, "high_price": 110543000.0, "low_price": 110143000.0, "trade_price": 110276000.0, "candle_acc_trade_volume": 48.4}]}
    u = Upbit(); monkeypatch.setattr(u, "_get", lambda p, **q: R[p])
    c = u.candles()
    assert [x[0] for x in c] == [1792180800, 1792195200] and c[0][4] == 110276000
    e = Engine.__new__(Engine); e.m = u
    Q = e._quote(1798358095)
    assert Q["bid"] == 66903000 and Q["ask"] == 66950000
    sat, px, fee = Engine.fill_buy(475000, Q["asks"])
    assert 66950000 < px < 66970000 and 236 < fee < 238
