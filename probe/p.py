import sys,os,json,time,tempfile
sys.path.insert(0,'app'); os.chdir('app'); sys.path.insert(0,'.')
from trader.market import Upbit; from futures.market import Okx; from futures.engine import FutEngine,U; from futures.store import FutStore
from safety import Safety,SafetyBlock,remote
u=Upbit(); o=Okx(u); n=time.time()
for k in (3*3600,3*86400):
    p,s=o.path(n//60*60-k,n//60*60); print('경로',k,len(p),s,'빠짐',k/s-len(p),p[:1],p[-1:])
print('펀딩',o.funding(n-86400,n)); print('등급',o.tier(.3),o.tier(1500)); print('교차',o.cross(),o.mark()); print('환율',o.fx()); print('봉',len(o.bars()))
print('정지 저장소',remote.on(),remote.read())
d=tempfile.mkdtemp(); sf=Safety(d+'/safety.db'); sf.probes=[lambda:(remote.read(),[])[1]]
e=FutEngine(FutStore(d+'/x1.db'),u,o,json.load(open('strategies/g1.json')),86400,sf,'X')
print('tick',e.tick(),e.info()['usdt'])
for w in('LONG','SHORT'):
    print(w,e._order('t'+w,w,[['시험',True,'실제 시세 점검']]),e.position()); print([tuple(r) for r in e.s.q("select status,why from orders where key=?",'t'+w)][-1][0:2]) 
    if not e.position(): break
    time.sleep(130); print('tick',e.tick(),{k:e.info()[k] for k in('exposure','liq_dist','mark')},'확인',e.s.one('select max(upto) from fstate')-time.time())
    sf.command('stop','s'+w,'시험'); 
    try: e._order('sx'+w,'EXIT',[['전략 매도',True,'']]); print('정지 중 전략 매도',e.s.q("select status,why from orders where key=? order by id desc",'sx'+w)[0][:])
    except Exception as x: print(repr(x))
    sf.close_all('c'+w,'시험'); print('정리',e.tick(),e.position()); sf.command('resume','r'+w,'시험')
    print([(r['kind'],r['dir'],r['sat'],r['price'],r['d_u']/1e6,r['pnl_u'] and r['pnl_u']/1e6) for r in e.s.q('select * from ledger')])
    break
print('원장',e.s.verify(),sf.verify())
from nexus.talk import chart_png
class S:
    def q(s,*a): return [{'ts':1.798e9+i*900,'value':5e5+i*10,'hold':5e5-i*20} for i in range(50)]
class E: s=S()
try: print('그래프',len(chart_png(E()) or b''))
except Exception as x: print('그래프 실패',repr(x)[:200],getattr(x,'stderr',b'')[-600:])
