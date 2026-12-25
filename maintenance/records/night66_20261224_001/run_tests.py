"""Isolated checks for the six holiday-dated nights. No SDK, network, live store or approval.
Usage: run_tests.py source|<slot>. The official calendar is read only. All trades are synthetic."""
import sys,json,tempfile,types,copy
from pathlib import Path
F=Path(__file__).resolve().parent
MT=F.parents[1];W=MT.parent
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
from independent_collector import VERSION,service,schedule,cli
from independent_collector.common import calendar_from_config,aware
from independent_collector.state import State
TPE=timezone(timedelta(hours=8));NOW=aware('2026-12-12T12:00:00+08:00')  # a closed Saturday
CFG=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
CFG.update(historical_mtx_enabled=False,historical_products_enabled=['TMF'])  # TMF rules only. MTX after TMF is covered by mtx74.
SIX={'2026-01-01':'2026-01-02','2026-02-12':'2026-02-23','2026-02-27':'2026-03-02',
     '2026-04-03':'2026-04-07','2026-05-01':'2026-05-04','2026-06-19':'2026-06-22'}
CLOSED_NIGHT='closed_night_civil_date'
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append({'check':name,**({'detail':detail} if detail is not None else {})})

class Clock(datetime):
    @classmethod
    def now(cls,tz=None):return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

def trades(first,last,step=20):
    """Taipei wall time as the supplier encodes it, one synthetic trade per step."""
    zero=datetime(1970,1,1,tzinfo=TPE);a,b=(int((aware(v)-zero).total_seconds()) for v in (first,last))
    ts=[t*10**9+1000000 for t in range(a,b,step)];n=len(ts)
    return dict(ts=ts,close=[20000.0]*n,volume=[1]*n,bid_price=[19999.0]*n,bid_volume=[1]*n,ask_price=[20001.0]*n,ask_volume=[1]*n,tick_type=[1]*n)

class Broker:
    """Stands in for the single Owner. Counts every history call."""
    def __init__(self,answers):
        self.answers=answers;self.calls=[];self.used=1000
        self.connection='CONNECTED';self.usage_failed=False;self.query_pending=False;self.secrets=()
        self.capture=types.SimpleNamespace(contracts={});self.sample()
    def sample(self):
        self.usage={'bytes':self.used,'limit_bytes':524288000,'remaining_bytes':524288000-self.used,'connections':1}
        self.samples=getattr(self,'samples',0)+1;self.usage_at=NOW.timestamp()-60+self.samples*.1;self.usage_started_at=self.usage_at-.01;return self.usage
    def submit(self,method,*args):
        f=Future()
        if method=='usage':
            self.sample()
            f.set_result(self.usage);return f
        day,_permit,fence,*extra=args
        fence();self.calls.append((method,day,[x for x in extra if x and not isinstance(x,int)]))
        f.SDK_entry_at=NOW.timestamp();f.SDK_entry_perf_ns=1;f.response_received_at=NOW.isoformat();f.query_elapsed_ms=1.0
        self.used+=20000000;f.set_result(copy.deepcopy(self.answers[day]));return f

def planned(calendar,jobs=(),now=NOW,**changes):
    return [j for j in schedule.plan(calendar,list(jobs),{**CFG,**changes},now)['jobs'] if j['priority_name']==CLOSED_NIGHT]

def job(day,**changes):
    return dict(product='TMF',day=day,status='PENDING',acquired=0,attempts=0,next_retry=0,reason=None,manifest=None,generation='hist_v2',**{})|changes

def planning():
    calendar=calendar_from_config(CFG)
    if int(VERSION[-3:])<66:
        check('old: the six civil dates are never requested',not set(SIX)&{j['day'] for j in schedule.plan(calendar,[],CFG,NOW)['jobs']});return
    from independent_collector.closed_nights import NIGHTS,scope,official_day
    check('exactly the six reviewed dates',{k:v[0] for k,v in NIGHTS.items()}==SIX)
    check('each date matches one official night and is not a trading date',all(scope(calendar,d)['day']==o and d not in calendar.dates for d,o in SIX.items()))
    plans=planned(calendar)
    check('each is planned once, whole day, continuous contract',sorted(j['day'] for j in plans)==sorted(SIX) and all(j['requested_contract']=='TMFR1' and 'repair' not in j for j in plans))
    others=[j['day'] for j in schedule.plan(calendar,[],CFG,NOW)['jobs'] if j['priority_name']!=CLOSED_NIGHT]
    check('no other holiday is added',all(d[:4] in ('2024','2025') or d in calendar.dates for d in others))
    total=schedule.plan(calendar,[],CFG,NOW)
    check('the official-day denominator is unchanged',total['known_calendar_target_count']==len(set(others)))
    for name,done in (('answered',job('2026-01-01',status='VALIDATED',acquired=1,attempts=1)),('partial',job('2026-01-01',status='PARTIAL',acquired=1,attempts=1)),
                      ('failed',job('2026-01-01',status='FAILED',attempts=1,next_retry=1e30)),('unknown',job('2026-01-01',status='UNKNOWN',attempts=1))):
        check('never asked again after '+name,'2026-01-01' not in {j['day'] for j in planned(calendar,[done])})
    check('not before the night has closed','2026-06-19' not in {j['day'] for j in planned(calendar,now=aware('2026-06-19T04:00:00+08:00'))})
    changed=calendar_from_config(CFG)
    for s in changed.sessions:
        if (s['trading_date'],s['kind'])==('2026-01-02','night'):s['end']='2026-01-01T04:00:00+08:00'
    check('a calendar that disagrees stops only that date',{j['day'] for j in planned(changed)}==set(SIX)-{'2026-01-01'})
    held=calendar_from_config(CFG);held.value={**held.value,'quarantined_dates':[*held.value.get('quarantined_dates',[]),'2026-03-02']}
    check('a quarantined trading date is not queried',{j['day'] for j in planned(held)}==set(SIX)-{'2026-02-27'})
    check('ordinary dates keep their own identity',official_day('2026-01-02')=='2026-01-02')

class Bench:
    def __init__(self,tmp,answers):
        self.state=State(tmp/'jobs.sqlite3');self.calendar=calendar_from_config(CFG);self.broker=Broker(answers)
        cfg={**CFG,'historical_storage_root':str(tmp/'history'),'metadata_root':str(tmp),'dependency_path':str(W/'runtime/deps')}
        self.cfg=cfg;self.pool=service.history_pool()
        permit={'source_sha256':'0'*64,'history_download_approved':True,'valid_from':'2026-12-01T00:00:00+08:00','valid_until':'2026-12-31T00:00:00+08:00'}
        self.item=service.Service(cfg,permit,self.state,self.broker,self.pool,self.calendar,'TEST')
        self.item.scheduler_context=dict(writer_safe=True,resource_safe=True,resource_capacity_action=None)
        # Every ordinary date is already present, so only the six may be offered.
        with self.state.transaction():
            for d in {j['day'] for j in schedule.plan(self.calendar,[],CFG,NOW)['jobs']}-set(SIX):
                self.state.db.execute("INSERT INTO jobs(product,day,status,acquired,attempts) VALUES('TMF',?,'VALIDATED',1,1)",(d,))
        # One earlier measured whole-day response, the basis for the ordinary cost estimate.
        usage=lambda n:json.dumps({'bytes':n,'limit_bytes':524288000,'remaining_bytes':524288000-n})
        self.state.db.execute("INSERT INTO requests VALUES('old','TMF','2026-06-10','2026-12-10T08:00:00+08:00',?,1,'VALIDATED',?,?,NULL)",
                              (NOW.timestamp()-86400,usage(0),usage(20000000)))
    def step(self):
        self.item.next_schedule_check=0;self.item.history_not_before=0;self.item.last_attempted_schedule=None
        self.item.history_step(NOW,10**12)
    def run(self,day):
        """One full request through planning, ledger, fence, worker, publication and commit."""
        self.step()
        if not self.item.pending:raise AssertionError((self.item.pause_reason,self.item.scheduler_state))
        assert self.item.pending[1]==day,(self.item.pending[1],day)
        self.step();self.item.processing[1].exception(60);self.step()
        # Next account sample after completion settles the estimate, as in service.
        self.state.db.execute('UPDATE history_budget_observations SET completed_at=?',(self.broker.usage_at-.05,))
        self.state.db.execute('UPDATE requests SET at=at-60');self.state.db.execute('UPDATE history_dispatch SET dispatched_at=dispatched_at-60')
        return dict(self.state.db.execute("SELECT * FROM jobs WHERE day=?",(day,)).fetchone())
    def close(self):self.pool.shutdown();self.state.db.close()

def requests(tmp):
    if int(VERSION[-3:])<66:return
    order=sorted(SIX,reverse=True)
    from independent_collector.closed_nights import NIGHTS
    full={d:trades(*NIGHTS[d][1:]) for d in SIX}
    answers=dict(full)
    answers[order[1]]={k:[] for k in full[order[1]]}                                   # nothing filed under the date
    answers[order[2]]=trades('2026-04-01T15:00:00+08:00','2026-04-02T05:00:00+08:00')  # another night instead
    answers[order[3]]=trades(NIGHTS[order[3]][1],'2026-02-27T05:00:01+08:00')          # one trade after the close
    answers[order[3]]['ts'][-1]=answers[order[3]]['ts'][-2]//10**9//60*60*10**9+60*10**9+5000000
    bench=Bench(tmp,answers);item=bench.item
    good=bench.run(order[0]);m=json.loads(good['manifest'])
    check('a complete night is stored and accepted',(good['status'],good['acquired'],m['RequiresOperatorReview'])==('VALIDATED',1,False),m['ReviewReasons'])
    check('the query date is marked as not a trading date',(m['requested_date'],m['MappedOfficialTradingDate'],m['TradingDateSemantics'])==(order[0],SIX[order[0]],'CIVIL_QUERY_DATE_NOT_A_TRADING_DATE'))
    check('contract month and completeness stay unproven',m['ContractVerified'] is False and m['SourceCompleteness']=='UNKNOWN' and m['ActualContract'] is None)
    import pyarrow.parquet as pq
    table=pq.read_table(Path(m['final'])/'ticks.parquet').to_pydict()
    check('every row carries its real trading date and session',set(table['official_trading_date'])=={SIX[order[0]]} and set(table['official_session'])=={'night'} and len(table['ts'])==len(full[order[0]]['ts']))
    check('all 840 minutes are present',len({t//(60*10**9) for t in table['ts']})==840)
    empty=bench.run(order[1])
    check('an empty answer is recorded once and does not stop history',(empty['status'],empty['acquired'])==('FAILED',0) and not item.paused and not bench.state.history_review())
    wrong=bench.run(order[2]);m2=json.loads(wrong['manifest'])
    check('another night is kept but not accepted as this one',wrong['status']=='PARTIAL' and m2['ReviewReasons']==['session_coverage_partial'] and m2['SessionCoverage']['ObservedSessions']==[] and not item.paused)
    tail=bench.run(order[3])
    check('a trade after the close needs review and blocks nothing',tail['status']=='PARTIAL' and not item.paused and not bench.state.history_review())
    for d in order[4:]:check('remaining night '+d,bench.run(d)['status']=='VALIDATED')
    bench.step()
    check('six requests in total, one per date, never repeated',[c[1] for c in bench.broker.calls]==order and item.pending is None and all(c[0]=='ticks' and not c[2] for c in bench.broker.calls),item.pause_reason)
    try:bench.state.reserve('again',order[1],'x',1,{},NOW.timestamp(),method='ticks')
    except RuntimeError as error:check('the ledger itself refuses a repeat',str(error)=='history_work_already_claimed_or_waiting')
    else:raise AssertionError('resent')
    views(bench,order);bench.close()

def views(bench,order):
    """Counting uses the trading date, so a holiday never becomes an extra official day."""
    from independent_collector import dashboard_projection
    jobs=[dict(j) for j in bench.state.jobs()]
    by=[j for j in jobs if j['day'] in SIX]
    base=dict(legacy=[],requests=[],initialized=True,reviews=[],hold=None,item_reviews=[],review_index={},review_sources=(),prior=())
    before=dashboard_projection.historical(bench.cfg,bench.calendar,dict(base,jobs=[j for j in jobs if j['day'] not in SIX]),NOW)
    after=dashboard_projection.historical(bench.cfg,bench.calendar,dict(base,jobs=jobs),NOW)
    check('official day count is unchanged on the dashboard',before['summary']['known_official_days']==after['summary']['known_official_days'],after['summary']['known_official_days'])
    check('no holiday appears as a date of its own',not set(after['rows'])&set(SIX) and set(SIX.values())<=set(after['rows']))
    first=max(SIX);row=after['rows'][SIX[first]]
    check('the night shows under its trading date',row['sessions']['night']['observed'] is True and row['sessions']['night']['declared_rows']==2520,row['sessions'])
    listed=cli.coverage(by,calendar=bench.calendar,cfg=bench.cfg)
    pairs={x['SupplierQueryDate']:x['OfficialTradingDate'] for x in walk(listed) if 'SupplierQueryDate' in x}
    check('the command line shows both dates',pairs==SIX,pairs)
    check('the ledger keeps the original query dates',{j['day'] for j in by}==set(SIX))

def walk(v):
    if isinstance(v,dict):
        yield v
        for x in v.values():yield from walk(x)
    elif isinstance(v,(list,tuple)):
        for x in v:yield from walk(x)

if __name__=='__main__':
    service.datetime=Clock
    planning();print('ok planning',flush=True)
    with tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True) as folder:requests(Path(folder))
    print('ok requests',flush=True)
    out={'at':datetime.now(TPE).isoformat(),'target':NAME,'version':VERSION,'passed':len(results),'checks':results,'SDK_calls':0,'network':0,'live_writes':0}
    (F/f'result-{NAME}.json').write_text(json.dumps(out,ensure_ascii=False,indent=1),encoding='utf8')
    print(VERSION,len(results),'checks passed')