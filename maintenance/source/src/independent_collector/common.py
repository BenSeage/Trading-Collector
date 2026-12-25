from pathlib import Path
from datetime import datetime,timedelta,timezone
import json,hashlib,os,uuid,time,math
TPE=timezone(timedelta(hours=8));UTC=timezone.utc
def canonical(v):return json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def file_sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def load(p,limit=2097152):
    p=Path(p)
    if p.stat().st_size>limit:raise ValueError('metadata_size_limit')
    return json.loads(p.read_text(encoding='utf-8-sig'))
def atomic(p,v):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.part')
    with tmp.open('xb') as f:f.write(canonical(v));f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)
def stamp():return datetime.now(UTC).isoformat()
def aware(s):
    v=datetime.fromisoformat(s)
    if v.tzinfo is None:raise ValueError('timezone_required')
    return v
def integer(v,minimum=0):return type(v) is int and v>=minimum

class Calendar:
    """Explicit versioned sessions only; never infers an opening day or expiry."""
    def __init__(self,v):
        self.value=v;self.version=v['version'];self.sessions=[]
        for r in v['sessions']:
            q=dict(r);q['begin']=aware(r['start']);q['finish']=aware(r['end'])
            if q['begin']>=q['finish'] or r['kind'] not in ('day','night'):raise ValueError('calendar_session')
            self.sessions.append(q)
        if not self.sessions:raise ValueError('empty_calendar')
        self.sessions.sort(key=lambda r:r['begin']);self.first=self.sessions[0]['begin'];self.last=max(s['finish'] for s in self.sessions)
        self.dates=sorted({r['trading_date'] for r in self.sessions})
    def completed(self,now):
        # A date without an official day session is not presumed complete.
        return [d for d in self.dates if any(s['kind']=='day' for s in self.sessions if s['trading_date']==d) and max(s['finish'] for s in self.sessions if s['trading_date']==d)<=now]
    def resolve(self,at):
        if getattr(self,'uncertain_after',None) and at>=self.uncertain_after:return None
        return next((s for s in self.sessions if s['begin']<=at<=s['finish']),None)
    def public_session(self,at):
        s=self.resolve(at)
        return {k:v for k,v in s.items() if k not in ('begin','finish')} if s else None
    def cycle(self,now):
        if not self.first-timedelta(days=1)<=now<=self.last:raise ValueError('calendar_outside_coverage')
        boundaries=[datetime.fromisoformat(d).replace(hour=8,tzinfo=TPE) for d in self.dates if any(s['kind']=='day' and s['trading_date']==d for s in self.sessions)]
        known=[v for v in boundaries if v<=now]
        if not known:raise ValueError('quota_cycle_unverified')
        return max(known).isoformat()
    def history_window(self,now,cfg):
        if cfg.get('historical_window_mode')=='calendar_off_market':
            from .calendar_windows import window_status
            state=window_status(self,cfg,now);return state['eligible'],state['reason']
        if not self.first<=now<=self.last:return False,'calendar_outside_coverage'
        buffer=cfg['historical_pause_before_open']
        horizon=now+timedelta(seconds=cfg['historical_query_timeout_seconds'])
        if any(s['begin']-timedelta(seconds=buffer)<=horizon and now<=s['finish']+timedelta(seconds=buffer) for s in self.sessions):return False,'market_or_open_buffer'
        windows=cfg.get('historical_allowed_windows')
        if not windows:return False,'historical_windows_not_approved'
        allowed=any(aware(w['start'])<=now and now+timedelta(seconds=cfg['historical_query_timeout_seconds'])<=aware(w['end']) for w in windows)
        return allowed,'ok' if allowed else 'outside_approved_window'

def calendar_from_config(cfg):
    calendar=Calendar(load(cfg['official_calendar_path']))
    calendar.sha256=file_sha(cfg['official_calendar_path'])
    if cfg.get('historical_window_mode')=='calendar_off_market':
        proof=load(cfg['historical_schedule_calendar_path'])
        if proof.get('PrimaryCalendarSHA256')!=file_sha(cfg['official_calendar_path']):raise ValueError('schedule_calendar_binding_changed')
        calendar.historical_schedule=proof
        from .calendar_windows import coverage
        if not coverage(calendar):raise ValueError('verified_schedule_coverage_required')
    return calendar

# Products with an all-day history plan, and the continuous contract each is queried by.
HISTORY_CONTRACTS={'TMF':'TMFR1','MTX':'MXFR1'}

def history_product(contract):
    return 'MTX' if contract==HISTORY_CONTRACTS['MTX'] else 'TMF'

def validate_config(c):
    if c.get('night_native_repair') is not None:
        if (c['night_native_repair']!='closed_all_day_v1' or c.get('history_accounting')!='usage_dynamic_v2'
                or c.get('operation_mode')!='long_term' or c.get('capture_gap_policy')!='off_market_range_v1'):
            raise ValueError('night_history_requires_dynamic_capture_policy')
    if c.get('capture_gap_policy') not in (None,'off_market_range_v1'):
        raise ValueError('capture_gap_policy_unverified')
    operation=c.get('operation_mode','finite')
    if operation not in ('finite','long_term'):raise ValueError('operation_mode')
    if operation=='long_term':
        for k in ('long_term_policy_path','policy_revocations_path','calendar_manager_root','calendar_seed_bundle_path','calendar_seed_manifest_sha256','retention_policy_path'):
            if not c.get(k):raise ValueError('long_term_configuration_missing:'+k)
        if c.get('calendar_manager_enabled') is not True or c.get('archive_format')!='sqlite_zstd':raise ValueError('long_term_calendar_and_reversible_archive_required')
    required_history={'historical_daily_request_budget':1,'historical_daily_bytes_budget':256*1024**2,
                      'historical_request_reservation_bytes':256*1024**2,'historical_minimum_remaining_bytes':100*1024**2,
                      'historical_max_retries':0}
    if c.get('history_accounting')=='usage_dynamic_v2':
        if c.get('historical_max_retries')!=0 or c.get('historical_window_mode')!='calendar_off_market' or (set(required_history)-{'historical_max_retries'}) & c.keys():
            raise ValueError('dynamic_history_configuration')
    elif any(not integer(c.get(k)) or c[k]!=value for k,value in required_history.items()):
        raise ValueError('collector_own_history_limits_required')
    mode=c.get('historical_window_mode','fixed_windows')
    if mode not in ('fixed_windows','calendar_off_market'):raise ValueError('historical_window_mode')
    if mode=='calendar_off_market':
        if c.get('historical_pause_before_open')!=600 or c.get('historical_query_timeout_seconds')!=35:raise ValueError('approved_600s_buffer_35s_horizon_required')
        if c.get('historical_allowed_windows')!=[] or not c.get('historical_schedule_calendar_path'):raise ValueError('dynamic_mode_requires_coverage_not_fixed_windows')
    if type(c.get('historical_legacy_upgrade_enabled',False)) is not bool:raise ValueError('legacy_upgrade_boolean_required')
    if c['timezone']!='Asia/Taipei' or c['historical_priority_mode']!='strict' or c['historical_primary_product']!='TMF' or c['historical_contract_type']!='R1':raise ValueError('strict_TMF_configuration_required')
    products=['TMF','MTX'] if c['historical_mtx_enabled'] is True and c.get('history_accounting')=='usage_dynamic_v2' else ['TMF']
    if c['historical_products_enabled']!=products or c['historical_tx_enabled'] or c['historical_mtx_enabled'] not in (False,True) or c['historical_mtx_enabled'] and products==['TMF'] or c['allow_other_products_before_tmf_completion']:raise ValueError('other_products_require_separate_implementation_and_authorization')
    floor=c.get('historical_mtx_floor_date')
    if floor is not None:
        from .older_days import FIRST_FIXED_HOURS
        if c['historical_mtx_enabled'] is not True or type(floor) is not str or datetime.fromisoformat(floor).date().isoformat()!=floor or not FIRST_FIXED_HOURS<=floor<c['backfill_start_date']:raise ValueError('historical_mtx_floor_date')
    if sorted(c['live_products'])!=['MTX','TMF','TX'] or sorted(c['live_channels']) not in (['Tick'],['BidAsk','Tick']) or c['historical_max_inflight']!=1:raise ValueError('live_channels_and_single_history_required')
    if set(c['live_contracts'])!={'TMF','TX','MTX'}:raise ValueError('three_live_contracts_required')
    import re
    for product,prefix in [('TMF','TMF'),('TX','TXF'),('MTX','MXF')]:
        if not re.fullmatch(prefix+r'(R[12]|[A-L]\d)',c['live_contracts'][product]):raise ValueError('live_contract_product_mismatch')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',c['run_id']):raise ValueError('run_identity')
    if c['backfill_direction']!='backward' or c['fill_latest_completed_day_first'] is not True or c['fill_missing_days_first'] is not True:raise ValueError('priority_order_required')
    if c['live_enabled'] is not True or c['actual_contract_resolution'] is not True:raise ValueError('live_actual_contract_capture_required')
    for key in ('minimum_free_bytes','historical_minimum_free_bytes','live_max_database_bytes','live_queue_capacity'):
        if not integer(c.get(key),1):raise ValueError('invalid_config:'+key)
    if not integer(c['historical_max_retries']):raise ValueError('integer_retry_limit_required')
    for key,minimum in [('historical_minimum_request_interval',3),('historical_query_timeout_seconds',1),('historical_max_retries',0),('historical_retry_backoff',3),('historical_pause_before_open',0),('health_update_interval',1)]:
        if type(c[key]) not in (int,float) or not math.isfinite(c[key]) or c[key]<minimum:raise ValueError('invalid_config:'+key)
    roots=[Path(c[k]).resolve() for k in ('live_storage_root','historical_storage_root','metadata_root','archive_root')]
    for i,a in enumerate(roots):
        for b in roots[i+1:]:
            if a==b or a.is_relative_to(b) or b.is_relative_to(a):raise ValueError('independent_nonoverlapping_roots_required')
    # Existing live paths, product evidence, cache and trading directories cannot become writable roots.
    for r in roots:
        lower=str(r).replace('\\','/').lower()
        if any(p in lower for p in ('/shioaji_v2','/shioaji/','/single-engine-','/sinopac_cache','/trading_engine','/tmf-strategy-web')):raise ValueError('protected_writable_root')
    from .resource_supervision import settings
    settings(c)
    from .dashboard import options
    options(c)
    return c
