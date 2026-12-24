"""Isolated checks for the r068 archive fixes. No SDK, network, live database or approval.
Usage: run_tests.py source|<slot>. Running it on slot r067 must reproduce the old defects."""
import hashlib,json,sqlite3,sys,tempfile,time
from datetime import datetime,timedelta,timezone
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and not str(args[0]).replace('file:///','').replace('\\','/').startswith(F.as_posix()):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from independent_collector import VERSION,archive_maintenance,sqlite_archive
from independent_collector.archive_maintenance import ArchiveMaintenance
from independent_collector.capture.ingress import Ingress
from independent_collector.capture.recovery import assign_fifo
from independent_collector.capture.storage import CaptureStore
from independent_collector.common import aware
from independent_collector.state import State
NEW=int(VERSION[-3:])>=68
CONTRACT={'TMFA7':{'Product':'TMF','ContractMonth':'202701','SubscriptionAlias':None}}
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append({'check':name,**({'detail':detail} if detail is not None else {})})

def capture(tmp,run,rows=20,reader=False):
    """One closed Run. An open reader makes SQLite leave its WAL behind, as on 2026-12-24."""
    folder=tmp/'live'/run;folder.mkdir(parents=True);path=folder/'capture.sqlite3'
    ingress=Ingress(20000,'test_fixture',run_id=run,sdk_version='x');store=CaptureStore(path,run,'test_fixture',CONTRACT)
    def add(n):
        for i in range(n):ingress.capture('Tick',None,{'code':'TMFA7','datetime':'2026-12-23T09:00:00','close':20000,'volume':1,'total_volume':store.last_sequence+i+1,'tick_type':1,'simtrade':False})
        batch=assign_fifo(ingress.take_batch(256,.01),store.last_sequence);ingress.assigned(batch);store.append_batch(batch);ingress.committed(batch)
    add(rows//2);link=None
    if reader:
        link=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,isolation_level=None);link.execute('BEGIN');link.execute('SELECT count(*) FROM events').fetchone()
    add(rows-rows//2);store.db.execute('PRAGMA busy_timeout=50');store.close()
    proof={'writer_closed':True,'unknown_tail':False,'CaptureRunId':run,'DatabaseId':store.binding['DatabaseId'],'ClosedAt':datetime.now(timezone.utc).isoformat(),
           'CollectorSourceSHA256':'0'*64,'capture':{'complete':True,'counters':ingress.stats()}}
    closure=folder/'collector_closure.json';closure.write_text(json.dumps(proof))
    return path,closure,proof,link
def wal(path):
    p=path.with_name(path.name+'-wal');return p.stat().st_size if p.exists() else 0
def tail(path):
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    try:return db.execute('SELECT count(*),max(seq) FROM events').fetchone(),db.execute('SELECT event_hash FROM events ORDER BY id DESC LIMIT 1').fetchone()
    finally:db.close()
def refused(action,reason):
    try:action()
    except Exception as error:return reason in str(error)
    return False

def closing_wal(tmp):
    path,closure,proof,link=capture(tmp,'IDLE');check('no reader: nothing is left behind',wal(path)==0)
    # A reader that is merely connected, without a snapshot.
    folder=tmp/'live/CONNECTED';folder.mkdir();store=CaptureStore(folder/'capture.sqlite3','CONNECTED','test_fixture',CONTRACT)
    idle=sqlite3.connect((folder/'capture.sqlite3').as_uri()+'?mode=ro',uri=True);idle.execute('SELECT count(*) FROM runs').fetchall();store.close()
    left=wal(folder/'capture.sqlite3');idle.close()
    check('connected reader: closing merges the WAL' if NEW else 'old: a connected reader leaves a WAL',(left==0) if NEW else left>0,left)
    path,closure,proof,link=capture(tmp,'READING',reader=True);held=wal(path)
    check('reader inside a snapshot: closing still succeeds and keeps every row',held>0 and tail(path)[0]==(20,20),held)
    if not NEW:link.close();return
    settle=sqlite_archive.settle_closed_wal
    check('merge is refused while the reader remains',refused(lambda:settle(path,proof),'closed_WAL_still_in_use') and tail(path)[0]==(20,20))
    before=tail(path);link.close()
    lock=path.parent/'sidecar_owner.lock';lock.write_text('');check('merge is refused while a writer lock exists',refused(lambda:settle(path,proof),'capture_writer_lock_present'));lock.unlink()
    wrong=json.loads(json.dumps(proof));wrong['capture']['counters']['CommittedEvents']=21
    check('merge is refused when the closure counts differ',refused(lambda:settle(path,wrong),'conservation_mismatch') and wal(path)>0)
    check('merge is refused without a clean closure',refused(lambda:settle(path,{**proof,'unknown_tail':True}),'proof_required') and wal(path)>0)
    merged=settle(path,proof)
    check('merge keeps every row and the last hash',merged['Rows']==20 and merged['WALBytes']==held and wal(path)==0 and tail(path)==before)
    check('a second merge has nothing to do',settle(path,proof) is None)

def named_stop(tmp):
    path,closure,proof,_=capture(tmp,'BIG',rows=256)
    def verify(deadline,cancel=None):
        sqlite_archive._cancel_path=cancel;sqlite_archive._next_cancel_check=0
        try:return sqlite_archive.verify_closed(path,proof,deadline)
        finally:sqlite_archive._cancel_path=None
    check('deadline is named',refused(lambda:verify(time.monotonic()-1),'archive_deadline' if NEW else ''))
    flag=tmp/'cancel.json';flag.write_text('{}')
    check('normal stop is named',refused(lambda:verify(time.monotonic()+60,str(flag)),'normal_stop_archive_cancelled' if NEW else ''))
    check('verification passes otherwise',verify(time.monotonic()+60)['Rows']==256)

def service(tmp,**extra):
    (tmp/'metadata').mkdir(exist_ok=True)
    cfg={'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'metadata_root':str(tmp/'metadata'),'historical_minimum_free_bytes':0,'archive_enabled':True,
         'dependency_path':str(W/'runtime/deps'),'archive_timeout_seconds':1800,**extra}
    state=State(tmp/'metadata/jobs.sqlite3');return state,ArchiveMaintenance(cfg,state,'TEST')
def turn(worker,rounds=4,**extra):
    """Poll until idle, then keep polling to show that nothing starts again."""
    for _ in range(rounds):
        worker.next_check=0;worker.poll(window=True,live_safe=True,free_bytes=10**12,resource_snapshot={},**extra)
        end=time.monotonic()+60
        while worker.work and not worker.work[2].done() and time.monotonic()<end:time.sleep(.02)
    worker.poll(window=True,live_safe=True,free_bytes=10**12,resource_snapshot={},**extra)
def row(state,run):return tuple(state.db.execute('SELECT status,manifest FROM archives WHERE run_id=?',(run,)).fetchone())
def started(state,run):return sum(json.loads(r[0])['run_id']==run for r in state.db.execute("SELECT value FROM evidence WHERE kind='live_archive_started'"))
def register(state,path,closure,run,status='PENDING',manifest=None):
    state.db.execute('INSERT INTO archives VALUES(?,?,?,?,?)',(run,str(path),str(closure),status,manifest and json.dumps(manifest)))

def redo(tmp):
    done={r:capture(tmp,r,reader=r=='WAL') for r in ('WAL','PART','OTHER','CHANGED','CRASH')}
    done['WAL'][3].close()
    state,worker=service(tmp)
    for run,(path,closure,proof,_) in done.items():register(state,path,closure,run,'FAILED',{'reason':'ValueError','source_retained':True})
    old=tmp/'archive/PART.part';old.mkdir(parents=True);(old/'failure.json').write_text('{"kept":1}')
    if not NEW:
        turn(worker);check('old: a failed archive is never redone or reported',all(started(state,r)==0 for r in done) and 'failed' not in worker.snapshot());state.db.close();return
    plan=lambda run:{'run_id':run,'DatabaseId':done[run][2]['DatabaseId'],'ClosureSHA256':hashlib.sha256(done[run][1].read_bytes()).hexdigest()}
    approved=archive_maintenance.REDO={r:plan(r) for r in ('WAL','PART','CHANGED')};approved['CHANGED']['ClosureSHA256']='0'*64
    worker.refresh_failed();shown={f['run_id']:f['redo_planned'] for f in worker.snapshot()['failed']}
    check('every failed source is reported, with its planned redo',shown=={'WAL':True,'PART':True,'OTHER':False,'CHANGED':True,'CRASH':False},shown)
    before=tail(done['WAL'][0])
    turn(worker,rest_seconds=lambda:0);check('a redo waits for enough rest without using its claim',all(started(state,r)==0 for r in done) and worker.status['deferred']=='WAL')
    turn(worker,rounds=7)
    for run in ('WAL','PART'):check(run+': one redo is validated by a full restore',row(state,run)[0]=='VALIDATED' and started(state,run)==1 and json.loads(row(state,run)[1])['RoundTripVerification']['ExactSQLiteBytesRestored'])
    check('source and rows are retained',wal(done['WAL'][0])==0 and tail(done['WAL'][0])==before and all(d[0].is_file() for d in done.values()))
    check('evidence of the first failure is retained',(old/'failure.json').read_text()=='{"kept":1}')
    check('a changed closure is refused once and never repeated',row(state,'CHANGED')[0]=='FAILED' and started(state,'CHANGED')==1 and json.loads(row(state,'CHANGED')[1])['redo']==1 and json.loads(row(state,'CHANGED')[1])['detail']=='archive_redo_binding_mismatch')
    check('a Run outside the list is untouched',row(state,'OTHER')==('FAILED',json.dumps({'reason':'ValueError','source_retained':True})) and started(state,'OTHER')==0)
    check('only unresolved failures stay visible',{f['run_id'] for f in worker.snapshot()['failed']}=={'OTHER','CHANGED','CRASH'})
    # A crash after the claim: the row returns as PENDING and the partial output still blocks a silent second try.
    approved['CRASH']=plan('CRASH');(tmp/'archive/CRASH.redo1.part').mkdir()
    state.db.execute("UPDATE archives SET status='PROCESSING',manifest='{\"redo\":1}' WHERE run_id='CRASH'");state.recover()
    worker.pool.shutdown();worker=ArchiveMaintenance(worker.cfg,state,'TEST2');turn(worker,rounds=5)
    check('a crashed redo keeps its claim',row(state,'CRASH')[0]=='FAILED' and json.loads(row(state,'CRASH')[1])['redo']==1 and started(state,'CRASH')==1)
    worker.pool.shutdown();state.db.close()

def limits(tmp):
    if not NEW:return
    size=11_116_388_352;needed,limit=sqlite_archive.archive_seconds(size,1800)
    check('r063 may start in the 65 minute weekday rest and gets more than 1800 s',1800<needed<2000 and 3600<limit<3900,[round(needed),round(limit)])
    check('small sources keep the configured limit',sqlite_archive.archive_seconds(10**9,1800)[1]==1800)
    big=capture(tmp,'BIG');small=capture(tmp,'SMALL');state,worker=service(tmp)
    register(state,*big[:2],'BIG');register(state,*small[:2],'SMALL')
    real=archive_maintenance.archive_seconds;archive_maintenance.archive_seconds=lambda n,base:(3000,6000) if n and not calls.append(n) and len(calls)%2 else (5,1800)
    calls=[];row_,left=worker.next_archive(600)
    check('a source that does not fit lets a smaller one go first',row_['run_id']=='SMALL' and worker.status['deferred']=='BIG' and left==600)
    calls=[];row_,left=worker.next_archive(4000);check('the limit never passes the end of the rest',row_['run_id']=='BIG' and left==4000)
    archive_maintenance.archive_seconds=real
    TPE=timezone(timedelta(hours=8));close=archive_maintenance.seconds_to_close
    check('the daily close bounds the time left',close(datetime(2026,12,24,5,30,tzinfo=TPE))==600 and close(datetime(2026,12,24,5,40,tzinfo=TPE))==86400)
    from independent_collector.calendar_windows import rest_seconds
    from independent_collector import cli,relocation
    relocation.WORKSPACE=W;cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());cal=cli.effective_calendar(cfg)
    left=rest_seconds(cal,cfg,aware('2026-12-23T14:00:00+08:00'))
    check('rest time ends before the next open',0<left<3600 and rest_seconds(cal,cfg,aware('2026-12-23T10:00:00+08:00'))==0,left)

def bindings(tmp):
    if not NEW:return
    from independent_collector.archive_redo import REDO
    live=W/'research_live/independent_market_collector_v3/live'
    for run,plan in REDO.items():
        raw=(live/run/'collector_closure.json').read_bytes()
        check(run+' matches its closure',(hashlib.sha256(raw).hexdigest(),json.loads(raw)['DatabaseId'],plan['run_id'])==(plan['ClosureSHA256'],plan['DatabaseId'],run))
    check('exactly two Runs may be redone',len(REDO)==2)

if __name__=='__main__':
    for test in (closing_wal,named_stop,redo,limits,bindings):
        with tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True) as folder:test(Path(folder))
        print('ok',test.__name__,flush=True)
    (F/f'result-{NAME}.json').write_text(json.dumps({'at':datetime.now().astimezone().isoformat(),'target':NAME,'version':VERSION,'passed':len(results),'checks':results},ensure_ascii=False,indent=1),encoding='utf8')
    print(VERSION,len(results),'checks passed')
