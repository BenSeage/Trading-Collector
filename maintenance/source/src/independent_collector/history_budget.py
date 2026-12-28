"""Collector-local admission. Account deltas are not per-request settlement."""
from datetime import datetime, timedelta, timezone
import json

from .calendar_windows import coverage, next_reset, window_status
from .common import aware, integer

DYNAMIC = 'usage_dynamic_v2'
RATE_LIMIT = 50
MARKET_LIMITS = {'ticks': 10, 'kbars': 270}
RECENT_SESSIONS = 3
RESPONSE_OVERHEAD = 4096  # Existing model, not a fixed safety reserve.
USAGE_MAX_AGE = 90
# Traffic MTX must leave untouched so that TMF's daily answer and its repairs always fit.
# The largest TMF reservation up to 2026-12-25 was 118 MiB.
TMF_HEADROOM = 128 * 1024**2
MTX_FAILURE_STOP = 3  # each date is asked once, so a systematic fault must not use up every date
MTX_FIRST_ESTIMATE = 64 * 1024**2  # until MTX has a measured answer of its own
OBSERVATION_LIMIT = 68  # periodic 60 s + usage timeout 3 s + scheduler 5 s


def traffic(usage):
    if (not isinstance(usage,dict) or not integer(usage.get('limit_bytes'), 1)
            or not all(integer(usage.get(key)) for key in ('bytes', 'remaining_bytes'))
            or usage['bytes'] + usage['remaining_bytes'] > usage['limit_bytes']):
        return None
    reserve = (usage['limit_bytes'] + 9) // 10
    return {'limit_bytes': usage['limit_bytes'], 'used_bytes': usage['bytes'],
            'remaining_bytes': usage['remaining_bytes'], 'reserve_bytes': reserve,
            'available_bytes': max(0, usage['remaining_bytes'] - reserve),
            'percent_used': 100 * usage['bytes'] / usage['limit_bytes']}


def market_scope(calendar, cfg, now):
    state = window_status(calendar, cfg, now)
    session = state['current_session']
    deadline = now + timedelta(seconds=cfg['historical_query_timeout_seconds'])
    reset = next_reset(calendar, now)
    qualified = any(a <= now and deadline < b for a, b in coverage(calendar))
    if getattr(calendar, 'uncertain_after', None) and deadline >= calendar.uncertain_after:
        qualified = False
    if reset and deadline >= aware(reset):
        return state, 'quota_reset_horizon'
    if not qualified:
        return state, state['reason'] if state['market_status'] == 'UNKNOWN' else 'market_buffer_or_query_horizon'
    if session:
        if deadline >= aware(session['end']):
            return state, 'market_buffer_or_query_horizon'
        return state, None
    return state, None if state['eligible'] else state['reason']


def dispatched(row):
    return (row.get('dispatch_at') is not None or row.get('sdk_entered_at') is not None
            or row.get('response_at') is not None
            or (row.get('dispatch_method') is None and row['state'] != 'NOT_DISPATCHED'))


def usage_gate(calendar, now, usage, observed_at, failed, started_at=None):
    """Qualify the account observation for this calendar, never a charge per request."""
    try:
        cycle = calendar.cycle(now)
    except ValueError:
        cycle = None
    if not cycle:
        return None, 'quota_cycle_unverified'
    if usage is not None and traffic(usage) is None:
        return cycle, 'usage_invalid'
    if failed or usage is None:
        return cycle, 'usage_failed'
    if type(observed_at) not in (int,float) or not 0 <= now.timestamp()-observed_at <= USAGE_MAX_AGE:
        return cycle, 'usage_stale'
    if started_at is not None and (type(started_at) not in (int,float) or not 0 < started_at <= observed_at):
        return cycle, 'usage_invalid'
    # Calendar.cycle returns the latest effective 08:00 boundary at or before now.
    try:
        boundary=aware(cycle).timestamp()
    except (ValueError,TypeError):
        return None,'quota_cycle_unverified'
    if (started_at if started_at is not None else observed_at)<boundary:
        return cycle,'usage_before_expected_quota_reset'
    return cycle,None


def cycle_budget(usage, requests, cycle, now=None):
    """Only live liabilities reduce capacity. Released estimates are never credits."""
    result = traffic(usage)
    if result is None:return None
    groups = {key:[] for key in ('inflight','unknown','observing','released')}
    overdue=0
    for r in requests:
        state=r['state']
        if state=='INFLIGHT':kind='inflight'
        elif state=='UNKNOWN':kind='unknown'
        elif not dispatched(r):continue
        elif r.get('budget_completed_at') is not None and state in ('VALIDATED','PARTIAL','FAILED') and r.get('response_at'):
            if r.get('budget_released'):
                if r['cycle']!=cycle:continue
                kind='released'
            elif now is not None and now-r['budget_completed_at']>OBSERVATION_LIMIT:
                # No valid follow-up sample. End the timed hold, but keep
                # dispatch closed until a valid observation is durably recorded.
                overdue+=1
                continue
            else:kind='observing'
        elif not r.get('dispatch_method') and r['cycle']!=cycle:
            continue  # legacy pre-fence publications, outside this cycle
        else:kind='unknown'
        groups[kind].append(r.get('reserved_bytes'))
    for kind,values in groups.items():
        result[kind+'_requests']=len(values)
        result[kind+'_bytes']=sum(values) if all(integer(n,1) for n in values) else None
    liabilities=groups['inflight']+groups['unknown']+groups['observing']
    held=sum(liabilities) if all(integer(n,1) for n in liabilities) else None
    result.update(unsettled_requests=len(liabilities),unsettled_estimate_bytes=held,
                  observation_overdue_requests=overdue,
                  dispatchable_bytes=None if held is None or overdue else max(0,result['available_bytes']-held),
                  settlement='post_completion_usage_policy',per_request_settlement_proven=False)
    return result


def counts(requests, now, cycle, session):
    attempted = [r for r in requests if dispatched(r)]
    window = [r for r in attempted if now.timestamp() - (r.get('dispatch_at') or r['at']) < 10]
    own = [r for r in attempted if r['cycle'] == cycle]
    market_counts = {}
    for method in MARKET_LIMITS:
        scoped = [r for r in attempted if r.get('dispatch_method') == method and r.get('market_day')]
        # Keep both the usage-cycle total and any night requests that share the
        # same official trading date with the day session after the 08:00 reset.
        market_counts[method] = max(sum(r['cycle'] == cycle for r in scoped),
                                    sum(bool(session and r['market_day'] == session['trading_date']) for r in scoped))
    local = [r for r in requests if r['cycle'] == cycle and r.get('dispatch_method')]
    return {'history_requests': len(own), 'quote_requests_10s': len(window),
            'local_preparations': len(local), 'not_dispatched': sum(r['state']=='NOT_DISPATCHED' for r in local),
            'sdk_entries_observed': sum(r.get('sdk_entered_at') is not None for r in local),
            'fences_without_entry_proof': sum(r.get('dispatch_at') is not None and r.get('sdk_entered_at') is None for r in local),
            'quote_limit_10s': RATE_LIMIT, 'market_requests': market_counts,
            'market_limits': MARKET_LIMITS}


def cost_samples(requests, product='TMF'):
    samples=[]
    for row in requests:
        if row.get('product','TMF')!=product or row['state']!='VALIDATED' or not row.get('usage_after'):
            continue
        before,after=(json.loads(row[key] or '{}') for key in ('usage_before','usage_after'))
        if not traffic(before) or not traffic(after) or before['limit_bytes']!=after['limit_bytes']:
            continue
        delta=after['bytes']-before['bytes']
        # Account changes can be delayed or include other applications. Reject
        # changes even smaller than the local compressed export or the existing
        # envelope estimate. Larger changes are only sizing proxies, never
        # payment receipts. The export is not the broker's wire representation.
        if delta >= max(RESPONSE_OVERHEAD, row.get('published_raw_zstd_bytes') or 0):
            samples.append((row.get('dispatch_method') or 'ticks',datetime.fromisoformat(row['day']),
                            json.loads(row.get('repair_plan') or '{}'),delta))
    return samples


def estimate(job, samples):
    repair = job.get('repair')
    method = job.get('method', 'ticks')
    night = repair and repair['query_type'] == 'AllDay'
    if night:
        # AllDay can also carry the official day session. Reserve for an
        # empirical whole response PLUS the independently known night volume.
        rows = repair['reference']['volume']
        baseline = RESPONSE_OVERHEAD + 192 * (rows + max(30, rows // 4))
    elif repair:
        # A nonzero-lot trade contributes at least one lot. Include both proved
        # overlap groups and an allowance for padded seconds. This is a model,
        # since the broker charges by its encoding and live density varies.
        rows = repair['missing_volume'] + len(repair['left_overlap']) + len(repair['right_overlap'])
        baseline = RESPONSE_OVERHEAD + 192 * (rows + max(30, rows // 4))
    elif method == 'kbars':
        baseline = RESPONSE_OVERHEAD + 256 * 1440  # one civil-date response, including any out-of-scope rows
    else:
        baseline = None
    measured, same_shape_older = [], []
    day=datetime.fromisoformat(job['day'])
    for previous_method,previous_day,old_plan,delta in samples:
        if method != previous_method:
            continue
        if night:
            if old_plan and old_plan.get('query_type') != 'AllDay':
                continue
        elif bool(old_plan) != bool(repair):
            continue
        if repair and not night:
            old_lots = old_plan.get('missing_volume')
            if integer(old_lots, 1) and old_plan.get('session') == repair['session']:
                measured.append((delta * max(rows, old_lots) + old_lots - 1) // old_lots)
        else:
            distance=abs((day-previous_day).days)
            (measured if distance<=120 else same_shape_older).append(delta)
    if not measured and not same_shape_older:
        return None if night else baseline
    empirical = 2 * max(measured) if measured else 4 * max(same_shape_older)
    return baseline + empirical if night else max(baseline or 0, empirical)


def mtx_progress(requests, dates, uncertain=()):
    """Counted from the request ledger, so nothing else has to agree with it. Six closed nights are asked
    under a civil date and some dates are unconfirmed. They are fetched, but not counted as trading days."""
    from .closed_nights import NIGHTS
    from .mtx_review import nights_held, problem, repaired, settled
    from .older_days import CLOSED
    held = nights_held(requests)
    days = [d for d in dates if d not in NIGHTS and d not in uncertain]
    asked = {r['day']: r for r in requests if r.get('product') == 'MTX' and r['state'] != 'NOT_DISPATCHED'}
    latest = [r['state'] for r in asked.values() if r.get('reason') != CLOSED][-MTX_FAILURE_STOP:]
    counted = [asked[d] for d in days if d in asked]
    done = [r for r in counted if r.get('publication_state') == 'COMMITTED' or repaired(r)]
    return {'product': 'MTX', 'review_problem': problem(), 'target_days': len(days), 'saved_days': len(done),
            'partial_days': sum(r.get('validation_status') == 'PARTIAL' and not settled(r, held) for r in done),
            'failed_days': sum(r['state'] in ('FAILED', 'UNKNOWN') and r.get('publication_state') != 'COMMITTED' and not repaired(r) for r in counted),
            'stopped': latest == ['FAILED'] * MTX_FAILURE_STOP,
            'queued_days': sum(d not in asked for d in dates),
            'first_day': min(days, default=None), 'last_day': max(days, default=None),
            'oldest_saved': min((r['day'] for r in done), default=None),
            'newest_saved': max((r['day'] for r in done), default=None)}


def dynamic_eligibility(calendar, cfg, now, requests, jobs, usage, free_bytes, context):
    from .older_days import progress as older_progress
    from .schedule import mtx_night_jobs, mtx_older_job, mtx_plan, plan
    from .state import history_work_key

    state, window_reason = market_scope(calendar, cfg, now)
    live = state['current_session']
    usage_at=context.get('usage_at')
    cycle,problem=usage_gate(calendar,now,usage,usage_at,context.get('usage_failed'),context.get('usage_started_at'))
    limits = counts(requests, now, cycle, live)
    budget = cycle_budget(usage, requests, cycle, now.timestamp())
    if budget:
        budget['usage_reason']=problem
        budget['observed_at']=(datetime.fromtimestamp(usage_at,timezone.utc).isoformat()
            if type(usage_at) in (int,float) and 0<usage_at<=now.timestamp() else None)
        if problem:budget['dispatchable_bytes']=None
    reasons = []
    for safe, reason in [
            (context.get('authorized'), 'history_not_authorized'),
            (not context.get('paused'), 'operator_or_safety_pause'),
            (context.get('storage_ready', True), 'history_storage_recovery_required'),
            (not context.get('review'), 'history_review_required'),
            (context.get('session_state') == 'CONNECTED', 'session_not_connected'),
            (context.get('writer_safe'), 'writer_unhealthy'),
            (context.get('queue_safe'), 'queue_not_drained_or_unsafe'),
            (context.get('resource_safe'), 'resource_supervision_unqualified'),
            (context.get('disk_free_bytes',free_bytes) >= max(cfg['minimum_free_bytes'], cfg['historical_minimum_free_bytes']), 'disk_reserve'),
            (window_reason is None, window_reason),
            (cycle, 'quota_cycle_unverified'),
            (not any(r['state'] == 'UNKNOWN' for r in requests), 'unknown_request'),
            (not context.get('inflight') and not any(r['state'] == 'INFLIGHT' for r in requests), 'historical_work_inflight'),
            (limits['quote_requests_10s'] < RATE_LIMIT, 'quote_rate_limit')]:
        if not safe:
            reasons.append(reason)
    last = max((r.get('dispatch_at') or r['at'] for r in requests if r['state'] != 'NOT_DISPATCHED'), default=0)
    if now.timestamp() - last < cfg['historical_minimum_request_interval']:
        reasons.append('minimum_request_interval')
    if problem and problem not in reasons:reasons.append(problem)
    if budget:
        if budget['unknown_requests']:reasons.append('history_unresolved_dispatch')
        if budget['observation_overdue_requests']:reasons.append('history_usage_observation_overdue')
        if budget['observing_requests']:reasons.append('history_usage_observation_pending')
    if budget and not budget['available_bytes']:
        reasons.append('remaining_traffic_reserve')
    if budget and budget['unsettled_estimate_bytes'] is None:
        reasons.append('history_reservation_unverified')
    valid_until = context.get('valid_until')
    if valid_until and now + timedelta(seconds=cfg['historical_query_timeout_seconds']) > aware(valid_until):
        reasons.append('authorization_horizon_or_expiry')

    blocked_work = {r['work_key'] for r in requests if r.get('work_key') and
                    (r['state']!='NOT_DISPATCHED' or not r.get('dispatch_method') or
                     r.get('dispatch_at') is not None or r.get('sdk_entered_at') is not None or r.get('response_at') is not None)}
    cooling = {r['work_key'] for r in requests if r.get('work_key') and (r.get('local_retry_at') or 0)>now.timestamp()}
    repairs = [r for r in context.get('repairs', ()) if r['query_type'] == 'RangeTime'
               or (cfg.get('night_native_repair') == 'closed_all_day_v1' and r['session'] == 'night'
                   and r['query_type'] == 'AllDay' and now > aware(r['end']))]
    planned = plan(calendar, jobs, cfg, now, repairs)['jobs']
    planned.extend(context.get('minute_jobs', ()))
    before_fence=len(planned)
    planned = [j for j in planned if history_work_key(j['day'],repair=j.get('repair'),minute=j.get('minute')) not in blocked_work]
    following = mtx_plan(calendar, cfg, now)
    mtx = mtx_progress(requests, [j['day'] for j in following], calendar.value.get('quarantined_dates', ())) if following else None
    nights = mtx_night_jobs(calendar, cfg, requests) if following else []
    following = [j for j in following + nights if history_work_key(j['day'],product='MTX') not in blocked_work]
    if mtx:
        mtx['queued_days'] = len(following)
        # One weekday at a time: its answer decides whether an older one is asked at all.
        mtx['older'] = older_progress(cfg, requests)
        if not following and mtx['older'] and mtx['older']['next_day']:following = [mtx_older_job(mtx['older']['next_day'])]
    planned.sort(key=lambda j:(j['priority'],-int(j['day'].replace('-',''))))
    recent = set(calendar.completed(now)[-RECENT_SESSIONS:])
    candidates = [j for j in planned if (not j.get('repair') or j['repair']['query_type'] == 'AllDay' or
                  now > aware(j['repair'].get('civil_date',j['day'])+'T'+j['repair']['time_end']+'+08:00')+timedelta(seconds=1))
                  and (not live or (j.get('repair') or j.get('minute')) and (j['day'] in recent or j['day'] == live['trading_date']))]
    past_work=sum((r.get('dispatch_at') is not None or r.get('dispatch_method') is None)
                  and not r.get('market_day') for r in requests if r['state']!='NOT_DISPATCHED')
    if not live and past_work % 8 == 7:
        candidates.sort(key=lambda j: (j['priority'] < 4, j['priority']))
    # MTX only fills time TMF leaves over: never while a session is open, never past waiting TMF work.
    turn = bool(not live and not planned and following and not mtx['stopped'])
    if turn:
        candidates = following
    # A proved gap in the open session can run as soon as its right-hand overlap is
    # captured. Never ask for the still-forming tail of the market.
    if context.get('coverage_startup_pending') and live and not candidates:
        reasons.append('coverage_startup_pending')
    ready = [j for j in candidates if history_work_key(j['day'],product=j['product'],repair=j.get('repair'),minute=j.get('minute')) not in cooling]
    cooling_count=len(candidates)-len(ready)
    if candidates and not ready:
        reasons.append('history_local_retry_wait')
    elif not candidates:
        reasons.append('mtx_repeated_failure' if following and mtx['stopped'] and not planned and not live else 'waiting_off_market' if (planned or following) and live else 'no_eligible_TMF_date')
    candidates = ready
    samples = cost_samples(requests, 'MTX' if turn else 'TMF') if candidates else []
    estimated = [(j, estimate(j, samples)) for j in candidates]
    if turn:
        estimated = [(j, cost or MTX_FIRST_ESTIMATE) for j, cost in estimated]
    allowed = [(j, cost) for j, cost in estimated if not live or
               limits['market_requests'][j.get('method','ticks')] < MARKET_LIMITS[j.get('method','ticks')]]
    if candidates and not allowed:
        reasons.append('market_history_rate_limit')
    if allowed and all(cost is None for _, cost in allowed):
        reasons.append('history_cost_unverified')
    usable=budget and budget['dispatchable_bytes']
    available=budget and budget['available_bytes']
    if turn and budget:
        available=max(0,available-TMF_HEADROOM)
        usable=None if usable is None else max(0,usable-TMF_HEADROOM)
    fits = [(j, cost) for j, cost in allowed if cost is not None and usable is not None and cost <= usable]
    if turn and not fits and usable is not None and all(cost > available for _, cost in allowed):
        reasons.append('mtx_waits_for_tmf_traffic')
    elif not fits and usable is not None and budget['available_bytes'] and any(cost is not None for _, cost in allowed):
        if any(cost is not None and cost <= available for _, cost in allowed):
            if budget['unsettled_estimate_bytes'] is not None:
                reasons.append('history_unsettled_estimates')
        else:
            reasons.append('history_cost_exceeds_available')
    selected, cost = next(iter(fits or allowed or estimated), (None, None))
    candidate = ({'product': selected['product'], 'contract': selected['requested_contract'], 'date': selected['day'],
                  'session': (selected.get('repair') or selected.get('minute') or {}).get('session', 'all_day'),
                  'method': selected.get('method', 'ticks'), 'kind': selected['priority_name']} if selected else None)
    incremental=dict(screen=context.get('gap_screen'),qualified_scopes=len(repairs),
                     minute_plans=len(context.get('minute_jobs',())),
                     after_defence=sum(bool(j.get('repair') or j.get('minute')) for j in ready),
                     blocked_keys=before_fence-len(planned),cooling=cooling_count,
                     reference_is_authority=False)
    return {'policy': DYNAMIC,'incremental':incremental, 'observed_at': now.isoformat(), 'market_status': state['market_status'],
            'calendar_reason': window_reason or 'ok', 'current_historical_eligibility': not reasons and bool(fits),
            'blocking_reasons': reasons, 'current_quota_cycle': cycle, 'next_expected_quota_reset': next_reset(calendar, now),
            'traffic': budget, 'query_counts': limits, 'next_estimated_cost_bytes': cost,
            'next_candidate': candidate, 'next_candidate_trading_date': candidate['date'] if candidate else None,
            'next_candidate_kind': candidate['kind'] if candidate else None, 'queued_jobs': len(planned), 'mtx_history': mtx,
            'resource_capacity_action': context.get('resource_capacity_action'),
            'next_eligible_historical_window': state['window'], 'check_interval_seconds': 5,
            'estimate_is_conditional': True, '_candidate': selected}
