"""One Windows scheduled invocation. No SDK work before a durable guarded claim."""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collector_operations import (Blocked, Operations, digest, load, moment, operation_lock,
                                  process_info, save_new, sha)
from manual_background import REQUEST_TTL, approved_policy, launch_background, session_id

TASK_NAME = 'IMDC Collector Recovery'
WRITER_TIMEOUT = 'writer_commit_progress_unavailable'
NS = 1_000_000_000
RECOVERABLE = {
    'active_writer_capacity_evidence_unavailable', 'resource_result_stale',
    'resource_scan_timeout', 'resource_scan_failed', 'resource_supervisor_thread_exited',
    'C_disk_reserve', 'SDK_reconnect_deadline', 'own_SDK_session_failure',
}
# Link loss and the 24 hour token are expected to return. The hourly, daily and streak limits still apply.
SESSION_FAULTS = {'SDK_reconnect_deadline', 'own_SDK_session_failure'}


def directory(meta):
    return Path(meta) / 'collector_recovery'


def set_intent(meta, enabled, reason):
    folder = directory(meta)
    folder.mkdir(exist_ok=True)
    temp = folder / (uuid.uuid4().hex + '.part')
    save_new(temp, {'enabled':enabled,'reason':reason,'at':datetime.now(timezone.utc).isoformat()})
    temp.replace(folder / 'intent.json')


def recovery_policy(policy, registry):
    from independent_collector.operation_policy import recovery_binding
    value = policy.get('AutomaticRecovery')
    if value!=recovery_binding(registry['source_sha256'],approved=True):
        raise Blocked('recovery_policy_not_approved_or_changed')
    return value


def attempt_guard(attempts, reason, run, boot, stopped, now, enabled_at, *,
                  closed_ns, clock_ns, windows_boot, sustained=False):
    # Within one Windows boot a clock step must not age an attempt early. Across boots only
    # UTC measures the time spent powered off. Crediting uptime alone kept recoveries from
    # 12-11 to 12-21 in the daily limit on 2026-12-28, a PC that is switched off every night.
    latest = max(attempts, default=None, key=lambda a: (a.get('claim_sequence',0),a['at']))
    previous = 0 if not latest or sustained else latest.get('streak',0)
    if previous >= 2:
        raise Blocked('recovery_consecutive_failures_require_operator')
    cooldown = 120 if previous else 60
    if (not timedelta(seconds=cooldown) <= now-stopped
            or type(closed_ns) is not int or closed_ns <= 0 or clock_ns-closed_ns < cooldown*NS):
        raise Blocked('recovery_cooldown_or_clock')
    if any((attempt['old_run'],attempt['old_boot'])==(run,boot) for attempt in attempts):
        raise Blocked('recovery_already_claimed')
    if any(a['at']>now for a in attempts):
        raise Blocked('recovery_clock_rollback')
    # Carry forward only still-active time charges in each immutable receipt.
    recent={}
    if latest and 'claim_sequence' in latest:
        if latest['claim_sequence']!=len(attempts):
            raise Blocked('recovery_claim_history_inconsistent')
        debit={**latest['prior_age_ns'],latest['attempt_id']:0}
        elapsed=clock_ns-latest['clock_ns'] if latest['windows_boot']==windows_boot else int((now-latest['at']).total_seconds()*NS)
    else:
        debit={a['attempt_id']:0 for a in attempts}
        elapsed=clock_ns
    for a in attempts:
        if a['attempt_id'] not in debit:
            continue
        age=min((now-a['at']).total_seconds(),(debit[a['attempt_id']]+elapsed)/NS)
        if age < 0:
            raise Blocked('recovery_clock_rollback')
        if age < (7200 if previous else 3600):
            raise Blocked('recovery_budget_exhausted')
        if age < 86400:
            recent[a['attempt_id']]=int(age*NS)
    if len(recent)>=3:
        raise Blocked('recovery_budget_exhausted')
    if reason!=WRITER_TIMEOUT and reason not in SESSION_FAULTS and latest and latest['at']>=enabled_at and latest['fault']==reason:
        raise Blocked('recovery_repeated_fault')
    return 1+previous,recent


def network_ready():
    # Windows' own connectivity state. No request is sent and no login attempt is spent.
    shell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    code="if (@(Get-NetConnectionProfile | Where-Object {$_.IPv4Connectivity -eq 'Internet' -or $_.IPv6Connectivity -eq 'Internet'}).Count) {exit 0} else {exit 3}"
    return subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',code],timeout=20,
                          creationflags=subprocess.CREATE_NO_WINDOW).returncode==0


def verify_shutdown(meta, owner, *, lost_session=False):
    """lost_session also accepts a complete capture whose logout could not reach the broker."""
    run,boot=owner['run_id'],owner['boot_id']
    if not isinstance(boot,str) or len(boot)!=32 or any(c not in '0123456789abcdef' for c in boot):
        raise Blocked('recovery_invalid_boot')
    closed=load(meta/'closed.json',262144)
    receipt=load(meta/('shutdown_'+boot+'.json'),262144)
    capture=receipt.get('capture') or {}
    stats=capture.get('counters') or {}
    # Unsubscribing on a dead link also fails. That alone does not make a confirmed logout unclean.
    keys=('session_closed','logout_called') if lost_session and closed.get('stop_reason') in SESSION_FAULTS else ('complete','session_closed','logout_called')
    lost=lost_session and isinstance(closed.get('Session_lost'),str) and closed['Session_lost']==receipt.get('session_lost')
    if ((closed.get('run_id'),closed.get('boot_id'))!=(run,boot)
            or not all(closed.get(k) is True for k in ('Capture_complete','no_unknown_tail'))
            or not lost and not all(closed.get(k) is True for k in ('Session_closed','Session_logout_called'))
            or not lost and not all(receipt.get(k) is True for k in keys)
            or capture.get('complete') is not True or capture.get('writer_alive') is not False
            or capture.get('unknown_tail') is not False or type(capture.get('accepted_not_committed')) is not int
            or capture['accepted_not_committed']!=0
            or any(type(stats.get(k)) is not int for k in ('Accepted','CommittedEvents','UncommittedEvents'))
            or stats['Accepted']!=stats['CommittedEvents']
            or stats.get('UncommittedEvents')!=0):
        raise Blocked('recovery_missing_clean_shutdown')
    db_path=meta/'jobs.sqlite3'
    if not db_path.is_file():
        raise Blocked('recovery_metadata_missing')
    from contextlib import closing
    with closing(sqlite3.connect(db_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        if db.execute("SELECT state FROM leases WHERE id=?",(run,)).fetchone()!=('SESSION_LOST' if lost else 'CLOSED',):
            raise Blocked('recovery_lease_not_closed')
        if db.execute("SELECT 1 FROM requests WHERE state IN ('INFLIGHT','UNKNOWN') LIMIT 1").fetchone():
            raise Blocked('recovery_history_inflight_or_unknown')
        if db.execute("SELECT 1 FROM archives WHERE status='PROCESSING' LIMIT 1").fetchone():
            raise Blocked('recovery_archive_inflight')
        if db.execute("SELECT 1 FROM publication WHERE state='PREPARED' LIMIT 1").fetchone():
            raise Blocked('recovery_publication_inflight')
        from independent_collector.state import State
        db.row_factory=sqlite3.Row
        if [r['id'] for r in State.session_blockers(SimpleNamespace(db=db))]!=([run] if lost else []):
            raise Blocked('recovery_other_session_unresolved')
        record=db.execute("SELECT record FROM session_owners WHERE run_id=?",(run,)).fetchone()
        if not record or json.loads(record[0])!=owner:
            raise Blocked('recovery_owner_identity_mismatch')
        for request in (meta/'manual_background').glob('*/REQUEST.json'):
            folder=request.parent
            if (folder/'RESULT.json').exists():
                continue
            if not (folder/'CLAIMED.json').exists():
                if datetime.now(timezone.utc)-moment(load(request,8192)['requested_at'])<=REQUEST_TTL:
                    raise Blocked('recovery_manual_start_pending')
                continue
            if load(folder/'CLAIMED.json',8192).get('state')=='CLOSED_BEFORE_TASK_CLAIM':
                continue
            # A missing launcher exit receipt may already be accounted for by
            # a CLOSED lease or an audited invalidation checked above.
            if not (folder/'ENTRY.json').exists():
                raise Blocked('recovery_manual_start_unresolved')
            entry=load(folder/'ENTRY.json',8192)
            if entry['request_id']!=folder.name or not db.execute(
                    'SELECT 1 FROM leases WHERE id=?',(entry['run_id'],)).fetchone():
                raise Blocked('recovery_manual_start_unresolved')
    return closed,receipt


def writer_closure(live_root,owner,closed,receipt):
    """Only a verified progress or pending-age timeout followed by a clean drain."""
    from independent_collector.sqlite_archive import safe_source,verify_closed
    from independent_collector.resource_supervision import MAX_PENDING_NS
    run=owner['run_id']
    tracking=closed['resource_supervision']['C_work_tracking']
    check=tracking['last_progress_check']
    stats=receipt['capture']['counters']
    capture=stats['CaptureRunId']
    if (closed['stop_reason']!=WRITER_TIMEOUT or closed['resource_supervision']['reason']!=WRITER_TIMEOUT
            or receipt['resource_supervision']['reason']!=WRITER_TIMEOUT
            or not re.fullmatch(re.escape(run)+r'(?:_g[1-9][0-9]*)?',capture)
            or check['capture_run']!=capture or receipt['cleanup_failures']!=[]
            or closed['SDK_constructed'] is not True or closed['login_attempts']!=1
            or stats['AdmissionClosed'] is not True
            or stats['AcceptedConservationValid'] is not True or stats['ReceivedConservationValid'] is not True
            or stats['LastErrorType'] is not None or stats['RecoveryCoverageUnknown'] is not False
            or any(type(stats[k]) is not int or stats[k]!=0 for k in
                   ('QueueDepth','WriterInFlight','SnapshotInFlight','CaptureErrors','DroppedEvents','QueueOverflow'))
            or type(stats['LastLocalEventSequence']) is not int
            or not 0 < stats['Accepted']==stats['LastLocalEventSequence']):
        raise Blocked('recovery_writer_closure_unqualified')
    recheck=tracking['recheck']
    age_ns=None
    if check['reason']=='oldest_pending_limit':
        # A pump can detect the hard ceiling directly, even after a previous
        # stall drained. Cross-check the two immutable snapshots at the latch.
        other=receipt['resource_supervision']['C_work_tracking']
        pending=check['current']
        observed,oldest=pending.get('FIFOObservedPerfNs'),pending.get('OldestPendingPerfNs')
        if (any(other[k]!=tracking[k] for k in ('last_progress_check','recheck','stop_latch'))
                or not 0 < tracking['stop_latch']['monotonic_ns'] <= closed['closed_monotonic_ns']
                or type(observed) is not int or type(oldest) is not int or oldest<0
                or observed-oldest<MAX_PENDING_NS
                or (recheck is not None and not (recheck['outcome']=='hard_stop'
                    or (recheck['outcome'] in ('drained','caught_up') and recheck['finished_at']<=check['checked_at'])))
                or any(view['available'] is not True or view['capture']!=capture
                       or view['error'] is not None or view['sqlite_error'] is not None
                       for view in (tracking['writer_at_stop'],receipt['writer_final']))):
            raise Blocked('recovery_pending_age_unqualified')
        age_ns=observed-oldest
    elif check['reason']=='fifo_status_lock_timeout':
        # The counters could not be read, so there is no pending sample to judge.
        # The complete drain above and the file proof below still have to hold.
        other=receipt['resource_supervision']['C_work_tracking']
        if (check['current']!={} or any(other[k]!=tracking[k] for k in ('last_progress_check','stop_latch'))
                or not 0 < tracking['stop_latch']['monotonic_ns'] <= closed['closed_monotonic_ns']
                or any(view['available'] is not True or view['capture']!=capture
                       or view['error'] is not None or view['sqlite_error'] is not None
                       for view in (tracking['writer_at_stop'],receipt['writer_final']))):
            raise Blocked('recovery_writer_closure_unqualified')
    elif check['reason']!='no_commit_progress' or not recheck or recheck['outcome']!='timeout':
        raise Blocked('recovery_writer_closure_unqualified')
    pending=check['current']
    if check['reason']!='fifo_status_lock_timeout' and (any(type(pending[k]) is not int or pending[k]<0 for k in ('Accepted','CommittedEvents','QueueDepth','WriterInFlight'))
            or not 0 <= pending['CommittedEvents'] < pending['Accepted'] <= stats['Accepted']
            or pending['CommittedEvents']+pending['QueueDepth']+pending['WriterInFlight']!=pending['Accepted']):
        raise Blocked('recovery_writer_stall_inconsistent')
    root=Path(live_root)/capture
    database,closure,proof,_=safe_source(root/'capture.sqlite3',root/'collector_closure.json',live_root)
    if (proof['CaptureRunId']!=capture or proof['OwnerBoot']!=owner['boot_id']
            or proof['CollectorSourceSHA256']!=owner['source_sha256'] or proof['Session_logout_called'] is not True
            or proof['capture']!=receipt['capture']):
        raise Blocked('recovery_capture_proof_mismatch')
    verified=verify_closed(database,proof,time.monotonic()+120)
    return {'closure_sha256':sha(closure),'capture_run':capture,'database_id':proof['DatabaseId'],
            'writer_stop':check['reason'],'pending_age_ns':age_ns,'verified':verified}


def report(folder, state, reason):
    try:
        temp=folder / 'watchdog_status.part'
        temp.unlink(missing_ok=True)
        save_new(temp,{'state':state,'reason':reason,'at':datetime.now(timezone.utc).isoformat()})
        temp.replace(folder / 'watchdog_status.json')
    except OSError:
        pass


def claim(registry):
    op=Operations(registry);folder=directory(op.meta)
    folder.mkdir(exist_ok=True)
    # Inspect all mutable evidence under the same lock used by manual Start, Stop and install.
    if op.owner() or op.launch_in_progress():
        raise Blocked('recovery_existing_owner_or_start')
    policy=approved_policy(op)
    recovery_policy(policy,registry)
    intent=load(folder/'intent.json',8192)
    if intent.get('enabled') is not True or (folder/'maintenance.json').exists():
        raise Blocked('recovery_operator_or_maintenance_hold')
    owner=load(op.meta/'owner.json',8192)
    if (owner.get('source_sha256')!=registry['source_sha256'] or process_info(owner['pid']) is not None
            or owner['run_id']!=op.config['run_id'] or owner['config_sha256']!=digest(op.config)):
        raise Blocked('recovery_source_or_owner_mismatch')
    closed,shutdown=verify_shutdown(op.meta,owner,lost_session=True)
    fault=closed.get('stop_reason')
    if fault!=WRITER_TIMEOUT and fault not in RECOVERABLE:
        raise Blocked('recovery_fault_requires_operator')
    from independent_collector.boot_start import current_boot
    windows_boot,boot_started=current_boot()
    health=closed['resource_supervision']['C_work_tracking'].get('sustained_commit_health') or {}
    sustained=(health.get('eligible') is True
               and 0 < health['start_ns'] < health['end_ns'] <= closed['closed_monotonic_ns']
               and health['end_ns']-health['start_ns']>=300*NS
               and 0 <= health['start_committed'] < health['end_committed'] <= shutdown['capture']['counters']['CommittedEvents'])
    now=datetime.now(timezone.utc)
    records=[]
    for path in (folder/'attempts').glob('*.json'):
        value=load(path,8192)
        record={**value,'at':moment(value['at'])}
        # Pre-r040 claims used a GUID which can persist across reboots. Keep
        # same-boot elapsed time for legacy claims made since this kernel start.
        if ('claim_sequence' in record and not record['windows_boot'].startswith('k12-')
                and record['at']>=boot_started):
            record['windows_boot']=windows_boot
        records.append(record)
    attempt_guard(records,fault,owner['run_id'],owner['boot_id'],moment(closed['closed_at']),now,moment(intent['at']),
                  closed_ns=closed['closed_monotonic_ns'],clock_ns=time.monotonic_ns(),windows_boot=windows_boot,sustained=sustained)
    if shutil.disk_usage(op.template['live_storage_root']).free<=op.template['minimum_free_bytes']:
        raise Blocked('recovery_C_disk_reserve')
    if fault in SESSION_FAULTS and not network_ready():
        raise Blocked('recovery_network_unavailable')
    proof=writer_closure(op.template['live_storage_root'],owner,closed,shutdown) if fault==WRITER_TIMEOUT else None
    # Collector preflight will recheck policy, Singleton, disk, authenticated Owner and clean history.
    # The independent watchdog never grants/bypasses any of those qualifications.
    attempt_id=uuid.uuid4().hex
    op.prepare_long_start(initiation='approved_watchdog',publish=False,attempt_id=attempt_id)
    op.preflight(verify_recovery_claim=False)
    if load(folder/'intent.json',8192)!=intent or (folder/'maintenance.json').exists():
        raise Blocked('recovery_operator_or_maintenance_hold')
    now=datetime.now(timezone.utc)
    clock_ns=time.monotonic_ns()
    streak,prior_age=attempt_guard(records,fault,owner['run_id'],owner['boot_id'],moment(closed['closed_at']),now,moment(intent['at']),
                         closed_ns=closed['closed_monotonic_ns'],clock_ns=clock_ns,windows_boot=windows_boot,sustained=sustained)
    attempts=folder/'attempts'
    attempts.mkdir(exist_ok=True)
    save_new(attempts/(attempt_id+'.json'), {'attempt_id':attempt_id,'old_run':owner['run_id'],'old_boot':owner['boot_id'],
             'new_run':op.config['run_id'],'fault':fault,'at':now.isoformat(),'source_sha256':registry['source_sha256'],
             'maximum_logins':1,'claim_sequence':len(records)+1,'windows_boot':windows_boot,'clock_ns':clock_ns,
             'streak':streak,'prior_age_ns':prior_age,'sustained_commit_health':health if sustained else None,
             'closed_digest':digest(closed),'shutdown_digest':digest(shutdown),'capture_verification':proof})
    attempt_folder=folder/attempt_id
    attempt_folder.mkdir(exist_ok=False)
    return op,attempt_id,attempt_folder


def run(registry):
    op=Operations(registry)
    folder=directory(op.meta)
    with operation_lock(Path(registry['workspace'])/'tools/collector-operations/operation.lock'):
        try:
            if session_id(os.getpid())!=0:
                raise Blocked('recovery_requires_session_zero')
            op,attempt_id,attempt_folder=claim(registry)
        except Blocked as error:
            code=str(error)
            report(folder,'STANDBY' if code=='recovery_existing_owner_or_start' else 'INELIGIBLE',
                   code if code.startswith('recovery_') else 'recovery_start_preflight_blocked')
            return 0
        except (OSError,RuntimeError,ValueError,KeyError,TypeError,sqlite3.Error) as error:
            report(folder,'INELIGIBLE','recovery_preflight_'+type(error).__name__)
            return 0
        receipt=launch_background(op,attempt_id,attempt_folder,kind='approved_watchdog')
        report(folder,'RECOVERING','recovery_attempt_claimed')
    try:
        result=receipt()
    except SystemExit as error:
        result=error.code if type(error.code) is int else 2
    except Exception:
        result=2
    if not (attempt_folder/'RESULT.json').exists():
        save_new(attempt_folder/'RESULT.json',{'state':'ENTRY_EXITED','exit_code':result,
                 'automatic_retry':False,'broker_login_inferred':False})
    report(folder,'ATTEMPT_ENDED','recovery_login_or_exit_unverified' if result else 'recovery_run_ended')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--registry',type=Path,required=True)
    args=parser.parse_args()
    raise SystemExit(run(load(args.registry)))
