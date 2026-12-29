"""선물 '공개 시세' 전용 클라이언트. 로그인·주문·계좌·출금 주소는 허용 목록에 없고, API 키를 넣을 곳도 없다.
OKX BTC-USDT 무기한(마크 가격·펀딩·호가·증거금 등급)을 기준으로 쓰고, Kraken 마크 가격으로 교차 확인한다."""
import json, time, urllib.error, urllib.parse, urllib.request
from trader import config as C
from trader.market import DataError

BASE, INST = "https://www.okx.com/api/v5/", "BTC-USDT-SWAP"
CROSS = "https://futures.kraken.com/derivatives/api/v3/tickers/PF_XBTUSD"
ALLOWED = ("public/mark-price", "public/funding-rate", "public/funding-rate-history", "public/position-tiers", "market/books", "market/candles", "market/mark-price-candles", "market/history-mark-price-candles")


class Okx:
    def __init__(self, upbit):
        self.u, self._tier = upbit, None

    def now(self):
        return time.time()

    def wait(self, s):
        time.sleep(s)

    def _http(self, url):
        err = None
        for k in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "btc-paper-trader/1.0"}), timeout=10) as r:
                    return json.loads(r.read())
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                err = e; time.sleep(.6 * 2 ** k)
        raise DataError(f"선물 시세 응답 실패: {type(err).__name__}")

    def _get(self, path, **q):
        if path not in ALLOWED:
            raise PermissionError(f"허용되지 않은 경로: {path}")
        r = self._http(BASE + path + "?" + urllib.parse.urlencode(q))
        if r.get("code") != "0" or not isinstance(r.get("data"), list):
            raise DataError(f"선물 시세 응답 오류({path})")
        time.sleep(.11)     # 공개 API 호출 제한(2초에 20회)보다 느리게
        return r["data"]

    def mark(self):
        x = self._get("public/mark-price", instType="SWAP", instId=INST)[0]
        return float(x["markPx"]), int(x["ts"]) / 1000

    def cross(self):
        return float(self._http(CROSS)["ticker"]["markPrice"])

    def book(self):
        x = self._get("market/books", instId=INST, sz=50)[0]
        f = lambda s: [(float(a[0]), float(a[1]) * .01) for a in x[s]]     # 1계약 = 0.01 BTC
        return {"asks": f("asks"), "bids": f("bids"), "ts": int(x["ts"]) / 1000}

    def bars(self, to=None):
        q = {"after": int(to * 1000)} if to else {}
        return sorted((int(x[0]) // 1000, *(float(v) for v in x[1:5]), float(x[6])) for x in self._get("market/candles", instId=INST, bar="4H", limit=300, **q))

    def path(self, a, b):
        """[a, b) 구간의 마크 가격 [(시각, 고가, 저가, 종가)]과 간격(초). 이틀이 넘는 공백은 15분봉으로 받는다."""
        name, st = ("1m", 60) if b - a <= 2 * 86400 else ("15m", 900)
        D, end = {}, b
        for _ in range(60):
            src = "market/mark-price-candles" if self.now() - end < 86400 else "market/history-mark-price-candles"
            R = self._get(src, instId=INST, bar=name, limit=100, after=int(end * 1000))
            if not R:
                break
            for x in R:
                D[int(x[0]) // 1000] = (float(x[2]), float(x[3]), float(x[4]))
            end = min(int(x[0]) // 1000 for x in R)
            if end <= a:
                break
        return [(t, *D[t]) for t in sorted(D) if a <= t < b], st

    def funding(self, a, b):
        return sorted((int(x["fundingTime"]) // 1000, float(x["realizedRate"])) for x in self._get("public/funding-rate-history", instId=INST, limit=100) if a < int(x["fundingTime"]) / 1000 <= b)

    def rate(self):
        x = self._get("public/funding-rate", instId=INST)[0]
        return float(x["fundingRate"]), int(x["fundingTime"]) / 1000

    def tier(self, contracts):
        if self._tier is None:
            self._tier = self._get("public/position-tiers", instType="SWAP", tdMode="isolated", instFamily="BTC-USDT")
        for x in self._tier:
            if float(x["minSz"]) <= contracts <= float(x["maxSz"]):
                return float(x["mmr"]), float(x["maxLever"])
        raise DataError("증거금 등급을 찾을 수 없음")

    def fx(self):
        """업비트 KRW-USDT 호가(매수, 매도)."""
        o = self.u.orderbook("KRW-USDT")
        if self.now() - o["ts"] > C.MAX_TICK_AGE:
            raise DataError("환율(KRW-USDT) 시세가 오래됨")
        return o["bids"][0][0], o["asks"][0][0]


class FutReplay:
    """검증용: 과거 실제 4시간봉을 재생한다. 봉 안의 경로는 시가 → 저가·고가 → 종가로 단순화한다."""

    def __init__(self, base, rows, fund, krw=1400.0):
        self.base, self.fund, self.krw = base, fund, krw
        self.b = {r[0]: r for r in rows}; self.keys = sorted(self.b)
        self.shock = {}        # {시각: 마크 가격} 시험용 급변
        self.fail = set()      # 시험용 장애: mark cross book bars path funding fx
        self.waited, self.gap, self.age = 0, 0.0, 0

    def _chk(self, k):
        if k in self.fail:
            raise DataError(f"시험용 장애: {k}")

    def now(self):
        return self.base.now()

    def wait(self, s):
        self.waited += s

    def _px(self, t):
        k = [x for x in self.shock if x <= t]
        if k:
            return self.shock[max(k)]
        r = self.b.get(int(t // C.BAR * C.BAR))
        if not r:
            raise DataError("해당 시각의 봉 없음")
        return r[1] if t % C.BAR < C.BAR / 2 else r[4]

    def mark(self):
        self._chk("mark"); return self._px(self.now()), self.now() - self.age

    def cross(self):
        self._chk("cross"); return self._px(self.now()) * (1 + self.gap)

    def book(self):
        self._chk("book"); p = self._px(self.now())
        return {"asks": [(p * 1.0001, 1e6)], "bids": [(p * .9999, 1e6)], "ts": self.now()}

    def bars(self, to=None):
        self._chk("bars"); e = min(self.now(), to or 9e18)
        return [self.b[t][:6] for t in [x for x in self.keys if x < e][-300:]]

    def path(self, a, b):
        self._chk("path")
        return [(t, *(lambda p, q: (max(p, q), min(p, q), q))(self._px(t), self._px(min(t + 59, b)))) for t in range(int(a), int(b), 60)], 60

    def funding(self, a, b):
        self._chk("funding")
        return [(t, self.fund.get(t, 1e-4)) for t in range(int(a // 28800 + 1) * 28800, int(b) + 1, 28800)]

    def rate(self):
        return 1e-4, (self.now() // 28800 + 1) * 28800

    def tier(self, n):
        return .004, 100.0

    def fx(self):
        self._chk("fx"); return self.krw - .5, self.krw + .5
