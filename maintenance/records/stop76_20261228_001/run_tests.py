"""Isolated checks for a stop after the broker session is already lost. No SDK, network or live store.
Usage: run_tests.py work|<slot>. Slots before r076 must show the 2026-12-25 and 12-27 behaviour: stopped, but never exits."""
import json,os,shutil,sqlite3,subprocess,sys,tempfile,time,types,uuid
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
sys.dont_write_bytecode=True
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'work'
R=F/'work' if NAME=='work' else MT/'slots'/NAME/'payload/product'
NEW='session_lost' in (R/'src/independent_collector/owner.py').read_text(encoding='utf-8')
DEPS=str(W/'runtime/deps');sys.path[:0]=[str(R/'windows'),str(R/'src'),DEPS]
from independent_collector.common import digest,load
from independent_collector.state import State
import collector_operations as ops,recovery_watchdog as dog,scheduled_close as daily
results=[];made=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
def refused(call,*a,**k):
    try:call(*a,**k)
    except Exception as e:return str(e)
    return None

def config(ws,run):
    cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());meta=ws/'metadata';meta.mkdir(exist_ok=True)
    cfg.update(run_id=run,metadata_root=str(meta),live_storage_root=str(ws/'live'),archive_root=str(ws/'archive'),historical_storage_root=str(ws/'history'),
        resource_extra_roots=[],calendar_manager_enabled=False,dashboard_enabled=False,existing_inventory_path=None,capture_gap_policy='off',historical_enabled=False)
    (ws/'live').mkdir(exist_ok=True);path=ws/(run+'.json');path.write_text(json.dumps(cfg));return cfg,path

def launch(ws,run,fault):
    cfg,path=config(ws,run);log=(ws/(run+'.log')).open('wb')
    return cfg,subprocess.Popen([sys.executable,'-B','-X','utf8',str(F/'child.py'),str(ws/'releases/X'),str(path),fault,DEPS],stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)

def wait(test,seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            if test():return True
        except (OSError,ValueError,sqlite3.Error):pass
        time.sleep(.2)
    return False
def leases(meta):
    with closing(sqlite3.connect(meta/'jobs.sqlite3')) as db:return dict(db.execute('SELECT id,state FROM leases'))

def workspace():
    ws=Path(tempfile.mkdtemp(prefix='s76_',dir=F/'tmp'))
    shutil.copytree(R/'src',ws/'releases/X/src',ignore=shutil.ignore_patterns('__pycache__'))
    (ws/'.cache').mkdir();made.append(ws);return ws

def lost(fault,reason):
    ws=workspace();meta=ws/'metadata';cfg,p=launch(ws,'RUN_A',fault)
    try:
        if not NEW:
            check(fault+': the earlier version stops capturing',wait(lambda:(meta/'stop-blocked.json').exists(),60),(ws/'RUN_A.log').read_text()[-1500:])
            time.sleep(8)
            check(fault+': the earlier version never exits',p.poll() is None and not (meta/'closed.json').exists() and leases(meta)=={'RUN_A':'STOP_BLOCKED'})
            return None
        check(fault+': the process exits by itself',wait(lambda:p.poll() is not None,60),(ws/'RUN_A.log').read_text()[-1500:])
        check(fault+': exit code is clean',p.returncode==0,(ws/'RUN_A.log').read_text()[-1500:])
    finally:
        if p.poll() is None:p.kill();p.wait()
    owner,closed=load(meta/'owner.json'),load(meta/'closed.json')
    receipt=load(meta/('shutdown_'+owner['boot_id']+'.json'))
    check(fault+': no logout is claimed',closed['Session_closed'] is False and closed['Session_logout_called'] is False and closed['Session_lost']=='ServerError' and receipt['logout_called'] is False,closed)
    check(fault+': received data is complete',closed['Capture_complete'] is True and closed['no_unknown_tail'] is True and receipt['capture']['complete'] is True)
    check(fault+': stop reason',closed['stop_reason']==reason,closed['stop_reason'])
    check(fault+': the session stays unresolved',leases(meta)=={'RUN_A':'SESSION_LOST'},leases(meta))
    with closing(sqlite3.connect(meta/'jobs.sqlite3')) as db:
        check(fault+': the file is queued for archive',db.execute("SELECT run_id,status FROM archives").fetchall()==[('RUN_A','PENDING')])
    check(fault+': recovery accepts the receipts',dog.verify_shutdown(meta,owner,lost_session=True)[0]==closed)
    check(fault+': the strict check still refuses',refused(dog.verify_shutdown,meta,owner)=='recovery_missing_clean_shutdown')
    changed={**closed,'Session_lost':'Other'};(meta/'closed.json').write_text(json.dumps(changed))
    check(fault+': receipts that disagree are refused',refused(dog.verify_shutdown,meta,owner,lost_session=True)=='recovery_missing_clean_shutdown')
    (meta/'closed.json').write_text(json.dumps({**closed,'no_unknown_tail':False}))
    check(fault+': an unknown tail is refused',refused(dog.verify_shutdown,meta,owner,lost_session=True)=='recovery_missing_clean_shutdown')
    (meta/'closed.json').write_text(json.dumps(closed))
    return ws,cfg,owner

def recovery(ws,cfg,owner):
    """The real claim, with only Windows identity, policy approval and network state replaced."""
    meta=ws/'metadata';folder=meta/'collector_recovery';folder.mkdir();now=datetime.now(timezone.utc)
    (folder/'intent.json').write_text(json.dumps({'enabled':True,'at':(now-timedelta(days=3)).isoformat()}))
    check('the owner record names this configuration',owner['config_sha256']==digest(cfg))
    old=(now-timedelta(minutes=2)).isoformat();closed=load(meta/'closed.json');closed.update(closed_at=old,closed_monotonic_ns=time.monotonic_ns()-120*dog.NS)
    (meta/'closed.json').write_text(json.dumps(closed))
    class Op:
        def __init__(self,registry):self.meta=meta;self.template=cfg;self.config=dict(cfg)
        def owner(self):return None
        def launch_in_progress(self):return False
        def prepare_long_start(self,**k):self.config=dict(cfg,run_id='RUN_B')
        def preflight(self,**k):pass
    dog.Operations=Op;dog.approved_policy=lambda op:{};dog.recovery_policy=lambda *a:None
    registry={'source_sha256':owner['source_sha256']}
    dog.network_ready=lambda:False
    check('recovery waits while Windows has no internet',refused(dog.claim,registry)=='recovery_network_unavailable' and not (folder/'attempts').exists())
    dog.network_ready=lambda:True
    op,attempt,_=dog.claim(registry);record=load(folder/'attempts'/(attempt+'.json'))
    check('recovery claims one new login',record['new_run']=='RUN_B' and record['maximum_logins']==1 and record['fault']==closed['stop_reason'],record)
    check('the same stop is never claimed twice',refused(dog.claim,registry)in('recovery_already_claimed','recovery_cooldown_or_clock','recovery_budget_exhausted'))
    return attempt

def fence(ws,cfg,attempt):
    """A recovered run cut off by a power loss must not block the next Windows boot."""
    meta=ws/'metadata';folder=meta/'collector_recovery'
    op=types.SimpleNamespace(meta=meta,root=R,registry={'workspace':str(W)},auth_path=ws/'none/AUTH.json',config=cfg)
    call=lambda:ops.Operations.launch_in_progress(op)
    check('a claim without an entry still blocks',refused(call)=='recovery_prior_start_unresolved')
    (folder/attempt).mkdir(exist_ok=True);(folder/attempt/'ENTRY.json').write_text(json.dumps({'run_id':'RUN_B'}))
    check('a claim without a lease still blocks',refused(call)=='recovery_prior_start_unresolved')
    with closing(sqlite3.connect(meta/'jobs.sqlite3')) as db:
        db.execute("INSERT INTO leases VALUES('RUN_B','RUNNING','x')");db.commit()
        check('a lease without an owner still blocks',refused(call)=='recovery_prior_start_unresolved')
        db.execute("INSERT INTO session_owners VALUES('RUN_B','{}')");db.commit()
    check('a registered run is left to the owner decision',call() is False)

def next_start(ws):
    meta=ws/'metadata';cfg,p=launch(ws,'RUN_C','none')
    try:
        check('the next start replaces the lost session',wait(lambda:leases(meta).get('RUN_C')=='RUNNING' and load(meta/'health.json').get('run_id')=='RUN_C' and load(meta/'health.json').get('session_state')=='CONNECTED',60),(ws/'RUN_C.log').read_text()[-1500:])
        boot=load(meta/'owner.json')['boot_id']
        (meta/'control.json').write_text(json.dumps({'boot_id':boot,'revision':'1','action':'stop','stop_requested':True}))
        check('a normal stop still logs out',wait(lambda:p.poll() is not None,60) and load(meta/'closed.json')['Session_logout_called'] is True and load(meta/'closed.json')['Session_lost'] is None,(ws/'RUN_C.log').read_text()[-1500:])
        check('the lost session keeps its record',leases(meta)=={'RUN_A':'SESSION_LOST','RUN_C':'CLOSED'},leases(meta))
        owner=load(meta/'owner.json');why=refused(dog.verify_shutdown,meta,owner)
        check('the strict check accepts a normal stop',why is None,(why,load(meta/'closed.json'),load(meta/('shutdown_'+owner['boot_id']+'.json'))))
    finally:
        if p.poll() is None:p.kill();p.wait()

def unsub():
    """The link is down and unsubscribing fails, but logout is confirmed."""
    ws=workspace();meta=ws/'metadata';cfg,p=launch(ws,'RUN_A','unsub')
    try:check('unsub: the process exits by itself',wait(lambda:p.poll() is not None,60) and p.returncode==0,(ws/'RUN_A.log').read_text()[-1500:])
    finally:
        if p.poll() is None:p.kill();p.wait()
    owner,closed=load(meta/'owner.json'),load(meta/'closed.json')
    check('unsub: logout is confirmed',closed['Session_logout_called'] is True and closed['Session_lost'] is None and leases(meta)=={'RUN_A':'CLOSED'})
    check('unsub: recovery accepts it',refused(dog.verify_shutdown,meta,owner,lost_session=True) is None)
    check('unsub: the strict check refuses',refused(dog.verify_shutdown,meta,owner)=='recovery_missing_clean_shutdown')

def flaky():
    """Logout fails although the link is up. The process must keep waiting for an explicit stop."""
    ws=workspace();meta=ws/'metadata';cfg,p=launch(ws,'RUN_A','flaky')
    try:
        check('flaky: started',wait(lambda:leases(meta).get('RUN_A')=='RUNNING' and load(meta/'health.json').get('session_state')=='CONNECTED',60),(ws/'RUN_A.log').read_text()[-1500:])
        time.sleep(4);boot=load(meta/'owner.json')['boot_id']
        (meta/'control.json').write_text(json.dumps({'boot_id':boot,'revision':'1','action':'stop','stop_requested':True}))
        check('flaky: an unexplained logout failure is still held',wait(lambda:(meta/'stop-blocked.json').exists(),40),(ws/'RUN_A.log').read_text()[-1500:])
        time.sleep(3);check('flaky: the process stays',p.poll() is None and not (meta/'closed.json').exists())
    finally:
        if p.poll() is None:p.kill();p.wait()

def limits():
    now=datetime.now(timezone.utc);clock=100_000*dog.NS
    past=lambda hours,fault,n:{'attempt_id':uuid.uuid4().hex,'old_run':'o%d'%n,'old_boot':'b','at':now-timedelta(hours=hours),'fault':fault,'streak':0,'claim_sequence':n,'prior_age_ns':{},'clock_ns':clock-int(hours*3600)*dog.NS,'windows_boot':'k'}
    go=lambda attempts,fault:refused(dog.attempt_guard,attempts,fault,'r','b',now-timedelta(minutes=5),now,now-timedelta(days=9),closed_ns=clock-300*dog.NS,clock_ns=clock,windows_boot='k',sustained=True)
    for fault in ('SDK_reconnect_deadline','own_SDK_session_failure'):
        check(fault+' may recover again later',go([past(5,fault,1)],fault) is None)
        check(fault+' keeps the hourly limit',go([past(.5,fault,1)],fault)=='recovery_budget_exhausted')
    def boots(hours,boot='k0'):
        """Attempts as the watchdog itself records them, oldest first."""
        out=[]
        for n,h in enumerate(hours,1):
            row=past(h,'active_writer_capacity_evidence_unavailable',n);row['windows_boot']=boot
            row['prior_age_ns']={a['attempt_id']:int((row['at']-a['at']).total_seconds()*dog.NS) for a in out if (row['at']-a['at']).total_seconds()<86400}
            out.append(row)
        return out
    writer=dog.WRITER_TIMEOUT
    old=boots((335,265,154));old[2]['prior_age_ns']={old[0]['attempt_id']:71115*dog.NS,old[1]['attempt_id']:62577*dog.NS}
    check('recoveries from earlier weeks no longer fill the daily limit',go(old,writer) is None)
    check('three recoveries within a day still stop it across a restart',go(boots((20,12,5)),writer)=='recovery_budget_exhausted')
    check('a restart does not lift the hourly limit',go(boots((.5,)),writer)=='recovery_budget_exhausted')
    stepped=past(5,writer,1);stepped['clock_ns']=clock-600*dog.NS
    check('a clock step within one boot does not lift the hourly limit',go([stepped],writer)=='recovery_budget_exhausted')
    check('other repeated faults still need the operator',go([past(5,'resource_scan_failed',1)],'resource_scan_failed')=='recovery_repeated_fault')

def close_daily(ws):
    """The 05:20 close may still power off when the link was already gone and all data is stored."""
    meta=ws/'metadata';owner=load(meta/'owner.json');cfg=load(ws/'RUN_A.json')
    op=types.SimpleNamespace(meta=meta,registry={'source_sha256':owner['source_sha256']},config=cfg,owner=lambda:None,launch_in_progress=lambda:False)
    daily.directory=dog.directory;audit={};daily.drain(op,audit)
    check('daily close records the missing logout',audit['logout'] is False and audit['lease']=='SESSION_LOST',audit)

def chain():
    check('Windows connectivity can be read',dog.network_ready() in (True,False))
    limits();ws,cfg,owner=lost('link','SDK_reconnect_deadline');close_daily(ws)
    attempt=recovery(ws,cfg,owner);next_start(ws);fence(ws,cfg,attempt)
LANES={'chain':chain,'token':lambda:lost('token','own_SDK_session_failure'),'unsub':unsub,'flaky':flaky} if NEW else {
    'link':lambda:lost('link',None),'token':lambda:lost('token',None)}

def main():
    """Each scenario has its own process and folder, so they run side by side."""
    (F/'tmp').mkdir(exist_ok=True)
    if len(sys.argv)>2:
        try:LANES[sys.argv[2]]()
        finally:
            for p in made:shutil.rmtree(p,ignore_errors=True)
        print(json.dumps(results));return
    runs={k:subprocess.Popen([sys.executable,'-B','-X','utf8',__file__,NAME,k],stdout=subprocess.PIPE,stderr=subprocess.STDOUT) for k in LANES}
    failed=[]
    for name,p in runs.items():
        out=p.communicate()[0].decode('utf-8','replace')
        if p.returncode:failed.append(name);print(name,out[-3000:])
        else:results.extend(json.loads(out.splitlines()[-1]))
    if failed:raise SystemExit('failed: '+','.join(failed))
    (F/('result-'+NAME+'.json')).write_text(json.dumps({'source':NAME,'passed':len(results),'checks':results},ensure_ascii=False,indent=1),encoding='utf-8')
    print(NAME,len(results),'passed')
main()
