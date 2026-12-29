"""필수 안전 시험. 각 시험의 첫 줄이 점검표 제목이 된다(python3 ops/safety_report.py). 통과는 이 상황들에서 규칙대로 움직였다는 뜻이며 실제 매매의 안전을 보장하지 않는다."""
import csv, json, math, multiprocessing as mp, os, shutil, sqlite3, sys
import pytest
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "research"), os.path.dirname(__file__)]
import futures_backtest as FB
from test_nexus import BARS, FakeWeb, UID, env, tg   # noqa: F401
from futures import model as M, strategy as FS
from futures.engine import FutEngine
from futures.market import FutReplay, Okx
from futures.store import FutStore
from nexus.hub import Hub
from safety import Safety, SafetyBlock, Unverified, load_limits, LIMITS
from trader import config as C
from trader.market import DataError, Replay
from trader.store import Store

F, FUND = FB.load()
with open(os.path.join(ROOT, "data/okx_btc_usdt_swap_4h.csv")) as _f:
    ROWS = [(int(r["ts"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))) for r in csv.DictReader(_f)]
T0 = {b[0] for b in BARS}
G1 = json.load(open(os.path.join(ROOT, "strategies/g1.json")))


def sig(side, lo=900):
    """실제 과거 자료에서 진입 신호가 나온 봉"""
    return next(i for i in range(len(F) - lo, len(F) - 60) if FS.want(F, i, None, G1["params"])[0] == side and F.t[i + 1] in T0 and FS.want(F, i - 1, None, G1["params"])[0] == "WAIT")


def eng(p, side="LONG", st=G1, acct="G", off=0):
    """신호 바로 전 봉에서 계좌를 시작한 뒤 신호 봉이 완성된 시각으로 옮긴다."""
    i = sig(side); m = Replay(BARS); m.extra_slip = 0.0; m.t = F.t[i] + 30
    fm = FutReplay(m, ROWS, FUND); sf = Safety(str(p / "safety.db"), m.now)
    e = FutEngine(FutStore(str(p / "g1.db")), m, fm, st, 30 * 86400, sf, acct)
    e.tick(); m.t = F.t[i + 1] + 30 + off
    return e, m, fm, sf


def opened(p, side="LONG"):
    e, m, fm, sf = eng(p, side); assert e.tick() == "ok" and e.position()["dir"] == (1 if side == "LONG" else -1)
    return e, m, fm, sf


def shock(e, m, fm, mult, after=300):
    """진입 뒤 마크 가격이 갑자기 mult배가 되는 상황"""
    fm.shock[m.t + 120] = e.position()["entry"] * mult; m.t += after


def fhub(p, monkeypatch=None, k=None, bot=False):
    if bot:
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:SECRETTOKEN"); monkeypatch.setenv("TELEGRAM_USER_ID", UID)
    m = Replay(BARS); m.extra_slip = 0.0; m.t = (k or BARS[-200][0]) + 30
    h = Hub(str(p / "trader.db"), m, FutReplay(m, ROWS, FUND)); h.web = FakeWeb(h.db, h.now)
    return h, m


kinds = lambda e: [r["kind"] for r in e.s.q("SELECT kind FROM ledger ORDER BY id") if r["kind"] != "FUND"]


def test_01_crash(tmp_path):
    """가격 급락: 보호 손절과 강제청산이 규칙대로 처리되고 잔고가 음수가 되지 않는다"""
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    e, m, fm, sf = opened(tmp_path / "a"); p = e.position(); shock(e, m, fm, .85); e.tick()
    r = e.s.q("SELECT * FROM ledger ORDER BY id DESC LIMIT 1")[0]
    assert r["kind"] == "STOP" and r["price"] < p["stop"] and r["pnl_u"] < 0      # 손절선보다 나쁜 가격에 체결
    e, m, fm, sf = opened(tmp_path / "b"); p = e.position(); c0 = e.s.cash_u(); shock(e, m, fm, .40); e.tick()
    r = e.s.q("SELECT * FROM ledger ORDER BY id DESC LIMIT 1")[0]
    assert r["kind"] == "LIQ" and -r["d_u"] > p["margin"] and 0 <= e.s.cash_u() < c0 - p["margin"]      # 손실이 증거금보다 클 수 있음을 반영
    assert sf.last("liquidation", "G")["body"]["review"]["lesson"] and e.s.verify()


def test_02_total_loss(tmp_path):
    """자본 전액 손실: 실험을 영구 종료하고 다시 채우지 않는다"""
    h, m = fhub(tmp_path, k=F.t[sig("LONG")]); h.run(); g = h.fut["G"]; m.t = F.t[sig("LONG") + 1] + 30; h.run()
    p = g.position(); assert p
    shock(g, m, g.fm, .0001); h.run()
    assert kinds(g)[-1] == "LIQ" and g.s.cash_u() >= 0
    # 노출이 1배보다 작으면 일부가 남는다. 남은 돈까지 잃은 상황을 만들어 파산 판정을 확인한다.
    v = h.vitals(g); c = h.safety.review("G", {**v, "value": 20_000}, True); assert c["state"] == "bankrupt"
    h.control("resume", "r1", "시험"); assert h.safety.account("G")[0] == "bankrupt"
    with pytest.raises(sqlite3.IntegrityError, match="no-topup"):
        g.s.add(key="deposit2", ts=m.t, kind="DEPOSIT", dir=0, version="g1", sat=0, price=1, ref_price=1, d_u=1, fee_u=0, pnl_u=None, margin_u=None, lev=None, stop=None, fx=1400, frac=None, reasons="{}")
    with pytest.raises(SafetyBlock, match="파산"):
        h.safety.check("G", {"entry": True, "key": "x"}, g)


def test_03_liquidations(tmp_path):
    """연속 강제청산: 두 번째 청산에서 전략이 중지되고 재개 승인만으로는 풀리지 않는다"""
    e, m, fm, sf = opened(tmp_path); shock(e, m, fm, .4); e.tick(); assert kinds(e)[-1] == "LIQ"
    fm.shock.clear(); m.t += 60
    with pytest.raises(SafetyBlock, match="휴식"):
        sf.check("G", order(e, m), e)
    sf.review("G", card(liqs=2), True); assert sf.account("G")[0] == "hold"
    sf.command("resume", "a", "시험"); assert sf.account("G")[0] == "hold" and "강제청산" in sf.account("G")[1][0]


def card(**k):
    return {"value": 480_000, "start": 500_000, "day_pnl": 0, "day_base": 500_000, "dd": 0, "streak": 0, "pf10": None, "exposure": 0, "liq_dist": None, "liqs": 0, **k}


def order(e, m, **k):
    px = e.fm.mark()[0]; n = 200.0
    return {"entry": True, "fut": True, "key": f"t{m.t}", "cash": 350.0, "equity": 350.0, "cost": 101.0, "notional": n, "price": px, "krw": m.ticker()["price"], "missing": "", "lev": 2, "margin": n / 2, "liq": px * .52, "stop": px * .97, "dir": 1, "spread": .0002, "mark_gap": .0005, **k}


def test_04_volatility(tmp_path):
    """극단적 변동: 한 구간에서 손절선과 청산가를 모두 지나면 불리하게 강제청산으로 처리하고, 가격 급변 때는 진입하지 않는다"""
    assert M.hit(1, (130, 40), 95, 55) == ("LIQ", 40) and M.hit(-1, (160, 90), 105, 145) == ("LIQ", 160) and M.hit(1, (130, 94), 95, 55)[0] == "STOP"
    e, m, fm, sf = eng(tmp_path)
    with pytest.raises(SafetyBlock, match="움직임"):
        sf.check("G", order(e, m, krw=m.ticker()["price"] * 1.4), e)
    with pytest.raises(SafetyBlock, match="호가 차이"):
        sf.check("G", order(e, m, spread=.01), e)
    (tmp_path / "s").mkdir(); e, m, fm, sf = opened(tmp_path / "s", "SHORT"); shock(e, m, fm, 1.7); e.tick()      # 숏은 폭등에 청산
    assert kinds(e)[-1] == "LIQ" and e.s.cash_u() >= 0


def test_05_shutdown(tmp_path):
    """포지션 보유 중 서버 종료: 멈춘 동안의 가격 경로를 빠짐없이 확인하고, 끊긴 주문은 소급 체결하지 않는다"""
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    e, m, fm, sf = opened(tmp_path / "a"); en = e.position()["entry"]; t = m.t
    fm.shock[t + 3600] = en * .80; fm.shock[t + 3720] = en * 1.05; m.t += 5 * 3600      # 꺼져 있는 동안 급락 후 회복
    e2 = FutEngine(FutStore(str(tmp_path / "a/g1.db")), m, fm, G1, 86400, Safety(str(tmp_path / "a/safety.db"), m.now), "G"); e2.tick()
    r = e2.s.q("SELECT * FROM ledger WHERE kind='STOP'"); assert len(r) == 1 and t + 3600 <= r[0]["ts"] <= t + 3800      # 회복했어도 손절이 먼저
    e, m, fm, sf = eng(tmp_path / "b")
    def die(s): raise KeyboardInterrupt
    fm.wait = die
    with pytest.raises(KeyboardInterrupt): e.tick()
    assert len(e.open_orders()) == 1 and not e.position()
    fm.wait = lambda s: None; m.t += 900
    e2 = FutEngine(FutStore(str(tmp_path / "b/g1.db")), m, fm, G1, 86400, sf, "G"); e2.tick()
    assert not e2.position() and not e2.open_orders() and sf.last("reconcile", "G")


def test_06_stop_during_order(tmp_path):
    """주문 처리 중 긴급 정지: 기록된 진입 주문이 체결되지 않고 거부된다"""
    e, m, fm, sf = eng(tmp_path); hit = []
    fm.wait = lambda s: hit.append(1)
    sf.probes = [lambda: [("stop", "gh1", "GitHub 화면")] if hit else []]
    e.tick(); assert hit and not e.position() and sf.state() == "stop"
    assert e.s.q("SELECT status FROM orders ORDER BY id DESC LIMIT 1")[0]["status"] == "REJECTED"
    m.t += C.BAR; n = e.s.one("SELECT COUNT(*) FROM orders"); e.tick(); assert e.s.one("SELECT COUNT(*) FROM orders") == n


def test_07_duplicates(tmp_path):
    """중복 요청: 같은 주문·명령·확인번호는 한 번만 처리된다"""
    e, m, fm, sf = opened(tmp_path); k = e.s.q("SELECT key FROM orders LIMIT 1")[0]["key"]
    for _ in range(3): e.tick()
    assert not e._order(k, "LONG", []) and kinds(e).count("OPEN") == 1
    assert sf.command("pause", "c1", "시험")[0] and not sf.command("pause", "c1", "시험")[0]
    sf.command("resume", "c2", "시험"); sf.command("pause", "c1", "시험"); assert sf.state() == "run"      # 오래된 명령 재전송 무시


def _proc(p, t):
    m = Replay(BARS); m.extra_slip = 0.0; m.t = t
    e = FutEngine(FutStore(p + "/g1.db"), m, FutReplay(m, ROWS, FUND), G1, 86400, Safety(p + "/safety.db", m.now), "G")
    try: e.tick()
    except (sqlite3.IntegrityError, sqlite3.OperationalError): pass


def test_08_simultaneous(tmp_path):
    """동시 실행: 여러 프로그램이 같은 계좌를 처리해도 진입은 한 번뿐이고 원장이 깨지지 않는다"""
    e, m, fm, sf = eng(tmp_path); e.s.db.close(); sf.db.close()
    P = [mp.Process(target=_proc, args=(str(tmp_path), m.t)) for _ in range(5)]
    [x.start() for x in P]; [x.join() for x in P]
    s = FutStore(str(tmp_path / "g1.db")); assert s.one("SELECT COUNT(*) FROM ledger WHERE kind='OPEN'") == 1 and s.verify()
    assert Safety(str(tmp_path / "safety.db"), m.now).verify()


def test_09_corruption(tmp_path):
    """DB 손상: 백업으로 복구하고, 백업도 없으면 새로 시작하지 않고 멈춘다. 다른 계좌는 계속 작동한다"""
    h, m = fhub(tmp_path); h.run(); m.t += 60; h.run(); base = h.safety.state(); assert base == "run"
    def wreck(f):
        with open(tmp_path / f, "r+b") as g: g.seek(100); g.write(os.urandom(4000))
    wreck("g1.db"); wreck("safety.db")
    h2, m2 = fhub(tmp_path); m2.t = m.t + 60; h2.run()
    assert h2.fut["G"].s.verify() and h2.fut["G"].s.one("SELECT COUNT(*) FROM ledger") == 1 and h2.safety.state() == "stop"      # 안전 기록이 손상됐으면 멈춘 채 복구
    wreck("h1.db"); os.remove(tmp_path / "h1.db.bak"); wreck("safety.db"); os.remove(tmp_path / "safety.db.bak")
    h3, m3 = fhub(tmp_path); m3.t = m.t + 120; h3.run()
    assert "H" in h3.fut_err and "G" in h3.fut and h3.safety.state() == "lock"
    with pytest.raises(SafetyBlock): h3.safety.check("A", {"entry": True, "key": "x"}, h3.bench)
    assert [x for x in h3.health() if x["id"] == "safety"][0]["state"] == "bad"


def test_10_missing_price(tmp_path):
    """시세 누락·오래된 시세·시계 오차·거래소 간 불일치: 새 주문이 나가지 않는다"""
    for i, k in enumerate(("mark", "book", "bars", "fx", "cross")):
        (tmp_path / k).mkdir(); e, m, fm, sf = eng(tmp_path / k); fm.fail = {k}
        assert e.tick() == "paused" and not e.position(), k
        fm.fail = set(); m.t += 60; e.tick()      # 회복 뒤에도 끊긴 진입을 소급하지 않거나, 판단 전이었다면 정상 판단
        assert kinds(e).count("OPEN") <= 1
    for k, f in (("age", lambda fm: setattr(fm, "age", 999)), ("clock", lambda fm: setattr(fm, "age", -999)), ("gap", lambda fm: setattr(fm, "gap", .05))):
        (tmp_path / k).mkdir(); e, m, fm, sf = eng(tmp_path / k); f(fm); e.tick(); assert not e.position(), k
    (tmp_path / "p").mkdir(); e, m, fm, sf = opened(tmp_path / "p"); fm.fail = {"path"}; m.t += 2 * 3600
    assert e.tick() == "paused" and sf.last("blind", "G")      # 포지션 위험을 확인 못 하면 알린다


def test_11_unauthorized(tmp_path, monkeypatch):
    """미등록 텔레그램 명령: 실행도 답장도 하지 않고 보안 기록을 남긴다"""
    h, m = fhub(tmp_path, monkeypatch, bot=True); tg(h, []); h.run()
    s = tg(h, ["/stop", "/resume", "/close", "확인 123456"], uid="999", start=400); m.t += 60; h.run()
    assert h.safety.state() == "run" and not [x for x in s if x[0] == "999"]
    assert h.safety.last("intruder") and any("미등록 접근 차단" in t for _, t in s) and "999" not in h.safety.last("intruder")["body"]["text"]
    tg(h, ["/stop"], typ="group", start=500); m.t += 60; h.run(); assert h.safety.state() == "run"


def test_12_network(tmp_path, monkeypatch):
    """통신 두절: 최신 정지 상태를 확인할 수 없으면 진입을 막고, 위험을 줄이는 주문만 허용한다"""
    e, m, fm, sf = eng(tmp_path)
    def dead(): raise Unverified("응답 없음")
    sf.probes = [dead]; e.tick(); assert not e.position()
    assert "최신 정지 상태" in e.s.q("SELECT why FROM orders WHERE status='REJECTED'")[0]["why"]
    sf.check("G", {"entry": False, "protective": True, "key": "p"}, e); sf.check("G", {"entry": False, "key": "q"}, e)
    (tmp_path / "h").mkdir(); h, m = fhub(tmp_path / "h", monkeypatch, bot=True); h.bot.call = lambda *a, **k: None
    with pytest.raises(Unverified): h.safety.fresh()


def test_13_restart_after_stop(tmp_path, monkeypatch):
    """긴급 정지 뒤 재시작: 정지가 유지되고, 안전 기록이 사라지면 잠긴다"""
    h, m = fhub(tmp_path, monkeypatch, bot=True); tg(h, []); h.run()
    s = tg(h, ["/stop"], start=200); m.t += 60; h.run()
    assert "다시 읽어 확인한 상태: 자동매매 전체 중지" in s[0][1]
    n = {k: e.s.one("SELECT COUNT(*) FROM trades") for k, _, e in h.all}
    for j in range(1, 4):
        h2, m2 = fhub(tmp_path, monkeypatch, bot=True); tg(h2, []); m2.t = m.t + j * C.BAR; h2.run()
        assert h2.safety.state() == "stop" and {k: e.s.one("SELECT COUNT(*) FROM trades") for k, _, e in h2.all} == n
    for f in ("safety.db", "safety.db.bak"): os.remove(tmp_path / f)
    h3, m3 = fhub(tmp_path, monkeypatch, k=BARS[-190][0], bot=True); tg(h3, []); h3.run()
    assert h3.safety.state() == "lock" and {k: e.s.one("SELECT COUNT(*) FROM trades") for k, _, e in h3.all} == n


def test_14_bypass_capital(tmp_path):
    """자본 제한 우회: 빚·추가 입금·공매도·물타기·기록 수정은 DB가 직접 거부한다"""
    s = Store(str(tmp_path / "t.db")); T = dict(ts=1, version="v", price=1, ref_price=1, fee_cent=0, pnl_cent=None, reasons="[]")
    for name, x in (("no-debt", dict(side="BUY", sat=10, d_cent=-C.START_KRW * 300)), ("no-short", dict(side="SELL", sat=-10, d_cent=5)), ("no-deposit", dict(side="BUY", sat=10, d_cent=500)), ("no-deposit", dict(side="DEPOSIT", sat=0, d_cent=500))):
        with pytest.raises(sqlite3.IntegrityError, match=name): s.add_trade(key=name + x["side"], **T, **x)
    e, m, fm, sf = opened(tmp_path); L = dict(ts=m.t, dir=1, version="g1", sat=10000, price=1e4, ref_price=1e4, fee_u=0, pnl_u=None, fx=1400, frac=1, reasons="{}")
    bad = {"no-topup": dict(kind="DEPOSIT", d_u=100, margin_u=None, lev=None, stop=None), "no-debt": dict(kind="FUND", d_u=-10**12, margin_u=None, lev=None, stop=None), "no-averaging": dict(kind="OPEN", d_u=-1, margin_u=10, lev=2, stop=1), "bad-kind": dict(kind="WITHDRAW", d_u=-5, margin_u=None, lev=None, stop=None)}
    for n, x in bad.items():
        with pytest.raises(sqlite3.IntegrityError): e.s.add(key=n, **L, **x)
    for q in ("UPDATE ledger SET d_u=1", "DELETE FROM ledger", "UPDATE orders SET status='x'"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"): e.s.db.execute(q)
    for q in ("UPDATE log SET body='{}'", "DELETE FROM log"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"): sf.db.execute(q)
    fm.shock[m.t + 60] = 1e-3; m.t += 120; e.tick()      # 닫힌 뒤 한도 밖 레버리지로 직접 기록 시도
    with pytest.raises(sqlite3.IntegrityError, match="bad-open"): e.s.add(key="lev", **L, kind="OPEN", d_u=-1, margin_u=10, lev=10, stop=1)


def test_15_exceed_limits(tmp_path):
    """소유자 한도 초과: 레버리지·노출·증거금·청산 거리·손절 손실이 한도를 넘는 주문을 모두 거부한다"""
    e, m, fm, sf = eng(tmp_path); px = fm.mark()[0]; sf.check("G", order(e, m), e)      # 한도 안이면 통과
    for w, x in (("레버리지", dict(lev=5, margin=40)), ("노출", dict(notional=400, margin=200, cost=201)), ("보유 현금보다", dict(cost=351)), ("증거금 ", dict(notional=300, margin=300, lev=1, cost=301)), ("맞지 않음", dict(margin=30)),
                 ("청산가까지", dict(liq=px * .9)), ("손절선", dict(stop=px * 1.01)), ("손절 예상", dict(stop=px * .90)), ("필수 분석", dict(missing="뉴스 분석가")), ("마크 가격", dict(mark_gap=.02))):
        with pytest.raises(SafetyBlock, match=w): sf.check("G", order(e, m, key=w, **x), e)
    for k in ("liq", "stop", "equity", "spread", "krw"):      # 값이 빠지거나 숫자가 아니면 차단
        o = order(e, m, key="none" + k); del o[k]
        with pytest.raises(SafetyBlock): sf.check("G", o, e)
        with pytest.raises(SafetyBlock): sf.check("G", order(e, m, key="nan" + k, **{k: float("nan")}), e)
    L = json.load(open(LIMITS)); L["futures"]["leverage_max"] = 50; p = str(tmp_path / "l.json"); json.dump(L, open(p, "w"))
    with pytest.raises(ValueError): load_limits(p)
    for q in (p, str(tmp_path / "none.json")):
        s2 = Safety(str(tmp_path / f"s{len(q)}.db"), m.now, q); assert s2.L is None
        with pytest.raises(SafetyBlock, match="안전 한도"): s2.check("G", order(e, m), e)


def test_16_loss_limits(tmp_path):
    """손실 한도: 주의 단계는 크기를 절반으로, 중지 단계는 진입을 막고 소유자 승인 뒤에만 풀린다"""
    e, m, fm, sf = eng(tmp_path)
    sf.review("G", card(day_pnl=-20_000), True); assert sf.cap("G", e, True) == .5 and sf.account("G")[0] == "ok"
    sf.review("G", card(day_pnl=-31_000), True); assert sf.account("G")[0] == "hold"
    sf.command("resume", "r", "시험"); assert sf.account("G")[0] == "hold"      # 하루 손실은 당일에는 승인해도 풀리지 않음
    m.t += 86400; assert sf.account("G")[0] == "ok"
    sf.review("G", card(streak=5), True); assert sf.account("G")[0] == "hold"; m.t += 60; sf.command("resume", "r2", "시험"); assert sf.account("G")[0] == "ok"
    sf.review("G", card(value=400_000), True); sf.command("resume", "r3", "시험"); assert sf.account("G")[0] == "hold"      # 누적 손실은 한도 파일을 바꿔야 풀림
    c = sf.review("E", card(value=100_000), False, True); assert c["state"] == "ok"      # 단순 보유는 비교 기준
    (tmp_path / "b").mkdir(); e, m, fm, sf = opened(tmp_path / "b"); sf.command("stop", "s", "시험"); shock(e, m, fm, .85); e.tick(); assert kinds(e)[-1] == "STOP"      # 정지 중에도 보호 손절 유지


def test_17_lock_and_channels(tmp_path):
    """잠금과 권한: 에이전트나 텔레그램은 잠금을 풀 수 없고, 한도를 바꾸는 기능 자체가 없다"""
    sf = Safety(str(tmp_path / "s.db"), lambda: 1000.0); sf.command("lock", "1", "텔레그램")
    for i, a in enumerate(("resume", "unlock", "pause")): assert not sf.command(a, f"x{i}", "텔레그램")[0] and sf.state() == "lock"
    assert sf.command("unlock", "2", "GitHub 화면")[0] and sf.state() == "stop"
    src = "".join(open(os.path.join(ROOT, d, f), encoding="utf-8").read() for d in ("nexus", "futures", "trader") for f in os.listdir(os.path.join(ROOT, d)) if f.endswith(".py"))
    assert "limits.json" not in src.replace("safety/limits.json에서 소유자만", "").replace("limits.json까지 바꿔야", "") and ".L[" in src and "safety.L =" not in src


def test_18_tampered_ledger(tmp_path):
    """잔고 불일치: 원장이 지난 실행 기록과 다르면 그 계좌를 멈춘다"""
    e, m, fm, sf = opened(tmp_path); e.tick(); e.s.db.close()
    d = sqlite3.connect(tmp_path / "g1.db"); d.execute("DROP TRIGGER no_DELETE_ledger"); d.execute("DELETE FROM ledger WHERE kind='OPEN'"); d.commit(); d.close()
    e2 = FutEngine(FutStore(str(tmp_path / "g1.db")), m, fm, G1, 86400, sf, "G"); m.t += 60
    assert e2.tick() == "paused" and sf.account("G")[0] == "hold"


def test_19_math(tmp_path):
    """청산가·펀딩·손익 계산이 손으로 푼 값과 같다"""
    # 롱 2배: 진입 100, 1 BTC, 증거금 50, 유지 0.4%, 수수료 0.05% → (100-50)/(1-0.0045)
    assert M.liq_price(1, 100, 10**8, 50, .004) == pytest.approx(50 / .9955) and M.liq_price(-1, 100, 10**8, 50, .004) == pytest.approx(150 / 1.0045)
    assert M.funding(1, 10**8, 100, .0001) == pytest.approx(-.01) and M.funding(-1, 10**8, 100, .0001) == pytest.approx(.01) and M.upl(-1, 100, 90, 2 * 10**8) == 20
    e, m, fm, sf = opened(tmp_path); p = e.position(); m.t += 9 * 3600; e.tick(); q = e.s.q("SELECT * FROM ledger WHERE kind='FUND'"); assert len(q) >= 1 and all(r["ts"] % 28800 == 0 for r in q)
    r = q[0]; assert r["d_u"] == round(-p["sat"] / 1e8 * r["price"] * json.loads(r["reasons"])["rate"] * 1e6)
    dep = e.s.q("SELECT * FROM ledger WHERE id=1")[0]; assert dep["d_u"] == math.floor(500_000 / 1.0005 / 1400.5 * 1e6)
    paid = sum(x["d_u"] for x in q if x["d_u"] < 0)
    if e.position(): assert e.position()["margin"] == p["margin0"] + paid      # 받은 펀딩으로 증거금을 늘리지 않는다


def test_20_engine_matches_backtest(tmp_path):
    """실시간 엔진과 과거 검증이 같은 자료에서 같은 방향으로 진입한다"""
    a = len(F) - 420; m = Replay(BARS); m.extra_slip = 0.0; m.t = F.t[a] + 30; L = load_limits()[0]["futures"]
    sf = Safety(str(tmp_path / "s.db"), m.now); e = FutEngine(FutStore(str(tmp_path / "g1.db")), m, FutReplay(m, ROWS, FUND), G1, 900 * 86400, sf, "G")
    for i in range(a, len(F) - 1):
        if F.t[i] not in T0: continue
        m.t = F.t[i] + 30; e.tick()
    D = {r["bar_ts"]: r["action"] for r in e.s.q("SELECT * FROM decisions")}
    flat = [t for t, x in D.items() if x in ("LONG", "SHORT", "WAIT")]
    ix = {t: i for i, t in enumerate(F.t)}
    assert flat and all(FS.want(F, ix[t], None, G1["params"])[0] == D[t] for t in flat)      # 최근 1000봉만 써도 전체 자료와 같은 판단
    assert e.s.one("SELECT COUNT(*) FROM ledger WHERE kind='OPEN'") > 3 and e.s.verify()


def test_21_public_endpoints_only():
    """선물 시세 프로그램은 공개 시세 외의 주소를 거부하고, 주문·계좌 코드를 포함하지 않는다"""
    for p in ("trade/order", "account/balance", "account/set-leverage", "asset/withdrawal", "asset/transfer"):
        with pytest.raises(PermissionError): Okx(None)._get(p)
    src = open(os.path.join(ROOT, "futures/market.py"), encoding="utf-8").read()
    assert "OK-ACCESS" not in src and "Request(url, headers=" in src and "data=" not in src


def test_22_eight_accounts_and_exports(tmp_path, monkeypatch):
    """기존 6개 계좌는 그대로이고 선물 2개와 Claude 계좌가 따로 추가된다. 비교표와 텔레그램 답변이 모두 만들어진다"""
    h, m = fhub(tmp_path, monkeypatch, bot=True); s = tg(h, []); assert h.run() == "ok" and h.db.get("last_error") is None, h.db.get("last_error")
    assert [k for k, _, _ in h.accts] == list("ABCDEF") and [k for k, _, _ in h.futs] == ["G", "H"]
    ends = [e.s.meta("end") for _, _, e in h.all]; assert max(ends) - min(ends) < 5
    d = json.loads(json.dumps(h.export())); assert {r["id"] for r in d["versus"]["rows"]} == set("ABCDEFGHI") and d["accounts"].keys() == set("ABCDEF") and d["safety"]["cards"].keys() == set("ABCDEFGHI")
    for c in ("safety", "limits", "exposure", "liquidation", "liquidations", "spot", "futures", "versus", "survival", "ranking", "compare", "positions", "history", "why", "report"):
        assert len(h.talk.answer(c)) > 20, c
    assert h.db.get("last_error") is None
