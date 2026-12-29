"""독립 안전 엔진. 에이전트·전략·CEO보다 위에 있으며, 모든 가상 주문은 check()를 통과해야 원장에 기록된다.
- 같은 입력이면 항상 같은 결과를 내는 규칙뿐이다. 에이전트가 부를 수 있는 '한도 변경' 기능은 존재하지 않는다.
- 확인할 수 없으면 막는다. 상태는 매번 DB에서 다시 읽고, 기록은 지우거나 고칠 수 없다(트리거 + 해시 연결)."""
import hashlib, json, math, os, sqlite3, time

HERE = os.path.dirname(os.path.abspath(__file__))
LIMITS = os.path.join(HERE, "limits.json")
CEIL = {"leverage_max": 3, "exposure_max": 1.5, "margin_max": 0.75, "risk_trade": 0.05, "daily": 0.15, "total": 0.40, "drawdown": 0.40, "streak": 10, "entries_day": 6}   # 한도 파일로도 넘을 수 없는 절대 상한
FLOOR = {"liq_distance_min": 0.15, "cooldown_liq_h": 24}
STATE = {"run": "정상 작동", "pause": "신규 진입 중지", "stop": "자동매매 전체 중지", "lock": "잠금"}
MOVE = {"pause": "pause", "stop": "stop", "lock": "lock", "resume": "run", "unlock": "stop"}
SCHEMA = """CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, level TEXT, acct TEXT, body TEXT, ref TEXT UNIQUE, prev TEXT, hash TEXT);
CREATE TRIGGER IF NOT EXISTS no_u BEFORE UPDATE ON log BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS no_d BEFORE DELETE ON log BEGIN SELECT RAISE(ABORT,'append-only'); END;"""


class SafetyBlock(Exception):
    """안전 엔진이 주문을 막음."""


class Unverified(Exception):
    """최신 정지 상태를 확인할 수 없음."""


def load_limits(path=LIMITS):
    """(한도, 지문). 형식이 틀리거나 절대 상한을 넘으면 예외 → 모든 신규 진입이 막힌다."""
    with open(path, "rb") as f:
        raw = f.read()
    L = json.loads(raw)
    if not 0 < L["bankrupt"] < 1:
        raise ValueError("bankrupt")
    for s in ("spot", "futures"):
        x = L[s]
        for k in ("daily", "total", "drawdown", "streak"):
            a, b = x[k]
            if not 0 < a <= b <= CEIL[k]:
                raise ValueError(f"{s}.{k}")
        for k in ("exposure_max", "entries_day") + (("leverage_max", "margin_max", "risk_trade") if s == "futures" else ()):
            if not 0 < x[k] <= CEIL[k]:
                raise ValueError(f"{s}.{k}")
    if L["spot"]["exposure_max"] > 1:
        raise ValueError("현물은 빚을 낼 수 없음")
    for k, v in FLOOR.items():
        if not L["futures"][k] >= v:
            raise ValueError(f"futures.{k}")
    for k in ("liq_warn", "liq_exit", "liq_count", "cooldown_loss_h", "spread_max", "mark_gap"):
        if not L["futures"][k] > 0:
            raise ValueError(f"futures.{k}")
    return L, hashlib.sha256(raw).hexdigest()


class Safety:
    def __init__(self, path, now=time.time, limits=LIMITS):
        self.path, self.now, self.broken, self.db = path, now, None, None
        self.probes = []        # 주문 직전에 바깥(GitHub·텔레그램)의 정지 명령을 확인하는 함수들
        self.L, self.sha, self.limits_err = None, None, None
        try:
            self._open()
        except Exception as e:
            self.broken = f"안전 기록을 열 수 없음({type(e).__name__})"
        try:
            self.L, self.sha = load_limits(limits)
            if not self.broken:
                old = self.last("limits")
                if not old or old["body"]["sha"] != self.sha:
                    self.log("limits", "warn" if old else "info", None, {"sha": self.sha, "limits": self.L, "text": "안전 한도 파일이 바뀌었습니다. 직접 바꾼 것이 아니라면 GitHub 계정을 확인해 주세요." if old else "안전 한도를 처음 적용했습니다.", "notify": bool(old)}, f"limits:{self.sha[:16]}:{int(self.now())}")
        except Exception as e:
            self.limits_err = f"안전 한도를 읽을 수 없음({type(e).__name__}: {e})"

    # ── 저장 ─────────────────────────────────────────
    def _ok(self, p):
        try:
            d = sqlite3.connect(p); ok = d.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            d.row_factory = sqlite3.Row
            ok = ok and self._chain_ok(d); d.close()
            return ok
        except sqlite3.DatabaseError:
            return False

    @staticmethod
    def _chain_ok(d):
        prev = "genesis"
        for r in d.execute("SELECT * FROM log ORDER BY id"):
            c = {k: r[k] for k in ("ts", "kind", "level", "acct", "body", "ref")}
            h = hashlib.sha256((prev + json.dumps(c, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()
            if r["prev"] != prev or r["hash"] != h:
                return False
            prev = h
        return True

    def _open(self):
        p, bak, rec = self.path, self.path + ".bak", False
        if not os.path.exists(p) and os.path.exists(bak) or os.path.exists(p) and not self._ok(p):
            if os.path.exists(p):
                os.replace(p, p + ".corrupt")
            if not (os.path.exists(bak) and self._ok(bak)):
                raise RuntimeError("정상 백업 없음")
            import shutil
            shutil.copy(bak, p); rec = True
        self.db = sqlite3.connect(p, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous=FULL"); self.db.executescript(SCHEMA)
        if not self.db.execute("SELECT 1 FROM log LIMIT 1").fetchone():
            self.log("init", "info", None, {"text": "안전 엔진을 시작했습니다."}, "init")
        if rec:
            self.log("recover", "warn", None, {"text": "손상된 안전 기록을 백업에서 복구했습니다. 안전을 위해 자동매매 전체를 중지합니다.", "notify": True}, f"recover:{int(self.now())}")
            self.command("stop", f"recover{int(self.now())}", "안전 엔진")

    def backup(self):
        if self.db:
            d = sqlite3.connect(self.path + ".bak.tmp"); self.db.backup(d); d.close(); os.replace(self.path + ".bak.tmp", self.path + ".bak")

    def log(self, kind, level, acct, body, ref):
        """새로 기록했으면 True. 같은 ref는 한 번만."""
        if self.db is None:
            return False
        own = not self.db.in_transaction
        if own:
            self.db.execute("BEGIN IMMEDIATE")
        try:
            new = self.db.execute("SELECT 1 FROM log WHERE ref=?", (ref,)).fetchone() is None
            if new:
                c = {"ts": float(self.now()), "kind": kind, "level": level, "acct": acct, "body": json.dumps(body, ensure_ascii=False, sort_keys=True), "ref": ref}
                r = self.db.execute("SELECT hash FROM log ORDER BY id DESC LIMIT 1").fetchone()
                prev = r[0] if r else "genesis"
                h = hashlib.sha256((prev + json.dumps(c, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()
                self.db.execute("INSERT INTO log(ts,kind,level,acct,body,ref,prev,hash) VALUES(?,?,?,?,?,?,?,?)", (*c.values(), prev, h))
            if own:
                self.db.execute("COMMIT")
            return new
        except BaseException:
            if own:
                self.db.execute("ROLLBACK")
            raise

    def rows(self, where="1", *a, n=200):
        return [{**dict(r), "body": json.loads(r["body"])} for r in self.db.execute(f"SELECT * FROM log WHERE {where} ORDER BY id DESC LIMIT {n}", a)] if self.db else []

    def last(self, kind, acct=None):
        r = self.rows("kind=? AND acct IS ?", kind, acct, n=1)
        return r[0] if r else None

    def verify(self):
        return self.broken is None and self._chain_ok(self.db)

    def attach(self, store, now):
        """계좌와 안전 기록이 짝이 맞는지 확인. 안전 기록만 사라졌다면 정지 이력도 사라진 것이므로 잠근다."""
        t = store.meta("safety_since")
        if t is None:
            store.set_meta("safety_since", now)
        elif not self.broken:
            i = self.db.execute("SELECT ts FROM log WHERE kind='init'").fetchone()
            if not i or i[0] > t + 1:
                self.broken = "안전 기록이 사라져 정지 상태를 확인할 수 없음"

    # ── 정지 상태 ─────────────────────────────────────
    def state(self):
        if self.broken:
            return "lock"
        r = self.db.execute("SELECT body FROM log WHERE kind='command' ORDER BY id DESC LIMIT 1").fetchone()
        return json.loads(r[0])["state"] if r else "run"

    def command(self, act, cid, src):
        """소유자 명령. (적용 여부, 설명). 잠금은 텔레그램 재개로 풀리지 않는다."""
        if act not in MOVE:
            raise ValueError("pause, stop, lock, resume, unlock만 가능합니다")
        if self.broken:
            return False, self.broken
        if self.db.execute("SELECT 1 FROM log WHERE ref IN(?,?)", (f"cmd:{cid}", f"deny:{cid}")).fetchone():
            return False, "이미 처리한 명령"
        st = self.state()
        bad = "잠금 상태는 GitHub의 '긴급 정지' 화면에서 잠금 해제를 먼저 해야 합니다" if st == "lock" and act in ("resume", "pause", "stop") else \
            "잠금 해제는 GitHub 화면에서만 할 수 있습니다" if act == "unlock" and src != "GitHub 화면" else "잠금 상태가 아닙니다" if act == "unlock" and st != "lock" else None
        if bad:
            self.log("denied", "warn", None, {"act": act, "src": src, "text": bad, "notify": False}, f"deny:{cid}")
            return False, bad
        self.log("command", "warn" if act != "resume" else "info", None, {"act": act, "state": MOVE[act], "from": st, "src": src, "text": f"{src}에서 '{STATE[MOVE[act]]}' 상태로 바꿨습니다.", "notify": True}, f"cmd:{cid}")
        return self.state() == MOVE[act], STATE[self.state()]

    def close_all(self, cid, src):
        """소유자가 확인한 보유분 정리. 이 시각 이전에 연 포지션에만 적용된다."""
        return False if self.broken else self.log("close", "warn", None, {"src": src, "text": f"{src}에서 보유분 전체 정리를 확인했습니다.", "notify": True}, f"close:{cid}")

    def close_wanted(self, opened):
        """정리 명령 뒤에 새로 연 포지션에는 적용하지 않는다."""
        r = None if self.broken else self.db.execute("SELECT id FROM log WHERE kind='close' AND ts>=? ORDER BY id DESC LIMIT 1", (opened,)).fetchone()
        return r and r[0]

    def resumed(self):
        """마지막으로 소유자가 재개를 승인한 시각. 연속 손실은 그 뒤부터 센다."""
        r = None if self.broken else self.db.execute("SELECT MAX(ts) FROM log WHERE kind='command' AND body LIKE '%\"act\": \"resume\"%'").fetchone()
        return (r and r[0]) or 0

    def fresh(self):
        """주문 직전 확인. 바깥에 아직 반영되지 않은 정지 명령이 있으면 지금 적용한다."""
        for p in self.probes:
            for act, cid, src in p():
                self.command(act, cid, src)
        return self.state()

    # ── 계좌 상태 ─────────────────────────────────────
    HARD = ("total", "drawdown", "liqcount")   # 재개 승인만으로는 풀리지 않는 중지

    def account(self, k):
        """(ok|hold|bankrupt, 이유들)"""
        if self.broken:
            return "hold", [self.broken]
        b = self.last("bankrupt", k)
        if b:
            return "bankrupt", [b["body"]["text"]]
        day = lambda t: int((t + 32400) // 86400)     # 하루 손실 중지는 승인해도 다음 날(한국시간)부터 풀린다
        one = lambda q, *a: (self.db.execute(q, a).fetchone() or [0])[0] or 0
        res = one("SELECT MAX(id) FROM log WHERE kind='command' AND body LIKE '%\"act\": \"resume\"%'")
        lim = one("SELECT MAX(id) FROM log WHERE kind='limits'")
        why = [r["body"]["text"] for r in self.rows("kind='suspend' AND acct=?", k) if r["id"] > res or r["body"]["type"] in self.HARD and lim < r["id"] or r["body"]["type"] == "daily" and day(r["ts"]) == day(self.now())]
        return ("hold", why) if why else ("ok", [])

    # ── 주문 심사 ─────────────────────────────────────
    def check(self, k, o, e):
        """막아야 하면 SafetyBlock. 검사 중 오류도 차단으로 처리한다(신규 진입)."""
        try:
            self._check(k, o, e)
        except SafetyBlock as x:
            if o["entry"]:
                over = getattr(x, "over", False)
                self.log("violation" if over else "block", "warn", k, {"text": str(x), "key": o["key"], "notify": over}, f"block:{k}:{o['key']}:{str(x)[:24]}")
            raise
        except Exception as x:
            if o["entry"]:
                self.log("block", "bad", k, {"text": f"안전 검사 오류({type(x).__name__})로 차단", "key": o["key"], "notify": True}, f"block:{k}:{o['key']}:err")
                raise SafetyBlock("안전 검사를 끝내지 못해 차단") from x
            if not o.get("protective"):
                raise SafetyBlock("안전 검사를 끝내지 못해 차단") from x

    def _check(self, k, o, e):
        def no(t, over=False):
            x = SafetyBlock(t); x.over = over; raise x
        if o.get("protective"):    # 위험을 줄이기만 하는 주문은 어떤 상태에서도 허용
            return
        try:
            st = self.fresh()
        except Unverified as x:
            if o["entry"]:
                no(f"최신 정지 상태를 확인할 수 없음({x})")
            st = self.state()
        if not o["entry"]:
            return no(f"{STATE[st]} 상태") if st in ("stop", "lock") else None
        if self.broken or self.limits_err:
            no(self.broken or self.limits_err)
        if st != "run":
            no(f"{STATE[st]} 상태")
        a, why = self.account(k)
        if a != "ok":
            no(("파산으로 영구 종료: " if a == "bankrupt" else "계좌 중지: ") + "; ".join(why))
        L, fut = self.L["futures" if o.get("fut") else "spot"], o.get("fut")
        def f(n):      # 빠졌거나 숫자가 아닌 값이면 예외 → 차단
            x = float(o[n])
            if not math.isfinite(x):
                raise ValueError(n)
            return x
        cash, eq, notional = f("cash"), f("equity"), f("notional")
        if not (eq > 0 and cash >= 0 and notional > 0 and f("price") > 0):
            no("잔고나 주문 금액이 올바르지 않음", True)
        if f("cost") > cash + 1e-6:
            no(f"보유 현금보다 큰 주문({o['cost']:,.0f} > {cash:,.0f}). 빚은 낼 수 없음", True)
        if o.get("missing"):
            no("필수 분석 자료 누락: " + o["missing"])
        now = self.now()
        ref = e.s.q("SELECT ts,price FROM equity ORDER BY ts DESC LIMIT 1")
        mv = f("krw") / ref[0]["price"] - 1 if ref else 0
        if ref and abs(mv) > (.10 if now - ref[0]["ts"] < 7200 else .25):
            no(f"{(now - ref[0]['ts']) / 3600:.1f}시간 만에 가격이 {mv:+.0%} 움직임. 시세 이상 가능성")
        n = e.s.one("SELECT COUNT(*) FROM trades WHERE side='BUY' AND ts>?", now - 86400)
        if n >= L["entries_day"]:
            no(f"하루 진입 한도 {L['entries_day']}회 도달")
        cap = self.cap(k, e, fut)
        if notional / eq > cap + 1e-6:
            no(f"노출 한도 초과: 자산의 {notional / eq:.0%} (한도 {cap:.0%})", True)
        if not fut:
            return
        lev, mg = f("lev"), f("margin")
        if lev > L["leverage_max"] + 1e-9:
            no(f"레버리지 {lev:g}배가 한도 {L['leverage_max']}배를 넘음", True)
        if abs(notional / mg / lev - 1) > .01:
            no("증거금과 레버리지가 맞지 않음", True)
        if mg > L["margin_max"] * cash + 1e-6:
            no(f"증거금 {mg / cash:.0%}가 한도 {L['margin_max']:.0%}를 넘음", True)
        px, liq, sl, d = f("price"), f("liq"), f("stop"), o["dir"]
        dist = (px - liq) / px * d
        if not dist >= L["liq_distance_min"]:
            no(f"청산가까지 {dist:.1%}. 최소 {L['liq_distance_min']:.0%} 필요", True)
        sd = (px - sl) / px * d
        if not 0 < sd < dist / 2:
            no("보호 손절선이 없거나 청산가에 너무 가까움", True)
        if sd * notional / eq > L["risk_trade"] * 1.05:
            no(f"한 번의 손절 예상 손실이 {sd * notional / eq:.1%}. 한도 {L['risk_trade']:.1%}", True)
        if f("spread") > L["spread_max"]:
            no(f"호가 차이 {o['spread']:.2%}가 한도 초과")
        if f("mark_gap") > L["mark_gap"]:
            no(f"두 거래소의 마크 가격이 {o['mark_gap']:.2%} 다름")
        c = e.s.q("SELECT ts,kind,pnl_u FROM ledger WHERE kind IN('CLOSE','STOP','LIQ') ORDER BY id DESC LIMIT 1")
        if c:
            h = L["cooldown_liq_h"] if c[0]["kind"] == "LIQ" else L["cooldown_loss_h"] if c[0]["pnl_u"] < 0 else 0
            if now - c[0]["ts"] < h * 3600:
                no(f"{'강제청산' if c[0]['kind'] == 'LIQ' else '손실'} 뒤 {h}시간 휴식 중")

    def cap(self, k, e, fut):
        """노출 상한. 주의 단계면 절반으로 줄이고, 손실 뒤에는 직전보다 크게 걸지 못한다(물타기·마틴게일 금지)."""
        L = self.L["futures" if fut else "spot"]
        c = L["exposure_max"]
        if any(self.now() - r["ts"] < 86400 for r in self.rows("kind='warn' AND acct=?", k, n=1)):
            c = c / 2
            r = e.s.q("SELECT frac,pnl_cent FROM trades WHERE side='SELL' ORDER BY id DESC LIMIT 1") if fut else []
            if r and r[0]["pnl_cent"] < 0 and r[0]["frac"]:
                c = min(c, r[0]["frac"])
        return c

    # ── 매 실행의 손실 감시 ───────────────────────────────
    def integrity(self, k, e):
        """지난 실행에서 본 마지막 거래가 그대로 있는지 확인(기록이 되돌려졌거나 바뀌면 계좌를 중지)."""
        n, h = e.s.tip()
        c = self.last("point", k)
        if c and e.s.hash_at(c["body"]["n"]) != c["body"]["hash"]:
            self.log("suspend", "bad", k, {"type": "integrity", "text": "거래 원장이 지난 실행의 기록과 맞지 않습니다.", "notify": True}, f"suspend:{k}:integrity:{c['id']}")
            return False
        if not c or c["body"]["n"] != n:
            self.log("point", "info", k, {"n": n, "hash": h}, f"point:{k}:{n}:{str(h)[:12]}")
        return True

    def review(self, k, m, fut=False, bench=False):
        """m: value start day_pnl day_base dd streak pf10 exposure liq_dist liqs. 단계별 조치를 기록하고 카드를 돌려준다."""
        L = self.L["futures" if fut else "spot"] if self.L else None
        ret, day = m["value"] / m["start"] - 1, m["day_pnl"] / m["day_base"] if m["day_base"] else 0
        d = time.strftime("%Y%m%d", time.gmtime(self.now() + 32400))
        T = {"daily": (max(0, -day), "오늘 손실"), "total": (max(0, -ret), "누적 손실"), "drawdown": (m["dd"], "고점 대비 낙폭"), "streak": (m["streak"], "연속 손실")}
        card = {"id": k, "value": m["value"], "ret": ret, "day": day, "dd": m["dd"], "streak": m["streak"], "exposure": m["exposure"], "liq_dist": m.get("liq_dist"), "liqs": m.get("liqs", 0), "bench": bench, "warn": [], "limits": L}
        if L and not bench and not self.broken:
            for t, (v, name) in T.items():
                w, h = L[t]; fm = (lambda x: f"{x}회") if t == "streak" else (lambda x: f"{x:.1%}")
                if v >= h:
                    if t != "streak" or self.account(k)[0] == "ok":
                        self.log("suspend", "bad", k, {"type": t, "value": v, "text": f"{name} {fm(v)}가 중지 한도 {fm(h)}에 도달해 새 진입을 막았습니다.", "notify": True}, f"suspend:{k}:{t}:{d}")
                elif v >= w:
                    card["warn"].append(f"{name} {fm(v)}")
                    self.log("warn", "warn", k, {"type": t, "value": v, "text": f"{name} {fm(v)}가 주의 한도 {fm(w)}를 넘었습니다. 하루 동안 진입 크기를 절반으로 줄입니다.", "notify": True}, f"warn:{k}:{t}:{d}")
            if m.get("pf10") is not None and m["pf10"] < .7:
                card["warn"].append("최근 10거래 성과 악화")
                self.log("warn", "warn", k, {"type": "decay", "value": m["pf10"], "text": f"최근 10거래의 손익비가 {m['pf10']:.2f}로 나빠졌습니다. 하루 동안 진입 크기를 절반으로 줄입니다.", "notify": True}, f"warn:{k}:decay:{d}")
            if fut:
                q = m.get("liq_dist")
                if q is not None and q < L["liq_warn"]:
                    card["warn"].append(f"청산가까지 {q:.1%}")
                    self.log("warn", "bad", k, {"type": "liq", "value": q, "text": f"청산가까지 {q:.1%} 남았습니다. {L['liq_exit']:.0%}보다 가까워지면 보호 종료합니다.", "notify": True}, f"warn:{k}:liq:{d}")
                if m.get("liqs", 0) >= L["liq_count"]:
                    self.log("suspend", "bad", k, {"type": "liqcount", "value": m["liqs"], "text": f"강제청산이 {m['liqs']}번 발생해 이 전략을 중지했습니다.", "notify": True}, f"suspend:{k}:liqcount:{m['liqs']}")
            if m["value"] <= self.L["bankrupt"] * m["start"]:
                self.log("bankrupt", "bad", k, {"value": m["value"], "text": f"남은 자산 {m['value']:,.0f}원. 원금의 {self.L['bankrupt']:.0%} 이하로 줄어 이 실험을 영구 종료했습니다. 다시 채우지 않습니다.", "notify": True}, f"bankrupt:{k}")
        s, why = self.account(k)
        card["state"], card["why"] = s, why
        card["level"] = "기준 계좌" if bench else "파산" if s == "bankrupt" else "중지" if s == "hold" else "주의" if card["warn"] else "정상"
        card["day_left"] = None if not L or bench else max(0.0, L["daily"][1] + min(0, day)) * m["day_base"]
        card["total_left"] = None if not L or bench else max(0.0, min(L["total"][1] + min(0, ret), 1) * m["start"])
        return card
