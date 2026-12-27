"""기술 분석 점수. 백테스트와 실시간이 같은 함수를 사용한다."""
from bisect import bisect_right
from trader import indicators as I


def daily(F):
    """완성된 UTC 일봉(한국시간 09시 기준)만 만든다."""
    if "_d" not in F._m:
        ix = [i for i, t in enumerate(F.t) if t % 86400 == 72000]
        c = [F.c[i] for i in ix]
        F._m["_d"] = (ix, c, I.sma(c, 20), I.rsi(c, 14))
    return F._m["_d"]


def checks(F, i):
    c = F.c[i]
    e20, e50, m, r = F.get("ema", 20)[i], F.get("ema", 50)[i], F.get("macd", 12, 26, 9)[i], F.get("rsi", 14)[i]
    ix, dc, ds, _ = daily(F)
    k = bisect_right(ix, i) - 1
    d, s = dc[k], ds[k]
    return [("4시간 이동평균 배열", e20 > e50, f"EMA20 {e20:,.0f}원, EMA50 {e50:,.0f}원"), ("4시간 가격 위치", c > e50, f"종가 {c:,.0f}원"),
            ("4시간 MACD", m > 0, f"히스토그램 {m:+,.0f}"), ("4시간 RSI", 50 < r < 75, f"RSI {r:.1f} (기준 50~75)"),
            ("일봉 추세", d > s, f"일봉 종가 {d:,.0f}원, 20일 평균 {s:,.0f}원")]


def vote(F, i):
    n = sum(x[1] for x in checks(F, i))
    return 1 if n >= 4 else -1 if n <= 1 else 0
