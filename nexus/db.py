"""에이전트·회의·알림용 저장소. 매매 원장(trader.db)과 분리되어 있어 여기에 문제가 생겨도 거래 기록은 안전하다.
공개 저장소에 올라가므로 텔레그램 ID·대화 내용·토큰은 절대 저장하지 않는다."""
import json, os, sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, ts REAL, trigger TEXT, sec REAL, result TEXT);
CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY, ok_ts REAL, err_ts REAL, err TEXT, ms INTEGER, day TEXT, today INTEGER DEFAULT 0, fails INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS news(id TEXT PRIMARY KEY, ts REAL, source TEXT, title TEXT, link TEXT, cats TEXT, tone INTEGER, also TEXT, official INTEGER);
CREATE TABLE IF NOT EXISTS meetings(bar_ts INTEGER PRIMARY KEY, ts REAL, body TEXT);
CREATE TABLE IF NOT EXISTS reports(kind TEXT, day TEXT, ts REAL, body TEXT, PRIMARY KEY(kind, day));
CREATE TABLE IF NOT EXISTS watch(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, level TEXT, text TEXT, price REAL, k TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS sent(k TEXT PRIMARY KEY, ts REAL);
"""


class NexusDB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path, self.reset = path, False
        try:
            self._open()
        except sqlite3.DatabaseError:   # 손상 시 원본을 보관하고 새로 시작(거래 원장은 별도 파일이라 영향 없음)
            self.db.close()
            n = 1
            while os.path.exists(f"{path}.corrupt{n}"):
                n += 1
            os.replace(path, f"{path}.corrupt{n}")
            self._open()
            self.reset = True

    def _open(self):
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for t in ("meetings", "reports"):
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{t} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append-only'); END")

    def q(self, sql, *a):
        return self.db.execute(sql, a).fetchall()

    def one(self, sql, *a):
        r = self.db.execute(sql, a).fetchone()
        return r[0] if r else None

    def get(self, k, d=None):
        v = self.one("SELECT v FROM kv WHERE k=?", k)
        return d if v is None else json.loads(v)

    def set(self, k, v):
        self.db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))

    def prune(self, now):
        self.db.execute("DELETE FROM news WHERE ts<?", (now - 7 * 86400,))
        self.db.execute("DELETE FROM runs WHERE ts<?", (now - 45 * 86400,))
