"""Shared CLI/Web control file only. Never touches SDK or persistent review/quota."""
from pathlib import Path
import uuid
from .common import load,atomic,digest,stamp

def request_control(cfg,action,*,expected_boot=None,request_id=None,scheduled_shutdown=False):
    if action not in ('stop','history-pause','history-resume'):raise ValueError('control_action_forbidden')
    meta=Path(cfg['metadata_root']);health=load(meta/'health.json') if (meta/'health.json').exists() else load(meta/'owner.json')
    if health.get('config_sha256')!=digest(cfg) or health.get('run_id')!=cfg['run_id']:raise RuntimeError('owned_config_or_run_mismatch')
    if expected_boot is not None and health.get('boot_id')!=expected_boot:raise RuntimeError('owned_boot_mismatch')
    control=load(meta/'control.json') if (meta/'control.json').exists() else {}
    if control.get('boot_id')!=health['boot_id']:control={}
    if control.get('action')=='stop' and health.get('state')!='STOP_BLOCKED':
        if action!='stop':raise RuntimeError('stop_already_requested')
        return {'requested':'stop','boot_id':health['boot_id'],'revision':control.get('revision'),'already_requested':True,'stopped':False}
    control.update(boot_id=health['boot_id'],revision=request_id or uuid.uuid4().hex,requested_at=stamp(),action=action)
    if action=='stop':
        if scheduled_shutdown:
            # The daily Windows task ends this run, not the operator's recovery policy.
            control['scheduled_shutdown']=True
        else:
            atomic(meta/'collector_recovery'/'intent.json',{'enabled':False,'reason':'operator_stop','at':stamp()})
        control['stop_requested']=True
    else:control['history_paused']=action=='history-pause'
    atomic(meta/'control.json',control)
    return {'requested':action,'boot_id':health['boot_id'],'revision':control['revision'],'no_login_or_download_from_CLI':True,'stopped':False}
