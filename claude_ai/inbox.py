"""전용 브랜치(claude/nexus-ai)의 latest.json 하나만 읽는다. 그 브랜치의 다른 파일은 읽지도 실행하지도 않는다."""
import os
from safety import Unverified, remote

BRANCH = "refs/heads/claude/nexus-ai"


def read(last):
    """새 커밋이 있으면 (커밋, 내용), 없으면 (커밋, None). 브랜치가 없으면 ('', None)."""
    if not remote.on():
        return "", None
    o = remote.git("ls-remote", "origin", BRANCH)
    h = o.split()[0] if o else ""
    if not h or h == last:
        return h, None
    remote.git("fetch", "-q", "--depth", "1", "origin", h)
    try:
        if int(remote.git("cat-file", "-s", f"{h}:latest.json")) > 60_000:
            return h, "too big"
        return h, remote.git("cat-file", "blob", f"{h}:latest.json")
    except (Unverified, ValueError):
        return h, None      # 아직 보고서가 없는 브랜치
