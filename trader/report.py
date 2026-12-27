"""매일 22시(KST) 한국어 보고서. 문장은 저장된 기록에서 규칙으로 생성하며, 제안은 자동 적용하지 않는다."""
import json, time
from collections import Counter
from . import config as C
from .stats import summary

ACT = {"BUY": "매수", "SELL": "매도", "HOLD": "보유 유지", "WAIT": "현금 대기"}
won = lambda x: f"{x:,.0f}원"
swon = lambda x: f"{x:+,.0f}원"
kst = lambda t, f="%m-%d %H:%M": time.strftime(f, time.gmtime(t + C.KST))


def build(s, st, day, asof, now):
    m = summary(s, asof)
    d0 = (asof + C.KST) // 86400 * 86400 - C.KST if day != "최종" else 0
    tr = s.q("SELECT * FROM trades WHERE ts>=? AND ts<=? ORDER BY id", d0, asof)
    de = s.q("SELECT * FROM decisions WHERE ts>=? AND ts<=? ORDER BY id", d0, asof)
    alls = s.q("SELECT * FROM decisions WHERE ts<=? ORDER BY id", asof)
    L = [f"# 가상매매 {'최종' if day == '최종' else '일일'} 보고 · {day}", "",
         "> **모의투자입니다.** 실제 돈은 사용하지 않았습니다.", "", f"기준 시각 {kst(asof, '%Y-%m-%d %H:%M')} KST · 전략 {st['version']} {st['name']}", ""]
    if now - asof > 60:
        L += [f"※ 실행이 지연되어 {kst(now)}에 작성했고, {kst(asof)}까지의 기록만 사용했습니다.", ""]
    if m["ts"] and asof - m["ts"] > 7200:
        L += [f"※ 마지막 자산 기록이 {kst(m['ts'])}입니다. 그 뒤로 시세 공백이 있었습니다.", ""]
    L += ["| 항목 | 값 |", "|---|---|", f"| 총자산 | {won(m['value'])} |", f"| 오늘 손익 | {swon(m['day_pnl'])} ({m['day_pnl'] / m['day_base']:+.2%}) |",
          f"| 누적 수익률 | {m['ret']:+.2%} |", f"| 비트코인 단순보유 | {m['hold_ret']:+.2%} |", f"| 단순보유와의 차이 | {(m['ret'] - m['hold_ret']) * 100:+.2f}%p |",
          f"| 최대 낙폭 | {m['mdd']:.2%} (단순보유 {m['hold_mdd']:.2%}) |",
          f"| 거래 횟수 | {'전체' if day == '최종' else '오늘'} {len(tr)}회 / 누적 {m['n_trades']}회 |", f"| 누적 수수료 | {won(m['fees'])} |", "", "## 매매 판단과 이유", ""]
    for r in tr:
        w = "; ".join(x[2] for x in json.loads(r["reasons"]) if x[1])
        p = f", 손익 {swon(r['pnl_cent'] / 100)}" if r["pnl_cent"] is not None else ""
        L.append(f"- **{kst(r['ts'])} {ACT[r['side']]}** {won(r['price'])}{p}. {w}")
    if not tr:
        L.append("- 거래가 없었습니다.")
    for r in (de if day != "최종" else de[-6:]):
        if r["action"] in ("WAIT", "HOLD"):
            rs = json.loads(r["reasons"])
            w = "; ".join(f"{x[0]} 미충족({x[2]})" for x in rs if not x[1]) if r["action"] == "WAIT" else "매도 조건 없음"
            L.append(f"- {kst(r['ts'])} {ACT[r['action']]}. {w}")
    L += ["", "## 전략의 약점", ""]
    if m["closed"] < 20:
        L.append(f"- 완료된 거래가 {m['closed']}건뿐이라 실력과 운을 구분할 수 없습니다.")
    waits = [r for r in alls if r["action"] == "WAIT"]
    if waits:
        c = Counter(x[0] for r in waits for x in json.loads(r["reasons"]) if not x[1])
        if c:
            k, n = c.most_common(1)[0]
            L.append(f"- 대기 판단 {len(waits)}회 중 {n}회가 '{k}' 조건에 막혔습니다. 급반등 초입은 놓칠 수 있습니다.")
    if m["ret"] < m["hold_ret"]:
        L.append("- 현재 단순보유보다 뒤처져 있습니다. 상승장에서 현금 비중이 큰 것이 원인일 수 있습니다.")
    bad = s.one("SELECT COUNT(*) FROM events WHERE kind IN('missed','data_pause','error') AND ts<=?", asof)
    if bad:
        L.append(f"- 누락·일시중지·오류 기록이 누적 {bad}건 있습니다.")
    L.append("- 횡보장에서는 돌파 실패로 작은 손절이 반복될 수 있습니다.")
    L += ["", "## 개선 제안 (자동 적용하지 않음)", ""]
    sl = s.q("SELECT price,ref_price,side FROM trades WHERE ts<=?", asof)
    if sl:
        a = sum((r["price"] / r["ref_price"] - 1) * (1 if r["side"] == "BUY" else -1) for r in sl) / len(sl)
        L.append(f"- 실제 체결 비용은 편도 평균 {a:.3%}입니다(백테스트 가정 0.060%). " + ("가정보다 커서 백테스트를 다시 계산할 필요가 있습니다." if a > 0.0006 else "가정 범위 안입니다."))
    L.append("- 30일 결과만 보고 조건을 바꾸면 과최적화가 됩니다. 종료 후 새 버전 후보를 과거 데이터로 다시 검증하는 것을 권합니다.")
    return "\n".join(L) + "\n", {**m, "day": day}
