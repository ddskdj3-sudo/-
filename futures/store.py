"""선물 가상 계좌 원장. 단위는 100만분의 1 USDT 정수. 금지된 거래(추가 입금, 빚, 물타기, 한도 밖 레버리지)는 DB 자체가 거부한다."""
from trader.store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, ts REAL, kind TEXT, dir INTEGER, version TEXT, sat INTEGER, price REAL, ref_price REAL, d_u INTEGER, fee_u INTEGER, pnl_u INTEGER,
  margin_u INTEGER, lev REAL, stop REAL, fx REAL, frac REAL, reasons TEXT, prev TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, key TEXT NOT NULL, ts REAL, status TEXT, want TEXT, why TEXT, UNIQUE(key,status));
CREATE TABLE IF NOT EXISTS fstate(ts REAL PRIMARY KEY, upto REAL, mark REAL, fx REAL, cash_u INTEGER, margin_u INTEGER, upl_u INTEGER, liq REAL, rate REAL);
CREATE VIEW IF NOT EXISTS trades AS SELECT id,key,ts,CASE kind WHEN 'OPEN' THEN 'BUY' ELSE 'SELL' END side,version,price*fx price,ref_price*fx ref_price,sat,CAST(ROUND(sat/1e8*price*fx*100) AS INTEGER) d_cent,
  CAST(ROUND(fee_u*fx/1e4) AS INTEGER) fee_cent,CAST(ROUND(pnl_u*fx/1e4) AS INTEGER) pnl_cent,reasons,frac,kind,dir,lev,price px,pnl_u,fee_u,margin_u,stop,fx,hash FROM ledger WHERE kind IN('OPEN','CLOSE','STOP','LIQ');
"""
SUM, OPENED = "(SELECT COALESCE(SUM(d_u),0) FROM ledger)", "(SELECT COALESCE(SUM(CASE WHEN kind='OPEN' THEN 1 WHEN kind IN('CLOSE','STOP','LIQ') THEN -1 ELSE 0 END),0) FROM ledger)"
RULES = {"no-topup": "NEW.kind='DEPOSIT' AND EXISTS(SELECT 1 FROM ledger)", "bad-deposit": "NEW.kind='DEPOSIT' AND NOT(NEW.d_u>0 AND NEW.d_u*NEW.fx<=500000000000.0)", "no-funds": "NEW.kind<>'DEPOSIT' AND NOT EXISTS(SELECT 1 FROM ledger)",
         "no-debt": f"{SUM}+NEW.d_u<0", "bad-kind": "NEW.kind NOT IN('DEPOSIT','OPEN','FUND','CLOSE','STOP','LIQ')", "no-averaging": f"NEW.kind='OPEN' AND {OPENED}>0",
         "no-position": f"NEW.kind IN('FUND','CLOSE','STOP','LIQ') AND {OPENED}<>1", "bad-open": f"NEW.kind='OPEN' AND NOT(NEW.d_u<=0 AND NEW.sat>0 AND NEW.dir IN(1,-1) AND NEW.lev>0 AND NEW.lev<=3 AND NEW.margin_u>0 AND NEW.margin_u<={SUM} AND NEW.stop>0)"}


class FutStore(Store):
    CHAINED, TRADES = ("ledger", "decisions"), "ledger"

    def _setup(self):
        self.db.executescript(SCHEMA)
        for t in ("ledger", "orders", "fstate"):
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{t} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append-only'); END")
        for n, w in RULES.items():
            self.db.execute(f"CREATE TRIGGER IF NOT EXISTS \"{n}\" BEFORE INSERT ON ledger WHEN {w} BEGIN SELECT RAISE(ABORT,'{n}'); END")

    def add(self, **c):
        self._chain("ledger", c)

    def cash_u(self, until=1e18):
        return self.one("SELECT COALESCE(SUM(d_u),0) FROM ledger WHERE ts<=?", until)

    def balance(self, start_cent=0, until=1e18):
        """원화 환산(가장 최근 환율). 현물 계좌와 같은 화면·보고서 함수를 쓰기 위한 값."""
        fx = self.one("SELECT fx FROM fstate WHERE ts<=? ORDER BY ts DESC LIMIT 1", until) or self.one("SELECT fx FROM ledger ORDER BY id LIMIT 1") or 0
        return round(self.cash_u(until) * fx / 1e4) if fx else start_cent, 0, self.one("SELECT CAST(COALESCE(ROUND(SUM(fee_u*fx)/1e4),0) AS INTEGER) FROM ledger WHERE ts<=?", until)
