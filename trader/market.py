"""업비트 '공개 시세' 전용 클라이언트. 주문·계좌 API, API 키, 인증 헤더 코드는 존재하지 않는다."""
import json, time, urllib.error, urllib.parse, urllib.request
from . import config as C

BASE = "https://api.upbit.com/v1/"
ALLOWED = ("ticker", "orderbook", "candles/minutes/240")  # 공개 GET만 허용


class DataError(Exception):
    """시장 데이터를 믿을 수 없음 → 매매 중지."""


def _utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _parse(s):
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%S"))


class Upbit:
    def now(self):
        return time.time()

    def _get(self, path, **q):
        if path not in ALLOWED:
            raise PermissionError(f"허용되지 않은 경로: {path}")
        url, err = BASE + path + "?" + urllib.parse.urlencode(q), None
        for k in range(4):
            try:
                req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "btc-paper-trader/1.0"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    return json.loads(r.read())
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                err = e
                time.sleep(0.6 * 2 ** k)
        raise DataError(f"업비트 응답 실패({path}): {err}")

    def ticker(self):
        t = self._get("ticker", markets=C.MARKET)[0]
        return {"price": float(t["trade_price"]), "ts": t["trade_timestamp"] / 1000}

    def orderbook(self, market=C.MARKET):
        o = self._get("orderbook", markets=market)[0]
        u = o["orderbook_units"]
        return {"ts": o["timestamp"] / 1000, "asks": [(float(x["ask_price"]), float(x["ask_size"])) for x in u],
                "bids": [(float(x["bid_price"]), float(x["bid_size"])) for x in u]}

    def candles(self, count=200, to=None):
        """완성 여부와 무관하게 과거→현재 순으로 반환."""
        q = {"market": C.MARKET, "count": count}
        if to:
            q["to"] = _utc(to)
        r = self._get("candles/minutes/240", **q)
        time.sleep(0.12)
        return sorted((_parse(x["candle_date_time_utc"]), x["opening_price"], x["high_price"], x["low_price"],
                       x["trade_price"], x["candle_acc_trade_volume"]) for x in r)


class Replay:
    """과거 실제 봉을 시간순으로 다시 재생하는 검증용 클라이언트. 현재 시각 이후의 봉은 절대 내주지 않는다."""

    def __init__(self, bars, slip=0.0006):
        self.b, self.slip, self.t = bars, slip, 0
        self.ix = {b[0]: i for i, b in enumerate(bars)}

    def now(self):
        return self.t

    def _bar(self):
        k = int(self.t // C.BAR * C.BAR)
        if k not in self.ix:
            raise DataError("해당 시각의 봉 없음")
        return self.b[self.ix[k]]

    def ticker(self):
        b, off = self._bar(), self.t % C.BAR
        return {"price": b[1] if off < C.BAR / 2 else b[4], "ts": self.t}  # 봉 전반=시가, 후반=종가

    def orderbook(self):
        p = self.ticker()["price"]
        return {"ts": self.t, "asks": [(p * (1 + self.slip), 1e6)], "bids": [(p * (1 - self.slip), 1e6)]}

    def candles(self, count=200, to=None):
        end = min(self.t, to or self.t)
        return [b for b in self.b if b[0] < end][-count:]
