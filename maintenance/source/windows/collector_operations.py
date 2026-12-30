"""User-operated shortcuts only. No SDK, credential export, service, or auto-relogin."""
from pathlib import Path
from datetime import datetime, timezone, timedelta
from contextlib import closing, contextmanager
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


class OperationParser(argparse.ArgumentParser):
    def format_usage(self):
        return super().format_usage().replace('usage: ', '用法：', 1)

    def format_help(self):
        return super().format_help().replace('usage: ', '用法：', 1)

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, '操作參數無效。請使用 --help 查看選項。\n')


class Blocked(RuntimeError):
    pass


class ProcessAccessDenied(Blocked):
    """Only Windows access denial permits the scheduled-task identity check."""


@contextmanager
def startup_ledger(path, stage, timeout):
    """Read one lease snapshot. A missing ledger is not an empty ledger."""
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=timeout)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            yield db
    except sqlite3.Error as error:
        # Boot and manual task receipts accept a bounded code, never SQL, paths, or values.
        name = getattr(error, 'sqlite_errorname', type(error).__name__)
        number = getattr(error, 'sqlite_errorcode', 'unavailable')
        raise RuntimeError(f'{stage}_{name}_{number}') from None


def load(path, limit=2097152):
    path = Path(path)
    if path.stat().st_size > limit:
        raise Blocked('中繼資料超過安全讀取上限。')
    return json.loads(path.read_text(encoding='utf-8-sig'))


def safe_code(value):
    candidate = str(value).partition(':')[0].strip()
    return candidate if re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,79}', candidate) else None


def display_text(words, section, value):
    if value is None or value == '':
        return '尚未取得'
    key = str(value)
    if key.startswith('safe_stop:') and section == 'reasons':
        return '安全停止 · ' + display_text(words, section, key.partition(':')[2].strip())
    states = words.get('states', {})
    reasons = words.get('reasons', {})
    code = safe_code(key)
    if section == 'states':
        translated = states.get(key.upper()) or reasons.get(key)
        fallback = '狀態未知'
    else:
        translated = reasons.get(key) or reasons.get(code) or states.get(key.upper())
        fallback = '原因未知'
    return translated or (f'{fallback}（代碼：{code}）' if code else fallback)


def confirmation(value):
    return '已確認' if value is True else '未確認' if value is False else '尚未取得'


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def moment(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise Blocked('時間必須包含時區。')
    return result


def save_new(path, value):
    """Exclusive durable attempt marker: failure never silently permits another login."""
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def operation_lock(path=None, *, wait=0):
    """Recovery takes this lock for a moment every minute, so a task that runs once has to wait for it."""
    import msvcrt
    with (Path(path) if path else HERE / 'operation.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        deadline = time.monotonic() + wait
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Blocked('另一個收集器操作正在處理中；請勿連續重複啟動。') from None
            time.sleep(.25)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def process_info(pid):
    """Read process identity and creation time; PID alone is never ownership proof."""
    if os.name != 'nt':
        raise Blocked('這組操作入口只供 Windows 使用。')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:
            return None
        if error == 5:
            raise ProcessAccessDenied('Windows 拒絕直接讀取程序身分。')
        raise Blocked('無法核對 擁有連線的程序識別碼，保守阻擋啟動／停止；請檢查程序存取權限。')
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise Blocked('無法讀取程序狀態。')
        if code.value != 259:
            return None
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(x) for x in (created, exited, system, user))):
            raise Blocked('無法核對程序啟動時間。')
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            raise Blocked('無法核對程序執行檔。')
        birth = ((created.dwHighDateTime << 32) + created.dwLowDateTime) / 10000000 - 11644473600
        return {'pid': pid, 'executable': buffer.value, 'created': birth}
    finally:
        kernel.CloseHandle(handle)


def scheduled_process(pid, task):
    # An interactive token may lack PROCESS_QUERY_LIMITED_INFORMATION across
    # sessions. Read the running instance, not just its registered definition.
    if type(pid) is not int or pid <= 0 or task not in ('Start', 'Boot', 'Recovery'):
        raise Blocked('背景程序或任務識別碼不符。')
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$task = $scheduler.GetFolder('\').GetTask('IMDC Collector __TASK__')
$running = @($task.GetInstances(0))
if ($running.Count -ne 1 -or $running[0].State -ne 4 -or $task.Definition.Actions.Count -ne 1) { exit 2 }
$action = $task.Definition.Actions.Item(1)
if ($action.Type -ne 0) { exit 2 }
$p = Get-CimInstance Win32_Process -Filter 'ProcessId=__PID__' -OperationTimeoutSec 3
@{pid=$p.ProcessId; session=$p.SessionId; name=$p.Name; image=$p.ExecutablePath;
  started=$p.CreationDate.ToUniversalTime().ToString('o'); engine=$running[0].EnginePID;
  current=$running[0].CurrentAction; path=$action.Path; arguments=$action.Arguments} | ConvertTo-Json -Compress
""".replace('__TASK__', task).replace('__PID__', str(pid))
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
                                timeout=8, capture_output=True, encoding='utf-8', check=True,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise Blocked('無法核對 Windows 背景工作，啟動結果未確認，請勿重送。') from error


class Operations:
    def __init__(self, registry):
        self.registry = registry
        self.root = Path(registry['collector_root']).resolve()
        self.python = Path(registry['python_executable']).resolve()
        self.entry = self.root / 'collector.py'
        self.config_path = Path(registry['config']).resolve()
        self.auth_path = Path(registry['authorization']).resolve()
        self.config = load(self.config_path)
        self.template = dict(self.config)
        if self.template.get('operation_mode') == 'long_term':
            pointer = Path(self.template['metadata_root']) / 'active_start.json'
            if pointer.is_file():
                active = load(pointer)
                allowed = (Path(self.template['metadata_root']) / 'starts').resolve()
                if not Path(active['config']).resolve().is_relative_to(allowed) or not Path(active['authorization']).resolve().is_relative_to(allowed):
                    raise Blocked('目前啟動指標 超出正式啟動收據根。')
                self.config_path = Path(active['config']); self.auth_path = Path(active['authorization'])
                self.config = load(self.config_path)
        # The previous run's config is immutable identity evidence, not a current root.
        self.meta = Path(self.template['metadata_root'])
        if self.config.get('dashboard_host') != '127.0.0.1' or type(self.config.get('dashboard_port')) is not int or not 1024<=self.config['dashboard_port']<=65535 or self.config.get('dashboard_enabled') is not True:
            raise Blocked('目前設定不符已核准的僅限本機的狀態頁面；請核對集中設定。')
        if not self.python.is_file() or not self.entry.is_file():
            raise Blocked('Python 或正式收集入口不存在；請核對 collector-current.json。')

    @property
    def url(self):return 'http://127.0.0.1:'+str(self.config['dashboard_port'])+'/'

    def status(self):
        result = subprocess.run([str(self.python), '-X', 'utf8', str(self.entry), 'status', '--config', str(self.config_path), '--json'],
                                cwd=self.registry['workspace'], capture_output=True, encoding='utf-8', timeout=10)
        if result.returncode:
            raise Blocked('既有狀態指令失敗；請核對設定與原 CLI，不推定服務已停止。')
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise Blocked('狀態指令回覆不是有效 JSON；不推定服務已停止。') from None

    def owner(self, *, request_id=None):
        path = self.meta / 'owner.json'
        if not path.exists():
            return None
        owner = load(path)
        receipt_path = self.auth_path.parent / 'START_RECEIPT.json'
        receipt = load(receipt_path) if receipt_path.exists() else None
        info = None
        try:
            info = process_info(owner['pid'])
            if info is not None and (request_id is not None or
                    (receipt and moment(owner['started_at']).timestamp() - info['created'] > 60)):
                from manual_background import session_id
                if session_id(owner['pid']) != 0:
                    raise Blocked('本次收集器未在 Windows 背景會期執行。')
        except ProcessAccessDenied:
            requested = self.auth_path.parent / 'START_REQUESTED.json'
            if not receipt or receipt.get('task_tracks_same_PID') is not True or not requested.is_file():
                raise Blocked('缺少可核對的背景啟動收據，請勿重送。')
            start = load(requested)
            task = {'approved_manual_background': 'Start', 'approved_windows_boot': 'Boot',
                    'approved_watchdog': 'Recovery'}.get(start.get('launcher'))
            if not task or any(start.get(k) != receipt.get(k) for k in ('run_id', 'pid', 'request_id')):
                raise Blocked('背景啟動要求與收據不符。')
            if task != 'Boot' and (not receipt.get('request_id') or receipt.get('windows_session') != 0):
                raise Blocked('啟動收據缺少背景要求或會期不符。')
            actual = scheduled_process(owner['pid'], task)
            entry = Path(self.registry['workspace']) / 'tools/collector-operations/task_entry.py'
            arguments = f'-B -X utf8 "{entry}" {task.lower()}'
            if task == 'Start':
                arguments += ' --request-id "$(Arg0)"'
            # CIM may withhold ExecutablePath. Both the running action and its
            # registered executable must still name the approved full path.
            if (actual['pid'] != owner['pid'] or actual['engine'] != owner['pid'] or actual['session'] != 0
                    or actual['name'].lower() != self.python.name.lower() or actual['arguments'] != arguments
                    or (actual['image'] and Path(actual['image']).resolve() != self.python)
                    or not actual['path'] or Path(actual['path']).resolve() != self.python
                    or not actual['current']):
                raise Blocked('Windows 背景工作與目前程序身分不符，請勿重送。')
            created = moment(actual['started']).timestamp()
            if info and (Path(info['executable']).resolve() != self.python or abs(info['created'] - created) > .1):
                raise Blocked('Windows 程序與背景工作觀測矛盾，請勿重送。')
            info = {'executable': actual['current'], 'created': created}
        if info is None:
            return None
        if owner.get('run_id') != self.config['run_id'] or owner.get('config_sha256') != digest(self.config):
            raise Blocked('有其他會期或設定的程序 正在運行；不停止、不並行登入。')
        if self.template.get('operation_mode') == 'long_term' and owner.get('source_sha256') != self.registry['source_sha256']:
            raise Blocked('目前是其他來源版本的程序；請完成正式維護切換，不建立並行連線。')
        if Path(info['executable']).resolve() != self.python:
            raise Blocked('PID 執行檔不符；不可依 PID 誤認程序。')
        if request_id is not None and (not receipt or receipt.get('request_id') != request_id):
            raise Blocked('背景啟動收據與本次要求不符。')
        if receipt is not None:
            if receipt.get('pid') != owner['pid'] or receipt.get('run_id') != owner['run_id'] or abs(moment(receipt['start_time']).timestamp() - info['created']) > .1:
                raise Blocked('啟動收據與程序身分不符；保守阻擋。')
        # Recovery verifies the previous capture in this PID before requesting
        # a new start. Only a bound Session 0 claim can exclude that preflight.
        origin = info['created']
        started = moment(owner['started_at']).timestamp()
        if started - origin > 60 and receipt and self.template.get('operation_mode') == 'long_term':
            attempt_id = receipt.get('request_id')
            requested = receipt_path.with_name('START_REQUESTED.json')
            if (receipt.get('task_tracks_same_PID') is not True or receipt.get('windows_session') != 0
                    or not isinstance(attempt_id, str) or not re.fullmatch('[a-f0-9]{32}', attempt_id)
                    or not requested.is_file() or not self.auth_path.is_file()):
                raise Blocked('缺少可核對的背景恢復啟動收據。')
            start = load(requested)
            permit = load(self.auth_path)
            binding = dict(run_id=owner['run_id'], pid=owner['pid'], request_id=attempt_id)
            if (start.get('launcher') != 'approved_watchdog' or start.get('max_launches') != 1
                    or any(start.get(k) != v for k, v in binding.items())
                    or permit.get('start_mode') != 'windows_watchdog' or permit.get('recovery_attempt_id') != attempt_id
                    or permit.get('source_sha256') != owner['source_sha256'] or permit.get('config_sha256') != owner['config_sha256']):
                raise Blocked('背景恢復要求與原程序不符。')
            recovery = self.meta / 'collector_recovery'
            claim = load(recovery / 'attempts' / (attempt_id + '.json'), 8192)
            entry = load(recovery / attempt_id / 'ENTRY.json', 8192)
            at = moment(start['requested_at']).timestamp()
            if (entry != binding or claim.get('attempt_id') != attempt_id or claim.get('new_run') != owner['run_id']
                    or claim.get('source_sha256') != owner['source_sha256'] or claim.get('maximum_logins') != 1
                    or not origin <= moment(permit['valid_from']).timestamp() <= moment(claim['at']).timestamp() <= at
                    or at > moment(permit['startup_valid_until']).timestamp()):
                raise Blocked('背景恢復登記與啟動身分或時間不符。')
            origin = at
        if not 0 <= started - origin <= 60:
            raise Blocked('PID 啟動時間與原程序不符，可能是 PID 重用；保守阻擋。')
        return owner

    def language(self):
        path = self.root / 'dashboard' / 'src' / 'zh-TW.json'
        return load(path) if path.is_file() else {}

    def show(self, health):
        words = self.language()
        print('版本：' + self.registry['version'])
        state = '未知，原程序未運行且未確認正常關閉' if health.get('_unverified_exit') else display_text(words, 'states', health.get('state'))
        print('狀態：' + state)
        labels = {'pid': '程序識別碼', 'run_id': '會期識別碼', 'boot_id': '啟動識別碼',
                  'observed_at': '觀測時間'}
        for key, label in labels.items():
            print(f'{label}：{health.get(key) or "尚未取得"}')
        print('券商連線：' + display_text(words, 'states', health.get('session_state')))
        capture = health.get('capture') or {}
        writer = capture.get('WriterAlive')
        depth = capture.get('QueueDepth')
        print(f'資料寫入：{"正常" if writer is True else "未運行" if writer is False else "尚未取得"}')
        print(f'待處理佇列：{depth if depth is not None else "尚未取得"}')
        resource = health.get('resource_supervision') or {}
        print('資源監督：' + display_text(words, 'states', resource.get('status')))
        recovery=health.get('recovery_watchdog') or {}
        if recovery:
            print('自動恢復：' + display_text(words,'states',recovery.get('state')) + '／' + display_text(words,'reasons',recovery.get('reason')))
        if health.get('reliability_state'):
            print('停止分類：' + display_text(words,'states',health['reliability_state']))
        if health.get('reliability_state') or recovery:
            codes=(health.get('reliability_state') or '-',recovery.get('state') or '-',recovery.get('reason') or '-')
            if all(isinstance(v,str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',v) for v in codes):
                print('可靠性代碼：'+','.join(codes))
        scheduler = health.get('historical_scheduler') or {}
        reasons = scheduler.get('blocking_reasons') or ([health['history_reason']] if health.get('history_reason') else [])
        reason_text = '／'.join(display_text(words, 'reasons', reason) for reason in reasons)
        print('歷史下載：' + (reason_text or '無已觀測阻擋'))
        print('最早預估（待實際資格核對）：' + str(scheduler.get('earliest_estimated_request_time') or '未知'))
        print('狀態頁面：' + self.url)

    def open_dashboard(self, no_browser=False):
        print('開啟既有狀態頁面：' + self.url)
        if not no_browser:
            os.startfile(str(HERE / 'Open Dashboard.url'))

    def prepare_long_start(self, ask=input, *, initiation='operator', publish=True, attempt_id=None):
        """Approved standing own-session policy; new per-start identity, never approves policy."""
        sys.path[:0] = [str(self.root / 'src'), self.registry['workspace']]
        from independent_collector.operation_policy import policy
        from independent_collector.common import atomic
        p = policy(self.template, self.registry['source_sha256'])
        print('使用已核准的本程式的連線政策；同一使用者的總連線數由使用者管理。每次啟動最多一次登入。')
        now = datetime.now(timezone.utc);run = 'IMDC_' + self.registry['version'].split('-')[-1].upper() + '_' + now.strftime('%Y%m%dT%H%M%SZ') + '_' + uuid.uuid4().hex[:8]
        folder = self.meta / 'starts' / run;folder.mkdir(parents=True,exist_ok=False)
        cfg = dict(self.template, run_id=run)
        permit = {'approved':True,'live_login_approved':True,'history_download_approved':True,'Collector_only':True,'trade_mutations':0,
                  'operation_mode':'long_term','user_initiated':True,'policy_id':p['PolicyId'],'policy_version':p['PolicyVersion'],
                  'policy_sha256':sha(cfg['long_term_policy_path']),'max_instances':1,'max_logins':1,'session_management':'self_only_v1','person_sha256':p['PersonSHA256'],
                  'source_sha256':self.registry['source_sha256'],'config_sha256':digest(cfg),'calendar_sha256':sha(cfg['official_calendar_path']),
                  'historical_schedule_calendar_sha256':sha(cfg['historical_schedule_calendar_path']),'inventory_sha256':sha(cfg['existing_inventory_path']),
                  'valid_from':now.isoformat(),'startup_valid_until':(now+timedelta(minutes=5)).isoformat(),'valid_until':None,
                  'user_reference':p['ApprovalReference']+'; self-only Session policy; one attempt only'}
        if initiation=='approved_watchdog':
            permit.update(user_initiated=False,start_mode='windows_watchdog',recovery_attempt_id=attempt_id)
        save_new(folder/'CONFIG.APPROVED.json',cfg);save_new(folder/'AUTHORIZATION.APPROVED.json',permit)
        self.config=cfg;self.config_path=folder/'CONFIG.APPROVED.json';self.auth_path=folder/'AUTHORIZATION.APPROVED.json'
        if publish:self.publish_start_pointer()

    def publish_start_pointer(self):
        from independent_collector.common import atomic
        permit=load(self.auth_path)
        atomic(self.meta/'active_start.json',{'config':str(self.config_path),'authorization':str(self.auth_path),'run_id':self.config['run_id'],'policy_sha256':permit['policy_sha256'],'created_at':permit['valid_from']})

    def preflight(self, *, verify_recovery_claim=True):
        """Existing gates only. Never issues/edits approval or reads any API secret."""
        manifest = load(self.root / 'SOURCE_MANIFEST.json')
        if manifest['source_sha256'] != self.registry['source_sha256'] or digest(manifest['files']) != manifest['source_sha256']:
            raise Blocked('來源清單 與目前正式版本不符。')
        if any(sha(path) != value for path, value in manifest['files'].items()):
            raise Blocked('正式來源／前端產物雜湊 不符；不啟動。')
        sys.path[:0] = [str(self.root / 'src'), self.registry['workspace']]
        from independent_collector.service import authority, Singleton
        from independent_collector.common import validate_config, calendar_from_config
        from independent_collector.resource_supervision import settings, live_options, scan_capacity, capacity_reason
        # Avoid reading unrelated history in the startup budget. service.run still
        # validates dead owners and acquires its lease under the original Singleton.
        with startup_ledger(self.meta / 'jobs.sqlite3', 'start_lease_preflight', .05) as db:
            deadline = time.perf_counter() + .05
            db.set_progress_handler(lambda: int(time.perf_counter() > deadline), 1000)
            if db.execute('SELECT 1 FROM leases WHERE id=?', (self.config['run_id'],)).fetchone():
                raise Blocked('此會期 的單次登入授權已使用。停止後不能用同一授權重登；需新的 會期識別碼 與有效啟動收據。')
            if (self.config.get('operation_mode') != 'long_term'
                    and db.execute("SELECT 1 FROM leases WHERE state IS NOT 'CLOSED' LIMIT 1").fetchone()):
                raise Blocked('存在未關閉或未明的連線責任，請依原停止與人工接管契約處理；本工具不清除。')
        if any((self.auth_path.parent / name).exists() for name in ('START_REQUESTED.json', 'START_RECEIPT.json')):
            raise Blocked('此授權已有啟動嘗試紀錄；不得自動再次登入。')
        validate_config(self.config)
        try:
            permit = authority(self.config,self.auth_path,verify_recovery_claim=verify_recovery_claim)
        except RuntimeError as error:
            reasons = {'collector_authorization_expired': '授權尚未生效或已過期，需新的正式授權。',
                       'owner_evidence_not_fresh': 'Owner／其他裝置容量證據已超過5分鐘，需重新核對並正式綁定。',
                       'explicit_collector_login_approval_required': '尚未取得明確正式登入批准。'}
            raise Blocked(reasons.get(str(error), '原准入檢查拒絕：' + display_text(self.language(), 'reasons', str(error)))) from None
        calendar_from_config(self.config)
        if self.config.get('existing_inventory_path') and sha(self.config['existing_inventory_path']) != permit.get('inventory_sha256'):
            raise Blocked('合約清單雜湊 不符。')
        credential = Path(self.config['credential_file'])
        if not credential.is_file() or not 0 < credential.stat().st_size <= 65536:
            raise Blocked('私有憑證檔不存在或容量不符；未讀取／輸出密鑰。')
        options = settings(self.config)
        scan = scan_capacity(live_options(options), time.monotonic() + options['timeout'])
        if capacity_reason(scan, options):
            raise Blocked('容量／磁碟准入失敗：' + display_text(self.language(), 'reasons', capacity_reason(scan, options)))
        try:
            with Singleton(Path(self.registry['workspace']) / '.cache/independent-market-collector.lock'):
                pass
        except RuntimeError:
            raise Blocked('其他收集器持有單一實例鎖 或連線邊界不明；不建立並行連線。') from None
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', self.config['dashboard_port']))
        if (Path(self.config['live_storage_root']) / self.config['run_id']).exists():
            raise Blocked('同一會期的即時行情目錄已存在；不能覆寫或當成新會期。')
        # The original Collector revalidates authority, Singleton and resources before SDK creation.
        return permit

    def launch_in_progress(self):
        """The active launch may be alive before Collector publishes owner.json."""
        # All three start paths check this under the shared operation lock.
        # A crash after durable claim but before ENTRY / lease cannot auto-retry.
        recovery = self.meta / 'collector_recovery'
        claimed=set()
        for path in (recovery / 'attempts').glob('*.json'):
            record = load(path, 8192)
            if 'claim_sequence' not in record:
                continue
            folder = recovery / path.stem
            if (path.stem != record['attempt_id'] or not (folder/'ENTRY.json').is_file()
                    or load(folder/'ENTRY.json', 8192).get('run_id') != record['new_run']):
                raise Blocked('recovery_prior_start_unresolved')
            claimed.add(record['new_run'])
        if claimed:
            from types import SimpleNamespace
            sys.path[:0] = [str(self.root/'src'),self.registry['workspace']]
            from independent_collector.state import State
            with startup_ledger(self.meta / 'jobs.sqlite3', 'start_recovery_claim', .25) as db:
                # An older watchdog claim fences only its own launch. Once that launch has
                # registered its owner, service.run's locked owner decision covers it like
                # any other run. A power cut must not block every later start.
                owners = {row[0] for row in db.execute('SELECT run_id FROM session_owners')}
                if (not claimed.issubset(row[0] for row in db.execute('SELECT id FROM leases'))
                        or any(lease["id"] in claimed - owners for lease in State.session_blockers(SimpleNamespace(db=db)))):
                    raise Blocked('recovery_prior_start_unresolved')
        receipt_path = self.auth_path.parent / 'START_RECEIPT.json'
        if not receipt_path.is_file():
            return False
        receipt = load(receipt_path)
        if receipt.get('run_id') != self.config['run_id']:
            raise Blocked('啟動收據與目前會期不符。')
        info = process_info(receipt['pid'])
        if info is None or abs(moment(receipt['start_time']).timestamp() - info['created']) > .1:
            return False
        if Path(info['executable']).resolve() != self.python:
            raise Blocked('在途啟動程序的身分不符。')
        return True

    def start(self, no_browser=False, check_only=False):
        from manual_background import request_start
        request_start(self.registry, check_only=check_only)

    def stop(self):
        from recovery_watchdog import set_intent
        set_intent(self.meta,False,'operator_stop')
        owner = self.owner()
        if not owner:
            health = self.status()
            self.show(health)
            print('沒有可核對的現役程序；不發送停止、不清除 未明的連線責任。')
            return
        result = subprocess.run([str(self.python), '-X', 'utf8', str(self.entry), 'stop', '--config', str(self.config_path), '--json'],
                                cwd=self.registry['workspace'], capture_output=True, encoding='utf-8', timeout=10)
        if result.returncode:
            raise Blocked('原正常停止指令拒絕；不強殺、保留連線責任紀錄。')
        receipt = json.loads(result.stdout)
        if receipt.get('boot_id') != owner['boot_id']:
            raise Blocked('停止回覆的啟動身分不符；請人工接管，不重送。')
        print('已送出行情收集器的正常停止要求；等待在途工作、待寫入資料排空與登出，並非已強制終止。')
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            health = self.status()
            if health.get('boot_id') != owner['boot_id']:
                raise Blocked('停止期間啟動身分已變更；不對新程序發送其他命令。')
            if health.get('state') == 'STOP_BLOCKED':
                raise Blocked('停止受阻：保留原連線 與收據，請人工接管；不強殺、不自動重試。')
            if health.get('state') == 'STOPPED_CLEAN' and process_info(owner['pid']) is None:
                receipt = health['close_receipt']
                if receipt.get('Session_lost'):
                    print('程序已結束。連線在停止前已中斷，無法向券商確認登出。行情保存完整：' + confirmation(receipt.get('Capture_complete')) + '；未知尾端已排除：' + confirmation(receipt.get('no_unknown_tail')))
                    return
                if not receipt.get('Session_closed') or not receipt.get('Session_logout_called'):
                    raise Blocked('正常登出收據未完整確認；不宣稱已安全關閉，不重新登入。')
                print('連線已正常關閉。行情保存完整：' + confirmation(receipt.get('Capture_complete')) + '；未知尾端已排除：' + confirmation(receipt.get('no_unknown_tail')))
                return
            time.sleep(.5)
        raise Blocked('正常停止仍未完成，請保留程序並查看狀態／人工接管；不強殺、不重登。')


def main():
    parser = OperationParser(usage='%(prog)s {start,status,stop} [--no-browser] [--check-only]', description='行情收集器操作', add_help=False)
    parser.add_argument('-h', '--help', action='help', help='顯示使用說明')
    parser._positionals.title = '操作'
    parser._optionals.title = '選項'
    parser.add_argument('action', choices=('start', 'status', 'stop'), help='啟動、查看狀態或正常停止')
    parser.add_argument('--no-browser', action='store_true', help='相容舊入口，背景啟動只顯示狀態')
    parser.add_argument('--check-only', action='store_true', help='僅核對准入，略過實際啟動')
    args = parser.parse_args()
    try:
        if args.action == 'start':
            registry = load(HERE / 'collector-current.json', 65536)
            Operations(registry).start(args.no_browser, args.check_only)
        else:
            with operation_lock():
                op = Operations(load(HERE / 'collector-current.json', 65536))
                if args.action == 'stop':
                    if args.check_only:
                        raise Blocked('僅檢查模式不允許送出停止命令。')
                    op.stop()
                else:
                    health = op.status()
                    if op.owner() is None and health.get('state') != 'STOPPED_CLEAN':
                        health = {**health, '_unverified_exit': True}
                    op.show(health)
        return 0
    except Blocked as error:
        print('\n操作受阻：' + str(error))
        return 2
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print('\n操作受阻：操作檢查未完成（' + type(error).__name__ + '）；未自動重新登入、強殺或修改批准。')
        return 2


if __name__ == '__main__':
    sys.modules['collector_operations'] = sys.modules[__name__]
    raise SystemExit(main())

