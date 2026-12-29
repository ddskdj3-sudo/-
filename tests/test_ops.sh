#!/usr/bin/env bash
# 상태 복원·저장·긴급 정지·중단 조건을 로컬 git 저장소로 확인한다(네트워크 불필요).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd); W=$(mktemp -d); cd "$W"
git init -q --bare o.git; git init -q src; cp -r "$ROOT"/{trader,nexus,safety,futures,claude_ai,strategies,ops,data,research} src/
export NEXUS_OFFLINE=1 NEXUS_CONTROL_GIT=1; cd src; git add -A; git -c user.name=t -c user.email=t@t commit -qm x; git push -q ../o.git HEAD:refs/heads/main; cd ..
mkdir bin; cat > bin/python3 <<P
#!/usr/bin/env bash
exec $(command -v python3) - "\$@" <<'Q'
import sys, os, runpy
sys.path[:0] = [os.getcwd(), "research"]
import backtest, trader.market as M
class U(M.Replay):
    extra_slip = 0.0
    def __init__(s): super().__init__(backtest.load()); s.t = s.b[int(os.environ["KBAR"])][0] + 30
M.Upbit = U
import futures.market as FM, futures_backtest as FB, csv
R = [(int(r["ts"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))) for r in csv.DictReader(open("data/okx_btc_usdt_swap_4h.csv"))]
FM.Okx = lambda u: FM.FutReplay(u, R, FB.load()[1])
sys.argv = ["trader"] + sys.argv[3:]
runpy.run_module("trader", run_name="__main__")
Q
P
chmod +x bin/python3
run() { rm -rf "$W/c"; git clone -q --branch main o.git c; (cd c; KBAR=$1 PATH="$W/bin:$PATH" bash ops/run.sh); }
n() { git -C o.git cat-file blob "$1:$2" > t.out; wc -l < t.out; }
run -100; run -100; [ "$(n records decisions.jsonl)" = 1 ]
[ "$(git -C o.git rev-list --count records)" = 1 ]
run -99; run -98; [ "$(n records decisions.jsonl)" = 3 ]
[ "$(git -C o.git rev-list --count records)" = 3 ]; [ "$(git -C o.git rev-list --count state)" = 1 ]
cd c; printf '{"action":"stop","id":"1"}' > control.json; T=$(printf '100644 blob %s\tcontrol.json\n' "$(git hash-object -w control.json)" | git mktree)
git push -q -f origin "$(git -c user.name=t -c user.email=t@t commit-tree "$T" -m s):refs/heads/control"; cd ..
run -97; git -C o.git cat-file blob state:data.json | grep -q '"status":"stopped"'; [ "$(n records decisions.jsonl)" = 3 ]
for f in ai.db i1.db ai_brief.json ai_queue.json safety.db safety.db.bak g1.db h1.db g1.db.bak; do git -C o.git cat-file -e state:$f; done; git -C o.git cat-file -e records:G-g1/ledger.jsonl
git -C o.git cat-file blob state:data.json | grep -q '"state":"stop"'
(cd c; PYTHONPATH=. python3 - <<'Q'
from safety import remote as r, Unverified
h, c = r.read(); assert c == {"action": "stop", "id": "1"}
assert r.write("resume", "tg9", h) and r.read()[1]["id"] == "tg9"
try: r.write("resume", "tg10", h); raise SystemExit("옛 정지 상태를 덮어씀")
except Unverified: pass
assert r.write("stop", "tg11", r.tip())
Q
)
git -C o.git cat-file -e state:multi.db; git -C o.git cat-file -e state:nexus.db; [ "$(n records meetings.jsonl)" = 3 ]
git -C o.git update-ref -d refs/heads/state
if run -96 2>err.txt; then echo "DB가 없는데 새로 시작함"; exit 1; fi; grep -q "새 실험을 시작하지 않고" err.txt
echo "ops 테스트 통과"
