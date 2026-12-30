"""Attended r074 -> r077 switch. One phase per process. Never logs in, retries or kills by itself.

check | prepare | stop | install | start | rollback | finish
Rerunning stop or start only verifies the first request. It never sends another one.
"""
import argparse
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
CODE = Path(__file__).resolve().parent
TOOLS = ('switch77.py', 'tasks.ps1', 'bind_tasks.ps1')
POLICY_CHANGES = {'ApprovalReference', 'ApprovedAt', 'AutoStartPolicySHA256', 'AutomaticRecovery',
                  'ConfigTemplateSHA256', 'RetentionPolicySHA256', 'SourceSHA256', 'SourceVersion'}
RETENTION_CHANGES = {'AllowedCollectorSourceSHA256'}
CONFIG_CHANGES = {'auto_start_policy_path', 'historical_mtx_floor_date', 'long_term_policy_path', 'night_repair_seed', 'retention_policy_path'}
# The shared operation folder keeps its own copies of these. Installation replaces them, rollback restores them.
CENTRAL_CHANGES = ('auto_start.ps1', 'boot_collector.py', 'collector_operations.py', 'manual_background.py',
                   'recovery_watchdog.py', 'scheduled_close.py')
# The fixed action of the four tasks. Rollback leaves it, because the tasks name it until they are bound again.
CENTRAL_NEW = 'task_entry.py'
# Everything else outside dashboard/ is byte-identical. The capture, ledger and archive formats stay as installed.
PRODUCT_CHANGES = {'DASHBOARD_BUILD.json', 'LONG_TERM_OPERATION_POLICY.json', 'RETENTION_POLICY.json', 'SOURCE_MANIFEST.json',
                   'operations/LONG_TERM_CONFIG.TEMPLATE.json', 'policies/AUTO_START_POLICY.json',
                   'src/independent_collector/__init__.py', 'windows/collector-current.json',
                   *('src/independent_collector/' + n for n in ('boundary.py', 'closed_nights.py', 'common.py', 'historical_calendar.py',
                     'history_budget.py', 'history_resources.py', 'mtx_review.py', 'older_days.py', 'owner.py', 'schedule.py', 'service.py', 'state.py')),
                   *('windows/' + n for n in (*CENTRAL_CHANGES, CENTRAL_NEW)), 'policies/mtx_review/manifest.json',
                   *(f'policies/mtx_review/{d}_{s}.parquet' for s in ('day', 'night') for d in
                     ('2024-08-14', '2024-08-15', '2024-08-29', '2024-08-30', '2024-11-22', '2025-09-09'))}


def no_sdk(event, args):
    if event == 'import' and args[0].split('.')[0] == 'shioaji':
        raise RuntimeError('SDK forbidden in the switch tool')


sys.addaudithook(no_sdk)


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc)


def inventory(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in sorted(folder.rglob('*')) if p.is_file()}


def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


class Switch:
    def __init__(self, binding):
        self.home = Path(binding).resolve().parent
        self.bound = load(binding)
        self.binding_sha = sha(binding)
        self.root = Path(self.bound['workspace'])
        self.central = self.root / 'tools/collector-operations'
        self.pointer = self.central / 'collector-current.json'
        self.old = self.root / 'releases' / self.bound['from']['version']
        self.new = self.root / 'releases' / self.bound['to']['version']
        self.slot = self.root / 'maintenance/slots/r077b'
        self.product = self.slot / 'payload/product'
        self.run = self.home / 'run'
        self.run.mkdir(exist_ok=True)

    def use(self, release):
        """One release per process. The imported operation modules always belong to that release."""
        sys.path[:0] = [str(release / 'windows'), str(release / 'src'), str(self.root)]
        import collector_operations
        import recovery_watchdog
        self.ops, self.watchdog = collector_operations, recovery_watchdog
        self.op = collector_operations.Operations(load(self.pointer))
        self.meta = self.op.meta
        self.hold = self.meta / 'collector_recovery/maintenance.json'

    def lock(self):
        return self.ops.operation_lock(self.central / 'operation.lock')

    def receipt(self, name, **value):
        self.ops.save_new(self.run / (name + '.json'), {'at': now().isoformat(), 'binding': self.binding_sha, **value})

    def approval(self, *, window=True):
        path = self.home / 'APPROVAL.json'
        need(path.is_file(), 'final_approval_missing')
        a = load(path)
        need(a['approved'] is True and a['reference'] and a['binding'] == self.binding_sha
             and a['tools'] == {n: sha(CODE / n) for n in TOOLS}, 'final_approval_does_not_match_files')
        a['end'] = datetime.fromisoformat(a['window_end'])
        need(not window or datetime.fromisoformat(a['window_start']) <= now() <= a['end'], 'outside_approved_window')
        return a

    def requests(self):
        return sorted(p.name for p in (self.meta / 'manual_background').glob('*'))

    # Read-only qualification. Report every blocker at once.
    def static_problems(self):
        b, out = self.bound, []
        registry = load(self.pointer)
        cfg, target = load(registry['config']), load(self.product / 'operations/LONG_TERM_CONFIG.TEMPLATE.json')
        receipt = self.slot / 'receipt.json'
        kept, wider = load(cfg['retention_policy_path']), load(self.product / 'RETENTION_POLICY.json')
        before, after = inventory(self.old), inventory(self.product)
        changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
                   and '__pycache__' not in k and not k.startswith('dashboard/')}
        version = lambda folder: (folder / 'src/independent_collector/__init__.py').read_text(encoding='utf-8')
        checks = {
            'backend_differs_from_installed': changed == PRODUCT_CHANGES and version(self.product)
                == version(self.old).replace(b['from']['version'], b['to']['version']),
            'registry_changed': sha(self.pointer) == b['from']['registry_sha256']
                and registry['source_sha256'] == b['from']['source_sha256'],
            'slot_receipt_changed': sha(receipt) == b['to']['receipt_sha256'],
            'slot_payload_changed': inventory(self.slot / 'payload') == load(receipt)['files'],
            'slot_source_mismatch': load(self.product / 'SOURCE_MANIFEST.json')['source_sha256'] == b['to']['source_sha256'],
            # Installation replaces the registry and the listed files and adds the entry. Nothing else may differ.
            'central_files_differ_from_target': all(
                sha((self.old / 'windows' if p.name in CENTRAL_CHANGES else self.product / 'windows') / p.name)
                == sha(self.central / p.name) for p in (self.product / 'windows').iterdir()
                if p.is_file() and p.name != 'collector-current.json'
                and (p.name != CENTRAL_NEW or (self.central / p.name).exists())),
            'tray_differs_from_target': sha(self.root / 'tools/collector-tray/CollectorTray.exe')
                == sha(self.product / 'windows/tray/CollectorTray.exe'),
            'config_scope_changed': {k for k in cfg.keys() | target.keys() if cfg.get(k) != target.get(k)} == CONFIG_CHANGES,
            # Only the listed sources may grow. Age, latest copy, D archive and restore rules stay as installed.
            'channels_not_trades_only': target['live_channels'] == ['Tick']
                and load(self.product / 'LONG_TERM_OPERATION_POLICY.json')['LiveChannels'] == ['TMF/Tick', 'TX/Tick', 'MTX/Tick'],
            'retention_scope_changed': sha(self.product / 'RETENTION_POLICY.json') == b['to']['retention_sha256']
                and {k for k in kept.keys() | wider.keys() if kept.get(k) != wider.get(k)} == RETENTION_CHANGES
                and set(kept['AllowedCollectorSourceSHA256']) < set(wider['AllowedCollectorSourceSHA256']),
        }
        return [name for name, ok in checks.items() if not ok]

    def live_problems(self, approval):
        from independent_collector.calendar_windows import window_status
        from independent_collector.cli import effective_calendar
        end = approval['end'] if approval else now()
        owner, health = self.op.owner(), self.op.status()
        stopped = owner is None and bool(approval) and approval.get('already_stopped') is True
        capture = health.get('capture') or {}
        calendar = effective_calendar(self.op.template)
        opening = min((s['begin'] for s in calendar.sessions if s['begin'] > now()), default=None)
        with closing(readonly(self.meta / 'jobs.sqlite3')) as db:
            def none(sql, *args):
                return db.execute(sql + ' LIMIT 1', args).fetchone() is None
            from types import SimpleNamespace
            from independent_collector.state import State
            checks = {
                'owner_not_running': owner is not None and health.get('boot_id') == owner['boot_id'],
                'not_running_connected_fresh': (health.get('state'), health.get('session_state'),
                                                health.get('stale')) == ('RUNNING', 'CONNECTED', False),
                'writer_not_clean': capture.get('WriterAlive') is True and capture.get('CaptureErrors') == 0
                    and capture.get('DroppedEvents') == 0 and capture.get('QueueOverflow') == 0,
                'history_in_progress': health.get('history_pending') is None and health.get('history_processing') is False,
                'request_inflight_or_unknown': none("SELECT 1 FROM requests WHERE state IN ('INFLIGHT','UNKNOWN')"),
                'publication_prepared': none("SELECT 1 FROM publication WHERE state='PREPARED'"),
                'archive_processing': none("SELECT 1 FROM archives WHERE status='PROCESSING'"),
                # A stop would mark a running archive FAILED, and that is never retried by itself.
                'archive_worker_busy': (health.get('archive_status') or {}).get('inflight') in (None, False),
                'other_session_unresolved': [r['id'] for r in State.session_blockers(SimpleNamespace(db=db))]
                    == ([owner['run_id']] if owner else []),
                'maintenance_hold_present': not self.hold.exists(),
                # Only when the user accepted a short loss of live data for this one switch.
                'market_not_closed_through_window': bool(approval) and approval.get('open_market_accepted') is True
                    or window_status(calendar, self.op.template, now())['market_status'] == 'CLOSED'
                    and opening is not None and opening - end >= timedelta(minutes=30),
                'disk_space': shutil.disk_usage(self.root).free > self.op.template['minimum_free_bytes']
                    + 3 * (self.meta / 'jobs.sqlite3').stat().st_size,
            }
        if stopped:
            # Nothing runs, so the sealed shutdown receipt stands in for the live health checks.
            for name in ('owner_not_running', 'not_running_connected_fresh', 'writer_not_clean', 'history_in_progress', 'archive_worker_busy'):
                del checks[name]
            try:
                self.verify_closed(load(self.meta / 'owner.json'))
            except Exception as error:
                checks['earlier_stop_not_clean:' + str(error)[:80]] = False
        return [name for name, ok in checks.items() if not ok]

    def check(self):
        self.use(self.old)
        try:
            approval, out = self.approval(), []
        except RuntimeError as error:
            approval, out = None, [str(error)]
        out += self.static_problems()
        out += self.live_problems(approval)
        if self.new.exists() and not (self.run / 'PREPARED.json').exists():
            out.append('target_already_exists')
        print(json.dumps({'at': now().isoformat(), 'ready': not out, 'blocked': out}, ensure_ascii=False, indent=2))
        return 0 if not out else 2

    def prepare(self):
        """Copy the sealed product beside the live one. The registry and policies stay unapproved."""
        self.use(self.old)
        self.approval()
        with self.lock():
            out = self.static_problems()
            need(not out, ','.join(out))
            need(not self.new.exists(), 'target_already_exists')
            shutil.copytree(self.product, self.new)
            files = {k[8:]: v for k, v in load(self.slot / 'receipt.json')['files'].items() if k.startswith('product/')}
            need(inventory(self.new) == files, 'copied_release_mismatch')
            self.receipt('PREPARED', files=len(files))

    def stop_once(self, name):
        """Send one normal stop. A rerun only verifies that the original request finished cleanly."""
        claim = self.run / (name + '_CLAIMED.json')
        if not claim.exists():
            owner = self.op.owner()
            earlier = owner is None and name == 'STOP'
            self.receipt(name + '_CLAIMED', owner=load(self.meta / 'owner.json') if earlier else owner, already_stopped=earlier)
            if not self.hold.exists():
                self.ops.save_new(self.hold, {'at': now().isoformat(), 'binding': self.binding_sha})
            if not earlier:
                self.op.stop()
        owner = load(claim)['owner']
        need(self.op.owner() is None, 'original_process_still_running')
        self.verify_closed(owner)
        if not (self.run / (name + '_VERIFIED.json')).exists():
            self.receipt(name + '_VERIFIED', owner=owner, requests=self.requests())

    def verify_closed(self, owner):
        need(self.ops.load(self.meta / 'owner.json') == owner, 'owner_changed_after_stop')
        self.watchdog.verify_shutdown(self.meta, owner)
        need(not self.op.launch_in_progress(), 'launch_in_progress')

    def stop(self):
        self.use(self.old)
        approval = self.approval()
        with self.lock():
            if not (self.run / 'STOP_CLAIMED.json').exists():
                need((self.run / 'PREPARED.json').exists(), 'prepare_first')
                ready = self.run / 'WINDOWS_READY.json'
                need(ready.is_file() and now() - datetime.fromisoformat(load(ready)['at']) < timedelta(hours=5)
                     and self.ops.process_info(load(ready)['pid']) is not None,
                     'windows_password_and_tasks_not_ready')
                out = self.static_problems() + self.live_problems(approval)
                need(not out, ','.join(out))
            self.stop_once('STOP')

    def backup(self, name):
        """Complete metadata copy except the SDK's own cache, which a switch does not touch."""
        target = self.run / name
        target.mkdir()
        files = {}
        for path in sorted(self.meta.rglob('*')):
            relative = path.relative_to(self.meta)
            if (not path.is_file() or relative.parts[0] == 'sdk-home' or path.suffix == '.part'
                    or path.name.startswith('jobs.sqlite3')):
                continue
            raw = path.read_bytes()
            copy = target / 'metadata' / relative
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(raw)
            files[relative.as_posix()] = hashlib.sha256(raw).hexdigest()
        with closing(readonly(self.meta / 'jobs.sqlite3')) as source, \
                closing(sqlite3.connect(target / 'metadata/jobs.sqlite3')) as copy:
            source.backup(copy)
            need(copy.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'metadata_backup_invalid')
            def counts(db):
                return {n: db.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for n, in
                        list(db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"))}
            rows = counts(source)
            need(rows == counts(copy), 'metadata_backup_incomplete')
        need(all(sha(target / 'metadata' / k) == v for k, v in files.items()), 'metadata_backup_changed')
        shutil.copyfile(self.pointer, target / 'collector-current.json')
        self.ops.save_new(target / 'BACKUP.json', {'files': files, 'rows': rows, 'excluded': ['sdk-home', '*.part'],
                          'registry': sha(target / 'collector-current.json')})

    def central_files(self, release):
        for name in (*CENTRAL_CHANGES, *([CENTRAL_NEW] if release == self.new else [])):
            source, target = release / 'windows' / name, self.central / name
            part = target.with_name(name + '.switch77.part')
            shutil.copyfile(source, part)
            os.replace(part, target)
            need(sha(target) == sha(source), 'central_file_not_written:' + name)

    def install(self):
        self.use(self.new)
        approval = self.approval()
        from independent_collector.common import atomic
        from independent_collector.operation_policy import policy, recovery_binding
        from independent_collector.service import Singleton, source_files
        source = self.bound['to']['source_sha256']
        with self.lock(), Singleton(self.root / '.cache/independent-market-collector.lock'):
            need((self.run / 'STOP_VERIFIED.json').exists() and self.hold.exists(), 'stop_first')
            need(sha(self.pointer) == self.bound['from']['registry_sha256'], 'registry_changed')
            need(self.op.owner() is None, 'collector_running')
            self.verify_closed(load(self.run / 'STOP_VERIFIED.json')['owner'])
            need(digest(source_files()) == source, 'installed_source_mismatch')
            cfg = load(self.new / 'operations/LONG_TERM_CONFIG.TEMPLATE.json')
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', cfg['dashboard_port']))
            self.backup('backup-before')
            granted = dict(Approved=True, ApprovalReference=approval['reference'], ApprovedAt=now().isoformat())
            auto = load(cfg['auto_start_policy_path'])
            atomic(cfg['auto_start_policy_path'], {**auto, **granted})
            value = {**load(cfg['long_term_policy_path']), **granted, 'DeploymentApproved': True,
                     'CReleaseApproved': True, 'AutoStartPolicySHA256': sha(cfg['auto_start_policy_path']),
                     'AutomaticRecovery': recovery_binding(source, approved=True)}
            before = load(self.op.template['long_term_policy_path'])
            need({k for k in value.keys() | before.keys() if value.get(k) != before.get(k)} == POLICY_CHANGES,
                 'policy_scope_would_change')
            atomic(cfg['long_term_policy_path'], value)
            policy(cfg, source)
            # The registry is last. Any earlier failure leaves r074 as the installed version.
            self.central_files(self.new)
            atomic(self.pointer, load(self.product / 'windows/collector-current.json'))
            self.watchdog.recovery_policy(policy(cfg, source), load(self.pointer))
            self.receipt('INSTALLED', registry_sha256=sha(self.pointer))

    def start(self):
        registry = load(self.pointer)
        rolled = (self.run / 'ROLLED_BACK.json').exists()
        side = 'from' if rolled else 'to'
        self.use(self.old if rolled else self.new)
        need(registry['source_sha256'] == self.bound[side]['source_sha256'], 'registry_changed')
        need(self.tasks_ready(rolled), 'bind_windows_tasks_first')
        approval = self.approval()
        if rolled:
            need(approval.get('restart_old_after_failed_install') is True, 'restart_of_old_version_not_approved')
        known = load(self.run / 'STOP_VERIFIED.json')['requests']
        if self.requests() == known:
            need(self.op.owner() is None, 'unexpected_owner')
            self.wait_exit(load(self.run / 'STOP_VERIFIED.json')['owner'])
            result = subprocess.run([registry['python_executable'], '-X', 'utf8', str(self.central / 'collector_operations.py'),
                                     'start', '--no-browser'], cwd=self.root, timeout=150)
            self.op = self.ops.Operations(registry)
            need(self.requests() != known, 'start_was_not_requested')
            need(result.returncode == 0, 'start_not_confirmed')
        need(len(self.requests()) == len(known) + 1, 'more_than_one_start_request')
        owner, health = self.op.owner(), self.op.status()
        need(owner is not None and owner['source_sha256'] == registry['source_sha256'], 'new_owner_not_verified')
        need((health.get('boot_id'), health.get('state'), health.get('session_state'), health.get('stale'))
             == (owner['boot_id'], 'RUNNING', 'CONNECTED', False), 'new_version_not_ready')
        with urllib.request.urlopen(self.op.url, timeout=10) as page:
            need(page.status == 200, 'dashboard_not_ready')
        self.release()
        self.receipt('STARTED', owner=owner)

    def wait_exit(self, owner):
        """The start entry refuses while the old process is still leaving, as on 2026-12-24 16:11."""
        for _ in range(120):
            try:
                info = self.ops.process_info(owner['pid'])
                # A later process that reuses the number is not the old Collector.
                if info is None or info['created'] > datetime.fromisoformat(owner['started_at']).timestamp():
                    return
            except self.ops.ProcessAccessDenied:
                pass  # It exists in Session 0 and is still leaving.
            time.sleep(.5)
        raise RuntimeError('old_process_still_exiting')

    def tasks_ready(self, rolled):
        # The Windows step binds only after INSTALLED exists. Without it, all tasks still name r074.
        if rolled and not (self.run / 'INSTALLED.json').exists():
            return True
        return (self.run / ('TASKS_ROLLBACK.json' if rolled else 'TASKS_FORWARD.json')).exists()

    def release(self):
        if self.hold.exists():
            need(load(self.hold)['binding'] == self.binding_sha, 'hold_belongs_to_other_work')
            shutil.copyfile(self.hold, self.run / 'HOLD.json')
            self.hold.unlink()

    def mtx_settled(self):
        """r074 does not know the days before 2024-07-29, so no MTX download may be half done when it takes over.

        Stored older days are plain extra rows and files. r074 ignores them."""
        with closing(readonly(self.meta / 'jobs.sqlite3')) as db:
            left = db.execute("""SELECT id FROM requests WHERE product='MTX' AND (state IN ('INFLIGHT','UNKNOWN')
                OR id IN (SELECT id FROM publication WHERE state='PREPARED')) LIMIT 1""").fetchone()
        need(left is None, 'mtx_download_unfinished:' + (left['id'] if left else ''))

    def rollback(self):
        self.use(self.old)
        self.approval(window=False)
        from independent_collector.common import atomic
        from independent_collector.operation_policy import policy
        from independent_collector.service import Singleton, source_files
        with self.lock():
            need((self.run / 'STOP_CLAIMED.json').exists(), 'nothing_to_roll_back')
            need(not (self.run / 'ROLLED_BACK.json').exists(), 'already_rolled_back')
            self.mtx_settled()  # Before the stop. Pause history on the Dashboard first when this refuses.
            if self.op.owner() is not None or (self.run / 'ROLLBACK_STOP_CLAIMED.json').exists():
                self.stop_once('ROLLBACK_STOP')
            else:
                self.verify_closed(load(self.meta / 'owner.json'))
            self.mtx_settled()
            if sha(self.pointer) == self.bound['from']['registry_sha256']:
                # Installation never reached the registry. r074 is still installed and nothing ran since.
                self.central_files(self.old)
                self.receipt('ROLLED_BACK', )
                return
            with Singleton(self.root / '.cache/independent-market-collector.lock'):
                self.backup('backup-rollback-' + uuid.uuid4().hex[:8])
                # Same ledger format, so the ledger and every projection stay as r077 left them.
                self.central_files(self.old)
                atomic(self.pointer, load(self.run / 'backup-before/collector-current.json'))
                need(digest(source_files()) == self.bound['from']['source_sha256'], 'old_source_changed')
                registry = load(self.pointer)
                self.watchdog.recovery_policy(policy(load(registry['config']), registry['source_sha256']), registry)
                self.receipt('ROLLED_BACK', )

    def finish(self):
        """After the tasks point back to r074, end the hold without starting anything."""
        self.use(self.old)
        self.approval(window=False)
        need((self.run / 'ROLLED_BACK.json').exists() and self.tasks_ready(True), 'rollback_tasks_first')
        with self.lock():
            self.release()
        self.receipt('ROLLBACK_FINISHED')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('check', 'prepare', 'stop', 'install', 'start', 'rollback', 'finish'))
    parser.add_argument('--binding', type=Path, default=CODE / 'BINDING.json')
    args = parser.parse_args()
    tool = Switch(args.binding)
    try:
        code = getattr(tool, args.phase)() or 0
    except Exception as error:
        failure = {'at': now().isoformat(), 'phase': args.phase, 'type': type(error).__name__, 'reason': str(error)[:300],
                   'automatic_retry': False}
        (tool.run / f'FAILURE_{args.phase}_{uuid.uuid4().hex[:8]}.json').write_text(
            json.dumps(failure, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(failure, ensure_ascii=False))
        return 2
    print(args.phase, 'OK' if code == 0 else 'BLOCKED')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
