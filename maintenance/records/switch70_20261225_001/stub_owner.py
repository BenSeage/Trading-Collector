"""Fixture only. Stands in for the Collector process: real receipts and ledger rows, no SDK or network."""
import json
import os
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread


def serve(config, mode):
    from independent_collector.common import atomic, digest, stamp
    from independent_collector.state import State
    cfg = json.loads(Path(config).read_bytes())
    meta, boot = Path(cfg['metadata_root']), uuid.uuid4().hex
    source = json.loads((Path(cfg['long_term_policy_path']).parent / 'SOURCE_MANIFEST.json').read_bytes())['source_sha256']
    state = State(meta / 'jobs.sqlite3')
    state.lease(cfg['run_id'], allow_invalidation=True)
    owner = {'boot_id': boot, 'run_id': cfg['run_id'], 'pid': os.getpid(), 'config_sha256': digest(cfg),
             'started_at': stamp(), 'state': 'STARTING_NOT_SESSION_PROOF', 'source_sha256': source}
    state.register_owner(owner)
    atomic(meta / 'owner.json', owner)
    state.lease_state(cfg['run_id'], 'RUNNING')

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'fixture')

        def log_message(self, *args):
            pass

    page = HTTPServer(('127.0.0.1', cfg['dashboard_port']), Page)
    Thread(target=page.serve_forever, daemon=True).start()
    health = {'boot_id': boot, 'run_id': cfg['run_id'], 'pid': os.getpid(), 'config_sha256': digest(cfg),
              'state': 'STARTING' if mode == 'never_ready' else 'RUNNING', 'session_state': 'CONNECTED',
              'history_pending': None, 'history_processing': False,
              'capture': {'WriterAlive': True, 'CaptureErrors': 0, 'DroppedEvents': 0, 'QueueOverflow': 0, 'QueueDepth': 0}}

    def beat(**change):
        if (Path(cfg['credential_file']).parent / 'halt').exists():
            os._exit(0)
        health.update(change, observed_at=stamp())
        marker = Path(cfg['credential_file']).parents[1] / 'fixture-mode.txt'
        health['archive_status'] = {'inflight': marker.read_text() == 'archiving'}
        try:
            atomic(meta / 'health.json', health)
        except PermissionError:
            pass  # A reader had the file open. The next beat replaces it.

    while True:
        beat()
        control = meta / 'control.json'
        try:
            order = json.loads(control.read_bytes()) if control.exists() else {}
        except (OSError, ValueError):
            order = {}
        if order.get('boot_id') == boot and order.get('action') == 'stop':
            with (meta / 'stop-orders.txt').open('a') as log:
                log.write(order['revision'] + '\n')
            break
        time.sleep(.3)
    if mode == 'stop_blocked':
        atomic(meta / 'stop-blocked.json', {'boot_id': boot, 'reason': 'fixture'})
        while True:
            beat(state='STOP_BLOCKED')
            time.sleep(.3)
    clean = mode != 'unclean'
    atomic(meta / f'shutdown_{boot}.json', {'complete': clean, 'session_closed': True, 'logout_called': True, 'capture': {
        'complete': clean, 'writer_alive': False, 'unknown_tail': not clean, 'accepted_not_committed': 0,
        'counters': {'Accepted': 5, 'CommittedEvents': 5, 'UncommittedEvents': 0}}})
    state.lease_state(cfg['run_id'], 'CLOSED')
    state.close()
    beat(state='STOPPING')
    atomic(meta / 'closed.json', {'boot_id': boot, 'run_id': cfg['run_id'], 'closed_at': stamp(), 'Session_closed': True,
           'Session_logout_called': True, 'Capture_complete': clean, 'no_unknown_tail': clean, 'stop_reason': 'operator_stop'})
    page.shutdown()


def task(registry, request):
    """The Start task action. Same functions as the product, but the entry point is the stub above."""
    central = Path(registry).parent
    sys.path.insert(0, str(central))
    import manual_background as manual
    manual.session_id = lambda pid: 0
    value = manual.load(registry)
    root = Path(value['collector_root'])
    sys.path[:0] = [str(root / 'src'), value['workspace']]
    mode = (central.parents[1] / 'fixture-mode.txt').read_text()
    if mode == 'start_refused':
        manual.Operations.preflight = lambda self, **kw: (_ for _ in ()).throw(RuntimeError('fixture_refused'))

    def entry(path, run_name):
        serve(sys.argv[sys.argv.index('--config') + 1], mode)
    return manual.run_task(value, request, entrypoint=entry)


if __name__ == '__main__':
    raise SystemExit(task(sys.argv[1], sys.argv[2]))
