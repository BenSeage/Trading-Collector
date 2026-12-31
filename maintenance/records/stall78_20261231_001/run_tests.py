"""Isolated checks for a slow disk write. No SDK, network or live store.
Usage: run_tests.py source|<slot>. Slots before r078 must show the 2026-12-31 stops."""
import json,shutil,sqlite3,subprocess,sys,tempfile,time
from contextlib import closing
from pathlib import Path
sys.dont_write_bytecode=True
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
NEW='MAX_STALL_SECONDS=60.0' in (R/'src/independent_collector/resource_supervision.py').read_text(encoding='utf-8')
DEPS=str(W/'runtime/deps');sys.path[:0]=[str(R/'windows'),str(R/'src'),DEPS]
from independent_collector.common import load
import recovery_watchdog as dog
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
def wait(test,seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            if test():return True
        except (OSError,ValueError,sqlite3.Error):pass
        time.sleep(.2)
    return False
def saved(ws):
    """Every accepted event is in the file once and in order."""
    with closing(sqlite3.connect((ws/'live/RUN_A/capture.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        return [r[0] for r in db.execute('SELECT seq FROM events ORDER BY id')]

def run(label,plan,verify,*,probes=False,queue=None):
    ws=Path(tempfile.mkdtemp(prefix='s78_',dir=F/'tmp'));meta=ws/'metadata';meta.mkdir();(ws/'live').mkdir();(ws/'.cache').mkdir()
    shutil.copytree(R/'src',ws/'releases/X/src',ignore=shutil.ignore_patterns('__pycache__'))
    cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
    cfg.update(run_id='RUN_A',metadata_root=str(meta),live_storage_root=str(ws/'live'),archive_root=str(ws/'archive'),historical_storage_root=str(ws/'history'),
        resource_extra_roots=[],calendar_manager_enabled=False,dashboard_enabled=False,existing_inventory_path=None,capture_gap_policy='off',historical_enabled=False)
    if queue:cfg['live_queue_capacity']=queue
    path=ws/'cfg.json';path.write_text(json.dumps(cfg));log=ws/'log.txt'
    with log.open('wb') as out:
        p=subprocess.Popen([sys.executable,'-B','-X','utf8',str(F/'child.py'),str(ws/'releases/X'),str(path),'none',DEPS,plan,'1' if probes else '0'],stdout=out,stderr=out,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        check(label+': a write hangs',wait(lambda:'HUNG' in log.read_text(),60),log.read_text()[-1500:])
        verify(label,ws,meta,p,log)
    finally:
        if p.poll() is None:p.kill();p.wait()
        shutil.rmtree(ws,ignore_errors=True)

def continues(label,ws,meta,p,log):
    check(label+': the write returns',wait(lambda:'RELEASED' in log.read_text(),90) and p.poll() is None,log.read_text()[-1500:])
    before=load(meta/'health.json')['capture'].get('CommittedEvents',0)
    check(label+': capture goes on',wait(lambda:load(meta/'health.json')['capture']['CommittedEvents']>before+100,60) and p.poll() is None,log.read_text()[-1500:])
    h=load(meta/'health.json');review=h['resource_supervision']['C_work_tracking']['recheck']
    check(label+': no stop was requested',h['state']=='RUNNING' and h['resource_supervision']['stop_required'] is False,h['state'])
    check(label+': the review was closed',review['outcome'] in ('drained','caught_up'),review['outcome'])
    (meta/'control.json').write_text(json.dumps({'boot_id':h['boot_id'],'revision':'1','action':'stop','stop_requested':True}))
    check(label+': a normal stop is still clean',wait(lambda:p.poll() is not None,60) and load(meta/'closed.json')['stop_reason']=='operator_stop' and load(meta/'closed.json')['Capture_complete'] is True)
    complete(label,ws,meta)

def complete(label,ws,meta):
    owner=load(meta/'owner.json');n=load(meta/('shutdown_'+owner['boot_id']+'.json'))['capture']['counters'];rows=saved(ws)
    check(label+': nothing accepted is missing',n['Accepted']==n['CommittedEvents']==len(rows) and rows==list(range(1,len(rows)+1)) and not n['QueueOverflow'] and not n['DroppedEvents'],(n,len(rows)))
    return owner

def stopped(low,high):
    def verify(label,ws,meta,p,log):
        check(label+': the process stops and exits',wait(lambda:p.poll() is not None,150) and p.returncode==0,log.read_text()[-1500:])
        owner=complete(label,ws,meta);closed=load(meta/'closed.json');receipt=load(meta/('shutdown_'+owner['boot_id']+'.json'))
        track=closed['resource_supervision']['C_work_tracking'];last=track['last_progress_check'];took=track['stop_latch']['monotonic_ns']/1e9-(last['pending_since'] or 0)
        check(label+': for a write without progress',closed['stop_reason']==dog.WRITER_TIMEOUT and last['reason'] in ('no_commit_progress','oldest_pending_limit'),(closed['stop_reason'],last))
        check(f'{label}: after {low} to {high} s',low<=took<=high,took)
        dog.verify_shutdown(meta,owner);proof=dog.writer_closure(ws/'live',owner,closed,receipt)
        check(label+': automatic recovery accepts it',proof['verified']['SQLiteIntegrity']=='ok',proof)
    return verify

def too_long(label,ws,meta,p,log):
    """The write outlasts the stop's own 10 second drain, as before r078: events go to a separate file and a person decides."""
    check(label+': the process stops and exits',wait(lambda:p.poll() is not None,150),log.read_text()[-1500:])
    owner=load(meta/'owner.json');closed=load(meta/'closed.json');receipt=load(meta/('shutdown_'+owner['boot_id']+'.json'));n=receipt['capture']['counters']
    kept=list((ws/'live/RUN_A').glob('uncommitted_batch_*.json'))
    check(label+': unsaved events are counted and kept',n['Accepted']==n['CommittedEvents']+n['UncommittedEvents'] and n['UncommittedEvents']>0 and len(saved(ws))==n['CommittedEvents'] and len(kept)==1,(n,kept))
    try:dog.verify_shutdown(meta,owner);dog.writer_closure(ws/'live',owner,closed,receipt)
    except dog.Blocked as error:check(label+': automatic recovery refuses it',True)
    else:raise AssertionError(label+': recovery accepted an incomplete file')

LANES={'18 s':('18',continues if NEW else stopped(9,17)),'12 s twice':('12,12',continues if NEW else stopped(9,40)),
       **({'50 s':('50',continues),'50 s with hung probes':('50',continues,dict(probes=True)),'20 s three times':('20,20,20',continues),
           '64 s':('64',stopped(55,63)),'half-full queue':('22',stopped(12,20),dict(queue=300)),'85 s':('85',too_long)} if NEW else {'40 s':('40',too_long)})}
def main():
    (F/'tmp').mkdir(exist_ok=True)
    if len(sys.argv)>2:
        plan,verify,*more=LANES[sys.argv[2]];run(sys.argv[2],plan,verify,**(more[0] if more else {}));print(json.dumps(results));return
    runs={k:subprocess.Popen([sys.executable,'-B','-X','utf8',__file__,NAME,k],stdout=subprocess.PIPE,stderr=subprocess.STDOUT) for k in LANES};failed=[]
    for name,p in runs.items():
        out=p.communicate()[0].decode('utf-8','replace')
        if p.returncode:failed.append(name);print(name,out[-3500:])
        else:results.extend(json.loads(out.splitlines()[-1]))
    if failed:raise SystemExit('failed: '+','.join(failed))
    (F/('result-'+NAME+'.json')).write_text(json.dumps({'source':NAME,'passed':len(results),'checks':results},ensure_ascii=False,indent=1),encoding='utf-8')
    print(NAME,len(results),'passed')
main()
