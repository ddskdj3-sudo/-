import urllib.request,json,time,csv,os
def j(u):
    for k in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers={'User-Agent':'paper-trader'}),timeout=20) as x: return json.load(x)
        except Exception as e: err=e; time.sleep(1+k)
    raise err
O='https://www.okx.com/api/v5/'; T0=1609459200
def okx(path,bar=14400):
    D={}; a=int(time.time()//bar*bar)*1000
    while a/1000>T0:
        r=j(O+f'{path}?instId=BTC-USDT-SWAP&bar=4H&limit=100&after={a}')['data']
        if not r: break
        for x in r: D[int(x[0])//1000]=x
        a=min(int(x[0]) for x in r); time.sleep(.12)
    return D
m=okx('market/history-mark-price-candles'); c=okx('market/history-candles')
last=int(time.time()//14400*14400)
with open('probe/okx4h.csv','w',newline='') as f:
    w=csv.writer(f); w.writerow('ts,open,high,low,close,volume,mark_open,mark_high,mark_low,mark_close'.split(','))
    n=0
    for t in sorted(c):
        if t in m and T0<=t<last: w.writerow([t,*c[t][1:5],c[t][6],*m[t][1:5]]); n+=1
print('4h',len(c),len(m),n)
F={}
try:
    a=T0
    while a<time.time():
        r=j(f'https://api.gateio.ws/api/v4/futures/usdt/funding_rate?contract=BTC_USDT&limit=1000&from={a}&to={a+300*86400}')
        for x in r: F[int(x['t'])]=x['r']
        a+=300*86400; time.sleep(.2)
except Exception as e: print('gate',repr(e))
with open('probe/fund_gate.csv','w') as f: f.write('ts,rate\n'+''.join(f'{t},{F[t]}\n' for t in sorted(F)))
print('gate',len(F),min(F,default=0),max(F,default=0))
G={}; a=''
for _ in range(40):
    r=j(O+f'public/funding-rate-history?instId=BTC-USDT-SWAP&limit=100{a}')['data']
    if not r: break
    for x in r: G[int(x['fundingTime'])//1000]=x['realizedRate']
    a='&after='+min(x['fundingTime'] for x in r); time.sleep(.2)
with open('probe/fund_okx.csv','w') as f: f.write('ts,rate\n'+''.join(f'{t},{G[t]}\n' for t in sorted(G)))
print('okx fund',len(G),min(G,default=0))
U={}; a=int(time.time())
for _ in range(60):
    r=j('https://api.upbit.com/v1/candles/minutes/240?market=KRW-USDT&count=200&to='+time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime(a)))
    if not r: break
    for x in r: t=int(time.mktime(time.strptime(x['candle_date_time_utc'],'%Y-%m-%dT%H:%M:%S'))); U[t]=x['trade_price']
    a=min(U); time.sleep(.15)
with open('probe/usdt.csv','w') as f: f.write('ts,close\n'+''.join(f'{t},{U[t]}\n' for t in sorted(U)))
print('usdt',len(U),min(U,default=0))
print(json.dumps(j(O+'public/position-tiers?instType=SWAP&tdMode=isolated&instFamily=BTC-USDT')['data'][:2]))
