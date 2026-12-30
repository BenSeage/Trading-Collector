"""Fresh Writer and capacity evidence for the two history dispatch checks."""
import time

from .capture.ingress import Ingress


# A reader that waits longer than this reports the Writer as unreadable, and the Collector stops.
# 10 ms stopped a healthy capture on 2026-12-29 18:10:12. The lock never covers disk work.
STATE_LOCK_SECONDS = 2.0


class MeasuredIngress(Ingress):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.writer_oldest = None
        self.last_commit = None
        self.last_commit_latency_ms = None

    def take_batch(self, limit=256, timeout=.2):
        self._available.wait(timeout)
        with self._state_lock:
            batch = super().take_batch(limit, 0)
            self.writer_oldest = batch[0].enqueued_perf_ns if batch else None
            return batch

    def committed(self, batch):
        with self._state_lock:
            super().committed(batch)
            self.last_commit = time.perf_counter_ns()
            self.last_commit_latency_ms = (self.last_commit - batch[0].enqueued_perf_ns) / 1e6
            self.writer_oldest = None

    def _progress_times(self):
        # Both clocks here use perf_counter_ns. Writer takes the oldest prefix.
        oldest = self.writer_oldest if self._counts['WriterInFlight'] else (
            self.queue.queue[0].enqueued_perf_ns if self._counts['QueueDepth'] else None)
        return dict(FIFOObservedPerfNs=time.perf_counter_ns(), LastCommitAckPerfNs=self.last_commit,
                    OldestPendingPerfNs=oldest)

    def stats(self):
        with self._state_lock:
            return {**super().stats(), **self._progress_times()}

    def progress_snapshot(self):
        # Called only on expiry, never with the supervisor lock held. Copy counters
        # from one FIFO critical section; no Queue methods, disk or health reads.
        if not self._state_lock.acquire(timeout=STATE_LOCK_SECONDS):
            raise TimeoutError('fifo_progress_lock')
        try:
            return dict(self._counts, CaptureRunId=self.run_id, **self._progress_times())
        finally:
            self._state_lock.release()

    def history_evidence(self):
        with self._state_lock:
            now = time.perf_counter_ns()
            stats = super().stats()
            fifo_oldest = self.queue.queue[0].enqueued_perf_ns if stats['QueueDepth'] else None
            writer_oldest = self.writer_oldest if stats['WriterInFlight'] else None
            oldest = min((x for x in (fifo_oldest, writer_oldest) if x is not None), default=None)
            return {
                **stats, 'observed_monotonic_ns': now,
                'oldest_pending_ms': (now-oldest)/1e6 if oldest is not None else None,
                'last_commit_age_ms': (now-self.last_commit)/1e6 if self.last_commit is not None else None,
                'last_commit_latency_ms': self.last_commit_latency_ms,
            }


def dispatch_resources(stats, capacity, previous, *, live, maintenance, archive, coverage, stopping, policy_transition):
    queue, writing = stats['QueueDepth'], stats['WriterInFlight']
    free = capacity.get('latest') or {}
    writer = capacity.get('C_work_tracking') or {}
    data = capacity.get('data_volume') or {}
    pending = queue + writing
    delta = pending - (previous['QueueDepth'] + previous['WriterInFlight']) if previous else None
    progress = stats['CommittedEvents'] - previous['CommittedEvents'] if previous else None
    sample = {
        'queue_depth': queue, 'writer_inflight': writing, 'queue_capacity': stats['QueueCapacity'],
        'queue_delta': delta, 'committed_events': stats['CommittedEvents'], 'commit_delta': progress,
        'oldest_pending_ms': stats['oldest_pending_ms'], 'last_commit_age_ms': stats['last_commit_age_ms'],
        'last_commit_latency_ms': stats['last_commit_latency_ms'], 'writer_healthy': live,
        'writer_capacity_evidence_fresh': writer.get('active_writer_evidence_fresh'),
        'active_capacity_evidence_fresh': writer.get('active_capacity_evidence_fresh'),
        'active_capacity_safe': writer.get('active_capacity_safe'),
        'active_capacity_sample_age_ms': writer.get('active_capacity_sample_age_ms'),
        'resource_stop_reason': capacity.get('reason'),
        'volume_evidence_age_ms': capacity.get('last_success_age_ms'), 'd_volume_evidence_fresh': data.get('fresh'),
        'd_volume_evidence_age_s': data.get('age_seconds'), 'c_free_bytes': free.get('C_free_bytes'),
        'd_free_bytes': free.get('D_free_bytes'), 'history_io_safe': capacity['history_IO_safe'],
        'maintenance': maintenance, 'archive_inflight': archive, 'coverage_inflight': coverage,
        'stopping': stopping, 'policy_transition': policy_transition,
    }
    # Half of a normal Writer batch (256) and at most one Writer health interval
    # of waiting. A growing burst must first show that commits are keeping up.
    limit = min(128, max(1, stats['QueueCapacity']//10))
    tests = (
        (not live, 'writer_unhealthy'),
        (not capacity['history_IO_safe'], 'resource_supervision_unqualified'),
        (maintenance or stopping or policy_transition, 'history_maintenance_or_policy_hold'),
        (archive or coverage, 'history_background_work_inflight'),
        (pending > limit, 'history_writer_backlog'),
        (pending and (sample['oldest_pending_ms'] is None or sample['oldest_pending_ms'] > 1000), 'history_writer_oldest_pending'),
        (pending and (sample['last_commit_age_ms'] is None or sample['last_commit_age_ms'] > 1000), 'history_writer_commit_stale'),
        (pending and sample['last_commit_latency_ms'] is not None and sample['last_commit_latency_ms'] > 1000, 'history_writer_commit_latency'),
        (delta is not None and delta > limit//4 and progress < delta, 'history_writer_backlog_growing'),
    )
    return {**sample,'reasons':[reason for failed,reason in tests if failed]}


class HistoryDispatchDeferred(RuntimeError):
    def __init__(self, evidence):
        super().__init__('history_resource_changed_before_dispatch')
        self.evidence = evidence
