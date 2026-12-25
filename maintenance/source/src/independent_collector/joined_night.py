"""A trading day whose own answer came back without its night. After a holiday the supplier usually
files that night under the holiday, so it comes from the separate whole-night answer."""
from datetime import date, timedelta
import json
from .boundary import NO_NIGHT
from .common import digest
from .night_plan import identity
from .night_proof import HISTORY_ONLY, LIVE, LIVE_ROWS, UNVERIFIED

LABEL = '日盤可讀，夜盤由整夜查詢補齊'
REMAINING = '兩次查詢分開保存。收盤後未歸盤的成交維持隔離'


def after_holiday(start, day):
    """A weekday lies between the evening the night opened and its trading day.

    A forecast for asking early, never evidence: 22 of 24 such days so far lacked their night."""
    d, last = date.fromisoformat(start[:10]) + timedelta(days=1), date.fromisoformat(day)
    while d < last:
        if d.weekday() < 5:
            return True
        d += timedelta(days=1)
    return False


def read_nights(db):
    """In the caller's snapshot. Only nights of days whose own answer is still partial."""
    return [tuple(r) for r in db.execute("""SELECT p.id,p.day,p.manifest,g.gap_id,g.plan,r.state,i.record,j.manifest
        FROM gap_repair_requests g CROSS JOIN publication p ON p.id=g.request_id
        CROSS JOIN requests r ON r.id=p.id CROSS JOIN jobs j ON j.product='TMF' AND j.day=p.day
        LEFT JOIN history_item_reviews i ON i.request_id=p.id
        WHERE p.state='COMMITTED' AND r.product='TMF' AND r.day=p.day AND j.status='PARTIAL'
        AND json_extract(g.plan,'$.session')='night' AND json_extract(g.plan,'$.query_type')='AllDay'
        ORDER BY g.rowid DESC LIMIT 32""")]


def verified_nights(records):
    """The proof decided when the night was stored, or the pinned replay of that exact answer.

    An unverified total counts too, and says so. Ordinary whole-day answers never had their total checked."""
    from .night16 import VERIFIED
    from .night_receipts import REPLAY
    found = {}
    for rid, day, manifest, gap, plan, state, review, _ in records:
        m, plan = json.loads(manifest), json.loads(plan)
        proof = m.get('GapCoverageProof') or {}
        pin = REPLAY.get(rid)
        if pin and state == 'FAILED':
            if not review or (digest(m), digest(json.loads(review))) != (pin['manifest'], pin['review']):
                continue
            proof = pin['proof']
        native = state == 'VALIDATED' and proof.get('coverage_verified') is True and m.get('SourceCompleteness') in (
            'VERIFIED_CLOSED_NIGHT', 'CLOSED_NIGHT_TOTAL_UNVERIFIED')
        tail = state == 'FAILED' and (proof.get('reason'), proof.get('basis')) in (
            (VERIFIED, LIVE), (VERIFIED, LIVE_ROWS), (UNVERIFIED, HISTORY_ONLY))
        if ((native or tail) and m.get('GapRepairPlan') == plan and m.get('request_id') == rid
                and gap == identity(plan) == proof.get('gap_id') and plan['day'] == day):
            found.setdefault(day, dict(request_id=rid, manifest_sha256=digest(m), start=plan['start'], end=plan['end'],
                contract=plan['contract'], month=plan['month'], minutes=proof['minutes'], lots=proof['volume'],
                rows=proof['source_rows'][1]-proof['source_rows'][0], native=native,
                total_verified=proof.get('total_verified', True)))
    return found


def join(day, m, calendar, nights):
    """The night for a day-only answer, or None. Neither original record is changed."""
    night = nights.get(day)
    if not night or m.get('requested_date') != day or day in calendar.value.get('quarantined_dates', []):
        return None
    sessions = m.get('SessionCoverage') or {}
    close = m.get('HistoricalCloseBoundaryReview') or {}
    if (m.get('requested_query_type') != 'AllDay' or m.get('requested_contract') != 'TMFR1'
            or m.get('FullEightFieldsAcquired') is not True or m.get('ReviewReasons') != ['session_coverage_partial']
            or sorted(sessions.get('ExpectedSessions', [])) != ['day', 'night'] or sessions.get('ObservedSessions') != ['day']
            or close.get('Reason') != NO_NIGHT or any(e['ExpectedSessionKind'] != 'day' for e in close.get('BoundaryExceptions', []))
            or len(close.get('BoundaryExceptions', [])) != m.get('UnassignedRows')):
        return None
    planned = [s for s in calendar.sessions if (s['trading_date'], s['kind']) == (day, 'night')]
    if (len(planned) != 1 or planned[0]['start'] != night['start']
            or planned[0].get('end_by_contract_month', {}).get(night['month'], planned[0]['end']) != night['end']):
        return None
    return dict(night, day_manifest_sha256=digest(m))


def joined_days(records, calendar):
    """By the request of the day's own answer. Decided on full records, the views keep only a summary."""
    nights, found = verified_nights(records), {}
    for record in records:
        m = json.loads(record[-1])
        night = join(record[1], m, calendar, nights)
        if night:
            found[m['request_id']] = night
    return found


def overlay(items, counts, joined):
    """Show the day's own finding as settled. Call on fresh projections only."""
    for item in items:
        current = item.get('current')
        if item['request_id'] in joined and current['status'] == 'UNREVIEWED':
            night = joined[item['request_id']]
            current.update(status='NIGHT_JOINED', label=LABEL, mapped_day=item['day'], readable='日盤逐筆及整夜查詢',
                           remaining=REMAINING + ('' if night['total_verified'] else '。夜盤總口數未核對'), joined_night=night)
            counts['unreviewed'] -= 1
            counts['unreviewed_items'] -= 1
            counts['scope_checked'] += 1
