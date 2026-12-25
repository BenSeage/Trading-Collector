"""Nights whose close the Collector did not hear. Real captures and stored broker answers are read only.
Usage: run_tests.py source|<slot> [folder for sample manifests]. No SDK, network, live store writes or approval."""
import sys,json,copy,sqlite3,tempfile,time
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]) and not str(args[0]).replace('file:///','').replace('\\','/').startswith(F.as_posix()):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from datetime import datetime,timedelta,timezone
import zstandard as zs
from independent_collector import VERSION,gap_coverage,history,night16,night_plan,relocation
from independent_collector.common import Calendar,aware,canonical,digest
from independent_collector.dashboard_projection import gap_projection
from independent_collector.gap_worker import GapObserver
from independent_collector.history_schema import FIELDS
from independent_collector.night_proof import live_reference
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
# Any closed run from before the night will do. R066 has moved to the D archive, so later runs use R061.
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

# 1. A real case. R061 stopped at 22:11 on 2026-12-22 and nothing ran until the next morning.
payload,request,value=answer('2026-12-23');cal=Calendar(value)
seen=scan(cal,'2026-12-23T08:30:00+08:00',['R061'])
(row,),(plan,)=nights(seen,'2026-12-23');ref=plan['reference']
check('real_night_with_early_stop_is_planned',(row['wait_reason'],ref['basis'],ref['close_observed'],plan['contract'])==('waiting_history_eligibility',ROWS,False,'TMFA7'),row['wait_reason'])
check('live_part_is_a_lower_bound',0<ref['volume']<sum(payload['volume']) and max(s['total'] for s in ref['spans'])==ref['volume'],ref)

# 2. The same scan when the run cannot be read, and when no run listened at all.
gone=gap_coverage._archive
def broken(path,root):
    if 'R067' in str(path):raise ValueError('archive_binding_mismatch')
    return gone(path,root)
payload28,request28,value28=answer('2026-12-28');cal28=Calendar(value28)
seen=scan(cal28,'2026-12-25T07:55:00+08:00',['R066' if 'R066' in RUN else 'R061'])
(row,),(only,)=nights(seen,'2026-12-28')
check('night_without_any_run_is_planned',(row['wait_reason'],only['reference'],only['contract'],only['month'])==
      ('waiting_history_eligibility',dict(basis=ONLY,volume=0,close_observed=False,spans=[]),'TMFA7','202701'),row['wait_reason'])
gap_coverage._archive=broken
try:seen=scan(cal28,'2026-12-25T07:55:00+08:00',['R067','R066' if 'R066' in RUN else 'R061'])
finally:gap_coverage._archive=gone
check('unread_run_is_never_reported_as_silence',nights(seen,'2026-12-28')==([],[]) and any('R067' in str(r.get('source')) for r in seen['source_review']),seen['source_review'])
sessions=gap_coverage.session_scope(cal28,aware('2026-12-25T07:55:00+08:00'));night=next(i for i,s in enumerate(sessions) if s['kind']=='night')
def read(runs,examined,unread=()):return night in gap_coverage.fully_read(sessions,runs,examined,set(unread))
A,B,C=('IMDC_R1_20261224T010000Z_a','IMDC_R2_20261224T080000Z_b','IMDC_R3_20261225T000000Z_c')
check('all_runs_read',read([C,B,A],{A,B,C}) and read([C,B,A],{A,B}))  # C began after the night
check('one_overlapping_run_unread',not read([C,B,A],{A,C}) and not read([C,B,A],{B,C}) and not read([C,B,A],{A,B,C},[night]))
check('runs_do_not_reach_back_far_enough',not read([C,B],{B,C}) and not read(['unnamed',B,A],{A,B,C}))
expiry=[(s['trading_date'],gap_coverage.front_month(cal28,s)) for s in cal28.sessions if s['kind']=='night' and s['trading_date'] in ('2026-12-16','2026-12-17','2026-12-23','2026-12-28')]
check('contract_month_follows_the_expiry_date',expiry==[('2026-12-16','202612'),('2026-12-17','202701'),('2026-12-23','202701'),('2026-12-28','202701')],expiry)

# 3. Waiting rules.
scope={k:plan[k] for k in ('day','session','product','contract','month','channel','start','end')}
def flow(ref,when='2026-12-23T08:30:00+08:00',published=(),unread=False,last=0):
    r=dict(scope=dict(scope),priority=1,observed=[],coverage=[{'last_total':last}],gaps=[],repaired=[],sources=[],warnings=[],live_night=ref,live_unread=unread)
    original=gap_coverage.published_source_valid;gap_coverage.published_source_valid=lambda *a:True
    try:out=night_plan.closed_nights({'night_native_repair':night_plan.POLICY},cal,aware(when),[r],list(published),[])
    finally:gap_coverage.published_source_valid=original
    return len(out),r['wait_reason'],r
check('waits_for_unread_runs',flow(ref,unread=True)[:2]==(0,'night_live_source_unread'))
check('waits_20_minutes',flow(ref,when='2026-12-23T05:19:00+08:00')[:2]==(0,'night_history_settling'))
check('continuous_live_part_still_needs_the_rest',flow(ref,last=ref['volume'])[:2]==(1,'waiting_history_eligibility'))
for name,bad in (('basis_must_match_the_flag',{**ref,'close_observed':True}),('totals_need_the_close',{**ref,'basis':TOTALS}),('history_only_claims_nothing',dict(basis=ONLY,volume=5,close_observed=False,spans=[]))):
    check(name,flow(bad)[:2]==(0,'night_plan_unverified'))

# 4. Judging real answers, through the real worker, ledger and projections.
def rows_of(p):
    total=0;out=[]
    for ts,price,v,k in zip(p['ts'],p['close'],p['volume'],p['tick_type']):total+=v;out.append((ts,int(price),v,k,total,0,''))
    return out
USAGE={'bytes':1000,'limit_bytes':524288000,'remaining_bytes':524287000,'connections':1}
OUT=Path(sys.argv[2]).resolve() if len(sys.argv)>2 else None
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
def judged(payload,request,value,plan):
    from independent_collector.history_schema import validate_ticks
    from independent_collector.night_proof import night_proof
    info,columns=validate_ticks(payload,{**request,'GapRepairPlan':plan},Calendar(value))
    try:return night_proof(payload,plan,partial=(info,columns) if info['SessionCoverage']['Status']=='PARTIAL' else None)
    except ValueError as error:return str(error)
end=cal.sessions[[s['trading_date']+s['kind'] for s in cal.sessions].index('2026-12-23night')]['finish']
zero=datetime(1970,1,1,tzinfo=timezone(timedelta(hours=8)));close=int((end-zero).total_seconds())*10**9
stop=next((i for i,t in enumerate(payload['ts']) if t>close),len(payload['ts']))
tails=sum(close<t<=close+100_000_000 for t in payload['ts'])
clean={k:v[:stop] for k,v in payload.items()};whole=rows_of(payload);n=len(whole)
none={**plan,'reference':dict(basis=ONLY,volume=0,close_observed=False,spans=[])}
FLAGS=dict(total_verified=False,minute_ohlcv_verified=False,ordered_groups_verified=False)
def agrees(p,rows,ref):
    cut=next((i for i,r in enumerate(rows,1) if r[4]==ref['volume']),0)
    stamp=(zero+timedelta(microseconds=rows[cut-1][0]//1000)).isoformat(timespec='milliseconds') if cut else None
    return (all(p[k] is v for k,v in FLAGS.items()) and p['live_total']==ref['volume'] and p['volume']==rows[-1][4] and p['live_total']+p['unverified_lots']==p['volume']
            and p['unverified_rows']==len(rows)-cut and p['verified_until']==stamp and p['basis']==ref['basis'] and p['reference_sha256']==digest(ref) and 'empty_minutes' not in p)
with tempfile.TemporaryDirectory(prefix='tmp-',dir=F,ignore_cleanup_errors=True) as tmp:
    tmp=Path(tmp)
    check('sample_has_a_closing_row_and_a_day_free_body',tails>=1 and stop+tails==n,(tails,stop,n))
    # Part of the night live, with closing rows: listed for review like today.
    state,m,ledger,items,hold=publish(tmp,'live_rows_with_tail',payload,request,value,plan);p=m['GapCoverageProof']
    check('rows_with_tail_proof',agrees(p,whole,ref) and (p['coverage_verified'],p['reason'],p['native_tick_repair_eligible'],p['tail_lots'])==(False,'night_post_session_verified',False,payload['volume'][-1]),p)
    check('rows_with_tail_ledger',ledger==dict(state='FAILED',reason='gap_coverage_review_required',publication='COMMITTED') and len(items)==1 and not hold and m['SourceCompleteness']=='UNKNOWN',ledger)
    cfg={**CFG,'metadata_root':str(tmp),'historical_storage_root':str(tmp/'history')}
    keep=night16.cached_hash,night16.REPLAY;night16.REPLAY={}
    def view(state,m,plan,now='2026-12-23T08:30:00+08:00'):
        """The same rows, tails and snapshot the gap reader would publish after the request."""
        night16.cached_hash=lambda path,sha:None if 'calendar' in str(path) else keep[0](path,sha)
        ledger=night16.read_ledger(state.db);source=night16.verified_source(cfg,cal,ledger[0]) if ledger else None
        available=GapObserver._history(type('O',(),dict(state=state))())[1]
        r=dict(scope=dict(scope),priority=1,observed=[],coverage=[],gaps=[],repaired=[],sources=[],warnings=[],interruptions=[],quality='unknown',completeness='NOT_PROVEN',live_night=plan['reference'],live_unread=False)
        asked=night_plan.closed_nights(cfg,cal,aware(now),[r],available,[])
        attempt={x['gap_id']:dict(request_id=x['request_id'],state=x['state'],reason=x['reason']) for x in state.db.execute('SELECT g.gap_id,g.request_id,r.state,r.reason FROM gap_repair_requests g JOIN requests r ON r.id=g.request_id')}
        r=night16.project(r,source,attempt.get(plan['id']));path=tmp/'snapshot.json'
        path.write_text(json.dumps(dict(policy=gap_coverage.POLICY,state='ASSESSED',observed_at=None,rows=[r],attempts=attempt)),encoding='utf-8')
        return source,r,gap_projection(path)['rows'][0],asked,ledger
    source,r,shown,_,rows=view(state,m,plan)
    check('rows_with_tail_is_shown_as_unverified',r['wait_reason']=='night_total_unverified' and shown['post_session']['total_verified'] is False and shown['post_session']['live_total']==ref['volume'] and shown['post_session']['tail_lots']>0)
    item={**items[0],'current':{'status':'UNREVIEWED','label':'x'}}
    listed,counts=night16.review_projection({m['request_id']:dict(shown['post_session'],scope=scope)},[item],dict(unreviewed_items=1,unreviewed=1,scope_checked=0))
    check('it_never_counts_as_verified',counts['night_post_session']==0 and counts['unreviewed']==1 and '總口數未核對' in listed[0]['current']['label'],counts)
    for name,edit in (('total_flag',dict(total_verified=True)),('live_total',dict(live_total=1)),('unverified_lots',dict(unverified_lots=0)),('reason',dict(reason='night_total_unverified')),('flags',dict(minute_ohlcv_verified=True))):
        x={k:rows[0][k] for k in rows[0].keys()};mm=json.loads(x['manifest']);record=json.loads(x['record']);mm['GapCoverageProof'].update(edit);record['manifest_sha256']=digest(mm);x.update(manifest=json.dumps(mm),record=json.dumps(record))
        try:night16.verified_source(cfg,cal,x);ok=False
        except ValueError as error:ok=str(error)=='night_tail_evidence_changed'
        check('changed_'+name+'_is_refused',ok)
    state.close()
    # Without closing rows: published, contract verified, but its own completeness value.
    state,m,ledger,items,hold=publish(tmp,'live_rows_without_tail',clean,request,value,plan);p=m['GapCoverageProof']
    check('rows_without_tail_proof',agrees(p,whole[:stop],ref) and p['coverage_verified'] is True and 'reason' not in p and p['last_ohlcv'][4]>0,p)
    check('rows_without_tail_ledger',ledger==dict(state='VALIDATED',reason=None,publication='COMMITTED') and not items and not hold
          and (m['SourceCompleteness'],m['ContractVerified'],m['ValidationStatus'],m['RequiresOperatorReview'])==('CLOSED_NIGHT_TOTAL_UNVERIFIED',True,'VALIDATED',False),(ledger,m['SourceCompleteness']))
    _,r,shown,asked,_=view(state,m,plan)
    check('rows_without_tail_is_shown_as_unverified',(r['wait_reason'],asked)==('night_history_total_unverified',[]) and shown['verified_request']==m['request_id'],r['wait_reason'])
    check('it_is_no_verified_native_night',json.loads(native_records(state.db)[0]['manifest'])['SourceCompleteness']!='VERIFIED_CLOSED_NIGHT' if native_records(state.db) else True)
    state.close()
    # Nothing live at all.
    for name,data,rows in (('history_only_with_tail',payload,whole),('history_only_without_tail',clean,whole[:stop])):
        state,m,ledger,items,hold=publish(tmp,name,data,request,value,none);p=m['GapCoverageProof']
        check(name+'_proof',agrees(p,rows,none['reference']) and (p['coverage_verified'],p['reason'],p['verified_until'],p['unverified_rows'])==(False,'night_total_unverified',None,len(rows)),p)
        check(name+'_ledger',ledger==dict(state='FAILED',reason='gap_coverage_review_required',publication='COMMITTED') and len(items)==1 and not hold
              and (m['ValidationStatus'],m['RequiresOperatorReview'],m['SourceCompleteness'],m['ContractVerified'])==('PARTIAL',True,'UNKNOWN',False),(ledger,items,hold))
        _,r,shown,_,_=view(state,m,none)
        check(name+'_is_shown_as_unverified',r['wait_reason']=='night_total_unverified' and shown['post_session']['live_total']==0 and shown['post_session']['tail_rows']==(tails if 'with_' in name else 0),shown['post_session'])
        state.close()
    night16.cached_hash,night16.REPLAY=keep
    # A fully heard night keeps the present format.
    complete=live_reference(scope,[dict(trades=whole[:stop],closing=whole[stop:],warn=False,anchor=dict(run='R',database='d',tip='t',opened='2026-12-22T06:00:00+00:00',closed=None))],[])
    p=judged(payload,request,value,{**plan,'reference':complete})
    check('observed_close_keeps_the_old_format',complete['basis']==TOTALS and p['reason']=='night_post_session_verified' and p['minute_ohlcv_verified'] is True and not {'total_verified','live_total','unverified_lots'}&set(p),p)

# 5. Losses and changes up to the last live trade are refused, later ones are only flagged.
known=next(i for i,r in enumerate(whole,1) if r[4]==ref['volume'])
def changed(edit,use=plan):
    data={k:list(v) for k,v in payload.items()};edit(data);return judged(data,request,value,use)
def drop(i):
    def edit(d):
        for v in d.values():del v[i]
    return edit
def price(i):
    def edit(d):d['close'][i]+=1
    return edit
check('missing_live_row_is_refused',changed(drop(known-1))=='night_live_rows_mismatch' and changed(drop(known//2))=='night_live_rows_mismatch')
check('wrong_live_price_is_refused',changed(price(known//2))=='night_live_rows_mismatch')
def short(d):
    for v in d.values():del v[known//2:]
check('answer_ending_before_the_last_live_trade_is_refused',changed(short)=='night_live_volume_mismatch',changed(short))
late=changed(drop(known+500))
check('known_limit_later_loss_is_only_flagged',late['total_verified'] is False and late['live_total']+late['unverified_lots']==late['volume']==whole[-1][4]-payload['volume'][known+500])
twin=next(i for i in range(1000,known) if payload['ts'][i]==payload['ts'][i-1])
cut=live_reference(scope,[dict(trades=whole[:twin],warn=False,anchor=dict(run='R',database='d',tip='t',opened='2026-12-22T06:00:00+00:00',closed='2026-12-22T14:00:00+00:00'))],[])
p=judged(payload,request,value,{**plan,'reference':cut})
check('split_within_one_millisecond_uses_the_total',p['unverified_rows']==n-twin and p['live_total']==whole[twin-1][4])
minute=payload['ts'][known+5000]//(60*10**9)
def quiet(d):
    keep=[i for i,t in enumerate(d['ts']) if t//(60*10**9)!=minute]
    for k in d:d[k]=[d[k][i] for i in keep]
p=changed(quiet);check('minute_without_trades_is_not_called_proven',len(p['minutes_without_trades'])==1 and 'empty_minutes' not in p)
print(json.dumps({'version':VERSION,'passed':len(results),'live_share':round(ref['volume']/whole[-1][4],3),'checks':results},indent=1))
