"""Single-writer, bounded in-memory evidence. Never used to grant progress."""
import sqlite3
import sys
import threading
import time

from .clock_guard import ClockGuard
from .diagnostics import redact
from .history_resources import MeasuredIngress


def writer_snapshot(fifo, recent=False):
    """Read one published pointer. No FIFO lock, SQL, file or worker wait."""
    journal = getattr(fifo, 'writer_stages', None)
    if journal is None:
        return {'available': False}
    view = journal.view.copy()
    if not recent:
        view.pop('recent', None)
    return view


class _Stages:
    # Only the writer mutates this object. Never mutate any already published dict.
    def __init__(self, store):
        self.view = dict(available=True, capture=store.run_id, database_id=store.binding['DatabaseId'],
                         path=str(store.path), connection_id=f'writer:{id(store.db):x}',
                         writer_tid=threading.get_native_id(), writer_thread=threading.current_thread().name,
                         clock='perf_counter_ns', last_commit=None, last_completed=None, recent=(),
                         active=None, error=None, sqlite_error=None, pragmas={})
        self.batch = 0
        self.move('inspect', 'connection_settings')
        for key in ('journal_mode', 'synchronous', 'busy_timeout', 'wal_autocheckpoint', 'locking_mode'):
            try:
                value = store.db.execute('PRAGMA ' + key).fetchone()[0]
            except sqlite3.Error as exc:
                self.record_error(exc, 'pragma_' + key)
                value = None
            self.view = {**self.view, 'pragmas': {**self.view['pragmas'], key: value}}
        self.move('idle', 'ready')

    def move(self, stage, operation, *, new=False, **data):
        now = time.perf_counter_ns()
        old = self.view['active']
        if old is None or new:
            active = dict(spans=(), span_count=0, batch_id=None, rows=0)
        else:
            # Cap failure-path rollback/verification loops as well as success traces.
            span = (old['stage'], old['operation'], old['started_ns'], now)
            active = {**old, 'spans': old['spans'][-31:] + (span,), 'span_count': old['span_count'] + 1}
        self.view = {**self.view, 'active': dict(active, stage=stage, operation=operation,
                                                  started_ns=now, **data)}

    def record_error(self, exc, operation):
        active = self.view['active'] or {'stage': 'between_batches', 'batch_id': None}
        error = dict(at_ns=time.perf_counter_ns(), stage=active['stage'], operation=operation,
                     batch_id=active['batch_id'], exception=type(exc).__name__, message=redact(exc)[:384],
                     sqlite_errorcode=getattr(exc, 'sqlite_errorcode', None),
                     sqlite_errorname=getattr(exc, 'sqlite_errorname', None))
        self.view = {**self.view, 'error': error,
                     'sqlite_error': error if isinstance(exc, sqlite3.Error) else self.view['sqlite_error']}

    def acknowledged(self, ack, counters):
        self.move('done', 'ack_returned', after=counters)
        done = self.view['active']
        last = dict(ack_ns=ack, batch_id=done['batch_id'], sequence=done['last_seq'],
                    committed=counters['CommittedEvents'])
        self.view = {**self.view, 'last_commit': last, 'last_completed': done,
                     'recent': self.view['recent'][-15:] + (done,), 'active': None}


class _WriterDB:
    """Forward the original CaptureStore connection calls with no SQL/parameter changes."""
    def __init__(self, db, journal):
        self.db, self.journal = db, journal

    def __getattr__(self, key):
        return getattr(self.db, key)

    def execute(self, sql, *args):
        verb = sql.split(' ', 1)[0].upper()
        op = {'BEGIN': 'begin_immediate', 'COMMIT': 'commit', 'ROLLBACK': 'rollback',
              'SELECT': 'resolve', 'UPDATE': 'close_run'}.get(verb)
        if not op:
            op = 'capture_state' if 'capture_state' in sql else 'diagnostic'
        return self._call(op, self.db.execute, sql, *args)

    def executemany(self, sql, rows):
        return self._call('events', self.db.executemany, sql, rows)

    def close(self):
        return self._call('close', self.db.close)

    def _call(self, op, method, *args):
        j = self.journal
        j.move(op if op in ('commit', 'close') else 'execute', op)
        try:
            result = method(*args)
        except Exception as exc:
            j.record_error(exc, op)
            j.move('failed', op)
            raise
        j.move('returned', op)
        return result


def bind_writer_stages(store, fifo):
    # Called on this capture's writer only, after r034's busy_timeout binding.
    fifo.clock = store.clock_sampler = ClockGuard(store.clock_review)
    fifo.clock.poll()
    journal = fifo.writer_stages = _Stages(store)
    store.db = _WriterDB(store.db, journal)
    append = store.append_batch

    def observed_append(batch):
        result = append(batch)
        # Presence may prove the transaction durable even when COMMIT raised.
        journal.move('resolved', store.last_batch_outcome, outcome=store.last_batch_outcome)
        return result

    store.append_batch = observed_append


BURST_BATCH_LIMIT = 1024


class StagedIngress(MeasuredIngress):
    def _batch_counts(self):
        # Caller already holds the short ingress lock, never a SQLite transaction.
        c = self._counts
        times = self._progress_times()
        now, oldest = times['FIFOObservedPerfNs'], times['OldestPendingPerfNs']
        return dict(at_ns=now, Accepted=c['Accepted'], QueueDepth=c['QueueDepth'],
                    WriterInFlight=c['WriterInFlight'], CommittedEvents=c['CommittedEvents'],
                    oldest_pending_ns=now - oldest if oldest is not None else None)

    def take_batch(self, limit=256, timeout=.2):
        j = self.writer_stages
        j.move('wait', 'available', new=True)
        self._available.wait(timeout)
        self.clock.poll()
        j.move('dequeue', 'take_batch')
        with self._state_lock:
            # Coalesce an already queued prefix after a slow commit. No batching
            # delay, no change to FIFO assignment or to the transaction boundary.
            if limit == 256 and self._counts['QueueDepth'] > limit:
                limit = min(self._counts['QueueDepth'], BURST_BATCH_LIMIT)
            batch = super().take_batch(limit, 0)
            if batch:
                counts = self._batch_counts()
        if batch:
            j.batch += 1
            j.move('prepare', 'assign_fifo', batch_id=j.batch, rows=len(batch), before=counts)
        else:
            j.move('idle', 'no_batch')
        return batch

    def assigned(self, batch):
        super().assigned(batch)
        if batch:
            self.writer_stages.move('prepare', 'append_batch', first_seq=batch[0].local_sequence,
                                    last_seq=batch[-1].local_sequence)

    def committed(self, batch):
        j = self.writer_stages
        j.move('ack', 'ingress_committed')
        with self._state_lock:
            super().committed(batch)
            counts = self._batch_counts()
        j.acknowledged(self.last_commit, counts)

    def fail_pending(self, batch):
        # Preserve the terminal writer failure separately from its first SQLite exception.
        exc = sys.exception()
        if exc is not None and hasattr(self, 'writer_stages'):
            j = self.writer_stages
            j.record_error(exc, (j.view['active'] or {}).get('operation', 'write_loop'))
            j.move('failed', 'fail_pending')
        return super().fail_pending(batch)
