"""Task action stays this PID for the Collector lifetime; no detached process or restart."""
from pathlib import Path
import argparse,sys,os,runpy,json,traceback
from datetime import datetime,timezone
sys.dont_write_bytecode=True
HERE=Path(__file__).resolve().parent

def main():
    from collector_operations import Blocked,Operations,load,operation_lock,save_new,process_info
    p=argparse.ArgumentParser();p.add_argument('--registry',type=Path,default=HERE/'collector-current.json');p.add_argument('--check-only',action='store_true');args=p.parse_args()
    reg=load(args.registry);root=Path(reg['collector_root']);sys.path[:0]=[str(root/'src'),reg['workspace']]
    from independent_collector.boot_start import policy,prepare,current_boot
    from manual_background import session_id
    from independent_collector.common import atomic,stamp
    log=Path(reg['workspace'])/'tools/collector-operations/logs/boot-start';log.mkdir(parents=True,exist_ok=True)
    record=log/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+__import__('uuid').uuid4().hex[:8]+'.json')
    try:
        with operation_lock(Path(reg['workspace'])/'tools/collector-operations/operation.lock',wait=120):
            op=Operations(reg);policy(op.template,reg['source_sha256'])
            from independent_collector.operation_policy import policy as purpose_policy
            from independent_collector.common import file_sha,digest
            purpose_policy(op.template,reg['source_sha256'])
            manifest=load(root/'SOURCE_MANIFEST.json')
            if manifest['source_sha256']!=reg['source_sha256'] or digest(manifest['files'])!=reg['source_sha256'] or any(file_sha(p)!=sha for p,sha in manifest['files'].items()):raise RuntimeError('boot_source_manifest_changed')
            if args.check_only:
                boot,_=current_boot()
                atomic(record,{'at':stamp(),'state':'SKIPPED_ALREADY_RUNNING' if op.owner() else 'READY_NOT_STARTED',
                               'WindowsBootId':boot,'new_login_attempts':0})
                return 0
            session=session_id(os.getpid())
            if session!=0:raise RuntimeError('boot_requires_session_zero')
            if op.owner():atomic(record,{'at':stamp(),'state':'SKIPPED_ALREADY_RUNNING','new_login_attempts':0});return 0
            if op.launch_in_progress():atomic(record,{'at':stamp(),'state':'SKIPPED_START_IN_PROGRESS','new_login_attempts':0});return 0
            folder=prepare(op);op.preflight()
            save_new(folder/'START_REQUESTED.json',{'requested_at':stamp(),'run_id':op.config['run_id'],'max_launches':1,'launcher':'approved_windows_boot','pid':os.getpid()})
            identity=process_info(os.getpid());save_new(folder/'START_RECEIPT.json',{'pid':os.getpid(),'run_id':op.config['run_id'],'start_time':datetime.fromtimestamp(identity['created'],timezone.utc).isoformat(),'task_tracks_same_PID':True,'windows_session':session})
            atomic(record,{'at':stamp(),'state':'COLLECTOR_ENTRY','pid':os.getpid(),'run_id':op.config['run_id'],'folder':str(folder)})
        # Release the short operation lock so manual status/normal stop remain usable.
        sys.argv=[str(op.entry),'start','--config',str(op.config_path),'--authorization',str(op.auth_path)]
        runpy.run_path(str(op.entry),run_name='__main__')
        atomic(record.with_suffix('.exit.json'),{'at':stamp(),'state':'ENTRY_RETURNED_CHECK_CLOSE_RECEIPTS','pid':os.getpid()});return 0
    except SystemExit as e:
        code=e.code if type(e.code) is int else 0 if e.code is None else 2
        atomic(record.with_suffix('.exit.json'),{'at':stamp(),'state':'COLLECTOR_ENTRY_EXITED_CHECK_ORIGINAL_RECEIPTS','exit_code':code,'pid':os.getpid(),'automatic_retry':False});return code
    except Exception as e:
        # Do not export SDK exception text/locals; original Collector diagnostics handle redaction.
        atomic(record.with_suffix('.failure.json'),{'at':stamp(),'state':'BLOCKED_OR_EXITED','type':type(e).__name__,'reason':str(e)[:200] if type(e) is Blocked else str(e) if type(e) is RuntimeError and str(e).replace('_','').isalnum() else 'see_original_collector_diagnostics','automatic_retry':False})
        return 2
if __name__=='__main__':raise SystemExit(main())
