"""Write BINDING.json from read-only facts. Task XML is hashed, not stored."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
NAMES = ('IMDC Collector Boot', 'IMDC Collector Start', 'IMDC Collector Recovery', '每天 0500 自動關機')
load = lambda p: json.loads(Path(p).read_bytes())
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
script = r"""
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
. '%s'
$s=New-Object -ComObject Schedule.Service; $s.Connect(); $f=$s.GetFolder('\')
@(foreach($n in %s){ $t=$f.GetTask($n); @{name=$n;arguments=$t.Definition.Actions.Item(1).Arguments;path=$t.Definition.Actions.Item(1).Path;xml_sha256=(Get-TextSha $t.Xml)} }) | ConvertTo-Json -Compress
""" % (HERE / 'tasks.ps1', ','.join("'%s'" % n for n in NAMES))
import base64
raw = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned',
                      '-EncodedCommand', base64.b64encode(script.encode('utf-16-le')).decode()],
                     capture_output=True, check=True).stdout.decode('utf-8-sig')
registry = load(ROOT / 'tools/collector-operations/collector-current.json')
target = load(ROOT / 'maintenance/slots/r068/payload/product/windows/collector-current.json')
tasks = []
for t in json.loads(raw):
    assert t['path'] == registry['python_executable']
    assert t['arguments'].count(registry['collector_root']) == 1
    new = t['arguments'].replace(registry['collector_root'], target['collector_root'])
    tasks.append({'name': t['name'], 'from': t['arguments'], 'to': new, 'xml_sha256': t['xml_sha256']})
value = {
    'workspace': str(ROOT), 'python': registry['python_executable'],
    'from': {'version': registry['version'], 'source_sha256': registry['source_sha256'],
             'registry_sha256': sha(ROOT / 'tools/collector-operations/collector-current.json')},
    'to': {'version': target['version'], 'source_sha256': target['source_sha256'],
           'receipt_sha256': sha(ROOT / 'maintenance/slots/r068/receipt.json'),
           'retention_sha256': sha(ROOT / 'maintenance/slots/r068/payload/product/RETENTION_POLICY.json')},
    'tasks': tasks,
}
meta = ROOT / 'research_live/independent_market_collector_v3/metadata'
owner, closed = load(meta / 'owner.json'), load(meta / 'closed.json')
assert owner['boot_id'] == closed['boot_id'] == 'd649fd9057e1495da3c5db054f782b80'  # The stop at 15:17 on 2026-12-24.
tail = f"research_live/independent_market_collector_v3/live/{owner['run_id']}/uncommitted_batch_{owner['run_id']}.json"
value['writer_failure_stop'] = {
    'run_id': owner['run_id'], 'boot_id': owner['boot_id'], 'closed_sha256': sha(meta / 'closed.json'),
    'shutdown_sha256': sha(meta / f"shutdown_{owner['boot_id']}.json"), 'tail_file': tail, 'tail_sha256': sha(ROOT / tail)}
(HERE / 'BINDING.json').write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(value, ensure_ascii=False, indent=1))
