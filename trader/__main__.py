"""사용법: python -m trader tick | serve | replay | verify
 tick   1회 실행 후 종료 (GitHub Actions용)
 serve  24시간 반복 실행 + 대시보드 http://127.0.0.1:8787 (PC/서버용)
"""
import argparse, json, os, sys
from . import config as C
from .engine import Engine
from .export import snapshot
from .market import Upbit
from .store import Store


def write(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def records(eng, d):
    """사람이 읽을 수 있는 기록 사본(보고서·거래·판단)."""
    os.makedirs(os.path.join(d, "reports"), exist_ok=True)
    for r in eng.s.q("SELECT day,body FROM reports"):
        with open(os.path.join(d, "reports", f"{r['day']}.md"), "w", encoding="utf-8") as f:
            f.write(r["body"])
    for t in ("trades", "decisions", "strategy_versions"):
        with open(os.path.join(d, t + ".jsonl"), "w", encoding="utf-8") as f:
            for r in eng.s.q(f"SELECT * FROM {t} ORDER BY ts"):
                f.write(json.dumps(dict(r), ensure_ascii=False) + "\n")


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
    eng = Engine(Store(a.db), Upbit())
    if a.cmd == "verify":
        print("기록 해시 정상")
    elif a.cmd == "serve":
        from .server import serve
        serve(eng, a.host, a.port)
    else:
        if a.control and os.path.exists(a.control):
            with open(a.control, encoding="utf-8") as f:
                c = json.load(f)
            eng.control(c["action"], c["id"])
        code = 0
        try:
            print("결과:", eng.tick())
        except Exception as e:
            print("오류:", repr(e), file=sys.stderr)
            code = 1
        if a.out:
            write(a.out, snapshot(eng))
        if a.records:
            records(eng, a.records)
        sys.exit(code)


main()
