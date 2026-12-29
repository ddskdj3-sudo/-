"""과거 자료 수집(무료 공개 자료, 키 없음). 이미 받은 구간은 다시 받지 않는다.
업비트 KRW-BTC는 2017-09-25에 거래가 시작돼 그 이전 원화 자료는 존재하지 않는다. 더 긴 주기는 Coin Metrics 일별 달러 가격으로 본다.
1시간봉과 일봉은 15분봉·4시간봉에서 계산하므로 중복 저장하지 않는다."""
import calendar, csv, gzip, io, json, os, time, urllib.error, urllib.request

UA = {"User-Agent": "nexus-paper-trader/2.0 (github.com/ddskdj3-sudo)", "Accept": "*/*"}
BORN = calendar.timegm((2017, 9, 25, 0, 0, 0))
SETS = {240: None, 15: None, 5: 365, 1: 60}   # 분 단위: 보관 일수(None=전체)
FRED = ["DFF", "CPIAUCSL", "DGS10", "DTWEXBGS", "SP500", "VIXCLS"]


def http(url, tries=5):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
                return r.read()
        except (urllib.error.URLError, OSError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code not in (429, 500, 502, 503, 504):
                raise
            if k == tries - 1:
                raise
            time.sleep(1.5 * 2 ** k)


def read(path):
    if not os.path.exists(path):
        return []
    with gzip.open(path, "rt") as f:
        return [(int(r[0]), *map(float, r[1:])) for r in csv.reader(f)]


def write(path, rows):
    b = "".join(",".join([str(r[0])] + [f"{x:.10g}" for x in r[1:]]) + "\n" for r in rows).encode()
    with open(path + ".tmp", "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0, filename="") as g:   # mtime 고정 → 내용이 같으면 파일도 같다
        g.write(b)
    os.replace(path + ".tmp", path)


def page(unit, to):
    q = f"https://api.upbit.com/v1/candles/minutes/{unit}?market=KRW-BTC&count=200&to={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(to))}"
    t = time.time()
    r = json.loads(http(q))
    time.sleep(max(0, .13 - (time.time() - t)))
    return sorted((calendar.timegm(time.strptime(x["candle_date_time_utc"], "%Y-%m-%dT%H:%M:%S")), x["opening_price"], x["high_price"], x["low_price"], x["trade_price"], round(x["candle_acc_trade_volume"], 4)) for x in r)


def files(d, unit):
    if unit != 15:
        return {0: os.path.join(d, f"upbit_{unit}m.csv.gz")}
    return {y: os.path.join(d, f"upbit_15m_{y}.csv.gz") for y in range(2017, time.gmtime().tm_year + 1)}


def load(d, unit):
    return sorted(x for p in files(d, unit).values() for x in read(p))


def upbit(d, unit, now, budget):
    step, old = unit * 60, load(d, unit)
    keep = SETS[unit]
    lo = max(BORN, int(now - keep * 86400)) if keep else BORN
    have = {r[0]: r for r in old}
    end = int(now // step) * step          # 아직 끝나지 않은 봉은 저장하지 않는다
    def back(to, stop):
        n = 0
        while to > stop and time.time() < budget:
            p = page(unit, to)
            if not p:
                return True
            for r in p:
                if r[0] + step <= now:
                    have[r[0]] = r
            if p[0][0] >= to:
                return True
            to = p[0][0]; n += 1
        return to <= stop
    done = back(end, max(have) if have else lo)
    first = min(have) if have else end
    if first > lo + 7 * 86400 and not old == [] or (old == [] and not done):
        back(first, lo)
    rows = sorted(r for r in have.values() if r[0] >= lo)
    bad = [r for r in rows if not (0 < r[3] <= min(r[1], r[4]) <= max(r[1], r[4]) <= r[2])]
    rows = [r for r in rows if r not in bad] if bad else rows
    for y, p in files(d, unit).items():
        part = [r for r in rows if unit != 15 or time.gmtime(r[0]).tm_year == y]
        if part:
            write(p, part)
    gaps = sum((b[0] - a[0]) // step - 1 for a, b in zip(rows, rows[1:]))
    return {"rows": len(rows), "first": rows[0][0], "last": rows[-1][0], "missing": gaps, "rejected": len(bad), "new": len(rows) - len(old)}


def daily_text(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def extra(d):
    out = {}
    def job(name, fn):
        try:
            out[name] = fn()
        except Exception as e:      # 실패하면 지난 파일을 그대로 쓰고, 실패 사실을 기록한다
            out[name] = {"error": f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__}
    def cm():
        x = json.loads(http("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=PriceUSD,FlowInExNtv,FlowOutExNtv&frequency=1d&page_size=10000&start_time=2010-07-18"))["data"]
        rows = [(r["time"][:10], r.get("PriceUSD") or "", r.get("FlowInExNtv") or "", r.get("FlowOutExNtv") or "") for r in x]
        daily_text(os.path.join(d, "coinmetrics_daily.csv"), "date,price_usd,flow_in,flow_out\n" + "".join(",".join(r) + "\n" for r in rows))
        return {"rows": len(rows), "first": rows[0][0], "last": rows[-1][0]}
    def fng():
        x = json.loads(http("https://api.alternative.me/fng/?limit=0"))["data"]
        rows = sorted((time.strftime("%Y-%m-%d", time.gmtime(int(r["timestamp"]))), r["value"]) for r in x)
        daily_text(os.path.join(d, "fear_greed.csv"), "date,value\n" + "".join(",".join(r) + "\n" for r in rows))
        return {"rows": len(rows), "first": rows[0][0], "last": rows[-1][0]}
    job("coinmetrics", cm); job("fear_greed", fng)
    for s in FRED:
        def fr(s=s):
            t = http(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={s}&cosd=2016-06-01", 2).decode()
            r = [x for x in csv.reader(io.StringIO(t))][1:]
            if len(r) < 20:
                raise ValueError
            daily_text(os.path.join(d, f"fred_{s}.csv"), t)
            return {"rows": len(r), "first": r[0][0], "last": r[-1][0]}
        job("fred_" + s, fr)
    return out


def main(d, minutes=25):
    os.makedirs(d, exist_ok=True)
    now, t0 = time.time(), time.time()
    p = os.path.join(d, "coverage.json")
    cov = json.load(open(p)) if os.path.exists(p) else {}
    cov["ts"] = now
    cov["extra"] = {**cov.get("extra", {}), **{k: v if "error" not in v else {**cov.get("extra", {}).get(k, {}), **v} for k, v in extra(d).items()}}
    for u in SETS:
        try:
            cov[f"m{u}"] = upbit(d, u, now, t0 + minutes * 60)
        except Exception as e:
            cov[f"m{u}"] = {**cov.get(f"m{u}", {}), "error": type(e).__name__}
        print(u, cov[f"m{u}"], flush=True)
    json.dump(cov, open(p, "w"), ensure_ascii=False, indent=1)
    return cov


if __name__ == "__main__":
    import sys
    print(main(sys.argv[1])["extra"])
