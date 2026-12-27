import datetime as dt
from backtest import *


def splits(F):
    ix = lambda s: next(i for i, t in enumerate(F.t) if t >= int(dt.datetime.fromisoformat(s + "T00:00:00+00:00").timestamp()))
    return {"train": (ix("2021-04-05"), ix("2024-01-01")), "valid": (ix("2024-01-01"), ix("2025-07-01")), "test": (ix("2025-07-01"), len(F))}
