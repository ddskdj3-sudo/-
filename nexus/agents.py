"""9개 분석 에이전트. 전부 규칙·통계·공개 자료 수집으로 동작하며 언어 모델(LLM)을 호출하지 않는다.
보고서 view: +1 긍정 / 0 중립 / -1 부정 / None 판단 불가. 근거 없는 신뢰도 수치는 만들지 않는다."""
import re, time
from . import tech
from .sources import FEEDS, SourceError, parse_feed

H = 3600
INFO = {  # id: (번호, 이름, 역할, 방식 분류, 방법, 주기초, 주기 설명)
    "ceo": ("01", "CEO", "보고 종합과 최종 모의 결정", "파이썬 알고리즘", "고정된 투표 가중치로 합산", 4 * H, "4시간봉이 완성될 때마다"),
    "macro": ("02", "경제 분석가", "금리, 물가, 고용, 달러, 증시", "공개 자료 수집 + 통계", "20거래일 변화를 기준선과 비교", 4 * H, "4시간마다"),
    "news": ("03", "뉴스 분석가", "국제 금융과 규제 뉴스", "공개 자료 수집 + 키워드 규칙", "RSS 수집, 중복 제거, 키워드 분류", 1800, "30분마다"),
    "tech": ("04", "기술 분석가", "차트 지표와 추세", "수학 계산", "4시간봉과 일봉 지표 5개 점검", 4 * H, "4시간봉이 완성될 때마다"),
    "whale": ("05", "고래 분석가", "대량 이동과 거래소 유출입", "공개 자료 수집 + 통계", "7일 거래소 순유입 비율 계산", 2 * H, "2시간마다"),
    "senti": ("06", "심리 분석가", "공포와 탐욕, 과열 감지", "공개 자료 수집 + 규칙", "공포·탐욕 지수의 극단 구간 판정", 4 * H, "4시간마다"),
    "risk": ("07", "위험 관리자", "위험 한도 감시와 매수 거부권", "파이썬 알고리즘", "변동성, 낙폭, 호가, 자료 최신성 한도 검사", 900, "엔진이 실행될 때마다"),
    "perf": ("08", "성과 분석가", "거래 결과와 비용 분석", "통계 분석", "거래 원장 집계", 24 * H, "거래가 끝날 때와 하루 1회"),
    "lab": ("09", "전략 연구원", "대안 전략 백테스트", "통계 분석", "과거 봉으로 후보 전략 재계산", 24 * H, "하루 1회"),
}
ORDER = list(INFO)
VIEW = {1: "긍정", 0: "중립", -1: "부정", None: "판단 불가"}
won = lambda x: f"{x:,.0f}원"


def rep(aid, now, summary, view=None, evidence=(), sources=(), limits=(), status="ok"):
    n = INFO[aid]
    return {"id": aid, "no": n[0], "name": n[1], "role": n[2], "kind": n[3], "method": n[4], "every": n[6], "status": status, "ts": now, "next": now + (600 if status == "error" else n[5]),
            "view": view, "view_label": VIEW[view], "summary": summary, "evidence": [list(e) for e in evidence], "sources": list(sources), "limits": list(limits)}


# ── 02 경제 ────────────────────────────────────────
MON = {m: i + 1 for i, m in enumerate("January February March April May June July August September October November December".split())}


def next_fomc(htmltext, now):
    y0 = time.gmtime(now).tm_year
    best = None
    for y in (y0, y0 + 1):
        i = htmltext.find(f"{y} FOMC Meetings")
        if i < 0:
            continue
        t = re.sub(r"\s+", " ", re.sub("<[^>]+>", " ", htmltext[i:i + 12000]))
        t = re.split(r"\d{4} FOMC Meetings|Note:", t[18:])[0]   # 아래 주석의 다음 해 일정과 섞이지 않게 자른다
        for m, d in re.findall(r"(" + "|".join(MON) + r")\s+(?:\d{1,2}\s?[^\w\s]\s?)?(\d{1,2})\b", t):
            s = f"{y}-{MON[m]:02d}-{int(d):02d}"
            if s >= time.strftime("%Y-%m-%d", time.gmtime(now)) and (best is None or s < best):
                best = s
    return best


def macro(web, now):
    ev, votes, fail, lim = [], [], 0, ["통계는 발표 기관 일정에 따라 하루에서 몇 주 늦습니다.", "미국 노동통계국 발표 속보는 자동 접속이 막혀 있어 FRED 공개 통계로 대신합니다."]
    def add(sid, days, fn):
        nonlocal fail
        try:
            fn(web.fred(sid, days))
        except (SourceError, IndexError, StopIteration):
            fail += 1
    def chg(name, up, dn, sign, unit):
        def f(x):
            a, b = x[-1], x[-21]
            v = a[1] - b[1] if unit == "%p" else a[1] / b[1] - 1
            s = f"{v:+.2f}%p" if unit == "%p" else f"{v:+.1%}"
            k = sign if v > up else -sign if v < dn else 0
            votes.append(k)
            ev.append((name, f"{a[1]:,.2f}", f"20거래일 변화 {s}, {VIEW[k]} · {a[0]}"))
        return f
    add("DTWEXBGS", 60, chg("달러 지수(광의)", .01, -.01, -1, "%"))
    add("DGS10", 60, chg("미국 10년 국채 금리", .15, -.15, -1, "%p"))
    add("SP500", 60, chg("S&P 500", .02, -.02, 1, "%"))
    add("NASDAQCOM", 60, lambda x: ev.append(("나스닥", f"{x[-1][1]:,.0f}", f"20거래일 변화 {x[-1][1] / x[-21][1] - 1:+.1%} · {x[-1][0]}")))
    def vix(x):
        k = -1 if x[-1][1] > 25 else 0
        votes.append(k); ev.append(("변동성 지수 VIX", f"{x[-1][1]:.1f}", f"25 초과면 부정, {VIEW[k]} · {x[-1][0]}"))
    add("VIXCLS", 60, vix)
    def dff(x):
        old = x[0][1]
        ev.append(("미국 기준금리(실효)", f"{x[-1][1]:.2f}%", f"{x[0][0]} 이후 {x[-1][1] - old:+.2f}%p · {x[-1][0]}"))
    add("DFF", 100, dff)
    def cpi(x):
        d = dict(x); k, v = x[-1]
        py = f"{int(k[:4]) - 1}{k[4:]}"
        ev.append(("미국 소비자물가", f"전년 대비 {v / d[py] - 1:+.1%}" if py in d else f"{v:.1f}", f"{k[:7]} 발표분"))
    add("CPIAUCSL", 500, cpi)
    add("UNRATE", 200, lambda x: ev.append(("미국 실업률", f"{x[-1][1]:.1f}%", f"직전 {x[-2][1]:.1f}% · {x[-1][0][:7]}")))
    add("PAYEMS", 200, lambda x: ev.append(("미국 비농업 고용", f"{(x[-1][1] - x[-2][1]) / 10:+,.1f}만 명", f"전월 대비 · {x[-1][0][:7]}")))
    try:
        d = next_fomc(web.get("미국 연준 회의 일정", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm").decode("utf8", "replace"), now)
        if d:
            ev.append(("다음 연준 금리 회의", d, "마지막 날 기준(미국 날짜)"))
    except SourceError:
        fail += 1
    if len(votes) < 3:
        return rep("macro", now, "경제 자료를 충분히 받지 못해 판단하지 않습니다.", None, ev, ["FRED"], lim, "error")
    s = sum(votes); v = 1 if s >= 2 else -1 if s <= -2 else 0
    txt = {1: "달러, 금리, 증시 흐름이 위험자산에 우호적입니다.", -1: "달러, 금리, 증시 흐름이 위험자산에 부담입니다.", 0: "경제 지표가 한 방향으로 모이지 않습니다."}[v]
    return rep("macro", now, f"{txt} 점검 합계 {s:+d} (±2 이상이면 방향 판단).", v, ev, ["세인트루이스 연방준비은행 FRED", "미국 연방준비제도"], lim, "partial" if fail else "ok")


# ── 03 뉴스 ────────────────────────────────────────
CATS = [("거래소 사고", r"hack|exploit|breach|stolen|outage|withdrawals? (halt|paus|suspend)|해킹|탈취|유출 사고|입출금 중단|거래소 장애"),
        ("ETF", r"\betfs?\b|현물 ?etf"), ("규제", r"\bsec\b|cftc|regulat|lawsuit|\bban(s|ned)?\b|legislation|stablecoin (bill|act|law)|crypto (bill|act|law)|규제|금융위|금감원|가상자산법|디지털자산법|제재"),
        ("금리·연준", r"\bfed\b|federal reserve|fomc|interest rates?|rate (cut|hike)|powell|연준|기준금리|금리 ?(인하|인상|동결)|한국은행"),
        ("물가·고용", r"inflation|\bcpi\b|jobs report|payrolls?|unemployment|물가|고용지표|실업률"),
        ("지정학", r"\bwar\b|missile|airstrike|invasion|sanctions?|tariffs?|ceasefire|전쟁|미사일|공습|관세|휴전"),
        ("기관 수요", r"microstrategy|\bstrategy\b.*bitcoin|blackrock|treasury (company|firm)|institutional|bitcoin reserve|블랙록|기관 ?(투자|매수)|비축"),
        ("비트코인", r"bitcoin|\bbtc\b|crypto|비트코인|가상화폐|가상자산|암호화폐|코인")]
POS = r"surge|rall(y|ies)|soar|jump|gain|record high|all-time high|inflows?|approv|adopt|rebound|recover|rate cut|ceasefire|bullish|급등|상승|반등|사상 최고|순유입|승인|금리 ?인하|호재|강세|회복"
NEG = r"plunge|crash|slump|tumble|drop|fall(s|ing)?|sell-?off|outflows?|hack|exploit|stolen|lawsuit|\bban(s|ned)?\b|liquidat|bearish|fear|rate hike|recession|급락|하락|폭락|순유출|해킹|탈취|금리 ?인상|악재|약세|청산|침체|추락"
STOP = set("the a an of to in on for and as at by with from is are its after over amid says will 등 및 속 더 것 위해 대한".split())


CRY = r"bitcoin|\bbtc\b|crypto|ethereum|\beth\b|\bxrp\b|stablecoin|coinbase|binance|\bdefi\b|token|비트코인|이더리움|가상화폐|가상자산|암호화폐|디지털자산|코인|바이낸스|업비트|빗썸|두나무"
ENT = [("coinbase", "코인베이스"), ("binance", "바이낸스"), ("upbit", "업비트"), ("bithumb", "빗썸"), ("bybit", "바이비트"), ("okx", "okx"), ("kraken", "크라켄"), ("lido", "리도")]
NEWS_RULE = 2   # 분류 규칙이 바뀌면 뉴스 목록을 새로 모은다


def classify(title):
    t = title.lower()
    cats = [n for n, p in CATS if re.search(p, t)]
    if not re.search(CRY, t):   # 가상자산과 무관한 해킹·금융 규제 기사는 제외
        cats = [c for c in cats if c not in ("거래소 사고", "규제")]
    p, n = len(re.findall(POS, t)), len(re.findall(NEG, t))
    return cats, (p > n) - (p < n)


def toks(t):
    return {w for w in re.findall(r"[a-z0-9가-힣$%.]+", t.lower()) if len(w) > 1 and w not in STOP}


def same(a, b):
    return len(a & b) >= 3 and len(a & b) / len(a | b) >= 0.45


def news(web, now, db):
    import hashlib
    ok, bad, new = [], [], 0
    if db.get("news_rule") != NEWS_RULE:
        db.db.execute("DELETE FROM news"); db.set("news_rule", NEWS_RULE)
    ent = lambda t: {a for a, b in ENT if a in t.lower() or b in t.lower()}
    inc = [(r["id"], ent(r["title"]), r["source"]) for r in db.q("SELECT * FROM news WHERE ts>? AND cats LIKE '%거래소 사고%'", now - 3 * 86400)]
    old = [(r["id"], toks(r["title"]), r["source"]) for r in db.q("SELECT id,title,source FROM news WHERE ts>?", now - 3 * 86400)]
    for name, url, typ, official in FEEDS:
        try:
            items = parse_feed(web.get(name, url)); ok.append(name)
        except SourceError:
            bad.append(name); continue
        for ts, title, link in items[:40]:
            if not now - 48 * H <= ts <= now + 600:
                continue
            cats, tone = classify(title)
            if not cats and typ == "crypto":
                cats = ["비트코인"] if re.search(CRY, title.lower()) else ["업계 일반"]
            if not cats:
                continue
            i = hashlib.sha256(link.encode()).hexdigest()[:16]
            if any(o[0] == i for o in old):
                continue
            tk = toks(title)
            dup = next((o for o in old if same(o[1], tk)), None)
            if not dup and "거래소 사고" in cats:   # 같은 거래소의 사고는 제목이 달라도 같은 소식으로 묶는다
                dup = next((o for o in inc if o[1] & ent(title) and o[2] != name), None)
            if dup:   # 같은 소식: 새로 넣지 않고 보도 매체만 추가
                if dup[2] != name:
                    r = db.one("SELECT also FROM news WHERE id=?", dup[0]) or ""
                    if name not in r.split("|"):
                        db.db.execute("UPDATE news SET also=? WHERE id=?", ("|".join(x for x in r.split("|") + [name] if x), dup[0]))
                continue
            db.db.execute("INSERT OR IGNORE INTO news VALUES(?,?,?,?,?,?,?,?,?)", (i, ts, name, title, link, "|".join(cats), tone, "", official))
            old.append((i, tk, name)); new += 1
            if "거래소 사고" in cats:
                inc.append((i, ent(title), name))
    if not ok:
        return rep("news", now, "모든 뉴스 출처에 접속하지 못했습니다.", None, [], [f[0] for f in FEEDS], [], "error")
    R = db.q("SELECT * FROM news WHERE ts>? ORDER BY ts DESC", now - 24 * H)
    rel = [r for r in R if set(r["cats"].split("|")) & {"비트코인", "ETF", "규제", "거래소 사고", "기관 수요"}]
    p, n = sum(r["tone"] > 0 for r in rel), sum(r["tone"] < 0 for r in rel)
    v = None if p + n < 8 else 1 if (p - n) / (p + n) >= .3 else -1 if (p - n) / (p + n) <= -.3 else 0
    from collections import Counter
    c = Counter(x for r in R for x in r["cats"].split("|"))
    ev = [("24시간 관련 기사", f"{len(R)}건", f"중복 제거 후"), ("제목 어조", f"긍정 {p}, 부정 {n}", "비트코인 관련 기사 제목의 키워드 집계"),
          ("많이 나온 주제", ", ".join(f"{k} {m}" for k, m in c.most_common(4)) or "없음", "")]
    ev += [("여러 매체 보도" if r["also"] else "공식 발표", r["title"], r["source"] + (", " + r["also"].replace("|", ", ") if r["also"] else "")) for r in important(R)[:3]]
    s = "긍정과 부정 표현이 있는 기사가 8건 미만이라 어조를 판단하지 않습니다." if v is None else {1: "긍정적인 제목이 뚜렷하게 많습니다.", -1: "부정적인 제목이 뚜렷하게 많습니다.", 0: "긍정과 부정 제목이 비슷합니다."}[v]
    return rep("news", now, s, v, ev, ok, ["제목만 분석하므로 본문의 맥락과 반어를 이해하지 못합니다.", "기사의 사실 여부를 직접 검증하지 않습니다.", "한국어와 영어 기사가 같은 소식인지는 거래소 사고만 구분합니다."] + ([f"접속 실패: {', '.join(bad)}"] if bad else []), "partial" if bad else "ok")


def important(rows):
    """둘 이상의 매체가 보도했거나 공식 기관이 발표한, 영향이 큰 주제만."""
    big = {"거래소 사고", "ETF", "규제", "금리·연준"}
    return [r for r in rows if set(r["cats"].split("|")) & big and (r["also"] or (r["official"] and set(r["cats"].split("|")) & {"금리·연준", "비트코인", "ETF"}))]


# ── 04 기술 ────────────────────────────────────────
def technical(F, now):
    i = len(F) - 1
    ck, v, c = tech.checks(F, i), tech.vote(F, i), F.c[i]
    m, sd = F.get("sma", 20)[i], F.get("std", 20)[i]
    hh, ll = F.get("hh", 30)[i], F.get("ll", 30)[i]
    ev = [(a, "충족" if ok else "미충족", t) for a, ok, t in ck]
    ev += [("볼린저 밴드", f"{(c - m + 2 * sd) / (4 * sd):.0%} 위치", f"하단 {won(m - 2 * sd)}, 상단 {won(m + 2 * sd)}"), ("저항과 지지", f"{won(hh)} / {won(ll)}", "직전 30개 4시간봉의 고점과 저점"),
           ("거래량", f"{F.v[i] / F.get('volma', 30)[i]:.2f}배", "30봉 평균 대비"), ("변동성", f"{F.get('vol', 60)[i]:.0%}", "최근 10일, 연환산")]
    _, dc, _, dr = tech.daily(F)
    ev.append(("일봉 RSI", f"{dr[-1]:.1f}", "14일"))
    if len(dc) > 70:
        ev.append(("주간 흐름", f"{dc[-1] / dc[-8] - 1:+.1%}", f"최근 7일. 10주 전보다 {dc[-1] / dc[-71] - 1:+.1%}"))
    n = sum(x[1] for x in ck)
    return rep("tech", now, f"핵심 점검 5개 중 {n}개를 충족했습니다. 4개 이상이면 긍정, 1개 이하면 부정입니다.", v, ev, ["업비트 KRW-BTC 4시간봉"], ["가격과 거래량만 사용하므로 갑작스러운 뉴스는 반영하지 못합니다."])


# ── 05 고래 ────────────────────────────────────────
def whale(web, now):
    ev, fail, v, src = [], 0, None, []
    try:
        d = web.json("Coin Metrics 커뮤니티", "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=FlowInExNtv,FlowOutExNtv&frequency=1d&page_size=30&paging_from=end")["data"]
        d = [(x["time"][:10], float(x["FlowInExNtv"]), float(x["FlowOutExNtv"])) for x in d if x.get("FlowInExNtv") and x.get("FlowOutExNtv")]
        w = d[-7:]
        if len(w) == 7 and now - time.mktime(time.strptime(w[-1][0], "%Y-%m-%d")) < 4 * 86400:
            i, o = sum(x[1] for x in w), sum(x[2] for x in w)
            r = (i - o) / i
            v = 1 if r <= -.05 else -1 if r >= .05 else 0
            ev += [("7일 거래소 순유입", f"{i - o:+,.0f} BTC", f"유입 {i:,.0f}, 유출 {o:,.0f}. 비율 {r:+.1%} (±5% 기준)"), ("최근 하루 순유입", f"{w[-1][1] - w[-1][2]:+,.0f} BTC", f"{w[-1][0]} UTC 잠정치")]
        src.append("Coin Metrics 커뮤니티 데이터(CC BY-NC 4.0)")
    except (SourceError, KeyError, ValueError, IndexError):
        fail += 1
    try:
        b = web.json("mempool.space", "https://mempool.space/api/v1/blocks")
        top = max(b, key=lambda x: x["extras"]["totalOutputAmt"])
        ev.append(("최근 블록 이동량", f"블록당 평균 {sum(x['extras']['totalOutputAmt'] for x in b) / len(b) / 1e8:,.0f} BTC", f"최근 {len(b)}개. 최대 블록 {top['height']:,}에 {top['extras']['totalOutputAmt'] / 1e8:,.0f} BTC(잔돈 포함)"))
        m = web.json("mempool.space", "https://mempool.space/api/mempool")
        ev.append(("승인 대기 거래", f"{m['count']:,}건", f"용량 {m['vsize'] / 1e6:,.0f} MvB"))
        src.append("mempool.space")
    except (SourceError, KeyError, ValueError, TypeError):
        fail += 1
    try:
        t = web.json("Blockchain.com", "https://blockchain.info/unconfirmed-transactions?format=json")["txs"]
        x = sorted((sum(o["value"] for o in a["out"]) / 1e8 for a in t), reverse=True)
        big = [q for q in x if q >= 100]
        ev.append(("대량 거래 표본", f"100 BTC 이상 {len(big)}건", f"방금 전파된 {len(x)}건 표본. 최대 {x[0]:,.1f} BTC"))
        src.append("Blockchain.com")
    except (SourceError, KeyError, ValueError, TypeError, IndexError):
        fail += 1
    if not ev:
        return rep("whale", now, "블록체인 자료를 받지 못했습니다.", None, [], [], [], "error")
    s = "거래소 유출입 자료가 없어 방향을 판단하지 않습니다." if v is None else {1: "거래소에서 빠져나간 비트코인이 더 많습니다. 보통 매도 물량 감소로 해석합니다.", -1: "거래소로 들어온 비트코인이 더 많습니다. 보통 매도 물량 증가로 해석합니다.", 0: "거래소 유입과 유출이 비슷합니다."}[v]
    return rep("whale", now, s, v, ev, src, ["유출입은 하루 1회, 하루 이상 늦게 나오는 잠정치입니다.", "거래소 내부 이동이 섞일 수 있고 주소의 실제 주인은 알 수 없습니다."], "partial" if fail else "ok")


# ── 06 심리 ────────────────────────────────────────
FG = [(25, "극단적 공포"), (45, "공포"), (55, "중립"), (75, "탐욕"), (101, "극단적 탐욕")]
fg_name = lambda x: next(n for m, n in FG if x < m or (m == 25 and x <= 25))


def senti(web, now, newsrep):
    try:
        d = [int(x["value"]) for x in web.json("Alternative.me", "https://api.alternative.me/fng/?limit=31")["data"]]
    except (SourceError, KeyError, ValueError):
        return rep("senti", now, "공포·탐욕 지수를 받지 못했습니다.", None, [], ["Alternative.me"], [], "error")
    x = d[0]; v = 1 if x <= 20 else -1 if x >= 80 else 0
    ev = [("공포·탐욕 지수", f"{x} ({fg_name(x)})", f"어제 {d[1]}, 7일 평균 {sum(d[:7]) / 7:.0f}, 30일 평균 {sum(d[:30]) / len(d[:30]):.0f}")]
    if newsrep:
        ev.append(("뉴스 어조", newsrep["view_label"], next((e[1] for e in newsrep["evidence"] if e[0] == "제목 어조"), "")))
    s = {1: "공포가 극단적입니다. 규칙상 역발상 긍정(+1)으로 봅니다.", -1: "낙관이 지나칩니다. 규칙상 과열 경고(-1)로 봅니다.", 0: "심리가 극단 구간(20 이하, 80 이상)은 아닙니다."}[v]
    return rep("senti", now, s, v, ev, ["Alternative.me 공포·탐욕 지수"], ["역발상 해석은 이 프로젝트에서 수익성이 검증되지 않은 가정입니다.", "지수는 하루 1회 갱신됩니다."])


# ── 07 위험 / 08 성과 / 09 연구 ─────────────────────────
def risk(now, F, Q, bench, multi, verdict):
    ok, why = verdict
    ev = []
    for n, m in (("기존 전략 계좌", bench), ("멀티 에이전트 계좌", multi)):
        if m:
            ev.append((n, f"비트코인 비중 {(m['value'] - m['cash']) / m['value']:.0%}", f"최대 낙폭 {m['mdd']:.2%}"))
    i = len(F) - 1
    ev += [("최근 2일 변동성", f"{F.get('vol', 12)[i]:.0%}", "연환산"), ("호가 차이", f"{Q['ask'] / Q['bid'] - 1:.3%}", "한도 0.300%")]
    return rep("risk", now, ("신규 매수를 허용합니다. " if ok else "신규 매수를 거부합니다. ") + why + ".", 0 if ok else -1, ev, ["업비트 시세", "자체 거래 원장"],
               ["거부권은 멀티 에이전트 계좌에만 적용합니다. 기존 전략은 비교 기준이라 규칙을 바꾸지 않습니다.", "비상 손절(-8%)은 엔진이 실행되는 순간에만 확인합니다."])


def perf(now, ms):
    ev, t = [], []
    for n, m, sl in ms:
        ev += [(n, f"{m['ret']:+.2%}", f"단순보유 {m['hold_ret']:+.2%}, 거래 {m['n_trades']}회, 수수료 {won(m['fees'])}")]
        if sl:
            ev.append((n + " 체결 비용", f"편도 평균 {sl[0]:.3%}", f"{sl[1]}회 체결. 백테스트 가정 0.060%"))
        if m["closed"]:
            ev.append((n + " 완료 거래", f"{m['wins']}승 {m['closed'] - m['wins']}패", f"실현 손익 {m['realized']:+,.0f}원"))
        if m["closed"] < 20:
            t.append(f"{n} 완료 거래 {m['closed']}건")
    return rep("perf", now, ("표본이 부족해 실력과 운을 구분할 수 없습니다(" + ", ".join(t) + ")." if t else "완료 거래가 20건을 넘어 통계를 참고할 수 있습니다."), None, ev, ["자체 거래 원장"], ["30일 실험의 결과로 장기 성과를 예측할 수 없습니다."])


def lab(now, F):
    """기존 전략과 후보를 최근 구간에서 다시 계산. 어떤 전략도 자동으로 바꾸지 않는다."""
    import json, os, sys
    from trader import config as C
    sys.path.insert(0, os.path.join(C.ROOT, "research"))
    import backtest as B
    from . import multi
    with open(os.path.join(C.ROOT, "strategies", "m1.json"), encoding="utf-8") as f:
        mp = json.load(f)["params"]
    with open(os.path.join(C.ROOT, "research", "results", "run_001.json"), encoding="utf-8") as f:
        r0 = json.load(f)
    nm = {"breakout": "저항선 돌파 (기존 v1)", "trend": "이동평균 추세", "reversion": "과매도 반등", "momentum": "시계열 모멘텀"}
    cand = [(nm[c["params"]["family"]], c["params"], None) for c in r0["champions"]]
    cand.append(("멀티 에이전트 (기술 투표만)", mp, lambda F, i, pos, p: multi.rule(F, i, pos, mp, {"tech": tech.vote(F, i)}, True, "")))
    rows, n, orig = [], len(F), B.S.decide
    for name, p, fn in cand:
        try:
            if fn:
                B.S.decide = fn
            row = {"name": name}
            for k, d in (("d90", 90), ("d180", 180), ("d365", 365)):
                m = B.run(F, p, n - d * 6, n); row[k] = [round(m["ret"], 4), round(m["mdd"], 4), m["trades"]]
            row["cost3"] = round(B.run(F, p, n - 365 * 6, n, fee=B.FEE * 3, slip=B.SLIP * 3)["ret"], 4)
        finally:
            B.S.decide = orig
        rows.append(row)
    h = {k: round(B.hold(F, n - d * 6, n)["ret"], 4) for k, d in (("d90", 90), ("d180", 180), ("d365", 365))}
    v1 = next(r for r in rows if "v1" in r["name"])
    ev = [(r["name"], f"180일 {r['d180'][0]:+.1%}", f"최대 낙폭 {r['d180'][1]:.1%}, 거래 {r['d180'][2]}회") for r in rows] + [("단순보유", f"180일 {h['d180']:+.1%}", "")]
    out = rep("lab", now, f"후보 {len(rows)}개를 최신 자료로 다시 계산했습니다. 기존 전략의 비용이 3배라면 1년 수익은 {v1['cost3']:+.1%}입니다. 자동으로 적용한 변경은 없습니다.", None, ev, ["업비트 KRW-BTC 4시간봉 과거 자료"],
              ["최근 성과가 좋은 후보로 바꾸면 과최적화 위험이 커서 비교만 합니다."])
    out["table"] = {"rows": rows, "hold": h, "to": F.t[-1]}
    return out


def ceo(now, act, why, reports, votes, w):
    pro = [f"{reports[k]['name']}: {reports[k]['summary']}" for k in w if votes.get(k) == 1 and k in reports]
    con = [f"{reports[k]['name']}: {reports[k]['summary']}" for k in w if votes.get(k) == -1 and k in reports]
    none = [k for k in w if votes.get(k) is None]
    from .multi import LABEL, tally
    t = tally(votes, w)
    act_ko = {"BUY": "매수", "SELL": "매도", "HOLD": "보유 유지", "WAIT": "현금 대기"}[act]
    un = [x for x in why if not x[1]] if act == "WAIT" else [x for x in why if x[1]]
    s = f"최종 결정은 {act_ko}입니다. 투표 합계 {t:+d}점. " + ("충족하지 못한 조건: " + ", ".join(x[0] for x in un) + "." if act == "WAIT" and un else "근거: " + ", ".join(x[0] for x in un) + "." if un else "매도 조건이 없습니다.")
    ev = [(LABEL[k], "자료 없음" if votes.get(k) is None else f"{votes[k] * w[k]:+d}점", f"가중치 {w[k]}") for k in w]
    r = rep("ceo", now, s, 1 if act == "BUY" else -1 if act == "SELL" else 0, ev, ["에이전트 보고서 5개", "위험 관리자 심사"], ["언어 모델이 아니라 미리 정한 점수 규칙입니다."] + ([f"자료 없음: {', '.join(LABEL[k] for k in none)}"] if none else []))
    r.update(pro=pro, con=con, total=t)
    return r
