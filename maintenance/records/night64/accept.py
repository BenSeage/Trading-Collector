import sys,json,sqlite3,hashlib,datetime,contextlib
from pathlib import Path
F=Path(__file__).resolve().parent
MT=F.parents[1]
W=MT.parent
R=MT/'source'
P=R/'src/independent_collector'
U=R/'dashboard/src/main.tsx'
M=W/'research_live/independent_market_collector_v3/metadata'
def read(p):return json.loads(p.read_bytes())
def write(p,s):p.write_bytes(s.encode('utf8'))
def put(p,v):write(p,json.dumps(v,ensure_ascii=False,indent=2,sort_keys=True)+'\n')
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps'),str(MT)]
def guard(ev,a):
 if ev=='import' and a[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
 if ev in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
 if ev=='sqlite3.connect' and 'mode=ro' not in str(a[0]) and not Path(a[0]).resolve().is_relative_to(F):raise RuntimeError('not fixture')
sys.addaudithook(guard)
def replace(p,x,y):
 s=p.read_bytes().decode('utf8')
 assert s.count(x)==1,(p.name,repr(x[:45]),s.count(x))
 write(p,s.replace(x,y))
import copy,shutil,io,time,bisect,tempfile,os
if len(sys.argv)>1:
 R=MT/'slots'/sys.argv[1]/'payload/product'
 sys.path.insert(0,str(R/'src'))
import zstandard as zs
from independent_collector import relocation,night16,cli,dashboard,session_quality
from independent_collector.common import Calendar,digest,canonical,stamp,file_sha
from independent_collector.gap_worker import GapObserver
from independent_collector.night_receipts import REPLAY
from independent_collector.history_schema import validate_ticks,FIELDS
from independent_collector.history import verify_files,stage,publish
from independent_collector.night_proof import night_proof,_bounds
from independent_collector.state import State
from independent_collector.dashboard_projection import gap_projection
relocation.WORKSPACE=W  # the mapped evidence root when this slot is installed
cfg=read(R/'operations/LONG_TERM_CONFIG.TEMPLATE.json')
cal=cli.effective_calendar(cfg)
evidence=read(F/'verified.json')
sample=F/'fixture'
case=F/('verify-'+(sys.argv[1] if len(sys.argv)>1 else 'src'))

case.mkdir(exist_ok=True)
out=Path(tempfile.mkdtemp(dir=case))
print('fixture',out,flush=True)
shutil.copytree(sample,out,dirs_exist_ok=True)
cfg.update(metadata_root=str(out),run_id='ISOLATED_R064')
put(out/'config.json',cfg)
path=out/'jobs.sqlite3'
shot=out/'capture_coverage.json'
ok={}
def passed(name,evidence=True):
 assert evidence,name
 ok[name]=evidence
def denied(name,fn):
 try:fn()
 except (ValueError,RuntimeError,sqlite3.DatabaseError) as e:passed(name,str(e))
 else:raise AssertionError('accepted: '+name)
def dbcopy():
 st=State.__new__(State)
 st.db=sqlite3.connect(path,isolation_level=None);st.db.row_factory=sqlite3.Row
 return st
def indexed(db):
 return {k:v for k,v in db.execute('select scope,record from capture_coverage_index')}
def ledger(db):
 return {k:digest([tuple(r) for r in db.execute('select * from '+k)]) for k in (
     'requests','publication','history_dispatch','gap_repair_requests','history_item_reviews',
     'history_budget_observations','history_scope_qualifications','history_review_adjudications','jobs')}
def runcli(*args):
 buf=io.StringIO()
 sys.argv=['collector.py',*args,'--config',str(out/'config.json'),'--json']
 with contextlib.redirect_stdout(buf):cli.main()
 return json.loads(buf.getvalue())
st=dbcopy();db=st.db
before=indexed(db);baseline=ledger(db)
rows=night16.read_ledger(db)
assert set(r['id'] for r in rows)==set(REPLAY)
tails={r['gap_id']:night16.verified_source(cfg,cal,r) for r in rows}
passed('bound_ledger',len(tails)==2)
base=read(shot)
obs=GapObserver(cfg,st)
a=obs.attempted()
assert set(tails)<=a
fresh=copy.deepcopy(base)
# priority 4 contains carried (not freshly observed) rows in r063. Preserve their SQLite priorities.
fresh['rows']=[r for r in fresh['rows'] if r['priority']!=4 or r.get('audited_night')]
snap=dict(fresh,_tails=tails)
orig=digest(base)
db.execute("CREATE TEMP TRIGGER force_fail AFTER UPDATE ON capture_coverage_index WHEN new.scope LIKE '%TMFL6%' BEGIN SELECT RAISE(ABORT, 'fixture abort'); END")
denied('rollback_error',lambda:obs._publish(copy.deepcopy(snap)))
assert before==indexed(db) and digest(read(shot))==orig
passed('rollback_atomic')
db.execute('DROP TRIGGER force_fail')
obs._publish(copy.deepcopy(snap));obs.ready=True
after=indexed(db)
changed=[k for k in before if before[k]!=after[k]]
print('changed',changed[:6],flush=True)
target=[canonical([v['plan'][k] for k in ('day','session','contract','month','channel')]).decode() for v in evidence.values()]
assert set(changed)==set(target) and set(before)==set(after)
passed('two_index_rows_only',changed)
published=read(shot)
def check_post(snap):
 qualified=[x for x in snap['rows'] if x['wait_reason']==night16.VERIFIED]
 assert len(qualified)==2
 assert not set(tails)&{c['id'] for c in snap['candidates']}
 for x in qualified:
  src=x['sources'][0]
  assert src['request_id'] in REPLAY and not src['coverage_verified'] and not src['native_tick_repair_eligible']
  assert not x.get('verified_night') and x['completeness']=='NOT_PROVEN'
  assert sum(s['kind']=='night_ohlcv_review' for s in x['sources'])==1
  was=next(r for r in base['rows'] if r.get('night_request_id')==x.get('night_request_id'))
  for key in ('coverage','observed','gaps','warnings','interruptions','repaired','quality'):
   assert x[key]==was[key]
check_post(published)
for k in target:
 assert json.loads(after[k]) in published['rows']
passed('sqlite_json_same')
assert ledger(db)==baseline and a==obs.attempted() and not obs.candidates()
passed('no_retry_unmodified_ledger',baseline)
db.close()
st=dbcopy();db=st.db
obs=GapObserver(cfg,st)
recheck={r['gap_id']:night16.verified_source(cfg,cal,r) for r in night16.read_ledger(db)}
obs._publish(dict(copy.deepcopy(fresh),_tails=recheck))
assert after==indexed(db) and read(shot)==published and a==obs.attempted()
passed('reopen_idempotent')
trim=copy.deepcopy(fresh)
trim['rows']=[r for r in trim['rows'] if r.get('night_request_id') not in tails]
obs._publish(dict(trim,_tails=tails))
check_post(read(shot))
passed('scope_aged_out_sqlite_restored')
obs._publish(dict(copy.deepcopy(fresh),_tails=tails))
row=dict(rows[0])
denied('changed_work',lambda:night16.verified_source(cfg,cal,dict(row,work_key='no')))
denied('changed_manifest',lambda:night16.verified_source(cfg,cal,dict(row,manifest=json.dumps(dict(json.loads(row['manifest']),RowCount=10)))))
denied('changed_review',lambda:night16.verified_source(cfg,cal,dict(row,record='{}')))
denied('unknown_response',lambda:night16.verified_source(cfg,cal,dict(row,response_at=None)))
denied('wrong_root',lambda:night16.verified_source(dict(cfg,historical_storage_root=str(out)),cal,row))
for table,column,field,value in [('requests','id','state','UNKNOWN'),('publication','id','state','PREPARED'),('history_dispatch','request_id','response_at',None)]:
 db.execute('begin')
 db.execute('update '+table+' set '+field+'=? where '+column+'=?',(value,row['id']))
 assert not any(x['id']==row['id'] for x in night16.read_ledger(db))
 assert row['gap_id'] in obs.attempted()
 db.rollback()
 passed('exclude_'+table)
x=next(r for r in published['rows'] if r.get('night_request_id')==row['gap_id'])
assert not night16.project(dict(x,warnings=['overlap_conflict']),tails[row['gap_id']],published['attempts'][row['gap_id']])['sources']
passed('capture_conflict')
assert ledger(db)==baseline
sql=next(t for t in session_quality.native_records.__code__.co_consts if isinstance(t,str) and 'SELECT' in t)
plan=[r[3] for r in db.execute('explain query plan '+sql)]
old=sql.replace('CROSS JOIN','JOIN')
assert sorted(map(tuple,db.execute(sql)))==sorted(map(tuple,db.execute(old))) and 'SCAN g' in plan and 'SCAN p' not in plan
passed('native_lookup_same',dict(before=[r[3] for r in db.execute('explain query plan '+old)],after=plan))
db.close()
hist=runcli('history-status')
scopes=hist['session_quality']['post_session_nights']
assert set(scopes)==set(REPLAY)
passed('history_status',hist['review_counts'])
screen=dashboard.Dashboard(cfg,{},cal,'OFFLINE_BOOT')
def diag(st,e):raise e
screen.diagnose=diag
for i in range(3):
 screen.metadata_at=None
 screen.update(dict(state='OFFLINE_FIXTURE',observed_at=stamp()))
 assert not screen.metadata_error
 assert screen.history['summary']['review_counts']==hist['review_counts']
 assert len([v for v in screen.history['item_reviews'] if v['current'].get('post_session')])==2
 assert screen.history['summary']['session_quality']==hist['session_quality']['counts']
passed('three_dashboard_refreshes',len(screen.snapshot_bytes))
for day,v in evidence.items():
 m=runcli('history-minutes','--session','night','--trading-date',day,'--night-close')
 bars=m['minutes']
 assert len(bars)==840 and len(set(t[0] for t in bars))==840
 assert sum(x[-1] for x in bars)==v['projected']['volume'] and bars[-1][1:]==v['projected']['last_ohlcv']
 assert m['request_id']==v['request'] and not m['native_gap_repair'] and m['non_additive']
 assert screen.history['rows'][day]['post_session_nights']==[scopes[m['request_id']]]
 passed('actual_minutes_'+day,dict(first=bars[0],last=bars[-1],minute_rows=len(bars),digest=digest(bars)))
 put(case/(day+'.json'),m)
denied('unrelated_day',lambda:runcli('history-minutes','--session','night','--trading-date','2026-12-22','--night-close'))
denied('day_not_night',lambda:runcli('history-minutes','--session','day','--trading-date','2026-12-23','--night-close'))
if screen.metadata_connection:screen.metadata_connection.close()
put(case/'projected.json',published)
put(case/'tests.json',dict(timestamp=stamp(),checks=ok,scope=out.name,passes=len(ok),login=0,broker=0))
print(len(ok),'passed',hist['review_counts'])
