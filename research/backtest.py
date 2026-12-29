"""백테스트: i봉 종가로 판단 → i+1봉 시가에 체결(미래 참조 없음). 비상 손절은 봉 저가로 보수적으로 검사."""
import csv, math, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from trader import strategy as S

FEE, SLIP, START = 0.0005, 0.0006, 500_000.0  # 수수료 0.05%, 편도 스프레드+슬리피지 0.06%
DATA = os.path.join(os.path.dirname(__file__), "..", "data", "upbit_krw_btc_4h.csv")


def load(path=DATA):
    with open(path) as f:
        return [(int(r["ts"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))) for r in csv.DictReader(f)]


def run(F, p, a, b, fee=FEE, slip=SLIP, detail=False, decide=None, fill=None):
    """[a, b) 구간. 구간 시작은 항상 현금, 마지막은 종가로 평가.
    decide: 다른 판단 함수, fill: i봉에서의 체결 기준가 목록(실행 지연 시험용, 기본은 시가)."""
    decide = decide or S.decide
    cash, btc, pos, order = START, 0.0, None, None
    eq, trades, fees, bars_in, want = [], [], 0.0, 0, []
    for i in range(a, b):
        o = fill[i] if fill else F.o[i]
        def sell(px, why):
            nonlocal cash, btc, pos, fees
            g = btc * px * (1 - slip); fe = g * fee
            cash += g - fe; fees += fe
            trades.append((pos["ts"], F.t[i], (g - fe) / pos["cost"] - 1, why, g - fe - pos["cost"]))
            btc, pos = 0.0, None
        if order:
            act, frac = order
            if act == "BUY":
                spend = cash * frac; px = o * (1 + slip); fe = spend * fee / (1 + fee)
                btc = (spend - fe) / px; cash -= spend; fees += fe
                pos = {"price": px, "peak": o, "ts": F.t[i], "cost": spend}
            else:
                sell(o, "signal")
            order = None
        if pos:
            bars_in += 1
            st = S.hard_stop(pos, p)
            if F.l[i] <= st:
                sell(min(o, st), "hard_stop")
            else:
                pos["peak"] = max(pos["peak"], F.c[i])
        eq.append(cash + btc * F.c[i])
        act, frac, _ = decide(F, i, pos, p)
        if act in ("BUY", "SELL"):
            order = (act, frac)
        want.append(act in ("BUY", "HOLD"))   # 이 봉이 끝난 뒤 보유하려는 상태
    m = metrics(eq); m.update(trades=len(trades), fees=fees, exposure=bars_in / (b - a),
        win=sum(t[2] > 0 for t in trades) / len(trades) if trades else 0.0)
    if detail:
        m.update(eq=eq, list=trades, want=want)
    return m


def metrics(eq):
    pk, dd = START, 0.0
    r, prev = [], START
    for e in eq:
        pk = max(pk, e); dd = max(dd, 1 - e / pk); r.append(e / prev - 1); prev = e
    mu = sum(r) / len(r); sd = math.sqrt(sum((x - mu) ** 2 for x in r) / len(r))
    return {"ret": eq[-1] / START - 1, "mdd": dd, "sharpe": mu / sd * math.sqrt(2190) if sd else 0.0}


def hold(F, a, b, fee=FEE, slip=SLIP):
    q = START / (1 + fee) / (F.o[a] * (1 + slip))
    eq = [q * F.c[i] for i in range(a, b)]
    return {**metrics(eq), "eq": eq}
