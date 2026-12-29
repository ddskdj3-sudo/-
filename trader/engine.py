"""가상매매 엔진. tick()을 몇 번, 언제, 중복으로 호출해도 안전하다."""
import hashlib, json, math, os, time, traceback
from . import config as C, strategy as S
from .market import DataError
from safety import Safety, SafetyBlock

SAT = 100_000_000


def load_strategy():
    d = os.path.join(C.ROOT, "strategies")
    with open(os.path.join(d, "active.json"), encoding="utf-8") as f:
        a = json.load(f)["active"]
    with open(os.path.join(d, a + ".json"), encoding="utf-8") as f:
        return json.load(f)


class Engine:
    acct, missing, fut = "A", "", False

    def __init__(self, store, client, strategy=None, duration=C.DURATION, safety=None):
        self.s, self.m, self.st, self.duration = store, client, strategy or load_strategy(), duration
        self.safety = safety or Safety(os.path.join(os.path.dirname(os.path.abspath(store.path)), "safety.db"), client.now)   # 안전 엔진 없이는 만들 수 없다
        self.p = self.st["params"]
        if not store.verify():
            raise RuntimeError("거래 기록 해시가 맞지 않습니다. 기록이 변경됐을 수 있어 중단합니다.")

    # ── 상태 ─────────────────────────────────────────
    def mode(self):
        """안전 엔진의 현재 상태: resume(정상) / pause(신규 진입만 중지) / stop(자동매매 전체 중지) / lock(잠금)"""
        return {"run": "resume"}.get(self.safety.state(), self.safety.state())

    def halted(self):
        return self.mode() in ("stop", "lock")

    def control(self, action, cid, ts=None):
        """정지 상태의 원본은 안전 엔진에 있다. 여기서는 계좌 기록에 사본만 남긴다. 같은 id는 한 번만 반영된다."""
        ok, why = self.safety.command(action, cid, "소유자")
        if ok:
            self.s.event(ts or self.m.now(), "warn", action, "안전 엔진 상태: " + why, f"control:{cid}")
        return ok

    def position(self):
        """마지막 매수 이후 보유 상태를 원장과 봉에서 복원한다."""
        _, sat, _ = self.s.balance(C.START_KRW * 100)
        if sat <= 0:
            return None
        b = self.s.q("SELECT * FROM trades WHERE side='BUY' ORDER BY id DESC LIMIT 1")[0]
        top = self.s.one("SELECT MAX(c) FROM candles WHERE ts+?>?", C.BAR, b["ts"])
        return {"id": b["id"], "price": b["price"], "ts": b["ts"], "sat": sat, "cost_cent": -b["d_cent"],
                "peak": max(b["ref_price"], top or 0)}

    # ── 데이터 ───────────────────────────────────────
    def _candles(self, now):
        s, last_need = self.s, int(now // C.BAR) * C.BAR - C.BAR
        def save(bs):
            for b in bs:
                if b[0] + C.BAR <= now:  # 완성된 봉만 저장
                    if not (0 < b[3] <= min(b[1], b[4]) <= max(b[1], b[4]) <= b[2]):
                        raise DataError(f"비정상 봉 데이터: {b}")
                    s.db.execute("INSERT OR IGNORE INTO candles VALUES(?,?,?,?,?,?)", b)
        have = s.one("SELECT MAX(ts) FROM candles")
        if have is None or have < last_need:
            new = self.m.candles(200)
            save(new)
            first = new[0][0] if new else now
            # 저장분과 끊긴 구간, 또는 초기 이력이 부족하면 과거로 채운다
            for _ in range(20):
                n = s.one("SELECT COUNT(*) FROM candles")
                if n >= S.WARMUP + 380 and (have is None or first <= have + C.BAR):
                    break
                old = self.m.candles(200, to=first)
                if not old:
                    break
                save(old)
                first = old[0][0]
        got = s.one("SELECT MAX(ts) FROM candles")
        if got != last_need:
            raise DataError("방금 완성된 4시간봉이 아직 제공되지 않음")

    def _quote(self, now):
        t, ob = self.m.ticker(), self.m.orderbook()
        if now - t["ts"] > C.MAX_TICK_AGE or now - ob["ts"] > C.MAX_TICK_AGE:
            raise DataError("시세가 오래됨")
        if t["ts"] - now > 60:
            raise DataError("서버 시계 오차가 큼")
        a, b = ob["asks"][0][0], ob["bids"][0][0]
        if not (0 < b < a) or a / b - 1 > C.MAX_SPREAD or abs(t["price"] / ((a + b) / 2) - 1) > C.MAX_SPREAD:
            raise DataError(f"호가 이상(매수 {b}, 매도 {a}, 체결 {t['price']})")
        return {"price": t["price"], "mid": (a + b) / 2, "bid": b, "ask": a, **{k: ob[k] for k in ("asks", "bids")}}

    # ── 가상 체결: 실제 호가 잔량을 위에서부터 소진 ───────────
    @staticmethod
    def fill_buy(krw, asks, slip=C.LATENCY_SLIP):
        """수수료 포함 총 krw를 쓰는 시장가 매수 → (sat, 평균가, 수수료)"""
        left, qty = krw / (1 + C.FEE), 0.0
        gross = left
        for px, sz in asks:
            px *= 1 + slip
            use = min(left, px * sz)
            qty += use / px
            left -= use
            if left <= 1e-6:
                break
        if left > 1:
            raise DataError("호가 잔량 부족")
        sat = math.floor(qty * SAT)
        return sat, gross / qty, krw - gross

    @staticmethod
    def fill_sell(sat, bids, slip=C.LATENCY_SLIP):
        left, krw = sat / SAT, 0.0
        q = left
        for px, sz in bids:
            use = min(left, sz)
            krw += use * px * (1 - slip)
            left -= use
            if left <= 1e-12:
                break
        if left > 1e-9:
            raise DataError("호가 잔량 부족")
        return krw, krw / q, krw * C.FEE

    def _buy(self, key, now, frac, Q, reasons):
        cash, sat, _ = self.s.balance(C.START_KRW * 100)
        if self.safety.L:
            frac = min(frac, self.safety.cap(self.acct, self, False))   # 주의 단계면 크기를 줄인다
        spend = math.floor(cash * frac) // 100  # 원 단위 내림
        if sat > 0 or spend < C.MIN_ORDER:
            return False
        q, px, fee = self.fill_buy(spend, Q["asks"], self.slip())
        self.safety.check(self.acct, {"entry": True, "key": key, "cost": spend, "notional": spend, "cash": cash / 100, "equity": cash / 100 + sat / SAT * Q["bid"], "price": px, "krw": Q["price"], "missing": self.missing}, self)
        self.s.add_trade(key=key, ts=now, side="BUY", version=self.st["version"], price=px, ref_price=Q["mid"], sat=q,
                         d_cent=-spend * 100, fee_cent=round(fee * 100), pnl_cent=None, reasons=json.dumps(reasons, ensure_ascii=False))
        return True

    def _sell(self, key, now, pos, Q, reasons, protective=False):
        self.safety.check(self.acct, {"entry": False, "protective": protective, "key": key}, self)
        krw, px, fee = self.fill_sell(pos["sat"], Q["bids"], self.slip())
        net = math.floor((krw - fee) * 100)
        self.s.add_trade(key=key, ts=now, side="SELL", version=self.st["version"], price=px, ref_price=Q["mid"], sat=-pos["sat"],
                         d_cent=net, fee_cent=round(fee * 100), pnl_cent=net - pos["cost_cent"], reasons=json.dumps(reasons, ensure_ascii=False))

    def slip(self):
        return getattr(self.m, "extra_slip", C.LATENCY_SLIP)

    # ── 메인 ─────────────────────────────────────────
    def tick(self):
        now, db = self.m.now(), self.s.db
        try:
            db.execute("BEGIN IMMEDIATE")  # 동시에 실행된 다른 프로세스는 대기
            out = self._tick(now)
            db.execute("COMMIT")
            self.s.backup()
            return out
        except DataError as e:
            db.execute("ROLLBACK")
            self.s.event(now, "warn", "data_pause", f"매매 일시중지: {e}", f"pause:{int(now // 600)}")
            return "paused"
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            self.s.event(now, "error", "error", traceback.format_exc()[-1500:])
            raise

    def _tick(self, now):
        s = self.s
        end = s.meta("end")
        if end and now >= end:
            if s.meta("finished") is None:
                self._reports(end - 1, final=True)
                s.set_meta("finished", now)
                s.event(now, "info", "finish", "30일 실험 종료. 이후 매매하지 않음", "finish")
            return "finished"
        if not self.safety.integrity(self.acct, self):
            raise DataError("거래 원장이 지난 실행의 기록과 맞지 않음")
        self._candles(now)
        Q = self._quote(now)
        self._version(now)
        self.safety.attach(s, now)
        if end is None:
            s.set_meta("start", now); s.set_meta("end", now + self.duration)
            q, px, fee = self.fill_buy(C.START_KRW, Q["asks"], self.slip())
            s.set_meta("hold", {"sat": q, "price": px, "fee": fee})
            s.event(now, "info", "start", f"실험 시작. 가상 원금 {C.START_KRW:,}원", "start")
        pos = self.position()
        if pos and self.p["family"] != "hold" and self.safety.close_wanted(pos["ts"]):
            self._sell(f"owner:{pos['id']}", now, pos, Q, [["소유자 정리 명령", True, "소유자가 확인한 보유분 정리"]], True)
            pos = None
        if pos or not self.halted():
            if pos and Q["bid"] <= S.hard_stop(pos, self.p):     # 보호 손절은 정지 중에도 유지한다
                self._sell(f"hardstop:{pos['id']}", now, pos, Q, [["비상 손절", True, f"매수가 대비 -{self.p['hard_stop']:.0%} 도달 (현재 매수호가 {S.won(Q['bid'])})"]], True)
                pos = None
            if not self.halted():
                self._decide(now, pos, Q)
        self._snapshot(now, Q)
        self._reports(now)
        return "ok"

    def _version(self, now):
        body = json.dumps(self.st, ensure_ascii=False, sort_keys=True)
        sha = hashlib.sha256(body.encode()).hexdigest()
        old = self.s.one("SELECT sha FROM strategy_versions WHERE version=?", self.st["version"])
        if old is None:
            self.s.db.execute("INSERT INTO strategy_versions VALUES(?,?,?,?)", (self.st["version"], now, sha, body))
        elif old != sha:
            raise RuntimeError("이미 사용한 전략 버전의 내용이 바뀌었습니다. 새 버전 번호로 추가해야 합니다.")

    def _decide(self, now, pos, Q):
        s = self.s
        bar = s.one("SELECT MAX(ts) FROM candles")
        last = s.one("SELECT MAX(bar_ts) FROM decisions")
        if last is not None and last >= bar:
            return  # 이 봉은 이미 판단함 → 중복 거래 방지
        if last is not None and bar - last > C.BAR:
            n = (bar - last) // C.BAR - 1
            s.event(now, "warn", "missed", f"중단으로 {n}개 봉의 판단을 건너뜀. 지난 시점으로 소급 거래하지 않음", f"missed:{bar}")
        bars = [tuple(r) for r in s.q("SELECT * FROM (SELECT ts,o,h,l,c,v FROM candles ORDER BY ts DESC LIMIT 1000) ORDER BY ts")]
        F = S.Features(bars)
        act, frac, why = self.judge(F, len(F) - 1, pos, now, Q)
        try:
            if act == "BUY":
                if not self._buy(f"{self.st['version']}:{bar}:BUY", now, frac, Q, why):
                    act = "WAIT"
            elif act == "SELL":
                self._sell(f"{self.st['version']}:{bar}:SELL", now, pos, Q, why)
        except SafetyBlock as x:
            act, why = "HOLD" if pos else "WAIT", [*why, ("안전 엔진 승인", False, str(x))]
        s.add_decision(bar_ts=bar, ts=now, version=self.st["version"], action=act, price=Q["price"], reasons=json.dumps(why, ensure_ascii=False))

    def judge(self, F, i, pos, now, Q):
        return S.decide(F, i, pos, self.p)

    def _snapshot(self, now, Q):
        s = self.s
        last = s.one("SELECT MAX(ts) FROM equity")
        traded = s.one("SELECT MAX(ts) FROM trades") == now
        if last is not None and now - last < C.SNAPSHOT_EVERY and not traded:
            return
        cash, sat, _ = s.balance(C.START_KRW * 100)
        h = s.meta("hold")
        s.db.execute("INSERT OR IGNORE INTO equity VALUES(?,?,?,?,?,?)", (now, Q["price"], cash / 100, sat / SAT,
                     cash / 100 + sat / SAT * Q["bid"], h["sat"] / SAT * Q["bid"]))

    def _reports(self, now, final=False):
        from .report import build
        s, start = self.s, s_start(self.s)
        d = int((start + C.KST) // 86400)
        while True:
            due = d * 86400 - C.KST + C.REPORT_HOUR * 3600
            if due > now:
                break
            day = time.strftime("%Y-%m-%d", time.gmtime(d * 86400))
            if due >= start and s.one("SELECT 1 FROM reports WHERE day=?", day) is None:
                asof = now if now < (d + 1) * 86400 - C.KST else due
                body, data = build(s, self.st, day, asof, now)
                s.db.execute("INSERT INTO reports VALUES(?,?,?,?)", (day, now, body, json.dumps(data, ensure_ascii=False)))
            d += 1
        if final:
            body, data = build(s, self.st, "최종", now, now)
            s.db.execute("INSERT INTO reports VALUES(?,?,?,?)", ("최종", now, body, json.dumps(data, ensure_ascii=False)))


def s_start(s):
    return s.meta("start")
