"""Isolated switch tests. A bound copy of both releases, a sealed ledger copy, stub processes and fake tasks.

No SDK, broker, Task Scheduler registration, live metadata write or real release directory is involved.
"""
import base64
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LANE = int(os.environ.get('SWITCH_LANE', '0'))  # Lanes run in parallel with their own folder and port.
FX = HERE / f'f{LANE}'
WS = FX / 'ws'
BASE, CASE = FX / 'base', FX / 'case'
PY = 'C:/Python311/python.exe'
OLD, NEW, ENTRY = 'IMDC-001-r074', 'IMDC-001-r077', r'tools\collector-operations\task_entry.py'
SCOPES = ['["2026-12-16","night","TMFL6","202612","Tick"]', '["2026-12-23","night","TMFA7","202701","Tick"]']
RESULTS = {}
FIXTURE_HOOK = f'''

# FIXTURE ONLY. Replaces Task Scheduler and Session 0 with one local stub process.
def session_id(pid):
    return 0 if pid != os.getpid() else 1
RUNNING_TIMEOUT = 20
def invoke_scheduler(request_id):
    with (HERE.parents[1] / 'stub.log').open('ab') as log:
        subprocess.Popen([sys.executable, '-X', 'utf8', r"{HERE / 'stub_owner.py'}", str(HERE / 'collector-current.json'), request_id],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
'''


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def utc():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding='utf-8')


def local(value):
    """Point releases, tools and data roots into the fixture. Immutable research inputs stay read-only references."""
    if isinstance(value, dict):
        return {k: local(v) for k, v in value.items()}
    if isinstance(value, list):
        return [local(v) for v in value]
    if isinstance(value, str):
        for part in ('releases', 'tools', 'research_live'):
            value = value.replace(str(ROOT / part), str(WS / part))
        value = value.replace('D:/market-data-independent', (WS / 'd-data').as_posix())
        value = value.replace('C:/Users/bg012/trading-collector/.private', (WS / 'private').as_posix())
        if value == str(ROOT):
            value = str(WS)
    return value


def bind(folder, version, approved):
    """Same bindings as the release tool, for the fixture path."""
    final = WS / 'releases' / version
    with (folder / 'windows/manual_background.py').open('a', encoding='utf-8', newline='\n') as f:
        f.write(FIXTURE_HOOK)
    manifest = load(folder / 'SOURCE_MANIFEST.json')
    files = [Path(k).relative_to(ROOT / 'releases' / version) for k in manifest['files']]
    files = {str(final / k): sha(folder / k) for k in files}
    source = digest(files)
    put(folder / 'SOURCE_MANIFEST.json', {**manifest, 'files': files, 'source_sha256': source})
    cfg = local(load(folder / 'operations/LONG_TERM_CONFIG.TEMPLATE.json'))
    cfg['dashboard_port'] = 5291 + LANE
    put(folder / 'operations/LONG_TERM_CONFIG.TEMPLATE.json', cfg)
    auto = folder / 'policies/AUTO_START_POLICY.json'
    put(auto, {**load(auto), 'SourceSHA256': source})
    path = folder / 'LONG_TERM_OPERATION_POLICY.json'
    policy = local(load(path))
    policy['AutomaticRecovery']['SourceSHA256'] = source
    policy.update(SourceSHA256=source, AutoStartPolicySHA256=sha(auto),
                  ConfigTemplateSHA256=digest({k: v for k, v in cfg.items() if k != 'run_id'}))
    assert policy['Approved'] is approved
    put(path, policy)
    registry = load(ROOT / 'maintenance/slots/r077a/payload/product/windows/collector-current.json')
    registry = local({k: v.replace(NEW, version) if isinstance(v, str) else v for k, v in registry.items()})
    registry['source_sha256'] = source
    return registry


def build():
    shutil.rmtree(FX, ignore_errors=True)
    old, payload = BASE / 'releases' / OLD, BASE / 'maintenance/slots/r077a/payload'
    shutil.copytree(ROOT / 'releases' / OLD, old, ignore=shutil.ignore_patterns('artifacts', '__pycache__'))
    shutil.copytree(ROOT / 'maintenance/slots/r077a/payload', payload)
    registry = bind(old, OLD, True)
    put(payload / 'product/windows/collector-current.json', bind(payload / 'product', NEW, False))
    central = BASE / 'tools/collector-operations'
    central.mkdir(parents=True)
    for p in (old / 'windows').iterdir():
        if p.is_file():
            shutil.copyfile(p, central / p.name)
    put(central / 'collector-current.json', registry)
    tray = BASE / 'tools/collector-tray'
    tray.mkdir()
    shutil.copyfile(ROOT / 'tools/collector-tray/CollectorTray.exe', tray / 'CollectorTray.exe')
    put(BASE / 'maintenance/slots/r077a/receipt.json', {'files': {
        p.relative_to(payload).as_posix(): sha(p) for p in sorted(payload.rglob('*')) if p.is_file()}})
    (BASE / 'private').mkdir()
    (BASE / 'private/independent-collector.env').write_text('fixture only\n')
    (BASE / 'd-data').mkdir()
    meta = BASE / 'research_live/independent_market_collector_v3/metadata'
    shutil.copytree(ROOT / 'maintenance/records/night64/fixture', meta)
    (meta.parent / 'live').mkdir()
    (meta / 'sdk-home').mkdir()
    (meta / 'sdk-home/private-cache.txt').write_text('fixture')


def calendar(meta, *, closed, opens=None):
    """The current official calendar. Only sessions around the test time are removed, plus one open session when asked,
    so the result does not depend on whether the real market is open while the tests run."""
    active = load(ROOT / 'research_live/independent_market_collector_v3/metadata/calendar/active.json')
    folder = Path(active['folder'])
    value, proof, manifest = (load(folder / n) for n in ('calendar.json', 'schedule.json', 'manifest.json'))
    at = datetime.fromisoformat
    a, b = utc() - timedelta(hours=3), utc() + timedelta(hours=12)
    value['sessions'] = [s for s in value['sessions'] if at(s['end']) < a or at(s['start']) > b]
    if opens:
        later = min((s for s in value['sessions'] if at(s['start']) > b), key=lambda s: at(s['start']))
        later['start'] = (utc() + opens).astimezone(at(later['start']).tzinfo).isoformat()
    if not closed:
        local = utc().astimezone(at(value['sessions'][0]['start']).tzinfo)
        value['sessions'].append({'session_id': 'fixture-day', 'trading_date': local.date().isoformat(), 'kind': 'day',
                                  'start': (local - timedelta(hours=1)).isoformat(), 'end': (local + timedelta(hours=6)).isoformat(),
                                  'end_by_contract_month': {}})
        value['sessions'].sort(key=lambda s: at(s['start']))
    ordered = sorted(value['sessions'], key=lambda s: at(s['start']))
    for r in proof['coverage']:
        r['sessions_sha256'] = digest([s for s in ordered if at(s['start']) < at(r['end']) and at(s['end']) > at(r['start'])])
    target = meta / 'calendar/versions/fixture'
    put(target / 'calendar.json', value)
    proof['PrimaryCalendarSHA256'] = sha(target / 'calendar.json')
    put(target / 'schedule.json', proof)
    put(target / 'manifest.json', {**manifest, 'calendar_sha256': sha(target / 'calendar.json'),
                                   'schedule_sha256': sha(target / 'schedule.json')})
    put(meta / 'calendar/active.json', {'folder': str(target), 'calendar_sha256': sha(target / 'calendar.json')})


def halt_stub():
    if (WS / 'private').exists():
        (WS / 'private/halt').write_text('stop')
        time.sleep(1.5)


class Case:
    def __init__(self, name, *, mode='normal'):
        self.began = time.time()
        self.name, self.checks = name, []
        halt_stub()
        for old in (WS, CASE):
            for _ in range(20):
                shutil.rmtree(old, ignore_errors=True)
                if not old.exists():
                    break
                time.sleep(.5)
        shutil.copytree(BASE, WS)
        self.meta = WS / 'research_live/independent_market_collector_v3/metadata'
        self.central = WS / 'tools/collector-operations'
        self.pointer = self.central / 'collector-current.json'
        calendar(self.meta, closed=True)
        self.mode(mode)
        self.run = CASE / 'run'
        self.store = CASE / 'tasks'
        self.store.mkdir(parents=True)
        binding = load(HERE / 'BINDING.json')
        for t in binding['tasks']:
            xml = local(export_tasks()[t['name']])
            t.update({k: local(t[k]) for k in ('from', 'to')}, xml_sha256=hashlib.sha256(xml.encode()).hexdigest())
            (self.store / (t['name'] + '.xml')).write_bytes(b'\xff\xfe' + xml.encode('utf-16-le'))
        binding['workspace'] = str(WS)
        binding['from'].update(source_sha256=load(self.pointer)['source_sha256'], registry_sha256=sha(self.pointer))
        binding['to'].update(source_sha256=load(WS / 'maintenance/slots/r077a/payload/product/SOURCE_MANIFEST.json')['source_sha256'],
                             receipt_sha256=sha(WS / 'maintenance/slots/r077a/receipt.json'))
        put(CASE / 'BINDING.json', binding)
        self.approve()
        done = subprocess.run([PY, '-X', 'utf8', str(self.central / 'collector_operations.py'), 'start'], cwd=WS,
                              capture_output=True, encoding='utf-8', timeout=60)
        assert done.returncode == 0, (done.stdout, done.stderr, self.log())
        self.before = self.ledger()  # After the first start, which completes the fixture's schema.

    def log(self):
        path = WS / 'stub.log'
        results = [p.read_text(encoding='utf-8') for p in (self.meta / 'manual_background').glob('*/RESULT.json')]
        return (path.read_text(encoding='utf-8', errors='replace')[-3000:] if path.exists() else '', results)

    def approve(self, window=(-1, 2), **extra):
        put(CASE / 'APPROVAL.json', {
            'approved': True, 'reference': 'fixture', 'binding': sha(CASE / 'BINDING.json'),
            'tools': {n: sha(HERE / n) for n in ('switch77.py', 'tasks.ps1', 'bind_tasks.ps1')},
            'window_start': (utc() + timedelta(hours=window[0])).isoformat(),
            'window_end': (utc() + timedelta(hours=window[1])).isoformat(), **extra})

    def mode(self, value):
        (WS / 'fixture-mode.txt').write_text(value)

    def tool(self, phase):
        done = subprocess.run([PY, '-I', '-B', '-X', 'utf8', str(HERE / 'switch77.py'), phase, '--binding', str(CASE / 'BINDING.json')],
                              cwd=WS, capture_output=True, encoding='utf-8', timeout=240)
        return done.returncode, done.stdout + done.stderr

    def passes(self, phase):
        code, text = self.tool(phase)
        self.ok(phase, code == 0, (text, self.log()))

    def refused(self, phase, reason):
        code, text = self.tool(phase)
        self.ok(phase + ' refused: ' + reason, code == 2 and reason in text, text)

    def ok(self, name, value, detail=''):
        assert value, (self.name, name, detail)
        self.checks.append(name)

    def ready(self, direction='forward', fault=''):
        path = self.run / 'WINDOWS_READY.json'
        path.unlink(missing_ok=True)
        command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned', '-File',
                   str(HERE / 'test_tasks.ps1'), str(CASE / 'BINDING.json'), direction, str(self.store)]
        job = subprocess.Popen(command + ([fault] if fault else []), stdout=subprocess.PIPE, encoding='utf-8', errors='replace')
        for _ in range(60):
            if path.exists() or job.poll() is not None:
                break
            time.sleep(.5)
        return job

    def bound(self, job, expected='BOUND'):
        text = job.communicate(timeout=60)[0]
        self.ok('windows tasks: ' + expected, expected in text, text)

    def arguments(self):
        return {p.stem: html.unescape(re.search('<Arguments>(.*?)</Arguments>', p.read_text(encoding='utf-16')).group(1))
                for p in self.store.glob('*.xml')}

    def owner(self):
        return load(self.meta / 'owner.json')

    def orders(self):
        path = self.meta / 'stop-orders.txt'
        return len(path.read_text().split()) if path.exists() else 0

    def starts(self):
        return len(list((self.meta / 'manual_background').glob('*')))

    def shared(self, version):
        """The shared operation folder carries exactly this version's files, and no half written one."""
        return not list(self.central.glob('*.part')) and all(
            sha(p) == sha(self.central / p.name) for p in (WS / 'releases' / version / 'windows').iterdir()
            if p.is_file() and p.name != 'collector-current.json')

    def version(self):
        return load(self.pointer)['version']

    def ledger(self):
        with closing(sqlite3.connect(self.meta / 'jobs.sqlite3')) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'dash%'")]
            return {n: digest([[str(v) for v in r] for r in db.execute(f'SELECT * FROM "{n}"')]) for n in names
                    if n not in ('leases', 'session_owners', 'capture_coverage_index')}

    def index(self):
        with closing(sqlite3.connect(self.meta / 'jobs.sqlite3')) as db:
            return dict(db.execute('SELECT scope,record FROM capture_coverage_index'))

    def view(self, version):
        """What one version reads from the ledger. It works on a copy, because the check also settles a request."""
        folder = CASE / ('view-' + version)
        folder.mkdir()
        with closing(sqlite3.connect(self.meta / 'jobs.sqlite3')) as db, closing(sqlite3.connect(folder / 'jobs.sqlite3')) as copy:
            db.backup(copy)
        return python(WS / 'releases' / version, READS_LEDGER, folder)

    def write(self, scope, value):
        with closing(sqlite3.connect(self.meta / 'jobs.sqlite3')) as db, db:
            db.execute('UPDATE capture_coverage_index SET record=? WHERE scope=?', (value, scope))

    def project(self):
        """Two verified night projections from the sealed index test, plus new work while r077 ran."""
        rows = {json.dumps([r['scope'][k] for k in ('day', 'session', 'contract', 'month', 'channel')], separators=(',', ':')): r
                for r in load(ROOT / 'maintenance/records/night64/verify-r068/projected.json')['rows']}
        current, snapshot = self.index(), load(self.meta / 'capture_coverage.json')
        for scope in SCOPES:
            change = {k: rows[scope][k] for k in ('sources', 'wait_reason')}
            assert change['wait_reason'] == 'night_post_session_verified'
            record = {**json.loads(current[scope]), **change}
            self.write(scope, json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
            for row in snapshot['rows']:
                if row['scope'] == record['scope']:
                    row.update(change)
        put(self.meta / 'capture_coverage.json', snapshot)
        with closing(sqlite3.connect(self.meta / 'jobs.sqlite3')) as db, db:
            db.execute("INSERT INTO evidence VALUES('2026-12-25','fixture_new_work','{}')")
            # A settled local failure and a released C copy.
            db.execute("INSERT INTO requests(id,product,day,cycle,at,reserved_bytes,state,usage_before) "
                       "VALUES('fx','TMF','2020-01-02','2026-12-23T08:00:00+08:00',1,1000,'FAILED','{}')")
            db.execute("INSERT INTO history_dispatch(request_id,method,work_key,market_day,dispatched_at,sdk_entered_at,response_at) "
                       "VALUES('fx','ticks','all_day:TMF:2020-01-02','2026-12-23',1,1,'2026-12-23T01:00:00+00:00')")
            db.execute("INSERT INTO history_budget_observations(request_id,completed_at,origin,failure_sha256) "
                       "VALUES('fx',1,'local_failure_without_receipt','0')")
            # A night asked for under its holiday date.
            m = json.dumps({'request_id': 'fx-civil', 'requested_query_type': 'AllDay', 'requested_date': '2026-06-19',
                            'OfficialTradingDate': '2026-06-19', 'MappedOfficialTradingDate': '2026-06-22', 'RowCount': 2520,
                            'TradeObserved': True, 'SessionRows': {'2026-06-22/night': 2520}, 'ValidationStatus': 'VALIDATED',
                            'SessionCoverage': {'Status': 'OBSERVED', 'ExpectedSessions': ['night'], 'ObservedSessions': ['night']}})
            db.execute("INSERT INTO jobs(product,day,status,acquired,attempts,manifest) VALUES('TMF','2026-06-19','VALIDATED',1,1,?)", (m,))
            db.execute("INSERT INTO archives(run_id,status,manifest) VALUES('fx','VALIDATED_C_RELEASED','{}')")
            for phase, extra in (('PLANNED', {}), ('COMPLETED', {'PlannedActionId': 'fx1'})):
                db.execute('INSERT INTO retention_actions VALUES(?,?,?)', ('fx1' if phase == 'PLANNED' else 'fx2', 'fx',
                           json.dumps({'phase': phase, 'run_id': 'fx', **extra})))

    def through_install(self):
        self.passes('prepare')
        job = self.ready()
        self.passes('stop')
        self.passes('install')
        return job

    def done(self):
        RESULTS[self.name] = self.checks
        print('PASS', self.name, len(self.checks), round(time.time() - self.began), 's', flush=True)


EXPORTED = {}


def export_tasks():
    """Read-only export of the four real definitions. The account SID is replaced before anything is stored."""
    if not EXPORTED:
        names = ','.join("'%s'" % t['name'] for t in load(HERE / 'BINDING.json')['tasks'])
        script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);$s=New-Object -ComObject Schedule.Service;$s.Connect();"
                  "$f=$s.GetFolder('\\');$r=@{};foreach($n in " + names + "){$r[$n]=$f.GetTask($n).Xml};$r|ConvertTo-Json -Compress")
        raw = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand',
                              base64.b64encode(script.encode('utf-16-le')).decode()], capture_output=True, check=True).stdout
        for k, v in json.loads(raw.decode('utf-8-sig')).items():
            EXPORTED[k] = re.sub(r'S-1-5-21-[0-9-]+', 'S-1-5-32-545', v)
    return EXPORTED


def live_state():
    """What must stay the same in the real installation."""
    meta = ROOT / 'research_live/independent_market_collector_v3/metadata'
    EXPORTED.clear()
    tasks = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in export_tasks().items()}
    return {'registry': sha(ROOT / 'tools/collector-operations/collector-current.json'), 'tasks': tasks,
            'releases': sorted(p.name for p in (ROOT / 'releases').iterdir()), 'owner': sha(meta / 'owner.json'),
            'intent': sha(meta / 'collector_recovery/intent.json'), 'hold': (meta / 'collector_recovery/maintenance.json').exists(),
            'starts': len(list((meta / 'manual_background').iterdir())), 'control': sha(meta / 'control.json'),
            'slot': sha(ROOT / 'maintenance/slots/r077a/receipt.json')}


def normal_and_rollback():
    c = Case('normal_switch_then_rollback')
    old_registry, first = c.pointer.read_bytes(), c.owner()
    c.passes('check')
    c.ok('shared files start as r074', c.shared(OLD) and sha(c.central / 'recovery_watchdog.py') != sha(
        WS / 'maintenance/slots/r077a/payload/product/windows/recovery_watchdog.py'))
    job = c.through_install()
    c.ok('shared files are r077', c.shared(NEW))
    c.ok('one stop order', c.orders() == 1)
    c.ok('ledger unchanged by stop, backup and install', c.ledger() == c.before)
    c.ok('backup excludes SDK cache', not (c.run / 'backup-before/metadata/sdk-home').exists())
    c.bound(job)
    c.ok('four tasks name the fixed entry and no release', all(ENTRY in a and 'IMDC-001-' not in a for a in c.arguments().values()))
    c.passes('start')
    c.ok('new owner and one start', c.owner()['boot_id'] != first['boot_id'] and c.starts() == 2 and c.version() == NEW)
    policy = load(WS / 'releases' / NEW / 'LONG_TERM_OPERATION_POLICY.json')
    c.ok('installed policy binds the wider source list', policy['CReleaseApproved'] is True and policy['RetentionPolicySHA256']
         == sha(WS / 'releases' / NEW / 'RETENTION_POLICY.json') != sha(WS / 'releases' / OLD / 'RETENTION_POLICY.json'))
    cfg = load(load(c.pointer)['config'])
    c.ok('trades only in settings and policy', cfg['live_channels'] == ['Tick'] and policy['LiveChannels'] == ['TMF/Tick', 'TX/Tick', 'MTX/Tick'])
    c.ok('hold released', not (c.meta / 'collector_recovery/maintenance.json').exists())
    c.ok('recovery enabled again', load(c.meta / 'collector_recovery/intent.json')['enabled'] is True)
    owner = c.owner()
    (c.run / 'STARTED.json').unlink()
    c.passes('start')
    c.ok('second start only verified', c.starts() == 2 and c.owner() == owner)
    c.project()
    new_ledger, projected = c.ledger(), c.index()
    view = c.view(NEW)
    c.ok('r077 reads its ledger', view.startswith('ok '), view)
    c.passes('rollback')
    c.ok('shared files are r074 again', c.shared(OLD))
    c.ok('r074 registry restored', load(c.pointer) == json.loads(old_registry) and c.orders() == 2)
    c.ok('coverage index kept as r077 left it', c.index() == projected)
    c.ok('new work kept', c.ledger() == new_ledger != c.before)
    c.ok('r074 gives the same views of the same ledger', c.view(OLD) == view)
    kept = [r for r in load(c.meta / 'capture_coverage.json')['rows'] if r['wait_reason'] == 'night_post_session_verified']
    c.ok('JSON projection kept', len(kept) == len(SCOPES))
    c.refused('finish', 'rollback_tasks_first')
    c.bound(c.ready('rollback'))
    c.ok('four tasks name r074', all(OLD in a and ENTRY not in a for a in c.arguments().values()))
    c.passes('finish')
    c.ok('rollback starts nothing', c.starts() == 2 and not (c.meta / 'collector_recovery/maintenance.json').exists())
    c.done()


def python(release, code, *args):
    done = subprocess.run([PY, '-I', '-B', '-X', 'utf8', '-c', code, str(release / 'src'), str(ROOT / 'runtime/deps'), *map(str, args)],
                          capture_output=True, encoding='utf-8', timeout=60)
    return done.stdout.strip() if done.returncode == 0 else done.stderr


READS_LEDGER = '''
import sys,time
sys.path[:0]=sys.argv[1:3]
from pathlib import Path
from independent_collector import history_budget
from independent_collector.state import State
from independent_collector.archive_maintenance import ArchiveMaintenance
state=State(Path(sys.argv[3])/'jobs.sqlite3')
row=next(r for r in state.history_requests() if r['id']=='fx')
usage={'bytes':1,'limit_bytes':524288000,'remaining_bytes':524287999,'connections':1}
assert history_budget.cycle_budget(usage,[row],row['cycle'],time.time())['unknown_requests']==0
state.release_observed([row],row['cycle'],usage,2,3,3)
assert row['budget_released']==1
assert ArchiveMaintenance({'metadata_root':sys.argv[3]},state,'fx').recovery_hold is False
import json
from datetime import datetime
from independent_collector.common import calendar_from_config
from independent_collector.schedule import plan
from independent_collector.dashboard_projection import historical
cfg=json.loads((Path(sys.argv[1]).parent/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
calendar=calendar_from_config(cfg);now=datetime.fromisoformat('2026-12-12T12:00:00+08:00')
jobs=[dict(j) for j in state.jobs()]
queue=plan(calendar,jobs,cfg,now)
base=dict(legacy=[],requests=[],initialized=True,reviews=[],hold=None,item_reviews=[],review_index={},review_sources=(),prior=(),jobs=jobs)
view=historical(cfg,calendar,base,now)
view.pop('observed_at')  # Wall clock of this read.
assert any(j['day']=='2026-06-19' and j['acquired'] for j in jobs) and view['rows']
import hashlib
print('ok',hashlib.sha256(json.dumps([queue,view],sort_keys=True,default=str).encode()).hexdigest())
'''
NEW_WRITES_CAPTURE = '''
import sys
sys.path[:0]=sys.argv[1:3]
from independent_collector import VERSION
from independent_collector.capture.ingress import Ingress
from independent_collector.capture.storage import CaptureStore
from independent_collector.capture.recovery import assign_fifo
assert VERSION.endswith('r077')
feed=Ingress(100,'live',run_id='FX',sdk_version='fixture')
store=CaptureStore(sys.argv[3],'FX','live',{},None)
for n in range(20):feed.capture('Tick',None,{'code':'TMFA7','datetime':'2026-12-23T09:00:00','close':1,'volume':1,'total_volume':n+1})
store.append_batch(assign_fifo(feed.take_batch(50,.1),0));store.close()
print(store.binding['DatabaseId'])
'''
OLD_READS_CAPTURE = '''
import sys,sqlite3,time
sys.path[:0]=sys.argv[1:3]
from pathlib import Path
from independent_collector import VERSION
from independent_collector.gap_coverage import query_anchor
from independent_collector.sqlite_archive import verify_closed
assert VERSION.endswith('r074')
proof={'CaptureRunId':'FX','DatabaseId':sys.argv[4],'capture':{'counters':{'Accepted':20,'CommittedEvents':20}}}
assert verify_closed(sys.argv[3],proof,time.monotonic()+30)['Rows']==20
db=sqlite3.connect(sys.argv[3],isolation_level=None)
assert query_anchor(db,Path(sys.argv[3]),proof)['sequence']==20
print('ok')
'''


def capture_after_rollback():
    c = Case('r074_reads_r077_capture')
    path = CASE / 'capture.sqlite3'
    database = python(WS / 'maintenance/slots/r077a/payload/product', NEW_WRITES_CAPTURE, path)
    c.ok('r077 wrote a capture', len(database) == 36, database)
    done = python(WS / 'releases' / OLD, OLD_READS_CAPTURE, path, database)
    c.ok('r074 archive check and gap scan accept it', done == 'ok', done)
    c.done()


def mtx_rows():
    """r077 stored MTX days before 2024-07-29. r074 must ignore them, and an unfinished one must block the rollback before the stop."""
    c = Case('rollback_with_mtx_history')
    c.bound(c.through_install())
    c.ok('older MTX days enabled by the installed settings', load(load(c.pointer)['config'])['historical_mtx_floor_date'] == '2017-05-16')
    c.passes('start')
    c.project()
    view = c.view(OLD)
    c.ok('r074 reads the ledger without MTX', view.startswith('ok '), view)

    def sql(text, *args):
        with closing(sqlite3.connect(c.meta / 'jobs.sqlite3')) as db, db:
            db.execute(text, args)
    for n, day in enumerate(('2024-07-24', '2024-07-25', '2024-07-26')):
        sql("INSERT INTO requests(id,product,day,cycle,at,reserved_bytes,state,usage_before) "
            "VALUES(?,'MTX',?,'2026-12-25T08:00:00+08:00',1,1000,?,'{}')", f'mtx{n}', day, 'INFLIGHT' if n == 2 else 'COMPLETED')
        sql("INSERT INTO history_dispatch(request_id,method,work_key,market_day,dispatched_at,sdk_entered_at,response_at) "
            "VALUES(?,'ticks',?,'2026-12-25',1,1,'2026-12-25T10:00:00+00:00')", f'mtx{n}', 'all_day:MTX:' + day)
        sql("INSERT INTO history_budget_observations(request_id,completed_at,origin,failure_sha256) VALUES(?,1,'fixture','0')", f'mtx{n}')
        sql("INSERT INTO publication(id,day,state,manifest) VALUES(?,?,?,'{}')", f'mtx{n}', day, 'PREPARED' if n == 1 else 'COMMITTED')
    c.refused('rollback', 'mtx_download_unfinished')
    sql("UPDATE requests SET state='COMPLETED' WHERE id='mtx2'")
    c.refused('rollback', 'mtx_download_unfinished:mtx1')
    c.ok('nothing stopped by the refusals', c.orders() == 1 and c.version() == NEW)
    sql("UPDATE publication SET state='COMMITTED' WHERE id='mtx1'")
    ledger = c.ledger()
    c.passes('rollback')
    c.ok('MTX rows kept', c.ledger() == ledger)
    shutil.rmtree(CASE / ('view-' + OLD))
    c.ok('r074 shows the same TMF queue and days with MTX rows present', c.view(OLD) == view)
    c.bound(c.ready('rollback'))
    c.passes('finish')
    c.ok('back on r074 without older days', c.version() == OLD and 'historical_mtx_floor_date' not in load(load(c.pointer)['config']))
    c.done()


def blocked_before_stop():
    c = Case('blocked_preconditions')
    c.refused('stop', 'prepare_first')
    c.passes('prepare')
    c.refused('stop', 'windows_password_and_tasks_not_ready')
    job = c.ready()

    def sql(text):
        with closing(sqlite3.connect(c.meta / 'jobs.sqlite3')) as db, db:
            db.execute(text)
    for text, undo, reason in (
            ("INSERT INTO requests(id,state) VALUES('fx','UNKNOWN')", "DELETE FROM requests WHERE id='fx'", 'request_inflight_or_unknown'),
            ("INSERT INTO requests(id,state) VALUES('fx','INFLIGHT')", "DELETE FROM requests WHERE id='fx'", 'request_inflight_or_unknown'),
            ("INSERT INTO publication(id,state) VALUES('fx','PREPARED')", "DELETE FROM publication WHERE id='fx'", 'publication_prepared'),
            ("INSERT INTO archives(run_id,status) VALUES('fx','PROCESSING')", "DELETE FROM archives WHERE run_id='fx'", 'archive_processing'),
            ("INSERT INTO leases VALUES('fx','RUNNING','x')", "DELETE FROM leases WHERE id='fx'", 'other_session_unresolved')):
        sql(text)
        c.refused('stop', reason)
        sql(undo)
    c.mode('archiving')
    time.sleep(1)
    c.refused('stop', 'archive_worker_busy')
    c.mode('normal')
    time.sleep(1)
    calendar(c.meta, closed=True, opens=timedelta(minutes=145))
    c.refused('stop', 'market_not_closed_through_window')  # Approval ends in 120 minutes, 25 before the opening.
    calendar(c.meta, closed=True)
    hold = c.meta / 'collector_recovery/maintenance.json'
    put(hold, {})
    c.refused('stop', 'maintenance_hold_present')
    hold.unlink()
    for path, reason in ((WS / 'maintenance/slots/r077a/payload/product/collector.py', 'slot_payload_changed'),
                         (c.central / 'auto_start.ps1', 'central_files_differ_from_target'), (c.pointer, 'registry_changed'),
                         (WS / 'releases' / OLD / 'src/independent_collector/capture/storage.py', 'backend_differs_from_installed')):
        raw = path.read_bytes()
        path.write_bytes(raw + b' ')
        c.refused('stop', reason)
        path.write_bytes(raw)
    path = WS / 'maintenance/slots/r077a/payload/product/operations/LONG_TERM_CONFIG.TEMPLATE.json'
    raw = path.read_bytes()
    put(path, {**load(path), 'live_channels': ['Tick', 'BidAsk']})
    c.refused('stop', 'channels_not_trades_only')
    path.write_bytes(raw)
    # A reviewed list may grow. Any other retention rule may not, even with matching receipts and approval.
    slot, kept = WS / 'maintenance/slots/r077a', {}
    for path in (slot / 'payload/product/RETENTION_POLICY.json', slot / 'receipt.json', CASE / 'BINDING.json'):
        kept[path] = path.read_bytes()
    policy, receipt, binding = kept
    put(policy, {**load(policy), 'MinimumClosedAgeHours': 1})
    value = load(receipt)
    value['files']['product/RETENTION_POLICY.json'] = sha(policy)
    put(receipt, value)
    value = load(binding)
    value['to'].update(retention_sha256=sha(policy), receipt_sha256=sha(receipt))
    put(binding, value)
    c.approve()
    c.refused('stop', 'retention_scope_changed')
    for path, raw in kept.items():
        path.write_bytes(raw)
    job.kill()
    job.wait()
    c.approve()  # The binding was just restored.
    c.refused('stop', 'windows_password_and_tasks_not_ready')  # The password window was closed while waiting.
    job = c.ready()
    c.approve((-2, -1))
    c.refused('stop', 'outside_approved_window')
    c.approve()
    a = load(CASE / 'APPROVAL.json')
    put(CASE / 'APPROVAL.json', {**a, 'tools': {**a['tools'], 'switch77.py': '0' * 64}})
    c.refused('stop', 'final_approval_does_not_match_files')
    (CASE / 'APPROVAL.json').unlink()
    c.refused('stop', 'final_approval_missing')
    c.approve()
    c.refused('install', 'stop_first')
    calendar(c.meta, closed=False)
    c.refused('stop', 'market_not_closed_through_window')
    c.ok('nothing sent or changed', c.orders() == 0 and c.version() == OLD and not hold.exists()
         and c.ledger() == c.before and not (c.run / 'STOP_CLAIMED.json').exists())
    job.kill()
    c.done()


def task_faults():
    c = Case('windows_task_faults')
    c.passes('prepare')
    path = c.store / '每天 0500 自動關機.xml'
    raw = path.read_bytes()
    text = raw.decode('utf-16')
    moved = re.sub(r'(<StartBoundary>[^<]*T)\d\d:\d\d', r'\g<1>03:33', text)
    assert moved != text
    path.write_bytes(moved.encode('utf-16'))
    c.bound(c.ready(), 'FAILED task_changed')
    c.ok('no password-ready receipt', not (c.run / 'WINDOWS_READY.json').exists())
    path.write_bytes(raw)
    job = c.ready(fault='fail:3')
    c.passes('stop')
    c.passes('install')
    c.bound(job, 'FAILED')
    c.ok('partial binding visible', sum(ENTRY in a for a in c.arguments().values()) == 2)
    c.refused('start', 'bind_windows_tasks_first')
    c.bound(c.ready(fault='busy:每天 0500 自動關機'), 'FAILED task_running')
    c.bound(c.ready())
    c.passes('start')
    c.ok('one stop, one start', c.orders() == 1 and c.starts() == 2)
    c.done()


def closing_fault(name, mode, reason):
    c = Case(name, mode=mode)
    c.passes('prepare')
    job = c.ready()
    code, text = c.tool('stop')
    c.ok('stop not reported clean', code == 2, text)
    c.refused('stop', reason)
    c.ok('one stop order only', c.orders() == 1)
    c.refused('install', 'stop_first')
    c.ok('still r074 and held', c.version() == OLD and (c.meta / 'collector_recovery/maintenance.json').exists())
    job.kill()
    c.done()


def slow_exit():
    """The old process is still leaving when the start is requested, as on 2026-12-24 16:11."""
    c = Case('start_waits_for_old_process')
    c.bound(c.through_install())
    path = c.run / 'STOP_VERIFIED.json'
    value = load(path)
    leaving = subprocess.Popen([PY, '-c', 'import time;time.sleep(6)'], creationflags=subprocess.CREATE_NO_WINDOW)
    path.write_text(json.dumps({**value, 'owner': {**value['owner'], 'pid': leaving.pid, 'started_at': utc().isoformat()}}))
    began = time.time()
    c.passes('start')
    c.ok('waited, then one start', time.time() - began >= 5 and leaving.poll() is not None and c.starts() == 2 and c.version() == NEW)
    c.done()


def install_fault():
    c = Case('install_failure_before_registry')
    c.passes('prepare')
    job = c.ready()
    c.passes('stop')
    path = WS / 'releases' / NEW / 'LONG_TERM_OPERATION_POLICY.json'
    put(path, {**load(path), 'HistoryMaxInflight': 2})
    c.refused('install', 'policy_scope_would_change')
    c.ok('registry and tasks still r074', c.version() == OLD and all(ENTRY not in a for a in c.arguments().values()))
    c.refused('start', 'registry_changed')
    c.passes('rollback')
    c.refused('start', 'restart_of_old_version_not_approved')
    c.approve(restart_old_after_failed_install=True)
    c.passes('start')
    c.ok('r074 running once', c.shared(OLD) and c.starts() == 2 and c.orders() == 1 and c.version() == OLD and c.ledger() == c.before)
    job.kill()
    c.done()


def start_fault(name, mode):
    c = Case(name)
    c.bound(c.through_install())
    c.mode(mode)
    code, text = c.tool('start')
    c.ok('start not reported ready', code == 2, text)
    code, text = c.tool('start')
    c.ok('rerun sends no second start', code == 2 and c.starts() == 2, text)
    c.ok('hold kept', (c.meta / 'collector_recovery/maintenance.json').exists())
    c.passes('rollback')
    c.bound(c.ready('rollback'))
    c.approve(restart_old_after_failed_install=True)
    code, text = c.tool('start')
    c.ok('no r074 start after a used r077 start', code == 2 and c.starts() == 2, text)
    c.passes('finish')
    c.ok('back on r074, nothing started', c.version() == OLD and c.starts() == 2)
    c.done()


def already_stopped():
    c = Case('already_stopped_by_scheduled_close')
    first = c.owner()
    done = subprocess.run([PY, '-X', 'utf8', str(c.central / 'collector_operations.py'), 'stop'], cwd=WS,
                          capture_output=True, encoding='utf-8', timeout=90)
    assert done.returncode == 0, (done.stdout, done.stderr)
    c.before = c.ledger()
    calendar(c.meta, closed=False)
    c.passes('prepare')
    job = c.ready()
    c.refused('stop', 'owner_not_running')
    c.approve(already_stopped=True)
    c.refused('stop', 'market_not_closed_through_window')
    calendar(c.meta, closed=True)
    closed = c.meta / 'closed.json'
    raw = closed.read_bytes()
    put(closed, {**load(closed), 'no_unknown_tail': False})
    c.refused('stop', 'earlier_stop_not_clean')
    closed.write_bytes(raw)
    with closing(sqlite3.connect(c.meta / 'jobs.sqlite3')) as db, db:
        db.execute("INSERT INTO requests(id,state) VALUES('fx','UNKNOWN')")
    c.refused('stop', 'request_inflight_or_unknown')
    with closing(sqlite3.connect(c.meta / 'jobs.sqlite3')) as db, db:
        db.execute("DELETE FROM requests WHERE id='fx'")
    c.ok('nothing changed by refusals', c.version() == OLD and not (c.run / 'STOP_CLAIMED.json').exists())
    c.passes('stop')
    c.ok('no second stop order', c.orders() == 1 and load(c.run / 'STOP_VERIFIED.json')['owner'] == first)
    c.passes('install')
    c.ok('ledger unchanged', c.ledger() == c.before)
    c.bound(job)
    c.passes('start')
    c.ok('r077 running once', c.version() == NEW and c.starts() == 2 and c.owner()['boot_id'] != first['boot_id'])
    c.passes('rollback')
    c.bound(c.ready('rollback'))
    c.passes('finish')
    c.ok('back on r074', c.version() == OLD and c.starts() == 2)
    c.done()


def open_market():
    """The planned situation: r074 is running in an open session."""
    c = Case('running_in_open_market')
    first = c.owner()
    calendar(c.meta, closed=False)
    c.passes('prepare')
    job = c.ready()
    c.refused('stop', 'market_not_closed_through_window')
    c.ok('refusal stopped nothing', c.orders() == 0 and not (c.run / 'STOP_CLAIMED.json').exists())
    c.approve(open_market_accepted=True)
    c.passes('stop')
    c.passes('install')
    c.ok('one stop order, ledger unchanged', c.orders() == 1 and c.ledger() == c.before)
    c.bound(job)
    c.passes('start')
    c.ok('r077 running once', c.version() == NEW and c.starts() == 2 and c.owner()['boot_id'] != first['boot_id'])
    c.passes('rollback')
    c.bound(c.ready('rollback'))
    c.passes('finish')
    c.ok('back on r074', c.version() == OLD and c.starts() == 2)
    c.done()


CASES = {
    'open': open_market,
    'stopped': already_stopped,
    'normal': normal_and_rollback, 'blocked': blocked_before_stop, 'tasks': task_faults,
    'stop_blocked': lambda: closing_fault('stop_blocked_is_not_resent', 'stop_blocked', 'original_process_still_running'),
    'unclean': lambda: closing_fault('unclean_close_blocks_install', 'unclean', 'recovery_missing_clean_shutdown'),
    'install': install_fault, 'slow_exit': slow_exit,
    'never_ready': lambda: start_fault('start_never_ready', 'never_ready'),
    'refused': lambda: start_fault('start_refused_by_preflight', 'start_refused'),
    'capture': capture_after_rollback, 'mtx': mtx_rows,
}


LANES = (('open',), ('normal', 'capture'), ('blocked', 'unclean'), ('tasks', 'install'), ('stopped', 'refused', 'mtx'), ('never_ready', 'stop_blocked', 'slow_exit'))


def lane(names):
    build()
    try:
        for name in names:
            CASES[name]()
    finally:
        halt_stub()
    put(FX / 'results.json', RESULTS)


def main():
    if 'SWITCH_LANE' in os.environ:
        return lane(sys.argv[1:])
    assert sorted(sum(LANES, ())) == sorted(CASES)
    before, started = live_state(), time.time()
    # Four lanes. Run it only while the market is closed, because the live Collector shares this disk.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda x: subprocess.run([PY, '-B', '-X', 'utf8', __file__, *x[1]], env={**os.environ, 'SWITCH_LANE': str(x[0])},
                                                       creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).returncode, enumerate(LANES)))
    after = live_state()
    assert before == after, (before, after)
    assert not any(codes), codes
    for i in range(len(LANES)):
        RESULTS.update(load(HERE / f'f{i}/results.json'))
    total = sum(map(len, RESULTS.values()))
    assert len(RESULTS) == len(CASES)
    put(HERE / 'tests.json', {
        'at': utc().isoformat(), 'seconds': round(time.time() - started), 'cases': RESULTS, 'checks': total,
        'live_unchanged': True, 'sdk': 0, 'login': 0, 'task_registrations': 0,
        'files': {p.name: sha(p) for p in sorted(HERE.iterdir()) if p.suffix in ('.py', '.ps1') or p.name == 'BINDING.json'}})
    print('ALL', len(RESULTS), 'cases', total, 'checks, live unchanged,', round(time.time() - started), 's')


if __name__ == '__main__':
    main()
