"""Capacity reservations are not observations. Only corroborated current owners permit variation."""
from pathlib import Path
from datetime import datetime,timezone
import os,json,ctypes
from .common import load,aware,digest,file_sha,stamp,integer
from .session_recovery import process_identity

def utc_now():
    return datetime.now(timezone.utc)

def capacity_validation_time(evidence,*,now=None):
    """Sample UTC at validation, after observation. Explicit now is for deterministic offline cases."""
    checked=utc_now() if now is None else now
    if not isinstance(checked,datetime) or checked.tzinfo is None or checked.utcoffset() is None:raise ValueError('capacity_validation_clock_requires_timezone')
    checked=checked.astimezone(timezone.utc)
    age=(checked-aware(evidence['observed_at'])).total_seconds()
    if not 0<=age<=90:raise ValueError('shared_policy_capacity_evidence_stale')
    return checked

def boot_id():
    if os.name!='nt':raise RuntimeError('Windows_boot_identity_required')
    # SYSTEM_BOOT_ENVIRONMENT_INFORMATION begins with the kernel's per-boot GUID.
    raw=ctypes.create_string_buffer(32);n=ctypes.c_ulong();fn=ctypes.WinDLL('ntdll').NtQuerySystemInformation
    fn.argtypes=[ctypes.c_ulong,ctypes.c_void_p,ctypes.c_ulong,ctypes.POINTER(ctypes.c_ulong)];fn.restype=ctypes.c_long
    if fn(90,raw,len(raw),ctypes.byref(n))<0 or not any(raw.raw[:16]):raise RuntimeError('Windows_boot_identity_unavailable')
    return str(__import__('uuid').UUID(bytes_le=raw.raw[:16]))

def capacity_policy(cfg,source_sha,*,approved=True):
    p=load(cfg['session_capacity_policy_path'],65536)
    if p.get('SchemaVersion')!='IMDC_SESSION_CAPACITY_v1' or p.get('SourceSHA256')!=source_sha:raise ValueError('capacity_policy_binding')
    if approved and (p.get('Approved') is not True or not p.get('ApprovalReference')):raise RuntimeError('capacity_policy_not_approved')
    slots=p.get('ReservedSlots',{})
    if slots!={'collector':1,'engine_production':1,'engine_simulation':1,'other_legal_apps':2} or p.get('MaxConnections')!=5:raise ValueError('five_session_allocation_requires_explicit_policy_revision')
    if p.get('UnknownOwnersAllowed') is not False or p.get('UsageCountIdentifiesOwners') is not False:raise ValueError('cannot_infer_owner_from_count')
    if p.get('AllOwnersMustUseRegisteredEvidence') is not True or p.get('UnregisteredOtherDevicesAllowed') is not False:raise ValueError('trusted_closed_owner_inventory_required')
    if p.get('CoordinationPolicyPath') and file_sha(p['CoordinationPolicyPath'])!=p.get('CoordinationPolicySHA256'):raise RuntimeError('coordination_policy_changed')
    return p

def observe(cfg,source_sha,*,now=None,inspect=process_identity,boot=None,purpose='admission'):
    p=capacity_policy(cfg,source_sha);now=now or datetime.now(timezone.utc);currentboot=boot or boot_id();owners=[];by_role={};count=0
    if p.get('CoordinationPolicyPath'):
        from .session_coordination import Coordination
        c=Coordination(p['CoordinationPolicyPath'],expected_sha=p['CoordinationPolicySHA256']);view=c.observe('collector',purpose=purpose)
        return {'SchemaVersion':'IMDC_CAPACITY_OBSERVATION_v1','observed_at':datetime.now(timezone.utc).isoformat(),'WindowsBootId':currentboot,'policy_sha256':file_sha(cfg['session_capacity_policy_path']),
                'registered_active_owners':[{**v,'sessions':v['actual_sessions']} for v in view['owners']],
                'other_sessions':min(view['allowed_connections'])-1,'other_sessions_upper_bound':max(view['allowed_connections'])-1,
                'expected_connections_after_login':view['nominal_connections'],'allowed_connection_counts':view['allowed_connections'],
                'reserved_slots':p['ReservedSlots'],'reserved_slots_are_not_observed_sessions':True,'all_known_owners_reviewed':True,'unknown_session_boundaries':len(view.get('unresolved_reasons',[])),
                'owner_set_sha256':digest(view['owners']),'actual_broker_connections':None,'source':'registered SDK-free owner evidence; bounded single-owner transition; NOT measured broker usage','coordination':view}
    for source in p.get('RegisteredOwnerSources',[]):
        role=source['role']
        if role not in ('engine_production','engine_simulation','other_legal_apps'):raise ValueError('unallocated_owner_role')
        if not integer(source['sessions'],1):raise ValueError('owner_role_allocation_exceeded')
        by_role[role]=by_role.get(role,0)+source['sessions']
        if by_role[role]>p['ReservedSlots'][role]:raise ValueError('owner_role_allocation_exceeded')
        if source.get('host')!='local':raise RuntimeError('remote_owner_requires_separately_approved_trusted_evidence_adapter')
        path=Path(source['health_path'])
        if not path.is_file():
            if source.get('AbsentMeansNotStarted') is True:continue
            raise RuntimeError('registered_owner_health_unavailable')
        record=load(path,65536)
        if record.get('source_sha256')!=source['source_sha256']:raise RuntimeError('registered_owner_source_changed')
        identity=inspect(record['pid'])
        if identity.get('exists') is False:continue # Process termination policy, not a fictional logout receipt.
        if identity.get('exists') is not True or not identity.get('created_at') or aware(identity['created_at'])>aware(record['started_at']):raise RuntimeError('registered_owner_PID_identity_unknown')
        if not 0<=(now-aware(record['observed_at'])).total_seconds()<=p.get('OwnerHealthMaximumAgeSeconds',90):raise RuntimeError('registered_owner_health_stale')
        field=source.get('session_state_field','session_state');state=record.get(field)
        if state in ('OFFLINE','CLOSED'):continue
        if state!='CONNECTED':raise RuntimeError('registered_owner_session_boundary_unknown')
        count+=source['sessions'];owners.append({'role':role,'sessions':source['sessions'],'pid':record['pid'],'run_id':record['run_id'],'boot_id':record['boot_id'],'health_sha256':file_sha(path),'created_at':identity['created_at']})
    if count+1>p['MaxConnections']:raise RuntimeError('capacity_allocation_exceeded')
    return {'SchemaVersion':'IMDC_CAPACITY_OBSERVATION_v1','observed_at':now.isoformat(),'WindowsBootId':currentboot,'policy_sha256':file_sha(cfg['session_capacity_policy_path']),
            'registered_active_owners':owners,'other_sessions':count,'expected_connections_after_login':count+1,
            'reserved_slots':p['ReservedSlots'],'reserved_slots_are_not_observed_sessions':True,'all_known_owners_reviewed':True,
            'unknown_session_boundaries':0,'source':'approved closed owner inventory plus fresh local PID/source/session evidence; not broker usage',
            'owner_set_sha256':digest([{'role':v['role'],'run_id':v['run_id'],'boot_id':v['boot_id'],'sessions':v['sessions']} for v in owners]),'actual_broker_connections':None}

def validate_usage(cfg,source_sha,actual,initial_expected,phase,*,observe_current=observe):
    p=capacity_policy(cfg,source_sha);evidence=observe_current(cfg,source_sha,purpose='admission' if phase=='startup' else 'continuation')
    expected=evidence['expected_connections_after_login']
    allowed=evidence.get('allowed_connection_counts',[expected])
    if type(actual.get('connections')) is not int:raise RuntimeError('actual_usage_not_authorized')
    if phase=='startup' and (expected!=initial_expected or actual['connections']!=initial_expected):raise RuntimeError('actual_usage_not_authorized')
    if actual['connections'] not in allowed or not 1<=actual['connections']<=p['MaxConnections']:raise RuntimeError('actual_usage_not_authorized')
    return actual['connections'],evidence
