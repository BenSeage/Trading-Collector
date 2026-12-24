"""Isolated checks for repairing a night gap while the night is still open. No SDK, network or live store.
Usage: run_tests.py source|<slot>. All trades are synthetic."""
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
from concurrent.futures import Future
from independent_collector import VERSION,service,owner as owner_module
from independent_collector.capture import runtime
from independent_collector.calendar_manager import bound_capture_calendar,open_bundle
from independent_collector.capture.ingress import Ingress
from independent_collector.capture.recovery import assign_fifo
from independent_collector.capture.storage import CaptureStore
from independent_collector.common import aware,load
from independent_collector.gap_worker import GapObserver
from independent_collector.state import State
TPE=timezone(timedelta(hours=8));NOW=aware('2026-12-24T16:05:00+08:00')
CFG=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
CONTRACTS={k:{'Product':v,'ContractMonth':'202701','SubscriptionAlias':None} for k,v in {'TMFA7':'TMF','TXFA7':'TX','MXFA7':'MTX'}.items()}
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
class Clock(datetime):
    @classmethod
    def now(cls,tz=None):return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

def official():
    """The adopted official calendar, read only. The bundled one ends earlier."""
    meta=W/'research_live/independent_market_collector_v3/metadata/calendar/active.json'
    return open_bundle(Path(load(meta)['folder']))[0]

def run(folder,name,calendar,rows,opened,closed):
    """One capture run with (time, price, lots, cumulative lots) trades, through the real store."""
    root=folder/'live'/name;root.mkdir(parents=True);db=root/'capture.sqlite3'
    ingress=Ingress(20000,'live',run_id=name,sdk_version='x');store=CaptureStore(db,name,'live',CONTRACTS,bound_capture_calendar(calendar))
    for code in ('TMFA7','TXFA7','MXFA7'):
        for at,price,lots,total in rows:
            ingress.capture('Tick',None,{'code':code,'datetime':at,'close':price,'volume':lots,'total_volume':total,'tick_type':1,'simtrade':False})
    batch=assign_fifo(ingress.take_batch(20000,.01),0);store.append_batch(batch)
    store.db.execute('UPDATE runs SET started_at=?,closed_at=?',(aware(opened).isoformat(),closed and aware(closed).isoformat()))
    (root/'actual_contract_catalog.json').write_text(json.dumps(CONTRACTS))
    if not closed:return db,store
    store.close(clean=False)
    (root/'collector_closure.json').write_text(json.dumps(dict(writer_closed=True,unknown_tail=False,CaptureRunId=name,DatabaseId=store.binding['DatabaseId'],ClosedAt=aware(closed).isoformat(),capture={'complete':True})))
    return db,None

def tape(start,count,total=0,step=1):
    t=datetime.fromisoformat(start)
    return [((t+timedelta(seconds=i*step)).isoformat(),20000+i%7,1,total+i+1) for i in range(count)]
def wall(text):return int((datetime.fromisoformat(text)-datetime(1970,1,1)).total_seconds())*10**9
def answer(rows):
    n=len(rows)
    return dict(ts=[wall(r[0]) for r in rows],close=[float(r[1]) for r in rows],volume=[r[2] for r in rows],bid_price=[19999.0]*n,bid_volume=[1]*n,ask_price=[20010.0]*n,ask_volume=[1]*n,tick_type=[1]*n)

class Broker:
    """The real Owner dispatch over a stand-in for the broker interface."""
    def __init__(self,answers):
        self.answers=answers;self.calls=[];self.used=1000
        self.connection='CONNECTED';self.usage_failed=False;self.query_pending=False;self.secrets=()
        self.capture=types.SimpleNamespace(contracts={});self.sample()
    def sample(self):
        self.usage={'bytes':self.used,'limit_bytes':524288000,'remaining_bytes':524288000-self.used,'connections':1}
        self.samples=getattr(self,'samples',0)+1;self.usage_at=NOW.timestamp()-60+self.samples*.1;self.usage_started_at=self.usage_at-.01;return self.usage
    def ticks(self,contract,timeout,cb,**kwargs):
        self.calls.append(kwargs);self.used+=200000
        # Like the real service: only trades whose clock time is inside the requested range.
        value=self.answers.get(kwargs['date'],answer([]));clock=[datetime.fromtimestamp(v/1e9,timezone.utc).strftime('%H:%M:%S') for v in value['ts']]
        keep=[i for i,c in enumerate(clock) if kwargs['time_start']<=c<=kwargs['time_end']]
        cb({k:[v[i] for i in keep] for k,v in value.items()})
    def submit(self,method,*args):
        f=Future()
        if method=='usage':f.set_result(self.sample());return f
        real=owner_module.Owner.__new__(owner_module.Owner)
        real.__dict__.update(api=self,sdk=types.SimpleNamespace(TicksQueryType=types.SimpleNamespace(AllDay='AllDay',RangeTime='RangeTime')),
            reading=owner_module.UsageReading(self.usage,time.time(),time.time(),False),query_pending=False,
            progress={'usage_validated':True,'history_callbacks':0,'history_requests_sent':0},require_resources=lambda:None,
            record_failure=lambda error,stage:self.calls.append((stage,repr(error))))
        real.ticks(*args,method=method,future=f);f.SDK_entry_at=NOW.timestamp();f.response_received_at=NOW.isoformat();return f

class Bench:
    def __init__(self,tmp,answers,left,right):
        self.calendar=official();self.state=State(tmp/'meta/jobs.sqlite3');self.broker=Broker(answers)
        self.cfg={**CFG,'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'historical_storage_root':str(tmp/'history'),'metadata_root':str(tmp/'meta'),'dependency_path':str(W/'runtime/deps')}
        self.first,_=run(tmp,'A_LEFT',self.calendar,left,left[0][0]+'+08:00',left[-1][0]+'+08:00')
        self.active,self.store=run(tmp,'B_RIGHT',self.calendar,right,right[0][0]+'+08:00',None)
        self.state.db.execute("INSERT INTO session_owners(run_id,record) VALUES('A_LEFT','{}')")
        self.pool=service.history_pool()
        permit={'source_sha256':'0'*64,'history_download_approved':True,'valid_from':'2026-12-01T00:00:00+08:00','valid_until':'2026-12-31T00:00:00+08:00'}
        self.item=service.Service(self.cfg,permit,self.state,self.broker,self.pool,self.calendar,'TEST')
        self.item.scheduler_context=dict(writer_safe=True,resource_safe=True,resource_capacity_action=None)
        self.item.gap_observer=self.gaps=GapObserver(self.cfg,self.state);self.scan()
    def scan(self):
        self.gaps.last_run=-1e9
        self.gaps.poll(self.calendar,NOW,self.active,CONTRACTS,'k');self.gaps.work.exception(60);self.gaps.poll(self.calendar,NOW,self.active,CONTRACTS,'k')
        if self.gaps.error:raise AssertionError(self.gaps.error)
        if not any(r['scope']['day']=='2026-12-28' for r in self.gaps.snapshot['rows']):raise AssertionError(str({k:v for k,v in self.gaps.snapshot.items() if k!='attempts'})[:1500])
        return self.row()
    def row(self,code='TMFA7'):return next(r for r in self.gaps.snapshot['rows'] if (r['scope']['contract'],r['scope']['channel'],r['scope']['day'],r['scope']['session'])==(code,'Tick','2026-12-28','night'))
    def step(self):
        self.item.next_schedule_check=0;self.item.history_not_before=0;self.item.last_attempted_schedule=None;self.item.history_step(NOW,10**12)
    def request(self):
        self.step()
        if not self.item.pending:return None
        self.step()
        if self.item.processing:self.item.processing[1].exception(60);self.step()
        self.state.db.execute('UPDATE history_budget_observations SET completed_at=?',(self.broker.usage_at-.05,))
        self.state.db.execute('UPDATE requests SET at=at-60');self.state.db.execute('UPDATE history_dispatch SET dispatched_at=dispatched_at-60')
        return dict(self.state.db.execute('SELECT * FROM requests ORDER BY rowid DESC LIMIT 1').fetchone())
    def close(self):self.pool.shutdown();self.store.close(clean=False);self.state.db.close()

def bench(answers,left,right):
    tmp=tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True)
    b=Bench(Path(tmp.name),answers,left,right);b.tmp=tmp;return b

def main():
    whole=tape('2026-12-24T15:00:00',1200);left,right=whole[:400],whole[900:]
    span=answer(whole[380:920]);other=answer([('2026-12-23'+r[0][10:],*r[1:]) for r in whole[380:920]])
    if int(VERSION[-3:])<69:
        b=bench({'2026-12-25':span},left,right)
        check('old: the open night is refused',b.row()['wait_reason']=='night_range_semantics_unverified' and b.request() is None);b.close();return
    b=bench({'2026-12-25':span},left,right);row=b.row()
    check('one exact gap, waiting for its turn',[g['missing_volume'] for g in row['gaps']]==[500] and row['wait_reason']=='waiting_history_eligibility',row['gaps'])
    check('other products stay closed',b.row('TXFA7')['wait_reason']=='product_budget_not_enabled')
    done=b.request();call=b.broker.calls[0]
    check('the first query uses the civil date the night ends on',(call['date'],call['query_type'],call['time_start'],call['time_end'])==('2026-12-25','RangeTime','15:06:27','15:15:12'),call)
    m=json.loads(b.state.db.execute('SELECT manifest FROM publication').fetchone()[0])
    check('accepted while the night is open',(done['state'],done['day'])==('VALIDATED','2026-12-28'),(done['reason'],m['GapCoverageProof'],m['ReviewReasons'],m['FirstTimestamp'],m['GapRepairPlan']))
    check('nothing else is asked before the rescan',b.request() is None and len(b.broker.calls)==1)
    row=b.scan();proof=row['repaired'][0]
    check('the gap reads as repaired',row['gaps']==[] and proof['missing_volume']==500 and row['wait_reason']=='no_detected_volume_gap',row['wait_reason'])
    m=json.loads(b.state.db.execute('SELECT manifest FROM publication').fetchone()[0])
    check('stored under its trading date and month',(m['OfficialTradingDate'],m['ActualContract'],m['ActualDeliveryMonth'],m['ContractType'],m['SessionCoverage']['ObservedSessions'])==('2026-12-28','TMFA7','202701','ACTUAL_MONTH_RANGE',['night']),m['ReviewReasons'])
    engine(b,m);check('never sent again',b.request() is None and len(b.broker.calls)==1);b.close()

    b=bench({'2026-12-25':answer([]),'2026-12-24':span},left,right)
    first=b.request();check('an empty first answer is a plain failure',first['state']=='FAILED' and not b.item.paused,first)
    second=b.request();check('then the date of the trades, once',(second['state'],[c['date'] for c in b.broker.calls])==('VALIDATED',['2026-12-25','2026-12-24']),b.broker.calls)
    check('the second answer closes the same gap',b.scan()['gaps']==[] and len(b.row()['repaired'])==1);engine(b,json.loads(b.state.db.execute('SELECT manifest FROM publication').fetchone()[0]));b.close()

    b=bench({'2026-12-25':other,'2026-12-24':answer(whole[380:600]+whole[601:920])},left,right)
    states=[b.request()['state'],b.request()['state']]
    check('another night or one missing trade is refused',states==['FAILED','FAILED'] and len(b.scan()['gaps'])==1)
    check('two queries at most',b.request() is None and len(b.broker.calls)==2 and not b.item.paused);b.close()

    late=tape('2026-12-24T23:50:00',1200);b=bench({},late[:400],late[900:])
    check('a gap across midnight is left alone',b.row()['gaps'] and not [c for c in b.gaps.snapshot['candidates'] if c['day']=='2026-12-28'],([{k:v for k,v in c.items() if 'overlap' not in k} for c in b.gaps.snapshot['candidates']],b.row()['gaps']));b.close()

def engine(b,m):
    """The Trading Engine's own reader, when it is on this machine."""
    source=W.parent/'trading-engine/tmf-strategy-web/artifacts/single-engine-20261202_001/daily/w/tmf-strategy-web/scripts'
    if not source.is_dir():return
    sys.path.append(str(source))
    from trading_engine.collector_repair import repaired_bars
    import zstandard
    night=next(s for s in b.calendar.sessions if (s['trading_date'],s['kind'])==('2026-12-28','night'))
    ms=lambda v:int(aware(v).timestamp()*1000)
    bad=[];out=list(repaired_bars({'metadata':b.cfg['metadata_root'],'historical':b.cfg['historical_storage_root']},{'tradingDate':'20261228','kind':'night','contract':'202701','start':ms(night['start']),'end':ms(night['end'])},'TMFA7',zstandard,lambda:None,bad))
    check('Trading Engine accepts the repaired minutes',len(out)==1 and len(out[0][0])==8 and not bad,(bad,[len(o[0]) for o in out]))

if __name__=='__main__':
    service.datetime=Clock;runtime.contract_info=lambda api,code,*a:(object(),code,{'ContractMonth':'202701'})
    main()
    (F/f'result-{NAME}.json').write_text(json.dumps({'at':datetime.now(TPE).isoformat(),'target':NAME,'version':VERSION,'passed':len(results),'checks':results},ensure_ascii=False,indent=1),encoding='utf8')
    print(VERSION,len(results),'checks passed')
