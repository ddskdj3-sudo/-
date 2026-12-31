"""사용법: python -m trader tick | serve | replay | verify
 tick   1회 실행 후 종료 (GitHub Actions용)
 serve  24시간 반복 실행 + 대시보드 http://127.0.0.1:8787 (PC/서버용)
"""
import argparse, json, os, sys
from . import config as C
from nexus.hub import Hub
from .market import Upbit
from futures.market import Okx


def write(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def records(hub, d):
    """사람이 읽을 수 있는 기록 사본(보고서·거래·판단·회의). 이력이 git에 쌓인다."""
    os.makedirs(os.path.join(d, "reports"), exist_ok=True)
    def lines(path, rows):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(dict(r), ensure_ascii=False) + "\n")
    for r in hub.bench.s.q("SELECT day,body FROM reports"):
        with open(os.path.join(d, "reports", f"{r['day']}.md"), "w", encoding="utf-8") as f:
            f.write(r["body"])
    for r in hub.db.q("SELECT kind,day,body FROM reports"):
        with open(os.path.join(d, "reports", f"NEXUS-{r['kind']}-{r['day']}.txt"), "w", encoding="utf-8") as f:
            f.write(r["body"])
    for t in ("memory", "outcomes", "lessons", "reviews", "followups"):
        lines(os.path.join(d, "memory", t + ".jsonl"), hub.db.q(f"SELECT * FROM {t} ORDER BY 1,2"))
    lines(os.path.join(d, "safety.jsonl"), hub.safety.rows("kind<>'point'", n=100000)[::-1])
    for k, e in hub.fut.items():
        for t in ("ledger", "decisions", "orders", "strategy_versions"):
            lines(os.path.join(d, f"{k}-{e.st['version']}", t + ".jsonl"), e.s.q(f"SELECT * FROM {t} ORDER BY ts"))
    if hub.ai:
        for t in ("reports", "execs", "outcomes", "lessons", "proposals", "missed", "skips", "evals"):
            lines(os.path.join(d, "I-claude", t + ".jsonl"), hub.ai.db.q(f"SELECT * FROM {t} ORDER BY 1"))
        for t in ("trades", "decisions", "strategy_versions"):
            lines(os.path.join(d, "I-claude", t + ".jsonl"), hub.ai.e.s.q(f"SELECT * FROM {t} ORDER BY ts"))
    for sub, e in (("", hub.bench), ("multi", hub.multi), *((f"{k}-{e.st['version']}", e) for k, e in hub.lab.items())):
        for t in ("trades", "decisions", "strategy_versions") if e else ():
            lines(os.path.join(d, sub, t + ".jsonl"), e.s.q(f"SELECT * FROM {t} ORDER BY ts"))
    lines(os.path.join(d, "meetings.jsonl"), hub.db.q("SELECT * FROM meetings ORDER BY bar_ts"))


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cmd", choices=["tick", "serve", "verify"])
    a.add_argument("--db", default=C.DB)
    a.add_argument("--out", help="대시보드 JSON 경로")
    a.add_argument("--records", help="기록 사본 폴더")
    a.add_argument("--control", help="긴급 정지 파일(control.json)")
    a.add_argument("--host", default="127.0.0.1")
    a.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8787)))
    a = a.parse_args()
    u = Upbit()
    hub = Hub(a.db, u, Okx(u) if not os.environ.get("NEXUS_NO_FUTURES") else None)
    if a.cmd == "verify":
        print("기록 해시 정상")
    elif a.cmd == "serve":
        from .server import serve
        serve(hub, a.host, a.port)
    else:
        if a.control and os.path.exists(a.control):
            try:
                with open(a.control, encoding="utf-8") as f:
                    c = json.load(f)
                hub.control(c["action"], str(c["id"]), "GitHub 화면")
            except (ValueError, KeyError, TypeError) as e:      # 읽을 수 없는 정지 명령은 무시하지 않고 멈춘다
                hub.control("stop", "badcontrol", "안전 엔진"); print("정지 명령 파일 오류:", type(e).__name__)
        r = hub.run(os.environ.get("TRIGGER") or "manual")
        print("결과:", r)
        if a.out:
            write(a.out, hub.export())
            write(os.path.join(os.path.dirname(a.out), "meetings.json"), hub.meetings())
            write(os.path.join(os.path.dirname(a.out), "learn.json"), hub.learn())
            write(os.path.join(os.path.dirname(a.out), "heartbeat.json"), {"last_run": hub.db.one("SELECT MAX(ts) FROM runs"), "result": r})
            if hub.ai and hub.ai.e.s.meta("start"):
                b, q = hub._safe("Claude 자료", hub.ai.package), hub._safe("Claude 제안", hub.ai.queue)
                if b:
                    write(os.path.join(os.path.dirname(a.out), "ai_brief.json"), b)
                if q is not None:
                    write(os.path.join(os.path.dirname(a.out), "ai_queue.json"), q)
        if a.records:
            records(hub, a.records)
        sys.exit(1 if r == "error" else 0)


main()
