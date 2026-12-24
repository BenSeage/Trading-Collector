"""One approved Windows boot attempt; no SDK, detached child, retry, or browser."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
import functools,json,os,subprocess,uuid
from . import VERSION
from .common import load,file_sha,digest,atomic,aware,integer
from .session_capacity import boot_id as legacy_guid

@functools.lru_cache(maxsize=1)
def current_boot():
    """System event 12 gives an immutable start, independently matched to this OS boot.

    Right after a boot Windows can take far longer than usual to answer. A process never
    outlives its boot, so one success is kept. A failure is not."""
    query = r"""
$ErrorActionPreference='Stop'
# Use Windows PowerShell's own event/CIM modules, not a parent pwsh module path.
$env:PSModulePath=Join-Path $PSHOME 'Modules'
$event=Get-WinEvent -LogName System -FilterXPath "*[System[Provider[@Name='Microsoft-Windows-Kernel-General'] and EventID=12]]" -MaxEvents 1
$start=([xml]$event.ToXml()).Event.EventData.Data | Where-Object Name -eq 'StartTime'
$last=(Get-CimInstance -ClassName Win32_OperatingSystem -Property LastBootUpTime -OperationTimeoutSec 60).LastBootUpTime.ToUniversalTime()
[ordered]@{record_id=$event.RecordId; start_time=$start.InnerText; current_boot=$last.ToString('o')} | ConvertTo-Json -Compress
"""
    powershell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result=subprocess.run([str(powershell),'-NoProfile','-NonInteractive','-Command',query],
                              timeout=90,capture_output=True,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
        data=json.loads(result.stdout)
        record=data['record_id']
        started=aware(data['start_time']).astimezone(timezone.utc)
        current=aware(data['current_boot'])
    except (OSError,subprocess.SubprocessError,KeyError,TypeError,ValueError) as error:
        raise RuntimeError('windows_boot_evidence_unavailable_'+type(error).__name__) from error
    # Match at CIM's microsecond precision. No wall-clock/uptime estimate or fallback ID.
    if not integer(record,1) or started!=current:
        raise RuntimeError('windows_boot_evidence_mismatch')
    return f'k12-{record}-{started:%Y%m%dT%H%M%S%fZ}',started

def current_sid():
    # SID is a local principal identifier, never a broker/account identity.
    value=subprocess.run(['whoami','/user','/fo','csv','/nh'],capture_output=True,text=True,check=True,timeout=5).stdout
    import csv,io
    return next(csv.reader(io.StringIO(value)))[1]

def policy(cfg,source_sha,*,sid=None):
    if cfg.get('auto_start_enabled') is not True:raise RuntimeError('boot_start_not_enabled')
    p=load(cfg['auto_start_policy_path'],65536)
    if p.get('SchemaVersion')!='IMDC_BOOT_START_v1' or p.get('SourceSHA256')!=source_sha:raise RuntimeError('boot_policy_binding')
    if p.get('Approved') is not True or not p.get('ApprovalReference'):raise RuntimeError('boot_policy_not_approved')
    if p.get('WindowsSID')!=(sid or current_sid()) or p.get('ComputerName')!=os.environ.get('COMPUTERNAME'):raise RuntimeError('boot_principal_or_machine_changed')
    expected={'DelaySeconds':60,'MaxAttemptsPerWindowsBoot':1,'AutoRelogin':False,'OpenBrowser':False,'InteractiveInput':False,'TaskRestartCount':0,'LogonType':'PASSWORD','TaskTracksCollectorProcess':True}
    if any(p.get(k)!=v for k,v in expected.items()):raise RuntimeError('boot_policy_safety_contract')
    if p.get('SessionManagement')!='self_only_v1' or cfg.get('session_management')!='self_only_v1':raise RuntimeError('boot_self_session_policy_binding')
    return p

def verify_boot_receipt(cfg,a,source_sha):
    policy(cfg,source_sha)
    if a.get('user_initiated') is not False or a.get('auto_start_policy_sha256')!=file_sha(cfg['auto_start_policy_path']) or a.get('WindowsBootId')!=current_boot()[0]:raise RuntimeError('boot_receipt_binding')
    marker=Path(a['boot_attempt_path']).resolve();root=(Path(cfg['metadata_root'])/'boot_attempts').resolve()
    if marker!=root/(a['WindowsBootId']+'.json'):raise RuntimeError('boot_attempt_owned_path_required')
    m=load(marker,65536)
    if m.get('run_id')!=cfg['run_id'] or m.get('authorization_sha256')!=digest(a) or m.get('max_login_attempts')!=1:raise RuntimeError('boot_attempt_not_bound')


def prepare(op,*,observed=None):
    from .operation_policy import policy as purpose
    cfg=dict(op.template);source=op.registry['source_sha256'];p=purpose(cfg,source);policy(cfg,source)
    boot,started=current_boot()
    attempts=Path(cfg['metadata_root'])/'boot_attempts'
    marker=attempts/(boot+'.json')
    # Older releases keyed only on the GUID. Honour a claim from this same boot
    # across an upgrade, but never rewrite or remove an earlier boot's receipt.
    legacy=attempts/(legacy_guid()+'.json')
    if marker.exists() or (legacy.exists() and aware(load(legacy,65536)['created_at'])>=started):
        raise RuntimeError('boot_attempt_already_consumed_no_relogin')
    now=datetime.now(timezone.utc)
    run='IMDC_'+VERSION.rsplit('-',1)[-1].upper()+'_BOOT_'+now.strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8]
    folder=Path(cfg['metadata_root'])/'starts'/run;folder.mkdir(parents=True,exist_ok=False)
    cfg['run_id']=run
    a={'approved':True,'live_login_approved':True,'history_download_approved':True,'Collector_only':True,'trade_mutations':0,'operation_mode':'long_term',
       'user_initiated':False,'start_mode':'windows_boot','WindowsBootId':boot,'boot_attempt_path':str(marker),'auto_start_policy_sha256':file_sha(cfg['auto_start_policy_path']),
       'policy_id':p['PolicyId'],'policy_version':p['PolicyVersion'],'policy_sha256':file_sha(cfg['long_term_policy_path']),
       'max_instances':1,'max_logins':1,'session_management':'self_only_v1','person_sha256':p['PersonSHA256'],
       'source_sha256':source,'config_sha256':digest(cfg),'calendar_sha256':file_sha(cfg['official_calendar_path']),
       'historical_schedule_calendar_sha256':file_sha(cfg['historical_schedule_calendar_path']),'inventory_sha256':file_sha(cfg['existing_inventory_path']),
       'valid_from':now.isoformat(),'startup_valid_until':(now+timedelta(minutes=5)).isoformat(),'valid_until':None,'user_reference':p['ApprovalReference']+'; approved boot policy; one attempt'}
    atomic(folder/'CONFIG.APPROVED.json',cfg);atomic(folder/'AUTHORIZATION.APPROVED.json',a)
    # The same exclusive marker is validated inside authority(), before any SDK construction.
    marker.parent.mkdir(parents=True,exist_ok=True)
    from .common import canonical
    with marker.open('xb') as f:f.write(canonical({'run_id':run,'authorization_sha256':digest(a),'max_login_attempts':1,'created_at':now.isoformat()}));f.flush();os.fsync(f.fileno())
    op.config=cfg;op.config_path=folder/'CONFIG.APPROVED.json';op.auth_path=folder/'AUTHORIZATION.APPROVED.json'
    atomic(Path(cfg['metadata_root'])/'active_start.json',{'config':str(op.config_path),'authorization':str(op.auth_path),'run_id':run,'created_at':now.isoformat(),'start_mode':'windows_boot'})
    return folder
