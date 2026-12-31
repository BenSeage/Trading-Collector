"""Write BINDING.json from read-only facts."""
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SLOT = ROOT / 'maintenance/slots/r078a'
POINTER = ROOT / 'tools/collector-operations/collector-current.json'
load = lambda p: json.loads(Path(p).read_bytes())
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
registry, target = load(POINTER), load(SLOT / 'payload/product/windows/collector-current.json')
value = {
    'workspace': str(ROOT), 'python': registry['python_executable'],
    'from': {'version': registry['version'], 'source_sha256': registry['source_sha256'], 'registry_sha256': sha(POINTER)},
    'to': {'version': target['version'], 'source_sha256': target['source_sha256'], 'receipt_sha256': sha(SLOT / 'receipt.json'),
           'retention_sha256': sha(SLOT / 'payload/product/RETENTION_POLICY.json')},
}
(HERE / 'BINDING.json').write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(value, ensure_ascii=False, indent=1))
