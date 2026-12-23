"""Explicit next-version installation only after a normal stop. Never starts SDK/Collector/tasks."""
from pathlib import Path
from datetime import datetime,timezone
import sys,argparse,shutil,socket,importlib.util,uuid
H=Path(__file__).resolve().parents[1];W=H.parents[1];sys.path[:0]=[str(H/'src'),str(W)]

def main():
    import review_migration
    from independent_collector.common import load,atomic,file_sha,digest,stamp
    from independent_collector.service import source_files,Singleton
    from independent_collector.operation_policy import config_template,policy,recovery_binding
    parser=argparse.ArgumentParser();parser.add_argument('--approve-source',required=True);parser.add_argument('--confirm-normal-stop',action='store_true');parser.add_argument('--capture-quarantine-review',type=Path);parser.add_argument('--enable-watchdog',action='store_true');parser.add_argument('--review-binding',required=True);args=parser.parse_args()
    if args.review_binding!=review_migration.BINDING:raise RuntimeError('exact_chart_review_binding_required')
    manifest=load(H/'SOURCE_MANIFEST.json');source=manifest['source_sha256']
    if not args.confirm_normal_stop or args.approve_source!=source or digest(source_files())!=source:raise RuntimeError('explicit_reviewed_source_and_normal_stop_confirmation_required')
    central=W/'tools/collector-operations';spec=importlib.util.spec_from_file_location('current_operations',H/'windows/collector_operations.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    with module.operation_lock(central/'operation.lock'):
        current=load(central/'collector-current.json');old=module.Operations(current)
        if old.owner():raise RuntimeError('current_collector_still_running_nothing_installed')
        meta=Path(old.config['metadata_root']);owner=load(meta/'owner.json');closed=load(meta/'closed.json')
        from installation_review import capture_gate
        capture_review=capture_gate(meta,owner,closed,args.capture_quarantine_review)
        if module.process_info(owner['pid']) is not None:raise RuntimeError('old_owner_not_exited')
        with Singleton(W/'.cache/independent-market-collector.lock'):pass
        tray=W/'tools/collector-tray'
        if file_sha(tray/'CollectorTray.exe')!=file_sha(H/'windows/tray/CollectorTray.exe') or load(
                tray/'tray.zh-TW.json')!=load(H/'dashboard/src/tray-background.zh-TW.json'):
            raise RuntimeError('frozen_tray_executable_mismatch')
        candidate_cfg=load(H/'operations/LONG_TERM_CONFIG.TEMPLATE.json')
        for checked_port in {old.config['dashboard_port'],candidate_cfg['dashboard_port']}:
            with socket.socket() as probe:probe.bind(('127.0.0.1',checked_port))
        folder=H/'artifacts'/('INSTALL_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8]);folder.mkdir()
        cfg=load(H/'operations/LONG_TERM_CONFIG.TEMPLATE.json');ref='Operator supplied exact-source deployment approval for '+source+'; Collector-only reviewed source and session qualifications'
        prior_cfg=load(current['config'])
        if (current['source_sha256'] != review_migration.BASE_SOURCE or
                any(Path(cfg[k]).resolve() != Path(prior_cfg[k]).resolve() for k in ('metadata_root','historical_storage_root'))):
            raise RuntimeError('r061_source_and_storage_required')
        if file_sha(cfg['retention_policy_path'])!=file_sha(prior_cfg['retention_policy_path']):
            raise RuntimeError('retention_policy_must_be_carried_unchanged')
        review_migration.backup(meta/'jobs.sqlite3',folder)
        keys=('auto_start_policy_path','retention_policy_path','long_term_policy_path')
        for k in keys:shutil.copyfile(cfg[k],folder/('BEFORE_'+Path(cfg[k]).name))
        boot=load(cfg['auto_start_policy_path']);boot.update(Approved=True,ApprovalReference=ref,ApprovedAt=stamp());atomic(cfg['auto_start_policy_path'],boot)
        # Carry the previously approved retention bytes, including original approval time.
        p=load(cfg['long_term_policy_path']);p.update(Approved=True,ApprovalReference=ref,ApprovedAt=stamp(),DeploymentApproved=True,ConfigTemplateSHA256=digest(config_template(cfg)),AutoStartPolicySHA256=file_sha(cfg['auto_start_policy_path']),RetentionPolicySHA256=file_sha(cfg['retention_policy_path']),AutomaticRecovery=recovery_binding(source,approved=args.enable_watchdog));atomic(cfg['long_term_policy_path'],p);policy(cfg,source)
        backup=folder/'central-before';backup.mkdir()
        for file in central.iterdir():
            if file.is_file() and file.name!='operation.lock':shutil.copyfile(file,backup/file.name)
        for file in (H/'windows').iterdir():
            if file.is_file() and file.suffix in ('.py','.bat','.url','.ps1'):shutil.copyfile(file,central/file.name)
        shutil.copyfile(tray/'tray.zh-TW.json',folder/'tray.zh-TW.before.json')
        shutil.copyfile(tray/'CollectorTray.exe',folder/'CollectorTray.before.exe')
        atomic(central/'collector-current.json',load(H/'windows/collector-current.json'))
        atomic(folder/'FILES_INSTALLED.json',{'at':stamp(),'source_sha256':source,'cache_verification_pending':True,'purpose':'r063_dashboard_cache_check'})
        review=review_migration.verify_offline(cfg,folder,source)
        atomic(folder/'INSTALLED.json',{'at':stamp(),'source_sha256':source,'new_login_attempts':0,'requests_or_quota_changed':False,'old_close_boot':closed['boot_id'],'task_definition_changed':False,'shared_quota_confirmation_renewed':False,'prior_capture_review':capture_review,'review_migration':review})
    print('已安裝繁體中文與背景啟動入口。請完成核准的工作排程登錄。')
    print('請使用 Enable Auto Start.bat 完成開機及手動任務綁定，再透過同一背景入口啟動一次。')

if __name__=='__main__':main()

