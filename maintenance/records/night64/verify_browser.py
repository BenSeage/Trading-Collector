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
 if ev=='socket.connect' and a[1][0]!='127.0.0.1' or ev=='socket.getaddrinfo' and a[0]!='127.0.0.1':raise RuntimeError('network forbidden')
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

import http.client,subprocess,re,socket
assert len(sys.argv)>1
proof=read(MT/'slots'/sys.argv[1]/'receipt.json')['proof']
fixture=case/read(case/'tests.json')['scope']
with socket.socket() as bind:
 bind.bind(('127.0.0.1',0))
 port=bind.getsockname()[1]
cfg.update(metadata_root=str(fixture),dashboard_port=port,run_id='TEST_NIGHT064')
app=dashboard.Dashboard(cfg,dict(source_sha256=proof['source']),cal,'TEST_ONLY')
stats={}
def get(route):
 c=http.client.HTTPConnection('127.0.0.1',port,timeout=12)
 try:
  c.request('GET',route);r=c.getresponse()
  if route=='/api/events':
   first=[r.readline() for _ in range(3)]
   assert first[1]==b'event: snapshot\n'
   raw=first[2][6:]
  else:raw=r.read()
  stats[route]=dict(status=r.status,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
  assert r.status==200,(route,r.status,raw[:110])
  return json.loads(raw) if route.startswith('/api/') else raw
 finally:c.close()
assert app.start().state=='LISTENING',app.diagnostics
try:
 def health():
  return dict(state='OFFLINE_FIXTURE',observed_at=stamp(),historical_scheduler=dict(policy='TEST',blocking_reasons=['collector_not_running'],observed_at=stamp(),last_request=dict(
   id=evidence['2026-12-23']['request'],day='2026-12-23',publication_state='COMMITTED',state='FAILED'),last_request_reason='gap_coverage_review_required'))
 app.offer(health())
 for _ in range(60):
  if app.sequence or app.diagnostics:break
  time.sleep(.1)
 assert app.history and not app.metadata_error,(app.metadata_error,app.diagnostics)
 for asset,expected in read(R/'DASHBOARD_BUILD.json')['files'].items():
  assert hashlib.sha256(get('/'+asset)).hexdigest()==expected
 snap=get('/api/events')
 assert snap['version']==proof['version'] and snap['source_sha256']==proof['source']
 hist=get('/api/history/status')
 assert not hist['metadata_stale'] and hist['summary']['review_counts']['night_post_session']==2
 assert sum(bool(x.get('post_session')) for x in snap['history']['capture_gaps']['rows'])==2
 result={}
 for day,ev in evidence.items():
  route='/api/history/minutes/'+day+'?session=night&view=night-close'
  m=get(route);assert not m['metadata_stale'] and all(m[k]==v for k,v in read(case/(day+'.json')).items())
  assert m['minutes'][-1][0][11:19]=='04:59:00'
  result[day]=dict(rows=len(m['minutes']),last=m['minutes'][-1],volume=sum(x[-1] for x in m['minutes']))
 coverage=get('/api/history/coverage?year=2026')
 scoped=[v for v in coverage['rows'] if v.get('post_session_nights')]
 assert len(scoped)==2
 print('http',result,flush=True)
 put(case/'http.json',dict(at=stamp(),result=result,assets=proof,stats=stats,control_actions=0,real_owner=False))
 brave=Path('C:/Program Files/BraveSoftware/Brave-Browser/Application/brave.exe')
 profile=Path(tempfile.mkdtemp(dir=case,prefix='offline-web-'))
 screenshot=case/'history.png'
 flags=[str(brave),'--headless=new','--no-first-run','--no-default-browser-check','--disable-background-networking',
  '--disable-sync','--disable-extensions','--disable-component-update','--disable-gpu','--disable-default-apps',
  '--disable-features=BraveRewards,BraveWallet,Translate,OptimizationHints,MediaRouter','--disable-brave-update',
  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+str(profile),'--window-size=1640,2250',
  app.origin+'/#history']
 flags=[str(MT/'toolchain/node.exe'),str(F/'isolated-dom.mjs'),*flags]
 proc=subprocess.run(flags,stdin=subprocess.DEVNULL,capture_output=True,timeout=42,creationflags=subprocess.CREATE_NO_WINDOW|subprocess.BELOW_NORMAL_PRIORITY_CLASS)
 dom=proc.stdout.decode('utf8')
 cards=re.findall('<div class="night-proof">.*?</details></div>',dom,re.S)
 print('browser',proc.returncode,len(dom),'cards',len(cards),screenshot.is_file(),flush=True)
 if not cards or proc.returncode:print('text',re.sub('<[^>]+>',' ',dom)[-410:],proc.stderr.decode('utf8','replace')[-990:])
 assert proc.returncode==0 and len(cards)>=4
 for q,v in REPLAY.items():
  assert q in dom and str(v['proof']['tail_row']) in dom
  assert format(v['proof']['volume'],',') in dom and '原月夜盤事後核驗通過' in dom
 assert '逐筆完整性、即時收件與五檔未補證' in dom
 write(case/'cards.html','<!doctype html><meta charset="utf-8"><title>r064 Brave DOM</title>'+'\n'.join(cards))
 put(case/'browser.json',dict(brave=str(brave),timestamp=stamp(),dom_blocks=len(cards),card_sha256=file_sha(case/'cards.html'),screenshot=file_sha(screenshot),status='PASS',sdk=0))
finally:app.close()
