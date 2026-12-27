from . import config as C


def summary(s, asof=1e18):
    """asof 시점까지의 기록만으로 성과를 계산한다."""
    eq = s.q("SELECT * FROM equity WHERE ts<=? ORDER BY ts", asof)
    cash, sat, fee = s.balance(C.START_KRW * 100, asof)
    done = [r[0] / 100 for r in s.q("SELECT pnl_cent FROM trades WHERE side='SELL' AND ts<=?", asof)]
    out = {"cash": cash / 100, "btc": sat / 1e8, "fees": fee / 100, "n_trades": s.one("SELECT COUNT(*) FROM trades WHERE ts<=?", asof),
           "closed": len(done), "wins": sum(x > 0 for x in done), "win_rate": sum(x > 0 for x in done) / len(done) if done else None}
    buy = s.q("SELECT price,d_cent FROM trades WHERE side='BUY' AND ts<=? ORDER BY id DESC LIMIT 1", asof)
    cost = -buy[0]["d_cent"] / 100 if sat > 0 and buy else 0.0
    out.update(realized=sum(done), unrealized=0.0, avg_price=buy[0]["price"] if sat > 0 and buy else None,
               week_pnl=0, month_pnl=0, week_base=C.START_KRW, month_base=C.START_KRW)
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
    import time
    base_at = lambda t: next((r["value"] for r in reversed(eq) if r["ts"] < t), C.START_KRW)
    k = time.gmtime(day0 + C.KST)
    wk, mo = base_at(day0 - k.tm_wday * 86400), base_at(day0 - (k.tm_mday - 1) * 86400)
    if sat > 0:
        out["unrealized"] = e["value"] - e["cash"] - cost
    out.update(week_pnl=e["value"] - wk, month_pnl=e["value"] - mo, week_base=wk, month_base=mo)
    return {**out, "ts": e["ts"], "price": e["price"], "value": e["value"], "hold": e["hold"], "ret": e["value"] / C.START_KRW - 1,
            "hold_ret": e["hold"] / C.START_KRW - 1, "mdd": mdd("value"), "hold_mdd": mdd("hold"), "day_pnl": e["value"] - base, "day_base": base}
