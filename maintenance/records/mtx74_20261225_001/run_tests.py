"""MTX-after-TMF history checks. Usage: run_tests.py work|source|<slot>
No SDK, network, live store or approval. The live ledger is only read, then copied without its event log.
Trades are synthetic. `run_tests.py <slot> --view <ledger copy>` prints what that version reads from a copy."""
import sys,json,copy,shutil,sqlite3,subprocess,tempfile,time,types,atexit
from contextlib import closing
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'work'
R=F/'work' if NAME=='work' else MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]) and '/tmp-' not in str(args[0]).replace('\\','/'):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from concurrent.futures import Future
from datetime import datetime,timedelta,timezone
from independent_collector import VERSION,cli,dashboard_projection as dp,history_budget as hb,schedule,service,state as ledger
from independent_collector.common import aware,canonical,digest,validate_config
from independent_collector.state import State
TPE=timezone(timedelta(hours=8));NOW=aware('2026-12-25T12:00:00+08:00')  # Friday holiday, market closed
CFG=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
if __name__=='__main__':CFG.pop('historical_mtx_floor_date',None)  # r075: days before 2024-07-29 have their own tests, older75

def view(path):
    """What Dashboard, CLI and scheduler read, without the parts that name MTX itself."""
    # A slot carries the calendar binding of its own release folder. All readers here use the same live calendar.
    calendar=cli.effective_calendar(CFG);began=time.perf_counter()
    v=dp.historical(CFG,calendar,dp.read_metadata(path),NOW);ms=(time.perf_counter()-began)*1000
    v['plan'].pop('mtx_enabled');v.pop('observed_at')
    tmf=[r for r in v.pop('requests') if r['product']=='TMF']
    st=ledger.read_state(path,include_review_index=True,include_acquisition=True)
    c=cli.coverage(st['jobs'],None,st['review_index'],CFG,calendar,st);c.pop('MTX_history_enabled')
    v.pop('costs')
    for a in v['archives']:a.update({k:Path(a[k]).parent.name for k in ('db_path','closure')})  # resolved from the program's own folder
    return dict(version=VERSION,view=digest(json.loads(json.dumps(v,default=str))),coverage=digest(json.loads(json.dumps(c,default=str))),
                summary=[v['summary'][k] for k in ('completed_days','processed_eight_days','pending_eight_days','raw_only_days','missing_days')],
                tmf_requests_listed=len(tmf),ms=round(ms))
if '--view' in sys.argv:
    path=Path(sys.argv[3]);out=view(path)
    s=State(path)  # what a start of this version does to such a ledger
    s.recover();rows=s.history_requests()
    e=hb.dynamic_eligibility(cli.effective_calendar(CFG),CFG,NOW,rows,s.jobs()+s.legacy_jobs(),dict(bytes=1000,limit_bytes=524288000,remaining_bytes=524287000),10**12,
        dict(authorized=True,session_state='CONNECTED',writer_safe=True,queue_safe=True,resource_safe=True,usage_at=NOW.timestamp()-10,usage_started_at=NOW.timestamp()-11,repairs=()))
    out.update(blocking=e['blocking_reasons'],queued=e['queued_jobs'],hold=s.history_review());s.close();print(json.dumps(out));raise SystemExit
T=Path(tempfile.mkdtemp(prefix='tmp-',dir=F));atexit.register(shutil.rmtree,T,True)
from independent_collector.closed_nights import NIGHTS
from independent_collector.history_schema import SnapshotFailure
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)

class Clock(datetime):
    @classmethod
    def now(cls,tz=None):return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

def trades(calendar,day,step=60):
    zero=datetime(1970,1,1,tzinfo=TPE);ts=[]
    if day in NIGHTS:spans=[NIGHTS[day][1:]]
    else:spans=sorted((s['start'],s['end']) for s in calendar.sessions if s['trading_date']==day)
    for a,b in spans:
        a,b=(int((aware(v)-zero).total_seconds()) for v in (a,b));ts+=[t*10**9+1000000 for t in range(a,b,step)]
    n=len(ts)
    return dict(ts=ts,close=[20000.0]*n,volume=[1]*n,bid_price=[19999.0]*n,bid_volume=[1]*n,ask_price=[20001.0]*n,ask_volume=[1]*n,tick_type=[1]*n)

class Broker:
    """Stands in for the single Owner. Keeps every history call exactly as Service made it."""
    def __init__(self):
        self.answers={};self.calls=[];self.used=1000;self.limit=524288000
        self.connection='CONNECTED';self.usage_failed=False;self.query_pending=False;self.secrets=()
        self.capture=types.SimpleNamespace(contracts={});self.samples=0;self.sample()
    def sample(self):
        self.usage={'bytes':self.used,'limit_bytes':self.limit,'remaining_bytes':self.limit-self.used,'connections':1}
        self.samples+=1;self.usage_at=NOW.timestamp()-60+self.samples*.1;self.usage_started_at=self.usage_at-.01;return self.usage
    def submit(self,method,*args):
        f=Future()
        if method=='usage':
            self.sample();f.set_result(self.usage);return f
        day,_permit,fence,*extra=args
        fence();contract=extra[4] if len(extra)>4 else 'TMFR1'
        self.calls.append((method,day,contract,extra))
        f.SDK_entry_at=NOW.timestamp();f.SDK_entry_perf_ns=1;f.response_received_at=NOW.isoformat();f.query_elapsed_ms=1.0
        self.used+=5000000;answer=self.answers[contract,day]
        if answer is None:f.response_received_at=None;return f  # never answers
        if isinstance(answer,Exception):f.set_exception(answer)
        else:f.set_result(copy.deepcopy(answer))
        return f

class Bench:
    def __init__(self,name,missing=()):
        self.tmp=T/name;self.tmp.mkdir();self.calendar=cli.effective_calendar(CFG);self.broker=Broker()
        self.cfg={**CFG,'historical_storage_root':str(self.tmp/'history'),'metadata_root':str(self.tmp),'dependency_path':str(W/'runtime/deps')}
        self.state=State(self.tmp/'jobs.sqlite3')
        with self.state.transaction():
            for j in schedule.plan(self.calendar,[],CFG,NOW)['jobs']:
                if j['day'] not in missing:self.state.db.execute("INSERT INTO jobs(product,day,status,acquired,attempts) VALUES('TMF',?,'VALIDATED',1,1)",(j['day'],))
        usage=lambda n:json.dumps({'bytes':n,'limit_bytes':524288000,'remaining_bytes':524288000-n})
        self.state.db.execute("INSERT INTO requests VALUES('old','TMF','2026-12-10','2026-12-10T08:00:00+08:00',?,1,'VALIDATED',?,?,NULL)",(NOW.timestamp()-86400,usage(0),usage(20000000)))
        self.start()
    def start(self):
        self.pool=service.history_pool()
        permit={'source_sha256':'0'*64,'history_download_approved':True,'valid_from':'2026-12-01T00:00:00+08:00','valid_until':'2026-12-31T00:00:00+08:00'}
        self.item=service.Service(self.cfg,permit,self.state,self.broker,self.pool,self.calendar,'TEST')
        self.item.scheduler_context=dict(writer_safe=True,resource_safe=True,resource_capacity_action=None)
    def step(self,at=None):
        self.item.next_schedule_check=0;self.item.history_not_before=0;self.item.last_attempted_schedule=None
        self.item.history_step(at or NOW,10**12)
    def settle(self):
        self.state.db.execute('UPDATE history_budget_observations SET completed_at=?',(self.broker.usage_at-.05,))
        self.state.db.execute('UPDATE requests SET at=at-60');self.state.db.execute('UPDATE history_dispatch SET dispatched_at=dispatched_at-60,sdk_entered_at=sdk_entered_at-60')
    def run(self,product,day,answer='full'):
        contract={'TMF':'TMFR1','MTX':'MXFR1'}[product]
        self.broker.answers[contract,day]=trades(self.calendar,day) if isinstance(answer,str) else answer
        self.step()
        if not self.item.pending:raise AssertionError((self.item.pause_reason,self.item.scheduler_state['blocking_reasons']))
        assert self.item.pending[1]==day and self.broker.calls[-1][2]==contract,(self.item.pending[1],self.broker.calls[-1][:3])
        work=dict(self.item.scheduler_state,seen=self.view())
        self.step()
        if self.item.processing:self.item.processing[1].exception(60);self.step()
        self.settle()
        return dict(self.state.db.execute('SELECT * FROM requests ORDER BY rowid DESC LIMIT 1').fetchone())
    def view(self):self.item.next_schedule_check=0;self.item.refresh_schedule(NOW,10**12,True);return self.item.scheduler_state
    def tmf(self):return digest([list(r) for r in self.state.db.execute('SELECT * FROM jobs ORDER BY product,day')])
    def close(self):self.pool.shutdown();self.state.db.close()

service.datetime=Clock
CAL=cli.effective_calendar(CFG)
MTX=[j['day'] for j in schedule.mtx_plan(CAL,CFG,NOW)]

def configuration():
    check('the new setting is accepted',validate_config(copy.deepcopy(CFG))['historical_products_enabled']==['TMF','MTX'])
    check('the old setting is still accepted',validate_config({**CFG,'historical_products_enabled':['TMF'],'historical_mtx_enabled':False}))
    for name,change in {'flag without product':{'historical_products_enabled':['TMF']},'product without flag':{'historical_mtx_enabled':False},'MTX first':{'historical_products_enabled':['MTX','TMF']},
                        'TX':{'historical_products_enabled':['TMF','TX','MTX'],'historical_tx_enabled':True},'before TMF is complete':{'allow_other_products_before_tmf_completion':True},'text flag':{'historical_mtx_enabled':'true'}}.items():
        try:validate_config({**CFG,**change})
        except ValueError as e:check('refused: '+name,str(e)=='other_products_require_separate_implementation_and_authorization',str(e))
        else:raise AssertionError(name)

def planning():
    tmf={j['day'] for j in schedule.plan(CAL,[],CFG,NOW)['jobs']}
    check('MTX asks for exactly the TMF dates, newest first',set(MTX)==tmf and MTX==sorted(MTX,reverse=True) and MTX[0]=='2026-12-24' and MTX[-1]=='2024-07-29',(len(MTX),len(tmf),MTX[0],MTX[-1]))
    check('587 trading days, two unconfirmed dates and six holiday nights',len(MTX)==595 and set(NIGHTS)<=set(MTX) and hb.mtx_progress([],MTX,CAL.value['quarantined_dates'])['target_days']==587)
    check('nothing is planned when switched off',schedule.mtx_plan(CAL,{**CFG,'historical_mtx_enabled':False},NOW)==[])
    check('MTX never enters the TMF plan',all(j['product']=='TMF' for j in schedule.plan(CAL,[],CFG,NOW)['jobs']))

def order():
    b=Bench('order',missing=('2026-12-23',));item=b.item
    before=b.view()
    check('one missing TMF day comes before any MTX',before['next_candidate']['product']=='TMF' and before['queued_jobs']==1 and before['mtx_history']['queued_days']==595)
    b.run('TMF','2026-12-23');ledger_before=b.tmf();last=item.last_result
    check('TMF answers are still stored as TMF','TMF' in Path(last['final']).parts and last['Product']=='TMF' and last['requested_contract']=='TMFR1' and b.broker.calls[-1][3][2:]==[None])
    row=b.run('MTX','2026-12-24')
    m=json.loads(b.state.db.execute('SELECT manifest FROM publication WHERE id=?',(row['id'],)).fetchone()[0]);final=Path(m['final'])
    check('MTX starts once TMF has nothing left',row['product']=='MTX' and row['state']=='VALIDATED' and m['ValidationStatus']=='VALIDATED')
    check('the first MTX reservation is the fixed estimate',row['reserved_bytes']==hb.MTX_FIRST_ESTIMATE,row['reserved_bytes'])
    check('MTX has its own folder and product name',final.relative_to(b.tmp/'history').parts[:2]==('MTX','R1') and m['Product']=='MTX' and m['requested_contract']=='MXFR1' and (final/'ticks.parquet').is_file())
    check('the TMF day ledger is not touched',b.tmf()==ledger_before and not b.state.db.execute("SELECT 1 FROM jobs WHERE product!='TMF'").fetchone())
    check('an MTX result does not restart the TMF gap scan',item.last_result is last)
    check('the next MTX day uses the measured cost',(b.view()['next_estimated_cost_bytes'],item.scheduler_state['next_candidate_trading_date'])==(10000000,'2026-12-23'),b.view()['next_estimated_cost_bytes'])
    b.state.db.execute("DELETE FROM jobs WHERE day='2026-12-22'")
    b.run('TMF','2026-12-22')
    check('new TMF work goes first again',b.broker.calls[-1][2]=='TMFR1')
    try:b.state.reserve('again','2026-12-24','x',1,{},NOW.timestamp(),method='ticks',product='MTX')
    except RuntimeError as e:check('the ledger refuses a second request for one MTX day',str(e)=='history_work_already_claimed_or_waiting')
    # Many trailing requests must not let the periodic older-work turn pick MTX over TMF.
    b.state.db.execute("DELETE FROM jobs WHERE day='2025-03-03'")
    for i in range(8):
        b.state.db.execute("INSERT INTO requests SELECT 'pad'||?,'TMF','2024-01-01',cycle,at,1,'FAILED',usage_before,NULL,NULL FROM requests WHERE id='old'",(i,))
        assert b.view()['next_candidate']['product']=='TMF'
    check('the periodic older-work turn keeps TMF first',True)
    b.close()

def troubles():
    b=Bench('troubles');item=b.item;tmf=b.tmf()
    tail=trades(b.calendar,'2026-12-24');tail['ts'][-1]=tail['ts'][-1]//(60*10**9)*60*10**9+60*10**9+5*10**6
    row=b.run('MTX','2026-12-24',tail);v=b.view()['mtx_history']
    check('a trade after the close is kept and marked, nothing stops',row['state']=='VALIDATED' and (v['saved_days'],v['partial_days'])==(1,0 if hasattr(schedule,'mtx_night_jobs') else 1) and not item.paused and not b.state.history_review() and b.state.history_item_reviews()==[],v)
    row=b.run('MTX','2026-12-23',{k:[] for k in tail})
    check('an empty answer fails that day only',row['state']=='FAILED' and not item.paused and b.view()['next_candidate_trading_date']=='2026-12-22')
    row=b.run('MTX','2026-12-22',SnapshotFailure('historical_export_failed',{'payload':None,'RawCompleteSDKExport':False,'reasons':['X']}))
    check('a broken export fails that day only',row['state']=='FAILED' and not item.paused and not b.state.history_review(),(row,item.pause_reason))
    check('two failures still continue',b.view()['next_candidate_trading_date']=='2026-12-21' and not item.scheduler_state['mtx_history']['stopped'])
    row=b.run('MTX','2026-12-21',{k:[] for k in tail});v=b.view()
    check('three failures in a row stop MTX',v['mtx_history']['stopped'] and v['next_candidate'] is None and 'mtx_repeated_failure' in v['blocking_reasons'],v['blocking_reasons'])
    n=len(b.broker.calls);b.step();check('no request is sent after the stop',len(b.broker.calls)==n)
    check('TMF records are unchanged by MTX failures',b.tmf()==tmf)
    b.state.db.execute("DELETE FROM jobs WHERE day='2026-12-18'");row=b.run('TMF','2026-12-18')
    check('TMF continues while MTX is stopped',row['state']=='VALIDATED')
    b.close()

def interrupted():
    b=Bench('timeout');item=b.item
    b.broker.answers['MXFR1','2026-12-24']=None;b.step();assert item.pending
    item.pending=(*item.pending[:3],NOW.timestamp()-60,*item.pending[4:]);b.step()
    row=b.state.db.execute("SELECT state FROM requests WHERE product='MTX'").fetchone()
    check('no answer stays unknown and is not repeated',row[0]=='UNKNOWN' and 'unknown_request' in b.view()['blocking_reasons'])
    b.close()
    b=Bench('restart');item=b.item;day='2026-12-24';b.broker.answers['MXFR1',day]=trades(b.calendar,day)
    b.step();b.step();m=item.processing[1].result(60);rid=item.processing[0];b.state.staged(rid,day,m)
    b.pool.shutdown();b.state.db.close()
    b.state=State(b.tmp/'jobs.sqlite3');b.state.recover()
    from independent_collector.history import recover_publications
    got=recover_publications(b.state,b.cfg['historical_storage_root'])
    row=dict(b.state.db.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone())
    check('a restart finishes an answer that was already checked',got==[{'id':rid,'recovered':True}] and row['state']=='VALIDATED' and Path(m['final']).is_dir(),(got,row['state']))
    b.start();v=b.view()
    check('that day counts as saved after the restart',v['mtx_history']['saved_days']==1 and v['next_candidate_trading_date']=='2026-12-23',v['mtx_history'])
    b.close()

def limits():
    b=Bench('limits');MB=1024**2
    def ask(used,now=NOW,jobs=None,**context):
        b.broker.used=used;u=b.broker.sample()
        base=dict(authorized=True,session_state='CONNECTED',writer_safe=True,queue_safe=True,resource_safe=True,usage_at=now.timestamp()-5,usage_started_at=now.timestamp()-6,repairs=())
        return hb.dynamic_eligibility(b.calendar,CFG,now,b.state.history_requests(),b.state.jobs() if jobs is None else jobs,u,10**12,{**base,**context})
    # limit 500 MiB, 50 MiB reserve, 128 MiB kept for TMF, first MTX estimate 64 MiB
    check('MTX runs while enough traffic is left',ask(257*MB)['current_historical_eligibility'])
    low=ask(259*MB)
    check('MTX leaves the last 128 MiB to TMF',not low['current_historical_eligibility'] and low['blocking_reasons']==['mtx_waits_for_tmf_traffic'],low['blocking_reasons'])
    jobs=[j for j in b.state.jobs() if j['day']!='2026-12-24'];tmf=ask(259*MB,jobs=jobs)
    check('TMF may still use what MTX may not',tmf['current_historical_eligibility'] and tmf['next_candidate']['product']=='TMF',tmf['blocking_reasons'])
    live=ask(1000,now=aware('2026-12-24T10:00:00+08:00'))
    check('never during an open session',live['next_candidate'] is None and 'waiting_off_market' in live['blocking_reasons'] and live['mtx_history']['queued_days']==594,(live['blocking_reasons'],live['mtx_history']))
    busy=ask(1000,resource_safe=False)
    check('archive or gap scan still blocks MTX',not busy['current_historical_eligibility'])
    rows=b.state.history_requests();u=lambda n:json.dumps(dict(bytes=n,limit_bytes=524288000,remaining_bytes=524288000-n))
    extra=[dict(rows[0],id='m',product='MTX',usage_before=u(0),usage_after=u(90*MB))]
    check('MTX cost never changes a TMF estimate',hb.cost_samples(rows+extra)==hb.cost_samples(rows) and len(hb.cost_samples(rows+extra,'MTX'))==1)
    b.close()

def sdk_boundary():
    from independent_collector.owner import Owner
    asked=[]
    api=types.SimpleNamespace(contracts=types.SimpleNamespace(get=lambda c:'contract:'+c),ticks=lambda **k:asked.append(k))
    o=object.__new__(Owner)
    from independent_collector.owner import UsageReading
    o.reading=UsageReading(dict(bytes=0,limit_bytes=524288000,remaining_bytes=524288000),time.time(),None,False);o.__dict__.update(api=api,sdk=types.SimpleNamespace(TicksQueryType=types.SimpleNamespace(AllDay='AllDay')),query_pending=False,
        progress=dict(usage_validated=True,history_requests_sent=0,history_callbacks=0),require_resources=lambda:None)
    permit={'history_download_approved':True}
    o.ticks('2026-12-24',permit,lambda:None,None,5,None,None,'MXFR1',future=Future())
    check('the broker is asked for the MTX continuous contract',(asked[0]['contract'],asked[0]['date'],asked[0]['query_type'])==('contract:MXFR1','2026-12-24','AllDay'),asked)
    o.query_pending=False;o.ticks('2026-12-24',permit,lambda:None,None,5,future=Future())
    check('TMF requests are unchanged',asked[1]['contract']=='contract:TMFR1')
    for bad in ('TXFR1','MXFA7'):
        o.query_pending=False
        try:o.ticks('2026-12-24',permit,lambda:None,None,5,None,None,bad,future=Future())
        except RuntimeError as e:check('no other contract: '+bad,str(e)=='history_contract_not_authorized' and len(asked)==2)

def real_ledger():
    """The real ledger with all 595 MTX answers added must read exactly as without them, in r073 too."""
    live=Path(CFG['metadata_root'])/'jobs.sqlite3';base=T/'base.sqlite3'
    with closing(sqlite3.connect(live.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(base)) as out:
        src.execute('BEGIN');later=[]
        for kind,name,sql in src.execute('SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL').fetchall():
            if name.startswith('sqlite_'):continue
            if kind!='table':later.append(sql);continue
            out.execute(sql)
            if name in ('evidence','capture_coverage_index'):continue
            cur=src.execute(f'SELECT * FROM "{name}"');out.executemany(f'INSERT INTO "{name}" VALUES({",".join("?"*len(cur.description))})',cur)
        # MTX is live since r074. Start from the TMF part as it was on NOW, as these checks assume.
        for t,k in (('history_dispatch','request_id'),('history_budget_observations','request_id'),('publication','id')):out.execute(f"DELETE FROM {t} WHERE {k} IN (SELECT id FROM requests WHERE product!='TMF' OR day>'2026-12-25')")
        out.execute("DELETE FROM requests WHERE product!='TMF' OR day>'2026-12-25'");out.execute("DELETE FROM jobs WHERE day>'2026-12-25'")
        for sql in later:out.execute(sql)
        out.commit()
    full=T/'full.sqlite3';shutil.copyfile(base,full)
    with closing(sqlite3.connect(full)) as db:
        db.row_factory=sqlite3.Row
        sample=db.execute("""SELECT r.*,p.manifest,d.dispatched_at,d.sdk_entered_at,d.response_at FROM requests r JOIN publication p ON p.id=r.id JOIN history_dispatch d ON d.request_id=r.id
            WHERE d.work_key='all_day:TMF:'||r.day AND p.state='COMMITTED' ORDER BY length(p.manifest) DESC LIMIT 1""").fetchone()
        for i,day in enumerate(sorted(MTX,reverse=True)):
            rid=f'{i:032x}';m={**json.loads(sample['manifest']),'Product':'MTX','requested_contract':'MXFR1','request_id':rid,'OfficialTradingDate':day,'requested_date':day,'ValidationStatus':'PARTIAL' if i%4==0 else 'VALIDATED'}
            db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?)',(rid,'MTX',day,sample['cycle'],sample['at']+i,sample['reserved_bytes'],'VALIDATED',sample['usage_before'],sample['usage_after'],None))
            db.execute('INSERT INTO history_dispatch(request_id,method,dispatched_at,work_key,sdk_entered_at,response_at) VALUES(?,?,?,?,?,?)',(rid,'ticks',sample['dispatched_at'],'all_day:MTX:'+day,sample['sdk_entered_at'],sample['response_at']))
            db.execute('INSERT INTO publication VALUES(?,?,?,?)',(rid,day,'COMMITTED',canonical(m).decode()))
            db.execute('INSERT INTO history_budget_observations VALUES(?,?,?,NULL,?)',(rid,sample['at'],'publication_commit','{}'))
        db.commit()
    def read(name,path):
        out=T/f'{Path(name).name}-{path.name}';shutil.copyfile(path,out)
        r=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(F/'run_tests.py'),name,'--view',str(out)],capture_output=True,text=True,encoding='utf-8')
        if r.returncode:raise AssertionError((name,path.name,r.stderr[-1500:]))
        return json.loads(r.stdout)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as pool:old,new,old_full,new_full=pool.map(lambda a:read(*a),(('r073',base),(NAME,base),('r073',full),(NAME,full)))
    print(json.dumps([old,new,old_full,new_full]),flush=True)
    same=lambda a,b:all(a[k]==b[k] for k in ('view','coverage','summary'))
    check('this version reads TMF history exactly as r073 does',same(old,new) and new['summary'][0]==new['summary'][1],(old,new))
    check('595 MTX days change nothing in the TMF history',same(new,new_full),(new,new_full))
    check('r073 can still read and run a ledger with MTX days',same(old,old_full) and old_full['blocking']==old['blocking'] and old_full['hold'] is None,(old,old_full))
    check('MTX is offered on the real ledger, and finished when done',new['queued']==0 and 'no_eligible_TMF_date' not in new['blocking'] and 'no_eligible_TMF_date' in new_full['blocking'],(new,new_full))
    s=State(full)
    try:
        began=time.perf_counter();rows=s.history_requests();p=hb.mtx_progress(rows,MTX,CAL.value['quarantined_dates']);ms=(time.perf_counter()-began)*1000
    finally:s.close()
    check('progress counts 587 trading days',(p['target_days'],p['saved_days'],p['queued_days'],p['stopped'])==(587,587,0,False),p)
    print('ledger scan with 1,200 requests',round(ms),'ms');check('the five-second schedule check stays cheap',ms<250,ms)

PARTS=(configuration,planning,order,troubles,interrupted,limits,sdk_boundary,real_ledger)
if __name__=='__main__':
    if len(sys.argv)>2:
        next(p for p in PARTS if p.__name__==sys.argv[2])();print(json.dumps(results));raise SystemExit
    # The parts share nothing, so each gets its own process. Four at a time.
    from concurrent.futures import ThreadPoolExecutor
    def part(p):return subprocess.run([sys.executable,'-I','-B','-X','utf8',str(F/'run_tests.py'),NAME,p.__name__],capture_output=True,text=True,encoding='utf-8')
    with ThreadPoolExecutor(4) as pool:done=list(pool.map(part,PARTS))
    failed=[(p.__name__,r.stderr[-1500:]) for p,r in zip(PARTS,done) if r.returncode]
    for name,error in failed:print('FAILED',name,error)
    if failed:raise SystemExit(1)
    for p,r in zip(PARTS,done):
        *notes,last=r.stdout.strip().splitlines();results+=json.loads(last);print(p.__name__,len(json.loads(last)),*notes)
    (F/f'result-{NAME}.json').write_text(json.dumps(dict(version=VERSION,passed=len(results),checks=results),ensure_ascii=False,indent=1),encoding='utf-8')
    print(VERSION,len(results),'passed')
