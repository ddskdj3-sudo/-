"""순수 파이썬 지표. 모든 값 out[i]는 0..i 봉만 사용한다(미래 참조 없음, tests에서 검증)."""
from math import sqrt, log


def sma(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(x, n):
    out, a, e = [None] * len(x), 2 / (n + 1), None
    for i, v in enumerate(x):
        e = v if e is None else e + a * (v - e)
        if i >= n - 1:
            out[i] = e
    return out


def stdev(x, n):
    """구간마다 다시 계산해 누적 오차를 피한다."""
    out = [None] * len(x)
    for i in range(n - 1, len(x)):
        w = x[i - n + 1:i + 1]
        m = sum(w) / n
        out[i] = sqrt(sum((v - m) ** 2 for v in w) / n)
    return out


def rsi(c, n=14):
    out = [None] * len(c)
    g = l = 0.0
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        up, dn = max(d, 0.0), max(-d, 0.0)
        if i <= n:
            g += up / n
            l += dn / n
        else:
            g = (g * (n - 1) + up) / n
            l = (l * (n - 1) + dn) / n
        if i >= n:
            out[i] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
    return out


def macd_hist(c, f=12, s=26, sig=9):
    a, b = ema(c, f), ema(c, s)
    line = [None if y is None else x - y for x, y in zip(a, b)]
    k = next((i for i, v in enumerate(line) if v is not None), len(c))
    sg = [None] * k + ema(line[k:], sig)
    return [None if y is None else x - y for x, y in zip(line, sg)]


def atr(h, l, c, n=14):
    out, a = [None] * len(c), 0.0
    for i in range(len(c)):
        tr = h[i] - l[i] if i == 0 else max(h[i], c[i - 1]) - min(l[i], c[i - 1])
        a = a + tr / n if i < n else (a * (n - 1) + tr) / n
        if i >= n - 1:
            out[i] = a
    return out


def prev_max(x, n):
    """직전 n개 봉(현재 봉 제외)의 최고값 = 저항선."""
    return [None if i < n else max(x[i - n:i]) for i in range(len(x))]


def prev_min(x, n):
    return [None if i < n else min(x[i - n:i]) for i in range(len(x))]


def ann_vol(c, n=60, per_year=2190):
    r = [0.0] + [log(c[i] / c[i - 1]) for i in range(1, len(c))]
    return [None if (v is None or i < n) else v * sqrt(per_year) for i, v in enumerate(stdev(r, n))]
