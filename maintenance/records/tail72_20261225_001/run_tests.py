"""Whole-night checks that use only the broker's data. Reads real captures, answers and the ledger read-only.
Usage: run_tests.py source|<slot>. Slot r071 must still refuse the night with six closing rows."""
import sys,json,copy,sqlite3,tempfile
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]):raise RuntimeError('not read-only')
    if event=='open' and str(args[0]).lower().endswith('.zip') and NEW:raise RuntimeError('exchange file opened')
NEW=False
sys.addaudithook(guard)
from datetime import datetime,timedelta,timezone
import zstandard as zs
from independent_collector import VERSION,gap_coverage,night16,night_plan
from independent_collector.common import Calendar,digest
from independent_collector.dashboard_projection import gap_projection
from independent_collector.history_schema import FIELDS,validate_ticks
from independent_collector.night_proof import night_proof
from independent_collector.night_receipts import REPLAY
NEW=int(VERSION[-3:])>=72
ROOT=W/'research_live/independent_market_collector_v3';M=ROOT/'metadata';SIX='ea7bb835105c42a3b73de6445a977121'
OLD=('45f78748001b4bec964a056f8a3b4626','f6c3cc734a8a46949f0ac16aad5568c5')
db=sqlite3.connect((M/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
def night(rid):
    m=json.loads(db.execute('select manifest from publication where id=?',(rid,)).fetchone()[0]);folder=Path(m['final'])
    with (folder/'raw.json.zst').open('rb') as z:raw=json.loads(zs.ZstdDecompressor().stream_reader(z).read())
    calendar=Calendar(json.loads((M/'calendar/versions'/m['CalendarSHA256']/'calendar.json').read_bytes()))
    return m,{k:raw[k] for k in FIELDS},json.loads((folder/'request.json').read_bytes()),calendar
def judge(payload,request,cal,plan):
    info,columns=validate_ticks(payload,request,cal)
    try:return night_proof(payload,plan,partial=(info,columns) if info['SessionCoverage']['Status']=='PARTIAL' else None)
    except ValueError as error:return str(error)
m,payload,request,cal=night(SIX);n=len(payload['ts']);old=m['GapRepairPlan']
rows={r['id']:r for r in night16.read_ledger(db)};cfg={'metadata_root':str(M),'historical_storage_root':'D:/market-data-independent/historical_hist_v2'}

if not NEW:
    check('old_version_refuses_six_closing_rows',judge(payload,request,cal,old)=='night_tail_scope_or_quality')
    check('old_version_leaves_it_unreviewed',night16.verified_source(cfg,cal,rows[SIX]) is None)
else:
    from independent_collector.night_proof import live_reference
    scope={k:old[k] for k in ('day','session','product','contract','month','channel','start','end')}
    # The complete gap scan on the real captures of that night, as after a start.
    now=datetime(2026,12,24,23,55,tzinfo=timezone.utc);runs=('IMDC_R067_20261224T054652Z_7eac9686','IMDC_R068_20261224T074329Z_d7835273','IMDC_R069_20261224T081200Z_33d39e7c')
    paths=[str(ROOT/'live'/r/'capture.sqlite3') for r in runs]
    active=json.loads((M/'owner.json').read_bytes())['run_id']
    conf={**cfg,'live_storage_root':str(ROOT/'live'),'archive_root':'D:/market-data-independent/archive_imdc_v2','live_channels':['Tick'],
          'night_native_repair':night_plan.POLICY,'history_accounting':'usage_dynamic_v2','dependency_path':str(W/'runtime/deps')}
    seen=gap_coverage.observe(conf,cal,now,str(ROOT/'live'/active/'capture.sqlite3'),paths,{},[],[])
    row,=[r for r in seen['rows'] if (r['scope']['product'],r['scope']['session'],r['scope']['day'])==('TMF','night','2026-12-28')]
    plan,=[c for c in seen['candidates'] if c['query_type']=='AllDay'];ref=plan['reference']
    check('scan_plans_the_night_from_live_totals',ref==REPLAY[SIX]['reference'] and ref['volume']==164265 and row['wait_reason']=='waiting_history_eligibility',row['wait_reason'])
    check('scan_rows_stay_small','live_night' not in row and json.loads(json.dumps(plan))==plan and len(json.dumps(plan))<4000,len(json.dumps(plan)))
    got=judge(payload,request,cal,plan)
    check('real_night_is_accepted_by_broker_data',got==REPLAY[SIX]['proof'],got)
    check('fields_name_the_last_closing_row',(got['tail_rows'],got['tail_total_lots'],got['tail_row'],got['tail_lots'],got['source_rows'])==(6,16,n-1,6,[0,n]))
    check('same_night_as_the_exchange_file',got['digest']==old['reference']['digest'] and got['volume']==old['reference']['volume'])
    check('never_marked_as_native_ticks',got['coverage_verified'] is False and got['native_tick_repair_eligible'] is False)
    # Real losses must still be refused.
    total=0;gap=None
    for i,v in enumerate(payload['volume']):
        if gap is None and 4685<=total<8138-v:gap=i
        total+=v
    def changed(edit,plan=plan):
        p={k:list(v) for k,v in payload.items()};edit(p);return judge(p,request,cal,plan)
    def drop(i):
        def edit(p):
            for v in p.values():del v[i]
        return edit
    def put(key,i,value):
        def edit(p):p[key][i]=value
        return edit
    def swap(i):
        def edit(p):
            for k in ('close','volume'):p[k][i],p[k][i+1]=p[k][i+1],p[k][i]
        return edit
    VOL,ROW='night_live_volume_mismatch','night_live_rows_mismatch';mid=n//2
    check('missing_row_is_refused',changed(drop(mid))==VOL)
    check('missing_row_while_disconnected_is_refused',changed(drop(gap))==VOL)
    check('missing_closing_row_is_refused',changed(drop(n-1))==VOL)
    check('missing_first_row_is_refused',changed(drop(0))==VOL)
    def cut(p):
        for v in p.values():del v[mid:mid+5000]
    check('missing_block_is_refused',changed(cut)==VOL)
    def twice(p):
        for v in p.values():v.insert(mid,v[mid])
    check('repeated_row_is_refused',changed(twice)==VOL)
    def moved(p):p['volume'][mid]+=1;p['volume'][mid+400]-=1 if p['volume'][mid+400]>1 else 0
    check('wrong_lots_are_refused',changed(moved) in (VOL,ROW))
    check('wrong_price_where_live_was_captured_is_refused',changed(put('close',mid,payload['close'][mid]+1))==ROW)
    check('wrong_closing_price_is_refused',changed(put('close',n-3,38011.0))==ROW)
    check('wrong_millisecond_is_refused',changed(put('ts',mid,payload['ts'][mid-1]))==ROW or payload['ts'][mid]==payload['ts'][mid-1])
    k=next(i for i in range(mid,n) if payload['ts'][i]==payload['ts'][i+1] and payload['close'][i]!=payload['close'][i+1])
    check('changed_order_is_refused',changed(swap(k))==ROW)
    check('a_row_after_100_ms_is_refused',changed(put('ts',n-1,payload['ts'][-1]+100_000_000))=='night_tail_scope_or_quality')
    # Documented limit: only the lots are known where nothing was captured live.
    check('known_limit_wrong_price_while_disconnected',isinstance(changed(put('close',gap,payload['close'][gap]+1)),dict))
    # When the live evidence itself is not enough, nothing is asked and nothing is accepted.
    def source(rows,closed='2026-12-24T21:20:00+00:00',run='R',warn=False,closing=()):
        return {'trades':rows,'closing':list(closing),'warn':warn,'anchor':{'run':run,'database':'d','tip':'t','opened':'2026-12-24T06:00:00+00:00','closed':closed}}
    whole=[];total=0
    for ts,p,v,k in zip(payload['ts'],payload['close'],payload['volume'],payload['tick_type']):
        total+=v;whole.append((ts,int(p),v,k,total,0,''))
    inside,closing=whole[:-6],whole[-6:]
    end=dict(run='R',**{'from':'2026-12-24T20:59:59.9+00:00','to':'2026-12-24T21:05:00+00:00'})
    earlier=dict(run='R',**{'from':'2026-12-24T18:00:00+00:00','to':'2026-12-24T18:05:00+00:00'})
    check('close_is_observed_by_a_run_that_was_still_open',live_reference(scope,[source(inside,closing=closing)],[earlier])['close_observed'] and live_reference(scope,[source(inside,closed=None)],[])['close_observed'])
    check('early_stop_does_not_prove_the_close',live_reference(scope,[source(inside,closed='2026-12-24T20:59:59.8+00:00')],[])['close_observed'] is False)
    check('disconnect_at_the_close_does_not_prove_it',live_reference(scope,[source(inside)],[end])['close_observed'] is False)
    check('no_live_rows_give_no_reference',live_reference(scope,[],[]) is None and live_reference(scope,[source(inside,warn=True)],[]) is None)
    def flow(ref,*,gaps=(),repaired=(),when=now,published=(),last=164249,warnings=()):
        r={'scope':dict(scope),'priority':1,'observed':[],'coverage':[{'last_total':last}],'gaps':list(gaps),'repaired':list(repaired),'sources':[],'warnings':list(warnings),'live_night':ref}
        kept=gap_coverage.published_source_valid;gap_coverage.published_source_valid=lambda *a:True
        try:out=night_plan.closed_nights({'night_native_repair':night_plan.POLICY},cal,when,[r],list(published),[])
        finally:gap_coverage.published_source_valid=kept
        return len(out),r['wait_reason']
    # An unheard close is asked with a weaker reference, see rows72. It never passes as a proven total.
    check('unobserved_close_never_claims_a_proven_total',live_reference(scope,[source(inside)],[end])['basis']!=ref['basis'] and flow({**ref,'close_observed':False},repaired=[1])==(0,'night_plan_unverified'))
    check('night_without_live_is_not_asked',flow(None,warnings=['no_qualified_tick_evidence'])==(0,'night_live_totals_missing'))
    check('waits_20_minutes_after_the_close',flow(ref,repaired=[1],when=datetime(2026,12,24,21,19,tzinfo=timezone.utc))==(0,'night_history_settling'))
    check('repaired_night_is_asked_once',flow(ref,repaired=[1])==(1,'waiting_history_eligibility') and flow(ref,repaired=[1],published=[{'id':old['id'],'coverage_verified':True,'source':'x','reference':ref}])==(0,'verified_closed_night_history'))
    one=live_reference(scope,[source(inside)],[])
    # From r073 a night before a holiday is always fetched once, the day's own answer usually lacks it.
    check('fully_captured_night_is_not_asked',flow(one)==((1,'waiting_history_eligibility') if int(VERSION[-3:])>=73 else (0,'no_detected_volume_gap')),flow(one))
    # A night without closing rows is accepted completely.
    short={k:v[:-6] for k,v in payload.items()};clean=judge(short,request,cal,{**plan,'reference':one})
    check('night_without_closing_rows_is_verified',clean['coverage_verified'] is True and clean['volume']==164249,clean)
    # Minutes without a trade are proven by the totals.
    minute=(payload['ts'][mid]//(60*10**9));keep=[i for i in range(n-6) if payload['ts'][i]//(60*10**9)!=minute]
    quiet={k:[v[i] for i in keep] for k,v in payload.items()};total=0;live=[]
    for ts,p,v,k in zip(quiet['ts'],quiet['close'],quiet['volume'],quiet['tick_type']):total+=v;live.append((ts,int(p),v,k,total,0,''))
    sparse=judge(quiet,request,cal,{**plan,'reference':live_reference(scope,[source(live)],[])})
    check('minute_without_trades_is_proven_by_totals',sparse['coverage_verified'] is True and len(sparse['empty_minutes'])==1,sparse)

    # The ledger path used after a start, on the real rows.
    found=night16.verified_source(cfg,cal,rows[SIX])
    check('stored_answer_is_accepted_without_a_query',found['request_id']==SIX and found['volume']==164265 and found['reference']['basis']=='SHIOAJI_LIVE_TOTALS_V1')
    for rid in OLD:check('older_night_still_accepted_'+rid[:8],night16.verified_source(cfg,cal,rows[rid])['request_id']==rid)
    for name,edit in (('tail_count',lambda x:x['manifest'].update(UnassignedRows=5)),('review',lambda x:x['record'].update(status='X'))):
        x={k:rows[SIX][k] for k in rows[SIX].keys()};y={k:json.loads(x[k]) for k in('manifest','record')};edit(y);x.update({k:json.dumps(v) for k,v in y.items()})
        try:night16.verified_source(cfg,cal,x);ok=False
        except ValueError:ok=True
        check('changed_'+name+'_is_refused',ok)
    # A new night published by r072 itself, through the same ledger check without a pin.
    x={k:rows[SIX][k] for k in rows[SIX].keys()};mm=json.loads(x['manifest']);item=json.loads(x['record']);mm.update(GapRepairPlan=plan,GapCoverageProof=got);item['manifest_sha256']=digest(mm)
    x.update(manifest=json.dumps(mm),record=json.dumps(item),plan=json.dumps(plan));kept=night16.REPLAY,night16.cached_hash;night16.REPLAY={};night16.cached_hash=lambda *a:None
    try:
        check('new_night_needs_no_pin_and_no_file',night16.verified_source(cfg,cal,x)['reference']==ref)
        mm['GapCoverageProof']={**got,'reference_sha256':'0'*64};item['manifest_sha256']=digest(mm);x.update(manifest=json.dumps(mm),record=json.dumps(item))
        try:night16.verified_source(cfg,cal,x);ok=False
        except ValueError as error:ok=str(error)=='night_tail_evidence_changed'
        check('changed_evidence_is_refused',ok)
    finally:night16.REPLAY,night16.cached_hash=kept
    key=found['gap_id'];attempt={'request_id':SIX,'state':'FAILED','reason':'gap_coverage_review_required'}
    row=night16.project(row,found,attempt);check('scan_row_becomes_verified',row['wait_reason']==night16.VERIFIED)
    snapshot=json.loads((M/'capture_coverage.json').read_bytes());snapshot['attempts'][key]=attempt
    snapshot['rows']=[row]+[r for r in snapshot['rows'] if r['scope']!=scope]
    with tempfile.TemporaryDirectory(prefix='.tmp-',dir=F) as tmp:
        p=Path(tmp)/'c.json';p.write_text(json.dumps(snapshot),encoding='utf-8');shown=gap_projection(p)
    post=[r['post_session'] for r in shown['rows'] if r['post_session']]
    check('panel_shows_the_night',any(x['request_id']==SIX and x['tail_total_lots']==16 and x['basis'] for x in post))
    check('panel_keeps_older_nights',all(x['tail_rows']==1 and not x['basis'] for x in post if x['request_id']!=SIX) and len(post)==3,len(post))
print(json.dumps({'version':VERSION,'passed':len(results),'checks':results},indent=1))
