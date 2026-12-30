"""One user request, one background lease. The boot allowance belongs to the boot task."""
import argparse
import ctypes
from contextlib import redirect_stderr, redirect_stdout
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
import uuid

from collector_operations import (Blocked, HERE, Operations, ProcessAccessDenied, load, moment,
                                  operation_lock, process_info, safe_code, save_new)

TASK_NAME = 'IMDC Collector Start'
REQUEST_TTL = timedelta(seconds=45)
RUNNING_TIMEOUT = 65
sys.dont_write_bytecode = True


def utc():
    return datetime.now(timezone.utc)


def session_id(pid):
    value = wintypes.DWORD()
    query = ctypes.WinDLL('kernel32', use_last_error=True).ProcessIdToSessionId
    query.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    query.restype = wintypes.BOOL
    if not query(pid, ctypes.byref(value)):
        if ctypes.get_last_error() == 5:
            raise ProcessAccessDenied('Windows 拒絕直接讀取執行會期。')
        raise Blocked('無法核對 Windows 執行會期。')
    return value.value


def approved_policy(op):
    sys.path[:0] = [str(op.root / 'src'), op.registry['workspace']]
    from independent_collector.operation_policy import policy
    from independent_collector.boot_start import current_sid

    approved = policy(op.template, op.registry['source_sha256'])
    if approved.get('ManualBackgroundStart') != {
        'TaskName': TASK_NAME,
        'WindowsSID': current_sid(),
        'ComputerName': os.environ.get('COMPUTERNAME'),
    }:
        raise Blocked('手動背景啟動的帳戶或電腦綁定不符。')
    return approved


def request_folder(op, request_id):
    if not re.fullmatch(r'[a-f0-9]{32}', request_id):
        raise Blocked('手動背景請求識別碼無效。')
    return op.meta / 'manual_background' / request_id


def show_existing(op, owner):
    health = op.status()
    if (health.get('pid'), health.get('boot_id')) != (owner['pid'], owner['boot_id']):
        raise Blocked('程序與狀態的會期身分不一致，請核對既有收集器。')
    print('已找到現役收集器，顯示目前狀態。')
    op.show(health)


def invoke_scheduler(request_id):
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive',
                             '-ExecutionPolicy', 'RemoteSigned', '-File', str(HERE / 'auto_start.ps1'),
                             '-Action', 'request-background', '-RequestId', request_id],
                            stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8',
                            timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise Blocked('背景工作排程要求未確認。請檢查按需任務的安裝、帳戶與狀態。')


def wait_for_ready(registry, folder):
    deadline = time.monotonic() + RUNNING_TIMEOUT
    while time.monotonic() < deadline:
        result = folder / 'RESULT.json'
        if result.is_file():
            status = load(result, 8192)
            if status.get('state') == 'ALREADY_RUNNING':
                op = Operations(registry)
                owner = op.owner()
                if owner:
                    show_existing(op, owner)
                    return
            code = safe_code(status.get('code')) or 'ENTRY_EXITED'
            raise Blocked('本次背景啟動未確認成功（代碼：' + code + '）；收據位於 ' + str(folder))
        entry_file = folder / 'ENTRY.json'
        if entry_file.is_file():
            entry = load(entry_file, 8192)
            if entry.get('request_id') != folder.name:
                raise Blocked('背景工作並非本次要求。')
            op = Operations(registry)
            if entry['run_id'] == op.config['run_id']:
                owner = op.owner(request_id=folder.name)
                if owner and (owner['pid'], owner['run_id']) == (entry['pid'], entry['run_id']):
                    health = op.status()
                    if (health.get('pid'), health.get('run_id'), health.get('boot_id')) == (
                            owner['pid'], owner['run_id'], owner['boot_id']):
                        if (health.get('state') == 'RUNNING' and health.get('session_state') == 'CONNECTED'
                                and health.get('stale') is False):
                            print('已確認收集器在非互動式會期運行。')
                            op.show(health)
                            return
                        if health.get('state') in ('STOP_BLOCKED', 'STOPPING', 'STOPPED_CLEAN'):
                            raise Blocked('收集器進入停止流程，請核對本次收據。')
        time.sleep(.5)
    raise Blocked('期限內未確認背景收集器運行，請查看既有狀態與本次收據。')


def close_unused_request(folder):
    # The task and the caller compete for the same exclusive receipt.
    try:
        save_new(folder / 'CLAIMED.json', {'state': 'CLOSED_BEFORE_TASK_CLAIM',
                 'at': utc().isoformat(), 'max_launches': 0})
    except FileExistsError:
        return False
    return True


def request_start(registry, *, check_only=False):
    # Keep simultaneous BAT and Tray requests serialized while keeping normal Status/Stop available.
    with operation_lock(HERE / 'manual-request.lock'):
        with operation_lock(Path(registry['workspace']) / 'tools/collector-operations/operation.lock'):
            op = Operations(registry)
            owner = op.owner()
            if owner:
                show_existing(op, owner)
                return
            if op.launch_in_progress():
                raise Blocked('既有收集器仍在啟動中，請查看目前狀態。')
            approved_policy(op)
            if check_only:
                print('手動背景啟動的用途及帳戶政策核對通過，本次僅檢查。')
                return
            host_session = session_id(os.getpid())
            if host_session <= 0:
                raise Blocked('請由使用者桌面的手動啟動入口提出要求。')
            from recovery_watchdog import set_intent
            set_intent(op.meta,True,'operator_start')
            request_id = uuid.uuid4().hex
            folder = request_folder(op, request_id)
            folder.mkdir(parents=True, exist_ok=False)
            now = utc()
            save_new(folder / 'REQUEST.json', {'request_id': request_id, 'requested_at': now.isoformat(),
                     'source_sha256': registry['source_sha256'], 'host_session': host_session,
                     'requested_by_user': True})
        print('已提出背景啟動要求，正在等待收集器回報。')
        try:
            invoke_scheduler(request_id)
        except (Blocked, OSError, subprocess.TimeoutExpired):
            if close_unused_request(folder):
                raise
            print('排程回覆未確認，將依已取得的任務收據核對實際狀態。')
        try:
            wait_for_ready(registry, folder)
        except (Blocked, OSError):
            close_unused_request(folder)
            raise


def launch_background(op, request_id, folder, *, kind, entrypoint=runpy.run_path):
    """Bind this already-admitted Session 0 task to the one Collector process."""
    run_id=op.config['run_id']
    info=process_info(os.getpid())
    binding={'run_id':run_id,'pid':os.getpid(),'request_id':request_id}
    save_new(op.auth_path.parent/'START_REQUESTED.json',{**binding,'requested_at':utc().isoformat(),
             'max_launches':1,'launcher':kind})
    save_new(op.auth_path.parent/'START_RECEIPT.json',{**binding,'task_tracks_same_PID':True,
             'windows_session':0,'start_time':datetime.fromtimestamp(info['created'],timezone.utc).isoformat()})
    save_new(folder/'ENTRY.json',binding)
    op.publish_start_pointer()

    def execute():
        sys.argv=[str(op.entry),'start','--config',str(op.config_path),'--authorization',str(op.auth_path)]
        with (folder/'collector.stdout.log').open('x',encoding='utf-8') as stdout, \
                (folder/'collector.stderr.log').open('x',encoding='utf-8') as stderr:
            with redirect_stdout(stdout),redirect_stderr(stderr):
                entrypoint(str(op.entry),run_name='__main__')
        save_new(folder/'RESULT.json',{'state':'ENTRY_RETURNED','automatic_retry':False})
        return 0
    return execute


def run_task(registry, request_id, *, entrypoint=runpy.run_path):
    op = Operations(registry)
    folder = request_folder(op, request_id)
    claimed = False
    stage = 'request_admission'
    try:
        if session_id(os.getpid()) != 0:
            raise Blocked('手動背景工作只能在非互動式 Windows 會期執行。')
        with operation_lock(Path(registry['workspace']) / 'tools/collector-operations/operation.lock', wait=20):
            op = Operations(registry)
            submitted = load(folder / 'REQUEST.json', 8192)
            age = utc() - moment(submitted['requested_at'])
            if (submitted['request_id'] != request_id or submitted['source_sha256'] != registry['source_sha256']
                    or submitted['requested_by_user'] is not True or type(submitted['host_session']) is not int
                    or submitted['host_session'] <= 0 or not timedelta() <= age <= REQUEST_TTL):
                raise Blocked('已提交的背景啟動要求不符或已過期。')
            save_new(folder / 'CLAIMED.json', {'request_id': request_id, 'at': utc().isoformat(),
                      'pid': os.getpid(), 'max_launches': 1})
            claimed = True
            if op.owner():
                save_new(folder / 'RESULT.json', {'state': 'ALREADY_RUNNING', 'new_login_attempts': 0})
                return 0
            if op.launch_in_progress():
                raise Blocked('已有收集器啟動在途。')
            approved_policy(op)
            from recovery_watchdog import directory
            if load(directory(op.meta)/'intent.json',8192).get('enabled') is not True:
                raise Blocked('使用者已停止收集，本次背景啟動取消。')
            stage = 'collector_preflight'
            op.prepare_long_start(publish=False)
            op.preflight()
            launch=launch_background(op,request_id,folder,kind='approved_manual_background',entrypoint=entrypoint)
        stage = 'collector_entry'
        return launch()
    except SystemExit as error:
        result = error.code if type(error.code) is int else 0 if error.code is None else 2
        save_new(folder / 'RESULT.json', {'state': 'ENTRY_EXITED', 'exit_code': result, 'automatic_retry': False})
        return result
    except Exception as error:
        if claimed:
            # Core stores SDK failure details in its original diagnostic journal.
            code = safe_code(str(error)) if type(error) is RuntimeError else None
            save_new(folder / 'RESULT.json', {'state': 'BLOCKED_OR_EXITED', 'stage': stage,
                     'code': code or type(error).__name__, 'automatic_retry': False})
        return 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--registry', required=True, type=Path)
    parser.add_argument('--request-id', required=True)
    options = parser.parse_args()
    try:
        return run_task(load(options.registry), options.request_id)
    except (Blocked, OSError, ValueError, KeyError):
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
