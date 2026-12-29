"""Claude의 장기 기억. 추가만 가능하다. 판단·예측은 Claude가, 결과 수치는 엔진이 실제 시세로 적는다."""
import json, os, sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY, cycle INTEGER, ts REAL, status TEXT, reason TEXT, trigger TEXT, price REAL, body TEXT);
CREATE TABLE IF NOT EXISTS execs(id TEXT PRIMARY KEY, ts REAL, action TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS outcomes(id TEXT, hours INTEGER, ts REAL, price REAL, ret REAL, p_up REAL, brier REAL, PRIMARY KEY(id,hours));
CREATE TABLE IF NOT EXISTS lessons(n INTEGER PRIMARY KEY, ts REAL, report TEXT, ref TEXT, tag TEXT, lesson TEXT, evidence TEXT, UNIQUE(ref));
CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, ts REAL, report TEXT, spec TEXT UNIQUE, title TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS missed(cycle INTEGER PRIMARY KEY, ts REAL);
"""
TABLES = ("reports", "execs", "outcomes", "lessons", "proposals", "missed")


class AIStore:
    def __init__(self, path):
        self.path = path
        self.recovered = False
        if os.path.exists(path) and not self._ok(path):
            os.replace(path, path + ".corrupt")
            if not (os.path.exists(path + ".bak") and self._ok(path + ".bak")):
                raise RuntimeError("Claude 기억 DB가 손상됐고 백업이 없음")
            import shutil
            shutil.copy(path + ".bak", path); self.recovered = True
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for t in TABLES:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{t} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append-only'); END")

    @staticmethod
    def _ok(p):
        try:
            d = sqlite3.connect(p); r = d.execute("PRAGMA integrity_check").fetchone()[0] == "ok"; d.close()
            return r
        except sqlite3.DatabaseError:
            return False

    def q(self, s, *a):
        return self.db.execute(s, a).fetchall()

    def one(self, s, *a):
        r = self.db.execute(s, a).fetchone()
        return r[0] if r else None

    def backup(self):
        d = sqlite3.connect(self.path + ".tmp"); self.db.backup(d); d.close(); os.replace(self.path + ".tmp", self.path + ".bak")

    def body(self, i):
        b = self.one("SELECT body FROM reports WHERE id=?", i)
        return json.loads(b) if b else None

    def last(self, ok=True):
        r = self.q("SELECT * FROM reports" + (" WHERE status='accepted'" if ok else "") + " ORDER BY ts DESC LIMIT 1")
        return {**dict(r[0]), "body": json.loads(r[0]["body"]) if r[0]["body"] else None} if r else None

    def score(self):
        """예측 확률의 정확도. 브라이어 점수 0.25는 항상 50%라고 답한 것과 같다. 낮을수록 좋다."""
        o = {}
        for h in (24, 72):
            r = self.q("SELECT ret,p_up,brier FROM outcomes WHERE hours=?", h)
            d = [x for x in r if abs(x["p_up"] - .5) > .02]
            o[str(h)] = {"n": len(r), "brier": sum(x["brier"] for x in r) / len(r) if r else None, "hit": sum((x["ret"] > 0) == (x["p_up"] > .5) for x in d) / len(d) if d else None, "directional": len(d)}
        return o
