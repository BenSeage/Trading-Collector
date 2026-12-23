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
from independent_collector.night_plan import validate_plan
import uuid
tests=[]
def reject(name,fn,why):
 try:fn()
 except ValueError as e:
  assert str(e)==why,(str(e),why)
  tests.append(name)
 else:raise AssertionError(name)
day='2026-12-23'
ev=evidence[day]
plan=ev['plan']
with contextlib.closing(sqlite3.connect((sample/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True)) as orig:
 orig.row_factory=sqlite3.Row
 def original(table,col):
  return dict(orig.execute('select * from '+table+' where '+col+'=?',(ev['request'],)).fetchone())
 req=original('requests','id')
 pub=original('publication','id')
 dispatch=original('history_dispatch','request_id')
 g=original('gap_repair_requests','request_id')
 clean=read(Path(json.loads(orig.execute("select manifest from publication where id='ccdd48786567471b992aaf4af9270658'").fetchone()[0])['final'])/'manifest.json')
def arrays(m):
 with (Path(m['final'])/'raw.json.zst').open('rb') as z,zs.ZstdDecompressor().stream_reader(z) as d:a=json.loads(d.read(268435457))
 return {k:a[k] for k in FIELDS}
assert night_proof(arrays(clean),clean['GapRepairPlan'])==clean['GapCoverageProof']
tests.append('12/22 unchanged strict proof')
m=json.loads(pub['manifest'])
data=arrays(m)
meta=read(Path(m['final'])/'request.json')
oldcal=read(sample/'calendar/versions'/ev['calendar']/'calendar.json')
info,cols=validate_ticks(data,meta,Calendar(oldcal))
def verify():
 return night_proof(data,plan,partial=(info,cols))
reject('strict excludes tail',lambda:night_proof(data,plan),'night_official_mismatch')
close=_bounds(plan)[1]*10**9
i=ev['projected']['tail_row']
t=data['ts'][i]
for ms in (1,100000000):
 data['ts'][i]=close+ms
 assert verify()['tail_offset_ns']==ms
 tests.append('allowed_match_ns_'+str(ms))
data['ts'][i]=close+100000001
reject('offset over 100ms',verify,'night_tail_scope_or_quality')
data['ts'][i]=t
info['SessionCoverage']['UnassignedRows']=2
reject('two tails',verify,'night_tail_scope_or_quality')
info['SessionCoverage']['UnassignedRows']=1
cols['official_trading_date'][3]='2026-12-22'
reject('other calendar',verify,'night_tail_scope_or_quality')
cols['official_trading_date'][3]=day
info['ReviewReasons'].append('no_valid_night_two_sided_quote')
reject('independent quality failure',verify,'night_tail_scope_or_quality')
info['ReviewReasons'].pop()
data['ts'][2]=data['ts'][0]-1
reject('timestamp regression',verify,'night_source_columns_or_order')
data['ts'][2]=cols['ts'][2]
data['volume'][i]=0
reject('invalid amount',verify,'night_source_trade')
data['volume'][i]=2
reject('wrong volume',verify,'night_official_mismatch')
data['volume'][i]=1
px=data['close']
j=next(j for j in range(1,i) if data['ts'][j]//10**9==data['ts'][j-1]//10**9 and px[j]!=px[j-1] and data['volume'][j]==data['volume'][j-1])
px[j],px[j-1]=px[j-1],px[j]
reject('same second and total but altered order',verify,'night_official_mismatch')
px[j],px[j-1]=px[j-1],px[j]
reject('wrong physical month',lambda:validate_plan(dict(plan,month='202612'),cal),'night_scope_mismatch')
assert verify()==ev['projected']
tests.append('unmodified proof after counterexamples')
# Independent synthetic Request on an isolated clone. No network or SDK.
with tempfile.TemporaryDirectory(dir=case) as tmp:
 work=Path(tmp)
 cfg.update(metadata_root=str(work),historical_storage_root=str(work/'history'))
 for folder in ('night-references','calendar'):shutil.copytree(sample/folder,work/folder)
 db=sqlite3.connect(work/'jobs.sqlite3',isolation_level=None);db.row_factory=sqlite3.Row
 with contextlib.closing(sqlite3.connect((sample/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True)) as c:
  for sql, in c.execute("select sql from sqlite_master where type='table' and name not like 'sqlite_%'"):db.execute(sql)
 rid=uuid.uuid4().hex
 assert rid not in REPLAY
 meta.update(request_id=rid)
 fresh=stage(work/'history',rid,data,meta,oldcal,dependencies=cfg['dependency_path'])
 publish(fresh,work/'history')
 assert fresh['GapCoverageProof']==ev['projected']
 def insert(table,row):
  db.execute('insert into '+table+'('+','.join(row)+') values('+','.join('?'*len(row))+')',tuple(row.values()))
 insert('requests',dict(req,id=rid,state='INFLIGHT',usage_after=None,reason=None))
 insert('publication',dict(pub,id=rid,state='PREPARED',manifest=canonical(fresh).decode()))
 insert('gap_repair_requests',dict(g,request_id=rid))
 insert('history_dispatch',dict(dispatch,request_id=rid))
 st=State.__new__(State);st.db=db
 st.commit_publication(rid,json.loads(req['usage_after']))
 assert db.execute("select count(*) from history_budget_observations").fetchone()[0]==1
 assert not st.history_review()
 tests.append('simulated prepare to commit and individual review')
 match,=night16.read_ledger(db)
 verified=night16.verified_source(cfg,cal,match)
 assert verified['request_id']==rid and verified['tail_lots']==1
 tests.append('new id accepts with no allowlist')
 # Run the real scheduler scan and publication code. Reference and all inputs local.
 from independent_collector.night_plan import closed_nights
 record=next(r for r in read(sample/'capture_coverage.json')['rows'] if r.get('night_request_id')==plan['id'])
 record.pop('night_reference');record.pop('night_request_id')
 scanrows=[record];revs=[]
 proposals=closed_nights(dict(cfg,night_repair_seed={}),cal,datetime.datetime.fromisoformat('2026-12-23T09:00:00+08:00'),scanrows,[],revs)
 assert [c['id'] for c in proposals]==[plan['id']]
 ob=GapObserver(cfg,st)
 ob._publish(dict(policy='IMDC_CAPTURE_COVERAGE_v1',observed_at=stamp(),state='ASSESSED',rows=scanrows,candidates=proposals,_tails={plan['id']:verified}))
 ob.ready=True
 assert not ob.candidates() and not ob.snapshot['candidates'] and ob.snapshot['rows'][0]['wait_reason']==night16.VERIFIED
 assert db.execute('select count(*) from history_dispatch').fetchone()[0]==1
 tests.append('automatic scope and no duplicate dispatch')
 page=night16.read_minutes(cfg,cal,day,rid)
 assert len(page['minutes'])==840 and sum(r[-1] for r in page['minutes'])==268115
 tests.append('new request actual minute path')
 receipt=work/'night-references'/(plan['reference']['zip_sha256']+'.zip')
 receipt.write_bytes(b'invalid-fixture')
 reject('unbound TAIFEX zip',lambda:night16.verified_source(cfg,cal,match),'capture_closed_SHA_mismatch')
 db.close()
put(case/'safety.json',dict(at=stamp(),passed=tests,total=len(tests),synthetic_request=rid,broker_calls=0,downloads=0))
print(len(tests),tests[-4:])
