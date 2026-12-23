"""Collector-owned diagnostic publishing and bounded capacity observations."""
import os
import shutil
import sqlite3
import stat
import threading
import time
from pathlib import Path


def active_sqlite_bytes(path):
    """Inspect only the active SQLite and its two sidecars. Never scan a work root."""
    path = Path(path)
    total = 0
    for suffix in ('', '-wal', '-shm'):
        try:
            info = os.stat(str(path) + suffix, follow_symlinks=False)
        except FileNotFoundError:
            if suffix:
                continue
            raise
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('active_capture_not_regular')
        total += info.st_size
    return total


def bind_writer_observations(store, initial, fifo):
    """Keep filesystem capacity probes outside the Capture transaction and FIFO."""
    from .capture.storage import BatchNotCommitted

    capacity = {key: initial[key] for key in ('DatabaseAndWalBytes', 'DiskFreeBytes', 'CapacitySafe',
                                             'ResourceWriterSampleMonotonic')}
    closed = threading.Event()
    # Each Capture has its own FIFO. Publish a complete view by reference, without
    # waiting for append_batch/health or taking the queue lock.
    binding = dict(capture=store.run_id, path=os.path.normcase(os.path.abspath(store.path)))
    fifo.capacity_observation = dict(binding, phase='initial', sample=None, error=None)

    def observe_capacity():
        sample = None
        while not closed.is_set():
            began = time.monotonic()
            probe = dict(binding, began=began, sample=sample, error=None)
            fifo.capacity_observation = dict(probe, phase='active_files')
            try:
                size = active_sqlite_bytes(store.path)
                files_done = time.monotonic()
                probe.update(files_done=files_done)
                fifo.capacity_observation = dict(probe, phase='free_space')
                free = shutil.disk_usage(store.path.parent).free
                finished = time.monotonic()
                if finished - began >= 2:
                    raise TimeoutError('writer_capacity_observation_late')
                sample = (began, free, size)
                fifo.capacity_observation = dict(probe, phase='complete', finished=finished, sample=sample)
            except (OSError, ValueError) as error:
                fifo.capacity_observation = dict(probe, phase='failed', finished=time.monotonic(),
                                                 error=type(error).__name__, errno=getattr(error,'errno',None))
            closed.wait(max(0, 1 - (time.monotonic() - began)))

    store.db.execute('PRAGMA busy_timeout=500')
    original_append = store.append_batch
    original_close = store.close

    def append_batch(envelopes):
        for attempt in range(3):
            try:
                return original_append(envelopes)
            except BatchNotCommitted as error:
                cause = error.__cause__
                code = getattr(cause, 'sqlite_errorcode', 0) & 255
                if attempt == 2 or code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                # CaptureStore confirmed absence after rollback; never retry an ambiguous commit.
                time.sleep(.05 * (attempt + 1))

    def health(stats, max_bytes, min_free_bytes):
        observation = fifo.capacity_observation
        sample = observation['sample']
        if sample is not None:
            began, free, size = sample
            capacity.update(DatabaseAndWalBytes=size, DiskFreeBytes=free,
                            CapacitySafe=size < max_bytes and free > min_free_bytes,
                            ResourceWriterSampleMonotonic=began)
        return {'CaptureRunId':store.run_id,'RawRows':stats['CommittedEvents'],
                'LastCommittedLocalSequence':store.last_sequence,
                'ClockSynchronizationStatus':'UNVERIFIED',
                'ClockMonitor':'wall_vs_monotonic_drift_not_NTP_certification',
                'ExternalArchiveStatus':'UNAVAILABLE','WriterCapacityObservationError':observation['error'],
                **capacity,**stats}

    def close(clean=True):
        closed.set()
        return original_close(clean=clean)

    store.append_batch = append_batch
    store.health = health
    store.close = close
    threading.Thread(target=observe_capacity, name='collector-active-capacity-observer', daemon=True).start()


class ObservationPublisher:
    """One daemon and one replaceable pending view. Core receipts never use this."""

    def __init__(self, path):
        self.path = Path(path)
        self.scratch = self.path.with_name(self.path.name + '.collector-view.part')
        self.condition = threading.Condition()
        self.pending = None
        self.finished = False
        self.first_error = None
        self.error = None
        self.failures = 0
        self.published = False
        self.thread = threading.Thread(target=self.run, name='collector-health-view', daemon=True)
        self.thread.start()

    def offer(self, body):
        with self.condition:
            if not self.finished:
                self.pending = body
                self.condition.notify()

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.finished or self.pending is not None)
                body, self.pending = self.pending, None
                if body is None:
                    return
            try:
                self.scratch.write_bytes(body)
                self.scratch.replace(self.path)
            except Exception as error:
                self.error = type(error).__name__
                self.first_error = self.first_error or self.error
                self.failures += 1
            else:
                self.error = None
                self.published = True

    def close(self):
        with self.condition:
            self.finished = True
            self.condition.notify()
        self.thread.join(timeout=.15)
