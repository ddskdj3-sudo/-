"""Claude 전용 가상 계좌. 매매 공식이 없고, 검증된 보고서가 있을 때만 판단을 실행한다. 보고서가 없으면 기다린다.
보호 손절과 안전 엔진 심사는 다른 계좌와 똑같이 적용되며 Claude가 끌 수 없다."""
import json
from trader.engine import Engine
from safety import SafetyBlock

NAME = {"BUY": "매수", "SELL": "매도", "HOLD": "유지"}


class ClaudeEngine(Engine):
    acct = "I"
    report, db = None, None      # hub가 채운다: 검증을 통과한 이번 보고서, 기억 DB

    def position(self):
        p = super().position()
        stop = .08
        if p and self.db:
            k = self.s.one("SELECT key FROM trades WHERE id=?", p["id"]).split(":")[1]
            b = self.db.one("SELECT body FROM reports WHERE cycle=? AND status='accepted'", int(k))
            if b:
                stop = json.loads(b)["decision"]["stop_pct"] / 100
        self.p = {**self.p, "hard_stop": min(stop, .10)}
        return p

    def _decide(self, now, pos, Q):
        r = self.report
        if not r or now > r["expires"] or self.s.one("SELECT 1 FROM decisions WHERE bar_ts=?", r["cycle"]):
            return
        d, act = r["decision"], r["decision"]["action"]
        why = [("Claude의 판단", True, d["summary"]), ("확신도", True, f"{d['confidence']:.0%}")]
        key = f"i1:{r['cycle']}:"
        try:
            if act == "BUY" and pos:
                act, why = "HOLD", why + [("추가 매수", False, "이미 보유 중이라 물타기·추가 매수를 하지 않음")]
            elif act == "BUY":
                why += [("주문 비중", True, f"현금의 {d['size_pct']:g}%"), ("보호 손절", True, f"매수가 대비 -{d['stop_pct']:g}%")]
                if not self._buy(key + "BUY", now, d["size_pct"] / 100, Q, why):
                    act, why = "WAIT", why + [("체결", False, "최소 주문 금액보다 작음")]
            elif act == "SELL" and pos:
                self._sell(key + "SELL", now, pos, Q, why)
            elif not pos:
                act = "WAIT"
        except SafetyBlock as x:
            act, why = "HOLD" if pos else "WAIT", [*why, ("안전 엔진 승인", False, str(x))]
        self.s.add_decision(bar_ts=r["cycle"], ts=now, version=self.st["version"], action=act, price=Q["price"], reasons=json.dumps(why, ensure_ascii=False))
