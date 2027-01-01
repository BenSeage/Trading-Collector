"""SDK-free night coverage. The live feed of the same broker certifies a whole-night answer."""
import hashlib
import json
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from itertools import groupby

from .common import digest

_NS = 10**9
_TPE = timezone(timedelta(hours=8))
_EPOCH = datetime(1970, 1, 1, tzinfo=_TPE)  # Shioaji's naive Taipei time axis
LIVE = 'SHIOAJI_LIVE_TOTALS_V1'
# Accepted for use, never as proof that the night is complete. Nobody saw the closing total.
LIVE_ROWS = 'SHIOAJI_LIVE_ROWS_V1'  # part of the night was received live
HISTORY_ONLY = 'SHIOAJI_HISTORY_ONLY_V1'  # none of it was
UNVERIFIED = 'night_total_unverified'


def _bounds(scope):
    if (scope.get('product'), scope.get('channel'), scope.get('session')) != ('TMF', 'Tick', 'night'):
        raise ValueError('night_scope')
    month = datetime.strptime(scope.get('month', ''), '%Y%m')
    if scope.get('contract') != 'TMF' + 'ABCDEFGHIJKL'[month.month-1] + str(month.year % 10):
        raise ValueError('night_original_month')
    start, end = (datetime.fromisoformat(scope.get(key, '')) for key in ('start', 'end'))
    if (any(t.utcoffset() != _TPE.utcoffset(None) or t.second or t.microsecond for t in (start, end))
            or start >= end or end.date() > datetime.strptime(scope.get('day', ''), '%Y-%m-%d').date()):
        raise ValueError('night_bounds')
    return int((start - _EPOCH).total_seconds()), int((end - _EPOCH).total_seconds())


def empty_minutes(slots, observed, reference_empty):
    """Absence is not a trade. Only a matching independent mask certifies a gap."""
    actual = sorted(set(observed))
    if (not actual or any(type(m) is not int or not 0 <= m < slots for m in actual)
            or any(type(m) is not int for m in reference_empty)):
        raise ValueError('invalid_minute_scope')
    missing = sorted(set(range(slots)).difference(actual))
    if missing != reference_empty:
        raise ValueError('unproved_zero_or_conflicting_trade')
    return missing


def verified_empty(review, certificate):
    """Only the pinned original-month outright scope; never synthesize a bar."""
    if (not review.get('verifiedMinutes') or not certificate or
            any(review[k] != certificate[k] for k in
                ('day','kind','month','start','end','request','manifest','parquet','proof','minuteSHA'))
            or review['empty'] != certificate['empty']):
        raise ValueError('zero_trade_binding_changed')
    observed = []
    for bar in review['bars']:
        offset = bar['start'] - review['start']
        if offset % 60000 or bar['volume'] <= 0 or bar.get('synthetic'):
            raise ValueError('unverified_bar')
        observed.append(offset // 60000)
    if observed != sorted(set(observed)):
        raise ValueError('duplicate_or_unordered_bar')
    return empty_minutes((review['end']-review['start'])//60000, observed, certificate['empty'])


def _summary(rows, scope, start, end, *, expected=None, minute_rows=None):
    identity = [scope[k] for k in ('day', 'session', 'product', 'month', 'contract', 'channel')]
    digest = hashlib.sha256(json.dumps(['TMF-night-v1', *identity, start, end]).encode('ascii'))
    bars = {}
    volume = groups = 0
    last = start
    # The two feeds split fills differently. Preserve order even within one second.
    for (sec, price), trades in groupby(rows, lambda row: (row[0], row[1])):
        if not last <= sec <= end:
            raise ValueError('night_time_order_or_bounds')
        qty = sum(row[2] for row in trades)
        digest.update(f'\n{sec},{price},{qty}'.encode('ascii'))
        last = sec
        groups += 1
        volume += qty
        minute = min(sec // 60, end // 60 - 1)
        bar = bars.setdefault(minute, [price, price, price, price, 0])
        bar[1] = max(bar[1], price)
        bar[2] = min(bar[2], price)
        bar[3] = price
        bar[4] += qty
    slots = (end - start) // 60
    if not bars:
        raise ValueError('night_no_outright_reference')
    occupied = [m - start//60 for m in bars]
    basis = (expected or {}).get('basis')
    live = basis in (LIVE, LIVE_ROWS, HISTORY_ONLY)
    if live:
        # The exact running totals already leave no lots for an unobserved minute.
        missing = sorted(set(range(slots)).difference(occupied))
    else:
        missing = empty_minutes(slots, occupied, (expected or {}).get('empty_minutes', []))
    digest.update(json.dumps(bars, separators=(',', ':')).encode('ascii'))
    result = dict(digest=digest.hexdigest(), volume=volume, minutes=len(bars), groups=groups,
                  last_trade=(_EPOCH + timedelta(seconds=last)).isoformat())
    if missing and basis in (LIVE_ROWS, HISTORY_ONLY):
        result.update(minutes_without_trades=missing, minute_slots=slots)
    elif missing:
        # Keep dense v1 receipts byte-compatible. Bind the complete sparse
        # scope rather than silently treating unobserved minutes as filled.
        result.update(empty_minutes=missing, minute_slots=slots, basis=LIVE if live else 'TAIFEX_OUTRIGHT_V1')
        result['observed_ohlcv']=hashlib.sha256(json.dumps(
            [[k-start//60,*v] for k,v in bars.items()],separators=(',',':')).encode('ascii')).hexdigest()
    if minute_rows is not None:
        minute_rows.extend([(_EPOCH+timedelta(minutes=k)).isoformat(), *bar] for k,bar in bars.items())
    return result


def live_reference(scope, sources, breaks):
    """What the broker's own live feed proves about a closed night.

    Every live trade carries the running session total, so a whole-night answer must
    reproduce each captured stretch row by row and place it at the same total."""
    start, end = _bounds(scope)
    if any(s.get('clock_only') for s in sources):
        if _complete_without_clock([s for s in sources if not s['warn'] or s.get('clock_only')], end):
            sources = [dict(s, warn=False) if s.get('clock_only') else s for s in sources]
    spans, final = [], None
    for source in sources:
        rows = [*source['trades'], *source.get('closing', ())]
        if source['warn'] or not rows:
            continue
        begin = 0
        for i in range(1, len(rows) + 1):
            if i < len(rows) and rows[i][4] - rows[i][2] == rows[i-1][4]:
                continue
            part = rows[begin:i]
            begin = i
            spans.append(dict(run=source['anchor']['run'], database=source['anchor']['database'],
                              tip=source['anchor']['tip'], before=part[0][4] - part[0][2], total=part[-1][4],
                              rows=len(part), first=part[0][0], last=part[-1][0], sha256=_rows_sha(part)))
        if final is None or rows[-1][4] >= final[0][4]:
            final = rows[-1], source['anchor']
    if not final or len(spans) > 32:
        return None
    last, anchor = final
    closed = (_EPOCH + timedelta(seconds=end + 1))
    def at(text):
        return datetime.fromisoformat(text)
    # The feed must have been listening when the session closed.
    observed = ((anchor['closed'] is None or at(anchor['closed']) >= closed) and not any(
        b['run'] == anchor['run'] and at(b['from']) < closed and at(b['to']) > _EPOCH + timedelta(seconds=last[0]//_NS)
        for b in breaks))
    spans.sort(key=lambda v: (v['before'], v['total'], v['run']))
    # Without the close, the last total is only a lower bound of the night.
    return dict(basis=LIVE if observed else LIVE_ROWS, volume=last[4], close_observed=observed, spans=spans)


def _complete_without_clock(sources, end):
    """A wrong local clock only spoils receipt times. Exchange times and running totals may still prove the whole night:
    every lot from the first to a closing trade stamped after the session, in exchange order, without a hole."""
    points = {}
    for source in sources:
        rows = [*source['trades'], *source.get('closing', ())]
        if any(points.setdefault(row[4], row[:5]) != row[:5] for row in rows):
            return False
    rows = [points[total] for total in sorted(points)]
    return (bool(rows) and rows[0][4] == rows[0][2] and rows[-1][0] > end * _NS
            and all(a[0] <= b[0] and b[4] - b[2] == a[4] for a, b in zip(rows, rows[1:])))


def _rows_sha(rows):
    value = hashlib.sha256()
    for row in rows:
        value.update(f'{row[0]},{row[1]},{row[2]},{row[3]}\n'.encode('ascii'))
    return value.hexdigest()


def _match_live(rows, reference):
    """Exact rows wherever the live feed was captured, each at its running total.
    Returns how many rows lie within the last live total. That must be all of them if the close was observed."""
    at, total = {0: 0}, 0
    for i, row in enumerate(rows, 1):
        total += row[2]
        at[total] = i
    if total != reference['volume'] and (reference['basis'] == LIVE or total < reference['volume']):
        raise ValueError('night_live_volume_mismatch')
    for span in reference['spans']:
        i, j = at.get(span['before']), at.get(span['total'])
        if i is None or j is None or j - i != span['rows'] or _rows_sha(rows[i:j]) != span['sha256']:
            raise ValueError('night_live_rows_mismatch')
    return at[reference['volume']]


def night_proof(payload: dict, plan: dict, *, partial=None) -> dict:
    """Match the contiguous official night slice of a Taiwan AllDay response."""
    start, end = _bounds(plan)
    ts, prices, amounts = (payload.get(k) for k in ('ts', 'close', 'volume'))
    if (not all(isinstance(col, (list, tuple)) for col in (ts, prices, amounts))
            or not len(ts) == len(prices) == len(amounts)
            or any(type(t) is not int or (i and t < ts[i-1]) for i, t in enumerate(ts))):
        raise ValueError('night_source_columns_or_order')
    first, stop = bisect_left(ts, start * _NS), bisect_right(ts, end * _NS)

    # Only the validated, otherwise clean AllDay path supplies these original labels.
    # A matched tail certifies the post-session projection, never the native feed.
    if partial is not None:
        from .boundary import POLICY, POLICY_SHA
        info, columns = partial
        labels = columns['official_session']
        # The closing auction can print several rows. The exact match below decides, not their number.
        tails = info['SessionCoverage']['UnassignedRows']
        days = columns['official_trading_date']
        if (info['SchemaIntegrity'] != 'VALIDATED' or info['ReviewReasons'] != ['session_coverage_partial']
                or first != 0 or tails < 1 or not 0 < stop <= len(ts) - tails
                or any(not 0 < ts[i] - end * _NS <= POLICY['MaxOffsetNs']
                       or labels[i] is not None or days[i] is not None for i in range(stop, stop + tails))
                or any(kind != ('night' if i < stop else 'day') or days[i] != plan['day']
                       for i, kind in enumerate(labels) if not stop <= i < stop + tails)):
            raise ValueError('night_tail_scope_or_quality')
        tail = stop + tails - 1
        total = sum(amounts[stop:tail+1])
        stop += tails

    def trades():
        for i in range(first, stop):
            price, qty = prices[i], amounts[i]
            if (type(price) not in (int, float) or not 0 < price < float('inf')
                    or price != int(price) or type(qty) is not int or qty <= 0):
                raise ValueError('night_source_trade')
            yield ts[i] // _NS, int(price), qty

    official = plan.get('reference')
    if not isinstance(official, dict):
        raise ValueError('night_reference_missing')
    result = _summary(trades(), plan, start, end, expected=official)
    basis = official.get('basis')
    uncertain = basis in (LIVE_ROWS, HISTORY_ONLY)
    if basis == LIVE or uncertain:
        kinds = payload['tick_type']
        known = _match_live([(ts[i], int(prices[i]), amounts[i], kinds[i]) for i in range(first, stop)], official)
        result.update(basis=basis, reference_sha256=digest(official))
        if uncertain:
            result.update(total_verified=False, minute_ohlcv_verified=False, ordered_groups_verified=False,
                          live_total=official['volume'], unverified_rows=stop-first-known,
                          unverified_lots=result['volume']-official['volume'],
                          verified_until=(_EPOCH + timedelta(microseconds=ts[first+known-1]//1000)).isoformat(timespec='milliseconds') if known else None)
    elif any(official.get(k) != v for k, v in result.items()):
        raise ValueError('night_official_mismatch')
    if not plan.get('id'):
        raise ValueError('night_gap_id')
    if partial is not None or uncertain:
        last = bisect_left(ts, (end - 60)*_NS, first, stop)
        px = prices[last:stop]
        result['last_ohlcv'] = [int(px[0]), int(max(px)), int(min(px)), int(px[-1]), sum(amounts[last:stop])] if px else None
    if partial is not None or basis == HISTORY_ONLY:
        proof = dict(coverage_verified=False, reason=UNVERIFIED if basis == HISTORY_ONLY else 'night_post_session_verified',
                     gap_id=plan['id'], source_rows=[first, stop],
                     post_session_only=True, minute_ohlcv_verified=True, ordered_groups_verified=True,
                     exact_month_verified=True, native_tick_repair_eligible=False)
        if partial is not None:
            proof.update(policy_sha256=POLICY_SHA, tail_row=tail, tail_ns=ts[tail], tail_offset_ns=ts[tail]-end*_NS,
                         tail_price=int(prices[tail]), tail_lots=amounts[tail], source_session_label=None)
        if partial is None or tails > 1:
            proof.update(tail_rows=tails if partial is not None else 0, tail_total_lots=total if partial is not None else 0)
        return {**proof, **result}
    # With LIVE_ROWS this covers the part received live and its gaps. total_verified says the rest is not.
    return dict(coverage_verified=True, gap_id=plan['id'], source_rows=[first, stop], **result)
