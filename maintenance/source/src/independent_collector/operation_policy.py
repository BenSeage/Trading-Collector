"""Revocable purpose approval; each start retains its own identity and single login attempt."""
from pathlib import Path
import os
import re
from datetime import datetime,timezone,timedelta
from .common import load,digest,aware,file_sha,stamp,integer

SCHEMA='IMDC_LONG_TERM_POLICY_v1'
VARIABLE_CONFIG_FIELDS=frozenset(('run_id',))

def config_template(cfg):
    return {k:v for k,v in cfg.items() if k not in VARIABLE_CONFIG_FIELDS}

def is_long(cfg):return cfg.get('operation_mode','finite')=='long_term'

def policy(cfg,source_sha,*,require_approved=True):
    p=load(cfg['long_term_policy_path'],65536)
    if p.get('SchemaVersion')!=SCHEMA or not p.get('PolicyId') or not integer(p.get('PolicyVersion'),1):raise ValueError('long_term_policy_schema')
    if require_approved and (p.get('Approved') is not True or not p.get('ApprovalReference')):raise RuntimeError('long_term_policy_not_approved')
    if p.get('SourceSHA256')!=source_sha or p.get('ConfigTemplateSHA256')!=digest(config_template(cfg)):raise RuntimeError('long_term_policy_binding_changed')
    if p.get('UserInitiatedStarts') is not True or p.get('UnattendedRelogin') is not False:raise ValueError('user_initiated_single_attempt_only')
    if p.get('MaxSDKInstances')!=1 or p.get('MaxSessions')!=1 or p.get('SubscribeTrade') is not False:raise ValueError('quote_only_single_session_policy')
    dynamic=cfg.get('history_accounting')=='usage_dynamic_v2'
    if p.get('TradeMutations')!=0:raise ValueError('quote_only_policy_required')
    if cfg.get('historical_legacy_upgrade_enabled'):
        from .inventory import SCOPE_SHA,upgrade_scope
        if not dynamic or p['CalendarUpdate']['historical_only']['legacy_refresh']!=SCOPE_SHA:
            raise ValueError('legacy_upgrade_scope_not_bound')
        upgrade_scope()
    if dynamic:
        if (p.get('HistoryTrafficReservePercent')!=10 or p.get('HistoryMaxInflight')!=1 or p.get('HistoryRetry')!=0
                or p.get('MarketHistoryLimits')!={'ticks':10,'kbars':270,'combined_10s':50}):
            raise ValueError('dynamic_history_policy_binding')
    elif p.get('HistoryRequestsPerCycle')!=1 or p.get('HistoryReservationBytes')!=268435456 or p.get('HistoryDailyBytes')!=268435456 or p.get('TrafficSafetyReserveBytes')!=104857600:
        raise ValueError('approved_history_and_trade_limits_changed')
    if cfg.get('capture_gap_policy') and p.get('CaptureGapRepairPolicy')!=cfg['capture_gap_policy']:
        raise RuntimeError('capture_gap_policy_not_bound')
    if cfg.get('night_native_repair')!=p.get('NightNativeRepair'):
        raise RuntimeError('night_native_repair_not_bound')
    if cfg.get('live_resource_policy') and p.get('LiveResourcePolicy')!=cfg['live_resource_policy']:
        raise RuntimeError('live_resource_policy_not_bound')
    if p.get('DataRoots')!={k:cfg[k] for k in ('live_storage_root','metadata_root','historical_storage_root','archive_root')}:raise ValueError('policy_data_root_mismatch')
    expected={'historical_daily_request_budget':1,'historical_request_reservation_bytes':268435456,'historical_daily_bytes_budget':268435456,
              'historical_minimum_remaining_bytes':104857600,'historical_max_retries':0,'historical_max_inflight':1,'historical_minimum_request_interval':3}
    if dynamic:expected={k:expected[k] for k in ('historical_max_retries','historical_max_inflight','historical_minimum_request_interval')}
    if any(cfg.get(k)!=v for k,v in expected.items()) or p.get('Capacity')!=cfg.get('long_term_capacity'):raise ValueError('long_term_policy_config_limits_mismatch')
    if p.get('RetentionPolicySHA256')!=file_sha(cfg['retention_policy_path']):raise RuntimeError('retention_policy_changed_requires_new_operation_approval')
    if cfg.get('session_management')!='self_only_v1' or cfg.get('session_capacity_policy_enabled') or p.get('SessionManagement')!='self_only_v1' or p.get('UserManagesGlobalSessionCapacity') is not True:raise RuntimeError('self_session_policy_binding_required')
    if cfg.get('history_accounting') not in ('collector_only_v1','usage_dynamic_v2') or p.get('HistoryAccounting')!=cfg.get('history_accounting') or p.get('UserManagesGlobalHistoryBudget') is not True:
        raise RuntimeError('collector_only_history_policy_binding_required')
    for enabled,path,field in [('auto_start_enabled','auto_start_policy_path','AutoStartPolicySHA256')]:
        if cfg.get(enabled) and p.get(field)!=file_sha(cfg[path]):raise RuntimeError('standing_admission_policy_binding_changed')
    retained=load(cfg['retention_policy_path'],65536)
    if retained.get('AllowCClosedRelease') is True and (retained.get('Approved') is not True or p.get('CReleaseApproved') is not True):raise RuntimeError('separate_explicit_C_release_policy_approval_required')
    revocation=load(cfg['policy_revocations_path'],65536)
    if revocation.get('SchemaVersion')!='IMDC_POLICY_REVOCATIONS_v1' or type(revocation.get('revoked')) is not list:raise ValueError('policy_revocation_state_unavailable')
    if any(r.get('PolicyId')==p['PolicyId'] and r.get('PolicyVersion')==p['PolicyVersion'] for r in revocation['revoked']):raise RuntimeError('long_term_policy_revoked')
    event=Path(cfg['policy_revocations_path']).with_suffix('.events')/(digest({'PolicyId':p['PolicyId'],'PolicyVersion':p['PolicyVersion']})+'.json')
    if event.is_file():raise RuntimeError('long_term_policy_revoked')
    return p

def valid_runtime(permit,now):
    if permit.get('operation_mode')=='long_term':return True
    return aware(permit['valid_from'])<=now<=aware(permit['valid_until'])

def remaining_seconds(permit,now):
    return None if permit.get('operation_mode')=='long_term' else (aware(permit['valid_until'])-now).total_seconds()

def recovery_binding(source_sha, *, approved):
    return {'Approved':approved,'TaskName':'IMDC Collector Recovery','SourceSHA256':source_sha,
            'CooldownSeconds':60,'MaxPerHour':1,'MaxPerDay':3,'MaxSDKLoginsPerAttempt':1,
            'RetryLogin':False,'UserStopInhibits':True}


def verify_start(cfg,a,source_sha,now,*,verify_recovery_claim=True):
    p=policy(cfg,source_sha)
    if a.get('policy_sha256')!=file_sha(cfg['long_term_policy_path']) or a.get('policy_id')!=p['PolicyId'] or a.get('policy_version')!=p['PolicyVersion']:raise RuntimeError('start_policy_binding_changed')
    if a.get('operation_mode')!='long_term':raise RuntimeError('manual_start_receipt_required')
    if a.get('start_mode')=='windows_boot':
        from .boot_start import verify_boot_receipt
        verify_boot_receipt(cfg,a,source_sha)
    elif a.get('start_mode')=='windows_watchdog':
        from .boot_start import current_sid
        if (p.get('AutomaticRecovery')!=recovery_binding(source_sha,approved=True)
                or p.get('ManualBackgroundStart',{}).get('WindowsSID')!=current_sid()
                or p.get('ManualBackgroundStart',{}).get('ComputerName')!=os.environ.get('COMPUTERNAME')):
            raise RuntimeError('watchdog_policy_or_principal_unqualified')
        attempt_id=a.get('recovery_attempt_id')
        if not isinstance(attempt_id,str) or not re.fullmatch('[a-f0-9]{32}',attempt_id):
            raise RuntimeError('watchdog_attempt_identity_missing')
        if verify_recovery_claim:
            folder=Path(cfg['metadata_root'])/'collector_recovery'
            attempt=load(folder/'attempts'/(attempt_id+'.json'),8192)
            entry=load(folder/attempt_id/'ENTRY.json',8192)
            intent=load(folder/'intent.json',8192)
            if (attempt.get('attempt_id')!=attempt_id or attempt.get('new_run')!=cfg['run_id']
                    or attempt.get('source_sha256')!=source_sha or attempt.get('maximum_logins')!=1
                    or entry!={'run_id':cfg['run_id'],'pid':os.getpid(),'request_id':attempt_id}
                    or intent.get('enabled') is not True or (folder/'maintenance.json').exists()):
                raise RuntimeError('watchdog_durable_claim_or_operator_hold')
            if not timedelta()<=now-aware(attempt['at'])<=timedelta(minutes=5):
                raise RuntimeError('watchdog_claim_expired_or_in_future')
    elif a.get('user_initiated') is not True:raise RuntimeError('manual_start_receipt_required')
    if not aware(a['valid_from'])<=now<=aware(a['startup_valid_until']) or aware(a['startup_valid_until'])-aware(a['valid_from'])>timedelta(minutes=5):raise RuntimeError('per_start_admission_expired')
    if a.get('valid_until') is not None:raise ValueError('long_term_start_must_not_fake_finite_session')
    return p

def public_status(cfg,permit):
    if not is_long(cfg):return {'mode':'finite','state':'FINITE_SESSION','valid_until':permit.get('valid_until'),'user_initiated_restart':False}
    try:
        from .service import source_files
        if digest(source_files())!=permit['source_sha256']:raise RuntimeError('runtime_source_changed')
        if permit.get('policy_sha256') and permit['policy_sha256']!=file_sha(cfg['long_term_policy_path']):raise RuntimeError('runtime_policy_changed_requires_normal_stop')
        p=policy(cfg,permit['source_sha256'])
        return {'mode':'long_term','state':'APPROVED','PolicyId':p['PolicyId'],'PolicyVersion':p['PolicyVersion'],'policy_sha256':file_sha(cfg['long_term_policy_path']),
                'valid_until':None,'user_initiated_restart':True,'unattended_relogin':False,
                'limited_watchdog_approved':p.get('AutomaticRecovery')==recovery_binding(p['SourceSHA256'],approved=True),
                'revocation_checked_at':stamp(),'source_sha256':p['SourceSHA256']}
    except (ValueError,RuntimeError,OSError,KeyError) as error:
        try:p=load(cfg['long_term_policy_path'],65536)
        except Exception:p={}
        return {'mode':'long_term','state':'REQUIRES_OPERATOR','PolicyId':p.get('PolicyId'),'PolicyVersion':p.get('PolicyVersion'),
                'reason':str(error) if isinstance(error,(ValueError,RuntimeError)) else type(error).__name__,
                'observation_IO_error':isinstance(error,OSError),'valid_until':None}

def revoke(cfg,reason):
    from .common import atomic
    from .service import Singleton
    if not reason or len(reason)>256:raise ValueError('explicit_bounded_revocation_reason_required')
    p=load(cfg['long_term_policy_path'],65536);path=Path(cfg['policy_revocations_path'])
    with Singleton(path.with_suffix('.lock')):
        current=load(path,65536);event={'PolicyId':p['PolicyId'],'PolicyVersion':p['PolicyVersion'],'revoked_at':stamp(),'reason':reason,'user_initiated':True}
        folder=path.with_suffix('.events');folder.mkdir(parents=True,exist_ok=True);key=digest({'PolicyId':p['PolicyId'],'PolicyVersion':p['PolicyVersion']})
        if (folder/(key+'.json')).is_file():return load(folder/(key+'.json'))
        atomic(folder/(key+'.json'),event)
        current['revoked'].append(event);atomic(path,current)
    return event
