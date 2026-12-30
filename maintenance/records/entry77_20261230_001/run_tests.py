"""Offline checks of the task entry and the shared operation lock. No SDK, network, live data or Task Scheduler write.

run_tests.py            maintenance/source
run_tests.py r076       the copied r076 release, which must show the boot failure of 2026-12-30 07:25
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PY = 'C:/Python311/python.exe'
OLD = sys.argv[1:] == ['r076']
SOURCE = ROOT / ('releases/IMDC-001-r076' if OLD else 'maintenance/source')
VERSION = 'IMDC-001-r076' if OLD else 'IMDC-001-r077'
WS = HERE / 'tmp' / ('r076' if OLD else 'work')
CENTRAL = WS / 'tools/collector-operations'
RELEASE = WS / 'releases' / VERSION
LOCK = CENTRAL / 'operation.lock'
passed = []


def ok(name, value, detail=''):
    assert value, (name, detail)
    passed.append(name)
    print('PASS', name, flush=True)


def python(code, *args, **kw):
    return subprocess.run([PY, '-B', '-X', 'utf8', '-c', code, *map(str, args)], capture_output=True, encoding='utf-8', timeout=60, **kw)


def hold(seconds):
    """Another process keeps the lock, as Recovery does every minute."""
    job = subprocess.Popen([PY, '-B', '-X', 'utf8', '-c', 'import sys,time;sys.path.insert(0,sys.argv[1])\n'
                            'from collector_operations import operation_lock\nwith operation_lock(sys.argv[2]):\n'
                            ' print("held",flush=True);time.sleep(float(sys.argv[3]))', str(SOURCE / 'windows'), str(LOCK), str(seconds)],
                           stdout=subprocess.PIPE, encoding='utf-8')
    assert job.stdout.readline().strip() == 'held'
    return job


def registry(**change):
    value = {'version': VERSION, 'collector_root': str(RELEASE), 'workspace': str(WS), 'python_executable': PY,
             'config': str(WS / 'missing-config.json'), 'authorization': str(WS / 'missing-auth.json'), 'source_sha256': '0' * 64, **change}
    (CENTRAL / 'collector-current.json').write_text(json.dumps(value), encoding='utf-8')


def build():
    shutil.rmtree(WS, ignore_errors=True)
    shutil.copytree(SOURCE / 'windows', RELEASE / 'windows', ignore=shutil.ignore_patterns('tray', '__pycache__'))
    shutil.copytree(SOURCE / 'src', RELEASE / 'src', ignore=shutil.ignore_patterns('__pycache__'))
    CENTRAL.mkdir(parents=True)
    for p in (SOURCE / 'windows').iterdir():
        if p.is_file():
            shutil.copyfile(p, CENTRAL / p.name)
    registry()


def boot():
    """The boot task. The fixture has no configuration, so a start that gets the lock ends at FileNotFoundError."""
    log = CENTRAL / 'logs/boot-start'
    shutil.rmtree(log, ignore_errors=True)
    entry = [RELEASE / 'windows/boot_collector.py', '--registry', CENTRAL / 'collector-current.json'] if OLD else [CENTRAL / 'task_entry.py', 'boot']
    began = time.monotonic()
    done = subprocess.run([PY, '-B', '-X', 'utf8', *map(str, entry)], cwd=WS, capture_output=True, encoding='utf-8', timeout=60)
    files = list(log.glob('*.failure.json'))
    assert done.returncode == 2 and len(files) == 1, done
    return json.loads(files[0].read_text(encoding='utf-8')), time.monotonic() - began


def lock_checks():
    job = hold(4)
    receipt, took = boot()
    job.wait()
    if OLD:
        ok('r076 boot gives up at once when the lock is busy', receipt['type'] == 'Blocked' and took < 3.5, (receipt, took))
        ok('r076 receipt does not say why', receipt['reason'] == 'see_original_collector_diagnostics', receipt)
        return
    ok('boot waits for the lock and goes on', receipt['type'] == 'FileNotFoundError' and took >= 3, (receipt, took))
    code = ('import sys;sys.path.insert(0,sys.argv[1])\nfrom collector_operations import operation_lock\n'
            'with operation_lock(sys.argv[2],wait=float(sys.argv[3])):print("got")')
    job = hold(3)
    done = python(code, SOURCE / 'windows', LOCK, 0)
    ok('a manual operation still refuses at once', done.returncode == 1 and 'Blocked' in done.stderr, done)
    done = python(code, SOURCE / 'windows', LOCK, 1)
    ok('the wait is bounded', done.returncode == 1 and 'Blocked' in done.stderr, done)
    job.wait()
    done = python(code, SOURCE / 'windows', LOCK, 0)
    ok('the lock is free afterwards', done.stdout.strip() == 'got', done)
    # The receipt names the check when it stays blocked.
    path = RELEASE / 'windows/boot_collector.py'
    text = path.read_text(encoding='utf-8')
    path.write_text(text.replace('wait=120', 'wait=1'), encoding='utf-8')
    job = hold(6)
    receipt, _ = boot()
    job.kill()
    job.wait()
    path.write_text(text, encoding='utf-8')
    ok('the receipt says which check blocked', receipt['type'] == 'Blocked' and '另一個收集器操作' in receipt['reason'], receipt)
    waits = {n: re.findall(r"operation\.lock',\s*wait=(\d+)\)", (SOURCE / 'windows' / n).read_text(encoding='utf-8'))
             for n in ('boot_collector.py', 'manual_background.py', 'scheduled_close.py', 'recovery_watchdog.py')}
    ok('only the three tasks that run once wait', waits == {'boot_collector.py': ['120'], 'manual_background.py': ['20'],
                                                            'scheduled_close.py': ['60'], 'recovery_watchdog.py': []}, waits)


def entry_checks():
    probe = ('import json,os,sys,collector_operations\nprint(json.dumps(dict(file=__file__,name=__name__,argv=sys.argv,'
             'module=collector_operations.__file__,pid=os.getpid())))\n')
    build_probe = {'boot': 'boot_collector.py', 'start': 'manual_background.py', 'recovery': 'recovery_watchdog.py', 'close': 'scheduled_close.py'}
    for name in build_probe.values():
        (RELEASE / 'windows' / name).write_text(probe, encoding='utf-8')
    central = str(CENTRAL / 'collector-current.json')
    for name, script in build_probe.items():
        extra = ['--request-id', 'a' * 32] if name == 'start' else []
        job = subprocess.Popen([PY, '-B', '-X', 'utf8', str(CENTRAL / 'task_entry.py'), name, *extra], cwd=WS,
                               stdout=subprocess.PIPE, encoding='utf-8')
        out = json.loads(job.communicate(timeout=30)[0])
        path = str(RELEASE / 'windows' / script)
        ok(f'{name} runs the installed release in the same process', out['pid'] == job.pid and out['name'] == '__main__' and out['file'] == path
           and out['module'] == str(RELEASE / 'windows/collector_operations.py'), out)
        ok(f'{name} arguments', out['argv'] == [path, *(['--scheduled'] if name == 'close' else ['--registry', central]), *extra], out)
    # An update only changes the registry.
    newer = WS / 'releases/IMDC-001-r999'
    shutil.copytree(RELEASE, newer)
    registry(version='IMDC-001-r999', collector_root=str(newer))
    out = json.loads(subprocess.run([PY, '-B', '-X', 'utf8', str(CENTRAL / 'task_entry.py'), 'boot'], capture_output=True, encoding='utf-8').stdout)
    ok('the same command follows the registry to a later release', out['file'] == str(newer / 'windows/boot_collector.py'), out)
    for root in (WS / 'elsewhere/IMDC-001-r077', RELEASE.parent / 'IMDC-001-r998'):
        registry(collector_root=str(root))
        done = subprocess.run([PY, '-B', '-X', 'utf8', str(CENTRAL / 'task_entry.py'), 'boot'], capture_output=True, encoding='utf-8')
        ok('refuses a root that is not the named release: ' + root.name, done.returncode == 1 and 'collector_root_outside_releases' in done.stderr, done)
    # The three places that spell the command must agree, or a running Collector would not be recognised.
    text = (SOURCE / 'windows/auto_start.ps1').read_text(encoding='utf-8-sig')
    body = text[text.index('function Fail-Operation'):text.index('function New-CollectorDefinition')].replace('$PSScriptRoot', "'%s'" % CENTRAL)
    script = body + ("\n$r=[pscustomobject]@{python_executable='p';workspace='w'};[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
                     "(Get-CollectorExec $r '' $true).Arguments;(Get-CollectorExec $r '' $false).Arguments")
    path = WS / 'exec.ps1'
    path.write_text('\ufeff' + script, encoding='utf-8')
    out = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned', '-File', str(path)],
                         capture_output=True, encoding='utf-8').stdout.split('\n')
    entry = CENTRAL / 'task_entry.py'
    expected = {'Boot': f'-B -X utf8 "{entry}" boot', 'Start': f'-B -X utf8 "{entry}" start --request-id "$(Arg0)"',
                'Recovery': f'-B -X utf8 "{entry}" recovery'}
    ok('registration uses these commands', [x.strip() for x in out[:2]] == [expected['Boot'], expected['Start']], out)
    ok('registration of Recovery', "'task_entry.py')+'\" recovery')" in text)
    owner_checks(expected)


def owner_checks(expected):
    """collector_operations.owner() for a Session 0 process this session may not open."""
    code = r'''
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import collector_operations as c
ws,expected,release=Path(sys.argv[2]),json.loads(sys.argv[3]),sys.argv[4]
folder=ws/'owner';folder.mkdir(exist_ok=True)
def put(n,v):(folder/n).write_text(json.dumps(v),encoding='utf-8')
at='2026-12-30T00:00:01+00:00';began='2026-12-30T00:00:00+00:00'
op=object.__new__(c.Operations)
op.meta=folder;op.auth_path=folder/'AUTH.json';op.config=dict(run_id='R');op.template={};op.root=Path(release)
op.registry=dict(workspace=str(ws),source_sha256='s');op.python=Path('C:/Python311/python.exe').resolve()
put('owner.json',dict(pid=7,run_id='R',config_sha256=c.digest(op.config),started_at=at,source_sha256='s'))
def denied(pid):raise c.ProcessAccessDenied('x')
c.process_info=denied
for task,kind in (('Start','approved_manual_background'),('Boot','approved_windows_boot'),('Recovery','approved_watchdog')):
    same=dict(run_id='R',pid=7,request_id='a'*32)
    put('START_REQUESTED.json',dict(same,launcher=kind));put('START_RECEIPT.json',dict(same,task_tracks_same_PID=True,windows_session=0,start_time=began))
    old=f'-X utf8 "{release}\\windows\\x.py" --registry "y"'
    for text,want in ((expected[task],True),(old,False),(expected[task]+' x',False)):
        c.scheduled_process=lambda pid,t:dict(pid=7,engine=7,session=0,name='python.exe',arguments=text if t==task else '',image=None,path='C:/Python311/python.exe',current='C:/Python311/python.exe',started=began)
        try:got=op.owner() is not None
        except c.Blocked:got=False
        assert got is want,(task,text,got)
print('ok')
'''
    done = python(code, SOURCE / 'windows', WS, json.dumps(expected), RELEASE)
    ok('a running task is recognised by the fixed command only', done.stdout.strip() == 'ok', done)


if __name__ == '__main__':
    build()
    lock_checks()
    if not OLD:
        entry_checks()
    (HERE / f'result-{"r076" if OLD else "work"}.json').write_text(json.dumps(passed, ensure_ascii=False, indent=1), encoding='utf-8')
    print('ALL', len(passed))
