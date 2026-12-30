"""한 번의 실행을 조율한다: 명령 → 기존 전략 → 답장 → 분석 → 멀티 전략 → 회의 → 보고 → 알림.
기존 전략을 항상 먼저 실행하므로 외부 자료나 분석이 실패해도 기존 실험에는 영향이 없다."""
import json, os, time, traceback
from trader import config as C, strategy as S
from trader.engine import Engine, load_strategy
from trader.export import snapshot
from safety import STATE, Safety, Unverified, remote
from trader.market import DataError
from trader.stats import summary
from trader.store import Store
from . import agents as A, cost, families as FM, league, memory as MEM, multi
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

    def _quote(self, k):
        """20초 안에는 같은 호가를 돌려줘 모든 계좌가 같은 조건으로 체결되게 한다."""
        t, x = self._m.get(k, (None, None))
        if t is None or not 0 <= self._c.now() - t < 20:
            x = getattr(self._c, k)(); self._m[k] = (self._c.now(), x)
        return x

    def ticker(self):
        return self._quote("ticker")

    def orderbook(self, *a):
        return self._c.orderbook(*a) if a else self._quote("orderbook")

    def candles(self, *a, **k):
        key = (a, tuple(sorted(k.items())))
        if key not in self._m:
            self._m[key] = self._c.candles(*a, **k)
        return self._m[key]


class Hub:
    def __init__(self, db_path, client, fm=None):
        d = os.path.dirname(os.path.abspath(db_path))
        self.raw, self.client = client, Shared(client)
        self.safety = Safety(os.path.join(d, "safety.db"), self.now)
        self.bench = Engine(Store(db_path), self.client, safety=self.safety)
        with open(os.path.join(C.ROOT, "strategies", "m1.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.db = NexusDB(os.path.join(d, "nexus.db"))
        self.multi, self.multi_err = None, None
        try:
            self.multi = multi.MultiEngine(Store(os.path.join(d, "multi.db")), self.client, st, safety=self.safety)
            self.multi.risk = multi.risk_check
        except Exception as e:
            self.multi_err = repr(e)[:200]
        self.web, self.bot, self.talk = Web(self.db, self.now), Bot(self.db, self.now), Talk(self)
        self._cost = None
        MEM.setup(self.db)
        self.lab, self.lab_err = league.open_all(d, self.client, self._long, self.safety)
        self.fut, self.fut_err, self.cards = {}, {}, {}
        for k, v in league.FUT_FILES.items() if fm else ():
            from futures.engine import FutEngine
            from futures.store import FutStore
            try:
                with open(os.path.join(C.ROOT, "strategies", v + ".json"), encoding="utf-8") as f:
                    self.fut[k] = FutEngine(FutStore(os.path.join(d, v + ".db")), self.client, fm, json.load(f), C.DURATION, self.safety, k)
            except Exception as x:
                self.fut_err[k] = type(x).__name__
        self.ai, self.ai_err = None, None
        try:
            from claude_ai.desk import Desk
            self.ai = Desk(self, d)
        except Exception as x:      # Claude 계좌의 문제가 다른 계좌를 멈추지 않는다
            self.ai_err = type(x).__name__
        self.bot.stranger = lambda n: self.safety.log("intruder", "warn", None, {"text": f"등록되지 않은 사용자가 봇에 보낸 메시지 {n}건을 읽지 않고 버렸습니다. 명령은 실행되지 않았습니다.", "notify": True}, f"intruder:{int(self.now() // 86400)}")
        self.safety.probes = [self._probe_control, self._probe_telegram]
        self.research = self._load_research(os.path.join(d, "research.json"))
        self._lg = None

    @staticmethod
    def _load_research(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    @property
    def accts(self):
        """시작한 계좌만 [(기호, 이름, 엔진)]"""
        E = {"A": self.bench, "B": self.multi, **self.lab}
        return [(k, league.NAMES[k], E[k]) for k in league.NAMES if E.get(k) and E[k].s.meta("start")]

    @property
    def futs(self):
        return [(k, league.NAMES[k], e) for k, e in self.fut.items() if e.s.meta("start")]

    @property
    def all(self):
        return self.accts + self.futs + ([("I", league.NAMES["I"], self.ai.e)] if self.ai and self.ai.e.s.meta("start") else [])

    def _bars(self):
        import csv
        with open(os.path.join(C.ROOT, "data", "upbit_krw_btc_4h.csv")) as f:
            b = {int(r["ts"]): (int(r["ts"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))) for r in csv.DictReader(f)}
        b.update({r["ts"]: tuple(r) for r in self.bench.s.q("SELECT ts,o,h,l,c,v FROM candles")})
        last = self.bench.s.one("SELECT MAX(ts) FROM candles") or 0
        return [b[k] for k in sorted(b) if k <= last]    # 지금 시점 이후의 봉은 절대 쓰지 않는다

    def _long(self):
        """적응형 계좌용 긴 자료. 봉이 바뀔 때만 다시 만든다."""
        last = self.bench.s.one("SELECT MAX(ts) FROM candles")
        if not self._lg or self._lg.t[-1] != last:
            self._lg = S.Features([b for b in self._bars() if b[0] >= league.ANCHOR])
        return self._lg

    def now(self):
        return self.raw.now()

    def reports(self):
        return self.db.get("reports", {})

    def _save(self, r):
        if r["id"] in MEM.VOTERS and r["status"] != "error":
            self._safe("기억 참조", self._recall, r)
        d = self.reports(); d[r["id"]] = r; self.db.set("reports", d)

    def _recall(self, r):
        """이 에이전트가 과거에 같은 의견을 냈을 때의 결과를 근거에 함께 보여준다(투표 점수는 바꾸지 않음)."""
        F = self._features()
        g = FM.regime(F, len(F) - 1) if F else None
        n, m = MEM.recall(self.db, r["id"], r["view"], g[0] if g else None)
        r["evidence"].append(["실시간 기억", f"같은 의견·국면 {n}건" if n else "비교할 기록 없음", f"3일 뒤 평균 {m:+.2%}. 표본이 적으면 의미가 없습니다" if n else "3일이 지난 관측부터 채점합니다"])
        h = ((self.research or {}).get("agents", {}).get(r["id"], {}).get("horizons") or {}).get("3일")
        if h:
            r["evidence"].append(["과거 자료 성적", h["verdict"], f"의견 전환 {h['episodes']}회, 긍정 뒤 3일 {h['up_ret'] or 0:+.2%}" + (f", 부정 뒤 {h['dn_ret']:+.2%}" if h["dn_ret"] is not None else "")])

    # ── 안전 ─────────────────────────────────────────
    def control(self, act, cid, src="소유자"):
        """소유자 명령을 안전 기록에 먼저 남기고, 다시 읽어 확인한 결과를 돌려준다."""
        if act == "close":
            return self.safety.close_all(cid, src), "보유분 정리"
        if self._seen(cid):
            return False, "이미 처리한 명령"
        ok, why = self.safety.command(act, cid, src)
        if ok:
            for e in (self.bench, self.multi, *self.lab.values(), *self.fut.values(), self.ai and self.ai.e):
                if e:
                    e.s.event(self.now(), "warn", act, "안전 엔진 상태: " + why, f"control:{cid}")
        return ok, why

    def _seen(self, cid):
        return bool(self.bench.s.one("SELECT 1 FROM events WHERE ref=?", f"control:{cid}") or self.safety.rows("ref IN(?,?,?)", f"cmd:{cid}", f"deny:{cid}", f"close:{cid}", n=1))

    def _probe_control(self):
        """GitHub 화면에서 방금 누른 명령."""
        if not remote.on():
            return []
        _, c = remote.read()
        if not c or self._seen(c["id"]):
            return []
        if c["action"] == "close":
            self.safety.close_all(c["id"], "GitHub 화면"); return []
        return [(c["action"], c["id"], "GitHub 화면")]

    def _probe_telegram(self):
        """아직 처리하지 않은 텔레그램 정지 명령(메시지는 소비하지 않는다)."""
        return [(it, f"tg{u}", "텔레그램") for u, _, t in self.bot.peek() for it in [intent(t)] if it in ("stop", "pause", "lock")] if self.bot.on else []

    def persist(self, act, cid):
        """control 브랜치에도 남겨 재시작·재배포 뒤에도 유지. True 확인됨, False 실패, None 해당 없음(상시 실행 모드)."""
        if not remote.on():
            return None
        try:
            old, c = remote.read()
            if c and c["id"] != cid and not self._seen(c["id"]):    # 그 사이 들어온 명령을 먼저 적용
                self.control(c["action"], c["id"], "GitHub 화면")
                if act == "resume":
                    return False
            return remote.write(act, cid, old)
        except Unverified:
            return False

    def vitals(self, e):
        m, s = summary(e.s), e.s
        V = [r[0] for r in s.q("SELECT value FROM equity ORDER BY ts")]
        P = [r["pnl_cent"] for r in s.q("SELECT pnl_cent FROM trades WHERE side='SELL' ORDER BY id")]
        n = 0
        for r in s.q("SELECT pnl_cent FROM trades WHERE side='SELL' AND ts>? ORDER BY id DESC", self.safety.resumed()):
            if r["pnl_cent"] >= 0:
                break
            n += 1
        w, l = sum(x for x in P[-10:] if x > 0), -sum(x for x in P[-10:] if x < 0)
        out = {"value": m["value"], "start": C.START_KRW, "day_pnl": m["day_pnl"], "day_base": m["day_base"], "dd": 1 - m["value"] / max([C.START_KRW, *V]), "streak": n, "pf10": w / l if len(P) >= 10 and l else None, "exposure": 1 - m["cash"] / m["value"] if m["value"] > 0 else 0}
        if e.fut:
            i = e.info(); out.update(exposure=i["exposure"], liq_dist=i["liq_dist"], liqs=i["liqs"], lev=i["lev"])
        return out

    def _guard(self):
        """모든 계좌의 손실 단계를 다시 계산해 주의·중지·파산을 기록한다."""
        for k, n, e in self.all:
            self.cards[k] = {**self.safety.review(k, self.vitals(e), e.fut, k == "E"), "name": n}
        self.cards = {k: self.cards[k] for k in sorted(self.cards)}
        self.safety.backup()

    def _confirm(self, act):
        """재개·보유분 정리는 한 번 더 확인해야 실행된다. 확인번호는 30분 동안 한 번만 쓸 수 있다."""
        import hashlib, hmac, secrets
        code = f"{secrets.randbelow(900000) + 100000}"
        self.db.set("confirm", {"act": act, "h": hmac.new(self.bot.tok.encode(), f"{act}:{code}".encode(), hashlib.sha256).hexdigest(), "exp": self.now() + 1800, "tries": 0})
        return code

    def _confirmed(self, text):
        import hashlib, hmac, re
        m = re.search(r"\b(\d{6})\b", text); c = self.db.get("confirm")
        if not c or not m or self.now() > c["exp"] or c["tries"] >= 5:
            return None
        if hmac.compare_digest(c["h"], hmac.new(self.bot.tok.encode(), f"{c['act']}:{m[1]}".encode(), hashlib.sha256).hexdigest()):
            self.db.set("confirm", None)      # 재사용 방지
            return c["act"]
        self.db.set("confirm", {**c, "tries": c["tries"] + 1})
        return None

    def _commands(self, msgs):
        """정지 계열 명령을 매매보다 먼저 처리한다. {메시지 번호: (명령, 성공, 설명, 영구 저장)}"""
        out = {}
        for uid, _, text in msgs:
            it = intent(text)
            if it == "confirm":
                act = self._confirmed(text)
                if act == "resume":
                    try:
                        self.safety.fresh()          # 방금 들어온 정지가 있으면 재개하지 않는다
                    except Unverified as x:
                        out[uid] = ("resume", False, str(x), False); continue
                it = act or "badcode"
            elif it in ("resume", "close"):
                out[uid] = ("ask_" + it, True, self._confirm(it), None); continue
            if it in ("stop", "pause", "lock", "resume", "close"):
                ok, why = self.control(it, f"tg{uid}", "텔레그램")
                ok = ok or it != "close" and self._seen(f"tg{uid}") and self.safety.state() == {"resume": "run"}.get(it, it)
                out[uid] = (it, ok, why, self.persist(it, f"tg{uid}") if ok else None)
            elif it == "badcode":
                out[uid] = (it, False, "", None)
        return out

    # ── 실행 ─────────────────────────────────────────
    def run(self, trigger="manual"):
        t0, now, codes = time.time(), self.now(), []
        self.client._m.clear(); self.web.dead.clear(); self._cost = None
        prev = self.db.one("SELECT MAX(ts) FROM runs")
        msgs = self._safe("텔레그램 수신", self.bot.poll) or []
        self._done = self._safe("정지 명령", self._commands, msgs) or {}
        self._safe("정지 명령 답장", self._reply, [m for m in msgs if m[0] in self._done])
        msgs = [m for m in msgs if m[0] not in self._done]
        res = self._tick(self.bench, codes)
        end = self.bench.s.meta("end")
        for e in self.lab.values() if res in ("ok", "finished") and end else ():
            if e.s.meta("start") is None:
                if res == "finished":
                    continue
                e.duration = end - self.now()    # 기존 실험과 같은 날 종료
            self._tick(e, codes)
        self._futures("G", res, end, codes)
        self._safe("안전 감시", self._guard)
        self._safe("거래 복기", self._review)
        self._safe("매매 알림", self._notify_trades)     # 외부 자료를 받기 전에 먼저 보낸다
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
            self._safe("거래 복기", self._review)
            self._safe("매매 알림", self._notify_trades)
            self._safe("회의", self._meeting)
            self._safe("기억", self._remember)
        elif self.multi and res == "finished":
            self._tick(self.multi, codes)
        self._futures("H", res, end, codes)
        self._claude(res, end, codes)
        self._safe("변동 감시", self._watch)
        self._safe("안전 감시", self._guard)
        self._safe("매매 알림", self._notify_trades)
        self._safe("성과 분석", self._perf)
        self.db.db.execute("INSERT INTO runs(ts,trigger,sec,result) VALUES(?,?,?,?)", (now, trigger, time.time() - t0, "error" if codes else res))
        self._cost = None
        self._safe("연구 예약", self._ask_research, now)
        self._safe("정기 보고", self._periodic)
        self._safe("알림", self._notify, prev, now)
        self.db.prune(now)
        return "error" if codes else res

    def _futures(self, k, res, end, codes):
        e = self.fut.get(k)
        if not e or not end or e.s.meta("start") is None and res != "ok":
            return
        if e.s.meta("start") is None:
            e.duration = end - self.now()      # 기존 실험과 같은 날 종료
        e.reports = self.reports()
        self._tick(e, codes)

    def _claude(self, res, end, codes):
        """검증된 Claude 보고서가 있으면 실행한다. 없으면 기다리며, 보유분의 보호 손절만 확인한다."""
        a = self.ai
        if not a or not end or a.e.s.meta("start") is None and res != "ok":
            return
        a.e.report = None
        self._safe("Claude 보고서 받기", a.receive)
        if a.e.s.meta("start") is None:
            a.e.duration = end - self.now()      # 기존 실험과 같은 날 종료
        self._tick(a.e, codes)
        self._safe("Claude 기록", a.record)
        self._safe("Claude 예측 채점", a.settle)

    def _watch(self):
        """변동 감시와, 설정돼 있을 때만 하는 급변 추가 분석."""
        from . import watch
        watch.scan(self)
        if not self.ai:
            return
        from claude_ai import compact
        now, a = self.now(), self.ai
        for r in self.db.q("SELECT * FROM watch WHERE level='high' AND ts>? ORDER BY ts", now - 7200):
            done = self.db.get(f"watch_msg:{r['id']}")
            if done:      # 이미 처리한 사건. 전송에 실패했을 때만 다시 보낸다
                self.bot.once(f"watch:{r['id']}", done)
                continue
            nx, last = a.next_time(), a.db.last()
            url, tok = os.environ.get("CLAUDE_FIRE_URL", ""), os.environ.get("CLAUDE_FIRE_TOKEN", "")
            cap, n = compact.budget()
            why = "추가 분석 기능이 꺼져 있음" if not (url and tok) else "하루 추가 분석 한도 사용" if self.db.one("SELECT COUNT(*) FROM sent WHERE k LIKE 'fired:%' AND ts>?", now - 86400) >= n else \
                "정기 분석이 곧 시작됨" if nx - now < 3600 else "방금 분석을 마침" if last and now - last["ts"] < 3600 else "사용량 상한에 도달" if a.spent(now) >= cap else None
            if not why:
                self.db.db.execute("INSERT OR IGNORE INTO sent VALUES(?,?)", (f"fired:{r['id']}", now))      # 실패해도 다시 부르지 않는다
                why = "추가 분석 요청 실패" if not self._fire(url, tok) else None
            t = "Claude 추가 분석을 요청했습니다. 보통 20분 안에 결과가 옵니다." if not why else f"다음 정기 분석({time.strftime('%H:%M', time.gmtime(nx + C.KST))})에 이 내용을 전달합니다. ({why})"
            m = f"[감시] {r['kind']}\n{r['text']}\n\n{t}\n약 15분 간격으로 확인한 값이며 실시간이 아닙니다."
            self.db.set(f"watch_msg:{r['id']}", m)
            self.bot.once(f"watch:{r['id']}", m)
            if r["k"].startswith("news:"):      # 같은 기사를 뉴스 알림으로 또 보내지 않는다
                self.db.db.execute("INSERT OR IGNORE INTO sent VALUES(?,?)", (r["k"], now))

    def _fire(self, url, tok):
        import re, urllib.request
        if not re.fullmatch(r"https://api\.anthropic\.com/v1/claude_code/routines/trig_\w+/fire", url):
            return False
        try:
            urllib.request.urlopen(urllib.request.Request(url, b"{}", {"Authorization": "Bearer " + tok, "anthropic-beta": "experimental-cc-routine-2026-04-01", "anthropic-version": "2023-06-01", "Content-Type": "application/json"}), timeout=20).close()
        except OSError:
            return False
        self.db.set("ai_fired", self.now())
        return True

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

    # ── 학습 ─────────────────────────────────────────
    def expect(self):
        """복기에서 비교할 '과거 백테스트의 평균 손익'"""
        P = (self.research or {}).get("portfolios", {})
        return {k: {"avg_win": v["avg_win"], "avg_loss": v["avg_loss"]} for k, v in P.items()}

    def _review(self):
        if any(e.s.one("SELECT 1 FROM trades WHERE side='SELL' LIMIT 1") for _, _, e in self.accts):
            F = self._features()
            if F:
                MEM.run_reviews(self.db, self.accts, F, self.now(), self.expect())

    def _remember(self):
        F = self._features()
        if F:
            MEM.remember(self.db, F)
            MEM.settle(self.db, list(zip(F.t, F.c)), self.now())
        for e in (self.research or {}).get("experiments", []):
            MEM.lesson(self.db, e["ts"], "lab", "연구", f"{e['hyp']} {e['title']}: {e['verdict']}" + (f" ({'; '.join(e['reasons'])})" if e["reasons"] else ""), "exp:" + e["hyp"])

    def _ask_research(self, now):
        """연구 작업이 하루 넘게 돌지 않았으면 깨운다. 비용이 확실히 무료일 때만."""
        if os.environ.get("GITHUB_ACTIONS") != "true" or not os.environ.get("GITHUB_TOKEN") or self.cost()["eco"] or self.db.get("visibility", {}).get("v") != "public":
            return
        last, tried = (self.research or {}).get("ts", 0), self.db.get("research_asked", 0)
        hour = (now + C.KST) % 86400 / 3600
        if now - tried < 6 * 3600 or not (now - last > 30 * 3600 or now - last > 18 * 3600 and 2 <= hour < 7):
            return
        import urllib.request
        self.db.set("research_asked", now)
        urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/research.yml/dispatches", b'{"ref":"main"}',
                               {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json", "User-Agent": "nexus", "Content-Type": "application/json"}), timeout=15).close()

    def learn(self):
        """학습 센터용 자료. 모두 저장된 기록에서 꺼낸다."""
        q = self.db.q
        return {"research": self.research, "memory": {k: MEM.live_score(self.db, k) for k in A.ORDER}, "memory_rows": self.db.one("SELECT COUNT(*) FROM memory"), "outcome_rows": self.db.one("SELECT COUNT(*) FROM outcomes"),
                "recent": [{"agent": r["agent"], "ts": r["ts"], "view": r["view"], "regime": r["regime"], "price": r["price"], "summary": json.loads(r["body"])["summary"], "out": {str(o["hours"]): [o["ret"], o["hit"]] for o in q("SELECT * FROM outcomes WHERE mem_id=?", r["id"])}} for r in q("SELECT * FROM memory WHERE agent IN ('tech','macro','news','whale','senti') ORDER BY bar_ts DESC, id LIMIT 150")],
                "lessons": [dict(r) for r in q("SELECT ts,agent,kind,text FROM lessons ORDER BY ts DESC LIMIT 80")],
                "reviews": [{**json.loads(r["body"]), "follow": (json.loads(r["f"])["text"] if r["f"] else None)} for r in q("SELECT r.body,f.body f FROM reviews r LEFT JOIN followups f ON f.key=r.key ORDER BY r.ts DESC LIMIT 40")]}

    def _reply(self, msgs):
        for uid, date, text in msgs:
            it = intent(text)
            if uid in self._done:
                out = self.talk.command(*self._done[uid])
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
        X = self.research
        if X and now - X["ts"] < 3 * 86400:
            P, E = X["portfolios"], X["experiments"]
            ok = sum(e["verdict"] == "통과" for e in E)
            ev = [[f"{k} {league.NAMES[k]}", f"180일 {v['windows']['180일']['ret']:+.1%}", f"최대 낙폭 {v['windows']['180일']['mdd']:.1%}, 거래 {v['windows']['180일']['trades']}회"] for k, v in P.items()]
            return A.rep("lab", now, f"가설 {len(E)}개를 시험해 {ok}개가 통과했고 {len(E) - ok}개는 기각했습니다. 자동으로 적용한 변경은 없습니다.", None, ev + [["현재 시장 국면", X["regime"][0], X["regime"][1]]], ["업비트 과거 시세", "Coin Metrics", "FRED", "Alternative.me"], ["과거 성적이 미래에도 이어진다는 보장은 없습니다."])
        b = self._bars()
        r = A.lab(now, S.Features(b)); r.pop("table", None)
        return r

    def _perf(self):
        now, R = self.now(), self.reports().get("perf")
        E = [(n, e) for _, n, e in self.accts]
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
        m = self.safety.state()
        lastrun = db.one("SELECT MAX(ts) FROM runs")
        fin = s.meta("finished")
        add("engine", "매매 엔진", "off" if fin else "bad" if broken and ev["kind"] == "error" else "warn" if m != "run" else "ok" if eq else "off", eq,
            "실험 종료" if fin else "오류 발생, 다음 실행에서 재시도" if broken and ev["kind"] == "error" else ("마지막 실행 성공" if eq else "실행 전") if m == "run" else STATE[m])
        hold = [k for k, c in self.cards.items() if c["state"] != "ok"]
        sb = self.safety.broken or self.safety.limits_err or (None if self.safety.verify() else "안전 기록의 해시가 맞지 않음")
        add("safety", "안전 엔진", "bad" if sb else "warn" if m != "run" or hold else "ok", lastrun, sb or f"상태: {STATE[m]}" + (f", 중지된 계좌 {', '.join(hold)}" if hold else ", 모든 주문을 심사하고 있습니다"))
        if self.fut or self.fut_err:
            fx = [(k, e.s.q("SELECT ts,msg FROM events WHERE kind IN('data_pause','error') ORDER BY id DESC LIMIT 1"), e.s.one("SELECT MAX(ts) FROM fstate") or 0) for k, e in self.fut.items()]
            stuck = [k for k, r, t in fx if r and r[0]["ts"] > t]
            t = max((t for _, _, t in fx), default=0) or None
            add("futures", "선물 시세", "bad" if stuck or self.fut_err else "ok" if t else "off", t, f"계좌 {', '.join(stuck or self.fut_err)} 처리 중단: " + (next(r[0]["msg"] for k, r, _ in fx if k in stuck)[-60:].strip() if stuck else "원장을 열 수 없음") if stuck or self.fut_err else "OKX 공개 시세 정상 수신, Kraken과 교차 확인" if t else "첫 실행 전")
        R = self.reports()
        bad = [R[k]["name"] for k in R if R[k]["status"] == "error"]
        old = [R[k]["name"] for k in R if k in ("macro", "news", "whale", "senti") and now - R[k]["ts"] > 2.5 * A.INFO[k][5] + 3600]
        add("agents", "AI 에이전트", "off" if not R else "warn" if bad or old or len(R) < 9 else "ok", max((r["ts"] for r in R.values()), default=None),
            f"9개 중 {len(R) - len(set(bad + old))}개 정상" + (f", 확인 필요: {', '.join(sorted(set(bad + old)))}" if bad or old else ""))
        bad = [k for k, _, e in self.all if not e.s.verify()] + ([] if s.one("PRAGMA quick_check") == "ok" else ["A"])
        err = (["B"] if self.multi_err else []) + list(self.lab_err) + list(self.fut_err)
        add("db", "데이터베이스", "bad" if bad or err else "ok", lastrun, f"무결성 검사 실패: 계좌 {', '.join(sorted(set(bad + err)))}" if bad or err else f"계좌 {len(self.all)}개 무결성 검사 통과")
        h = db.get("tg_health")
        wait = db.one("SELECT COUNT(*) FROM outbox WHERE sent_ts IS NULL")
        add("telegram", "텔레그램 봇", "off" if not self.bot.on else "bad" if not h or not h["ok"] else "warn" if wait else "ok", h["ts"] if h and self.bot.on else None,
            "연결 정보를 등록해야 합니다" if not self.bot.tok else "사용자 ID를 등록해야 합니다" if not self.bot.uid else ("정상 연결" + (f", 보내지 못해 다시 시도 중인 알림 {wait}건" if wait else "")) if h and h["ok"] else f"연결 실패 {h['err'] if h else ''}")
        if self.ai_err or self.ai:
            s = self.ai and self.ai.status()
            add("claude", "Claude 분석", "bad" if self.ai_err else s["state"], s and s["last"], "Claude 기억 DB를 열 수 없음" if self.ai_err else s["text"])
        X = self.research
        add("research", "전략 연구", "off" if not X else "warn" if now - X["ts"] > 48 * 3600 else "ok", X and X["ts"], "첫 연구 결과를 기다리고 있습니다" if not X else f"가설 {len(X['experiments'])}개 시험 완료, 남은 가설 {len(X['queue'])}개")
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

    def _notify_trades(self):
        since = self.db.get("tg_since")
        if not self.bot.on or since is None:
            return
        for k, n, e in self.accts:
            for r in e.s.q("SELECT * FROM trades WHERE ts>=? ORDER BY id", since):
                self.bot.once(f"trade:{e.st['version'][0]}:{r['id']}", lambda: self.talk.trade(k, n, e, r))
        if self.ai:
            for r in self.ai.e.s.q("SELECT * FROM trades WHERE ts>=? ORDER BY id", since):
                self.bot.once(f"trade:I:{r['id']}", lambda: self.talk.trade("I", league.NAMES["I"], self.ai.e, r))
            for r in self.ai.db.q("SELECT r.id FROM reports r JOIN execs e ON e.id=r.id WHERE r.ts>=? ORDER BY r.ts", since):
                self.bot.once(f"claude:{r['id']}", lambda: self.talk.claude_report(r["id"]))
            late = self.ai.overdue()
            if late:
                self.bot.once(f"claude_late:{late[0]}", f"[Claude] 정기 분석이 오지 않았습니다\n예정 {time.strftime('%m-%d %H:%M', time.gmtime(late[0] + 720 + C.KST))}, 90분 넘게 확인되지 않았습니다.\n이유: {late[1]}\nClaude 구독 한도에 걸렸거나 예약이 실패했을 수 있습니다. 계좌 I는 그대로 두고 다음 분석을 기다립니다.")
            for r in self.ai.db.q("SELECT * FROM skips WHERE ts>=?", since):
                self.bot.once(f"claude_skip:{r['cycle']}", f"[Claude] 이번 정기 분석을 건너뜁니다\n{r['why']}. 구독 사용량을 아끼기 위한 자동 조치이며 청구는 없습니다.")
            for r in self.ai.db.q("SELECT id,reason FROM reports WHERE status='rejected' AND ts>=? ORDER BY ts", since):
                self.bot.once(f"claude:{r['id']}", f"[Claude] 보고서 거부\n받은 Claude 보고서가 검증을 통과하지 못해 실행하지 않았습니다.\n이유: {r['reason']}\n계좌는 그대로 두고 다음 분석을 기다립니다.")
        for k, n, e in self.futs:
            for r in e.s.q("SELECT * FROM ledger WHERE kind IN('OPEN','CLOSE','STOP','LIQ') AND ts>=? ORDER BY id", since):
                self.bot.once(f"trade:{k}:{r['id']}", lambda: self.talk.ftrade(k, n, e, r))
        for r in reversed(self.safety.rows("ts>=?", since, n=300)):
            if r["body"].get("notify"):
                self.bot.once(f"safety:{r['id']}", lambda: self.talk.safety_event(r))

    def _notify(self, prev, now):
        b, db = self.bot, self.db
        if not b.on:
            return
        since = db.get("tg_since")
        if since is None:
            if not b.send("NEXUS AI 모의매매 비서가 연결됐습니다. 이 대화는 등록된 사용자만 사용할 수 있습니다.\n\n" + self.talk.a_start()):
                return
            db.set("tg_since", now); since = now
        self._notify_trades()
        for k, n, e in self.all:
            m = summary(e.s); x = m["day_pnl"] / m["day_base"]
            if abs(x) >= .03:
                b.once(f"move:{n}:{kst(now, '%Y%m%d')}:{x > 0}", f"[매매 알림] 모의매매 자산 변동\n{k} {n} 오늘 {x:+.2%}, 총자산 {m['value']:,.0f}원")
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
        d["accounts"] = {}
        for k, n, e in self.accts:
            m = d if k == "A" else snapshot(e, mode)
            q = m["equity"]; st = max(1, len(q) // 600)
            d["accounts"][k] = {**{x: m[x] for x in ("status", "start", "summary", "position", "strategy", "trades", "chain_ok")}, "id": k, "name": n, "equity": q[::st] + ([q[-1]] if q and (len(q) - 1) % st else []), "decisions": m["decisions"][:60 if k in "AB" else 24]}
        for x in ("equity", "trades", "decisions", "position", "strategy"):
            d.pop(x)
        d["league"] = league.table(self.accts)
        d["versus"] = league.versus(self.all)
        d["futures"] = {k: self._fut_export(k, n, e) for k, n, e in self.futs}
        d["safety"] = self._safety_export()
        from . import watch
        d["monitor"] = watch.interval(self)
        if self.ai:
            d["claude"] = self.ai.export()
            if self.ai.e.s.meta("start"):
                m = snapshot(self.ai.e, mode); q = m["equity"]; st = max(1, len(q) // 600)
                d["claude"]["account"] = {**{x: m[x] for x in ("status", "start", "summary", "position", "strategy", "trades", "chain_ok")}, "id": "I", "name": league.NAMES["I"], "equity": q[::st] + ([q[-1]] if q and (len(q) - 1) % st else []), "decisions": m["decisions"][:60]}
        nx = self.db
        R = self.reports()
        d["nexus"] = {"agents": [R.get(k) or self._empty(k) for k in A.ORDER], "health": self.health(), "cost": self.cost(), "reliability": self.reliability(),
                      "news": [{**{k: r[k] for k in ("ts", "source", "title", "link", "tone", "official")}, "cats": r["cats"].split("|"), "also": [x for x in r["also"].split("|") if x]} for r in nx.q("SELECT * FROM news ORDER BY ts DESC LIMIT 120")],
                      "reports": [dict(r) for r in nx.q("SELECT kind,day,ts,body FROM reports ORDER BY ts DESC LIMIT 60")], "sources": [dict(r) for r in nx.q("SELECT name,ok_ts,err_ts,err,ms,today,fails FROM sources ORDER BY name")],
                      "runs": [{**dict(r), "trigger": TRIG.get(r["trigger"], r["trigger"])} for r in nx.q("SELECT ts,trigger,sec,result FROM runs ORDER BY id DESC LIMIT 40")], "last_error": nx.get("last_error"), "last_run": nx.one("SELECT MAX(ts) FROM runs"),
                      "next_eval": (int(self.now() // C.BAR) + 1) * C.BAR, "notices": [dict(r) for r in nx.q("SELECT * FROM outbox ORDER BY first_ts DESC LIMIT 15")]}
        return d

    def _fut_export(self, k, n, e):
        s = e.s; q = [[round(r["ts"]), round(r["value"]), round(r["hold"])] for r in s.q("SELECT ts,value,hold FROM equity ORDER BY ts")]
        st = max(1, len(q) // 600)
        J = lambda r: (lambda x: x["why"] if isinstance(x, dict) and "why" in x else x)(json.loads(r["reasons"]))
        return {"id": k, "name": n, "start": s.meta("start"), "summary": summary(s), "info": e.info(), "strategy": e.st, "equity": q[::st] + ([q[-1]] if q and (len(q) - 1) % st else []), "chain_ok": s.verify(),
                "trades": [{**{x: r[x] for x in ("id", "ts", "kind", "dir", "price", "lev", "stop")}, "btc": r["sat"] / 1e8, "fee": r["fee_u"] / 1e6, "pnl": None if r["pnl_u"] is None else r["pnl_u"] / 1e6, "reasons": J(r)} for r in s.q("SELECT * FROM ledger WHERE kind<>'FUND' ORDER BY id DESC LIMIT 100")],
                "decisions": [{**{x: r[x] for x in ("ts", "bar_ts", "action", "price")}, "reasons": J(r)} for r in s.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 24")],
                "orders": [dict(r) for r in s.q("SELECT ts,status,want,why FROM orders WHERE status<>'NEW' ORDER BY id DESC LIMIT 30")]}

    def _safety_export(self):
        s = self.safety
        R = s.rows("kind NOT IN('point')", n=300)
        n = lambda *k: s.db.execute(f"SELECT COUNT(*) FROM log WHERE kind IN({','.join('?' * len(k))})", k).fetchone()[0] if s.db else None
        err = sum(e.s.one("SELECT COUNT(*) FROM events WHERE kind IN('error','data_pause')") for _, _, e in self.all)
        return {"state": s.state(), "label": STATE[s.state()], "broken": s.broken or s.limits_err, "chain_ok": s.verify(), "limits": s.L, "limits_sha": s.sha and s.sha[:12], "cards": self.cards, "violations": n("violation"), "blocks": n("block", "violation"), "liquidations": n("liquidation"), "errors": err,
                "checked": self.now(), "log": [{"ts": r["ts"], "kind": r["kind"], "level": r["level"], "acct": r["acct"], "text": r["body"].get("text", "")} for r in R], "command": next(({"ts": r["ts"], "src": r["body"]["src"], "act": r["body"]["act"]} for r in R if r["kind"] == "command"), None)}

    @staticmethod
    def _empty(k):
        n = A.INFO[k]
        return {"id": k, "no": n[0], "name": n[1], "role": n[2], "kind": n[3], "method": n[4], "every": n[6], "status": "wait", "ts": None, "next": None, "view": None, "view_label": "판단 불가", "summary": "첫 분석을 기다리고 있습니다.", "evidence": [], "sources": [], "limits": []}

    def meetings(self):
        return [json.loads(r["body"]) for r in self.db.q("SELECT body FROM meetings ORDER BY bar_ts DESC LIMIT 90")]
