"""격리마진 무기한 선물의 손익·청산 계산. 실시간 계좌와 과거 검증이 같은 함수를 쓴다.
기준: OKX BTC-USDT 무기한(공개 규칙). 1계약 0.01 BTC, 최소 0.01계약 = 0.0001 BTC, 시장가 수수료 0.05%, 펀딩 8시간."""
import math

FEE, SLIP, LIQ_SLIP = 0.0005, 0.0002, 0.002   # 수수료, 지연 불리, 청산·손절 때 추가 불리
STEP = 10_000                                 # 최소 수량(사토시) = 0.0001 BTC
FUND = 28800


def liq_price(d, entry, sat, margin, mmr):
    """남은 증거금이 유지증거금 + 청산 수수료와 같아지는 마크 가격. d: 롱 +1, 숏 -1"""
    q = sat / 1e8
    return max(0.0, (q * entry - margin) / (q * (1 - mmr - FEE))) if d > 0 else (q * entry + margin) / (q * (1 + mmr + FEE))


def upl(d, entry, px, sat):
    return d * (px - entry) * sat / 1e8


def lots(notional, px):
    return math.floor(notional / px * 1e8 / STEP) * STEP


def funding(d, sat, mark, rate):
    """받으면 +, 내면 -. 비율이 양수면 롱이 숏에게 낸다."""
    return -d * sat / 1e8 * mark * rate


def hit(d, bar, stop, liq):
    """한 구간의 (고가, 저가)에서 먼저 걸린 것으로 볼 사건. 둘 다 걸렸으면 불리하게 강제청산으로 본다."""
    hi, lo = bar
    x = lo if d > 0 else hi
    if (x <= liq) if d > 0 else (x >= liq):
        return "LIQ", x
    if stop and ((x <= stop) if d > 0 else (x >= stop)):
        return "STOP", x
    return None


def bad_fill(d, level, extreme, part=.5):
    """급변 때는 기준가에 체결되지 않는다. 기준가와 그 구간 극단값의 중간에 추가 불리함을 더한다."""
    return (level + (extreme - level) * part) * (1 - d * LIQ_SLIP)


def size(equity, free, px, sd, vol, p, L, cap):
    """주문 금액(USDT). 변동성 목표, 한 번의 손절 손실 한도, 노출·증거금 한도 중 가장 작은 값."""
    lev = min(p["lev"], L["leverage_max"])
    n = min(equity * min(cap, p["target_vol"] / (vol or 9.9)), equity * L["risk_trade"] / sd, free * L["margin_max"] * lev * .995)
    return n, lev
