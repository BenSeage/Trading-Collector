"""Strict TMF scheduling and Collector-owned history budget accounting."""
from datetime import timedelta,datetime,timezone
from .common import HISTORY_CONTRACTS,aware,integer
from .history_budget import DYNAMIC, dynamic_eligibility

def history_dates(calendar,cfg,now):
    """Completed official dates in the approved range, and the years no calendar qualifies."""
    begin=cfg['backfill_start_date']
    dates=[d for d in calendar.completed(now) if d>=begin and (cfg['backfill_end_date']=='latest_completed_trading_day' or d<=cfg['backfill_end_date'])]
    unqualified=set(cfg.get('historical_unqualified_years',[]))
    dates=[d for d in dates if int(d[:4]) not in unqualified]
    # The active bundle's preserved old prefix is unqualified. Use only the
    # reviewed TMF appendix, without changing live sessions or usage cycles.
    from .historical_calendar import archive, YEARS
    extension=archive(cfg.get('tmf_historical_calendar_sha256'))
    if extension is not None:
        dates=[d for d in dates if int(d[:4]) not in YEARS]
        if now>=extension.last:
            dates=[d for d in extension.dates if d>=begin and
                   (cfg['backfill_end_date']=='latest_completed_trading_day' or d<=cfg['backfill_end_date'])]+dates
            unqualified=unqualified-YEARS
    return dates,unqualified

def mtx_plan(calendar,cfg,now):
    """The same official dates as TMF, asked for MTX once each. Newest first. Whether a date was
    already asked is decided by its work key in the request ledger, not here."""
    if not cfg.get('historical_mtx_enabled') or not cfg.get('backfill_start_date'):return []
    from .closed_nights import NIGHTS, scope
    dates,unqualified=history_dates(calendar,cfg,now)
    for d in NIGHTS:
        if d<cfg['backfill_start_date'] or int(d[:4]) in unqualified or cfg['backfill_end_date']!='latest_completed_trading_day' and d>cfg['backfill_end_date']:continue
        try:night=scope(calendar,d)
        except ValueError:continue
        if now>aware(night['end']):dates.append(d)
    return [{'product':'MTX','requested_contract':HISTORY_CONTRACTS['MTX'],'day':d,'priority':9,
             'priority_name':'mtx_after_tmf','target_generation':'hist_v2'} for d in sorted(set(dates),reverse=True)]

def mtx_night_jobs(calendar,cfg,requests):
    """Holiday nights that an MTX trading day came back without. The supplier files them under the date they ended on."""
    from .closed_nights import holiday_night
    from .historical_calendar import archive, YEARS
    from .mtx_review import nights_held
    held=nights_held(requests);fixed=archive(cfg.get('tmf_historical_calendar_sha256'));jobs=[]
    lacking={r['day'] for r in requests if r.get('product')=='MTX' and r.get('publication_state')=='COMMITTED'
             and r['day']+'/day' in (r.get('session_rows') or '') and r['day'] not in held}
    if not lacking:return jobs
    for cal in (fixed,calendar):
        for s in cal.sessions if cal is not None else ():
            if s['kind']=='night' and s['trading_date'] in lacking and (cal is calendar)==(int(s['trading_date'][:4]) not in YEARS):
                civil=s['end'][:10];found=holiday_night(cfg,calendar,civil)
                if found and found[1]['day']==s['trading_date'] and s['trading_date'] not in cal.value.get('quarantined_dates',[]):
                    jobs.append({'product':'MTX','requested_contract':HISTORY_CONTRACTS['MTX'],'day':civil,'priority':9,
                                 'priority_name':'mtx_holiday_night','target_generation':'hist_v2'})
    return sorted(jobs,key=lambda j:j['day'],reverse=True)

def mtx_older_job(day):
    return {'product':'MTX','requested_contract':HISTORY_CONTRACTS['MTX'],'day':day,'priority':9,
            'priority_name':'mtx_before_calendar','target_generation':'hist_v2'}

def plan(calendar,jobs,cfg,now,repairs=()):
    import json
    begin=cfg.get('backfill_start_date')
    if not begin:return {'reason':'historical_start_not_approved','jobs':[],'target_count':None}
    dates,unqualified=history_dates(calendar,cfg,now)
    if not dates and unqualified:return {'reason':'historical_year_official_calendar_unqualified','jobs':[],'target_count':None,'blocked_years':sorted(unqualified)}
    if not dates:return {'reason':'no_completed_official_dates_in_known_calendar','jobs':[],'target_count':0}
    legacy={j['day']:j for j in jobs if j['product']=='TMF' and j.get('generation')=='legacy_v1'}
    current={j['day']:j for j in jobs if j['product']=='TMF' and j.get('generation')!='legacy_v1'}
    seen=[d for d,j in {**legacy,**current}.items() if j['acquired']]
    edge=min(seen) if seen else min(dates)
    def repair_eligible(r):
        if r['query_type']=='AllDay':
            if cfg.get('night_native_repair')!='closed_all_day_v1' or now<=aware(r['end']):return False
            from .night_plan import validate_plan
            try:validate_plan(r,calendar)
            except ValueError:return False  # a carried scope can predate a calendar revision
            return True
        session=next((s for s in calendar.sessions if (s['trading_date'],s['kind'],s['start'])==
                      (r['day'],r['session'],r['start'])),None)
        if not session or r['month'] in session.get('excluded_contract_months',[]):return False
        end=session.get('end_by_contract_month',{}).get(r['month'],session['end'])
        return end==r['end'] and (not getattr(calendar,'uncertain_after',None) or aware(end)<calendar.uncertain_after)
    ordered=[{'product':'TMF','day':r['day'],'requested_contract':r['requested_contract'],
              'priority':r['priority'],'priority_name':'recent_capture_gap','target_generation':'actual_month_range','repair':r}
             for r in repairs if r['day']>=begin and int(r['day'][:4]) not in cfg.get('historical_unqualified_years',[])
             and (cfg['backfill_end_date']=='latest_completed_trading_day' or r['day']<=cfg['backfill_end_date'])
             and not any(r['day']==d for d in calendar.value.get('quarantined_dates',[])) and repair_eligible(r)]
    for d in sorted(dates,reverse=True):
        j=current.get(d);l=legacy.get(d)
        # A committed hist_v2 (including PARTIAL) is never an upgrade target.
        if j and j['acquired']:continue
        if l and l['acquired']:
            if not cfg.get('historical_legacy_upgrade_enabled') or d in calendar.value.get('quarantined_dates',[]):continue
            if j and (j['status']!='PENDING' or j['attempts'] or j['manifest'] or j['next_retry']>now.timestamp()):continue
            from .inventory import legacy_evidence
            proof=legacy_evidence(json.loads(l['manifest']))
            if not proof:continue
            anomaly=proof['reason']=='order_review'
            ordered.append(dict(product='TMF',requested_contract='TMFR1',day=d,priority=7 if anomaly else 9,
                priority_name='confirmed_partial_or_time_gap' if anomaly else 'legacy_quote_upgrade',
                target_generation='hist_v2'))
            continue
        m=json.loads(j['manifest']) if j and j.get('manifest') else {}
        lm=json.loads(l['manifest']) if l and l.get('manifest') else {}
        if j and (m.get('FullEightFieldsAcquired') and j['status']=='VALIDATED'):continue
        if j and (j['status'] in ('DOWNLOADING','UNKNOWN','NOT_AVAILABLE','NOT_APPLICABLE') or j['next_retry']>now.timestamp() or j['attempts']>cfg['historical_max_retries'] or m.get('RequiresOperatorReview')):continue
        if d==dates[-1]:priority,name=1,'latest_completed_hist_v2'
        elif (j and j['status'] in ('PARTIAL','FAILED')) or lm.get('ConfirmedGap') or lm.get('TemporalAnomaly'):priority,name=3,'confirmed_partial_or_time_gap'
        elif d<edge:priority,name=4,'older_backfill'
        else:priority,name=2,'missing_trade_observation'
        ordered.append({'product':'TMF','requested_contract':'TMFR1','day':d,'priority':priority+4,'priority_name':name,'target_generation':'hist_v2'})
    from .closed_nights import NIGHTS, scope
    for d in NIGHTS:
        j=current.get(d)
        # One query per civil date. Any earlier answer or failure needs a person, not a repeat.
        if d<begin or int(d[:4]) in unqualified or cfg['backfill_end_date']!='latest_completed_trading_day' and d>cfg['backfill_end_date']:continue
        if j and (j['acquired'] or j['attempts'] or j['status']!='PENDING' or j['manifest'] or j['next_retry']>now.timestamp()):continue
        try:night=scope(calendar,d)
        except ValueError:continue  # never query a date this calendar does not confirm
        if now>aware(night['end']):
            ordered.append({'product':'TMF','requested_contract':'TMFR1','day':d,'priority':7,
                            'priority_name':'closed_night_civil_date','target_generation':'hist_v2'})
    if cfg.get('history_accounting')==DYNAMIC:
        active=calendar.public_session(now)
        recent=set(dates[-3:])
        for job in ordered:
            repair=job.get('repair')
            if repair:
                current=active and (repair['day'],repair['session'])==(active['trading_date'],active['kind'])
                job['priority']=0 if current else 1 if job['day'] in recent or repair['session']=='night' else 2
            else:
                job['priority']=2 if job['day'] in recent else 3 if job['priority_name'] in ('confirmed_partial_or_time_gap','closed_night_civil_date') else 4
    ordered.sort(key=lambda j:(j['priority'],-int(j['day'].replace('-','')),j.get('repair',{}).get('left',0)))
    return {'reason':'ok','jobs':ordered,'known_calendar_target_count':len(dates),'blocked_calendar_years':sorted(unqualified),
        'target_count':len(dates) if begin>=min(calendar.dates) and calendar.value.get('historical_denominator_qualified',True) and not any(int(begin[:4])<=y<=int(dates[-1][:4]) for y in unqualified) else None,
        'calendar_prefix_missing':begin<min(calendar.dates),'quarantined_dates':calendar.value.get('quarantined_dates',[]),
        'legacy_upgrade_enabled':cfg.get('historical_legacy_upgrade_enabled',False),'tx_enabled':False,'mtx_enabled':cfg.get('historical_mtx_enabled') is True}

def quota(state,calendar,cfg,now,usage,free_bytes,live_healthy=True,*,usage_at=None):
    if not live_healthy:return False,'live_capture_unhealthy'
    allowed,reason=calendar.history_window(now,cfg)
    if not allowed:return False,reason
    keys=('historical_daily_request_budget','historical_daily_bytes_budget','historical_minimum_remaining_bytes','historical_request_reservation_bytes','historical_minimum_free_bytes')
    if any(not integer(cfg.get(k),1) for k in keys):return False,'historical_budget_not_approved'
    if cfg['historical_daily_request_budget']>8:return False,'stricter_eight_request_limit'
    if free_bytes<max(cfg['minimum_free_bytes'],cfg['historical_minimum_free_bytes']):return False,'disk_reserve'
    try:cycle=calendar.cycle(now)
    except ValueError:return False,'quota_cycle_unverified'
    if not usage or any(not integer(usage.get(k)) for k in ('bytes','limit_bytes','remaining_bytes')):return False,'usage_unknown'
    if usage['bytes']+usage['remaining_bytes']>usage['limit_bytes']:return False,'usage_inconsistent'
    if type(usage_at) not in (int,float) or not 0<=now.timestamp()-usage_at<=90:return False,'usage_stale'
    try:
        if calendar.cycle(datetime.fromtimestamp(usage_at,timezone.utc))!=cycle:return False,'usage_before_expected_quota_reset'
    except ValueError:return False,'usage_cycle_unverified'
    requests=list(state.db.execute('SELECT * FROM requests'))
    if any(r['state'] in ('INFLIGHT','UNKNOWN') for r in requests):return False,'inflight_or_unknown_request'
    if requests and now.timestamp()-max(r['at'] for r in requests)<cfg['historical_minimum_request_interval']:return False,'minimum_interval'
    own=[r for r in requests if r['cycle']==cycle]
    if len(own)>=cfg['historical_daily_request_budget']:return False,'request_budget'
    if sum(r['reserved_bytes'] for r in own)+cfg['historical_request_reservation_bytes']>cfg['historical_daily_bytes_budget']:return False,'reserved_byte_budget'
    if usage['remaining_bytes']<cfg['historical_minimum_remaining_bytes']+cfg['historical_request_reservation_bytes']:return False,'remaining_traffic_reserve'
    return True,cycle

def eligibility(calendar,cfg,now,requests,jobs,usage,free_bytes,context):
    """One SDK-free execution/projection contract. Predictions are conditional, never promises."""
    if cfg.get('history_accounting')==DYNAMIC:
        return dynamic_eligibility(calendar,cfg,now,requests,jobs,usage,free_bytes,context)
    from .calendar_windows import window_status,next_window,next_reset
    state=window_status(calendar,cfg,now);reasons=[];wait_until=now;uncertain=False
    def block(reason,unpredictable=True):
        nonlocal uncertain
        if reason not in reasons:reasons.append(reason)
        uncertain=uncertain or unpredictable
    if not context.get('authorized'):block('history_not_authorized')
    if context.get('paused'):block('operator_or_safety_pause')
    if context.get('review'):block('history_review_required')
    if context.get('session_state')!='CONNECTED':block('session_not_connected')
    if not context.get('writer_safe'):block('writer_unhealthy')
    if not context.get('queue_safe'):block('queue_not_drained_or_unsafe')
    if not context.get('resource_safe'):block('resource_supervision_unqualified')
    if not state['eligible']:
        block(state['reason'],state['market_status']=='UNKNOWN')
    try:cycle=calendar.cycle(now)
    except ValueError:cycle=None;block('quota_cycle_unverified')
    own=[r for r in requests if r['cycle']==cycle] if cycle else []
    daily=cfg.get('historical_daily_request_budget');budget=cfg.get('historical_daily_bytes_budget');reserved=sum(r['reserved_bytes'] for r in own)
    remaining_requests=max(0,daily-len(own)) if integer(daily,1) and cycle else None
    remaining_budget=max(0,budget-reserved) if integer(budget,1) and cycle else None
    reset=next_reset(calendar,now)
    if remaining_requests is None or remaining_budget is None:block('historical_budget_unverified')
    elif remaining_requests==0 or remaining_budget<cfg['historical_request_reservation_bytes']:
        block('request_budget_exhausted' if remaining_requests==0 else 'reserved_byte_budget_exhausted',False)
        if reset:wait_until=max(wait_until,aware(reset))
        else:uncertain=True
    if any(r['state']=='UNKNOWN' for r in requests):block('unknown_request')
    if any(r['state']=='INFLIGHT' for r in requests) or context.get('inflight'):block('historical_work_inflight')
    if free_bytes<max(cfg['minimum_free_bytes'],cfg['historical_minimum_free_bytes']):block('disk_reserve')
    valid_usage=bool(usage and all(integer(usage.get(k)) for k in ('bytes','limit_bytes','remaining_bytes')) and usage['bytes']+usage['remaining_bytes']<=usage['limit_bytes'])
    usage_at=context.get('usage_at')
    if not valid_usage or context.get('usage_failed'):block('usage_unqualified')
    elif not usage_at or not 0<=now.timestamp()-usage_at<=90:block('usage_stale')
    else:
        try:
            if calendar.cycle(datetime.fromtimestamp(usage_at,timezone.utc))!=cycle:block('usage_before_expected_quota_reset')
        except ValueError:block('usage_cycle_unverified')
    if valid_usage and usage['remaining_bytes']<cfg['historical_request_reservation_bytes']+cfg['historical_minimum_remaining_bytes']:block('remaining_traffic_reserve')
    if requests:
        interval=datetime.fromtimestamp(max(r['at'] for r in requests),timezone.utc)+timedelta(seconds=cfg['historical_minimum_request_interval'])
        if now<interval:block('minimum_request_interval',False);wait_until=max(wait_until,interval)
    if context.get('coverage_startup_pending'):block('coverage_startup_pending')
    proposed=plan(calendar,jobs,cfg,now,context.get('repairs',()));candidate=proposed['jobs'][0] if proposed['jobs'] else None
    if not candidate:block('no_eligible_TMF_date')
    upcoming=next_window(calendar,cfg,now);estimated=None
    if not uncertain:
        future_window=next_window(calendar,cfg,wait_until)
        if future_window:estimated=future_window['start']
    valid_until=context.get('valid_until')
    if valid_until and estimated and aware(estimated)+timedelta(seconds=cfg['historical_query_timeout_seconds'])>aware(valid_until):estimated=None
    if valid_until and now+timedelta(seconds=cfg['historical_query_timeout_seconds'])>aware(valid_until):block('authorization_horizon_or_expiry')
    return {'observed_at':now.isoformat(),'market_status':state['market_status'],'current_historical_eligibility':not reasons,
            'blocking_reasons':reasons,'next_eligible_historical_window':upcoming,'next_expected_quota_reset':reset,
            'current_quota_cycle':cycle,'used_requests':len(own) if cycle else None,'request_limit':daily,
            'remaining_request_budget':remaining_requests,'remaining_traffic_budget_bytes':remaining_budget,
            'actual_remaining_bytes':usage.get('remaining_bytes') if valid_usage else None,'next_candidate_trading_date':candidate['day'] if candidate else None,
            'next_candidate_kind':candidate['priority_name'] if candidate else None,
            'earliest_estimated_request_time':estimated,'estimate_is_conditional':True,'estimate_conditions':'fresh same-cycle usage, quota, authority, Writer/Queue/resource and candidate rechecked before SDK submission',
            'calendar_reason':state['reason'],'check_interval_seconds':5}
