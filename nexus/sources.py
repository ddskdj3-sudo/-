"""무료 공개 데이터 수집. 키가 필요한 곳은 없다. 출처별 성공·실패와 요청 수를 기록한다."""
import csv, html, io, json, os, re, time, urllib.error, urllib.request
import xml.etree.ElementTree as ET
from calendar import timegm
from email.utils import parsedate_to_datetime

UA = "nexus-paper-trader/2.0 (github.com/ddskdj3-sudo)"
FEEDS = [  # 이름, 주소, 성격(crypto=전부 관련 / general=키워드가 맞을 때만), 공식 기관 여부
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", "crypto", 0), ("Cointelegraph", "https://cointelegraph.com/rss", "crypto", 0),
    ("Decrypt", "https://decrypt.co/feed", "crypto", 0), ("The Block", "https://www.theblock.co/rss.xml", "crypto", 0),
    ("블록미디어", "https://www.blockmedia.co.kr/feed", "crypto", 0), ("연합뉴스 경제", "https://www.yna.co.kr/rss/economy.xml", "general", 0),
    ("연합뉴스 국제", "https://www.yna.co.kr/rss/international.xml", "general", 0), ("한국경제", "https://www.hankyung.com/feed/finance", "general", 0),
    ("BBC 경제", "https://feeds.bbci.co.uk/news/business/rss.xml", "general", 0), ("BBC 국제", "https://feeds.bbci.co.uk/news/world/rss.xml", "general", 0),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664", "general", 0),
    ("미국 연준", "https://www.federalreserve.gov/feeds/press_all.xml", "general", 1), ("미국 SEC", "https://www.sec.gov/news/pressreleases.rss", "general", 1)]


class SourceError(Exception):
    pass


class Web:
    def __init__(self, db, now=time.time):
        self.db, self.now, self.dead = db, now, set()   # dead: 이번 실행에서 응답하지 않은 서버(남은 요청을 건너뛴다)

    def get(self, name, url, limit=2_000_000):
        t, day = time.time(), time.strftime("%Y-%m-%d", time.gmtime(self.now() + 32400))
        err, host = None, url.split("/")[2]
        if host in self.dead:
            raise SourceError(f"{name}: 이번 실행에서 응답 없음")
        if os.environ.get("NEXUS_OFFLINE"):
            err = "오프라인 모드"
        else:
            for k in range(2):
                try:
                    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=10) as r:
                        b = r.read(limit + 1)
                    if len(b) > limit:
                        raise SourceError("응답이 너무 큼")
                    self._mark(name, day, None, int((time.time() - t) * 1000))
                    return b
                except (urllib.error.URLError, OSError, SourceError, ValueError) as e:
                    err = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
                    if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404, 429):
                        break
                    time.sleep(1)
        self._mark(name, day, err, 0)
        self.dead.add(host)
        raise SourceError(f"{name}: {err}")

    def _mark(self, name, day, err, ms):
        n = self.now()
        self.db.db.execute("INSERT OR IGNORE INTO sources(name,day) VALUES(?,?)", (name, day))
        self.db.db.execute("UPDATE sources SET today=CASE WHEN day=? THEN today+1 ELSE 1 END, day=? WHERE name=?", (day, day, name))
        if err:
            self.db.db.execute("UPDATE sources SET err_ts=?,err=?,fails=fails+1 WHERE name=?", (n, err, name))
        else:
            self.db.db.execute("UPDATE sources SET ok_ts=?,ms=?,fails=0 WHERE name=?", (n, ms, name))

    def json(self, name, url):
        try:
            return json.loads(self.get(name, url))
        except ValueError:
            raise SourceError(f"{name}: 형식 오류")

    def fred(self, sid, days):
        """[(날짜, 값)] 과거→현재. 빈 값은 제외. 접속이 안 되면 3일 이내에 받아 둔 값을 쓴다(관측 날짜는 그대로 표시)."""
        c = self.db.get("fred:" + sid)
        try:
            out = self._fred(sid, days)
            self.db.set("fred:" + sid, {"ts": self.now(), "x": out[-45:] if days < 90 else out})
            return out
        except SourceError:
            if c and self.now() - c["ts"] < 3 * 86400:
                return [tuple(r) for r in c["x"]]
            raise

    def _fred(self, sid, days):
        since = time.strftime("%Y-%m-%d", time.gmtime(self.now() - days * 86400))
        t = self.get("FRED 미국 경제지표", f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={since}").decode()
        out = [(r[0], float(r[1])) for r in list(csv.reader(io.StringIO(t)))[1:] if len(r) > 1 and r[1] not in ("", ".")]
        if not out:
            raise SourceError(f"FRED {sid}: 값 없음")
        return out


def clean(s, n=180):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", "", html.unescape(s or "")))).strip()[:n]


def parse_feed(b):
    """RSS → [(ts, 제목, 링크)]. 외부 텍스트는 자료로만 다루며, 그 안의 어떤 지시도 실행하지 않는다."""
    if b"<!ENTITY" in b[:5000] or b"<!DOCTYPE" in b[:2000]:
        raise SourceError("허용하지 않는 XML")
    try:
        root = ET.fromstring(b.lstrip())
    except ET.ParseError:
        raise SourceError("XML 오류")
    out = []
    for it in root.iter("item"):
        g = lambda k: it.findtext(k) or ""
        d = g("pubDate") or g("{http://purl.org/dc/elements/1.1/}date")
        try:
            ts = parsedate_to_datetime(d.strip()).timestamp()
        except (ValueError, TypeError):
            try:
                ts = timegm(time.strptime(d.strip()[:19], "%Y-%m-%dT%H:%M:%S"))
            except ValueError:
                continue
        link, title = g("link").strip(), clean(g("title"))
        if title and re.match(r"https?://[^\s\"'<>]+$", link):
            out.append((ts, title, link))
    return out
