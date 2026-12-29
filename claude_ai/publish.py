"""Claude 세션이 보고서를 검사하고 전용 브랜치에만 올리는 도구.
  python3 -m claude_ai.publish brief brief.json            최신 자료 받기
  python3 -m claude_ai.publish check draft.json brief.json  형식만 검사
  python3 -m claude_ai.publish send draft.json brief.json scheduled|manual 시작시각(초)
main, state 등 다른 브랜치는 건드리지 않으며, 강제로 덮어쓰지 않는다."""
import glob, json, os, secrets, subprocess, sys, tempfile, time
from datetime import datetime
from . import schema as X

BRANCH = "refs/heads/claude/nexus-ai"
ID = {f"GIT_{a}_{b}": v for a in ("AUTHOR", "COMMITTER") for b, v in (("NAME", "paper-trader"), ("EMAIL", "paper-trader@users.noreply.github.com"))}


def git(*a, inp=None, env=None):
    r = subprocess.run(["git", *a], input=inp, capture_output=True, text=True, timeout=90, env={**os.environ, **ID, **(env or {})})
    if r.returncode:
        raise SystemExit(f"git {a[0]} 실패: {r.stderr.strip()[-400:]}")
    return r.stdout.strip()


def usage(since, root=None):
    """이 세션의 대화 기록에서 시작 시각 이후의 실제 사용량과 모델 이름을 읽는다. 내용은 읽어도 저장하지 않는다."""
    F = glob.glob(os.path.join(root or os.path.expanduser("~/.claude/projects"), "**", "*.jsonl"), recursive=True)
    F = [f for f in F if os.path.getmtime(f) >= since]
    M, S, W = {}, set(), {"WebSearch": set(), "WebFetch": set()}
    for f in F:
        for line in open(f, encoding="utf-8", errors="replace"):
            try:
                j = json.loads(line); m = j.get("message") or {}
                if j.get("type") != "assistant" or not m.get("usage") or datetime.fromisoformat(j["timestamp"].replace("Z", "+00:00")).timestamp() < since:
                    continue
            except (ValueError, KeyError, AttributeError):
                continue
            M[m.get("id")] = m; S.add(m.get("model"))
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") in W:
                    W[c["name"]].add(c.get("id"))
    g = lambda k: sum((m["usage"].get(k) or 0) for m in M.values())
    h = sum(((m["usage"].get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0) for m in M.values())
    return {"input": g("input_tokens"), "output": g("output_tokens"), "cache_read": g("cache_read_input_tokens"), "cache_write_1h": h, "cache_write_5m": max(0, g("cache_creation_input_tokens") - h), "searches": len(W["WebSearch"]), "fetches": len(W["WebFetch"]), "turns": len(M),
            "models": sorted(x for x in S if x and x != "<synthetic>"), "session": (os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "")[:80] or None}


def build(d, b, trigger, started):
    now = time.time(); c = int(now // X.BAR) * X.BAR
    g = time.gmtime(c + 32400)
    return {**d, "schema": X.VERSION, "id": f"cl-{time.strftime('%Y%m%d-%H%M', g)}-{secrets.token_hex(4)}", "strategy_version": X.STRATEGY, "prompt_version": X.PROMPT, "created": round(now), "expires": min(round(now) + X.MAX_LIFE, c + X.BAR + 1800),
            "started": round(started), "cycle": c, "brief_ts": round(b["generated"]), "price": b["price"], "trigger": trigger, "usage": usage(started)}


def main():
    a = sys.argv[1:]
    if a[0] == "brief":
        git("fetch", "-q", "--depth", "1", "origin", "refs/heads/state")
        s = git("cat-file", "blob", "FETCH_HEAD:ai_brief.json")
        open(a[1], "w", encoding="utf-8").write(s); b = json.loads(s)
        age = time.time() - b["generated"]
        print(f"자료 시각 {age / 60:.0f}분 전, 가격 {b['price']:,.0f}원, 진입 가능: {b['safety']['can_enter']}, 복기 대상 {b['memory']['to_review']}")
        if age > 7000:
            raise SystemExit("자료가 2시간 가까이 갱신되지 않았습니다. 판단을 올리지 말고 끝내세요.")
        return
    d, b = json.load(open(a[1], encoding="utf-8")), json.load(open(a[2], encoding="utf-8"))
    r = build(d, b, a[3] if a[0] == "send" else "manual", float(a[4]) if a[0] == "send" else time.time() - 60)
    raw = json.dumps(r, ensure_ascii=False, indent=1)
    try:
        o = X.check(raw.encode(), time.time())
    except X.Bad as e:
        raise SystemExit(f"보고서 오류: {e}")
    if o["dropped"]:
        print("전략 제안은 제외됨:", o["dropped"])
    if a[0] == "check":
        print("형식 정상"); return
    o = git("ls-remote", "origin", BRANCH); old = o.split()[0] if o else ""
    blob = git("hash-object", "-w", "--stdin", inp=raw)
    with tempfile.TemporaryDirectory() as t:
        env = {"GIT_INDEX_FILE": os.path.join(t, "i")}
        if old:
            git("fetch", "-q", "--depth", "1", "origin", old); git("read-tree", old, env=env)
        for p in ("latest.json", f"reports/{r['id']}.json"):
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{p}", env=env)
        c = git("commit-tree", git("write-tree", env=env), *(["-p", old] if old else []), "-m", f"Claude 분석 {r['id']} ({r['trigger']})")
    git("push", "-q", "origin", f"{c}:{BRANCH}")
    if git("ls-remote", "origin", BRANCH).split()[0] != c:
        raise SystemExit("올린 뒤 확인에 실패했습니다.")
    print(f"올림 확인: {r['id']} · {r['decision']['action']} · 모델 {', '.join(r['usage']['models']) or '확인 불가'} · 출력 {r['usage']['output']:,}토큰")


if __name__ == "__main__":
    main()
