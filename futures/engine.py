"""가상 격리마진 선물 엔진. 실제 주문 기능은 없다. 한 번의 실행:
① 지난 확인 이후의 마크 가격 경로로 펀딩·보호 손절·강제청산을 시간순 처리 ② 새 4시간봉이면 판단
③ 주문 기록 → 2초 지연 → 호가를 다시 받아 안전 엔진 심사 → 체결. 중간에 멈추면 진입 주문은 취소하고 소급 체결하지 않는다."""
import json, math, time, traceback
from contextlib import contextmanager
from trader import config as C, strategy as S
from trader.engine import Engine
from trader.market import DataError
from safety import SafetyBlock
from . import model as M, strategy as FS

U = 1_000_000
DIR = {1: "롱", -1: "숏"}
DELAY = 2


class FutEngine(Engine):
    fut, votes = True, None
    reports = {}      # hub가 매 실행마다 에이전트 보고서를 넣는다

    def __init__(self, store, client, fm, strategy, duration, safety, acct):
        super().__init__(store, client, strategy, duration, safety)
        self.fm, self.acct = fm, acct

    # ── 상태 ─────────────────────────────────────────
    def position(self):
        o = self.s.q("SELECT * FROM ledger WHERE kind IN('OPEN','CLOSE','STOP','LIQ') ORDER BY id DESC LIMIT 1")
        if not o or o[0]["kind"] != "OPEN":
            return None
        r = o[0]
        F = [x[0] for x in self.s.q("SELECT d_u FROM ledger WHERE kind='FUND' AND id>?", r["id"])]
        c = [x[0] for x in self.s.q("SELECT c FROM candles WHERE ts+?>?", C.BAR, r["ts"])] + [r["price"]]
        # 낸 펀딩은 격리 증거금에서 빠져 청산가가 가까워진다. 받은 펀딩으로 증거금을 늘려 주지는 않는다.
        mg = max(1, r["margin_u"] + sum(x for x in F if x < 0))
        mmr = json.loads(r["reasons"])["mmr"]
        return {"id": r["id"], "dir": r["dir"], "entry": r["price"], "price": r["price"], "ts": r["ts"], "sat": r["sat"], "margin0": r["margin_u"], "margin": mg, "lev": r["lev"], "stop": r["stop"], "fee_u": r["fee_u"], "fund_u": sum(F),
                "liq": M.liq_price(r["dir"], r["price"], r["sat"], mg / U, mmr), "best": (max if r["dir"] > 0 else min)(c), "frac": r["frac"]}

    @contextmanager
    def tx(self):
        self.s.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.s.db.execute("COMMIT")
        except BaseException:
            if self.s.db.in_transaction:
                self.s.db.execute("ROLLBACK")
            raise

    def _bars(self, now):
        s, need = self.s, int(now // C.BAR) * C.BAR - C.BAR
        if (s.one("SELECT MAX(ts) FROM candles") or 0) < need:
            to = None
            for _ in range(20):
                have = s.one("SELECT MAX(ts) FROM candles WHERE ts<?", to or 9e18)
                R = self.fm.bars(to)
                for b in R:
                    if b[0] + C.BAR <= now:
                        if not 0 < b[3] <= min(b[1], b[4]) <= max(b[1], b[4]) <= b[2]:
                            raise DataError("비정상 선물 봉")
                        s.db.execute("INSERT OR IGNORE INTO candles VALUES(?,?,?,?,?,?)", b)
                n = s.one("SELECT COUNT(*) FROM candles")
                if not R or n >= S.WARMUP + 380 and have is not None and R[0][0] <= have + C.BAR or n >= S.WARMUP + 380 and have is None:
                    break
                to = R[0][0]
        if s.one("SELECT MAX(ts) FROM candles") != need:
            raise DataError("방금 완성된 선물 4시간봉이 아직 제공되지 않음")

    def quote(self, now):
        mk, t = self.fm.mark()
        if now - t > C.MAX_TICK_AGE or t - now > 60:
            raise DataError("마크 가격이 오래됐거나 시계가 맞지 않음")
        if not mk > 0:
            raise DataError("마크 가격 이상")
        return mk

    # ── ① 지난 구간 처리 ───────────────────────────────
    def _settle(self, now, mk, fx):
        """마크 가격 경로를 시간순으로 따라가며 펀딩 → 청산 → 손절을 확인한다. 돌려주는 값: 확인을 마친 시각."""
        p = self.position()
        upto = self.s.one("SELECT MAX(upto) FROM fstate") or now
        if not p:
            return now
        a, b = max(upto, math.ceil(p["ts"] / 60) * 60), now // 60 * 60
        if b > a:
            path, st = self.fm.path(a // 60 * 60, b)
            if len(path) * st < (b - a) * .97 - 2 * st:
                raise DataError("선물 가격 경로가 비어 있어 청산 여부를 확인할 수 없음")
            fund = self.fm.funding(max(a, p["ts"]), b)
            due = [t for t in range(int(max(a, p["ts"]) // M.FUND + 1) * M.FUND, int(b) + 1, M.FUND)]
            got = dict(fund)
            for t, hi, lo, cl in path:
                for f in [x for x in due if x <= t]:
                    due.remove(f)
                    if f not in got:
                        raise DataError("펀딩 비율이 아직 발표되지 않음")
                    self._fund(p, f, got[f], cl, fx); p = self.position()
                h = M.hit(p["dir"], (hi, lo), p["stop"], p["liq"])
                if h:
                    self._forced(p, h[0], h[1], t + st, fx)
                    return now
            for f in due:
                if f not in got:
                    raise DataError("펀딩 비율이 아직 발표되지 않음")
                self._fund(p, f, got[f], path[-1][3], fx); p = self.position()
        h = M.hit(p["dir"], (mk, mk), p["stop"], p["liq"])
        if h:
            self._forced(p, h[0], h[1], now, fx)
        return max(a, b)

    def _fund(self, p, t, rate, mark, fx):
        x = round(M.funding(p["dir"], p["sat"], mark, rate) * U)
        x = max(x, -self.s.cash_u())
        self.s.add(key=f"fund:{p['id']}:{t}", ts=t, kind="FUND", dir=p["dir"], version=self.st["version"], sat=p["sat"], price=mark, ref_price=mark, d_u=x, fee_u=0, pnl_u=x, margin_u=None, lev=p["lev"], stop=None, fx=fx, frac=None,
                   reasons=json.dumps({"rate": rate}))

    def _forced(self, p, kind, extreme, ts, fx):
        """보호 손절 또는 강제청산. 청산이면 남은 증거금을 모두 잃은 것으로 보고, 가격이 더 밀렸으면 지갑에서도 뺀다."""
        lv = p["liq"] if kind == "LIQ" else p["stop"]
        px = M.bad_fill(p["dir"], lv, extreme)
        gross = M.upl(p["dir"], p["entry"], px, p["sat"]); fee = p["sat"] / 1e8 * px * M.FEE
        if kind == "LIQ":
            gross = min(gross, -(p["margin"] / U) + fee)
        self._close(p, kind, f"{kind.lower()}:{p['id']}", ts, px, extreme, gross, fee, fx, [["강제청산" if kind == "LIQ" else "보호 손절", True, f"마크 가격 {extreme:,.1f}이 {'청산가' if kind == 'LIQ' else '손절선'} {lv:,.1f}에 닿음"]])

    def _close(self, p, kind, key, ts, px, ref, gross, fee, fx, why):
        cash = self.s.cash_u(); g, f = round(gross * U), round(fee * U)
        d = max(g - f, -cash)
        short = d - (g - f)       # 잔고보다 큰 손실. 빚으로 남기지 않고 사고 기록에 남긴다
        R = {"why": why, "short_u": short}
        self.s.add(key=key, ts=ts, kind=kind, dir=p["dir"], version=self.st["version"], sat=p["sat"], price=px, ref_price=ref, d_u=d, fee_u=f, pnl_u=d - p["fee_u"] + p["fund_u"], margin_u=p["margin0"], lev=p["lev"], stop=p["stop"], fx=fx, frac=p["frac"], reasons=json.dumps(R, ensure_ascii=False))
        if kind == "LIQ":
            H = self.safety.L["futures"]["cooldown_liq_h"] if self.safety.L else 72
            self.safety.log("liquidation", "bad", self.acct, {"text": f"{DIR[p['dir']]} {p['lev']:g}배 포지션이 강제청산됐습니다. 진입 {p['entry']:,.1f}, 청산 체결 {px:,.1f} USDT, 손실 {d / U:,.2f} USDT" + (f", 잔고를 넘은 손실 {short / U:,.2f} USDT" if short else "") + f". {H}시간 동안 새로 진입하지 않습니다.",
                            "review": {"hours": round((ts - p["ts"]) / 3600, 1), "entry": p["entry"], "liq": p["liq"], "fill": px, "funding_u": p["fund_u"], "short_u": short, "lesson": "보호 손절이 먼저 작동하지 못할 만큼 가격이 빨리 움직였습니다." if p["stop"] else "보호 손절선이 없었습니다."}, "notify": True}, f"liq:{self.acct}:{p['id']}")

    # ── ③ 주문 ───────────────────────────────────────
    def _status(self, key, now, st, want, why=""):
        self.s.db.execute("INSERT OR IGNORE INTO orders(key,ts,status,want,why) VALUES(?,?,?,?,?)", (key, now, st, want, why))

    def open_orders(self):
        return self.s.q("SELECT * FROM orders o WHERE status='NEW' AND NOT EXISTS(SELECT 1 FROM orders x WHERE x.key=o.key AND x.status<>'NEW')")

    def _order(self, key, want, why, protective=False):
        """기록 → 지연 → 재확인 → 체결. 같은 key는 한 번만 처리된다."""
        now = self.now()
        if self.s.one("SELECT 1 FROM orders WHERE key=?", key):
            return False
        with self.tx():
            self._status(key, now, "NEW", want, json.dumps(why, ensure_ascii=False))
        self.fm.wait(DELAY)
        now = self.now(); mk = self.quote(now); B = self.fm.book()
        bid, ask = B["bids"][0][0], B["asks"][0][0]
        if not 0 < bid < ask or now - B["ts"] > C.MAX_TICK_AGE or abs((bid + ask) / 2 / mk - 1) > C.MAX_SPREAD:
            raise DataError("선물 호가 이상")
        fx = self.fm.fx()[0]
        try:
            with self.tx():
                if want == "EXIT":
                    self._exit(key, now, B, fx, why, protective)
                else:
                    self._enter(key, now, mk, B, fx, 1 if want == "LONG" else -1, why)
                self._status(key, now, "FILLED", want)
            return True
        except SafetyBlock as x:
            with self.tx():
                self._status(key, now, "REJECTED", want, str(x))
            return False

    @staticmethod
    def _walk(book, qty, d):
        left, v = qty, 0.0
        for px, sz in book:
            u = min(left, sz); v += u * px * (1 + d * M.SLIP); left -= u
            if left <= 1e-12:
                return v / qty
        raise DataError("선물 호가 잔량 부족")

    def _exit(self, key, now, B, fx, why, protective):
        p = self.position()
        if not p:
            raise SafetyBlock("닫을 포지션이 없음")
        self.safety.check(self.acct, {"entry": False, "protective": protective, "key": key, "fut": True}, self)
        q = p["sat"] / 1e8
        px = self._walk(B["bids"] if p["dir"] > 0 else B["asks"], q, -p["dir"])
        self._close(p, "CLOSE", key, now, px, (B["bids"][0][0] + B["asks"][0][0]) / 2, M.upl(p["dir"], p["entry"], px, p["sat"]), q * px * M.FEE, fx, why)

    def _enter(self, key, now, mk, B, fx, d, why):
        if self.position():
            raise SafetyBlock("이미 포지션이 있음. 추가 진입 금지")
        if not self.safety.L:
            raise SafetyBlock(self.safety.limits_err or "안전 한도 없음")
        F = self._features(); i = len(F) - 1
        eq = self.s.cash_u() / U; mid = (B["bids"][0][0] + B["asks"][0][0]) / 2
        sd = min(self.p["stop_atr"] * F.get("atr", 14)[i] / mid, self.p["hard_stop"])
        n, lev = M.size(eq, eq, mid, sd, F.get("vol", 60)[i], self.p, self.safety.L["futures"], self.safety.cap(self.acct, self, True))
        sat = M.lots(n * .998, mid)
        if sat <= 0:
            raise SafetyBlock("최소 주문 수량보다 작음")
        q = sat / 1e8; px = self._walk(B["asks"] if d > 0 else B["bids"], q, d)
        mmr, mx = self.fm.tier(q / .01)
        if lev > mx:
            raise SafetyBlock("거래소 등급이 허용하는 레버리지를 넘음")
        nt, fee = q * px, q * px * M.FEE; mg = nt / lev
        liq, stop = M.liq_price(d, px, sat, mg, mmr), px * (1 - d * sd)
        self.safety.check(self.acct, {"entry": True, "fut": True, "key": key, "cash": eq, "equity": eq, "cost": mg + fee, "notional": nt, "price": px, "krw": self.m.ticker()["price"], "missing": self.missing, "lev": lev, "margin": mg, "liq": liq, "stop": stop, "dir": d,
                                      "spread": B["asks"][0][0] / B["bids"][0][0] - 1, "mark_gap": abs(self.fm.cross() / mk - 1)}, self)
        f = round(fee * U)
        self.s.add(key=key, ts=now, kind="OPEN", dir=d, version=self.st["version"], sat=sat, price=px, ref_price=mid, d_u=-f, fee_u=f, pnl_u=None, margin_u=math.floor(mg * U), lev=lev, stop=stop, fx=fx, frac=nt / eq,
                   reasons=json.dumps({"why": why, "mmr": mmr, "liq": liq}, ensure_ascii=False))

    def _features(self):
        return S.Features([tuple(r) for r in self.s.q("SELECT * FROM (SELECT ts,o,h,l,c,v FROM candles ORDER BY ts DESC LIMIT 1000) ORDER BY ts")])

    # ── 메인 ─────────────────────────────────────────
    def now(self):
        return self.m.now()

    def tick(self):
        now, s = self.now(), self.s
        try:
            r = self._tick(now)
            s.backup()
            return r
        except DataError as e:
            s.event(now, "warn", "data_pause", f"선물 처리 일시중지: {e}", f"pause:{int(now // 600)}")
            p = self.position()
            if p and now - (s.one("SELECT MAX(upto) FROM fstate") or p["ts"]) > 3600:
                self.safety.log("blind", "bad", self.acct, {"text": f"1시간 넘게 포지션의 청산 위험을 확인하지 못했습니다({e}). 자료가 돌아오면 그 사이의 가격 경로를 모두 확인합니다.", "notify": True}, f"blind:{self.acct}:{int(now // 21600)}")
            return "paused"
        except Exception:
            s.event(now, "error", "error", traceback.format_exc()[-1500:])
            raise

    def _tick(self, now):
        s, sf = self.s, self.safety
        end = s.meta("end")
        if end and now >= end and s.meta("finished"):
            return "finished"
        if not sf.integrity(self.acct, self):
            raise DataError("거래 원장이 지난 실행의 기록과 맞지 않음")
        mk, (fb, fa) = self.quote(now), self.fm.fx()
        with self.tx():
            self._version(now); sf.attach(s, now)
            self._bars(now)
            if end is None:
                self._begin(now, fa); end = s.meta("end")
            for o in self.open_orders():     # 이전 실행이 주문 도중 끊긴 흔적
                self._status(o["key"], now, "CANCELLED", o["want"], "실행이 중간에 끊겨 취소. 소급 체결하지 않음")
                sf.log("reconcile", "warn", self.acct, {"text": f"끝나지 않은 가상 주문({o['want']})을 취소하고 원장을 다시 맞췄습니다.", "notify": True}, f"reconcile:{self.acct}:{o['key']}")
            upto = self._settle(now, mk, fb)
            self._mark(now, upto, mk, fb)
            if now >= end:
                s.set_meta("finished", now); s.event(now, "info", "finish", "실험 종료. 남은 포지션은 마지막 마크 가격으로 평가", "finish")
                return "finished"
        p = self.position()
        L = sf.L and sf.L["futures"]
        if p and sf.close_wanted(p["ts"]):
            self._order(f"owner:{p['id']}:{int(now // 60)}", "EXIT", [["소유자 정리 명령", True, "소유자가 확인한 보유분 정리"]], True)
        elif p and L and abs(mk - p["liq"]) / mk < L["liq_exit"]:
            self._order(f"guard:{p['id']}:{int(now // 60)}", "EXIT", [["청산 전 보호 종료", True, f"청산가까지 {abs(mk - p['liq']) / mk:.1%}"]], True)
        elif not self.halted():
            self._decide_fut(now)
        with self.tx():
            self._mark(self.now(), None, self.quote(self.now()), fb, force=True)
        return "ok"

    def _begin(self, now, fa):
        s = self.s
        usdt = math.floor(C.START_KRW / (1 + C.FEE) / fa * U)       # 업비트에서 원화를 USDT로 바꾸는 비용까지 계산
        s.add(key="deposit", ts=now, kind="DEPOSIT", dir=0, version=self.st["version"], sat=0, price=fa, ref_price=fa, d_u=usdt, fee_u=0, pnl_u=None, margin_u=None, lev=None, stop=None, fx=fa, frac=None, reasons=json.dumps({"why": [["가상 원금", True, f"{C.START_KRW:,}원을 1 USDT = {fa:,.1f}원(수수료 {C.FEE:.2%})에 환전"]]}, ensure_ascii=False))
        s.set_meta("start", now); s.set_meta("end", now + self.duration)
        q, px, fee = self.fill_buy(C.START_KRW, self.m.orderbook()["asks"], self.slip())
        s.set_meta("hold", {"sat": q, "price": px, "fee": fee})
        s.event(now, "info", "start", f"가상 선물 실험 시작. 가상 원금 {C.START_KRW:,}원 = {usdt / U:,.2f} USDT", "start")

    def _mark(self, now, upto, mk, fx, force=False):
        s = self.s; p = self.position(); cash = s.cash_u()
        last = s.one("SELECT MAX(ts) FROM fstate")
        if last is not None and last >= now:
            now = last + .001
        up = round(M.upl(p["dir"], p["entry"], mk, p["sat"]) * U) if p else 0
        try:
            rate = self.fm.rate()[0]
        except DataError:
            rate = None
        if force and s.one("SELECT ts FROM ledger ORDER BY id DESC LIMIT 1") < (last or 0):
            return
        s.db.execute("INSERT INTO fstate VALUES(?,?,?,?,?,?,?,?,?)", (now, upto if upto is not None else s.one("SELECT MAX(upto) FROM fstate"), mk, fx, cash, p["margin"] if p else 0, up, p["liq"] if p else None, rate))
        k = self.m.ticker()["price"]; h = s.meta("hold")
        bid = self.m.orderbook()["bids"][0][0]
        s.db.execute("INSERT OR IGNORE INTO equity VALUES(?,?,?,?,?,?)", (now, k, cash / U * fx, p["dir"] * p["sat"] / 1e8 if p else 0, max(0, cash + up) / U * fx, h["sat"] / 1e8 * bid))

    def _decide_fut(self, now):
        s = self.s
        bar, last = s.one("SELECT MAX(ts) FROM candles"), s.one("SELECT MAX(bar_ts) FROM decisions")
        if last is not None and last >= bar:
            return
        F = self._features(); p = self.position()
        v = None
        if self.p["family"] == "votes":
            from nexus.multi import MultiEngine, LABEL, MAX_AGE
            from nexus import tech
            v = {"tech": tech.vote(F, len(F) - 1) if len(F) >= S.WARMUP else None}
            for k, age in MAX_AGE.items():
                r = self.reports.get(k)
                v[k] = r["view"] if r and now - r["ts"] <= age else None
            gone = [LABEL[k] for k in v if v[k] is None]
            self.missing, self.votes = ", ".join(gone) if v["tech"] is None or len(gone) >= 3 else "", v
        want, why = FS.want(F, len(F) - 1, p, self.p, v)
        with self.tx():
            s.add_decision(bar_ts=bar, ts=now, version=self.st["version"], action=want, price=F.c[-1], reasons=json.dumps(why, ensure_ascii=False))
        if want in ("LONG", "SHORT", "EXIT"):
            self._order(f"{self.st['version']}:{bar}:{want}", want, why)

    # ── 화면·보고용 ─────────────────────────────────────
    def info(self):
        """선물 전용 지표. 모두 원장에서 다시 계산한다."""
        s = self.s
        f = s.q("SELECT * FROM fstate ORDER BY ts DESC LIMIT 1"); f = dict(f[0]) if f else None
        T = [dict(r) for r in s.q("SELECT kind,pnl_u,dir,ts FROM ledger WHERE kind IN('CLOSE','STOP','LIQ') ORDER BY id")]
        p = self.position()
        dep = s.one("SELECT d_u FROM ledger WHERE id=1") or 0
        out = {"usdt": (max(0, f["cash_u"] + f["upl_u"]) / U) if f else None, "usdt0": dep / U, "mark": f and f["mark"], "fx": f and f["fx"], "fx0": s.one("SELECT fx FROM ledger WHERE id=1"), "rate": f and f["rate"], "checked": f and f["upto"],
               "liqs": sum(t["kind"] == "LIQ" for t in T), "stops": sum(t["kind"] == "STOP" for t in T), "funding": (s.one("SELECT SUM(d_u*fx) FROM ledger WHERE kind='FUND'") or 0) / U, "pos": None, "exposure": 0.0, "liq_dist": None, "lev": 0.0,
               "survive": ((s.one("SELECT ts FROM ledger WHERE d_u<0 AND (SELECT SUM(d_u) FROM ledger l WHERE l.id<=ledger.id)*10<=? LIMIT 1", dep) or s.meta("finished") or self.now()) - s.meta("start")) / 86400 if s.meta("start") else None}
        if p and f:
            n = p["sat"] / 1e8 * f["mark"]; e = max(1, f["cash_u"] + f["upl_u"]) / U
            out.update(exposure=n / e, lev=n / (p["margin"] / U), liq_dist=max(0, (f["mark"] - p["liq"]) / f["mark"] * p["dir"]),
                       pos={"dir": p["dir"], "label": DIR[p["dir"]], "entry": p["entry"], "ts": p["ts"], "btc": p["sat"] / 1e8, "margin": p["margin"] / U, "lev": p["lev"], "stop": p["stop"], "liq": p["liq"], "upl": f["upl_u"] / U, "upl_krw": f["upl_u"] / U * f["fx"], "funding": p["fund_u"] / U, "notional": n})
        return out
