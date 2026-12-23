"""Read-only installed release check. Use this installation's Python with -I -B."""
if not __debug__:raise RuntimeError('Do not use optimized mode for this check')
import sys,os,json,ntpath,hashlib
from pathlib import Path
from importlib import metadata,util
attempts=[]
def reject(path):
 if not isinstance(path,(str,bytes,os.PathLike)):return
 n=os.fsdecode(path).replace('/','\\').lower().replace('%5c','\\')
 if '\\tmf-analyzer\\' in n+'\\' or '\\tmf-analyzer.isolated-' in n:
  attempts.append('legacy')
  raise PermissionError('legacy workspace disabled')
def guard(event,args):
 if event in ('socket.connect','socket.getaddrinfo','subprocess.Popen','os.mkdir','os.remove','os.rmdir','os.rename','os.replace','sqlite3.connect'): raise RuntimeError('offline only '+event)
 if event=='import' and args[0].split('.')[0]=='shioaji': raise RuntimeError('no SDK')
 if event in ('open','os.scandir','os.listdir','os.chdir'):
  reject(args[0])
  if event=='open' and args[2] & (os.O_CREAT|os.O_WRONLY|os.O_RDWR|os.O_TRUNC):raise RuntimeError('read only')
sys.addaudithook(guard)
def wrap(f):
 def run(p,*a,**kw):
  reject(p)
  return f(p,*a,**kw)
 return run
for lib,keys in ((os,['stat','lstat','readlink','access']),(ntpath,['_getfinalpathname','isfile','isdir','exists'])):
 for k in keys:
  if hasattr(lib,k):setattr(lib,k,wrap(getattr(lib,k)))
try:os.stat('C:/Users/bg012/tmf-analyzer/README.md')
except PermissionError:assert len(attempts)==1
else:raise RuntimeError('guard')
attempts.clear()
root=Path(__file__).resolve().parents[1]
base=(root/'daily').resolve() if root.name=='trading-engine' else root
os.chdir(base)
read=lambda p:json.loads(Path(p).read_bytes())
if base.name=='daily':
 sys.path.insert(0,str(base))
 from product_files import verify_product,ROOT,WEB
 from trading_engine.database import PATCHED,sqlite3
 sys.path.insert(0,str(base/'sdk'))
 m=verify_product()
 assert Path(sys.executable).resolve()==Path(m['python']).resolve() and PATCHED and sqlite3.sqlite_version=='3.51.3'
 spec=util.find_spec('shioaji')
 assert metadata.version('shioaji')=='1.8.1' and Path(spec.origin).resolve()==ROOT/'sdk/shioaji/__init__.py'
 print('Engine',m['executionRevision'], 'SQLite',sqlite3.sqlite_version,'private SDK path',spec.origin,'version',metadata.version('shioaji'))
else:
 assert base.name=='trading-collector'
 ops=base/'tools/collector-operations'
 reg=read(ops/'collector-current.json');cfg=read(reg['config']);release=Path(reg['collector_root'])
 sys.path[:0]=[str(ops),str(release/'src'),str(release/'windows')]
 from independent_collector.service import source_files
 from independent_collector.operation_policy import policy
 from independent_collector.relocation import index,verified_evidence, capture_path
 from recovery_watchdog import recovery_policy
 files=source_files()
 assert reg['source_sha256']==hashlib.sha256(json.dumps(files,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
 p=policy(cfg,reg['source_sha256'])
 recovery_policy(p,reg)
 assert all(verified_evidence(k).resolve(strict=True).is_relative_to(base) for k in index()['evidence'])
 assert all(capture_path(k)==base/v for k,v in index()['files'].items())
 print('Collector',reg['version'],len(files),len(index()['evidence']),len(index()['files']),p['HistoryTrafficReservePercent'])
assert not attempts and 'shioaji' not in sys.modules
print('legacy access attempts:',len(attempts),'SDK imported:', 'shioaji' in sys.modules)
