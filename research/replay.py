"""실제 엔진 코드(tick)를 과거 실제 봉으로 재생한다. 실시간 실험이 아니라 검증용이다."""
import json, os, sys, tempfile
from backtest import load
from trader import config as C
from trader.engine import Engine
from trader.export import snapshot
from trader.market import Replay
from trader.store import Store


def replay(days, db, bars=None):
    bars = bars or load()
    m = Replay(bars); m.extra_slip = 0.0
    e = Engine(Store(db), m, duration=days * 86400)
    a = len(bars) - days * 6
    for b in bars[a:]:
        for off in (30, C.BAR - 30):   # 봉 시작 직후(판단·체결), 끝 직전(평가)
            m.t = b[0] + off
            e.tick()
    return e, a


if __name__ == "__main__":
    days = int(sys.argv[1]); out = sys.argv[2]
    e, a = replay(days, os.path.join(tempfile.mkdtemp(), "r.db"))
    d = snapshot(e, "replay")
    json.dump(d, open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    s = d["summary"]; print({k: s[k] for k in ("value", "ret", "hold_ret", "mdd", "hold_mdd", "n_trades", "win_rate", "fees")}, len(d["reports"]), "reports")
