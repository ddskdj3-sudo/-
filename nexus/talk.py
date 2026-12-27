"""답변과 보고서 문장. 저장된 기록과 방금 받은 시세만 사용하고, 없는 정보는 없다고 답한다."""
import json, time
from trader import config as C, strategy as S
from trader.stats import summary
from .agents import ORDER, important

ACT = {"BUY": "매수", "SELL": "매도", "HOLD": "보유 유지", "WAIT": "현금 대기"}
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
        return [("기존 전략", self.h.bench)] + ([("멀티 에이전트", self.h.multi)] if self.h.multi and self.h.multi.s.meta("start") else [])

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
            L += [f"   {kst(r['ts'])} 매도 손익 {sw(r['pnl_cent'] / 100)}. " + "; ".join(x[0] for x in json.loads(r["reasons"]) if x[1]) for r in R]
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
            L.append(f"• {n}: 비트코인 {m['btc']:.8f}, 평균 매수가 {won(p['price'])}, 평가손익 {sw(m['unrealized'])}, 비상 손절선 {won(S.hard_stop(p, e.p))}" if p else f"• {n}: 비트코인 없음, 현금 {won(m['cash'])}")
        return "\n".join(L + [self._asof()])

    def a_history(self):
        L = ["최근 모의매매 기록"]
        for n, e in self.accts:
            R = e.s.q("SELECT * FROM trades ORDER BY id DESC LIMIT 6")
            L.append(f"\n[{n}]" + ("" if R else " 거래 없음"))
            L += [f"• {kst(r['ts'])} {ACT[r['side']]} {won(r['price'])}, {won(abs(r['d_cent']) / 100)}" + (f", 손익 {sw(r['pnl_cent'] / 100)}" if r["pnl_cent"] is not None else "") for r in R]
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
        md = self.h.bench.mode()
        if md != "resume":
            L.append({"stop": "현재 긴급 정지 상태라 새 판단을 하지 않습니다.", "pause": "현재 일시 중지 상태라 새 판단을 하지 않습니다."}[md])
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

    # ── 정기 보고서 ───────────────────────────────────
    def daily(self, day, kind="일일"):
        h, now = self.h, self.h.now()
        start = h.bench.s.meta("start")
        key, name = {"주간": (("week_pnl", "week_base"), "이번 주"), "월간": (("month_pnl", "month_base"), "이번 달")}.get(kind, (("day_pnl", "day_base"), "오늘"))
        L = [f"NEXUS AI {kind} 보고 · {day}", "[모의매매] 실제 돈은 사용하지 않았습니다.", f"실험 {int((now - start) // 86400) + 1}일째 / {round((h.bench.s.meta('end') - start) / 86400)}일, 시작 자본 {C.START_KRW:,}원"]
        for n, e in self.accts:
            m = summary(e.s)
            t0 = {"주간": 7, "월간": 31}.get(kind, 1) * 86400
            k = e.s.one("SELECT COUNT(*) FROM trades WHERE ts>?", now - t0)
            L += ["", f"■ {n}", f"총자산 {won(m['value'])}", f"{name} {sw(m[key[0]])} ({pc(m[key[0]] / m[key[1]])}), 누적 {sw(m['value'] - C.START_KRW)} ({pc(m['ret'])})",
                  f"단순보유 {pc(m['hold_ret'])}, 차이 {(m['ret'] - m['hold_ret']) * 100:+.2f}%p", f"거래 {name} {k}회, 누적 {m['n_trades']}회, 승률 " + (f"{m['win_rate']:.0%}" if m["win_rate"] is not None else "기록 없음") + f", 최대 낙폭 {m['mdd']:.2%}, 수수료 {won(m['fees'])}"]
            r = e.s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 1")
            if r:
                L.append(f"최근 판단 {ACT[r[0]['action']]}: " + "; ".join(x[2] for x in json.loads(r[0]["reasons"]))[:300])
            bad = e.s.q("SELECT * FROM trades WHERE side='SELL' AND pnl_cent<0 AND ts>? ORDER BY id DESC LIMIT 3", now - t0)
            L.append("손실 거래: " + ("; ".join(f"{kst(b['ts'])} {sw(b['pnl_cent'] / 100)}({', '.join(x[0] for x in json.loads(b['reasons']) if x[1])})" for b in bad) if bad else f"{name} 없음"))
        R = h.reports()
        L += ["", "■ 에이전트 요약"] + [f"{R[k]['name']} [{R[k]['view_label']}] {R[k]['summary']}" for k in ORDER if k in R and k != "ceo"]
        nw = h.db.q("SELECT * FROM news WHERE ts>? ORDER BY ts DESC", now - 86400)
        near = [r for r in nw if set(r["cats"].split("|")) & {"비트코인", "ETF", "규제", "거래소 사고", "기관 수요", "금리·연준"}]
        top = (important(nw) + [r for r in near if r not in important(nw)])[:3]   # 비트코인·금리와 무관한 기사는 보고서에 넣지 않는다
        L += ["", "■ 주요 뉴스"] + ([f"• {r['title']} ({r['source']})" for r in top] or ["수집된 뉴스가 없습니다."])
        rel, c = h.reliability(), h.cost()
        bad = [x["name"] for x in h.health() if x["state"] in ("bad", "warn")]
        L += ["", "■ 시스템과 비용", f"최근 24시간 실행 {rel['n']}회, 가장 긴 공백 {rel['gap'] / 60:.0f}분" + (f", 확인 필요: {', '.join(bad)}" if bad else ""), f"{c['headline']}. 확인 불가: {', '.join(c['unknown']) or '없음'}"]
        L += [f"{x['name']}: {x['usage']}" for x in c["items"][:1]]
        return "\n".join(L)

    def trade(self, n, e, r):
        m = summary(e.s, r["ts"])
        return "\n".join([f"[매매 알림] 모의매매 {ACT[r['side']]} 체결", f"계좌: {n}", f"시각: {kst(r['ts'], '%Y-%m-%d %H:%M:%S')} KST", "종목: KRW-BTC", f"체결가: {won(r['price'])}", f"금액: {won(abs(r['d_cent']) / 100)} ({abs(r['sat']) / 1e8:.8f} BTC)",
                          f"수수료: {won(r['fee_cent'] / 100)}", "손익: " + (sw(r["pnl_cent"] / 100) if r["pnl_cent"] is not None else "매수라서 아직 없음"), f"총자산: {won(m['value'])}", f"누적 수익률: {pc(m['ret'])}",
                          "이유: " + "; ".join(f"{x[0]}({x[2]})" for x in json.loads(r["reasons"]) if x[1])])


def chart_png(eng):
    """자산 그래프. matplotlib은 이 명령을 쓸 때만 설치한다(무료 오픈소스)."""
    import io, os, subprocess, sys
    try:
        import matplotlib
    except ImportError:
        if os.environ.get("GITHUB_ACTIONS") != "true":
            return None
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--user", "--break-system-packages", "matplotlib"], timeout=120, check=True, stdout=subprocess.DEVNULL)
        import importlib, site
        sys.path.append(site.getusersitepackages()); importlib.invalidate_caches()
        import matplotlib
    matplotlib.use("Agg")
    import datetime as dt
    import matplotlib.pyplot as plt
    q = eng.s.q("SELECT ts,value,hold FROM equity ORDER BY ts")
    if len(q) < 2:
        return None
    x = [dt.datetime.fromtimestamp(r["ts"] + C.KST, dt.UTC).replace(tzinfo=None) for r in q]
    f, a = plt.subplots(figsize=(8, 4.5), dpi=130, facecolor="#0d0f10"); a.set_facecolor("#0d0f10")
    a.plot(x, [r["hold"] for r in q], color="#9887ef", lw=1.8, label="Buy & Hold"); a.plot(x, [r["value"] for r in q], color="#d28e05", lw=2, label="Strategy v1")
    a.axhline(C.START_KRW, color="#777", lw=.8, ls="--"); a.tick_params(colors="#bbb"); a.grid(axis="y", color="#26292b")
    for s in a.spines.values(): s.set_visible(False)
    a.yaxis.set_major_formatter(lambda v, _: f"{v:,.0f}"); a.set_title("PAPER TRADING (KRW)", color="#eee", loc="left"); a.legend(frameon=False, labelcolor="#ddd")
    f.autofmt_xdate(); b = io.BytesIO(); f.savefig(b, format="png", bbox_inches="tight"); plt.close(f)
    return b.getvalue()
