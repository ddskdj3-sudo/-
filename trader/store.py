"""SQLite 영구 저장소. 기록은 추가만 가능(수정·삭제는 DB 트리거가 거부)하고, 거래와 판단은 해시로 연결된다.
잔고는 따로 저장하지 않고 항상 거래 원장 합계로 계산하므로 중단 후에도 어긋나지 않는다."""
import hashlib, json, os, sqlite3
from . import config as C

APPEND_ONLY = ("trades", "decisions", "equity", "reports", "strategy_versions", "events", "meta")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS candles(ts INTEGER PRIMARY KEY, o REAL, h REAL, l REAL, c REAL, v REAL);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, bar_ts INTEGER UNIQUE NOT NULL, ts REAL, version TEXT, action TEXT, price REAL, reasons TEXT, prev TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, ts REAL, side TEXT, version TEXT, price REAL, ref_price REAL,
  sat INTEGER, d_cent INTEGER, fee_cent INTEGER, pnl_cent INTEGER, reasons TEXT, prev TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS equity(ts REAL PRIMARY KEY, price REAL, cash REAL, btc REAL, value REAL, hold REAL);
CREATE TABLE IF NOT EXISTS reports(day TEXT PRIMARY KEY, ts REAL, body TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS strategy_versions(version TEXT PRIMARY KEY, ts REAL, sha TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, level TEXT, kind TEXT, msg TEXT, ref TEXT UNIQUE);
"""


# 감사(2026-12-29)에서 찾은 결함 수정: 어떤 코드가 호출하더라도 현금이나 보유량이 음수가 되는 거래는 DB가 거부한다.
GUARD = """
CREATE TRIGGER IF NOT EXISTS no_debt BEFORE INSERT ON trades WHEN {start}+COALESCE((SELECT SUM(d_cent) FROM trades),0)+NEW.d_cent<0 BEGIN SELECT RAISE(ABORT,'no-debt'); END;
CREATE TRIGGER IF NOT EXISTS no_short BEFORE INSERT ON trades WHEN COALESCE((SELECT SUM(sat) FROM trades),0)+NEW.sat<0 BEGIN SELECT RAISE(ABORT,'no-short'); END;
CREATE TRIGGER IF NOT EXISTS no_deposit BEFORE INSERT ON trades WHEN NOT((NEW.side='BUY' AND NEW.d_cent<0 AND NEW.sat>0) OR (NEW.side='SELL' AND NEW.d_cent>=0 AND NEW.sat<0)) BEGIN SELECT RAISE(ABORT,'no-deposit'); END;
"""


class Store:
    CHAINED, TRADES = ("trades", "decisions"), "trades"

    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        if os.path.exists(path) and not self._healthy(path):
            self._recover()
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA if self.TRADES == "trades" else SCHEMA.replace("CREATE TABLE IF NOT EXISTS trades(", "CREATE TABLE IF NOT EXISTS _unused("))
        for t in APPEND_ONLY if self.TRADES == "trades" else [t for t in APPEND_ONLY if t != "trades"]:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{t} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append-only'); END")
        self._setup()

    def _setup(self):
        self.db.executescript(GUARD.format(start=C.START_KRW * 100))

    @staticmethod
    def _healthy(path):
        try:
            d = sqlite3.connect(path)
            ok = d.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            d.close()
            return ok
        except sqlite3.DatabaseError:
            return False

    def _recover(self):
        bak = self.path + ".bak"
        n = 1
        while os.path.exists(f"{self.path}.corrupt{n}"):
            n += 1
        os.replace(self.path, f"{self.path}.corrupt{n}")
        if not (os.path.exists(bak) and self._healthy(bak)):
            raise RuntimeError("DB가 손상됐고 정상 백업이 없습니다. 새 실험으로 덮어쓰지 않고 중단합니다.")
        import shutil
        shutil.copy(bak, self.path)

    def backup(self):
        tmp = self.path + ".bak.tmp"
        d = sqlite3.connect(tmp)
        self.db.backup(d)
        d.close()
        os.replace(tmp, self.path + ".bak")

    def q(self, sql, *a):
        return self.db.execute(sql, a).fetchall()

    def one(self, sql, *a):
        r = self.db.execute(sql, a).fetchone()
        return r[0] if r else None

    def meta(self, k, default=None):
        v = self.one("SELECT v FROM meta WHERE k=?", k)
        return default if v is None else json.loads(v)

    def set_meta(self, k, v):
        self.db.execute("INSERT INTO meta VALUES(?,?)", (k, json.dumps(v)))

    def event(self, ts, level, kind, msg, ref=None):
        self.db.execute("INSERT OR IGNORE INTO events(ts,level,kind,msg,ref) VALUES(?,?,?,?,?)", (ts, level, kind, msg, ref))

    def _chain(self, table, cols):
        cols = {k: float(v) if k in ("ts", "price", "ref_price", "lev", "stop", "fx", "frac") and v is not None else v for k, v in cols.items()}  # DB에서 다시 읽은 값과 표기 일치
        prev = self.one(f"SELECT hash FROM {table} ORDER BY id DESC LIMIT 1") or "genesis"
        body = json.dumps(cols, ensure_ascii=False, sort_keys=True)
        cols = {**cols, "prev": prev, "hash": hashlib.sha256((prev + body).encode()).hexdigest()}
        self.db.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", tuple(cols.values()))

    def add_trade(self, **c):
        self._chain("trades", c)

    def add_decision(self, **c):
        self._chain("decisions", c)

    def tip(self):
        """마지막 거래의 (번호, 해시)"""
        r = self.db.execute(f"SELECT id,hash FROM {self.TRADES} ORDER BY id DESC LIMIT 1").fetchone()
        return (r[0], r[1]) if r else (0, None)

    def hash_at(self, n):
        return self.one(f"SELECT hash FROM {self.TRADES} WHERE id=?", n)

    def verify(self):
        for t in self.CHAINED:
            prev = "genesis"
            for r in self.q(f"SELECT * FROM {t} ORDER BY id"):
                c = {k: r[k] for k in r.keys() if k not in ("id", "prev", "hash")}
                h = hashlib.sha256((prev + json.dumps(c, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()
                if r["prev"] != prev or r["hash"] != h:
                    return False
                prev = h
        return True

    def balance(self, start_cent, until=1e18):
        r = self.db.execute("SELECT COALESCE(SUM(d_cent),0), COALESCE(SUM(sat),0), COALESCE(SUM(fee_cent),0) FROM trades WHERE ts<=?", (until,)).fetchone()
        return start_cent + r[0], r[1], r[2]
