"""하루 한 번의 연구 주기: 관찰 → 분석 → 가설 → 백테스트 → 검증 → (통과 시) 전진 시험 → 평가 → 제안.
실험 기록은 추가만 가능하다. 실패한 실험도 지우지 않는다. 어떤 결과도 매매 전략을 자동으로 바꾸지 않는다."""
import json, os, sqlite3, sys, time
from . import hypotheses as HY, study as X
from trader import strategy as S

ROOT = os.path.join(os.path.dirname(__file__), "..")
PF = {"A": "v1", "B": "m1", "C": "c1", "D": "d1", "F": "f1"}


def db(path):
    c = sqlite3.connect(path); c.row_factory = sqlite3.Row
    c.executescript("""CREATE TABLE IF NOT EXISTS experiments(id INTEGER PRIMARY KEY, ts REAL, hyp TEXT, category TEXT, title TEXT, configs TEXT, data_to INTEGER, metrics TEXT, verdict TEXT, reasons TEXT);
    CREATE TABLE IF NOT EXISTS timeline(id INTEGER PRIMARY KEY, ts REAL, stage TEXT, text TEXT);""")
    for t in ("experiments", "timeline"):
        for op in ("UPDATE", "DELETE"):
            c.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{t} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append-only'); END")
    return c


def params(v):
    with open(os.path.join(ROOT, "strategies", v + ".json"), encoding="utf-8") as f:
        return json.load(f)["params"]


def forward(d, F, exps):
    """검증을 통과한 가설만, 통과한 시점 이후의 새 자료로 계산한다."""
    out, a = [], S.WARMUP - 1
    for e in exps:
        if e["verdict"] != "통과":
            continue
        m = json.loads(e["metrics"]); s = max(a, next((i for i, t in enumerate(F.t) if t > e["data_to"]), len(F)))
        if s >= len(F) - 1:
            out.append({"hyp": e["hyp"], "title": HY.NAMES.get(e["hyp"], e["title"]), "params": m["last"], "days": 0, "ret": 0, "hold": 0}); continue
        r = X.rets(X.pool_run(d, [(m["last"], a, 1, None)])[0][0])[s - a:]
        out.append({"hyp": e["hyp"], "title": HY.NAMES.get(e["hyp"], e["title"]), "params": m["last"], "days": round(len(r) / 6, 1), "ret": round(X.curve(r)[0], 4), "hold": round(F.c[-1] / F.c[s - 1] - 1, 4)})
    return out


def proposals(out):
    """Claude가 제안한 가설. 형식을 다시 검증하고 등록된 전략군의 숫자만 쓴다(코드는 실행하지 않음)."""
    from claude_ai.schema import Bad, hypothesis
    L = []
    try:
        with open(os.path.join(out, "..", "ai_queue.json"), encoding="utf-8") as f:
            for p in json.load(f)[:200]:
                h = hypothesis(p)
                if isinstance(p.get("id"), str) and p["id"][:1] == "C" and p["id"][1:].isdigit():
                    L.append((p["id"], "Claude 제안", h["title"], h["family"], h["fixed"], h["grid"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, Bad):
        pass
    return L


def main(data, out, per_day=None, first=6):
    t0 = time.time()
    os.makedirs(out, exist_ok=True)
    c = db(os.path.join(out, "research.db"))
    log = lambda s, x: (c.execute("INSERT INTO timeline(ts,stage,text) VALUES(?,?,?)", (time.time(), s, x)), c.commit(), print(s, x, flush=True))
    cov = json.load(open(os.path.join(data, "coverage.json")))
    F = X.features(data)
    done = {r["hyp"] for r in c.execute("SELECT hyp FROM experiments")}
    g = X.FM.regime(F, len(F) - 1)
    log("관찰", f"4시간봉 {len(F):,}개({X.ds(F.t[0])}~{X.ds(F.t[-1])}). 현재 국면 {g[0]}: {g[1]}")
    n = per_day or (first if not done else HY.PER_DAY)
    todo = [h for h in HY.HYP if h[0] not in done][:n]
    AI = proposals(out)
    todo += [h for h in AI if h[0] not in done][:1]      # 많이 시험할수록 합격 기준(우연 보정)이 엄격해진다
    today = []
    for h in todo:
        if time.time() - t0 > 1500:
            log("관찰", "무료 실행 시간을 아끼기 위해 남은 가설은 다음 날로 미룸"); break
        prior = HY.PRIOR_TRIALS + sum(json.loads(r["metrics"])["configs"] for r in c.execute("SELECT metrics FROM experiments"))
        log("가설", f"{h[0]} {h[2]}")
        m, v, bad = X.experiment(data, F, h, prior)
        c.execute("INSERT INTO experiments(ts,hyp,category,title,configs,data_to,metrics,verdict,reasons) VALUES(?,?,?,?,?,?,?,?,?)", (time.time(), h[0], h[1], h[2], json.dumps({"family": h[3], "fixed": h[4], "grid": h[5]}), F.t[-1], json.dumps(m, ensure_ascii=False), v, json.dumps(bad, ensure_ascii=False)))
        c.commit(); today.append(h[0])
        log("검증", f"{h[0]} {v}. 표본 밖 수익 {m['ret']:+.0%}, 샤프 {m['sharpe']:.2f}, 최대 낙폭 {m['mdd']:.0%}" + (f". 미달: {'; '.join(bad)}" if bad else ""))
    if not todo:
        log("가설", "등록된 가설을 모두 시험함. 새 가설은 사람이 추가해야 하며, 같은 시험을 반복해 합격시키지 않음")
    V = X.votes(data, F)
    sc = X.agent_scores(F, V); ab = X.ablation(F, V, params("m1"))
    pf = X.portfolios(data, F, {k: params(v) for k, v in PF.items() if k != "B"})
    E = [dict(r) for r in c.execute("SELECT * FROM experiments ORDER BY id")]
    fw = forward(data, F, E)
    log("평가", f"에이전트 4명 과거 성적, 계좌 전략 {len(pf)}개, 실행 지연, 시장 역사를 다시 계산. 소요 {time.time() - t0:.0f}초")
    ok = [e for e in E if e["verdict"] == "통과"]
    left = [h for h in HY.HYP if h[0] not in {e["hyp"] for e in E}]
    log("제안", (f"검증을 통과한 가설 {len(ok)}개를 전진 시험 중. 충분한 새 자료가 쌓일 때까지 적용하지 않음" if ok else "검증을 통과한 가설이 없어 전략 변경을 제안하지 않음"))
    s = {"ts": time.time(), "sec": round(time.time() - t0), "coverage": cov, "bars": len(F), "from": F.t[0], "to": F.t[-1], "regime": g, "gates": HY.GATES, "today": today,
         "experiments": [{**{k: e[k] for k in ("id", "ts", "hyp", "category", "title", "verdict")}, "name": HY.NAMES.get(e["hyp"], e["title"]), "reasons": json.loads(e["reasons"]), "m": json.loads(e["metrics"])} for e in E],
         "trials": HY.PRIOR_TRIALS + sum(json.loads(e["metrics"])["configs"] for e in E), "queue": [{"id": h[0], "category": h[1], "title": h[2]} for h in left + [h for h in AI if h[0] not in {e["hyp"] for e in E}]], "plan": [f"{h[0]} {h[2]}" for h in left[:HY.PER_DAY]],
         "agents": sc, "ablation": ab, "portfolios": pf, "forward": fw, "delays": X.delays(data, F, params("v1")), "history": X.history(data, F),
         "timeline": [dict(r) for r in c.execute("SELECT ts,stage,text FROM timeline ORDER BY id DESC LIMIT 60")]}
    s["sec"] = round(time.time() - t0)
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, separators=(",", ":"))
    c.close()
    print("완료", s["sec"], "초")


def due(out, now=None):
    """마지막 연구가 12시간 안에 끝났으면 다시 하지 않는다(중복 실행 방지)."""
    try:
        with open(os.path.join(out, "summary.json"), encoding="utf-8") as f:
            return (now or time.time()) - json.load(f)["ts"] > 12 * 3600
    except (OSError, ValueError, KeyError):
        return True


if __name__ == "__main__":
    if sys.argv[1] == "--due":
        sys.exit(0 if due(sys.argv[2]) else 3)
    main(sys.argv[1], sys.argv[2])
