"""History progress checks for r073. Usage: run_tests.py work|source|<slot>
Reads the live ledger and stored answers read-only, then works on a small copy without the event log."""
import sys,json,copy,sqlite3,tempfile
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'work'
R=F/'new' if NAME=='work' else MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
T=Path(tempfile.mkdtemp(prefix='tmp-',dir=F))
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]) and T.name not in str(args[0]):raise RuntimeError('not isolated')
sys.addaudithook(guard)
import zstandard as zs
from independent_collector import VERSION,boundary,cli,dashboard_projection as dp,night_plan
from independent_collector.common import Calendar,aware,canonical,digest
from independent_collector.history_schema import FIELDS,validate_ticks
from independent_collector.state import State,read_state
NEW=int(VERSION[-3:])>=73
M=W/'research_live/independent_market_collector_v3/metadata';NIGHT='ea7bb835105c42a3b73de6445a977121'
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
def snapshot(path):
    """Everything but the 2.5 GB event log and the capture index."""
    with closing(sqlite3.connect((M/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(path)) as out:
        src.execute('BEGIN');later=[]
        for kind,name,sql in src.execute('SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL').fetchall():
            if name.startswith('sqlite_'):continue
            if kind!='table':later.append(sql);continue
            out.execute(sql)
            if name in ('evidence','capture_coverage_index'):continue
            cur=src.execute(f'SELECT * FROM "{name}"')
            out.executemany(f'INSERT INTO "{name}" VALUES({",".join("?"*len(cur.description))})',cur)
        # These checks are fixed at 2026-12-25 12:00. Later answers have their own checks.
        late="SELECT id FROM requests WHERE at>1798171200"
        for t,k in (('history_item_reviews','request_id'),('gap_repair_requests','request_id'),('history_dispatch','request_id'),('publication','id')):out.execute(f'DELETE FROM {t} WHERE {k} IN ({late})')
        out.execute("DELETE FROM jobs WHERE day>'2026-12-25'");out.execute('DELETE FROM requests WHERE at>1798171200')
        for sql in later:out.execute(sql)
        out.commit()
BASE=T/'base.sqlite3';snapshot(BASE)
def dump(path):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as d:return digest([[list(r) for r in d.execute(f'SELECT * FROM {t} ORDER BY 1,2')] for t in ('requests','publication','history_item_reviews','history_review_adjudications','history_dispatch')]+[[list(r) for r in d.execute('SELECT * FROM jobs ORDER BY product,day')]])
cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());cal=cli.effective_calendar(cfg)
now=datetime(2026,12,25,4,0,tzinfo=timezone.utc)
def view(path,when=now,calendar=cal):return dp.historical(cfg,calendar,dp.read_metadata(path),when)
def counts(v):s=v['summary'];return tuple(s[k] for k in ('completed_days','processed_eight_days','pending_eight_days','raw_only_days','missing_days'))
n=0
def variant(edit):
    global n
    n+=1;path=T/f'case{n}.sqlite3'
    with closing(sqlite3.connect(BASE)) as a,closing(sqlite3.connect(path)) as b:
        a.backup(b);b.row_factory=sqlite3.Row
        # Disposable copy: the append-only triggers would stop the tampering this test needs.
        for t in b.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():b.execute(f'DROP TRIGGER "{t[0]}"')
        edit(b);b.commit()
    return path
before=dump(BASE);v=view(BASE)
if not NEW:
    check('old_version_stops_at_97_percent',counts(v)==(587,572,9,6,0),counts(v))
    print(VERSION,len(results),'passed');raise SystemExit
from independent_collector import processed_eight as pe
from independent_collector.joined_night import after_holiday,verified_nights
# 1. The fifteen days
E={e['day']:(rid,e) for rid,e in pe.release()['entries'].items()};s=v['summary']
check('all_finished_days_are_processed',counts(v)==(587,587,0,0,0) and s['raw_eight_days']==587 and s['review_days']==0,counts(v))
check('fifteen_days_name_their_release',all(v['rows'][d]['processed_release']['request_id']==rid and v['rows'][d]['state']=='hist_v2' for d,(rid,e) in E.items()) and sum('processed_release' in r for r in v['rows'].values())==15)
check('six_failed_days_stay_marked',s['repaired_order_days']==6 and v['statuses']['FAILED']==6)
check('files_match_their_seal',pe.verify_files()==pe.PIN)
check('ledger_is_not_changed_by_reading',dump(BASE)==before)
st=read_state(BASE,include_review_index=True,include_acquisition=True)
c=cli.coverage(st['jobs'],None,st['review_index'],cfg,cal,st)
check('command_line_agrees',c['acquisition']['processed_eight_days']==587,c['acquisition'])
check('command_line_has_nothing_pending',c['acquisition']['pending_eight_days']==0 and c['acquisition']['raw_only_days']==0,c['acquisition'])
for d,(rid,e) in E.items():
    scope=v['rows'][d]['processed_release']
    for kind,part in scope['sessions'].items():
        page=pe.page(cfg,scope,kind,part['rows']-2,5)
        assert len(page['rows'])==2 and page['next_offset'] is None and not page['native_gap_repair'] and not page['eligible_live']
check('all_thirty_files_can_be_read',True)
def job(b,d,f):
    m=json.loads(b.execute("SELECT manifest FROM jobs WHERE product='TMF' AND day=?",(d,)).fetchone()[0]);f(m)
    b.execute("UPDATE jobs SET manifest=? WHERE product='TMF' AND day=?",(canonical(m).decode(),d))
def everything(b):
    for d in E:job(b,d,lambda m:m.update(tampered=1))
check('changed_answers_are_not_accepted',counts(view(variant(everything)))[1]==572,counts(view(T/f'case{n}.sqlite3')))
x=view(variant(lambda b:b.execute("UPDATE jobs SET status='VALIDATED' WHERE day='2024-08-14'")))
check('changed_state_is_not_accepted','processed_release' not in x['rows']['2024-08-14'] and x['rows']['2024-08-14']['processed_eight'] is False)
def finding(b):
    r=json.loads(b.execute('SELECT record FROM history_item_reviews WHERE request_id=?',(E['2025-06-11'][0],)).fetchone()[0]);r['unassigned_rows']=3
    b.execute('UPDATE history_item_reviews SET record=? WHERE request_id=?',(canonical(r).decode(),E['2025-06-11'][0]))
check('changed_finding_is_not_accepted',view(variant(finding))['rows']['2025-06-11']['pending_eight'] is True)
# 2. Several closing trades
jobs={r['day']:(r['status'],json.loads(r['manifest'])) for r in st['jobs'] if r['product']=='TMF' and r.get('manifest')}
def answer(m):
    folder=Path(m['final'])
    with (folder/'raw.json.zst').open('rb') as z:raw=json.loads(zs.ZstdDecompressor().stream_reader(z).read())
    return {k:raw[k] for k in FIELDS},json.loads((folder/'request.json').read_bytes())
def calendar_of(m):
    from independent_collector.historical_calendar import archive,PIN
    if m['CalendarSHA256']==PIN:return archive(PIN)
    p=M/'calendar/versions'/m['CalendarSHA256']/'calendar.json'
    return Calendar(json.loads(p.read_bytes())) if p.is_file() else None
def classify(d,edit=None):
    m=jobs[d][1];c=calendar_of(m)
    if c is None:return None
    p,req=answer(m)
    if edit:edit(p)
    info,_=validate_ticks(p,req,c);return boundary.classify(p,req,c,info,m['RoundTripVerification'])
reason={d:m.get('HistoricalCloseBoundaryReview',{}).get('Reason') for d,(_,m) in jobs.items()}
many=[d for d,r in reason.items() if r=='close_exception_row_limit_exceeded'];one=sorted(d for d,r in reason.items() if r=='isolated_historical_close_exception')
got={d:classify(d) for d in many};tested={d:g for d,g in got.items() if g};late=[d for d,g in tested.items() if not g['EligibleNonblockingBoundaryOnly']]
print('several closing rows',len(many),'recomputed',len(tested),'refused',late,flush=True)
check('real_days_with_several_closing_trades',len(tested)>=20 and set(late)<={'2026-12-10'} and all(g['PolicySHA256']==digest(boundary.SEVERAL) and len(g['BoundaryExceptions'])==jobs[d][1]['UnassignedRows'] for d,g in tested.items() if d not in late),{d:g['Reason'] for d,g in tested.items()})
same=[d for d in one[::9] if calendar_of(jobs[d][1])]
check('single_closing_trade_keeps_the_old_decision',len(same)>=5 and all(classify(d)==jobs[d][1]['HistoricalCloseBoundaryReview'] for d in same),same)
check('days_outside_100_ms_still_wait',all((g:=classify(d)) is None or not g['EligibleNonblockingBoundaryOnly'] for d in ('2025-11-24','2025-12-08','2026-09-10')))
pick=next(d for d in tested if d not in late)
def later(p):p['ts'][-1]+=100_000_000
check('one_late_trade_refuses_the_day',not classify(pick,later)['EligibleNonblockingBoundaryOnly'])
# The complete publication step on the copy, as the running Collector does it.
rid=jobs[pick][1]['request_id'];m=dict(copy.deepcopy(jobs[pick][1]),HistoricalCloseBoundaryReview=tested[pick],final=str(T/'final'));(T/'final').mkdir()
(T/'final/manifest.json').write_text(json.dumps(m),encoding='utf8')
def again(b):
    for t in ('history_item_reviews','history_review_adjudications','history_item_diagnostics','history_review_ranges','history_scope_qualifications','history_review_coverage'):
        if b.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(t,)).fetchone():b.execute(f'DELETE FROM {t} WHERE request_id=?',(rid,))
    b.execute("UPDATE publication SET state='PREPARED',manifest=? WHERE id=?",(canonical(m).decode(),rid))
    u=json.dumps(dict(connections=1,bytes=1,limit_bytes=524288000,remaining_bytes=524287999))
    b.execute("UPDATE requests SET state='INFLIGHT',usage_before=? WHERE id=?",(u,rid));b.execute("UPDATE jobs SET status='DOWNLOADING',acquired=0 WHERE product='TMF' AND day=?",(pick,))
path=variant(again);state=State(path)
try:
    state.commit_publication(rid,dict(connections=1,bytes=2,limit_bytes=524288000,remaining_bytes=524287998))
    check('new_day_does_not_block_other_downloads',state.history_review() is None)
    saved=json.loads(state.db.execute('SELECT record FROM history_review_decisions WHERE request_id=?',(rid,)).fetchone()[0])
finally:state.close()
check('decision_names_the_new_rule',saved['PolicyVersion']=='HCB-002-r001' and saved['PolicySHA256']==digest(boundary.SEVERAL) and saved['TradingEngineUseAllowed'] is False)
row=dp.acquisition_source(dict(day=pick,status='PARTIAL',manifest=canonical(m).decode()),m,{rid:saved},{},{},None)
check('new_day_counts_as_processed',row['review_required'] is False and row['published_eight'] is True)
check('altered_decision_is_refused',dp.acquisition_source(dict(day=pick,status='PARTIAL',manifest=canonical(m).decode()),m,{rid:dict(saved,PolicySHA256='0'*64)},{},{},None)['review_required'] is True)
# 3. The day after a holiday
sess={x['trading_date']:x['start'] for x in cal.sessions if x['kind']=='night'}
from independent_collector.historical_calendar import archive,PIN
sess.update({x['trading_date']:x['start'] for x in archive(PIN).sessions if x['kind']=='night'})
alone={d for d,(_,m) in jobs.items() if (m.get('SessionCoverage') or {}) and isinstance(m['SessionCoverage'],dict) and m['SessionCoverage'].get('ObservedSessions')==['day'] and d in sess}
rule={d for d in jobs if d in sess and after_holiday(sess[d],d)}
print('days answered without a night',len(alone),'only by data',sorted(alone-rule),'only by rule',sorted(rule-alone),flush=True)
check('holiday_forecast_is_right_for_22_of_24_days',(len(rule),len(rule&alone))==(24,22),(len(rule),len(rule&alone)))
DAY='2026-12-28';src=jobs['2026-12-24'][1];p,req=answer(src);first=int(datetime(2026,12,24,8,45,tzinfo=timezone.utc).timestamp())*10**9
keep=[i for i,t in enumerate(p['ts']) if t>=first];p={k:[p[k][i] for i in keep] for k in FIELDS};p['ts']=[t+4*86400*10**9 for t in p['ts']]
close=int(datetime(2026,12,28,13,45,tzinfo=timezone.utc).timestamp())*10**9
for k in FIELDS:p[k]=[a for a,t in zip(p[k],p['ts']) if t<=close] if k!='ts' else p[k]
p['ts']=[t for t in p['ts'] if t<=close]
for off in (7,7,20):
    for k in FIELDS:p[k].append(close+off*10**6 if k=='ts' else p[k][-1])
fetched='2026-12-28T05:56:00+00:00';req=dict(req,requested_date=DAY,fetched_at=fetched,request_id='test1228')
info,_=validate_ticks(p,req,cal);proof=dict(src['RoundTripVerification'],Rows=len(p['ts']))
day=dict(copy.deepcopy(src),**info);day.update(requested_date=DAY,request_id='test1228',fetched_at=fetched,FetchedAt=fetched,OfficialTradingDate=DAY,RoundTripVerification=proof,HistoricalCloseBoundaryReview=boundary.classify(p,req,cal,info,proof))
check('day_after_holiday_is_answered_without_its_night',day['HistoricalCloseBoundaryReview']['Reason']==boundary.NO_NIGHT and day['UnassignedRows']==3 and day['SessionCoverage']['ObservedSessions']==['day'],(day['HistoricalCloseBoundaryReview']['Reason'],day['SessionCoverage'],day['UnassignedRows']))
off=copy.deepcopy(p);off['ts'][-1]+=100*10**6
check('late_trade_on_such_a_day_is_refused',boundary.classify(off,req,cal,validate_ticks(off,req,cal)[0],proof)['Reason']!=boundary.NO_NIGHT)
evening=datetime(2026,12,28,6,30,tzinfo=timezone.utc)
def add(change=lambda b:None,m=day):
    def edit(b):
        b.execute("INSERT INTO jobs(product,day,status,acquired,attempts,next_retry,manifest,reason) VALUES('TMF',?,'PARTIAL',1,1,0,?,'session_coverage_partial')",(DAY,canonical(m).decode()))
        # Shaped like a real finding of a whole-day answer.
        real,=b.execute("SELECT record FROM history_item_reviews WHERE json_extract(record,'$.day')='2026-12-21' AND json_extract(record,'$.contract')='TMFR1'").fetchone()
        finding=dict(json.loads(real),request_id='test1228',day=DAY,work_key='all_day:TMF:'+DAY,manifest_sha256=digest(m),reason='session_coverage_partial',reasons=['session_coverage_partial'],boundary_reason=boundary.NO_NIGHT,original_hold=None,recorded_at=fetched,unassigned_rows=3)
        b.execute('INSERT INTO history_item_reviews(request_id,record) VALUES(?,?)',('test1228',canonical(finding).decode()));change(b)
    return variant(edit)
v=view(add(),evening);r=v['rows'][DAY]
check('monday_reaches_100_percent',counts(v)==(588,588,0,0,0) and r['joined_night']['request_id']==NIGHT and r['joined_night']['lots']==164265,(counts(v),r.get('joined_night')))
item,=[i for i in v['item_reviews'] if i['request_id']=='test1228'];check('monday_is_not_listed_as_waiting',item['current']['status']=='NIGHT_JOINED')
st=read_state(T/f'case{n}.sqlite3',include_review_index=True,include_acquisition=True);c=cli.coverage(st['jobs'],None,st['review_index'],cfg,cal,st)
check('command_line_joins_the_night_too',c['joined_nights']['test1228']['request_id']==NIGHT and c['acquisition']['pending_eight_days']==0)
def waits(name,path,calendar=cal):
    x=view(path,evening,calendar)['rows'][DAY];check(name,x['pending_eight'] is True and 'joined_night' not in x)
def drop(b):b.execute('DELETE FROM gap_repair_requests WHERE request_id=?',(NIGHT,))
waits('without_the_night_the_day_waits',add(drop))
def alter(b):b.execute("UPDATE publication SET manifest=replace(manifest,'109302','109301') WHERE id=?",(NIGHT,))
waits('changed_night_is_not_accepted',add(alter))
def review(b):b.execute("UPDATE history_item_reviews SET record=replace(record,'PENDING_REVIEW','OTHER') WHERE request_id=?",(NIGHT,))
waits('changed_night_finding_is_not_accepted',add(review))
def prepared(b):b.execute("UPDATE publication SET state='PREPARED' WHERE id=?",(NIGHT,))
waits('unfinished_night_is_not_accepted',add(prepared))
waits('wrong_isolated_count_is_not_accepted',add(m=dict(day,UnassignedRows=4)))
waits('missing_day_trades_are_not_covered',add(m=dict(day,SessionCoverage=dict(day['SessionCoverage'],ObservedSessions=['night']))))
waits('quote_problem_is_not_covered',add(m=dict(day,ReviewReasons=['session_coverage_partial','no_valid_two_sided_quote_observed'])))
moved=copy.deepcopy(cal.value)
for x in moved['sessions']:
    if (x['trading_date'],x['kind'])==(DAY,'night'):x['start']='2026-12-24T15:01:00+08:00'
waits('other_night_hours_are_not_accepted',add(),Calendar(moved))
with closing(sqlite3.connect(BASE)) as d:
    rec=d.execute("SELECT p.id,p.day,p.manifest,g.gap_id,g.plan,r.state,NULL,NULL FROM gap_repair_requests g JOIN publication p ON p.id=g.request_id JOIN requests r ON r.id=p.id WHERE p.id LIKE '2116def0%'").fetchone()
check('fully_verified_night_is_usable',verified_nights([rec])['2026-12-24']['native'] is True and verified_nights([(*rec[:5],'FAILED',None,None)])=={})
with closing(sqlite3.connect(add())) as d:
    from independent_collector.joined_night import join,read_nights
    known=verified_nights(read_nights(d))
check('a_day_that_has_its_night_is_left_alone',join(DAY,dict(day,SessionCoverage=dict(day['SessionCoverage'],ObservedSessions=['day','night'])),cal,known) is None and join(DAY,day,cal,known) is not None)
# r072 also stores nights whose closing total nobody heard.
samples=MT/'records/rows72_20261225_001/samples'
for name,state in (('live_rows_without_tail','VALIDATED'),('live_rows_with_tail','FAILED'),('history_only_with_tail','FAILED'),('history_only_without_tail','FAILED')):
    s=json.loads((samples/(name+'.manifest.json')).read_bytes());plan=s['GapRepairPlan']
    row=lambda m,state=state:[(m['request_id'],plan['day'],canonical(m).decode(),plan['id'],canonical(plan).decode(),state,None,None)]
    got=verified_nights(row(s))
    check(name+'_counts_and_is_marked',got and got[plan['day']]['total_verified'] is False and got[plan['day']]['lots']==s['GapCoverageProof']['volume'],got)
    bad=copy.deepcopy(s);bad['GapCoverageProof'].update(reason='night_live_rows_mismatch',coverage_verified=False)
    check(name+'_rejected_night_never_counts',verified_nights(row(bad))=={} and verified_nights(row(s,'UNKNOWN'))=={})
# 4. The whole-night answer is asked for even when nothing was missed live
from independent_collector.night_receipts import REPLAY
ref=REPLAY[NIGHT]['reference'];plan=json.loads(sqlite3.connect(BASE).execute('SELECT plan FROM gap_repair_requests WHERE request_id=?',(NIGHT,)).fetchone()[0])
def asked(scope,ref=ref,when=now,**kw):
    row=dict(scope=scope,priority=1,observed=[],coverage=[{'last_total':ref['volume']}],gaps=[],repaired=[],sources=[],warnings=[],live_night=ref);row.update(kw)
    return night_plan.closed_nights(dict(night_native_repair=night_plan.POLICY),cal,when,[row],[],[]),row['wait_reason']
scope={k:plan[k] for k in ('day','session','product','contract','month','channel','start','end')}
got,wait=asked(scope);check('complete_holiday_night_is_still_fetched_once',len(got)==1 and wait=='waiting_history_eligibility',wait)
x,=[x for x in cal.sessions if (x['trading_date'],x['kind'])==('2026-12-24','night')]
got,wait=asked(dict(scope,day='2026-12-24',start=x['start'],end=x['end']));check('complete_ordinary_night_is_not_fetched',got==[] and wait=='no_detected_volume_gap',wait)
got,wait=asked(scope,dict(ref,close_observed=False,basis='SHIOAJI_LIVE_ROWS_V1'));check('unheard_close_is_fetched_as_r072_does',len(got)==1 and got[0]['reference']['basis']=='SHIOAJI_LIVE_ROWS_V1',wait)
check('live_ledger_and_copy_unchanged',dump(BASE)==before)
print(VERSION,len(results),'passed');(F/f'result-{NAME}.json').write_text(json.dumps(dict(version=VERSION,passed=results),indent=1),encoding='utf8')
