"""Shortcut safety contracts only; all process launches and stop calls are mocked."""
from pathlib import Path
from datetime import datetime, timezone
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

HOME = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('collector_operations', HOME / 'collector_operations.py')
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)
registry = ops.load(HOME / 'collector-current.json')
sys.path[:0] = [str(Path(registry['collector_root']) / 'src'), registry['workspace']]


def guard(event, args):
    if event == 'import' and str(args[0]).split('.')[0] == 'shioaji':
        raise RuntimeError('real_SDK_import_forbidden')


sys.addaudithook(guard)


class ShortcutSafety(unittest.TestCase):
    def setUp(self):
        self.op = ops.Operations(dict(registry))
        bound = HOME / 'tests' / 'tmp'
        bound.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=bound)
        self.root = Path(self.temp.name)
        self.addCleanup(self.cleanup)
        self.output = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.output)
        self.redirect.__enter__()
        self.addCleanup(self.redirect.__exit__, None, None, None)

    def cleanup(self):
        assert self.root.resolve().parent == (HOME / 'tests' / 'tmp').resolve()
        self.temp.cleanup()

    def test_already_running_opens_dashboard_without_start_or_admission(self):
        with patch.object(self.op, 'owner', return_value={'boot_id': 'existing'}), patch.object(self.op, 'status', return_value={'boot_id': 'existing', 'state': 'RUNNING'}), patch.object(self.op, 'open_dashboard') as browser, patch.object(self.op, 'preflight', side_effect=AssertionError('must not request a login')), patch.object(ops.subprocess, 'Popen', side_effect=AssertionError('duplicate process')):
            self.op.start()
        browser.assert_called_once_with(False)

    def test_different_boot_never_starts_another_collector(self):
        with patch.object(self.op, 'owner', return_value={'boot_id': 'a'}), patch.object(self.op, 'status', return_value={'boot_id': 'b'}), patch.object(ops.subprocess, 'Popen', side_effect=AssertionError('duplicate process')):
            with self.assertRaises(ops.Blocked):
                self.op.start()

    def test_recycled_pid_rejected(self):
        self.op.meta = self.root
        owner = {'pid': 123, 'run_id': self.op.config['run_id'], 'config_sha256': ops.digest(self.op.config), 'started_at': '2026-12-06T10:00:00+08:00'}
        (self.root / 'owner.json').write_text(json.dumps(owner), encoding='utf-8')
        with patch.object(ops, 'process_info', return_value={'pid': 123, 'executable': str(self.op.python), 'created': ops.moment(owner['started_at']).timestamp() + 1}):
            with self.assertRaisesRegex(ops.Blocked, 'PID'):
                self.op.owner()

    def test_closed_run_is_consumed_and_never_reuses_authorization(self):
        with patch('independent_collector.state.read_state', return_value={'leases': [{'id': self.op.config['run_id'], 'state': 'CLOSED'}]}), patch('independent_collector.service.authority', side_effect=AssertionError('must not reach a second admission')):
            with self.assertRaisesRegex(ops.Blocked, '單次登入授權已使用'):
                self.op.preflight()

    def test_unknown_lease_blocks_without_clearing_it(self):
        state = {'leases': [{'id': 'other', 'state': 'UNKNOWN'}]}
        with patch('independent_collector.state.read_state', return_value=state):
            with self.assertRaisesRegex(ops.Blocked, 'UNKNOWN'):
                self.op.preflight()
        self.assertEqual(state['leases'][0]['state'], 'UNKNOWN')

    def test_expired_and_stale_capacity_rejected_by_original_authority(self):
        self.op.auth_path = self.root / 'new-authority.json'
        for reason, text in [('collector_authorization_expired', '過期'), ('owner_evidence_not_fresh', '容量證據')]:
            with patch('independent_collector.state.read_state', return_value={'leases': []}), patch('independent_collector.service.authority', side_effect=RuntimeError(reason)):
                with self.assertRaisesRegex(ops.Blocked, text):
                    self.op.preflight()

    def test_source_change_rejected(self):
        self.op.registry['source_sha256'] = '0' * 64
        with self.assertRaisesRegex(ops.Blocked, 'Manifest'):
            self.op.preflight()

    def test_check_only_never_launches_a_new_process(self):
        with patch.object(self.op, 'owner', return_value=None), patch.object(self.op, 'preflight'), patch.object(ops.subprocess, 'Popen', side_effect=AssertionError('not allowed')):
            self.op.start(no_browser=True, check_only=True)

    def test_stop_uses_original_CLI_and_observes_clean_close(self):
        health = {'boot_id': 'a', 'state': 'STOPPED_CLEAN', 'close_receipt': {'Session_closed': True, 'Session_logout_called': True, 'Capture_complete': True, 'no_unknown_tail': True}}
        with patch.object(self.op, 'owner', return_value={'pid': 123, 'boot_id': 'a'}), patch.object(self.op, 'status', return_value=health), patch.object(ops, 'process_info', return_value=None), patch.object(ops.subprocess, 'run', return_value=NS(returncode=0, stdout='{"boot_id":"a"}')) as call:
            self.op.stop()
        self.assertIn('stop', call.call_args.args[0])
        self.assertIn(str(self.op.entry), call.call_args.args[0])
        call.assert_called_once()

    def test_stop_blocked_never_force_kills_or_retries(self):
        with patch.object(self.op, 'owner', return_value={'pid': 123, 'boot_id': 'a'}), patch.object(self.op, 'status', return_value={'boot_id': 'a', 'state': 'STOP_BLOCKED'}), patch.object(ops.subprocess, 'run', return_value=NS(returncode=0, stdout='{"boot_id":"a"}')) as call:
            with self.assertRaisesRegex(ops.Blocked, 'STOP_BLOCKED'):
                self.op.stop()
        call.assert_called_once()

    def test_single_attempt_marker_is_not_overwritten(self):
        path = self.root / 'attempt.json'
        ops.save_new(path, {'attempt': 1})
        with self.assertRaises(FileExistsError):
            ops.save_new(path, {'attempt': 2})
        self.assertEqual(ops.load(path), {'attempt': 1})


if __name__ == '__main__':
    unittest.main(verbosity=2)
