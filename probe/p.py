import urllib.request,json,time,datetime as d
def j(u):
    err=None
    for k in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers={'User-Agent':'paper-trader'}),timeout=20) as x: return json.load(x)
        except Exception as e: err=e; time.sleep(3+4*k if '429' in str(e) else 1)
    raise err
T0=1609459200
B={}
try:
    s=0
    while True:
        r=j(f'https://www.bitmex.com/api/v1/funding?symbol=XBTUSD&count=500&start={s}&startTime=2021-01-01')
        for x in r: B[int(d.datetime.fromisoformat(x['timestamp'].replace('Z','+00:00')).timestamp())]=x['fundingRate']
        if len(r)<500: break
        s+=500; time.sleep(2.2)
except Exception as e: print('bitmex',repr(e))
open('probe/fund_bitmex.csv','w').write('ts,rate\n'+''.join(f'{t},{B[t]}\n' for t in sorted(B))); print('bitmex',len(B))
D={}
try:
    a=T0
    while a<time.time():
        r=j(f'https://www.deribit.com/api/v2/public/get_funding_rate_history?instrument_name=BTC-PERPETUAL&start_timestamp={a*1000}&end_timestamp={(a+28*86400)*1000}')['result']
        for x in r: D[x['timestamp']//1000]=(x['interest_1h'],x['interest_8h'])
        a+=28*86400; time.sleep(.3)
except Exception as e: print('deribit',repr(e))
E8={}
for t in D: E8[-(-t//28800)*28800]=E8.get(-(-t//28800)*28800,0)+D[t][0]
open('probe/fund_deribit8h.csv','w').write('ts,rate\n'+''.join(f'{t},{E8[t]:.8f}\n' for t in sorted(E8))); print('deribit',len(D),len(E8))
try: print(j('https://api.gateio.ws/api/v4/futures/usdt/funding_rate?contract=BTC_USDT&limit=3'))
except Exception as e: print(repr(e))
