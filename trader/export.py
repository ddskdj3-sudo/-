"""대시보드용 JSON 생성."""
import json, time
from . import config as C, strategy as S
from .stats import summary


def snapshot(eng, mode="live"):
    s = eng.s
    now = eng.m.now()
    J = lambda r: json.loads(r["reasons"])
    start, end = s.meta("start"), s.meta("end")
    ev = s.q("SELECT ts,level,kind,msg FROM events ORDER BY id DESC LIMIT 40")
    last = s.one("SELECT MAX(ts) FROM equity")
    pause = s.q("SELECT ts,msg FROM events WHERE kind IN('data_pause','error') ORDER BY id DESC LIMIT 1")
    status = "waiting" if start is None else "finished" if s.meta("finished") else "locked" if eng.mode() == "lock" else "stopped" if eng.halted() else "user_paused" if eng.mode() == "pause" else \
        "paused" if pause and pause[0]["ts"] > (last or 0) else "running"
    eq = s.q("SELECT ts,value,hold FROM equity ORDER BY ts")
    step = max(1, len(eq) // 1500)
    eq = eq[::step] + ([eq[-1]] if eq and (len(eq) - 1) % step else [])
    pos = eng.position()
    if pos:
        bars = [tuple(r) for r in s.q("SELECT * FROM (SELECT ts,o,h,l,c,v FROM candles ORDER BY ts DESC LIMIT 1000) ORDER BY ts")]
        F = S.Features(bars)
        a = F.get("atr", 14)[-1]
        pos = {"price": pos["price"], "ts": pos["ts"], "hard": S.hard_stop(pos, eng.p) if eng.p["hard_stop"] < 1 else None, "trail": pos["peak"] - eng.p["atr_k"] * a if 0 < eng.p.get("atr_k", 0) < 50 else None}
    return {
        "mode": mode, "generated": now, "status": status, "start": start, "end": end, "last_tick": last, "initial": C.START_KRW, "fee_rate": C.FEE,
        "summary": summary(s), "position": pos, "strategy": eng.st,
        "candles": [list(r) for r in s.q("SELECT * FROM (SELECT ts,o,h,l,c,v FROM candles ORDER BY ts DESC LIMIT 600) ORDER BY ts")],
        "equity": [[round(r[0]), round(r[1]), round(r[2])] for r in eq],
        "trades": [{**{k: r[k] for k in ("id", "ts", "side", "version", "price")}, "btc": abs(r["sat"]) / 1e8, "krw": abs(r["d_cent"]) / 100, "fee": r["fee_cent"] / 100,
                    "pnl": None if r["pnl_cent"] is None else r["pnl_cent"] / 100, "reasons": J(r)} for r in s.q("SELECT * FROM trades ORDER BY id DESC")],
        "decisions": [{**{k: r[k] for k in ("ts", "bar_ts", "action", "price", "version")}, "reasons": J(r)} for r in s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 200")],
        "reports": [{"day": r["day"], "ts": r["ts"], "body": r["body"]} for r in s.q("SELECT * FROM reports ORDER BY ts DESC, day DESC")],
        "versions": [{"version": r["version"], "ts": r["ts"], "sha": r["sha"][:12], **{k: json.loads(r["body"]).get(k) for k in ("name", "change_note")}} for r in s.q("SELECT * FROM strategy_versions ORDER BY ts")],
        "events": [dict(r) for r in ev], "chain_ok": s.verify(),
    }
