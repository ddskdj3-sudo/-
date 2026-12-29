#!/usr/bin/env bash
# GitHub Actions 1회 실행: 상태 복원 → tick → 상태 저장. 브랜치 역할:
#   state   최신 DB와 대시보드 JSON (매번 교체)   records  보고서·거래·판단 기록 (이력 누적)   control  긴급 정지 명령
set -euo pipefail
mkdir -p state out
tip() { # 브랜치가 확실히 없을 때만 빈 값. 통신 오류면 중단(새 실험으로 덮어쓰는 사고 방지)
  local o rc=0; o=$(git ls-remote --exit-code origin "refs/heads/$1") || rc=$?
  if [ $rc = 0 ]; then echo "${o%%[[:space:]]*}"; elif [ $rc != 2 ]; then echo "원격 저장소 확인 실패($rc)" >&2; return 1; fi; }
get() { git fetch -q --depth 1 origin "$1"; git cat-file blob "$1:$2" > "$3"; }
S=$(tip state); R=$(tip records); K=$(tip control)
FILES="trader.db trader.db.bak multi.db multi.db.bak nexus.db c1.db d1.db e1.db f1.db safety.db safety.db.bak g1.db g1.db.bak h1.db h1.db.bak c1.db.bak d1.db.bak e1.db.bak f1.db.bak ai.db ai.db.bak i1.db i1.db.bak"
if [ -n "$S" ]; then get "$S" trader.db state/trader.db   # 기존 실험 원장은 반드시 있어야 한다
  for f in $FILES; do if git cat-file -e "$S:$f" 2>/dev/null; then git cat-file blob "$S:$f" > "state/$f"; fi; done
elif [ -n "$R" ]; then echo "기록은 있는데 DB가 없습니다. 새 실험을 시작하지 않고 중단합니다." >&2; exit 1; fi
Q=$(tip research); if [ -n "$Q" ]; then get "$Q" summary.json state/research.json || rm -f state/research.json; fi   # 연구 결과가 없거나 깨져도 매매는 계속
if [ -n "$K" ]; then get "$K" control.json control.json; fi
code=0; python3 -m trader tick --out out/data.json --records out/records --control control.json || code=$?
[ -s state/trader.db ] || { echo "DB 없음" >&2; exit 1; }
put() { local b; b=$(git hash-object -w "$2"); git update-index --add --cacheinfo "100644,$b,$1"; }
export GIT_AUTHOR_NAME=paper-trader GIT_AUTHOR_EMAIL=paper-trader@users.noreply.github.com GIT_COMMITTER_NAME=paper-trader GIT_COMMITTER_EMAIL=paper-trader@users.noreply.github.com
export GIT_INDEX_FILE; GIT_INDEX_FILE=$(mktemp -u)
for f in $FILES; do if [ -s "state/$f" ]; then put "$f" "state/$f"; fi; done
for f in data.json meetings.json learn.json heartbeat.json ai_brief.json ai_queue.json; do if [ -s "out/$f" ]; then put "$f" "out/$f"; fi; done
C=$(git commit-tree "$(git write-tree)" -m "state $(date -u +%FT%TZ)")
git push -q --force-with-lease="refs/heads/state:$S" origin "$C:refs/heads/state"
GIT_INDEX_FILE=$(mktemp -u); n=0
while IFS= read -r f; do put "${f#out/records/}" "$f"; n=1; done < <(find out/records -type f -size +0 2>/dev/null)
if [ $n = 1 ]; then T=$(git write-tree)
  if [ -n "$R" ]; then git fetch -q --depth 1 origin "$R"; fi
  if [ -z "$R" ] || [ "$(git rev-parse "$R^{tree}")" != "$T" ]; then
    C=$(git commit-tree "$T" ${R:+-p "$R"} -m "기록 $(TZ=Asia/Seoul date '+%F %H:%M') KST"); git push -q origin "$C:refs/heads/records"; fi; fi
exit $code
