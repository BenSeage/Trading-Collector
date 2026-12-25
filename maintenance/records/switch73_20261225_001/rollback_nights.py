"""Can r071 run on a ledger in which r073 stored the new kinds of night? Real live capture and broker answers, read only.
Usage: rollback_nights.py. It starts one process per version. No SDK, network, live store writes or approval."""
import os
import sys,json,copy,sqlite3,tempfile,time
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
ROLE=sys.argv[1] if len(sys.argv)>1 else 'main'
if ROLE=='main':
    import subprocess
    with tempfile.TemporaryDirectory(prefix='tmp-',dir=F,ignore_cleanup_errors=True) as tmp:
        for role in ('r073','r071'):
            subprocess.run([sys.executable,'-B','-X','utf8',__file__,role,tmp],check=True)
    raise SystemExit
TMP=Path(sys.argv[2])
R=MT/'slots/r073/payload/product' if ROLE=='r073' else W/'releases/IMDC-001-r071'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise ConnectionRefusedError('network forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]) and not str(args[0]).replace('file:///','').replace('\\','/').startswith(F.as_posix()):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from datetime import datetime,timedelta,timezone
import zstandard as zs
from independent_collector import VERSION,gap_coverage,history,night16,night_plan,relocation
from independent_collector.common import Calendar,aware,canonical,digest
from independent_collector.dashboard_projection import gap_projection
from independent_collector.gap_worker import GapObserver
from independent_collector.history_schema import FIELDS
from independent_collector.session_quality import native_records
from independent_collector.state import State
relocation.WORKSPACE=W  # A slot lies deeper than an installed release, which finds this folder by itself.
ROOT=W/'research_live/independent_market_collector_v3';M=ROOT/'metadata'
TOTALS,ROWS,ONLY=('SHIOAJI_LIVE_TOTALS_V1','SHIOAJI_LIVE_ROWS_V1','SHIOAJI_HISTORY_ONLY_V1')
db=sqlite3.connect((M/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)

def answer(day):
    m=json.loads(db.execute("select p.manifest from publication p join gap_repair_requests g on g.request_id=p.id where p.day=? and json_extract(g.plan,'$.query_type')='AllDay'",(day,)).fetchone()[0])
    folder=Path(m['final'])
    with (folder/'raw.json.zst').open('rb') as z:raw=json.loads(zs.ZstdDecompressor().stream_reader(z).read())
    value=json.loads((M/'calendar/versions'/m['CalendarSHA256']/'calendar.json').read_bytes())
    return {k:raw[k] for k in FIELDS},json.loads((folder/'request.json').read_bytes()),value
RUN={p.name.split('_')[1]:str(p/'capture.sqlite3') for p in (ROOT/'live').glob('IMDC_R0*') if (p/'capture.sqlite3').is_file() and '_g1' not in p.name}
ACTIVE=RUN['R071']
CFG={'metadata_root':str(M),'historical_storage_root':'D:/market-data-independent/historical_hist_v2','live_storage_root':str(ROOT/'live'),
     'archive_root':'D:/market-data-independent/archive_imdc_v2','live_channels':['Tick'],'night_native_repair':night_plan.POLICY,
     'history_accounting':'usage_dynamic_v2','dependency_path':str(W/'runtime/deps')}
def scan(cal,now,runs):
    return gap_coverage.observe(CFG,cal,aware(now),ACTIVE,[RUN[r] for r in runs],{},[],[])
def nights(seen,day):
    return ([r for r in seen['rows'] if (r['scope']['product'],r['scope']['session'],r['scope']['day'])==('TMF','night',day)],
            [c for c in seen['candidates'] if c['query_type']=='AllDay' and c['day']==day])

if ROLE=='r073':
    # 1. A real case. R061 stopped at 22:11 on 2026-12-22 and nothing ran until the next morning.
    payload,request,value=answer('2026-12-23');cal=Calendar(value)
    seen=scan(cal,'2026-12-23T08:30:00+08:00',['R061'])
    (row,),(plan,)=nights(seen,'2026-12-23');ref=plan['reference']
    check('real_night_with_early_stop_is_planned',(row['wait_reason'],ref['basis'],ref['close_observed'],plan['contract'])==('waiting_history_eligibility',ROWS,False,'TMFA7'),row['wait_reason'])
    check('live_part_is_a_lower_bound',0<ref['volume']<sum(payload['volume']) and max(s['total'] for s in ref['spans'])==ref['volume'],ref)

    # 4. Judging real answers, through the real worker, ledger and projections.
    def rows_of(p):
        total=0;out=[]
        for ts,price,v,k in zip(p['ts'],p['close'],p['volume'],p['tick_type']):total+=v;out.append((ts,int(price),v,k,total,0,''))
        return out
    USAGE={'bytes':1000,'limit_bytes':524288000,'remaining_bytes':524287000,'connections':1}
    OUT=None
    def publish(tmp,name,payload,request,value,plan):
        """Reserve, dispatch, stage, publish and commit as the service does. Returns the ledger row and manifest."""
        state=State(tmp/(name+'.sqlite3'));rid=digest([name])[:32];now=time.time();at=datetime.now(timezone.utc).isoformat()
        state.ensure(plan['day']);state.reserve(rid,plan['day'],'2026-12-23T08:00:00+08:00',1000000,USAGE,now,repair=plan,method='ticks')
        State.fence_history(state.path,rid,now,plan['day'],True);state.observe_history_sdk(rid,now,at)
        meta={**request,'request_id':rid,'GapRepairPlan':plan,'fetched_at':at,'requested_contract':plan['contract'],'requested_date':plan['day']}
        root=tmp/'history';m=history.stage(root,rid,payload,meta,value,dependencies=CFG['dependency_path'])
        state.staged(rid,plan['day'],m);history.publish(m,root);state.commit_publication(rid,USAGE)
        if OUT:(OUT/(name+'.manifest.json')).write_bytes(canonical(m))
        return state,m,dict(state.db.execute('SELECT r.state,r.reason,p.state AS publication FROM requests r JOIN publication p ON p.id=r.id').fetchone()),state.history_item_reviews(),state.history_review()
    from independent_collector.night_proof import live_reference
    end=cal.sessions[[s['trading_date']+s['kind'] for s in cal.sessions].index('2026-12-23night')]['finish']
    zero=datetime(1970,1,1,tzinfo=timezone(timedelta(hours=8)));close=int((end-zero).total_seconds())*10**9
    stop=next(i for i,t in enumerate(payload['ts']) if t>close);clean={k:v[:stop] for k,v in payload.items()};whole=rows_of(payload)
    scope={k:plan[k] for k in ('day','session','product','contract','month','channel','start','end')}
    full=live_reference(scope,[dict(trades=whole[:stop],closing=whole[stop:],warn=False,anchor=dict(run='R',database='d',tip='t',opened='2026-12-22T06:00:00+00:00',closed=None))],[])
    exact=live_reference(scope,[dict(trades=whole[:stop],closing=(),warn=False,anchor=dict(run='R',database='d',tip='t',opened='2026-12-22T06:00:00+00:00',closed=None))],[])
    assert full['basis']==exact['basis']==TOTALS
    none=dict(basis=ONLY,volume=0,close_observed=False,spans=[])
    folder=TMP/'calendar/versions'/request['CalendarSHA256'];folder.mkdir(parents=True)
    (folder/'calendar.json').write_bytes((M/'calendar/versions'/request['CalendarSHA256']/'calendar.json').read_bytes())
    for name,data,reference in (('live_rows_with_tail',payload,ref),('live_rows_without_tail',clean,ref),('history_only_with_tail',payload,none),
                                ('history_only_without_tail',clean,none),('totals_with_tail',payload,full),('totals_without_tail',clean,exact)):
        (TMP/name).mkdir()
        state,m,ledger,_,hold=publish(TMP/name,'jobs',data,request,value,{**plan,'reference':reference});state.close()
        assert hold is None
        print(name,ledger['state'],m['SourceCompleteness'],flush=True)
else:
    from independent_collector.state import read_state
    _,request,value=answer('2026-12-23');cal=Calendar(value);now=aware('2026-12-23T08:30:00+08:00')
    for folder in sorted(p for p in TMP.iterdir() if (p/'jobs.sqlite3').exists()):
        cfg={**CFG,'metadata_root':str(folder),'historical_storage_root':str(folder/'history')}
        (folder/'calendar').mkdir();import shutil;shutil.copytree(TMP/'calendar/versions',folder/'calendar/versions')
        state=State(folder/'jobs.sqlite3');state.recover()
        before=[tuple(r) for t in ('requests','publication','gap_repair_requests','history_dispatch','history_item_reviews') for r in state.db.execute('SELECT * FROM '+t)]
        name=folder.name
        check(name+'_no_history_hold',state.history_review() is None)
        o=GapObserver(cfg,state);o._sources=lambda active:[RUN['R061']]
        for _ in range(2):  # A second scan works from the first snapshot.
            o.last_run=-1e9;o.poll(cal,now,ACTIVE,{},'k')
            while not o.work.done():time.sleep(.1)
            o.poll(cal,now,ACTIVE,{},'k',live=False)
            check(name+'_gap_reader_finishes',o.ready and o.error is None,o.error)
        gap,=[r[0] for r in state.db.execute('SELECT gap_id FROM gap_repair_requests')]
        check(name+'_never_asked_again',gap in o.attempted() and gap not in {c['id'] for c in o.candidates()})
        shown=next(r for r in gap_projection(folder/'capture_coverage.json')['rows'] if (r['scope']['product'],r['scope']['session'],r['scope']['day'])==('TMF','night','2026-12-23'))
        read_state(folder/'jobs.sqlite3',include_acquisition=True);native_records(state.db)
        check(name+'_records_unchanged',before==[tuple(r) for t in ('requests','publication','gap_repair_requests','history_dispatch','history_item_reviews') for r in state.db.execute('SELECT * FROM '+t)])
        print(VERSION,name,'|',shown['wait_reason'],'|',[r['reason'] for r in o.snapshot.get('source_review',[])],flush=True)
        state.close()
    print(VERSION,len(results),'passed')
