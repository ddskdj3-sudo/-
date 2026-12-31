"""답변과 보고서 문장. 저장된 기록과 방금 받은 시세만 사용하고, 없는 정보는 없다고 답한다."""
import json, time
from trader import config as C, strategy as S
from trader.stats import summary
from safety import STATE
from claude_ai import judge, schema as CX
from . import families as FM, league, memory as MEM
from .agents import INFO, ORDER, important

ACT = {"BUY": "매수", "SELL": "매도", "HOLD": "보유 유지", "WAIT": "현금 대기", "LONG": "롱 진입", "SHORT": "숏 진입", "EXIT": "포지션 종료"}
FK = {"OPEN": "진입", "CLOSE": "종료", "STOP": "보호 손절", "LIQ": "강제청산"}
usd = lambda x: f"{x:,.2f} USDT"
def why_of(r):
    x = json.loads(r["reasons"]); return x["why"] if isinstance(x, dict) else x
won = lambda x: f"{x:,.0f}원"
sw = lambda x: "0원" if round(x) == 0 else f"{x:+,.0f}원"
pc = lambda x: f"{x:+.2%}" if abs(x) >= 5e-5 else "0.00%"
kst = lambda t, f="%m-%d %H:%M": time.strftime(f, time.gmtime(t + C.KST))
ago = lambda s: "방금" if s < 90 else f"{s / 60:.0f}분 전" if s < 5400 else f"{s / 3600:.1f}시간 전"
DOT = {"ok": "🟢", "warn": "🟡", "bad": "🔴", "off": "⚪", "green": "🟢", "yellow": "🟡", "red": "🔴", "gray": "⚪"}


class Talk:
    def __init__(self, hub):
        self.h = hub

    @property
    def accts(self):
        return [(f"{k} {n}", e) for k, n, e in self.h.all]

    def answer(self, it):
        if it is None:
            return "질문을 이해하지 못했습니다. 저장된 거래 기록과 분석으로 답할 수 있는 질문만 처리합니다.\n예: 지금 얼마 벌었어? / 왜 매수를 안 했어? / 서버 정상이야?\n전체 명령은 /start 에서 볼 수 있습니다."
        if self.h.bench.s.meta("start") is None and it not in ("start", "status", "cost"):
            return "아직 실험이 시작되지 않아 답할 기록이 없습니다."
        return getattr(self, "a_" + it)()

    def a_start(self):
        from .bot import COMMANDS
        return "NEXUS AI 모의매매 비서입니다. 실제 돈은 사용하지 않습니다.\n\n" + "\n".join(f"/{c} {d}" for c, d in COMMANDS[1:]) + "\n\n\"왜 아직 매수를 안 했어?\"처럼 평소 말로 물어보셔도 됩니다. 언어 모델이 아니라 규칙으로 답합니다."

    def _pnl(self, title, a, b):
        L = [title]
        for n, e in self.accts:
            m = summary(e.s); v = m[a]; L.append(f"• {n}: {sw(v)} ({pc(v / m[b])})")
        return "\n".join(L + [self._asof()])

    def _asof(self):
        t = self.h.bench.s.one("SELECT MAX(ts) FROM equity")
        return f"\n[모의매매] 기준 시각 {kst(t)} ({ago(self.h.now() - t)})" if t else ""

    def a_balance(self):
        L = ["현재 가상 자산"]
        for n, e in self.accts:
            m = summary(e.s); L.append(f"• {n}: {won(m['value'])} (현금 {won(m['cash'])}, 비트코인 {m['btc']:.8f})")
        return "\n".join(L + [self._asof()])

    def a_profit(self):
        L = ["누적 수익"]
        for n, e in self.accts:
            m = summary(e.s); L.append(f"• {n}: {sw(m['value'] - C.START_KRW)} ({pc(m['ret'])})\n   같은 기간 단순보유 {pc(m['hold_ret'])}")
        return "\n".join(L + [self._asof()])

    def a_today(self): return self._pnl("오늘 손익", "day_pnl", "day_base")
    def a_weekly(self): return self._pnl("이번 주 손익(월요일부터)", "week_pnl", "week_base")
    def a_monthly(self): return self._pnl("이번 달 손익(1일부터)", "month_pnl", "month_base")

    def a_loss(self):
        L = []
        for n, e in self.accts:
            m = summary(e.s)
            if round(m["day_pnl"]) >= 0:
                L.append(f"• {n}: 오늘 손실이 없습니다({sw(m['day_pnl'])})."); continue
            d0 = (self.h.now() + C.KST) // 86400 * 86400 - C.KST
            R = e.s.q("SELECT * FROM trades WHERE side='SELL' AND ts>=?", d0)
            L.append(f"• {n}: 오늘 {sw(m['day_pnl'])}")
            L += [f"   {kst(r['ts'])} 매도 손익 {sw(r['pnl_cent'] / 100)}. " + "; ".join(x[0] for x in why_of(r) if x[1]) for r in R]
            if m["btc"]:
                L.append(f"   보유분 평가손익 {sw(m['unrealized'])} (평균 매수가 {won(m['avg_price'])})")
        return "\n".join(["오늘 손실 원인"] + L + [self._asof()])

    def a_price(self):
        try:
            t = self.h.client.ticker()
        except Exception:
            return "업비트에서 현재 가격을 받지 못했습니다. 오래된 가격을 대신 알려드리지 않습니다."
        return f"비트코인 {won(t['price'])}\n업비트 KRW-BTC, {kst(t['ts'], '%m-%d %H:%M:%S')} 체결"

    def a_positions(self):
        L = ["현재 보유"]
        for n, e in self.accts:
            m, p = summary(e.s), e.position()
            if e.fut:
                i = e.info()["pos"]
                L.append(f"• {n}: " + (self._fpos(i) if i else f"포지션 없음, 가상 잔고 {won(m['value'])}")); continue
            L.append(f"• {n}: 비트코인 {m['btc']:.8f}, 평균 매수가 {won(p['price'])}, 평가손익 {sw(m['unrealized'])}, 비상 손절선 {won(S.hard_stop(p, e.p)) if e.p['hard_stop'] < 1 else '없음'}" if p else f"• {n}: 비트코인 없음, 현금 {won(m['cash'])}")
        return "\n".join(L + [self._asof()])

    def a_history(self):
        L = ["최근 모의매매 기록"]
        for n, e in self.accts:
            R = e.s.q("SELECT * FROM trades ORDER BY id DESC LIMIT 6")
            L.append(f"\n[{n}]" + ("" if R else " 거래 없음"))
            L += [f"• {kst(r['ts'])} {(('롱 ' if r['dir'] > 0 else '숏 ') + FK[r['kind']]) if e.fut else ACT[r['side']]} {won(r['price'])}, {won(abs(r['d_cent']) / 100)}" + (f", 손익 {sw(r['pnl_cent'] / 100)}" if r["pnl_cent"] is not None else "") for r in R]
        return "\n".join(L)

    def a_agents(self):
        R = self.h.reports()
        return "에이전트 분석 상태\n(모두 규칙과 통계로 계산하며 언어 모델을 쓰지 않습니다)\n\n" + "\n\n".join(
            f"{R[k]['no']} {R[k]['name']} [{R[k]['view_label']}] {ago(self.h.now() - R[k]['ts'])}\n{R[k]['summary']}" for k in ORDER if k in R) if R else "아직 에이전트 보고서가 없습니다."

    def a_market(self):
        R = self.h.reports()
        L = ["시장 상황"] + [f"• {R[k]['name']} [{R[k]['view_label']}]: {R[k]['summary']} ({ago(self.h.now() - R[k]['ts'])})" for k in ("tech", "macro", "news", "whale", "senti") if k in R]
        return "\n".join(L + ["\n" + self.a_price(), "앞으로의 가격을 예측한 것이 아닙니다."]) if len(L) > 1 else "아직 시장 분석 기록이 없습니다."

    def a_meeting(self):
        r = self.h.db.q("SELECT body FROM meetings ORDER BY bar_ts DESC LIMIT 1")
        if not r:
            return "아직 회의 기록이 없습니다. 4시간봉이 완성될 때마다 열립니다."
        m = json.loads(r[0]["body"]); f = m["final"]
        L = [f"최근 회의 {kst(m['ts'])}", f"결정: {ACT[f['action']]} (투표 합계 {f['total']:+d}점)", f["summary"], "", "찬성 요인"] + ([f"• {x}" for x in f["pro"]] or ["• 없음"]) + ["반대 요인"] + ([f"• {x}" for x in f["con"]] or ["• 없음"])
        L += ["", f"위험 관리자: {'승인' if f['risk']['ok'] else '거부'}. {f['risk']['why']}"]
        if f.get("bench"):
            L.append(f"기존 전략의 판단: {ACT[f['bench']['action']]}")
        return "\n".join(L + [f"다음 평가: {kst(f['next'])} 이후"])

    def a_news(self):
        R = self.h.db.q("SELECT * FROM news WHERE ts>? ORDER BY ts DESC", self.h.now() - 86400)
        if not R:
            return "최근 24시간 안에 수집된 관련 뉴스가 없습니다."
        top = important(R)[:4]; ids = {r["id"] for r in top}
        rest = [r for r in R if r["id"] not in ids][:8 - len(top)]
        f = lambda r: f"• {r['title']}\n   {r['source']}{'·' + r['also'].replace('|', '·') if r['also'] else ''}, {kst(r['ts'])}\n   {r['link']}"
        return "주요 뉴스(제목 원문)\n" + ("\n[여러 매체 보도 또는 공식 발표]\n" + "\n".join(map(f, top)) + "\n" if top else "") + "\n[최신]\n" + "\n".join(map(f, rest))

    def a_risk(self):
        r = self.h.reports().get("risk")
        return "아직 위험도 분석이 없습니다." if not r else f"위험도 분석 ({ago(self.h.now() - r['ts'])})\n{r['summary']}\n" + "\n".join(f"• {e[0]}: {e[1]} {e[2]}" for e in r["evidence"])

    def a_strategy(self):
        return "현재 전략\n\n" + "\n\n".join(f"[{n}] {e.st['name']} {e.st['version']}\n{e.st['summary']}" for n, e in self.accts)

    def a_why(self):
        L = ["최근 판단 이유"]
        md = self.h.safety.state()
        if md != "run":
            L.append(f"현재 '{STATE[md]}' 상태입니다.")
        for n, e in self.accts:
            r = e.s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 1")
            if r:
                r = r[0]; L.append(f"\n[{n}] {kst(r['ts'])} {ACT[r['action']]}")
                L += [f"{'✓' if x[1] else '✗'} {x[0]}: {x[2]}" for x in json.loads(r["reasons"])]
        return "\n".join(L)

    def a_status(self):
        now = self.h.now()
        rel = self.h.reliability()
        return "시스템 상태\n" + "\n".join(f"{DOT[x['state']]} {x['name']}: {x['detail']}" + (f" ({ago(now - x['ts'])})" if x["ts"] else "") for x in self.h.health()) + f"\n\n최근 24시간 실행 {rel['n']}회, 가장 긴 공백 {rel['gap'] / 60:.0f}분"

    def a_cost(self):
        c = self.h.cost()
        return f"운영 비용\n{c['headline']} (확인 불가 {len(c['unknown'])}개 항목 제외)\n\n" + "\n".join(f"{DOT[x['state']]} {x['name']}: {'확인 불가' if x['cost'] is None else str(x['cost']) + '원'}\n   {x['usage']}" for x in c["items"]) + "\n\n" + c["note"]

    def a_report(self):
        return self.daily(kst(self.h.now(), "%Y-%m-%d"), "현재 시점")

    # ── 순위와 비교 ───────────────────────────────────
    # ── 안전 ─────────────────────────────────────────
    def command(self, act, ok, why, saved):
        """정지·재개 답장. 저장된 상태를 다시 읽은 결과로만 말한다."""
        s = self.h.safety; st = s.state()
        if act.startswith("ask_"):
            w = act[4:]
            if w == "resume" and st == "lock":
                return "잠금 상태라 텔레그램으로는 재개할 수 없습니다.\nGitHub 저장소 → Actions → 긴급 정지 → unlock을 실행한 뒤 다시 /resume 을 보내 주세요."
            L = [f"[안전] {'매매 재개' if w == 'resume' else '보유분 전체 정리'}를 요청하셨습니다. 아직 실행하지 않았습니다.", f"현재 상태: {STATE[st]}"]
            hold = [f"• {k} {c['name']}: {'; '.join(c['why'])}" for k, c in self.h.cards.items() if c["state"] != "ok"]
            pos = [n for n, e in self.accts if e.position() and e.p["family"] != "hold"]
            if w == "resume":
                L += ["중지된 계좌가 있습니다. 원인을 확인해 주세요."] + hold + ["누적 손실·낙폭·청산 횟수로 멈춘 계좌는 재개해도 풀리지 않고, 파산한 계좌는 다시 시작하지 않습니다."] if hold else ["중지된 계좌는 없습니다."]
            else:
                L += [f"대상: {', '.join(pos)}" if pos else "정리할 보유분이 없습니다.", "단순 보유(E) 계좌는 비교 기준이라 정리하지 않습니다."]
            return "\n".join(L + ["", "실행하려면 30분 안에 아래 문장을 그대로 보내 주세요.", f"확인 {why}"])
        if act == "badcode":
            return "확인번호가 맞지 않거나 30분이 지났습니다. 아무것도 바꾸지 않았습니다. /resume 또는 /close 부터 다시 보내 주세요."
        if not ok:
            return f"[안전] 명령을 적용하지 못했습니다.\n이유: {why}\n현재 상태: {STATE[st]}"
        keep = [f"{n}({e.info()['pos']['label'] + ' ' + format(e.info()['pos']['lev'], 'g') + '배' if e.fut else '현물'})" for n, e in self.accts if e.position() and e.p["family"] != "hold"]
        body = {"stop": "자동매매 전체를 중지했습니다. 새 진입과 전략에 따른 매도를 모두 멈춥니다.", "lock": "잠갔습니다. 자동매매 전체를 멈췄고, GitHub 화면에서만 풀 수 있습니다.", "pause": "새 진입을 멈췄습니다. 이미 보유한 것의 손절과 매도는 계속 작동합니다.",
                "resume": "매매를 재개했습니다. 다음 4시간봉부터 판단합니다.", "close": "보유분 정리를 확인했습니다. 이번 실행에서 가상 체결하고 결과를 따로 알려드립니다."}[act]
        L = ["[안전] " + body, f"다시 읽어 확인한 상태: {STATE[st]}"]
        if act in ("stop", "lock", "pause"):
            L += ["대기 중인 진입 주문: 없음(남아 있으면 자동 취소)", "남아 있는 보유분: " + (", ".join(keep) or "없음")]
            if keep and act != "pause":
                L.append("보유분은 팔지 않았습니다. 보호 손절과 청산 감시는 계속합니다. 모두 정리하려면 /close 를 보내 주세요.")
        L.append({True: "영구 저장: 확인됨(재시작·재배포 뒤에도 유지)", False: "주의: 이번 실행에는 적용됐지만 두 번째 저장소에는 저장을 확인하지 못했습니다. GitHub의 '긴급 정지' 화면에서도 한 번 눌러 주세요.", None: "영구 저장: 이 컴퓨터의 안전 기록에 저장됨"}[saved])
        return "\n".join(L)

    def safety_event(self, r):
        b, k = r["body"], r["acct"]
        T = {"command": "상태 변경", "close": "보유분 정리 확인", "warn": "손실·위험 경고", "suspend": "[긴급] 계좌 중지", "bankrupt": "[긴급] 실험 영구 종료", "liquidation": "[긴급] 강제청산", "violation": "한도 초과 주문 차단", "block": "주문 차단", "limits": "안전 한도 변경", "recover": "[긴급] 안전 기록 복구",
             "blind": "[긴급] 위험 확인 불가", "reconcile": "주문 정리", "intruder": "보안: 미등록 접근 차단"}
        st = self.h.safety.state(); L = [f"[안전] {T.get(r['kind'], r['kind'])}", f"시각: {kst(r['ts'], '%Y-%m-%d %H:%M:%S')} KST", b["text"]]
        c = self.h.cards.get(k); ok = st == "run"
        if c:
            L += ["", f"계좌: {k} {c['name']}", f"가상 잔고: {won(c['value'])}", f"손익: 오늘 {pc(c['day'])}, 누적 {pc(c['ret'])}", f"현재 노출: 자산의 {c['exposure']:.0%}", f"위험 단계: {c['level']}"]
            ok = ok and c["state"] == "ok"
        need = {"suspend": "원인을 확인한 뒤 /resume 으로 승인해야 다시 진입합니다" + ("(누적 한도는 limits.json까지 바꿔야 풀림)" if b.get("type") in self.h.safety.HARD else ""), "bankrupt": "없음. 기록은 보존되고 다시 시작하지 않습니다", "limits": "직접 바꾼 것이 아니라면 /lock 을 보내고 GitHub 비밀번호를 바꿔 주세요", "intruder": "없음. 계속되면 BotFather에서 토큰을 다시 발급하세요", "recover": "/safety 로 상태를 확인한 뒤 /resume"}
        return "\n".join(L + [f"새 진입: {'가능' if ok else '중지'}", f"필요한 조치: {need.get(r['kind'], '없음')}"])

    def a_safety(self):
        s = self.h.safety; X = self.h._safety_export()
        L = ["안전 상태", f"{DOT['ok' if X['state'] == 'run' and not X['broken'] else 'warn']} 전체: {X['label']}" + (f" ({X['broken']})" if X["broken"] else ""), f"안전 기록 해시: {'정상' if X['chain_ok'] else '이상'}", ""]
        for k, c in self.h.cards.items():
            L.append(f"{k} {c['name']}: {c['level']}, 오늘 {pc(c['day'])}, 누적 {pc(c['ret'])}, 낙폭 {c['dd']:.1%}, 연속 손실 {c['streak']}회" + (f"\n   {'; '.join(c['why'] or c['warn'])}" if c["why"] or c["warn"] else ""))
        return "\n".join(L + ["", f"차단한 주문 {X['blocks']}건(한도 초과 {X['violations']}건), 강제청산 {X['liquidations']}회", "명령: /pause 새 진입 중지, /stop 전체 중지, /lock 잠금, /close 보유분 정리, /resume 재개"])

    def a_limits(self):
        s = self.h.safety
        if not s.L:
            return f"안전 한도를 읽을 수 없어 모든 새 진입을 막고 있습니다.\n{s.limits_err}"
        L = [f"안전 한도 (버전 {s.L['version']})", "주의 단계는 진입 크기를 절반으로 줄이고, 중지 단계는 새 진입을 막습니다."]
        for t, n in (("spot", "현물 A~F"), ("futures", "선물 G·H")):
            x = s.L[t]; L += ["", f"[{n}] 주의 / 중지"] + [f"• {m}: {x[k][0]:.0%} / {x[k][1]:.0%}" for k, m in (("daily", "하루 손실"), ("total", "누적 손실"), ("drawdown", "고점 대비 낙폭"))] + [f"• 연속 손실: {x['streak'][0]}회 / {x['streak'][1]}회", f"• 최대 노출: 자산의 {x['exposure_max']:.0%}, 하루 진입 {x['entries_day']}회"]
        L += [f"• 레버리지: 최대 {x['leverage_max']}배, 격리마진만", f"• 증거금: 잔고의 {x['margin_max']:.0%}까지, 자동 추가 없음", f"• 한 번의 손절 손실: 자산의 {x['risk_trade']:.1%}까지", f"• 청산가까지 최소 {x['liq_distance_min']:.0%}, {x['liq_exit']:.0%}보다 가까워지면 보호 종료", f"• 휴식: 손실 뒤 {x['cooldown_loss_h']}시간, 강제청산 뒤 {x['cooldown_liq_h']}시간"]
        return "\n".join(L + ["", f"원금의 {s.L['bankrupt']:.0%} 이하가 되면 그 실험은 영구 종료합니다.", "한도는 GitHub의 safety/limits.json에서 소유자만 바꿀 수 있습니다."])

    def _fpos(self, i):
        return f"{i['label']} {i['lev']:g}배, {i['btc']:.4f} BTC, 진입 {i['entry']:,.1f} USDT, 평가손익 {sw(i['upl_krw'])}, 손절선 {i['stop']:,.1f}, 청산가 {i['liq']:,.1f}"

    def a_exposure(self):
        L = ["계좌별 노출", "노출은 가격이 움직일 때 영향을 받는 금액이 자산에서 차지하는 비율입니다."]
        for k, c in self.h.cards.items():
            L.append(f"• {k} {c['name']}: {c['exposure']:.0%} (약 {won(c['exposure'] * c['value'])})")
        return "\n".join(L + [self._asof()])

    def a_liquidation(self):
        L = ["청산 위험", "선물 포지션이 강제청산되는 가격까지 남은 거리입니다."]
        for k, n, e in self.h.futs:
            i = e.info()
            L.append(f"• {k} {n}: " + (f"{self._fpos(i['pos'])}\n   청산가까지 {i['liq_dist']:.1%}" if i["pos"] else "포지션이 없어 청산 위험이 없습니다."))
        return "\n".join(L + ([] if self.h.futs else ["아직 시작한 선물 계좌가 없습니다."]) + ["", "가격이 급변하면 손절선이나 청산가보다 나쁜 가격에 체결되어 증거금보다 더 잃을 수 있습니다."])

    def a_liquidations(self):
        R = self.h.safety.rows("kind='liquidation'", n=10)
        return "\n".join(["강제청산 기록"] + ([f"• {kst(r['ts'])} {r['acct']}: {r['body']['text']}\n   복기: {r['body']['review']['lesson']} 보유 {r['body']['review']['hours']}시간" for r in R] or ["지금까지 강제청산이 없습니다."]))

    def a_spot(self):
        return "\n".join(["현물 계좌"] + [f"• {k} {n}: {won(m['value'])}, 오늘 {pc(m['day_pnl'] / m['day_base'])}, 누적 {pc(m['ret'])}, 낙폭 {m['mdd']:.1%}" for k, n, e in self.h.accts for m in [summary(e.s)]] + [self._asof()])

    def a_futures(self):
        L = ["선물 계좌 (가상, 격리마진)"]
        for k, n, e in self.h.futs:
            m, i = summary(e.s), e.info()
            r = e.s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 1")
            L += ["", f"[{k} {n}] {won(m['value'])} ({usd(i['usdt'])})", f"오늘 {pc(m['day_pnl'] / m['day_base'])}, 누적 {pc(m['ret'])}, 낙폭 {m['mdd']:.1%}", f"수수료 {won(m['fees'])}, 펀딩 {sw(i['funding'])}, 강제청산 {i['liqs']}회", "포지션: " + (self._fpos(i["pos"]) if i["pos"] else "없음")] + ([f"최근 판단: {kst(r[0]['ts'])} {ACT[r[0]['action']]}"] if r else [])
        return "\n".join(L + (["시세는 OKX 비트코인 무기한 공개 자료이며 실제 계좌는 연결하지 않았습니다."] if self.h.futs else ["아직 시작하지 않았습니다."]) + [self._asof()])

    def a_survival(self):
        L = ["계좌 생존 현황", f"자산이 원금의 {self.h.safety.L['bankrupt']:.0%} 이하가 되면 실험을 영구 종료합니다." if self.h.safety.L else ""]
        for r in sorted(league.versus(self.h.all)["rows"], key=lambda r: r["id"]):
            c = self.h.cards.get(r["id"], {})
            L.append(f"• {r['id']} {r['name']}: {'파산' if c.get('state') == 'bankrupt' else '생존'} {r['survive']:.1f}일, 남은 자산 {r['value'] / C.START_KRW:.1%}" + (f", 청산 {r['liqs']}회" if r["fut"] else ""))
        return "\n".join(L)

    def versus(self, short=False):
        T = league.versus(self.h.all)
        if not any(r["fut"] for r in T["rows"]):
            return ["아직 선물 계좌가 시작하지 않았습니다."]
        L = [f"같은 구간 {kst(T['since'])}부터 {T['days']:.1f}일, 원화 기준"]
        for r in T["rows"]:
            L.append(f"{r['id']} {'선물' if r['fut'] else '현물'}: {pc(r['common']['ret'] if r['common'] else 0)}, 낙폭 {r['common']['mdd'] if r['common'] else 0:.1%}" + (f", 청산 {r['liqs']}회, 펀딩 {sw(r['funding'])}, USDT 기준 {pc(r['ret_usdt'] or 0)}" if r["fut"] else ""))
        return L + ([] if short else ["", "선물 수익에는 원화를 USDT로 바꾼 비용과 환율 변화가 들어 있습니다."]) + [T["uncertain"]]

    def a_versus(self):
        return "\n".join(["현물과 선물 비교", ""] + self.versus() + [self._asof()])

    def ftrade(self, k, n, e, r):
        m = summary(e.s, r["ts"] + 1); U = 1e6; q = r["sat"] / 1e8; R = json.loads(r["reasons"])
        L = [f"[선물 알림] 가상 {'롱' if r['dir'] > 0 else '숏'} {FK[r['kind']]}", f"계좌: {k} {n}", f"시각: {kst(r['ts'], '%Y-%m-%d %H:%M:%S')} KST", f"종목: BTC-USDT 무기한(OKX 시세), 격리 {r['lev']:g}배", f"체결가: {r['price']:,.1f} USDT, 수량 {q:.4f} BTC (약 {won(q * r['price'] * r['fx'])})"]
        if r["kind"] == "OPEN":
            L += [f"증거금: {usd(r['margin_u'] / U)}, 자산 대비 노출 {r['frac']:.0%}", f"보호 손절선: {r['stop']:,.1f}, 청산가: {R['liq']:,.1f} (거리 {abs(r['price'] - R['liq']) / r['price']:.0%})", f"손절 때 예상 손실: 약 {won(abs(r['price'] - r['stop']) * q * r['fx'])}. 급변하면 더 커질 수 있습니다", f"수수료: {usd(r['fee_u'] / U)}"]
        else:
            L += [f"순손익: {usd(r['pnl_u'] / U)} (약 {sw(r['pnl_u'] / U * r['fx'])}), 수수료와 펀딩 포함"] + (["잔고를 넘은 손실이 있었습니다. 빚으로 남기지 않고 사고 기록에 적었습니다."] if R.get("short_u") else [])
        c = self.h.cards.get(k)
        return "\n".join(L + ["이유: " + "; ".join(f"{x[0]}({x[2]})" for x in R["why"] if x[1]), f"총자산: {won(m['value'])}, 누적 {pc(m['ret'])}", f"새 진입: {'가능' if self.h.safety.state() == 'run' and (not c or c['state'] == 'ok') else '중지'}"])

    def a_ranking(self):
        T = league.table(self.h.accts)
        L = ["전략 순위 (모의매매, 잠정)", f"같은 시장 조건으로 비교한 공통 구간: {kst(T['since'])}부터 {T['days']:.1f}일", ""]
        for i, r in enumerate(T["rows"], 1):
            L.append(f"{i}. {r['id']} {r['name']} {pc(r['common']['ret'] if r['common'] else 0)} (총자산 {won(r['value'])})")
        return "\n".join(L + ["", T["note"]] + (["", "■ 선물 포함 순위"] + self.versus(True) if self.h.futs else []))

    def a_compare(self):
        L = ["모든 가상 계좌 비교"]
        for r in sorted(league.table(self.h.all)["rows"], key=lambda r: r["id"]):
            L += ["", f"[{r['id']} {r['name']}] {won(r['value'])}, {kst(r['start'])} 시작", f"오늘 {pc(r['day'])}, 주 {pc(r['week'])}, 월 {pc(r['month'])}, 누적 {pc(r['ret'])} (단순보유 {pc(r['hold_ret'])})",
                  f"완료 {r['closed']}건, 승률 {'기록 없음' if r['win_rate'] is None else format(r['win_rate'], '.0%')}, 손익비 {'계산 불가' if r['pf'] is None else r['pf']}, 낙폭 {r['mdd']:.2%}, 수수료 {won(r['fees'])}, 위험 대비 성과 {'20일 뒤부터 계산' if r['sharpe'] is None else r['sharpe']}"]
        return "\n".join(L + [self._asof()])

    def a_drawdown(self):
        return "\n".join(["최대 낙폭(고점 대비 가장 크게 줄었던 비율)"] + [f"• {n}: {summary(e.s)['mdd']:.2%} (같은 기간 단순보유 {summary(e.s)['hold_mdd']:.2%})" for n, e in self.accts] + [self._asof()])

    def a_benchmark(self):
        L = ["비트코인 단순 보유와 비교", "각 계좌가 시작한 시점에 전액을 샀을 때와 비교합니다."]
        for n, e in self.accts:
            m = summary(e.s); L.append(f"• {n}: {pc(m['ret'])} / 단순보유 {pc(m['hold_ret'])} / 차이 {(m['ret'] - m['hold_ret']) * 100:+.2f}%p")
        return "\n".join(L + [self._asof()])

    # ── 학습 ─────────────────────────────────────────
    def a_learning(self):
        X, db = self.h.research, self.h.db
        L = ["학습 현황", "언어 모델을 다시 훈련하는 것이 아니라, 기록을 쌓고 채점하고 전략을 과거 자료로 시험하는 과정입니다.", "",
             f"에이전트 기억 {db.one('SELECT COUNT(*) FROM memory')}건, 채점 완료 {db.one('SELECT COUNT(*) FROM outcomes')}건", f"거래 복기 {db.one('SELECT COUNT(*) FROM reviews')}건"]
        if not X:
            return "\n".join(L + ["과거 자료 연구는 첫 결과를 기다리고 있습니다."])
        c = X["coverage"]
        L += [f"4시간봉 {X['bars']:,}개 분석 ({kst(X['from'], '%Y-%m-%d')}부터)", "보유 자료: " + ", ".join(f"{n} {c[k]['rows']:,}개" for k, n in (("m1", "1분봉"), ("m5", "5분봉"), ("m15", "15분봉"), ("m240", "4시간봉")) if c.get(k, {}).get("rows")),
              f"가설 {len(X['experiments'])}개 시험, 통과 {sum(e['verdict'] == '통과' for e in X['experiments'])}개, 지금까지 시험한 설정 {X['trials']}개", f"현재 시장 국면: {X['regime'][0]} ({X['regime'][1]})", f"마지막 연구 {ago(self.h.now() - X['ts'])}"]
        return "\n".join(L)

    def _exp(self, e):
        m = e["m"]
        return f"{'🟢' if e['verdict'] == '통과' else '⚪'} {e['hyp']} {e['title']}\n   {e['verdict']}. 표본 밖 {m['ret']:+.0%} (단순보유 {m['hold_ret']:+.0%}), 샤프 {m['sharpe']:.2f}, 낙폭 {m['mdd']:.0%}" + (f"\n   미달: {'; '.join(e['reasons'][:3])}" if e["reasons"] else "")

    def a_research(self):
        X = self.h.research
        if not X:
            return "아직 연구 결과가 없습니다."
        L = [f"전략 연구 ({ago(self.h.now() - X['ts'])} 갱신)", ""] + [self._exp(e) for e in X["experiments"][-4:]]
        L += ["", "다음에 시험할 가설"] + ([f"• {x}" for x in X["plan"]] or ["• 등록된 가설을 모두 시험했습니다. 새 가설은 사람이 추가해야 합니다."])
        return "\n".join(L + ["", "통과 기준은 연구 전에 정했고 바꾸지 않습니다. 통과는 과거에 기준을 넘었다는 뜻이며 가설 문장의 증명이나 미래 보장이 아닙니다."])

    def a_memory(self):
        L = ["에이전트 기억 (3일 뒤 결과로 채점)"]
        for k in ("tech", "macro", "news", "whale", "senti"):
            m = MEM.live_score(self.h.db, k)
            L.append(f"• {INFO[k][1]}: 기록 {m['seen']}건, 채점 {m['scored']}건" + (f", 방향 의견 {m['directional']}건 중 적중 {m['hit']:.0%}" if m["directional"] else ""))
        n = self.h.db.one("SELECT COUNT(*) FROM reviews")
        return "\n".join(L + ["", f"완료된 거래 복기 {n}건" + ("" if n else ". 아직 매수 후 매도까지 끝난 거래가 없습니다."), "같은 의견이 4시간마다 반복되므로 적중률은 의견이 30번 이상 바뀐 뒤에야 의미가 있습니다."])

    def a_backtest(self):
        X = self.h.research
        if not X:
            return "아직 백테스트 결과가 없습니다."
        L = ["백테스트 결과 (과거 자료로 계산, 실제 수익 아님)"]
        for k, v in X["portfolios"].items():
            a, b = v["windows"]["전체"], v["windows"]["1년"]
            L.append(f"\n[{k} {league.NAMES[k]}]\n전체 기간 {a['ret']:+.0%} (낙폭 {a['mdd']:.0%}), 최근 1년 {b['ret']:+.1%} (낙폭 {b['mdd']:.0%}), 1년 단순보유 {b['hold_ret']:+.1%}")
        d = X["portfolios"].get("F", {}).get("months")
        if d:
            L.append(f"\n고수익 도전(F)이 한 달에 +100%를 넘은 달: {d['n']}개월 중 {d['double']}번. 가장 좋은 달 {d['best'][1]:+.0%}, 가장 나쁜 달 {d['worst'][1]:+.0%}")
        return "\n".join(L + ["", "기존 전략(A)은 2021년 이후 자료로 골랐기 때문에 실제보다 좋게 나올 수 있습니다."])

    def _reviews(self, where="", *a):
        return [json.loads(r["body"]) for r in self.h.db.q(f"SELECT body FROM reviews {where} ORDER BY ts DESC LIMIT 5", *a)]

    def a_mistakes(self):
        V = [v for v in self._reviews() if not v["sound"] or v["pnl"] < 0]
        L = ["최근 실패와 원인"] + ([f"• {v['acct']} {v['name']} {v['ret']:+.2%}: {v['verdict']}" + (f"\n   문제: {'; '.join(v['issues'])}" if v["issues"] else "") + f"\n   {v['improve'][0]}" for v in V] or ["완료된 거래 중 손실이나 실행 문제는 아직 없습니다."])
        X = self.h.research
        if X:
            b = [e for e in X["experiments"] if e["verdict"] != "통과"][-3:]
            L += ["", "기각된 연구"] + ([f"• {e['hyp']} {e['title']}: {e['reasons'][0]}" for e in b] or ["• 없음"])
        return "\n".join(L)

    def findings(self):
        """통계 기준을 넘은 것만 '검증된 결과'로 말한다."""
        X = self.h.research
        if not X:
            return [], []
        ok, no = [], []
        for e in X["experiments"]:
            (ok if e["verdict"] == "통과" else no).append(f"{e['name']} 규칙: " + ("과거 표본 밖 기준 통과, 새 자료로 전진 시험 중" if e["verdict"] == "통과" else f"기각({e['reasons'][0]})"))
        for k, v in X["agents"].items():
            h = v["horizons"].get("3일")
            if h and h["verdict"] in ("유의한 효과", "반대로 작동"):
                (ok if h["verdict"] == "유의한 효과" else no).append(f"{INFO[k][1]}의 투표: 3일 뒤 수익 차이 {h['diff']:+.2%} (95% 구간 {h['ci'][0]:+.2%}~{h['ci'][1]:+.2%}), {h['verdict']}")
        return ok, no

    def a_lessons(self):
        ok, no = self.findings()
        return "\n".join(["검증된 학습 결과", "", "과거 자료의 통계 기준을 통과한 것(미래 수익 보장 아님)"] + ([f"• {x}" for x in ok] or ["• 아직 없습니다."]) + ["", "시험했지만 근거가 부족한 것"] + ([f"• {x}" for x in no[-8:]] or ["• 아직 없습니다."]))

    def a_improvement(self):
        X = self.h.research
        L = ["실제 성능 개선 내역", "", "전략: 실험 중에 바꾼 전략이 없으므로 측정된 수익 개선도 없습니다."]
        if X and X["forward"]:
            L += ["", "전진 시험 중인 후보(통과 이후의 새 자료만)"] + [f"• {f['hyp']} {f['title']}: {f['days']}일, {f['ret']:+.2%} / 단순보유 {f['hold']:+.2%}" for f in X["forward"]]
        now = self.h.now(); g = []
        for a, b in ((now - 86400, now), (now - 172800, now - 86400)):
            t = [r["ts"] for r in self.h.db.q("SELECT ts FROM runs WHERE ts>? AND ts<=? ORDER BY ts", a, b)]
            g.append((len(t), max((y - x for x, y in zip(t, t[1:])), default=0) / 60))
        return "\n".join(L + ["", f"실행 안정성: 최근 24시간 {g[0][0]}회(최대 공백 {g[0][1]:.0f}분), 그 전 24시간 {g[1][0]}회(최대 공백 {g[1][1]:.0f}분)"])

    def a_agentscore(self):
        X = self.h.research
        L = ["에이전트별 성과", "의견을 낸 뒤 3일 동안의 가격으로 평가합니다. 의견을 자주 낸다고 점수를 더 주지 않습니다."]
        for k in ("tech", "macro", "news", "whale", "senti"):
            m = MEM.live_score(self.h.db, k); h = ((X or {}).get("agents", {}).get(k, {}).get("horizons") or {}).get("3일")
            L += ["", f"[{INFO[k][1]}]", "과거 자료: " + (f"{h['verdict']}. 긍정 적중 {h['up_hit'] or 0:.0%}, 평소 상승 확률 {h['base_up']:.0%}, 의견 전환 {h['episodes']}회" if h else "과거 자료가 없어 평가할 수 없음"), "실시간: " + (f"채점 {m['directional']}건, 적중 {m['hit']:.0%}" if m["directional"] else "아직 채점된 의견 없음") + ("" if m["enough"] else " (표본 부족)")]
        if X:
            b = X["ablation"]; L += ["", f"한 명을 뺐을 때(멀티 규칙 과거 계산, 전원 {b['full']['ret']:+.0%}, 낙폭 {b['full']['mdd']:.0%})"] + [f"• {INFO[k][1]} 제외: {v['ret']:+.0%}, 낙폭 {v['mdd']:.0%}" for k, v in b["without"].items()]
        return "\n".join(L)

    def a_lasttrade(self):
        V = self._reviews()
        if V:
            return self._review_text(V[0], True)
        T = sorted(((r["ts"], k, n, e, r) for k, n, e in self.h.accts for r in e.s.q("SELECT * FROM trades ORDER BY id DESC LIMIT 1")), key=lambda x: -x[0])
        return "아직 매도까지 끝난 거래가 없습니다. 마지막 체결은 다음과 같습니다.\n\n" + self.trade(*T[0][1:]) if T else "아직 거래가 없습니다."

    def _review_text(self, v, full=False):
        L = [f"평가: {v['verdict']}", f"보유 중 최대 {v['mfe']:+.2%} / 최저 {v['mae']:+.2%}"]
        if not full:
            return "\n".join(L + [f"개선점: {v['improve'][0]}"])
        x = v.get("expect")
        f = self.h.db.one("SELECT body FROM followups WHERE key=?", v["key"])
        return "\n".join([f"거래 복기 {v['key']} [모의매매]", f"계좌: {v['acct']} {v['name']}", f"매수 {kst(v['buy_ts'])} {won(v['buy'])} → 매도 {kst(v['sell_ts'])} {won(v['sell'])}", f"보유 {v['hours']:.1f}시간, 순손익 {sw(v['pnl'])} ({pc(v['ret'])})", f"비용: 수수료 {won(v['fees'])}, 체결 비용 {v['slip'][0]:.3%} + {v['slip'][1]:.3%}", ""] + L +
                         [f"당시 국면: {v['regime'] or '판단 불가'}", "매수 가설: " + "; ".join(v["hypothesis"]), "예상: " + (f"과거 평균 이익 {x['avg_win']:+.1%}, 평균 손실 {x['avg_loss']:+.1%}" if x and x["avg_win"] and x["avg_loss"] else "비교할 백테스트 없음"), "매도 이유: " + "; ".join(v["exit_why"]),
                          "실행 문제: " + ("; ".join(v["issues"]) or "없음"), "개선점: " + " ".join(v["improve"])] + ([json.loads(f)["text"]] if f else []) + [v["limits"]])

    def a_health(self):
        return self.a_status()

    # ── Claude ───────────────────────────────────────
    def _ai(self):
        a = self.h.ai
        if not a:
            return None, None, "Claude 계좌를 열 수 없습니다. 다른 계좌는 정상 작동합니다."
        r = a.db.last()
        return a, r, None if r else "아직 검증을 통과한 실제 Claude 분석이 없습니다. 계좌는 현금으로 기다리고 있으며, 대신 판단을 만들어내지 않습니다."

    def _ai_head(self, r):
        b = r["body"]; m = ", ".join(b["usage"]["models"]) or "모델 이름 확인 불가"
        return f"언어 모델 분석 ({m}, {'예약 실행' if b['trigger'] == 'scheduled' else '직접 실행'}) {kst(b['created'])}"

    def _ai_dec(self, r):
        b, d = r["body"], r["body"]["decision"]; x = self.h.ai.db.q("SELECT * FROM execs WHERE id=?", r["id"])
        L = [f"판단: {d['action']} ({ {'BUY': '매수', 'SELL': '매도', 'HOLD': '유지'}[d['action']]}), 확신도 {d['confidence']:.0%}" + (f", 현금의 {d['size_pct']:g}%, 손절 -{d['stop_pct']:g}%" if d["action"] == "BUY" else ""), d["summary"]]
        return L + ["상승 확률: " + ", ".join(f"{p['hours']}시간 {p['p_up']:.0%}" for p in b["predictions"]), "처리 결과: " + (x[0]["result"] if x else "처리 대기")]

    def claude_report(self, i):
        a = self.h.ai; b = a.db.body(i); r = {"id": i, "body": b}; m = summary(a.e.s); s = a.status(); d = b["decision"]
        cut = lambda t, n: t if len(t) <= n else t[:n - 1] + "…"
        x = a.db.q("SELECT * FROM execs WHERE id=?", i); up = {p["hours"]: p["p_up"] for p in b["predictions"]}
        kind = {"scheduled": "정기", "event": "급변 추가", "manual": "직접 실행"}[b["trigger"]] + (" · 가벼운 분석" if b.get("mode") == "light" else "")
        L = [f"[Claude 분석] {d['action']} ({ {'BUY': '매수', 'SELL': '매도', 'HOLD': '유지'}[d['action']]})", f"{kst(b['created'])} · {kind}", f"비트코인 {won(b['price'])}", "", d["summary"], "처리: " + (x[0]["result"] if x else "대기")]
        if d["action"] == "BUY":
            L.append(f"비중 {d['size_pct']:g}%, 손절 -{d['stop_pct']:g}%")
        L += ["", "■ 불확실성", f"확신도 {d['confidence']:.0%}, 오를 확률 24시간 {up[24]:.0%}, 72시간 {up[72]:.0%}", "", "■ 세계 시장", cut(b["market"], 350), "", "■ Claude의 평가", cut(b["assessment"], 350)]
        L += ["", "■ 상승 근거"] + [f"• {cut(y, 130)}" for y in b["bull"][:2]] + ["", "■ 하락 근거"] + [f"• {cut(y, 130)}" for y in b["bear"][:2]]
        L += ["", "■ 주요 뉴스"] + ([f"• {cut(y['title'], 80)} ({y['source']}{', ' + kst(y['published']) if y['published'] else ''}{'' if 'topic' not in y else ', 본문 확인' if y['read'] else ', 제목만'})\n{y['url']}" for y in sorted(b["news"], key=lambda y: not y.get("key"))[:3]] or ["없음"])
        V = CX.verified(b["news"])
        if V:
            L.append("뉴스 확인: " + ", ".join(f"{cut(v['topic'], 24)} {v['level']}({v['sources']}곳)" for v in V[:3]))
        L += ["", "■ 위험", f"• {cut(b['risks'][0], 130)}", f"• 틀렸다고 볼 조건: {cut(b['invalidation'][0], 130)}", "", "■ 적용한 과거 교훈"] + ([f"• {cut(y, 130)}" for y in b["lessons_applied"][:2]] or ["이번 분석에 적용한 과거 교훈 없음"])
        return "\n".join(L + ["", f"■ Claude 계좌 {won(m['value'])}", f"누적 {pc(m['ret'])}, 단순보유 {pc(m['hold_ret'])}, 낙폭 {m['mdd']:.1%}", f"다음 분석 {kst(s['next'])} 예정" if s["next"] else "다음 분석: 예약 확인 전", f"모델 {', '.join(b['usage']['models']) or '확인 불가'} · {i[-8:]}", "모의투자이며 투자 조언이 아닙니다."])

    def a_claude(self):
        a, r, e = self._ai()
        return e or self.claude_report(r["id"])

    def a_aidecision(self):
        a, r, e = self._ai()
        if e:
            return e
        b = r["body"]
        return "\n".join([self._ai_head(r)] + self._ai_dec(r) + ["", "틀렸다고 볼 조건"] + [f"• {x}" for x in b["invalidation"]] + ["", "현금이 더 나은가: " + b["cash_case"], "", f"판단 번호 {r['id']}"])

    def a_aiportfolio(self):
        a, r, e = self._ai()
        if not a or not a.e.s.meta("start"):
            return e or "Claude 계좌가 아직 시작하지 않았습니다."
        m, p = summary(a.e.s), a.e.position()
        return "\n".join(["Claude 자율 투자 계좌(I)", f"총자산 {won(m['value'])}, 누적 {pc(m['ret'])} (단순보유 {pc(m['hold_ret'])})", f"오늘 {pc(m['day_pnl'] / m['day_base'])}, 최대 낙폭 {m['mdd']:.2%}, 수수료 {won(m['fees'])}", f"완료 거래 {m['closed']}건, 승률 " + ("기록 없음" if m["win_rate"] is None else f"{m['win_rate']:.0%}"),
                          f"보유: 비트코인 {m['btc']:.8f}, 평균 매수가 {won(p['price'])}, 평가손익 {sw(m['unrealized'])}, 보호 손절선 {won(S.hard_stop(p, a.e.p))}" if p else "보유: 없음(현금)"] + ([] if r else ["", e]) + [self._asof()])

    def _brier(self):
        L = []
        for h, v in self.h.ai.db.score().items():
            if v["n"]:
                L.append(f"• {h}시간 예측 추세: {v['trend']}")
            L.append(f"• {h}시간 예측: " + (f"{v['n']}건, 브라이어 {v['brier']:.3f} (0.25보다 낮아야 동전 던지기보다 나음)" + (f", 방향 적중 {v['hit']:.0%} ({v['directional']}건)" if v["hit"] is not None else "") + (" 표본 부족" if v["n"] < 30 else "") if v["n"] else "채점 전"))
        return L

    def a_aimemory(self):
        a, r, e = self._ai()
        if not a:
            return e
        R = a.db.q("SELECT * FROM lessons ORDER BY n DESC LIMIT 8"); T = a.db.q("SELECT tag,COUNT(*) n FROM lessons GROUP BY tag ORDER BY n DESC LIMIT 5")
        return "\n".join(["Claude의 누적 기억", "저장된 기록을 매번 다시 읽는 방식입니다. Claude 모델 자체가 다시 훈련되는 것은 아닙니다.", "", f"판단 {a.status()['accepted']}건, 교훈 {a.db.one('SELECT COUNT(*) FROM lessons')}건"] + self._brier() + (["", "반복된 분류: " + ", ".join(f"{t['tag']} {t['n']}회" for t in T)] if T else []) + ["", "최근 교훈"] + ([f"• [{x['tag']}] {x['lesson']}\n   실제 결과: {x['evidence']}" for x in R] or ["아직 없습니다. 판단 뒤 72시간이 지나거나 거래가 끝나면 쌓입니다."]))

    def a_ailearning(self):
        a, r, e = self._ai()
        if not a:
            return e
        L = ["Claude의 연구와 평가", "제안한 가설은 표본 밖 시험을 거치며, 통과해도 매매에 자동 적용하지 않습니다.", ""]
        for p in a.export()["proposals"][:6]:
            x = p["result"]
            L.append(f"• {p['id']} {p['title']}: " + (f"{x['verdict']} (표본 밖 {x['m']['ret']:+.0%}, 샤프 {x['m']['sharpe']:.2f}, 낙폭 {x['m']['mdd']:.0%})" + (f"\n   미달: {x['reasons'][0]}" if x["reasons"] else "") + (f"\n   전진 시험 {p['forward']['days']}일 {p['forward']['ret']:+.2%}" if p["forward"] else "") if x else "시험 대기(하루 1개)"))
        return "\n".join(L + ([] if len(L) > 3 else ["아직 제안한 가설이 없습니다."]) + ["", "예측 성적"] + self._brier() + ["", "판단 평가"] + (judge.lines(a, a.h.client.ticker()["price"]) or ["아직 없습니다."]))

    def a_aicompare(self):
        a, r, e = self._ai()
        if not a or not a.e.s.meta("start"):
            return e or "Claude 계좌가 아직 시작하지 않았습니다."
        T = league.table(self.h.all)
        L = ["Claude와 알고리즘 비교", f"같은 구간 {kst(T['since'])}부터 {T['days']:.1f}일", ""] + [f"{'▶ ' if x['id'] == 'I' else ''}{x['id']} {x['name']}: {pc(x['common']['ret'] if x['common'] else 0)}, 낙폭 {x['common']['mdd'] if x['common'] else 0:.1%}, 완료 {x['closed']}건" for x in T["rows"]]
        return "\n".join(L + ["", "I만 언어 모델이 판단합니다. 나머지는 모두 정해진 규칙입니다.", T["note"]])

    def a_aistatus(self):
        a, r, e = self._ai()
        if not a:
            return e
        s, u = a.status(), a.usage()
        L = ["Claude 연결 상태", f"{DOT[s['state']]} {s['text']}", f"마지막 분석: {kst(s['last']) + ' (' + ago(self.h.now() - s['last']) + ')' if s['last'] else '없음'}", f"마지막 예약 분석: {kst(s['last_scheduled']) if s['last_scheduled'] else '확인된 적 없음'}", f"다음 예정: {kst(s['next']) if s['next'] else '정해지지 않음'}",
             f"통과 {s['accepted']}건(예약 {s['scheduled']}건), 거부 {s['rejected']}건, 빠진 구간 {s['missed']}건, 절약 건너뜀 {s['skipped']}건"] + [f"   거부 {kst(x['ts'])}: {x['why']}" for x in s["rejects"][:3]]
        return "\n".join(L + ["", f"사용한 모델: {', '.join(u['models']) or '확인된 기록 없음'}", f"누적 출력 {u['output']:,}토큰, 검색 {u['searches']}회, 분석 시간 {u['minutes']:.0f}분", *([f"최근 1회 입력 {u['recent'][0]['input']:,}, 출력 {u['recent'][0]['output']:,}토큰"] if u["recent"] else []), f"24시간 환산 사용량 ${u['day_usd']:.2f} / 상한 ${u['cap_usd']:.2f} (넘으면 자동으로 건너뜀)", "추가 청구: 구독 안에서 실행하므로 이 시스템이 만든 청구는 없습니다. 계정의 추가 사용량 결제가 꺼져 있는지는 여기서 확인할 수 없습니다."] + ([f"같은 양을 API로 썼다면 최대 약 ${u['api_usd']:.2f}(환산값, 실제 청구 아님)"] if u["api_usd"] is not None else []))

    def a_audit(self):
        R = self.h.reports()
        return "\n".join(["AI 사용 여부와 자료 출처", "", "실제 언어 모델(LLM): Claude 계좌(I)만 사용합니다. 자세한 상태는 /aistatus", "계좌 A~H와 에이전트 9개는 규칙과 통계로 계산합니다.", "머신러닝 모델: 사용하지 않음", "적응형 계좌(C)의 '학습'은 최근 성적으로 후보를 고르는 통계 규칙입니다.", ""] + [f"{INFO[k][0]} {INFO[k][1]}: {INFO[k][3]}\n   자료: {', '.join(R[k]['sources']) if k in R else '아직 없음'}" for k in ORDER] + ["", "실제 돈, 실제 주문, 거래소 API 키는 사용하지 않습니다."])

    # ── 정기 보고서 ───────────────────────────────────
    def daily(self, day, kind="일일"):
        h, now = self.h, self.h.now()
        start = h.bench.s.meta("start")
        d0 = (now + C.KST) // 86400 * 86400 - C.KST
        T, X = league.table(h.accts), h.research
        L = [f"NEXUS AI {kind} 보고 · {day}", "[모의매매] 실제 돈은 사용하지 않았습니다.", f"실험 {int((now - start) // 86400) + 1}일째 / {round((h.bench.s.meta('end') - start) / 86400)}일, 계좌마다 시작 자본 {C.START_KRW:,}원", "",
             f"■ 전략 순위 (공통 구간 {T['days']:.1f}일, 잠정)"] + [f"{i}. {r['id']} {r['name']} {pc(r['common']['ret'] if r['common'] else 0)}" for i, r in enumerate(T["rows"], 1)]
        L += ["", "■ 계좌별 성과"]
        by = {r["id"]: r for r in T["rows"]}
        for k, n, e in h.accts:
            r = by[k]
            real = (e.s.one("SELECT SUM(pnl_cent) FROM trades WHERE side='SELL' AND ts>=?", d0) or 0) / 100
            slip = sum(abs(x["price"] - x["ref_price"]) * abs(x["sat"]) / 1e8 for x in e.s.q("SELECT price,ref_price,sat FROM trades"))
            L += [f"[{k} {n}] {won(r['value'])}", f" 오늘 {pc(r['day'])} · 주 {pc(r['week'])} · 월 {pc(r['month'])} · 누적 {pc(r['ret'])}", f" 오늘 실현 {sw(real)}, 평가 {sw(r['unrealized'])}, 단순보유 대비 {(r['ret'] - r['hold_ret']) * 100:+.2f}%p",
                  f" 완료 {r['closed']}건, 승률 {'-' if r['win_rate'] is None else format(r['win_rate'], '.0%')}, 손익비 {'-' if r['pf'] is None else r['pf']}, 낙폭 {r['mdd']:.2%}, 비용 {won(r['fees'] + slip)}"]
        L += ["", "■ 거래하거나 쉰 이유"]
        for k, n, e in h.accts:
            r = e.s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 1")
            t = e.s.q("SELECT * FROM trades WHERE ts>=? ORDER BY id", d0)
            if k == "E" or not r:
                continue
            why = json.loads(r[0]["reasons"]); un = [x[0] for x in why if not x[1]]
            L.append(f"{k}: 오늘 거래 {len(t)}회. 최근 판단 {ACT[r[0]['action']]}" + (f" (미충족: {', '.join(un)})" if r[0]["action"] == "WAIT" and un else ""))
        if h.futs:
            L += ["", "■ 현물과 선물"] + self.versus(True)
        bad = [f"{k}: {'; '.join(c['why'] or c['warn'])}" for k, c in h.cards.items() if c["why"] or c["warn"]]
        if h.ai and h.ai.e.s.meta("start"):
            m, s = summary(h.ai.e.s), h.ai.status(); r = h.ai.db.last()
            L += ["", "■ Claude 자율 투자(I)", f"{won(m['value'])}, 오늘 {pc(m['day_pnl'] / m['day_base'])}, 누적 {pc(m['ret'])}", f"상태: {s['text']}, 분석 {s['accepted']}건, 빠진 구간 {s['missed']}건"] + ([f"최근 판단: {r['body']['decision']['action']}, {kst(r['body']['created'])}"] if r else []) + judge.lines(h.ai, h.client.ticker()["price"])
        L += ["", "■ 안전", f"상태: {STATE[h.safety.state()]}, 24시간 차단 {len(h.safety.rows('kind IN(?,?) AND ts>?', 'block', 'violation', now - 86400))}건"] + (bad or ["주의·중지 한도에 걸린 계좌가 없습니다."])
        nw = h.db.q("SELECT * FROM news WHERE ts>? ORDER BY ts DESC", now - 86400)
        near = [r for r in nw if set(r["cats"].split("|")) & {"비트코인", "ETF", "규제", "거래소 사고", "기관 수요", "금리·연준"}]
        top = (important(nw) + [r for r in near if r not in important(nw)])[:3]   # 비트코인·금리와 무관한 기사는 넣지 않는다
        F = h._features(); g = FM.regime(F, len(F) - 1) if F else None
        L += ["", "■ 시장"] + ([f"국면: {g[0]} ({g[1]})"] if g else []) + ([f"• {r['title']} ({r['source']})" for r in top] or ["수집된 주요 뉴스가 없습니다."])
        R = h.reports()
        L += ["", "■ 에이전트"] + [f"{INFO[k][1]}: {R[k]['view_label']}" + (f", 실시간 적중 {m['hit']:.0%} ({m['directional']}건, 표본 부족)" if m["directional"] and not m["enough"] else f", 실시간 적중 {m['hit']:.0%}" if m["directional"] else ", 채점 전") for k in ("tech", "macro", "news", "whale", "senti") if k in R for m in [MEM.live_score(h.db, k)]]
        if kind in ("주간", "월간"):
            L += self.period(kind, d0, now, X)
        L += ["", "■ 연구"]
        if X:
            td = [e for e in X["experiments"] if now - e["ts"] < 86400]
            L += [f"{e['hyp']} {e['title']}: {e['verdict']}" for e in td] or ["오늘 새로 끝난 실험은 없습니다."]
            L += ["내일 계획: " + ("; ".join(X["plan"]) or "등록된 가설을 모두 시험해 새 가설이 필요합니다")]
        else:
            L.append("첫 연구 결과를 기다리고 있습니다.")
        V = [json.loads(r["body"]) for r in h.db.q("SELECT body FROM reviews WHERE ts>=?", d0)]
        bad = [v for v in V if v["issues"] or v["pnl"] < 0]
        L += ["", "■ 실수와 제안"] + ([f"{v['acct']} {v['ret']:+.2%}: {v['verdict']}" for v in bad] or ["오늘 끝난 손실 거래나 실행 문제는 없습니다."])
        L.append("제안: " + (bad[0]["improve"][0] if bad else "검증을 통과한 변경안이 없어 현재 전략을 유지합니다." if not X or not X["forward"] else f"통과한 가설 {len(X['forward'])}개를 전진 시험으로 더 지켜봅니다."))
        rel, c = h.reliability(), h.cost()
        st = [x["name"] for x in h.health() if x["state"] in ("bad", "warn")]
        L += ["", "■ 시스템과 비용", f"24시간 실행 {rel['n']}회, 최대 공백 {rel['gap'] / 60:.0f}분" + (f", 확인 필요: {', '.join(st)}" if st else ", 문제 없음"), f"{c['headline']}. 확인 불가: {', '.join(c['unknown']) or '없음'}", "", T["note"]]
        return "\n".join(L)

    def period(self, kind, d0, now, X):
        """주간·월간에만 붙는 비교와 통계."""
        g = time.gmtime(now + C.KST)
        a = d0 - g.tm_wday * 86400 if kind == "주간" else d0 - (g.tm_mday - 1) * 86400
        p = a - 7 * 86400 if kind == "주간" else a - 28 * 86400
        L, W = ["", f"■ {kind} 비교"], []
        for k, n, e in self.h.accts:
            at = lambda t: e.s.one("SELECT value FROM equity WHERE ts<? ORDER BY ts DESC LIMIT 1", t)
            v, b, z = at(now + 1), at(a) or C.START_KRW, at(p)
            W.append((v / b - 1, k, n))
            L.append(f"{k}: 이번 {pc(v / b - 1)}, 이전 " + (pc(b / z - 1) if z else "비교할 기록 없음"))
        W.sort(reverse=True); L.append(f"가장 좋음 {W[0][1]} {W[0][2]}, 가장 나쁨 {W[-1][1]} {W[-1][2]}")
        V = sorted((json.loads(r["body"]) for r in self.h.db.q("SELECT body FROM reviews WHERE ts>=?", a)), key=lambda v: v["ret"])
        L.append(f"최고 거래 {V[-1]['acct']} {V[-1]['ret']:+.2%}, 최악 거래 {V[0]['acct']} {V[0]['ret']:+.2%}" if V else "이 기간에 완료된 거래가 없습니다.")
        q = self.h.db.q("SELECT m.agent,AVG(o.hit) h,COUNT(*) n FROM memory m JOIN outcomes o ON o.mem_id=m.id WHERE o.hours=72 AND o.hit IS NOT NULL AND o.ts>=? GROUP BY m.agent", a)
        L.append("에이전트 적중(이 기간 채점분): " + (", ".join(f"{INFO[r['agent']][1]} {r['h']:.0%}({r['n']}건)" for r in q if r["agent"] in INFO) or "아직 없음"))
        rg = [r["regime"] for r in self.h.db.q("SELECT regime FROM memory WHERE agent='tech' AND bar_ts>=? ORDER BY bar_ts", a) if r["regime"]]
        ch = [x for i, x in enumerate(rg) if i == 0 or x != rg[i - 1]]
        L.append("시장 국면: " + (" → ".join(ch) or "기록 없음"))
        if X:
            E = [e for e in X["experiments"] if e["ts"] >= a]
            L += [f"검증 통과: {', '.join(e['hyp'] for e in E if e['verdict'] == '통과') or '없음'}", f"기각된 연구: {', '.join(e['hyp'] for e in E if e['verdict'] != '통과') or '없음'}"]
        nv = [f"{k} {r['version']}" for k, _, e in self.h.accts for r in e.s.q("SELECT version FROM strategy_versions WHERE ts>=?", a)]
        return L + ["전략 변경: " + (f"새로 시작한 버전 {', '.join(nv)}" if nv else "없음"), "불확실성: 거래 수가 적어 수익 차이가 우연일 가능성을 배제할 수 없습니다.", "권고: 새 자료가 쌓일 때까지 기준을 유지하고 전진 시험을 계속합니다."]

    # ── 체결 알림 ─────────────────────────────────────
    def trade(self, k, n, e, r):
        m = summary(e.s, r["ts"]); amt = abs(r["d_cent"]) / 100
        why = "; ".join(f"{x[0]}({x[2]})" for x in json.loads(r["reasons"]) if x[1])
        head = [f"[매매 알림] 모의매매 {ACT[r['side']]} 체결", f"계좌: {k} {n}", f"시각: {kst(r['ts'], '%Y-%m-%d %H:%M:%S')} KST", "종목: KRW-BTC"]
        if r["side"] == "BUY":
            d = e.s.one("SELECT reasons FROM decisions WHERE ts=?", r["ts"])
            vt = next((x[2] for x in json.loads(d or "[]") if x[0] == "투표 합계"), None) if k == "B" else None
            hs = e.p["hard_stop"]
            return "\n".join(head + [f"체결가: {won(r['price'])}", f"매수 금액: {won(amt)} ({r['sat'] / 1e8:.8f} BTC)", f"투입 비중: 총자산의 {amt / (amt + m['cash']):.0%}", f"남은 현금: {won(m['cash'])}", f"수수료: {won(r['fee_cent'] / 100)}", f"총자산: {won(m['value'])}, 누적 수익률 {pc(m['ret'])}, 손익은 매도 후 확정",
                                      f"이유: {why}", "에이전트 의견: " + (vt or ("언어 모델(Claude)이 자료로 참고했습니다" if k == "I" else "이 계좌는 에이전트 의견을 쓰지 않습니다")), "위험: " + (f"비상 손절선 {won(r['price'] * (1 - hs))}, 그때 예상 손실 약 {won(amt * hs)}. 급락하면 더 커질 수 있습니다" if hs < 1 else "손절하지 않는 비교 기준 계좌입니다")])
        b = e.s.q("SELECT * FROM trades WHERE side='BUY' AND id<? ORDER BY id DESC LIMIT 1", r["id"])[0]
        pnl, cost = r["pnl_cent"] / 100, -b["d_cent"] / 100
        v = self.h.db.one("SELECT body FROM reviews WHERE key=?", f"{k}:{r['id']}")
        return "\n".join(head + [f"매수가: {won(b['price'])}", f"체결가(매도): {won(r['price'])}", f"매도 금액: {won(amt)}", f"보유 기간: {(r['ts'] - b['ts']) / 3600:.1f}시간", f"순손익: {sw(pnl)} ({pc(pnl / cost)})", f"수수료: 매수 {won(b['fee_cent'] / 100)} + 매도 {won(r['fee_cent'] / 100)}", f"총자산: {won(m['value'])}",
                                  f"누적 손익: {sw(m['value'] - C.START_KRW)}, 누적 수익률 {pc(m['ret'])}", f"이유: {why}"] + ([self._review_text(json.loads(v))] if v else ["복기는 다음 실행에서 작성합니다."]))


def chart_png(eng):
    """자산 그래프. 외부 그림 패키지는 비밀값이 없는 별도 프로그램에서만 실행하고, 버전과 파일 해시를 고정해 설치한다(무료 오픈소스)."""
    import os, subprocess, sys, tempfile
    q = eng.s.q("SELECT ts,value,hold FROM equity ORDER BY ts")
    if len(q) < 2 or os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    ops = os.path.join(C.ROOT, "ops")
    env = {k: os.environ[k] for k in ("PATH", "LANG", "SSL_CERT_FILE") if k in os.environ}
    with tempfile.TemporaryDirectory() as d:
        env["HOME"] = d
        run = lambda *a, **k: subprocess.run([sys.executable, *a], timeout=120, check=True, env=env, cwd=d, capture_output=True, **k)
        run("-m", "pip", "install", "-q", "--target", d + "/lib", "--no-deps", "--require-hashes", "--only-binary", ":all:", "-r", os.path.join(ops, "chart-requirements.txt"))
        return run(os.path.join(ops, "chart.py"), d + "/lib", input=json.dumps({"t": [r["ts"] for r in q], "value": [r["value"] for r in q], "hold": [r["hold"] for r in q], "start": C.START_KRW}).encode()).stdout or None
