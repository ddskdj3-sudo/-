import urllib.request,json,time
def g(n,u,d=None,k=700):
    t=time.time()
    try:
        r=urllib.request.Request(u,data=json.dumps(d).encode() if d else None,headers={'User-Agent':'paper-trader','Content-Type':'application/json'})
        with urllib.request.urlopen(r,timeout=15) as x: b=x.read().decode(); print(f'\n### {n} {x.status} {time.time()-t:.1f}s {len(b)}B date={x.headers.get("Date")}\n{b[:k]}')
        return b
    except Exception as e:
        print(f'\n### {n} 실패 {type(e).__name__} {e} {getattr(e,"read",lambda:b"")()[:200]}')
now=int(time.time()*1000)
O='https://www.okx.com/api/v5/'
g('okx mark',O+'public/mark-price?instType=SWAP&instId=BTC-USDT-SWAP')
g('okx funding',O+'public/funding-rate?instId=BTC-USDT-SWAP')
g('okx funding hist',O+'public/funding-rate-history?instId=BTC-USDT-SWAP&limit=3')
g('okx funding hist old',O+f'public/funding-rate-history?instId=BTC-USDT-SWAP&limit=3&after={now-200*86400000}')
g('okx tiers',O+'public/position-tiers?instType=SWAP&tdMode=isolated&instFamily=BTC-USDT',k=900)
g('okx book',O+'market/books?instId=BTC-USDT-SWAP&sz=5')
g('okx mark 1m',O+'market/mark-price-candles?instId=BTC-USDT-SWAP&bar=1m&limit=3')
g('okx mark 4H old',O+f'market/history-mark-price-candles?instId=BTC-USDT-SWAP&bar=4H&limit=3&after={now-900*86400000}')
g('okx inst',O+'public/instruments?instType=SWAP&instId=BTC-USDT-SWAP',k=900)
g('okx time',O+'public/time')
K='https://futures.kraken.com/'
g('kraken ticker',K+'derivatives/api/v3/tickers/PF_XBTUSD')
b=g('kraken inst',K+'derivatives/api/v3/instruments',k=10)
if b: print(json.dumps([x for x in json.loads(b)['instruments'] if x['symbol']=='PF_XBTUSD'])[:2500])
b=g('kraken fund',K+'derivatives/api/v4/historicalfundingrates?symbol=PF_XBTUSD',k=300)
if b: r=json.loads(b)['rates']; print(len(r),r[0],r[-1])
g('kraken mark 1m',K+f'api/charts/v1/mark/PF_XBTUSD/1m?from={now//1000-300}')
g('kraken mark 4h',K+'api/charts/v1/mark/PF_XBTUSD/4h?from=1672531200',k=400)
g('kraken trade 4h',K+'api/charts/v1/trade/PF_XBTUSD/4h?from=1672531200',k=300)
g('kraken book',K+'derivatives/api/v3/orderbook?symbol=PF_XBTUSD',k=300)
g('kraken fee',K+'derivatives/api/v3/feeschedules',k=1500)
g('binance f','https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT')
g('bybit','https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT')
g('deribit','https://www.deribit.com/api/v2/public/ticker?instrument_name=BTC-PERPETUAL')
g('gate','https://api.gateio.ws/api/v4/futures/usdt/contracts/BTC_USDT',k=1500)
g('bitget','https://api.bitget.com/api/v2/mix/market/symbol-price?productType=usdt-futures&symbol=BTCUSDT')
g('upbit usdt','https://api.upbit.com/v1/ticker?markets=KRW-USDT')
g('upbit usdt hist','https://api.upbit.com/v1/candles/minutes/240?market=KRW-USDT&count=2&to=2024-01-10T00:00:00Z')
