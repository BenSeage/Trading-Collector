"""SDK-free night coverage. TAIFEX second-resolution sales certify, never supply, ticks."""
import csv
import hashlib
import io
import json
import zipfile
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from itertools import groupby

_NS = 10**9
_TPE = timezone(timedelta(hours=8))
_EPOCH = datetime(1970, 1, 1, tzinfo=_TPE)  # Shioaji's naive Taipei time axis
_HEADER = '成交日期 商品代號 到期月份(週別) 成交時間 成交價格 成交數量(B+S) 近月價格 遠月價格 開盤集合競價'.split()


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


def _summary(rows, scope, start, end, *, official=False, expected=None, minute_rows=None):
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
    if official:
        # The exchange file supplies the observed minute set. Admission of
        # broker data below also requires identical ordered groups and lots.
        missing = sorted(set(range(slots)).difference(occupied))
    else:
        missing = empty_minutes(slots, occupied, (expected or {}).get('empty_minutes', []))
    digest.update(json.dumps(bars, separators=(',', ':')).encode('ascii'))
    result = dict(digest=digest.hexdigest(), volume=volume, minutes=len(bars), groups=groups,
                  last_trade=(_EPOCH + timedelta(seconds=last)).isoformat())
    if missing:
        # Keep dense v1 receipts byte-compatible. Bind the complete sparse
        # scope rather than silently treating unobserved minutes as filled.
        result.update(empty_minutes=missing, minute_slots=slots, basis='TAIFEX_OUTRIGHT_V1')
        result['observed_ohlcv']=hashlib.sha256(json.dumps(
            [[k-start//60,*v] for k,v in bars.items()],separators=(',',':')).encode('ascii')).hexdigest()
    if minute_rows is not None:
        minute_rows.extend([(_EPOCH+timedelta(minutes=k)).isoformat(), *bar] for k,bar in bars.items())
    return result


def _official(lines, scope, start, end):
    if [v.strip() for v in next(lines, [])] != _HEADER:
        raise ValueError('night_official_header')
    dates = {(_EPOCH + timedelta(seconds=t)).strftime('%Y%m%d'): t // 86400 * 86400 for t in (start, end)}
    for line in lines:
        civil, product, month, clock, price, both, near, far, auction = map(str.strip, line)
        if product != scope['product'] or month != scope['month']:
            continue
        if (len(clock) != 6 or not clock.isdigit() or int(clock[:2]) >= 24
                or int(clock[2:4]) >= 60 or int(clock[4:]) >= 60):
            raise ValueError('night_official_time')
        # A later TAIFEX publication for this trading day can include the regular session.
        if civil == scope['day'].replace('-', '') and '084500' <= clock <= '134500':
            continue
        if civil not in dates:
            raise ValueError('night_official_date')
        sec = dates[civil] + int(clock[:2])*3600 + int(clock[2:4])*60 + int(clock[4:])
        price = price.removesuffix('.0')
        if (near != '-' or far != '-' or auction not in ('', '*') or not price.isdigit() or int(price) <= 0
                or not both.isdigit() or int(both) <= 0 or int(both) % 2):
            raise ValueError('night_official_trade')
        yield sec, int(price), int(both) // 2


def reference(zip_bytes: bytes, scope: dict) -> dict:
    """Verify one original-month session in a dated TAIFEX daily sales archive."""
    start, end = _bounds(scope)
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            info, = archive.infolist()
            if info.filename != 'Daily_' + scope['day'].replace('-', '_') + '.csv' or not 0 < info.file_size <= 64*1024**2:
                raise ValueError('night_official_file')
            with archive.open(info) as raw, io.TextIOWrapper(raw, encoding='cp950', newline='') as stream:
                result = _summary(_official(csv.reader(stream), scope, start, end), scope, start, end,
                                  official=True)
    except (zipfile.BadZipFile, csv.Error) as exc:
        raise ValueError('night_official_format') from exc
    return dict(zip_sha256=hashlib.sha256(zip_bytes).hexdigest(), **result)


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
        days = columns['official_trading_date']
        if (info['SchemaIntegrity'] != 'VALIDATED' or info['ReviewReasons'] != ['session_coverage_partial']
                or info['SessionCoverage']['UnassignedRows'] != POLICY['MaxRowsPerSessionKind']
                or first != 0 or not 0 < stop < len(ts)
                or not 0 < ts[stop] - end * _NS <= POLICY['MaxOffsetNs']
                or labels[stop] is not None or days[stop] is not None
                or any(kind != ('night' if i < stop else 'day') or days[i] != plan['day']
                       for i, kind in enumerate(labels) if i != stop)):
            raise ValueError('night_tail_scope_or_quality')
        tail = stop
        stop += 1

    def trades():
        for i in range(first, stop):
            price, qty = prices[i], amounts[i]
            if (type(price) not in (int, float) or not 0 < price < float('inf')
                    or price != int(price) or type(qty) is not int or qty <= 0):
                raise ValueError('night_source_trade')
            yield ts[i] // _NS, int(price), qty

    official = plan.get('reference')
    result = _summary(trades(), plan, start, end, expected=official)
    if not isinstance(official, dict) or any(official.get(k) != v for k, v in result.items()):
        raise ValueError('night_official_mismatch')
    if not plan.get('id'):
        raise ValueError('night_gap_id')
    if partial is not None:
        last = bisect_left(ts, (end - 60)*_NS, first, stop)
        px = prices[last:stop]
        return dict(coverage_verified=False, reason='night_post_session_verified',
                    gap_id=plan['id'], source_rows=[first, stop], policy_sha256=POLICY_SHA,
                    tail_row=tail, tail_ns=ts[tail], tail_offset_ns=ts[tail]-end*_NS,
                    tail_price=int(prices[tail]), tail_lots=amounts[tail], source_session_label=None,
                    last_ohlcv=[int(px[0]), int(max(px)), int(min(px)), int(px[-1]), sum(amounts[last:stop])],
                    post_session_only=True, minute_ohlcv_verified=True, ordered_groups_verified=True,
                    exact_month_verified=True, native_tick_repair_eligible=False, **result)
    return dict(coverage_verified=True, gap_id=plan['id'], source_rows=[first, stop], **result)
