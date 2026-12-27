"""한 번의 실행을 조율한다: 명령 → 기존 전략 → 답장 → 분석 → 멀티 전략 → 회의 → 보고 → 알림.
기존 전략을 항상 먼저 실행하므로 외부 자료나 분석이 실패해도 기존 실험에는 영향이 없다."""
import json, os, time, traceback
from trader import config as C, strategy as S
from trader.engine import Engine, load_strategy
from trader.export import snapshot
from trader.market import DataError
from trader.stats import summary
from trader.store import Store
from . import agents as A, cost, multi
from .bot import Bot, intent
from .db import NexusDB
from .sources import Web
from .talk import Talk, chart_png, kst

TRIG = {"schedule": "GitHub 예약", "cloudflare": "Cloudflare 예약", "manual": "직접 실행", "control": "긴급 정지 화면", "server": "상시 실행", "push": "코드 배포"}


class Shared:
    """한 번의 실행 안에서 같은 시세를 두 번 내려받지 않도록 공유한다."""

    def __init__(self, c):
        self._c, self._m = c, {}

    def __getattr__(self, k):
        return getattr(self._c, k)

    def candles(self, *a, **k):
        key = (a, tuple(sorted(k.items())))
        if key not in self._m:
            self._m[key] = self._c.candles(*a, **k)
        return self._m[key]


class Hub:
    def __init__(self, db_path, client):
        d = os.path.dirname(os.path.abspath(db_path))
        self.raw, self.client = client, Shared(client)
        self.bench = Engine(Store(db_path), self.client)
        with open(os.path.join(C.ROOT, "strategies", "m1.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.db = NexusDB(os.path.join(d, "nexus.db"))
        self.multi, self.multi_err = None, None
        try:
            self.multi = multi.MultiEngine(Store(os.path.join(d, "multi.db")), self.client, st)
            self.multi.risk = multi.risk_check
        except Exception as e:
            self.multi_err = repr(e)[:200]
        self.web, self.bot, self.talk = Web(self.db, self.now), Bot(self.db, self.now), Talk(self)
        self._cost = None

    def now(self):
        return self.raw.now()

    def reports(self):
        return self.db.get("reports", {})

    def _save(self, r):
        d = self.reports(); d[r["id"]] = r; self.db.set("reports", d)

    def control(self, act, cid):
        for e in (self.bench, self.multi):
            if e:
                e.control(act, cid)

    # ── 실행 ─────────────────────────────────────────
    def run(self, trigger="manual"):
        t0, now, codes = time.time(), self.now(), []
        self.client._m.clear(); self.web.dead.clear(); self._cost = None
        prev = self.db.one("SELECT MAX(ts) FROM runs")
        msgs = self._safe("텔레그램 수신", self.bot.poll) or []
        for uid, _, text in msgs:
            it = intent(text)
            if it in ("stop", "pause", "resume"):
                self.control(it, f"tg{uid}")
        res = self._tick(self.bench, codes)
        self._safe("텔레그램 답장", self._reply, msgs)
        c = self.cost()
        if res in ("ok", "paused") and not c["halt"]:
            self._safe("분석", self._analyse, c["eco"])
        if self.multi and res == "ok" and self.bench.s.meta("end"):
            if self.multi.s.meta("start") is None:
                self.multi.duration = self.bench.s.meta("end") - self.now()   # 기존 실험과 같은 날 종료
            self.multi.reports = self.reports()
            self._tick(self.multi, codes)
            self._safe("성과 분석", self._perf)
            self._safe("회의", self._meeting)
        elif self.multi and res == "finished":
            self._tick(self.multi, codes)
        self._safe("성과 분석", self._perf)
        self.db.db.execute("INSERT INTO runs(ts,trigger,sec,result) VALUES(?,?,?,?)", (now, trigger, time.time() - t0, "error" if codes else res))
        self._cost = None
        self._safe("정기 보고", self._periodic)
        self._safe("알림", self._notify, prev, now)
        self.db.prune(now)
        return "error" if codes else res

    def _tick(self, e, codes):
        try:
            return e.tick()
        except Exception as x:   # 엔진이 이미 자기 DB에 기록함. 다음 실행에서 자동 재시도
            codes.append(repr(x)); print("엔진 오류:", repr(x), flush=True)
            return "error"

    def _safe(self, name, fn, *a):
        try:
            return fn(*a)
        except Exception as x:
            tb = traceback.extract_tb(x.__traceback__)[-1]
            self.db.set("last_error", {"ts": self.now(), "where": name, "err": f"{type(x).__name__} ({os.path.basename(tb.filename)}:{tb.lineno})"})
            print(f"{name} 오류:", type(x).__name__, f"{os.path.basename(tb.filename)}:{tb.lineno}", flush=True)

    def _reply(self, msgs):
        for _, date, text in msgs:
            it = intent(text)
            if it in ("stop", "pause", "resume"):
                m = self.bench.mode()
                pos = [n for n, e in self.talk.accts if e.position()]
                out = {"stop": "긴급 정지했습니다. 새 매매를 멈췄습니다." + (f" {', '.join(pos)} 보유분은 시세를 확인하는 다음 실행에서 가상 매도합니다." if pos else " 남은 보유분은 없습니다."),
                       "pause": "일시 중지했습니다. 보유분은 유지하고 비상 손절만 작동합니다.", "resume": "모의매매를 재개했습니다. 새 4시간봉부터 판단합니다."}[it] + f"\n현재 상태: {({'stop': '긴급 정지', 'pause': '일시 중지', 'resume': '작동'})[m]}"
            elif it == "chart":
                png = None
                try:
                    png = chart_png(self.bench)
                except Exception:
                    pass
                if png and self.bot.call("sendPhoto", {"chat_id": self.bot.uid, "caption": "자산 변화 [모의매매]\n주황 기존 전략, 보라 단순보유"}, png) is not None:
                    continue
                out = "그래프를 만들지 못했습니다. 자산 기록이 부족하거나 그림 도구를 설치할 수 없습니다.\n\n" + self.talk.a_profit()
            else:
                out = self.talk.answer(it)
            late = self.now() - date
            if late > 180:
                out += f"\n\n(실행 간격 때문에 {late / 60:.0f}분 늦게 답했습니다.)"
            self.bot.send(out)

    # ── 분석 ─────────────────────────────────────────
    def _features(self):
        b = [tuple(r) for r in self.bench.s.q("SELECT * FROM (SELECT ts,o,h,l,c,v FROM candles ORDER BY ts DESC LIMIT 1000) ORDER BY ts")]
        return S.Features(b) if len(b) >= S.WARMUP else None

    def _analyse(self, eco):
        now, R = self.now(), self.reports()
        def due(k):
            r = R.get(k)
            if not r:
                return True
            every = 600 if r["status"] == "error" else A.INFO[k][5] * (2 if eco else 1) - 120
            return now - r["ts"] >= every
        jobs = {"macro": lambda: A.macro(self.web, now), "news": lambda: A.news(self.web, now, self.db), "whale": lambda: A.whale(self.web, now), "senti": lambda: A.senti(self.web, now, self.reports().get("news"))}
        for k, f in jobs.items():
            if due(k):
                r = self._safe(A.INFO[k][1], f)
                self._save(r or A.rep(k, now, "분석 중 오류가 나서 이번 결과를 만들지 못했습니다.", None, status="error"))
        F, now = self._features(), self.now()   # 외부 자료를 받는 동안 시간이 흘렀으므로 다시 읽는다
        if not F:
            return
        if R.get("tech", {}).get("bar") != F.t[-1]:
            r = A.technical(F, now); r["bar"] = F.t[-1]; r["next"] = F.t[-1] + 2 * C.BAR; self._save(r)
        try:
            Q = self.bench._quote(now)
            verdict = multi.risk_check(self.multi, F, len(F) - 1, now, Q) if self.multi else (False, "멀티 계좌를 열 수 없음")
            r = A.risk(now, F, Q, summary(self.bench.s), summary(self.multi.s) if self.multi and self.multi.s.meta("start") else None, verdict)
        except DataError as e:
            r = A.rep("risk", now, f"시세를 믿을 수 없어 모든 신규 매수를 거부합니다. {e}", -1, status="error")
        self._save(r)
        if due("lab") and not eco:
            r = self._safe("전략 연구원", self._lab, now)
            if r:
                self._save(r)

    def _lab(self, now):
        import csv
        with open(os.path.join(C.ROOT, "data", "upbit_krw_btc_4h.csv")) as f:
            old = {int(r["ts"]): (int(r["ts"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))) for r in csv.DictReader(f)}
        old.update({r["ts"]: tuple(r) for r in self.bench.s.q("SELECT ts,o,h,l,c,v FROM candles")})
        b = [old[k] for k in sorted(old)]
        gaps = [y[0] - x[0] for x, y in zip(b[-2200:], b[-2199:]) if y[0] - x[0] != C.BAR]
        r = A.lab(now, S.Features(b))
        if gaps:
            r["limits"].append(f"최근 1년 자료에 빈 구간 {len(gaps)}곳이 있습니다.")
        return r

    def _perf(self):
        now, R = self.now(), self.reports().get("perf")
        E = self.talk.accts
        if self.bench.s.meta("start") is None:
            return
        n = sum(e.s.one("SELECT COUNT(*) FROM trades") for _, e in E)
        if R and R.get("n") == n and now - R["ts"] < 86400 - 120:
            return
        def slip(e):
            x = e.s.q("SELECT price,ref_price,side FROM trades")
            return (sum((r["price"] / r["ref_price"] - 1) * (1 if r["side"] == "BUY" else -1) for r in x) / len(x), len(x)) if x else None
        r = A.perf(now, [(k, summary(e.s), slip(e)) for k, e in E]); r["n"] = n
        self._save(r)

    def _meeting(self):
        d = self.multi.s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 1")
        if not d or self.db.one("SELECT 1 FROM meetings WHERE bar_ts=?", d[0]["bar_ts"]) or not hasattr(self.multi, "votes"):
            return
        d, R, now = d[0], self.reports(), self.now()
        why = json.loads(d["reasons"])
        ok, rw = self.multi.verdict
        c = A.ceo(now, d["action"], why, R, self.multi.votes, self.multi.p["weights"]); c["next"] = d["bar_ts"] + 2 * C.BAR
        self._save(c); R["ceo"] = c
        b = self.bench.s.q("SELECT * FROM decisions WHERE bar_ts=?", d["bar_ts"])
        final = {"action": d["action"], "summary": c["summary"], "reasons": why, "pro": c["pro"], "con": c["con"], "total": c["total"], "votes": self.multi.votes, "risk": {"ok": ok, "why": rw},
                 "next": d["bar_ts"] + 2 * C.BAR, "bench": {"action": b[0]["action"], "reasons": json.loads(b[0]["reasons"])} if b else None}
        slim = [{k: R[x][k] for k in ("id", "no", "name", "role", "kind", "status", "ts", "view", "view_label", "summary", "evidence", "sources", "limits")} for x in A.ORDER if x in R]
        if "risk" in R:   # 회의에는 실제 매매에 적용된 심사 결과를 남긴다
            R["risk"] = {**R["risk"], "status": "ok", "view": 0 if ok else -1, "view_label": A.VIEW[0 if ok else -1], "summary": ("신규 매수를 허용합니다. " if ok else "신규 매수를 거부합니다. ") + rw + "."}
            slim = [{**x, **({k: R["risk"][k] for k in ("status", "view", "view_label", "summary")} if x["id"] == "risk" else {})} for x in slim]
        self.db.db.execute("INSERT INTO meetings VALUES(?,?,?)", (d["bar_ts"], now, json.dumps({"bar_ts": d["bar_ts"], "ts": now, "price": d["price"], "reports": slim, "final": final}, ensure_ascii=False)))

    # ── 상태 ─────────────────────────────────────────
    def cost(self):
        if self._cost is None:
            self._cost = cost.build(self.db, self.now(), self.bot.on and (self.db.get("tg_health") or {}).get("ok", False))
        return self._cost

    def reliability(self):
        now = self.now()
        R = [r for r in self.db.q("SELECT ts,trigger FROM runs WHERE ts>? ORDER BY ts", now - 86400)]
        t = [r["ts"] for r in R] + [now]
        first = self.db.one("SELECT MIN(ts) FROM runs") or now
        g = [b - a for a, b in zip(t, t[1:])] + ([t[0] - (now - 86400)] if first < now - 86400 else [])
        by = {}
        for r in R:
            by[TRIG.get(r["trigger"], r["trigger"])] = by.get(TRIG.get(r["trigger"], r["trigger"]), 0) + 1
        auto = [r["ts"] for r in R if r["trigger"] in ("schedule", "cloudflare", "server")]
        return {"n": len(R), "gap": max(g, default=0), "by": by, "auto": len(auto), "last_auto": max(auto, default=None), "since": max(first, now - 86400)}

    def health(self):
        now, s, db = self.now(), self.bench.s, self.db
        out = []
        def add(i, name, state, ts, detail):
            out.append({"id": i, "name": name, "state": state, "ts": ts, "detail": detail})
        eq = s.one("SELECT MAX(ts) FROM equity")
        ev = s.q("SELECT ts,kind,msg FROM events WHERE kind IN('data_pause','error') ORDER BY id DESC LIMIT 1")
        ev = ev[0] if ev else None
        broken = ev and ev["ts"] > (eq or 0)
        add("market", "시장 데이터", "off" if not eq and not ev else "bad" if broken and ev["kind"] == "data_pause" else "ok", eq, ev["msg"] if broken and ev["kind"] == "data_pause" else "업비트 시세 정상 수신" if eq else "아직 수신 기록 없음")
        m = self.bench.mode()
        lastrun = db.one("SELECT MAX(ts) FROM runs")
        fin = s.meta("finished")
        add("engine", "매매 엔진", "off" if fin else "bad" if broken and ev["kind"] == "error" else "warn" if m != "resume" else "ok" if eq else "off", eq,
            "실험 종료" if fin else "오류 발생, 다음 실행에서 재시도" if broken and ev["kind"] == "error" else {"stop": "긴급 정지 중", "pause": "일시 중지 중", "resume": "마지막 실행 성공" if eq else "실행 전"}[m])
        R = self.reports()
        bad = [R[k]["name"] for k in R if R[k]["status"] == "error"]
        old = [R[k]["name"] for k in R if k in ("macro", "news", "whale", "senti") and now - R[k]["ts"] > 2.5 * A.INFO[k][5] + 3600]
        add("agents", "AI 에이전트", "off" if not R else "warn" if bad or old or len(R) < 9 else "ok", max((r["ts"] for r in R.values()), default=None),
            f"9개 중 {len(R) - len(set(bad + old))}개 정상" + (f", 확인 필요: {', '.join(sorted(set(bad + old)))}" if bad or old else ""))
        ok = s.verify() and s.one("PRAGMA quick_check") == "ok" and (not self.multi or self.multi.s.verify())
        add("db", "데이터베이스", "ok" if ok and not self.multi_err else "bad", lastrun, "무결성 검사 통과" if ok and not self.multi_err else self.multi_err or "무결성 검사 실패")
        h = db.get("tg_health")
        add("telegram", "텔레그램 봇", "off" if not self.bot.on else "ok" if h and h["ok"] else "bad", h["ts"] if h and self.bot.on else None,
            "연결 정보를 등록해야 합니다" if not self.bot.tok else "사용자 ID를 등록해야 합니다" if not self.bot.uid else "정상 연결" if h and h["ok"] else f"연결 실패 {h['err'] if h else ''}")
        rel = self.reliability()
        add("cloud", "자동 실행", "bad" if not rel["auto"] else "warn" if now - rel["last_auto"] > 3600 or rel["gap"] > 5400 or rel["auto"] < 4 and self.db.one("SELECT COUNT(*) FROM runs WHERE trigger IN('schedule','cloudflare','server')") < 4 else "ok", rel["last_auto"],
            "24시간 동안 자동 실행 기록이 없습니다" if not rel["auto"] else f"24시간 자동 실행 {rel['auto']}회, 최대 공백 {rel['gap'] / 60:.0f}분" + (", 안정성 관찰 중" if rel["auto"] < 4 else ""))
        return out

    # ── 보고와 알림 ───────────────────────────────────
    def _periodic(self):
        now, st = self.now(), self.bench.s.meta("start")
        if not st:
            return
        d = int((now + C.KST) // 86400)
        if (now + C.KST) % 86400 < C.REPORT_HOUR * 3600:
            d -= 1
        due = d * 86400 - C.KST + C.REPORT_HOUR * 3600
        if due < st or now - due > 9 * 3600:   # 하루가 지난 보고는 지금 수치로 꾸며 쓰지 않는다
            return
        g = time.gmtime(d * 86400); day = time.strftime("%Y-%m-%d", g)
        kinds = ["일일"] + (["주간"] if g.tm_wday == 6 else []) + (["월간"] if time.gmtime((d + 1) * 86400).tm_mday == 1 else [])
        for k in kinds:
            if not self.db.one("SELECT 1 FROM reports WHERE kind=? AND day=?", k, day):
                late = now - due
                body = self.talk.daily(day, k) + (f"\n\n예정보다 {late / 60:.0f}분 늦은 {kst(now)}에 작성했습니다." if late > 1200 else "")
                self.db.db.execute("INSERT INTO reports VALUES(?,?,?,?)", (k, day, now, body))

    def _notify(self, prev, now):
        b, db = self.bot, self.db
        if not b.on:
            return
        since = db.get("tg_since")
        if since is None:
            if not b.send("NEXUS AI 모의매매 비서가 연결됐습니다. 이 대화는 등록된 사용자만 사용할 수 있습니다.\n\n" + self.talk.a_start()):
                return
            db.set("tg_since", now); since = now
        for n, e in self.talk.accts:
            for r in e.s.q("SELECT * FROM trades WHERE ts>=? ORDER BY id", since):
                b.once(f"trade:{e.st['version'][0]}:{r['id']}", self.talk.trade(n, e, r))
            m = summary(e.s); x = m["day_pnl"] / m["day_base"]
            if abs(x) >= .03:
                b.once(f"move:{n}:{kst(now, '%Y%m%d')}:{x > 0}", f"[매매 알림] 모의매매 자산 변동\n{n} 오늘 {x:+.2%}, 총자산 {m['value']:,.0f}원")
        if prev and now - prev > 3600 and prev >= since:
            b.once(f"gap:{int(now)}", f"[시스템] 복구 알림\n{kst(prev)}부터 {(now - prev) / 60:.0f}분 동안 실행되지 않다가 다시 작동했습니다. 놓친 판단은 소급하지 않습니다.")
        six = int(now // 21600)
        for x in self.health():
            if x["state"] == "bad" and x["id"] in ("market", "engine", "db"):
                b.once(f"bad:{x['id']}:{six}", f"[시스템] {x['name']} 문제\n{x['detail']}")
        r = self.reports().get("risk")
        if r and r["view"] == -1:
            b.once(f"risk:{kst(now, '%Y%m%d')}", f"[분석 보고] 위험 경고\n{r['summary']}")
        from .agents import important
        if now - db.get("tg_news", 0) > 3 * 3600:
            new = [x for x in important(db.q("SELECT * FROM news WHERE ts>? ORDER BY ts DESC", max(now - 43200, since - 21600))) if not db.one("SELECT 1 FROM sent WHERE k=?", "news:" + x["id"])][:5]
            if new and b.send("[분석 보고] 주요 뉴스\n둘 이상의 매체가 보도했거나 공식 발표된 소식입니다.\n\n" + "\n".join(f"• {x['title']}\n   {x['source']}{'·' + x['also'].replace('|', '·') if x['also'] else ''}\n   {x['link']}" for x in new)):
                for x in new:
                    db.db.execute("INSERT OR IGNORE INTO sent VALUES(?,?)", ("news:" + x["id"], now))
                db.set("tg_news", now)
        for r in db.q("SELECT * FROM reports WHERE ts>=? ORDER BY ts", since):
            b.once(f"rep:{r['kind']}:{r['day']}", r["body"])
        for x in self.cost()["items"]:
            if x["state"] in ("yellow", "red"):
                b.once(f"cost:{x['name']}:{x['state']}:{kst(now, '%Y%m')}", f"[시스템] 무료 한도 {'도달' if x['state'] == 'red' else '접근'}\n{x['name']}: {x['usage']}\n" + ("분석 기능을 멈췄습니다. 기존 매매 엔진만 실행합니다." if x["state"] == "red" else "분석 주기를 두 배로 늘렸습니다."))

    # ── 대시보드 ─────────────────────────────────────
    def export(self, mode="live"):
        d = snapshot(self.bench, mode)
        if self.multi and self.multi.s.meta("start"):
            m = snapshot(self.multi, mode)
            d["multi"] = {k: m[k] for k in ("status", "start", "summary", "position", "strategy", "equity", "trades", "chain_ok", "events")}
            d["multi"]["decisions"] = m["decisions"][:60]
        nx = self.db
        R = self.reports()
        d["nexus"] = {"agents": [R.get(k) or self._empty(k) for k in A.ORDER], "health": self.health(), "cost": self.cost(), "reliability": self.reliability(),
                      "news": [{**{k: r[k] for k in ("ts", "source", "title", "link", "tone", "official")}, "cats": r["cats"].split("|"), "also": [x for x in r["also"].split("|") if x]} for r in nx.q("SELECT * FROM news ORDER BY ts DESC LIMIT 120")],
                      "reports": [dict(r) for r in nx.q("SELECT kind,day,ts,body FROM reports ORDER BY ts DESC LIMIT 60")], "sources": [dict(r) for r in nx.q("SELECT name,ok_ts,err_ts,err,ms,today,fails FROM sources ORDER BY name")],
                      "runs": [{**dict(r), "trigger": TRIG.get(r["trigger"], r["trigger"])} for r in nx.q("SELECT ts,trigger,sec,result FROM runs ORDER BY id DESC LIMIT 40")], "last_error": nx.get("last_error"), "last_run": nx.one("SELECT MAX(ts) FROM runs"),
                      "next_eval": (int(self.now() // C.BAR) + 1) * C.BAR, "research": self._research()}
        return d

    @staticmethod
    def _empty(k):
        n = A.INFO[k]
        return {"id": k, "no": n[0], "name": n[1], "role": n[2], "kind": n[3], "method": n[4], "every": n[6], "status": "wait", "ts": None, "next": None, "view": None, "view_label": "판단 불가", "summary": "첫 분석을 기다리고 있습니다.", "evidence": [], "sources": [], "limits": []}

    @staticmethod
    def _research():
        p = os.path.join(C.ROOT, "research", "results")
        try:
            with open(os.path.join(p, "run_001.json"), encoding="utf-8") as f:
                a = json.load(f)
            with open(os.path.join(p, "multi_tech_only.json"), encoding="utf-8") as f:
                m = json.load(f)
            return {"v1": a["result"], "hold": a["hold"], "m1": m, "trials": a["trials"], "roll30": a["roll30"], "cost_x": a["cost_x"]}
        except (OSError, KeyError, ValueError):
            return None

    def meetings(self):
        return [json.loads(r["body"]) for r in self.db.q("SELECT body FROM meetings ORDER BY bar_ts DESC LIMIT 90")]
