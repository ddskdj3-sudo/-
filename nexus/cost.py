"""운영 비용과 무료 한도. 확인할 수 없는 값은 0원으로 쓰지 않고 '확인 불가'로 표시한다."""
import json, math, os, time, urllib.request

CF_DAY = 100_000


def visibility(db, now):
    """공개 저장소인지 GitHub에서 직접 확인(6시간마다)."""
    c = db.get("visibility")
    if c and now - c["ts"] < 6 * 3600:
        return c["v"]
    repo, v = os.environ.get("GITHUB_REPOSITORY"), None
    if repo and not os.environ.get("NEXUS_OFFLINE"):
        try:
            h = {"User-Agent": "nexus", "Accept": "application/vnd.github+json"}
            if os.environ.get("GITHUB_TOKEN"):
                h["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
            with urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{repo}", headers=h), timeout=10) as r:
                v = "private" if json.load(r)["private"] else "public"
        except Exception:
            v = None
    db.set("visibility", {"ts": now, "v": v})
    return v


def build(db, now, tg_on):
    k = time.gmtime(now + 32400)
    d0 = (now + 32400) // 86400 * 86400 - 32400
    mo = d0 - (k.tm_mday - 1) * 86400
    R = db.q("SELECT ts,sec,trigger FROM runs WHERE ts>=?", mo)
    mins = lambda rows: sum(max(1, math.ceil((r["sec"] + 15) / 60)) for r in rows)   # 준비 시간 15초 가산, 1분 단위 올림
    today = [r for r in R if r["ts"] >= d0]
    m_used, t_used = mins(R), mins(today)
    first = min((r["ts"] for r in R), default=now)
    est = m_used / max((now - first) / 86400, 1) * 30
    gh = os.environ.get("GITHUB_ACTIONS") == "true"
    v = visibility(db, now) if gh else None
    I = []
    def add(name, state, cost, usage, note, pct=None):
        I.append({"name": name, "state": state, "cost": cost, "usage": usage, "note": note, "pct": pct})
    eco = False
    if not gh:
        add("서버(이 컴퓨터)", "gray", None, "해당 없음", "전기 요금은 측정할 수 없습니다.")
    elif v == "public":
        add("GitHub Actions 서버", "green", 0, f"오늘 {t_used}분, 이번 달 {m_used}분, 30일 예상 약 {est:,.0f}분", "공개 저장소의 표준 실행기는 무료이며 분 한도가 없습니다. 매매 엔진 실행분만 추정한 값이며, 전략 연구 작업이 하루 한 번 몇 분 더 실행됩니다.")
    elif v == "private":
        p = m_used / 2000; eco = p >= .8 or est > 2000
        add("GitHub Actions 서버", "red" if p >= .95 else "yellow" if eco else "green", 0 if p < 1 else None, f"이번 달 {m_used}/2,000분, 30일 예상 약 {est:,.0f}분", "비공개 저장소는 월 2,000분까지 무료입니다. 한도의 95%에서 분석 기능을 멈춥니다.", p)
    else:
        eco = True
        add("GitHub Actions 서버", "gray", None, f"이번 달 약 {m_used}분", "저장소 공개 여부를 확인하지 못했습니다. 안전을 위해 분석 주기를 늘립니다.")
    size = sum(os.path.getsize(os.path.join(os.path.dirname(db.path), f)) for f in os.listdir(os.path.dirname(db.path)) if f.endswith((".db", ".bak")))
    add("데이터베이스(SQLite)", "green" if size < 5e7 else "yellow", 0, f"{size / 1e6:.1f} MB", "파일 하나로 동작해 별도 요금이 없습니다. GitHub의 파일 한도는 100 MB입니다.", size / 1e8)
    add("AI 언어 모델 API", "green", 0, "호출 0회", "프로그램에 유료 AI를 호출하는 코드가 없습니다.")
    add("텔레그램", "green" if tg_on else "gray", 0 if tg_on else None, "연결됨" if tg_on else "아직 연결하지 않음", "공식 Bot API는 무료입니다.")
    n = sum(r["today"] for r in db.q("SELECT today FROM sources WHERE day=?", time.strftime("%Y-%m-%d", k)))
    add("공개 데이터", "green", 0, f"오늘 {n}회 요청", "키와 결제 정보가 필요 없는 공개 자료만 사용합니다.")
    cf = [r for r in today if r["trigger"] == "cloudflare"]
    add("Cloudflare 예약 호출", "gray", None, f"오늘 엔진을 깨운 횟수 {len(cf)}회" if cf else "아직 연결 확인 안 됨", f"무료 한도는 하루 {CF_DAY:,}회이고 설계상 하루 1,440회(1.4%)를 씁니다. 실제 사용량은 Cloudflare 화면에서만 확인됩니다.", 0.0144 if cf else None)
    add("Claude Pro", "gray", None, "확인 불가", "이 시스템은 실행 중에 Claude를 사용하지 않습니다. 구독 사용량은 여기서 조회할 수 없습니다.")
    red = any(x["state"] == "red" for x in I)
    unknown = [x["name"] for x in I if x["cost"] is None]
    return {"ts": now, "items": I, "today": t_used, "month": m_used, "est": round(est), "eco": eco, "halt": red, "unknown": unknown,
            "headline": "확인된 추가 비용 0원", "note": "프로그램이 직접 확인할 수 있는 항목만 합산했습니다. 실제 청구 내역은 각 서비스의 결제 화면이 기준입니다."}
