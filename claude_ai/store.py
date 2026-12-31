"""Claude의 장기 기억. 추가만 가능하다. 판단·예측은 Claude가, 결과 수치는 엔진이 실제 시세로 적는다."""
import json, os, sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY, cycle INTEGER, ts REAL, status TEXT, reason TEXT, trigger TEXT, price REAL, body TEXT);
CREATE TABLE IF NOT EXISTS execs(id TEXT PRIMARY KEY, ts REAL, action TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS outcomes(id TEXT, hours INTEGER, ts REAL, price REAL, ret REAL, p_up REAL, brier REAL, PRIMARY KEY(id,hours));
CREATE TABLE IF NOT EXISTS lessons(n INTEGER PRIMARY KEY, ts REAL, report TEXT, ref TEXT, tag TEXT, lesson TEXT, evidence TEXT, UNIQUE(ref));
CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, ts REAL, report TEXT, spec TEXT UNIQUE, title TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS missed(cycle INTEGER PRIMARY KEY, ts REAL);
CREATE TABLE IF NOT EXISTS skips(cycle INTEGER PRIMARY KEY, ts REAL, why TEXT);
CREATE TABLE IF NOT EXISTS evals(id TEXT, hours INTEGER, ts REAL, body TEXT, PRIMARY KEY(id,hours));
"""
TABLES = ("reports", "execs", "outcomes", "lessons", "proposals", "missed", "skips", "evals")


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

    def _trend(self, h):
        """앞 절반과 뒤 절반의 점수 비교. 각 절반이 30건이 되기 전에는 판단하지 않는다."""
        b = [r[0] for r in self.q("SELECT brier FROM outcomes WHERE hours=? ORDER BY ts", h)]; n = len(b) // 2
        if n < 30:
            return {"first": None, "second": None, "trend": f"판단 불가(앞뒤 각 30건 필요, 현재 {n}건)"}
        x, y = b[:n], b[n:]; mx, my = sum(x) / len(x), sum(y) / len(y)
        se = (sum((v - mx) ** 2 for v in x) / len(x) ** 2 + sum((v - my) ** 2 for v in y) / len(y) ** 2) ** .5
        return {"first": mx, "second": my, "trend": "나아짐" if my < mx - 2 * se else "나빠짐" if my > mx + 2 * se else "뚜렷한 변화 없음"}

    def calibration(self):
        """말한 확률과 실제로 오른 비율. 칸마다 5건 미만이면 의미가 없다."""
        o = []
        for lo in (0, .4, .5, .6):
            hi = {0: .4, .4: .5, .5: .6, .6: 1.01}[lo]
            r = self.q("SELECT p_up,ret FROM outcomes WHERE p_up>=? AND p_up<?", lo, hi)
            if r:
                o.append({"range": f"{lo:.0%}~{min(hi, 1):.0%}", "n": len(r), "said": sum(x["p_up"] for x in r) / len(r), "was": sum(x["ret"] > 0 for x in r) / len(r)})
        return o

    def score(self):
        """예측 확률의 정확도. 브라이어 점수 0.25는 항상 50%라고 답한 것과 같다. 낮을수록 좋다."""
        o = {}
        for h in (24, 72):
            r = self.q("SELECT ret,p_up,brier FROM outcomes WHERE hours=?", h)
            d = [x for x in r if abs(x["p_up"] - .5) > .02]
            o[str(h)] = {"n": len(r), "brier": sum(x["brier"] for x in r) / len(r) if r else None, "hit": sum((x["ret"] > 0) == (x["p_up"] > .5) for x in d) / len(d) if d else None, "directional": len(d), **self._trend(h)}
        return o
