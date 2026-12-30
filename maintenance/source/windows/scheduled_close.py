"""Single action of the existing 05:20 task. Refuse OS shutdown unless closure is proved."""
import os
import sys
import subprocess
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WORKSPACE = ROOT.parents[1]
CENTRAL = WORKSPACE / 'tools/collector-operations'
sys.path[:0] = [str(HERE), str(ROOT/'src'), str(WORKSPACE)]
from collector_operations import Operations, Blocked, operation_lock, load, save_new, safe_code, digest
from recovery_watchdog import verify_shutdown, directory
from independent_collector import VERSION
from independent_collector.common import stamp
from independent_collector.control import request_control
from independent_collector.service import Singleton, source_files

DRAIN_SECONDS = 180
TASK = '每天 0500 自動關機'


def task_caller():
    # Running the file from an interactive prompt must never be enough to power off.
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    code = r"""
$ErrorActionPreference='Stop'
$s=New-Object -ComObject Schedule.Service
$s.Connect()
$t=$s.GetFolder('\').GetTask($env:IMDC_TASK)
$i=@($t.GetInstances(0))
if ($i.Count -ne 1 -or $i[0].EnginePID -ne [int]$env:IMDC_PID -or $i[0].State -ne 4) {exit 2}
"""
    subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', code],
                   env={**os.environ, 'IMDC_TASK': TASK, 'IMDC_PID': str(os.getpid())},
                   timeout=10, check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def drain(op, audit):
    if (directory(op.meta)/'maintenance.json').exists():
        raise Blocked('maintenance_pending')
    live = op.owner()
    owner = live or load(op.meta/'owner.json')
    boot = owner['boot_id']
    audit.update(run=owner['run_id'], boot=boot, pid=owner['pid'])
    if (owner['source_sha256'] != op.registry['source_sha256'] or
            owner['run_id'] != op.config['run_id'] or owner['config_sha256'] != digest(op.config)):
        raise Blocked('scheduled_owner_mismatch')
    if live:
        blocked = op.meta/'stop-blocked.json'
        if blocked.exists() and load(blocked)['boot_id'] == boot:
            raise Blocked('stop_already_blocked')
        audit['stop'] = request_control(op.config, 'stop', expected_boot=boot, scheduled_shutdown=True)
        deadline = time.monotonic() + DRAIN_SECONDS
        while True:
            if time.monotonic() >= deadline:
                raise Blocked('scheduled_drain_timeout')
            if blocked.exists():
                wait = load(blocked)
                if wait['boot_id'] == boot:
                    # A slow cooperative archive cancellation leaves this receipt
                    # even after the worker exits. Never bypass the final checks.
                    if wait.get('reason') != 'archive_worker_exit_pending' or wait.get('SDK_session_closed') is not True:
                        raise Blocked('scheduled_stop_blocked')
                    audit['archive_wait_observed'] = True
            path = op.meta/'closed.json'
            if path.exists() and load(path)['boot_id'] == boot and op.owner() is None:
                break
            time.sleep(.5)
    if op.launch_in_progress():
        raise Blocked('launch_unresolved')
    closed, receipt = verify_shutdown(op.meta, owner, lost_session=True)
    counters = receipt['capture']['counters']
    if any(counters.get(k) != 0 for k in ('QueueDepth','WriterInFlight','SnapshotInFlight',
                                          'DroppedEvents','QueueOverflow','CaptureErrors')):
        raise Blocked('scheduled_capture_not_clean')
    audit.update(closed_at=closed['closed_at'], reason=closed['stop_reason'],
                 accepted=counters['Accepted'], committed=counters['CommittedEvents'],
                 logout=closed['Session_logout_called'], lease='SESSION_LOST' if closed.get('Session_lost') else 'CLOSED',
                 owner_exited=True)


def coordinate(op, folder, poweroff):
    workspace = Path(op.registry['workspace'])
    folder.mkdir(parents=True, exist_ok=True)
    attempt = uuid.uuid4().hex
    audit = dict(attempt=attempt, at=stamp(), source=op.registry['source_sha256'])
    stage='operation_lock'
    try:
        with operation_lock(workspace/'tools/collector-operations/operation.lock', wait=60):
            stage='drain'
            drain(op, audit)
            stage='singleton'
            with Singleton(workspace/'.cache/independent-market-collector.lock'):
                save_new(folder/(attempt+'.closed.json'), {**audit, 'verified_at':stamp()})
                stage='shutdown_request'
                poweroff()
                stage='receipt'
                save_new(folder/(attempt+'.requested.json'), dict(at=stamp(), attempt=attempt,
                                                                 os_shutdown_completed='NOT_VERIFIED'))
    except Exception as exc:
        save_new(folder/(attempt+'.failure.json'), {**audit, 'failed_at':stamp(), 'stage':stage,
                 'code':safe_code(str(exc)) or type(exc).__name__, 'automatic_retry':False})
        raise


def main():
    if sys.argv[1:] != ['--scheduled']:
        raise Blocked('task_invocation_required')
    task_caller()
    registry = load(CENTRAL/'collector-current.json')
    if (registry['version'] != VERSION or Path(registry['collector_root']).resolve() != ROOT
            or digest(source_files()) != registry['source_sha256']):
        raise Blocked('scheduled_source_mismatch')
    coordinate(Operations(registry), CENTRAL/'logs/scheduled-close',
               lambda: subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/shutdown.exe'), '-s', '-f'],
                                      timeout=10, check=True, creationflags=subprocess.CREATE_NO_WINDOW))


if __name__ == '__main__':
    main()
