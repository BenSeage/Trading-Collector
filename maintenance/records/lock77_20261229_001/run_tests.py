"""Isolated checks for a short wait on the queue lock. No SDK, network or live store.
Usage: run_tests.py work|source|<slot>. Slots before r077 must show the 2026-12-29 18:10 stop."""
import json,shutil,sqlite3,subprocess,sys,tempfile,threading,time,types
from contextlib import closing
from pathlib import Path
sys.dont_write_bytecode=True
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'work'
R=F/'work' if NAME=='work' else MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
NEW='STATE_LOCK_SECONDS' in (R/'src/independent_collector/history_resources.py').read_text(encoding='utf-8')
LOOP="if stats.get('FIFOReadError'):continue" in (R/'src/independent_collector/service.py').read_text(encoding='utf-8')
DEPS=str(W/'runtime/deps');sys.path[:0]=[str(R/'windows'),str(R/'src'),DEPS]
from independent_collector.common import load
import recovery_watchdog as dog
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
def refused(call,*a,**k):
    try:call(*a,**k)
    except Exception as e:return type(e).__name__+':'+str(e)
def wait(test,seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            if test():return True
        except (OSError,ValueError,sqlite3.Error):pass
        time.sleep(.2)
    return False

def run(hold,verify):
    ws=Path(tempfile.mkdtemp(prefix='l77_',dir=F/'tmp'));meta=ws/'metadata';meta.mkdir();(ws/'live').mkdir();(ws/'.cache').mkdir()
    shutil.copytree(R/'src',ws/'releases/X/src',ignore=shutil.ignore_patterns('__pycache__'))
    cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
    cfg.update(run_id='RUN_A',metadata_root=str(meta),live_storage_root=str(ws/'live'),archive_root=str(ws/'archive'),historical_storage_root=str(ws/'history'),
        resource_extra_roots=[],calendar_manager_enabled=False,dashboard_enabled=False,existing_inventory_path=None,capture_gap_policy='off',historical_enabled=False)
    path=ws/'cfg.json';path.write_text(json.dumps(cfg));log=ws/'log.txt'
    with log.open('wb') as out:
        p=subprocess.Popen([sys.executable,'-B','-X','utf8',str(F/'child.py'),str(ws/'releases/X'),str(path),'none',DEPS,str(hold)],stdout=out,stderr=out,creationflags=subprocess.CREATE_NO_WINDOW)
    try:verify(ws,meta,p,log)
    finally:
        if p.poll() is None:p.kill();p.wait()
        shutil.rmtree(ws,ignore_errors=True)

def stopped(label):
    def verify(ws,meta,p,log):
        check(label+': the process stops and exits',wait(lambda:p.poll() is not None,60) and p.returncode==0,log.read_text()[-1500:])
        owner,closed=load(meta/'owner.json'),load(meta/'closed.json');receipt=load(meta/('shutdown_'+owner['boot_id']+'.json'))
        last=closed['resource_supervision']['C_work_tracking']['last_progress_check']
        check(label+': for the same reason as on 12-29',closed['stop_reason']==dog.WRITER_TIMEOUT and last['reason']=='fifo_status_lock_timeout' and last['current']=={},(closed['stop_reason'],last))
        dog.verify_shutdown(meta,owner)
        call=lambda c=closed,r=receipt:dog.writer_closure(ws/'live',owner,c,r)
        if not NEW:
            check(label+': recovery refuses it, as on 12-29',refused(call)=='Blocked:recovery_writer_closure_unqualified');return
        proof=call();check(label+': recovery accepts the complete capture',proof['writer_stop']=='fifo_status_lock_timeout' and proof['verified'],proof)
        def changed(edit,which=0):
            pair=[json.loads(json.dumps(closed)),json.loads(json.dumps(receipt))];edit(pair[which]);return refused(call,*pair)
        track=lambda v:v['resource_supervision']['C_work_tracking']
        no='Blocked:recovery_writer_closure_unqualified'
        check(label+': a dropped event is refused',changed(lambda v:v['capture']['counters'].update(DroppedEvents=1),1)==no)
        check(label+': a queued event is refused',changed(lambda v:v['capture']['counters'].update(QueueDepth=1),1)==no)
        check(label+': a failed writer is refused',changed(lambda v:v['writer_final'].update(sqlite_error='x'),1)==no)
        check(label+': receipts that disagree are refused',changed(lambda v:track(v)['stop_latch'].update(monotonic_ns=1))==no)
        check(label+': an unexpected sample is refused',changed(lambda v:track(v)['last_progress_check'].update(current={'Accepted':1}))==no)
        check(label+': a different file is refused',changed(lambda v:v['capture'].update(complete=False),1)=='Blocked:recovery_capture_proof_mismatch')
    return verify

def continues(ws,meta,p,log):
    check('0.6 s: the lock was held',wait(lambda:'HELD' in log.read_text(),60),log.read_text()[-1500:])
    before=load(meta/'health.json')['capture'].get('CommittedEvents',0)
    check('0.6 s: capture goes on',wait(lambda:load(meta/'health.json')['capture']['CommittedEvents']>before+15,30) and p.poll() is None)
    h=load(meta/'health.json');check('0.6 s: no stop was requested',h['state']=='RUNNING' and h['resource_supervision']['stop_required'] is False,h['state'])
    (meta/'control.json').write_text(json.dumps({'boot_id':h['boot_id'],'revision':'1','action':'stop','stop_requested':True}))
    check('0.6 s: a normal stop is still clean',wait(lambda:p.poll() is not None,60) and load(meta/'closed.json')['stop_reason']=='operator_stop' and load(meta/'closed.json')['Capture_complete'] is True)

def loop(ws,meta,p,log):
    """Only the main loop's own read fails, as in a wait that starts between pump() and that read."""
    name='main loop read: '
    check(name+'it failed',wait(lambda:'UNREADABLE' in log.read_text(),60),log.read_text()[-1500:])
    if not LOOP:
        check(name+'the old loop stops without a reason',wait(lambda:p.poll() is not None,60) and load(meta/'closed.json')['stop_reason'] is None);return
    before=load(meta/'health.json')['capture'].get('CommittedEvents',0)
    check(name+'capture goes on',wait(lambda:load(meta/'health.json')['capture']['CommittedEvents']>before+15,30) and p.poll() is None)
    h=load(meta/'health.json');check(name+'no stop was requested',h['state']=='RUNNING' and h['resource_supervision']['stop_required'] is False,h['state'])
    (meta/'control.json').write_text(json.dumps({'boot_id':h['boot_id'],'revision':'1','action':'stop','stop_requested':True}))
    check(name+'a normal stop is still clean',wait(lambda:p.poll() is not None,60) and load(meta/'closed.json')['stop_reason']=='operator_stop' and load(meta/'closed.json')['Capture_complete'] is True)

def reads():
    """The supervisor's own deadline read uses the same limit."""
    from independent_collector.history_resources import MeasuredIngress
    q=MeasuredIngress(run_id='X')
    def held(seconds):
        ready=threading.Event()
        def hold():
            with q._state_lock:ready.set();time.sleep(seconds)
        t=threading.Thread(target=hold);t.start();ready.wait();began=time.monotonic();out=refused(q.progress_snapshot);took=time.monotonic()-began;t.join();return out,took
    short,long=held(.5),held(3)
    check('deadline read after a short wait',(short[0] is None)==NEW,short)
    check('deadline read is still bounded',long[0]=='TimeoutError:fifo_progress_lock' and long[1]<2.6,long)

LANES={'reads':reads,'loop':lambda:run('loop',loop),'short':lambda:run(.6,continues if NEW else stopped('0.6 s')),**({'long':lambda:run(12,stopped('12 s'))} if NEW else {})}
def main():
    (F/'tmp').mkdir(exist_ok=True)
    if len(sys.argv)>2:
        LANES[sys.argv[2]]();print(json.dumps(results));return
    runs={k:subprocess.Popen([sys.executable,'-B','-X','utf8',__file__,NAME,k],stdout=subprocess.PIPE,stderr=subprocess.STDOUT) for k in LANES};failed=[]
    for name,p in runs.items():
        out=p.communicate()[0].decode('utf-8','replace')
        if p.returncode:failed.append(name);print(name,out[-3000:])
        else:results.extend(json.loads(out.splitlines()[-1]))
    if failed:raise SystemExit('failed: '+','.join(failed))
    (F/('result-'+NAME+'.json')).write_text(json.dumps({'source':NAME,'passed':len(results),'checks':results},ensure_ascii=False,indent=1),encoding='utf-8')
    print(NAME,len(results),'passed')
main()
