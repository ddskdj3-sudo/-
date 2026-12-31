"""Claude 보고서 형식과 검증. 보고서는 '자료'일 뿐이며 어떤 문장도 명령으로 실행하지 않는다.
형식이 틀리거나, 오래됐거나, 중복이면 거부한다. 여기를 통과해도 주문은 안전 엔진의 심사를 따로 받는다."""
import json, math, re, time
from urllib.parse import urlparse

BAR, VERSION, PROMPT, STRATEGY = 14400, 1, "p3", "i1"
MAX_BYTES, MAX_LIFE, MAX_DRIFT = 60_000, 5400, .03
ID = re.compile(r"^cl-\d{8}-\d{4}-[a-f0-9]{8}$")
SECRET = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|sk-ant-[\w-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY")
PRIVATE = re.compile(r"[\w.+-]+@[\w-]+\.[a-z]{2,}|\b01[016789]-?\d{3,4}-?\d{4}\b|\b\d{6}-[1-4]\d{6}\b|(?<![\d.])\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}(?!\d)|\bsession_[A-Za-z0-9]{16,}", re.I)     # 이메일, 휴대전화, 주민번호, 카드번호, 세션 주소
TAGS = ("추격 매수", "너무 이른 매도", "너무 늦은 매도", "뉴스 과대평가", "뉴스 과소평가", "추세 무시", "위험 과소평가", "지나친 관망", "근거 부족", "판단이 맞음", "운이 좋았음", "기타")
TEXT = {"market": 1200, "assessment": 1500, "cash_case": 600, "vs_algos": 600}
LIST = {"bull": (1, 8), "bear": (1, 8), "conflicts": (0, 6), "analogs": (0, 5), "risks": (1, 6), "invalidation": (1, 6), "lessons_applied": (0, 6), "limits": (1, 8)}
# p2: 짧은 보고서. 새 올리기 도구가 이 길이를 지키게 한다(엔진은 예전 길이도 받는다).
SHORT = {"market": 450, "assessment": 600, "cash_case": 220, "vs_algos": 220}
SHORT_LIST = {"bull": 4, "bear": 4, "conflicts": 3, "analogs": 2, "risks": 3, "invalidation": 3, "lessons_applied": 3, "limits": 3}


def brevity(r):
    e = [f"{k} {len(r.get(k) or '')}자(최대 {n})" for k, n in SHORT.items() if len(r.get(k) or "") > n]
    e += [f"{k} {len(r.get(k) or [])}개(최대 {n})" for k, n in SHORT_LIST.items() if len(r.get(k) or []) > n]
    e += [f"{k}의 항목이 180자를 넘음" for k in SHORT_LIST if any(len(str(x)) > 180 for x in r.get(k) or [])]
    if len(r.get("news") or []) > 8:
        e.append("news 최대 8개")
    if any(not isinstance(y, dict) or not isinstance(y.get("key"), bool) or not str(y.get("topic") or "").strip() for y in r.get("news") or []):
        raise Bad("news마다 topic(무슨 일인지 짧은 이름)과 key(판단에 영향을 주면 true)가 필요함")
    if e:
        raise Bad("너무 김: " + ", ".join(e))


def verified(news):
    """판단에 영향을 준 뉴스를 사건별로 묶어 얼마나 확인했는지 센다. read는 올리기 도구가 실제 열람 기록에서 적은 값이다.
    확인: 서로 다른 사이트 2곳 이상 + 본문을 연 곳 1곳 이상 + 발행 시각 있음. 같은 원문을 옮긴 기사인지는 구분하지 못한다."""
    T = {}
    for y in news:
        if y.get("key"):
            T.setdefault(y["topic"], []).append(y)
    o = []
    for k, v in T.items():
        n, rd, at = len({(urlparse(y["url"]).hostname or "").removeprefix("www.") for y in v}), any(y.get("read") for y in v), any(y["published"] for y in v if y.get("read"))
        o.append({"topic": k, "sources": n, "read": rd, "time": at, "level": "확인" if n >= 2 and rd and at else "일부 확인" if rd else "제목만"})
    return o


# 전략 제안은 이미 있는 전략군의 숫자만 바꿀 수 있다. 코드는 받지 않는다. (최소, 최대, 정수 여부)
COMMON = {"atr_k": (2, 10, 0), "target_vol": (.1, 1.0, 0), "hard_stop": (.03, .15, 0)}
FAMILY = {"trend": {"fast": (10, 100, 1), "slow": (100, 600, 1)}, "momentum": {"look": (20, 200, 1), "hot": (60, 101, 0)}, "breakout": {"look": (10, 180, 1), "slow": (100, 600, 1), "volx": (.5, 3, 0)},
          "reversion": {"rsi": (15, 40, 0), "slow": (100, 600, 1)}, "volbreak": {"k": (.2, 1.2, 0), "slow": (100, 600, 1)}, "squeeze": {"q": (.05, .5, 0)}, "regime": {"er": (.1, .6, 0)}, "tech": {},
          "senti": {"lo": (5, 40, 0), "hi": (50, 90, 0)}, "riskalloc": {"slow": (100, 600, 1), "band": (0, .06, 0)}}


class Bad(ValueError):
    pass


def num(x, lo, hi, name):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not lo <= x <= hi:
        raise Bad(f"{name} 값이 범위({lo}~{hi}) 밖이거나 숫자가 아님")
    return x


def text(x, n, name, least=1):
    if not isinstance(x, str) or not least <= len(x.strip()) <= n:
        raise Bad(f"{name} 문장이 없거나 너무 김({n}자까지)")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", x.strip())


def hypothesis(h):
    """제안 하나를 (전략군, 고정값, 시험값)으로 정리한다. 범위를 벗어나면 거부."""
    fam = h.get("family")
    if fam not in FAMILY:
        raise Bad("전략 제안: 등록된 전략군이 아님")
    R = {**COMMON, **FAMILY[fam]}
    def ok(k, v):
        if k not in R:
            raise Bad(f"전략 제안: {k}는 쓸 수 없는 항목")
        num(v, R[k][0], R[k][1], f"전략 제안 {k}")
        if R[k][2] and v != int(v):
            raise Bad(f"전략 제안 {k}는 정수여야 함")
        return int(v) if R[k][2] else float(v)
    fix, grid = h.get("fixed") or {}, h.get("grid") or {}
    if not isinstance(fix, dict) or not isinstance(grid, dict) or not 1 <= len(grid) <= 3 or set(fix) & set(grid):
        raise Bad("전략 제안: 시험할 값은 1~3개 항목이어야 함")
    fix = {k: ok(k, v) for k, v in fix.items()}; g = {}
    for k, v in grid.items():
        if not isinstance(v, list) or not 2 <= len(v) <= 5:
            raise Bad("전략 제안: 항목마다 2~5개 값이 필요함")
        g[k] = sorted({ok(k, x) for x in v})
    if math.prod(len(v) for v in g.values()) > 12:
        raise Bad("전략 제안: 조합은 12개까지(과최적화 방지)")
    if set(R) != set(fix) | set(g):
        raise Bad("전략 제안: 빠진 항목 " + ", ".join(sorted(set(R) - set(fix) - set(g))))
    if fam == "trend" and max(g.get("fast", [fix.get("fast")])) >= min(g.get("slow", [fix.get("slow")])):
        raise Bad("전략 제안: fast는 slow보다 작아야 함")
    return {"title": text(h.get("title"), 80, "전략 제안 제목", 5), "why": text(h.get("why"), 500, "전략 제안 근거", 10), "family": fam, "fixed": fix, "grid": g}


def check(raw, now, seen=lambda i: False, done=lambda c: False, price=None):
    """(정리된 보고서). 문제가 있으면 Bad. seen: 이미 받은 id, done: 이미 판단한 4시간 구간."""
    if len(raw) > MAX_BYTES:
        raise Bad("보고서가 너무 큼")
    try:
        r = json.loads(raw)
    except ValueError:
        raise Bad("JSON 형식이 아님") from None
    if not isinstance(r, dict) or r.get("schema") != VERSION:
        raise Bad("지원하지 않는 보고서 형식")
    if SECRET.search(raw if isinstance(raw, str) else raw.decode("utf-8", "replace")):
        raise Bad("비밀값으로 보이는 문자열이 있어 폐기")
    if PRIVATE.search(json.dumps({k: v for k, v in r.items() if k != "news"}, ensure_ascii=False)) or any(PRIVATE.search(f"{y.get('title')} {y.get('source')} {y.get('note')}") for y in r.get("news") or [] if isinstance(y, dict)):
        raise Bad("개인정보로 보이는 문자열(이메일·전화·카드번호 등)이 있어 폐기")
    if not isinstance(r.get("id"), str) or not ID.match(r["id"]):
        raise Bad("판단 번호 형식이 틀림")
    if seen(r["id"]):
        raise Bad("이미 받은 판단 번호(중복)")
    if r.get("strategy_version") != STRATEGY:
        raise Bad("전략 버전이 맞지 않음")
    o = {"schema": VERSION, "id": r["id"], "strategy_version": STRATEGY, "prompt_version": text(r.get("prompt_version"), 20, "지시문 버전")}
    t, x = num(r.get("created"), 1.7e9, 4e9, "작성 시각"), num(r.get("expires"), 1.7e9, 4e9, "만료 시각")
    s = num(r.get("started"), 1.7e9, 4e9, "시작 시각")
    c = num(r.get("cycle"), 1.7e9, 4e9, "판단 구간")
    ev = r.get("trigger") == "event"      # 급변 때의 추가 분석은 같은 4시간 구간에 하나 더 허용(구간 번호 +1초)
    if c != int(c) or c % BAR != ev or not c <= t < c + BAR:
        raise Bad("작성 시각이 판단 구간과 맞지 않음")
    if t > now + 120:
        raise Bad("작성 시각이 미래")
    if not 0 < x - t <= MAX_LIFE or not 0 <= t - s <= 7200:
        raise Bad("유효 시간이 규칙(90분)과 맞지 않음")
    if now > x:
        raise Bad(f"만료된 판단({(now - x) / 60:.0f}분 지남)")
    if done(int(c)):
        raise Bad("이 4시간 구간은 이미 판단함(중복)")
    o.update(created=t, expires=x, started=s, cycle=int(c), brief_ts=num(r.get("brief_ts"), t - 7200, t + 120, "근거 자료 시각(2시간 이내)"), price=num(r.get("price"), 1e6, 1e10, "분석 당시 가격"))
    if price and abs(price / o["price"] - 1) > MAX_DRIFT:
        raise Bad(f"분석 뒤 가격이 {price / o['price'] - 1:+.1%} 움직여 판단이 낡음")
    o["trigger"] = r.get("trigger")
    if o["trigger"] not in ("scheduled", "manual", "event"):
        raise Bad("실행 방식이 없음")
    if not ev and not 600 <= s - c <= 3000:      # 예약은 봉 마감 12분 뒤에 시작한다. 그 시간대(10~50분)가 아니면 스스로 예약이라 적었어도 직접 실행으로 기록
        o["trigger"] = "manual"
    d = r.get("decision")
    if not isinstance(d, dict) or d.get("action") not in ("BUY", "SELL", "HOLD"):
        raise Bad("판단은 BUY, SELL, HOLD 중 하나여야 함")
    o["decision"] = {"action": d["action"], "confidence": num(d.get("confidence"), 0, 1, "확신도"), "summary": text(d.get("summary"), 600, "판단 요약", 20),
                     "size_pct": num(d.get("size_pct"), 5, 95, "매수 비중") if d["action"] == "BUY" else 0, "stop_pct": num(d.get("stop_pct"), 2, 10, "손절 폭") if d["action"] == "BUY" else 0}
    for k, n in TEXT.items():
        o[k] = text(r.get(k), n, k, 10)
    for k, (a, b) in LIST.items():
        v = r.get(k)
        if not isinstance(v, list) or not a <= len(v) <= b:
            raise Bad(f"{k} 항목 수가 {a}~{b}개가 아님")
        o[k] = [text(y, 400, k) for y in v]
    P = r.get("predictions")
    if not isinstance(P, list) or {p.get("hours") for p in P if isinstance(p, dict)} != {24, 72} or len(P) != 2:
        raise Bad("24시간·72시간 예측이 필요함")
    o["predictions"] = [{"hours": p["hours"], "p_up": num(p.get("p_up"), .02, .98, "상승 확률")} for p in P]
    o["news"] = []
    if not isinstance(r.get("news"), list) or len(r["news"]) > 12:
        raise Bad("뉴스 목록 형식이 틀림")
    for y in r["news"]:
        u = urlparse(str(y.get("url", "")))
        if u.scheme != "https" or not u.hostname or len(y["url"]) > 500 or re.search(r"[\s<>\"']", y["url"]):
            raise Bad("뉴스 주소가 올바른 https 주소가 아님")
        p = y.get("published")
        if p is not None and num(p, 1e9, 4e9, "뉴스 시각") > t + 3600:
            raise Bad("뉴스 시각이 미래")
        o["news"].append({"title": text(y.get("title"), 200, "뉴스 제목"), "source": text(y.get("source"), 60, "뉴스 출처"), "url": y["url"], "published": p, "note": text(y.get("note", "-"), 300, "뉴스 메모"),
                          **({"topic": text(y["topic"], 60, "뉴스 주제"), "key": y.get("key") is True, "read": y.get("read") if isinstance(y.get("read"), bool) else None} if y.get("topic") else {})})
    fresh = {urlparse(y["url"]).hostname for y in o["news"] if y["published"] and t - y["published"] < 3 * 86400}
    if o["decision"]["action"] == "BUY" and len(fresh) < 2:
        raise Bad("매수에는 3일 안에 발행된 서로 다른 출처가 2곳 이상 필요함")
    o["reviews"] = []
    for y in (r.get("reviews") or [])[:6]:
        if y.get("tag") not in TAGS:
            raise Bad("복기 분류가 등록된 이름이 아님")
        o["reviews"].append({"ref": text(y.get("ref"), 60, "복기 대상"), "tag": y["tag"], "lesson": text(y.get("lesson"), 400, "교훈", 10)})
    o["hypotheses"], o["dropped"] = [], []
    for y in (r.get("hypotheses") or [])[:1]:
        try:
            o["hypotheses"].append(hypothesis(y))
        except (Bad, AttributeError, TypeError) as e:
            o["dropped"].append(str(e)[:200])      # 제안이 틀려도 판단 자체는 살린다
    u = r.get("usage") if isinstance(r.get("usage"), dict) else {}
    I = lambda k: int(num(u.get(k, 0) or 0, 0, 1e9, "사용량"))
    o["usage"] = {**{k: I(k) for k in ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read", "searches", "fetches", "turns")}, "models": [text(m, 60, "모델 이름") for m in (u.get("models") or [])[:5]], "peak": I("peak"), "by": {text(m, 60, "모델 이름"): {k: int(num((v or {}).get(k, 0) or 0, 0, 1e9, "사용량")) for k in ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")} for m, v in list((u.get("by") or {}).items())[:5]}}
    o["mode"] = r.get("mode") if r.get("mode") in ("full", "light") else "full"
    z = r.get("state")
    if isinstance(z, dict):
        o["state"] = {"rsi14": num(z.get("rsi14"), 0, 100, "RSI"), "ann_vol": num(z.get("ann_vol"), 0, 20, "변동성"), "regime": text(z.get("regime"), 20, "국면")}
    return o


# 2026-12-30 확인한 API 공개 가격(100만 토큰당 달러: 입력, 출력, 5분 캐시, 1시간 캐시, 캐시 읽기). 구독에는 청구되지 않는 '환산값' 계산용.
PRICE = {"claude-opus-5-6": (4, 20, 5, 8, .2), "claude-opus-5-5": (4, 20, 5, 8, .2), "claude-sonnet-5-6": (2, 10, 2.5, 4, .1), "claude-sonnet-5-5": (2, 10, 2.5, 4, .1), "claude-haiku-5-5": (.5, 2.5, .625, 1, .05), "claude-fable-5-2": (8, 40, 10, 16, .2)}


def cost(u):
    """같은 양을 API로 썼다면 들었을 달러. 여러 모델이 섞이면 가장 비싼 단가로 계산한 상한. 모르는 모델이면 None(0으로 꾸미지 않는다)."""
    one = lambda x, p: (x["input"] * p[0] + x["output"] * p[1] + x["cache_write_5m"] * p[2] + x["cache_write_1h"] * p[3] + x["cache_read"] * p[4]) / 1e6
    if u.get("by"):      # 모델별로 나눠 잰 기록은 정확히 계산
        P = {m: next((v for k, v in PRICE.items() if m.startswith(k)), None) for m in u["by"]}
        return None if None in P.values() else sum(one(x, P[m]) for m, x in u["by"].items()) + u["searches"] * .01
    p = [PRICE[k] for m in u["models"] for k in PRICE if m.startswith(k)]
    if len(p) != len(u["models"]) or not p or not u["output"]:
        return None
    p = max(p)
    return one(u, p) + u["searches"] * .01
