import os
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MARKET = "KRW-BTC"
BAR = 14400                    # 4시간봉
START_KRW = 500_000            # 가상 원금
DURATION = 30 * 86400          # 실험 기간
FEE = 0.0005                   # 업비트 KRW 마켓 일반 주문 0.05%
LATENCY_SLIP = 0.0002          # 실제 호가 체결가에 추가로 불리하게 적용하는 지연 비용
MIN_ORDER = 5_000              # 업비트 KRW 최소 주문금액
MAX_TICK_AGE = 180             # 시세가 이보다 오래되면 매매 중지(초)
MAX_SPREAD = 0.01
SNAPSHOT_EVERY = 300           # 자산 기록 최소 간격(초)
KST = 9 * 3600
REPORT_HOUR = 22               # 일일 보고 KST
DB = os.environ.get("TRADER_DB", os.path.join(ROOT, "state", "trader.db"))
