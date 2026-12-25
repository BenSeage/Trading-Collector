"""Closed, original-month nights. Runs inside the Collector's SDK-free gap reader."""
from datetime import timedelta
from pathlib import Path
import re

from .common import aware, digest, file_sha, load
from .night_proof import HISTORY_ONLY, LIVE, LIVE_ROWS

POLICY = 'closed_all_day_v1'


def identity(scope):
    return digest([POLICY, scope['day'], 'night', scope['contract'], scope['month']])


def validate_plan(plan, calendar):
    day, month, code = plan['day'], plan['month'], plan['contract']
    if (not re.fullmatch(r'[0-9]{4}(0[1-9]|1[012])', month)
            or code != 'TMF' + 'ABCDEFGHIJKL'[int(month[4:])-1] + month[3]
            or (plan['session'], plan['channel'], plan['product'], plan['requested_contract'],
                plan['query_type'], plan['reason'], plan['id']) !=
               ('night', 'Tick', 'TMF', code, 'AllDay', 'closed_night_native', identity(plan))):
        raise ValueError('night_scope_mismatch')
    matches = [s for s in calendar.sessions if s['trading_date']==day and s['kind']=='night']
    if (len(matches)!=1 or day in calendar.value.get('quarantined_dates', [])
            or not any(s['trading_date']==day and s['kind']=='day' for s in calendar.sessions)):
        raise ValueError('night_calendar_unknown')
    session, = matches
    end = session.get('end_by_contract_month', {}).get(month, session['end'])
    if (month in session.get('excluded_contract_months', []) or
            (session['start'], end) != (plan['start'], plan['end']) or
            getattr(calendar, 'uncertain_after', None) and aware(end)>=calendar.uncertain_after):
        raise ValueError('night_calendar_mismatch')
    proof = plan['reference']
    if proof.get('basis')==HISTORY_ONLY:
        if proof!=dict(basis=HISTORY_ONLY, volume=0, close_observed=False, spans=[]):
            raise ValueError('night_live_reference_incomplete')
        return
    if proof.get('basis') in (LIVE, LIVE_ROWS):
        if (proof['close_observed'] is not (proof['basis']==LIVE) or type(proof['volume']) is not int or proof['volume']<1
                or not 0<len(proof['spans'])<=32 or max(v['total'] for v in proof['spans'])!=proof['volume']):
            raise ValueError('night_live_reference_incomplete')
        return
    # Nights accepted before r072 keep the evidence they were accepted with.
    empty=proof.get('empty_minutes',[])
    slots=int((aware(end)-session['begin']).total_seconds()//60)
    if (any(not re.fullmatch('[0-9a-f]{64}', proof[k]) for k in ('digest','zip_sha256'))
            or type(proof['minutes']) is not int or proof['minutes']<1
            or not isinstance(empty,list) or any(type(m) is not int or not 0<=m<slots for m in empty)
            or empty!=sorted(set(empty)) or proof['minutes']+len(empty)!=slots
            or empty and (proof.get('basis')!='TAIFEX_OUTRIGHT_V1' or proof.get('minute_slots')!=slots)
            or type(proof['volume']) is not int or proof['volume']<proof['minutes']
            or not session['begin']<=aware(proof['last_trade'])<=aware(end)):
        raise ValueError('night_reference_incomplete')
    if empty:
        # A truncated sales file alone cannot authorize a sparse SDK request.
        from .session_quality import audit
        facts=audit()
        cert=facts['certificates'].get(day.replace('-','')+'|night|'+month)
        target=facts['days'].get(day,{}).get('night',{})
        if cert and (proof['zip_sha256'],empty)==(cert['proof'],cert['empty']):
            return
        if not target.get('repair') or any(plan[k]!=v for k,v in target['repair'].items()):
            raise ValueError('night_sparse_reference_needs_review')
        # A previously saved minute grid may corroborate an exchange archive,
        # but never authorizes a zero or supplies a tick on its own.
        path=Path(__file__).resolve().parents[2]/'policies/reference_minutes'/(day+'.json')
        if file_sha(path)!=target['minute_reference']:
            raise ValueError('night_reference_minutes_changed')
        grid=load(path)['rows']
        prices=[[index,*[int(r[k]) for k in ('open','high','low','close','volume')]]
                for index,r in enumerate(grid) if r['volume']>0]
        if (len(grid)!=slots or any(aware(r['start'])!=session['begin']+timedelta(minutes=index)
                                     for index,r in enumerate(grid))
                or [i for i,r in enumerate(grid) if r['volume']==0]!=empty
                or digest(prices)!=proof.get('observed_ohlcv')):
            raise ValueError('night_sparse_reference_conflict')


def closed_nights(cfg, calendar, now, rows, published, reviews):
    """One AllDay request per actual contract and official date, not per gap."""
    from .gap_coverage import published_source_valid
    if cfg.get('night_native_repair') != POLICY:
        return []
    seed = cfg.get('night_repair_seed', {}).get('scope')
    if seed and not any(r['scope']==seed for r in rows):
        # This known hole can fall outside the three-session capture index.
        rows.append(dict(scope=seed, priority=1, observed=[], coverage=[], gaps=[], repaired=[], sources=[],
                         warnings=['previous_native_gap'], interruptions=[], quality='unknown',
                         completeness='NOT_PROVEN', historical_book_reconstruction=False))
    # The short capture index cannot rediscover old R1 day-only responses.
    # Only the six pinned, committed requests can seed historical work.
    targets=cfg.get('_night_backlog',())
    for entry in targets:
        s=entry['scope']
        row=next((r for r in rows if r['scope']==s),None)
        if row is None:
            row=dict(scope=s,priority=4,observed=[],coverage=[],gaps=[],repaired=[],sources=[],
                     warnings=['missing_original_night'],interruptions=[],quality='unknown',
                     completeness='NOT_PROVEN',historical_book_reconstruction=False)
            rows.append(row)
        row.update(audited_night=True,source_request=entry['request'],night_request_id=identity(s),
                   source_bound=entry['bound'],wait_reason='night_live_totals_missing')
    candidates = []
    for row in rows:
        s = row['scope']
        ref = row.pop('live_night',None)
        unread = row.pop('live_unread',False)
        if (s['product'],s['session'],s['channel']) != ('TMF','night','Tick') or now<=aware(s['end']):
            continue
        key = identity(s)
        audited=row.get('audited_night')
        if audited and not row['source_bound']:
            row['wait_reason']='night_source_binding_changed'
            continue
        last = max((span['last_total'] for span in row['coverage']), default=0)
        if 'overlap_conflict' in row['warnings']:
            row['wait_reason']='night_capture_conflict'
            continue
        served = next((p for p in published if p['id']==key and p.get('coverage_verified')
                       and published_source_valid(cfg, p['source'])), None)
        if served:
            certain=served.get('total_verified',True)
            if last>(served['reference']['volume'] if certain else served['answer_volume']):
                row['wait_reason']='night_capture_conflict'
                continue
            row['repaired'].extend(dict(g, verified_source=served['source']) for g in row['gaps'])
            row.update(gaps=[], verified_night=served["source"],
                       wait_reason='verified_closed_night_history' if certain else 'night_history_total_unverified',
                       confirmed=served['reference'].get('empty_minutes',[]))
            continue
        if audited:
            if key in cfg.get('_night_fenced',()):
                row['wait_reason']='night_already_attempted'
                continue
            matches=[v for v in calendar.sessions if v['trading_date']==s['day'] and v['kind']=='night']
            if (len(matches)!=1 or any(matches[0][k]!=s[k] for k in ('start','end')) or
                    s['day'] in calendar.value.get('quarantined_dates',[])):
                row['wait_reason']='night_calendar_mismatch'
                continue
        try:
            if not ref:
                row['wait_reason']='night_live_totals_missing'
                continue
            if not ref['close_observed'] and unread:
                row['wait_reason']='night_live_source_unread'
                continue
            if now<aware(s['end'])+timedelta(minutes=20):
                row['wait_reason']='night_history_settling'
                continue
            plan = dict(s, id=key, reason='closed_night_native', requested_contract=s['contract'],
                        query_type='AllDay', reference=ref, priority=4 if audited else 1)
            validate_plan(plan, calendar)
        except (ValueError, KeyError) as exc:
            row['wait_reason']='night_plan_unverified'
            reviews.append(dict(scope=s, reason=str(exc)[:160]))
            continue
        # Trading Engine accepts only a whole-night response, so a night repaired by range still needs one.
        # The day after a holiday usually comes back without its night. Ask while the live totals are still at hand.
        from .joined_night import after_holiday
        if ref['close_observed'] and last==ref['volume'] and not row['gaps'] and not row['repaired'] and not row['warnings'] and s!=seed and not after_holiday(s['start'],s['day']):
            row['wait_reason']='no_detected_volume_gap'
            continue
        row['night_reference']=ref
        row['night_request_id']=key
        row['wait_reason']='waiting_history_eligibility'
        candidates.append(plan)
    return sorted(candidates, key=lambda p: p['id'] != identity(seed)) if seed else candidates

