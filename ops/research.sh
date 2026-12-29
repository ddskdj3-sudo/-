#!/usr/bin/env bash
# 하루 한 번 연구: 자료 갱신(data 브랜치, 최신본만) → 연구(research 브랜치, 이력 누적)
set -euo pipefail
tip() { local o rc=0; o=$(git ls-remote --exit-code origin "refs/heads/$1") || rc=$?
  if [ $rc = 0 ]; then echo "${o%%[[:space:]]*}"; elif [ $rc != 2 ]; then echo "원격 확인 실패($rc)" >&2; return 1; fi; }
restore() { mkdir -p "$2"; if [ -n "$1" ]; then git fetch -q --depth 1 origin "$1"; git archive "$1" | tar x -C "$2"; fi; }
tree() { export GIT_INDEX_FILE; GIT_INDEX_FILE=$(mktemp -u); (cd "$1"; find . -type f ! -name '*.tmp' ! -name '*-journal') | while IFS= read -r f; do
  git update-index --add --cacheinfo "100644,$(git hash-object -w "$1/$f"),${f#./}"; done; git write-tree; unset GIT_INDEX_FILE; }
export GIT_AUTHOR_NAME=paper-trader GIT_AUTHOR_EMAIL=paper-trader@users.noreply.github.com GIT_COMMITTER_NAME=paper-trader GIT_COMMITTER_EMAIL=paper-trader@users.noreply.github.com
D=$(tip data); R=$(tip research); restore "$D" rs/data; restore "$R" rs/out
if ! python3 -m lab.cycle --due rs/out; then echo "최근 12시간 안에 연구를 마쳐 건너뜁니다"; exit 0; fi
if [ "${SKIP_COLLECT:-}" != 1 ]; then python3 -m lab.collect rs/data
  C=$(git commit-tree "$(tree rs/data)" -m "자료 $(date -u +%F)"); git push -q --force-with-lease="refs/heads/data:$D" origin "$C:refs/heads/data"; fi
S=$(tip state); if [ -n "$S" ]; then git fetch -q --depth 1 origin "$S"; git cat-file blob "$S:ai_queue.json" > rs/ai_queue.json 2>/dev/null || rm -f rs/ai_queue.json; fi   # Claude가 제안한 가설(없어도 계속)
if [ -f lab/cycle.py ]; then code=0; python3 -m lab.cycle rs/data rs/out || code=$?
  T=$(tree rs/out)
  if [ -z "$R" ] || [ "$(git rev-parse "$R^{tree}")" != "$T" ]; then C=$(git commit-tree "$T" ${R:+-p "$R"} -m "연구 $(TZ=Asia/Seoul date '+%F %H:%M') KST"); git push -q origin "$C:refs/heads/research"; fi
  exit $code; fi
