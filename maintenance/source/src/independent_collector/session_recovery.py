"""Append-only invalidation of dead owners; never repairs Capture/history unknowns."""
from pathlib import Path
from datetime import datetime,timezone
from .common import canonical,digest,stamp,aware,load,file_sha

def process_identity(pid):
    import ctypes,os
    from ctypes import wintypes
    if os.name!='nt':raise RuntimeError('Windows_owner_identity_required')
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
    k.CloseHandle.argtypes=[wintypes.HANDLE];k.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
    k.GetProcessTimes.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
    handle=k.OpenProcess(0x1000|0x100000,False,pid)
    if not handle:
        if ctypes.get_last_error()==87:return {'pid':pid,'exists':False,'observed_at':stamp()}
        raise RuntimeError('owner_process_identity_unavailable')
    try:
        code=wintypes.DWORD()
        if not k.GetExitCodeProcess(handle,ctypes.byref(code)):raise RuntimeError('owner_exit_state_unavailable')
        if code.value!=259:return {'pid':pid,'exists':False,'observed_at':stamp()}
        a,b,c,d=(wintypes.FILETIME() for _ in range(4))
        if not k.GetProcessTimes(handle,*(ctypes.byref(v) for v in (a,b,c,d))):raise RuntimeError('owner_creation_unavailable')
        return {'pid':pid,'exists':True,'created_at':datetime.fromtimestamp(((a.dwHighDateTime<<32)+a.dwLowDateTime)/1e7-11644473600,timezone.utc).isoformat(),'observed_at':stamp()}
    finally:k.CloseHandle(handle)

def invalidation(lease,owner,observed,policy_sha,capacity_sha,now):
    if lease['state']=='CLOSED':raise ValueError('normal_closed_needs_no_invalidation')
    if owner.get('run_id')!=lease['id'] or owner.get('pid')!=observed.get('pid') or not owner.get('boot_id'):raise ValueError('lease_owner_identity_unbound')
    if not 0<=(now-aware(observed['observed_at'])).total_seconds()<=300:raise ValueError('invalidation_observation_stale')
    if observed.get('exists') is not False:
        if observed.get('exists') is not True or not observed.get('created_at'):raise ValueError('owner_existence_unknown')
        if aware(observed['created_at'])<=aware(owner['started_at']):raise RuntimeError('original_owner_may_still_be_alive')
        reason='original_owner_terminated_PID_reused'
    else:reason='original_owner_confirmed_terminated'
    value={'SchemaVersion':'IMDC_SESSION_INVALIDATION_v1','LeaseId':lease['id'],'OriginalLease':dict(lease),'OriginalLeaseSHA256':digest(dict(lease)),
           'OriginalOwner':owner,'ProcessObservation':observed,'Reason':reason,'PolicySHA256':policy_sha,'CapacityEvidenceSHA256':capacity_sha,
           'ReviewedAt':now.isoformat(),'SingletonHeld':True,'SessionInvalidationBasis':'user-approved automatic expiration after process termination/disconnection; no assumed TTL',
           'OriginalLeaseStateUnchanged':True,'LogoutInvented':False,'CaptureTailChanged':False,'HistoricalUnknownChanged':False}
    value['DecisionId']=digest(value);return value

def apply_dead_owner_decisions(state,cfg,permit,*,singleton_held,observe=process_identity):
    if not singleton_held:raise RuntimeError('invalidation_requires_original_singleton')
    from .operation_policy import policy
    p=policy(cfg,permit['source_sha256'])
    if p.get('AllowConfirmedDeadOwnerInvalidation') is not True:raise RuntimeError('session_invalidation_not_authorized')
    decisions=[]
    for lease in state.session_blockers():
        row=state.db.execute('SELECT record FROM session_owners WHERE run_id=?',(lease['id'],)).fetchone()
        if row:owner=__import__('json').loads(row[0])
        else:
            path=Path(cfg['metadata_root'])/'owner.json'
            owner=load(path) if path.is_file() else {}
        record=invalidation(lease,owner,observe(owner['pid']) if owner.get('pid') else {},permit['policy_sha256'],None,datetime.now(timezone.utc))
        state.append_session_invalidation(record);decisions.append(record)
    return decisions
