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

from independent_collector import gap_worker
work=Path(tempfile.mkdtemp(dir=case))
shutil.copytree(sample,work,dirs_exist_ok=True)
cfg.update(metadata_root=str(work),live_storage_root=str(work/'live'))
st=State.__new__(State)
st.db=sqlite3.connect(work/'jobs.sqlite3',isolation_level=None);st.db.row_factory=sqlite3.Row
current=read(work/'capture_coverage.json')
# Substitute only the old observation: no capture read, archive, calendar fetch or SDK.
def capture(*args,check_writer):
 shot=copy.deepcopy(current)
 shot['rows']=[r for r in shot['rows'] if r.get('priority')!=4 or r.get('audited_night')]
 check_writer()
 return shot
gap_worker.observe=capture
results=[]
for i in range(2):
 ob=GapObserver(cfg,st)
 args=(cal,datetime.datetime.now(datetime.timezone.utc),work/'live/isolated_run/capture.sqlite3',{},'fixture')
 ob.poll(*args)
 ob.work.result(timeout=15)
 ob.poll(*args)
 assert ob.ready and ob.error is None,(ob.error,ob.snapshot.get('source_review'))
 eligible=[r for r in ob.snapshot['rows'] if r.get('wait_reason')==night16.VERIFIED]
 assert {r['sources'][0]['request_id'] for r in eligible}==set(REPLAY)
 assert not ob.candidates()
 results.append([digest(r) for r in eligible])
assert results[0]==results[1]
st.db.close()
pre=read(MT/'slots/night64/receipt.json')
final=read(MT/'slots/r064/receipt.json')
same=[k for k in final['files'] if k.startswith('product/src/') and k.endswith('.py')]
assert same and all(final['files'][k]==pre['files'][k] for k in same)
base=read(MT/'slots/night64/payload/product/SOURCE_MANIFEST.json')
assert file_sha(MT/'slots/night64/payload/product/src/independent_collector/night_proof.py')==file_sha(R/'src/independent_collector/night_proof.py')
put(case/'observer.json',dict(poll='PASS',repeat_after_reopen='PASS',replaced_input='archived capture observation from r063; no live scan',result=results,PythonFilesIdentical=len(same),safety_receipt=file_sha(F/'verify-night64/safety.json')))
print('actual poll and index reopen passed',len(same))
