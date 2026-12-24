"""Isolated checks for the r065 fixes. No SDK, network, live store or approval.
Usage: run_tests.py source|<slot>. Running it on slot r064 must reproduce the old defects."""
import sys,json,sqlite3,tempfile,time,os,types,hashlib
from pathlib import Path
F=Path(__file__).resolve().parent
MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo') :raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and not str(args[0]).replace('file:///','').replace('\\','/').startswith(F.as_posix()):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from independent_collector import VERSION,history_budget,gap_coverage,service
from independent_collector.common import Calendar,digest,aware
from independent_collector.state import State
from independent_collector.calendar_manager import bound_capture_calendar
from independent_collector.capture.ingress import Ingress
from independent_collector.capture.storage import CaptureStore
from independent_collector.capture.recovery import assign_fifo,save_emergency,recover_emergency
from independent_collector.archive_maintenance import ArchiveMaintenance
from independent_collector.sqlite_archive import archive_sqlite
NEW=int(VERSION[-3:])>=65
TPE=timezone(timedelta(hours=8))
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append({'check':name,**({'detail':detail} if detail is not None else {})})

def official():
    def row(day,kind,start,end):return {'trading_date':day,'kind':kind,'start':start+':00+08:00','end':end+':00+08:00','session_id':f'TX-{day}-{kind}'}
    value=Calendar({'version':'SYNTHETIC','sessions':[
        row('2026-12-22','day','2026-12-22T08:45','2026-12-22T13:45'),
        row('2026-12-23','night','2026-12-22T15:00','2026-12-23T05:00'),
        row('2026-12-23','day','2026-12-23T08:45','2026-12-23T13:45'),
        row('2026-12-24','night','2026-12-23T15:00','2026-12-24T05:00'),
        row('2026-12-24','day','2026-12-24T08:45','2026-12-24T13:45')]})
    value.sha256='0'*64
    return value
CODES={'MXFA7':'MTX','TMFA7':'TMF','TXFA7':'TX'}
CONTRACTS={k:{'Product':v,'ContractMonth':'202701','SubscriptionAlias':None} for k,v in CODES.items()}
class Feed:
    """Synthetic callbacks through the real ingress and the real store."""
    def __init__(self,path,run,calendar=None,mode='test_fixture'):
        self.ingress=Ingress(20000,mode,run_id=run,sdk_version='x')
        self.store=CaptureStore(path,run,mode,CONTRACTS,calendar);self.total={}
    def tick(self,code,at,price=20000):
        n=self.total[code]=self.total.get(code,0)+1
        self.ingress.capture('Tick',None,{'code':code,'datetime':at,'close':price,'volume':1,'total_volume':n,'tick_type':1,'simtrade':False})
    def book(self,code,at,price=20000):
        self.ingress.capture('BidAsk',None,{'code':code,'datetime':at,'simtrade':False,**{k:[price]*5 for k in ('bid_price','ask_price','bid_volume','ask_volume')}})
    def take(self,n=256):return assign_fifo(self.ingress.take_batch(n,.01),self.store.last_sequence)
    def commit(self,n=256):
        while self.ingress.stats()['QueueDepth']:
            batch=self.take(n);self.ingress.assigned(batch);self.store.append_batch(batch);self.ingress.committed(batch)
def records(store):return [json.loads(r[0]) for r in store.db.execute('SELECT record_json FROM events ORDER BY id')]

def calendar_labels(tmp):
    cal=official();cal.uncertain_after=aware('2026-12-23T12:00:00+08:00')
    feed=Feed(tmp/'c.sqlite3','CAL',bound_capture_calendar(cal))
    for at in ('2026-12-23T11:00:00','2026-12-23T12:30:00','2026-12-23T14:20:00'):feed.tick('TMFA7',at)
    feed.commit();before,held,closed=records(feed.store);feed.store.close()
    check('label before the review is unchanged',before['TradingDate']=='2026-12-23' and 'calendar_review_pending' not in before['DataQualityFlags'])
    if NEW:check('pending review keeps the label and marks it',(held['TradingDate'],held['SessionKind'])==('2026-12-23','day') and 'calendar_review_pending' in held['DataQualityFlags'])
    else:check('old: pending review loses the label',held['TradingDate'] is None)
    check('time outside every session stays unlabelled',closed['TradingDate'] is None and 'calendar_review_pending' not in closed['DataQualityFlags'])
    check('history calendar still refuses the held time',cal.resolve(aware('2026-12-23T12:30:00+08:00')) is None and not gap_coverage.session_scope(cal,aware('2026-12-23T12:30:00+08:00')))

USAGE={'bytes':1000,'limit_bytes':524288000,'remaining_bytes':524287000,'connections':1}
CYCLE='2026-12-23T08:00:00+08:00'
def dispatched(state,rid,day,response=True):
    now=time.time();state.ensure(day);state.reserve(rid,day,CYCLE,1000000,USAGE,now,method='ticks')
    State.fence_history(state.path,rid,now,'2026-12-23',True)
    state.observe_history_sdk(rid,now,'2026-12-23T01:00:01+00:00' if response else None)
def unknown(state):return history_budget.cycle_budget(USAGE,state.history_requests(),CYCLE,time.time())['unknown_requests']
def ledger(tmp):
    state=State(tmp/'jobs.sqlite3');dispatched(state,'a','2026-12-01')
    state.fail('a','history_response_persistence_failed',time.time(),60,0,review=None)
    if not NEW:
        state.recover();state.db.close();state=State(tmp/'jobs.sqlite3')
        check('old: answered local failure blocks history forever',unknown(state)==1);state.db.close();return
    row=state.history_requests()[0]
    check('answered local failure is recorded, not unknown',(row['state'],row['budget_origin'])==('FAILED','local_failure_without_receipt') and not unknown(state))
    start=time.time()+1;rows=state.history_requests()
    state.release_observed(rows,CYCLE,USAGE,start-3600,start-3599,start);check('an earlier usage sample releases nothing',not state.history_requests()[0]['budget_released'])
    state.release_observed(rows,CYCLE,USAGE,start,start+1,start+1);check('the next usage sample releases the hold',state.history_requests()[0]['budget_released']==1)
    try:state.reserve('b','2026-12-01',CYCLE,1,USAGE,time.time(),method='ticks')
    except RuntimeError as error:check('the same work can never be sent again',str(error)=='history_work_already_claimed_or_waiting')
    else:raise AssertionError('resent')
    dispatched(state,'c','2026-12-02',response=False)
    state.fail('c','history_sdk_completion_unknown',time.time(),60,0,unknown=True)
    state.recover();state.db.close();state=State(tmp/'jobs.sqlite3')
    rows={r['id']:r for r in state.history_requests()}
    check('a request with no answer stays UNKNOWN and blocking after restart',rows['c']['state']=='UNKNOWN' and rows['c']['budget_origin'] is None and unknown(state)==1)
    state.db.close()
    old=State(tmp/'old.sqlite3');dispatched(old,'z','2026-12-01')
    old.db.execute("UPDATE requests SET state='FAILED',reason='crash' WHERE id='z'");old.db.close();old=State(tmp/'old.sqlite3')
    check('a restart settles an older answered failure',unknown(old)==0 and old.history_requests()[0]['budget_origin']=='local_failure_without_receipt');old.db.close()

def history_service(tmp):
    if not NEW:return
    state=State(tmp/'jobs.sqlite3');cfg={'history_accounting':history_budget.DYNAMIC,'historical_storage_root':str(tmp/'history'),'historical_retry_backoff':60,'metadata_root':str(tmp)}
    item=service.Service(cfg,{'source_sha256':'0'*64},state,types.SimpleNamespace(),service.history_pool(),official(),'TEST')
    item.refresh_schedule=lambda *args:None
    try:item.pool.submit(os._exit,1).result()
    except BrokenProcessPool:pass
    dead=item.pool;check('a dead history worker is replaced and the work resubmitted',item.submit_work(abs,-3).result()==3 and item.pool is not dead)
    def lose(rid,day):
        dispatched(state,rid,day);work=Future();work.set_exception(BrokenProcessPool('worker lost'))
        item.processing=(rid,work,{});item.history_step(datetime.now(timezone.utc),10**12)
    lose('a','2026-12-01');check('one lost result does not stop other history work',not item.paused and not state.history_review() and item.pause_reason=='history_local_failure_recorded')
    lose('b','2026-12-02');check('two lost results in a row pause history',item.paused and item.pause_reason=='history_local_failure_repeated' and not unknown(state))
    kept=service.Service(cfg,{'source_sha256':'0'*64},state,types.SimpleNamespace(),item.pool,official(),'TEST');kept.refresh_schedule=lambda *args:None
    dispatched(state,'d','2026-12-03');folder=tmp/'history/.staging/d';folder.mkdir(parents=True)
    (folder/'validation_failure.json').write_text(json.dumps({'status':'FAILED','reason':'x','request':{'request_id':'d','requested_date':'2026-12-03','fetched_at':'2026-12-23T01:00:01+00:00'}}))
    work=Future();work.set_exception(ValueError('content'));kept.processing=('d',work,{});kept.history_step(datetime.now(timezone.utc),10**12)
    check('a preserved validation failure still needs review',kept.paused and state.history_review()['reason']=='validation_or_publication_boundary' and not kept.local_losses)
    item.pool.shutdown();state.db.close()

def storage(tmp):
    def fill(feed,start,count):
        for i in range(start,start+count):
            code=list(CODES)[i%3];at=f'2026-12-23T09:{i//60%60:02d}:{i%60:02d}'
            feed.book(code,at,20000+i%7) if i%2 else feed.tick(code,at,20000+i%5)
    feed=Feed(tmp/'s.sqlite3','S',bound_capture_calendar(official()));fill(feed,0,4000);feed.commit()
    size=feed.store.db.execute('SELECT length(state_json) FROM capture_state').fetchone()[0]
    live=feed.store.recent;binding=feed.store.recovery_binding()
    fill(feed,3960,40);tail=feed.take(40);expected=feed.store;feed.store.close(clean=False)
    if NEW:check('checkpoint no longer carries the duplicate window',size<20000,size)
    else:check('old: every commit rewrites the duplicate window',size>100000,size)
    again=CaptureStore(tmp/'s.sqlite3','S','test_fixture',CONTRACTS,bound_capture_calendar(official()),resume=True)
    check('reopen restores the exact duplicate window and position',again.recent==live and (again.last_sequence,again.tip)==(expected.last_sequence,expected.tip))
    again.append_batch(tail);rows=records(again)[-40:]
    check('duplicates are still flagged after a reopen',all('possible_duplicate_payload_not_dropped' in r['DataQualityFlags'] for r in rows if r['QuoteType']=='BidAsk'),len(rows))
    commit=again._commit
    def lost_ack():commit();raise sqlite3.OperationalError('ack lost')
    feed2=[replace(e,local_sequence=e.local_sequence+40,callback_entry_sequence=e.callback_entry_sequence+40) for e in tail]
    again._commit=lost_ack;again.append_batch(feed2);again._commit=commit
    check('a commit confirmed after an error keeps the window',again.last_batch_outcome=='COMMITTED_CONFIRMED_AFTER_ERROR' and again.recent==again._recent_from_events() if NEW else True)
    again.close()

def emergency(tmp):
    feed=Feed(tmp/'e.sqlite3','E')
    for i in range(30):feed.tick('TMFA7',f'2026-12-23T09:00:{i:02d}')
    feed.commit(20);bound=feed.store.recovery_binding()
    for i in range(30,40):feed.tick('TMFA7',f'2026-12-23T09:00:{i:02d}')
    pending=feed.ingress.take_batch(50,.01);feed.store.close(clean=False)
    counters=dict(feed.ingress.stats());counters.update(QueueDepth=0,WriterInFlight=0,UncommittedEvents=len(pending))
    save_emergency(tmp/'e.json',pending,counters,database_binding=bound)
    done=recover_emergency(tmp/'e.sqlite3',tmp/'e.json',expected_run_id='E',expected_database_id=bound['DatabaseId'])
    check('emergency recovery still commits the exact tail',done['accepted_conservation'] and done['audit']['NewlyCommitted']==10)

def scan_order(tmp):
    root=tmp/'live/ACTIVE';root.mkdir(parents=True);cal=official()
    feed=Feed(root/'capture.sqlite3','ACTIVE',bound_capture_calendar(cal),'live')
    for start in ('2026-12-23T09:00:00','2026-12-23T15:10:00'):
        at=datetime.fromisoformat(start);feed.total.clear()
        for i in range(300):
            for code in CODES:feed.tick(code,(at+timedelta(seconds=i)).isoformat())
            if i in (0,299):
                for code in CODES:feed.book(code,(at+timedelta(seconds=i)).isoformat())
    feed.commit()
    feed.store.db.execute("UPDATE runs SET started_at='2026-12-23T00:30:00+00:00'")
    limit=gap_coverage.MAX_SCAN_TICKS;gap_coverage.MAX_SCAN_TICKS=700
    cfg={'live_channels':['Tick','BidAsk'],'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'historical_storage_root':str(tmp/'history')}
    shot=gap_coverage.observe(cfg,cal,aware('2026-12-23T15:30:00+08:00'),root/'capture.sqlite3',[],CONTRACTS,[],[])
    gap_coverage.MAX_SCAN_TICKS=limit;feed.store.close(clean=False)
    seen={(r['scope']['product'],r['scope']['day'],r['scope']['session'],r['scope']['channel']):r['quality'] for r in shot['rows']}
    tmf=[seen.get(('TMF',*s,'Tick')) for s in (('2026-12-24','night'),('2026-12-23','day'))]
    if NEW:check('TMF ticks of both sessions are read before the shared budget ends',tmf==['observed_prefix']*2,tmf)
    else:check('old: another product starves TMF ticks',tmf!=['observed_prefix']*2,tmf)
    check('the other products report unknown, never complete','unknown' in [v for k,v in seen.items() if k[0]!='TMF' and k[3]=='Tick'])
    check('quote edges of all products are still observed',all(v=='observed_prefix' for k,v in seen.items() if k[3]=='BidAsk' and k[1:3]!=('2026-12-23','night')))

def retention(tmp):
    policy=json.loads((R/'RETENTION_POLICY.json').read_bytes());allowed=policy['AllowedCollectorSourceSHA256']
    if not NEW:check('old: only the 12/07 source may be released',len(allowed)==1);return
    installed=json.loads((W/'releases/IMDC-001-r063/SOURCE_MANIFEST.json').read_bytes())['source_sha256']
    check('policy keeps every other condition',{k:policy[k] for k in ('KeepLatestClosedCopies','MinimumClosedAgeHours','DArchivePermanentRetention','RequiresDurableRegistrationAndFullRestore','DeploymentApproved')}
          =={'KeepLatestClosedCopies':1,'MinimumClosedAgeHours':24,'DArchivePermanentRetention':True,'RequiresDurableRegistrationAndFullRestore':True,'DeploymentApproved':False})
    check('policy lists exact sources including the installed one',installed in allowed and all(len(h)==64 for h in allowed) and len(set(allowed))==len(allowed),len(allowed))
    if NAME!='source':
        own=json.loads((R/'SOURCE_MANIFEST.json').read_bytes())['source_sha256']
        check('policy covers this release too',own in allowed)
    cfg={'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'metadata_root':str(tmp/'metadata'),'historical_minimum_free_bytes':0,
         'retention_policy_path':str(R/'RETENTION_POLICY.json'),'dependency_path':str(W/'runtime/deps'),'long_term_capacity':{'C_work_low_bytes':0}}
    (tmp/'metadata').mkdir();state=State(tmp/'metadata/jobs.sqlite3');now=datetime.now(timezone.utc)
    cases={'NEWER':(allowed[-2],48),'FOREIGN':('f'*64,48),'DAMAGED':(allowed[5],48),'YOUNG':(installed,2),'LATEST':(installed,48)}
    for run,(source,hours) in cases.items():
        folder=tmp/'live'/run;folder.mkdir(parents=True);feed=Feed(folder/'capture.sqlite3',run)
        feed.tick('TMFA7','2026-12-23T09:00:00');feed.commit();feed.store.close()
        closure=folder/'collector_closure.json'
        closure.write_text(json.dumps({'writer_closed':True,'unknown_tail':False,'CaptureRunId':run,'DatabaseId':feed.store.binding['DatabaseId'],
            'ClosedAt':(now-timedelta(hours=hours)).isoformat(),'CollectorSourceSHA256':source,'capture':{'complete':True,'counters':feed.ingress.stats()}}))
        m=archive_sqlite(folder/'capture.sqlite3',closure,tmp/'live',tmp/'archive',minimum_free_bytes=0,dependencies=cfg['dependency_path'])
        state.db.execute("INSERT INTO archives VALUES(?,?,?,'VALIDATED',?)",(run,str(folder/'capture.sqlite3'),str(closure),json.dumps(m)))
    packed=tmp/'archive/DAMAGED/capture.sqlite3.zst';packed.write_bytes(packed.read_bytes()[:-1]+b'x')
    worker=ArchiveMaintenance(cfg,state,'TEST');end=time.monotonic()+60
    while time.monotonic()<end and not worker.retention_scan['complete']:
        worker.next_check=0;worker.poll(window=True,live_safe=True,free_bytes=10**12,resource_snapshot={'latest':{'C_work_bytes':10**12}});time.sleep(.05)
    worker.pool.shutdown()
    left={run for run in cases if (tmp/'live'/run/'capture.sqlite3').exists()}
    check('only the newer, aged, verified copy is released',left==set(cases)-{'NEWER'},sorted(left))
    check('its D archive and ledger remain',(tmp/'archive/NEWER/capture.sqlite3.zst').is_file() and state.db.execute("SELECT status FROM archives WHERE run_id='NEWER'").fetchone()[0]=='VALIDATED_C_RELEASED')
    reasons=[json.loads(r[0])['reason'] for r in state.db.execute("SELECT value FROM evidence WHERE kind='live_archive_or_retention_failure'")]
    check('damaged archive and young copy are refused',sorted(reasons)==['archive_compressed_hash_mismatch','retention_C_age_not_qualified'],reasons)
    state.db.close()

def write_cost(tmp):
    import psutil
    feed=Feed(tmp/'w.sqlite3','W')
    def fill(n):
        for i in range(n):feed.book(list(CODES)[i%3],'2026-12-23T09:00:00',20000+feed.store.last_sequence+i)
    fill(4000);feed.commit();process=psutil.Process();before=process.io_counters().write_bytes;start=time.perf_counter()
    for _ in range(500):fill(4);feed.commit(4)
    elapsed=time.perf_counter()-start;written=process.io_counters().write_bytes-before;feed.store.close()
    check('write cost at four events per commit',written>0,{'bytes_per_event':written//2000,'ms_per_event':round(elapsed*1000/2000,3)})

if __name__=='__main__':
    for test in (calendar_labels,ledger,history_service,storage,emergency,scan_order,retention,write_cost):
        with tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True) as folder:test(Path(folder))
        print('ok',test.__name__,flush=True)
    out={'at':datetime.now(TPE).isoformat(),'target':NAME,'version':VERSION,'passed':len(results),'checks':results,'SDK_calls':0,'network':0,'live_writes':0}
    (F/f'result-{NAME}.json').write_text(json.dumps(out,ensure_ascii=False,indent=1),encoding='utf8')
    print(VERSION,len(results),'checks passed',results[-1]['detail'])
