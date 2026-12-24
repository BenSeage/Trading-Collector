"""Isolated checks for collecting trades only, without BidAsk. No SDK, network or live store.
Usage: run_tests.py source|<slot>. Slot r069 must show the old six channels. All events are synthetic."""
import sys,json,tempfile,time,types
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and not str(args[0]).replace('file:///','').replace('\\','/').startswith(F.as_posix()):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from datetime import datetime,timedelta,timezone
from independent_collector import VERSION,owner as owner_module
from independent_collector.calendar_manager import bound_capture_calendar,open_bundle
from independent_collector.capture.ingress import Ingress
from independent_collector.capture.recovery import assign_fifo
from independent_collector.capture.storage import CaptureStore
from independent_collector.common import aware,load,validate_config
from independent_collector.gap_coverage import observe
from independent_collector.operation_policy import policy
from independent_collector.sqlite_archive import verify_closed
NEW=int(VERSION[-3:])>=70
KINDS=['Tick'] if NEW else ['Tick','BidAsk'];CODES={'TMFA7':'TMF','TXFA7':'TX','MXFA7':'MTX'}
CFG=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
CONTRACTS={k:{'Product':v,'ContractMonth':'202701','SubscriptionAlias':None} for k,v in CODES.items()}
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)

class Api:
    """Stands in for the broker interface. Records what is asked for."""
    def __init__(self):
        self.live=set();self.asked=[];self.callbacks={};self.out=0
        self.contracts=types.SimpleNamespace(get=lambda code:types.SimpleNamespace(code=code),info=None)
    def login(self,**kw):pass
    def usage(self,timeout):return {'connections':1,'bytes':1,'limit_bytes':100,'remaining_bytes':99}
    def subscribe(self,c,quote_type):self.live.add((c.code,quote_type));self.asked.append((c.code,quote_type))
    def unsubscribe(self,c,quote_type):self.live.discard((c.code,quote_type))
    def logout(self):self.out+=1
    def set_event_callback(self,f):self.callbacks['event']=f
    def set_on_tick_fop_v1_callback(self,f):self.callbacks['Tick']=f
    def set_on_bidask_fop_v1_callback(self,f):self.callbacks['BidAsk']=f

def subscriptions(tmp):
    api=Api();sdk=types.SimpleNamespace(QuoteType=types.SimpleNamespace(Tick='Tick',BidAsk='BidAsk'))
    def session(name):
        return types.SimpleNamespace(contracts={},root=tmp,db_path=tmp/name,database_id=None,calendar=None,ingress=types.SimpleNamespace(run_id=name),
            capture=lambda *a:True,connection=lambda *a:None,start=lambda *a:None,stop=lambda:{'complete':True},refresh=lambda:None)
    owner_module.prepare_capture=owner_module.attach_capture=lambda *a:None
    owner_module.finish_capture=lambda c:{'complete':True}
    from independent_collector.capture import runtime
    names={'TMFR1':'TMFA7','TXFR1':'TXFA7','MXFR1':'MXFA7'}
    runtime.contract_info=lambda a,alias,*x:(None,names[alias],{'ContractMonth':'202701'})
    extra={'kinds':CFG['live_channels']} if NEW else {}
    o=owner_module.Owner(session('A'),lambda:(api,sdk),lambda:{},None,CFG['live_contracts'],**extra)
    wanted={(c,k) for c in CODES for k in KINDS}
    o.submit('open').result(10)
    check('login subscribes to the configured channels',api.live==wanted and len(api.asked)==len(wanted),api.asked)
    if NEW:check('no BidAsk callback is registered',set(api.callbacks)=={'event','Tick'})
    o.reconnect_needed=True;o.submit('subscriptions').result(10)
    check('a renewed subscription asks for the same channels',api.live==wanted)
    o.submit('rotate',session('B')).result(10)
    # Rotation detaches all callbacks first. A stray quote after that must not reach the new file.
    for kind in ('Tick','BidAsk'):api.callbacks[kind]({'code':'TMFA7','simtrade':False})
    check('file rotation keeps the same channels',api.live==wanted and set(o.channels)=={'TMFA7/'+k for k in KINDS},list(o.channels))
    receipt=o.submit('stop').result(10)
    check('normal stop removes every subscription and logs out once',not api.live and api.out==1 and receipt['complete'],receipt)

def capture(tmp,name,calendar,opened,closed,start,kinds,total=0,n=400):
    """One run through the real store, with one trade and optionally one quote per second."""
    root=tmp/'live'/name;root.mkdir(parents=True);db=root/'capture.sqlite3'
    ingress=Ingress(20000,'live',run_id=name,sdk_version='x');store=CaptureStore(db,name,'live',CONTRACTS,bound_capture_calendar(calendar))
    for code in CODES:
        for i in range(n):
            at=(datetime.fromisoformat(start)+timedelta(seconds=i)).isoformat()
            if 'BidAsk' in kinds:ingress.capture('BidAsk',None,{'code':code,'datetime':at,'simtrade':False,**{k:[1]*5 for k in ('bid_price','ask_price','bid_volume','ask_volume')}})
            ingress.capture('Tick',None,{'code':code,'datetime':at,'close':20000,'volume':1,'total_volume':total+i+1,'tick_type':1,'simtrade':False})
    batch=assign_fifo(ingress.take_batch(20000,.01),0);ingress.assigned(batch);store.append_batch(batch);ingress.committed(batch)
    store.db.execute('UPDATE runs SET started_at=?,closed_at=?',(aware(opened).isoformat(),closed and aware(closed).isoformat()))
    (root/'actual_contract_catalog.json').write_text(json.dumps(CONTRACTS))
    if not closed:return db,store,None
    store.close(clean=False)
    proof=dict(writer_closed=True,unknown_tail=False,CaptureRunId=name,DatabaseId=store.binding['DatabaseId'],ClosedAt=aware(closed).isoformat(),capture={'complete':True,'counters':ingress.stats()})
    (root/'collector_closure.json').write_text(json.dumps(proof));return db,None,proof

def scan(tmp,calendar):
    """A run with BidAsk from the previous version, then one of this version, with a real gap between them."""
    cfg={**CFG,'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'historical_storage_root':str(tmp/'history'),'metadata_root':str(tmp/'meta'),'dependency_path':str(W/'runtime/deps'),
        'night_repair_seed':{**CFG['night_repair_seed'],'path':str(R/'policies/Daily_2026_12_14.zip')}}
    old,_,proof=capture(tmp,'OLD',calendar,'2026-12-28T08:45:00+08:00','2026-12-28T08:51:39+08:00','2026-12-28T08:45:00',['Tick','BidAsk'])
    new,store,_=capture(tmp,'NEW',calendar,'2026-12-28T09:00:00+08:00',None,'2026-12-28T09:00:00',KINDS,total=900)
    value=observe(cfg,calendar,aware('2026-12-28T09:10:00+08:00'),new,[str(old)],CONTRACTS,[],[])
    today=[r for r in value['rows'] if (r['scope']['day'],r['scope']['session'])==('2026-12-28','day')]
    ticks=[r for r in today if r['scope']['channel']=='Tick']
    check('the scan is complete',value['state']=='ASSESSED',value['source_review'])
    check('trade gaps are still found for three products',[[g['missing_volume'] for g in r['gaps']] for r in ticks]==[[500]]*3,[r['gaps'] for r in ticks])
    check('only collected channels are listed',{r['scope']['channel'] for r in value['rows']}==set(KINDS),len(today))
    store.close(clean=False)
    return old,proof

def archive(tmp,calendar):
    db,_,proof=capture(tmp,'SEALED',calendar,'2026-12-28T08:45:00+08:00','2026-12-28T08:51:39+08:00','2026-12-28T08:45:00',KINDS)
    done=verify_closed(db,proof,time.monotonic()+30)
    check('the archive check accepts the file',done['ByKind']=={k:1200 for k in KINDS},done)

def main():
    check('settings are accepted',validate_config(dict(CFG)) and sorted(CFG['live_channels'])==sorted(KINDS))
    if NEW:
        def refused(channels):
            try:validate_config({**CFG,'live_channels':channels})
            except ValueError:return True
        check('BidAsk alone, nothing or an unknown channel is refused',refused(['BidAsk']) and refused([]) and refused(['Tick','Other']))
        check('BidAsk can be turned on again by the setting',validate_config({**CFG,'live_channels':['Tick','BidAsk']}))
    stated=load(R/'LONG_TERM_OPERATION_POLICY.json')['LiveChannels']
    check('the policy lists the same channels',stated==[p+'/'+k for p in ('TMF','TX','MTX') for k in KINDS],stated)
    calendar=open_bundle(Path(load(W/'research_live/independent_market_collector_v3/metadata/calendar/active.json')['folder']))[0]
    for step in (lambda t:subscriptions(t),lambda t:scan(t,calendar),lambda t:archive(t,calendar)):
        with tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True) as t:step(Path(t))

main()
(F/f'result-{NAME}.json').write_text(json.dumps({'at':datetime.now(timezone(timedelta(hours=8))).isoformat(),'target':NAME,'version':VERSION,'passed':len(results),'checks':results},ensure_ascii=False,indent=1),encoding='utf8')
print(VERSION,len(results),'checks passed')
