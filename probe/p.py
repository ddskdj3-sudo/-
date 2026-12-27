import urllib.request as u, time, json
S={"fng":"https://api.alternative.me/fng/?limit=3","mempool_blocks":"https://mempool.space/api/v1/blocks","mempool_fees":"https://mempool.space/api/v1/fees/recommended","mempool_stat":"https://mempool.space/api/mempool","mempool_recent":"https://mempool.space/api/mempool/recent",
"mempool_hash":"https://mempool.space/api/v1/mining/hashrate/1m","bci_unconf":"https://blockchain.info/unconfirmed-transactions?format=json","bci_txcount":"https://api.blockchain.info/charts/n-transactions?timespan=30days&format=json","bci_vol":"https://api.blockchain.info/charts/estimated-transaction-volume?timespan=30days&format=json",
"cm_flow":"https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=FlowInExNtv,FlowOutExNtv&frequency=1d&page_size=5&paging_from=end","cm_addr":"https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=AdrActCnt,TxCnt&frequency=1d&page_size=5&paging_from=end",
"fred_dff":"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFF&cosd=2026-10-01","fred_multi":"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10,DTWEXBGS,SP500,NASDAQCOM,VIXCLS&cosd=2026-11-15","fred_cpi":"https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCSL&cosd=2025-06-01","fred_unrate":"https://fred.stlouisfed.org/graph/fredgraph.csv?id=UNRATE&cosd=2025-06-01","fred_payems":"https://fred.stlouisfed.org/graph/fredgraph.csv?id=PAYEMS&cosd=2025-06-01",
"fed_rss":"https://www.federalreserve.gov/feeds/press_all.xml","fed_mon":"https://www.federalreserve.gov/feeds/press_monetary.xml","fomc":"https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm","bls":"https://www.bls.gov/feed/bls_latest.rss","sec":"https://www.sec.gov/news/pressreleases.rss",
"coindesk":"https://www.coindesk.com/arc/outboundfeeds/rss/","cointelegraph":"https://cointelegraph.com/rss","decrypt":"https://decrypt.co/feed","theblock":"https://www.theblock.co/rss.xml","bbc":"https://feeds.bbci.co.uk/news/business/rss.xml","bbc_world":"https://feeds.bbci.co.uk/news/world/rss.xml","cnbc":"https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
"yna_econ":"https://www.yna.co.kr/rss/economy.xml","yna_market":"https://www.yna.co.kr/rss/market.xml","yna_intl":"https://www.yna.co.kr/rss/international.xml","blockmedia":"https://www.blockmedia.co.kr/feed","tokenpost":"https://www.tokenpost.kr/rss","hankyung":"https://www.hankyung.com/feed/finance","upbit_notice":"https://api.upbit.com/v1/ticker?markets=KRW-BTC,KRW-USDT","binance":"https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT","coinbase":"https://api.exchange.coinbase.com/products/BTC-USD/ticker","ecb":"https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml","telegram":"https://api.telegram.org/"}
o=[]
for k,v in S.items():
    t=time.time()
    try:
        r=u.urlopen(u.Request(v,headers={"User-Agent":"nexus-paper-trader/2.0 (github.com/ddskdj3-sudo)"}),timeout=15); b=r.read()
        o.append(f"### {k} {r.status} {len(b)}B {time.time()-t:.1f}s\n"+b[:900 if k in('cm_flow','cm_addr','bci_unconf','fred_multi','mempool_recent','fred_cpi','fng') else 260].decode('utf8','replace').replace('\n',' | '))
    except Exception as e: o.append(f"### {k} FAIL {e!r}")
    if k=="mempool_blocks":
        try: o.append(json.dumps(json.loads(b)[0])[:2500])
        except Exception: pass
    if k=="fomc":
        import re
        x=b.decode('utf8','replace'); i=x.find('2027 FOMC'); o.append(re.sub(r'\s+',' ',re.sub('<[^>]+>',' ',x[i:i+9000]))[:1200])
open('probe/out.txt','w').write('\n'.join(o))
