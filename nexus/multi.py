"""멀티 에이전트 전략. 기존 v1 계좌와 완전히 분리된 가상 계좌(multi.db)에서만 거래한다."""
from trader import strategy as S
from trader.engine import Engine
from . import tech

LABEL = {"tech": "기술 분석가", "macro": "경제 분석가", "news": "뉴스 분석가", "whale": "고래 분석가", "senti": "심리 분석가"}
MAX_AGE = {"macro": 12 * 3600, "news": 3 * 3600, "whale": 12 * 3600, "senti": 12 * 3600}


def tally(votes, w):
    return sum((votes.get(k) or 0) * x for k, x in w.items())


def rule(F, i, pos, p, votes, risk_ok, risk_why):
    """votes: {agent: +1/0/-1/None}. None은 자료 없음(0점, 화면에 표시)."""
    if i < S.WARMUP - 1:
        return "WAIT", 0.0, [("데이터 부족", False, f"완성봉 {i + 1}/{S.WARMUP}개")]
    t = tally(votes, p["weights"])
    vt = lambda k: "자료 없음" if votes.get(k) is None else f"{votes[k] * p['weights'][k]:+d}점"
    detail = ", ".join(f"{LABEL[k].split()[0]} {vt(k)}" for k in p["weights"])
    if pos:
        trail = pos["peak"] - p["atr_k"] * F.get("atr", 14)[i]
        R = [("추적 손절", F.c[i] < trail, f"종가 {S.won(F.c[i])} / 추적 손절선 {S.won(trail)}"),
             ("기술 분석 부정", votes.get("tech") == -1, f"기술 분석가 {vt('tech')}"), ("투표 합계 악화", t <= p["leave"], f"합계 {t:+d}점 (기준 {p['leave']}점 이하). {detail}")]
        return ("SELL" if any(x[1] for x in R) else "HOLD"), 0.0, R
    R = [("기술 분석 긍정", votes.get("tech") == 1, f"기술 분석가 {vt('tech')}"), ("투표 합계", t >= p["enter"], f"합계 {t:+d}점 (기준 +{p['enter']}점). {detail}"),
         ("위험 관리자 승인", risk_ok, risk_why)]
    if all(x[1] for x in R):
        f, vol = S.size(F, i, p)
        return "BUY", f, R + [("주문 비중", True, f"연환산 변동성 {vol:.0%} → 자산의 {f:.0%} 투입")]
    return "WAIT", 0.0, R


class MultiEngine(Engine):
    acct = "B"
    reports, risk = {}, None   # hub가 매 실행마다 채운다

    def judge(self, F, i, pos, now, Q):
        v = {"tech": tech.vote(F, i) if i >= S.WARMUP - 1 else None}
        for k, age in MAX_AGE.items():
            r = self.reports.get(k)
            v[k] = r["view"] if r and now - r["ts"] <= age else None
        self.votes = v
        gone = [LABEL[k] for k in v if v[k] is None]
        self.missing = ", ".join(gone) if v["tech"] is None or len(gone) >= 3 else ""   # 핵심 자료가 없으면 안전 엔진이 매수를 막는다
        ok, why = self.verdict = self.risk(self, F, i, now, Q)
        return rule(F, i, pos, self.p, v, ok, why)


def risk_check(eng, F, i, now, Q):
    """위험 관리자의 독립 심사(신규 매수만 거부 가능). 하나라도 걸리면 거부한다."""
    from trader.stats import summary
    m, bad = summary(eng.s), []
    vol = F.get("vol", 12)
    past = sorted(x for x in vol[max(0, i - 180):i] if x)
    med = past[len(past) // 2] if past else None
    if med and vol[i] > 2.5 * med:
        bad.append(f"최근 2일 변동성이 30일 중앙값의 {vol[i] / med:.1f}배")
    if m["mdd"] > 0.15:
        bad.append(f"최대 낙폭 {m['mdd']:.1%}가 한도 15% 초과")
    if Q["ask"] / Q["bid"] - 1 > 0.003:
        bad.append(f"호가 차이 {Q['ask'] / Q['bid'] - 1:.2%}가 한도 0.30% 초과")
    if now - (F.t[i] + 14400) > 3 * 3600:
        bad.append("판단 근거가 된 봉이 완성된 지 3시간 초과")
    last = eng.s.q("SELECT ts,pnl_cent FROM trades WHERE side='SELL' ORDER BY id DESC LIMIT 3")
    if len(last) == 3 and all(r["pnl_cent"] < 0 for r in last) and now - last[0]["ts"] < 3 * 86400:
        bad.append("3연속 손실 후 3일 휴식")
    return (not bad), ("; ".join(bad) if bad else "변동성, 낙폭, 호가, 자료 최신성 모두 한도 이내")
