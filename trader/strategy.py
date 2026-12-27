"""전략 정의. 백테스트와 실시간 엔진이 '똑같은' decide()를 사용한다.

decide(F, i, pos, p) -> (action, fraction, reasons)
  - i번째 봉이 '완성된 뒤'에만 호출한다. 체결은 항상 그 이후 가격으로 한다.
  - action: BUY / SELL / HOLD(보유 유지) / WAIT(현금 대기)
  - reasons: [(조건 이름, 충족 여부, 설명)] → 모든 판단 근거로 저장된다.
"""
from . import indicators as I

WARMUP = 620  # 지표 계산에 필요한 최소 완성봉 수


class Features:
    """필요한 지표를 한 번만 계산해 재사용한다."""

    def __init__(self, bars):
        self.t = [b[0] for b in bars]
        self.o, self.h, self.l, self.c, self.v = ([float(b[k]) for b in bars] for k in range(1, 6))
        self._m = {}

    def __len__(self):
        return len(self.c)

    def get(self, name, *a):
        k = (name, a)
        if k not in self._m:
            c, h, l, v = self.c, self.h, self.l, self.v
            self._m[k] = {
                "sma": lambda: I.sma(c, *a), "ema": lambda: I.ema(c, *a), "rsi": lambda: I.rsi(c, *a),
                "std": lambda: I.stdev(c, *a), "macd": lambda: I.macd_hist(c, *a),
                "atr": lambda: I.atr(h, l, c, *a), "hh": lambda: I.prev_max(h, *a),
                "ll": lambda: I.prev_min(l, *a), "volma": lambda: I.sma(v, *a),
                "vol": lambda: I.ann_vol(c, *a),
            }[name]()
        return self._m[k]


def won(x):
    return f"{x:,.0f}원"


def size(F, i, p):
    """변동성 목표 방식: 시장이 거칠수록 적게 산다. 레버리지 없음(최대 95%)."""
    vol = F.get("vol", 60)[i] or 9.9
    return max(0.10, min(0.95, p["target_vol"] / vol)), vol


def entry(F, i, p):
    c, fam, R = F.c[i], p["family"], []
    if fam == "trend":            # 이동평균 추세 + MACD
        f, s, m = F.get("ema", p["fast"])[i], F.get("ema", p["slow"])[i], F.get("macd", 12, 26, 9)[i]
        R += [("이동평균 추세", f > s, f"EMA{p['fast']} {won(f)} / EMA{p['slow']} {won(s)}"),
              ("가격 위치", c > f, f"종가 {won(c)}가 EMA{p['fast']}보다 {'위' if c > f else '아래'}"),
              ("MACD 모멘텀", m > 0, f"MACD 히스토그램 {m:+,.0f}")]
    elif fam == "breakout":       # 저항선 돌파 + 거래량 + 장기추세
        hh, s, vm = F.get("hh", p["look"])[i], F.get("sma", p["slow"])[i], F.get("volma", 30)[i]
        R += [("저항선 돌파", c > hh, f"종가 {won(c)} / 직전 {p['look']}봉 고점 {won(hh)}"),
              ("장기 추세", c > s, f"SMA{p['slow']} {won(s)}보다 {'위' if c > s else '아래'}"),
              ("거래량", F.v[i] > p["volx"] * vm, f"평균 대비 {F.v[i] / vm if vm else 0:.2f}배 (기준 {p['volx']}배)")]
    elif fam == "reversion":      # 상승추세 속 과매도 반등(RSI + 볼린저)
        r, m, sd, s = F.get("rsi", 14)[i], F.get("sma", 20)[i], F.get("std", 20)[i], F.get("sma", p["slow"])[i]
        lo = m - 2 * sd
        R += [("RSI 과매도", r < p["rsi"], f"RSI {r:.1f} (기준 {p['rsi']} 미만)"),
              ("볼린저 하단", c < lo, f"종가 {won(c)} / 하단 {won(lo)}"),
              ("장기 추세", c > s, f"SMA{p['slow']} {won(s)}보다 {'위' if c > s else '아래'}")]
    elif fam == "momentum":       # 시계열 모멘텀
        a, b = c / F.c[i - p["look"]] - 1, c / F.c[i - 3 * p["look"]] - 1
        r = F.get("rsi", 14)[i]
        R += [("중기 모멘텀", a > 0, f"{p['look']}봉 수익률 {a:+.2%}"),
              ("장기 모멘텀", b > 0, f"{3 * p['look']}봉 수익률 {b:+.2%}"),
              ("과열 아님", r < p["hot"], f"RSI {r:.1f} (기준 {p['hot']} 미만)")]
    return R


def exits(F, i, pos, p):
    """하나라도 충족되면 매도."""
    c, fam, R = F.c[i], p["family"], []
    trail = pos["peak"] - p["atr_k"] * F.get("atr", 14)[i]
    if fam == "reversion":
        m, held = F.get("sma", 20)[i], (F.t[i] - pos["ts"]) // 14400
        R += [("평균 회귀 완료", c > m, f"종가 {won(c)} / 20봉 평균 {won(m)}"),
              ("보유 기간 초과", held >= 30, f"{held}봉 보유 (한도 30봉)")]
    else:
        R += [("추적 손절", c < trail, f"종가 {won(c)} / 추적 손절선 {won(trail)}")]
        if fam == "trend":
            f, s = F.get("ema", p["fast"])[i], F.get("ema", p["slow"])[i]
            R += [("추세 이탈", f < s, f"EMA{p['fast']} {won(f)} / EMA{p['slow']} {won(s)}")]
        elif fam == "breakout":
            ll = F.get("ll", p["look"] // 2)[i]
            R += [("지지선 이탈", c < ll, f"종가 {won(c)} / 직전 {p['look'] // 2}봉 저점 {won(ll)}")]
        elif fam == "momentum":
            a = c / F.c[i - p["look"]] - 1
            R += [("모멘텀 소멸", a < 0, f"{p['look']}봉 수익률 {a:+.2%}")]
    return R


def hard_stop(pos, p):
    return pos["price"] * (1 - p["hard_stop"])


def decide(F, i, pos, p):
    if i < WARMUP - 1:
        return "WAIT", 0.0, [("데이터 부족", False, f"완성봉 {i + 1}/{WARMUP}개")]
    if pos:
        R = exits(F, i, pos, p)
        return ("SELL" if any(ok for _, ok, _ in R) else "HOLD"), 0.0, R
    R = entry(F, i, p)
    if all(ok for _, ok, _ in R):
        f, vol = size(F, i, p)
        return "BUY", f, R + [("주문 비중", True, f"연환산 변동성 {vol:.0%} → 자산의 {f:.0%} 투입")]
    return "WAIT", 0.0, R
