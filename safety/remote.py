"""control 브랜치 = 정지 상태의 두 번째 저장소. 실행 도중에도 GitHub 화면에서 누른 정지를 확인하고, 텔레그램 정지는 여기에 써서 재배포·재시작에도 남긴다.
저장소 쓰기 권한이 있는 소유자만 이 브랜치를 바꿀 수 있다."""
import json, os, subprocess
from . import Unverified

BRANCH = "refs/heads/control"
ID = {"GIT_AUTHOR_NAME": "paper-trader", "GIT_AUTHOR_EMAIL": "paper-trader@users.noreply.github.com", "GIT_COMMITTER_NAME": "paper-trader", "GIT_COMMITTER_EMAIL": "paper-trader@users.noreply.github.com"}


def on():
    return os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("NEXUS_CONTROL_GIT") == "1"


def git(*a, inp=None):
    try:
        r = subprocess.run(["git", *a], input=inp, capture_output=True, text=True, timeout=25, env={**{k: v for k, v in os.environ.items() if not k.startswith(("TELEGRAM", "CLAUDE_FIRE"))}, **ID, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unverified(f"정지 저장소 응답 없음: {type(e).__name__}") from None
    if r.returncode:
        raise Unverified("정지 저장소를 읽을 수 없음")
    return r.stdout.strip()


def tip():
    o = git("ls-remote", "origin", BRANCH)
    return o.split()[0] if o else ""


def read():
    """(커밋, {action, id, src}) 또는 ('', None)"""
    h = tip()
    if not h:
        return "", None
    git("fetch", "-q", "--depth", "1", "origin", h)
    try:
        c = json.loads(git("cat-file", "blob", f"{h}:control.json"))
        return h, {"action": str(c["action"]), "id": str(c["id"])}
    except (ValueError, KeyError, TypeError):
        raise Unverified("정지 명령 파일 형식 오류") from None


def write(act, cid, old):
    """그 사이 다른 명령이 들어왔으면(lease 불일치) 덮어쓰지 않는다. 다시 읽어 같은 내용일 때만 True."""
    b = git("hash-object", "-w", "--stdin", inp=json.dumps({"action": act, "id": cid}))
    t = git("mktree", inp=f"100644 blob {b}\tcontrol.json\n")
    c = git("commit-tree", t, "-m", act)
    git("push", "-q", f"--force-with-lease={BRANCH}:{old}", "origin", f"{c}:{BRANCH}")
    return tip() == c
