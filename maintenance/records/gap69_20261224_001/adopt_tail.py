"""Merge the saved tail of one stopped run and record how it was closed.
Usage: adopt_tail.py check|apply. `apply` needs the user's approval for this run.
The run never closed normally, and the closing record says so."""
import sys,json,shutil,sqlite3
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
sys.path[:0]=[str(MT/'source/src'),str(W/'runtime/deps')]
import psutil
from independent_collector.calendar_manager import bound_capture_calendar,open_bundle
from independent_collector.capture.recovery import preflight,recover_emergency
from independent_collector.capture.storage import verify_database
from independent_collector.common import atomic,file_sha,load,stamp

RUN='IMDC_R067_20261224T054652Z_7eac9686'
DATABASE='22c70c3c-4588-474c-b653-8edcefe15a5d'
ROWS,TAIL=26775,735
LIVE=W/'research_live/independent_market_collector_v3/live'
META=W/'research_live/independent_market_collector_v3/metadata'

def adopt(folder,calendar,backup,*,apply):
    db=folder/'capture.sqlite3';tail=folder/f'uncommitted_batch_{RUN}.json';closing=folder/'collector_closure.json'
    if closing.exists():raise RuntimeError('already_closed')
    pid=load(folder/f'run_{RUN}.json')['host_pid']
    if psutil.pid_exists(pid) and 'python' in psutil.Process(pid).name().lower():raise RuntimeError('writer_process_may_be_alive')
    wal=folder/'capture.sqlite3-wal'  # A read-only look leaves an empty one behind.
    if wal.exists() and wal.stat().st_size:raise RuntimeError('unmerged_wal')
    stop,=folder.glob('stop_incomplete_*.json');ended=load(stop)['RecordedAtUtc']
    plan=preflight(db,tail,expected_run_id=RUN,expected_database_id=DATABASE);counters=plan['payload']['counters']
    if (len(plan['missing']),len(plan['present']),counters['Accepted'],counters['ReceivedCallbacks'])!=(TAIL,0,ROWS,ROWS) or counters['DroppedEvents'] or counters['SnapshotInFlight']:
        raise RuntimeError('tail_not_as_reviewed')
    before={'database_sha256':file_sha(db),'tail_sha256':file_sha(tail)}
    if not apply:return {'ready':True,**before}
    backup.mkdir(parents=True)
    for p in (db,tail,stop):
        shutil.copy2(p,backup/p.name)
        if file_sha(backup/p.name)!=file_sha(p):raise RuntimeError('backup_mismatch')
    result=recover_emergency(db,tail,expected_run_id=RUN,expected_database_id=DATABASE,contracts=load(folder/'actual_contract_catalog.json'),calendar=calendar)
    if not (result['received_conservation'] and result['accepted_conservation']):raise RuntimeError('recovery_conservation')
    seen=verify_database(db)
    if seen['rows']!=ROWS:raise RuntimeError('recovered_rows')
    note={'kind':'tail_recovered_after_failed_stop','normal_close':False,'stopped_at':ended,'recorded_at':stamp(),
          'tail_rows':TAIL,'tail_sha256':before['tail_sha256'],'database_before_sha256':before['database_sha256'],'tip':seen['tip']}
    con=sqlite3.connect(db,isolation_level=None)
    try:
        con.execute('BEGIN IMMEDIATE')
        con.execute('INSERT INTO diagnostics(run_id,recorded_at,kind,details) VALUES(?,?,?,?)',(RUN,stamp(),'closed_after_tail_recovery',json.dumps(note)))
        if con.execute('UPDATE runs SET closed_at=? WHERE run_id=? AND closed_at IS NULL',(ended,RUN)).rowcount!=1:raise RuntimeError('run_already_closed')
        con.execute('COMMIT');con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    finally:con.close()
    counters={**result['counters'],'LastLocalEventSequence':ROWS,'AcceptedConservationValid':True}
    if wal.exists() and wal.stat().st_size:raise RuntimeError('unmerged_wal_after_recovery')
    atomic(closing,{'writer_closed':True,'unknown_tail':False,'CaptureRunId':RUN,'DatabaseId':DATABASE,'ClosedAt':ended,
        'capture':{'complete':True,'writer_alive':False,'counters':counters,'unknown_tail':False,'accepted_not_committed':0},
        'Session_logout_called':None,'scope':'recovered_accepted_prefix_not_a_normal_close','TailRecovery':note})
    if file_sha(tail)!=before['tail_sha256']:raise RuntimeError('tail_changed')
    return {'adopted':True,'rows':seen['rows'],'by_kind':seen['by_kind'],'database_sha256':file_sha(db),**note}

def current_calendar():
    calendar,_=open_bundle(Path(load(META/'calendar/active.json')['folder']))
    return bound_capture_calendar(calendar)

if __name__=='__main__':
    apply={'check':False,'apply':True}[sys.argv[1]]
    out=adopt(LIVE/RUN,current_calendar(),F/'backup',apply=apply)
    if apply:(F/'adoption.json').write_text(json.dumps(out,indent=1),encoding='utf8')
    print(json.dumps(out,indent=1))
