"""Windows rate evidence for the independent Collector's single writer only."""
import ctypes
import os
import time

LIMIT = 250_000_000   # original wall-versus-monotonic limit, ns
CADENCE = 250_000_000 # writer already wakes every <=200ms, even on empty batches


class ClockGuard:
    def __init__(self, committed=None):
        # Immutable-by-replacement. Commit state is stored in the same transaction as its rows.
        self.phase = committed['phase'] if committed else None

    def poll(self):
        qpc = time.perf_counter_ns()
        if self.phase and 0 <= qpc - self.phase['sample'][0] < CADENCE:
            return
        wall = time.time_ns()
        if os.name != 'nt':
            self.observe(qpc, wall, None, None, None, 'not_windows')
            return
        adj, inc, disabled = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_int()
        if not ctypes.windll.kernel32.GetSystemTimeAdjustment(
                ctypes.byref(adj), ctypes.byref(inc), ctypes.byref(disabled)):
            self.observe(qpc, wall, None, None, None, 'win32_error_%d' % ctypes.GetLastError())
            return
        self.observe(qpc, wall, adj.value, inc.value, disabled.value)

    def observe(self, qpc, wall, adjustment, increment, disabled, error=None):
        # Never infer a correction from the capture's observed drift. Credit only intervals
        # bounded by actual, valid kernel rates. Use QPC for elapsed time, not rounded uptime.
        if error:
            rate = None
        elif not increment or disabled not in (0, 1) or abs(adjustment-increment)*2 > increment:
            error, rate = 'invalid_rate', None
        else:
            rate = 0.0 if disabled else (adjustment-increment)/increment
        sample = [qpc, wall, adjustment, increment, disabled, rate, error]
        old = self.phase
        if not old:
            self.phase = dict(sample=sample, credit=0, residual=0, low=0, high=0,
                              uncredited=0, fault=None)
            return
        previous = old['sample']
        elapsed = qpc - previous[0]
        drift = (wall-previous[1])-elapsed
        paired = (0 < elapsed <= 2*CADENCE and previous[5] is not None and rate is not None)
        credit = round(elapsed*(previous[5]+rate)/2) if paired else 0
        residual = old['residual'] + drift-credit
        low, high = min(old['low'], residual), max(old['high'], residual)
        fault = old['fault']
        if not fault:
            if elapsed <= 0:
                fault = 'nonmonotone_counter'
            elif wall < previous[1]:
                fault = 'wall_reversed'
            elif abs(drift) > LIMIT or high-low > LIMIT:
                fault = 'unexplained_shift'
        self.phase = dict(sample=sample, credit=old['credit']+credit, residual=residual,
                          low=low, high=high, uncredited=old['uncredited']+int(not paired), fault=fault)

    def review(self, record, committed):
        phase = self.phase
        # A resumed legacy stream has no credited past adjustment. Its first
        # r037 sample starts at zero, so the legacy drift cannot be rebased.
        origin = committed['origin'] if committed else phase['credit']
        credit = phase['credit'] - origin
        residual = round(record['WallVsMonotonicDriftMs']*1_000_000)-credit
        prior_fault = committed['fault'] if committed else None
        fault = prior_fault or phase['fault']
        low = min(committed['low'] if committed else 0, residual)
        high = max(committed['high'] if committed else 0, residual)
        if not fault and high-low > LIMIT:
            fault = 'unexplained_capture_drift'
        if fault:
            record['DataQualityFlags'].append('wall_clock_step_detected')
        record['ClockSlewCreditNs'] = credit
        record['ClockSlewResidualNs'] = residual
        state = dict(phase=phase, origin=origin, low=low, high=high, fault=fault)
        if not committed or committed['phase'] is not phase or fault != prior_fault:
            record['ClockEvidenceV1'] = state
        return state
