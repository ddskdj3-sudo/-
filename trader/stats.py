from . import config as C


def summary(s, asof=1e18):
    """asof 시점까지의 기록만으로 성과를 계산한다."""
    eq = s.q("SELECT * FROM equity WHERE ts<=? ORDER BY ts", asof)
    cash, sat, fee = s.balance(C.START_KRW * 100, asof)
    done = [r[0] / 100 for r in s.q("SELECT pnl_cent FROM trades WHERE side='SELL' AND ts<=?", asof)]
    out = {"cash": cash / 100, "btc": sat / 1e8, "fees": fee / 100, "n_trades": s.one("SELECT COUNT(*) FROM trades WHERE ts<=?", asof),
           "closed": len(done), "wins": sum(x > 0 for x in done), "win_rate": sum(x > 0 for x in done) / len(done) if done else None}
    if not eq:
        return {**out, "value": C.START_KRW, "hold": C.START_KRW, "ret": 0, "hold_ret": 0, "mdd": 0, "hold_mdd": 0, "day_pnl": 0, "day_base": C.START_KRW, "price": None, "ts": None}
    def mdd(k):
        pk, dd = C.START_KRW, 0.0
        for r in eq:
            pk = max(pk, r[k]); dd = max(dd, 1 - r[k] / pk)
        return dd
    e = eq[-1]
    day0 = (min(asof, e["ts"]) + C.KST) // 86400 * 86400 - C.KST
    base = next((r["value"] for r in reversed(eq) if r["ts"] < day0), C.START_KRW)
    return {**out, "ts": e["ts"], "price": e["price"], "value": e["value"], "hold": e["hold"], "ret": e["value"] / C.START_KRW - 1,
            "hold_ret": e["hold"] / C.START_KRW - 1, "mdd": mdd("value"), "hold_mdd": mdd("hold"), "day_pnl": e["value"] - base, "day_base": base}
