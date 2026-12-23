"""Resolve only registered historical references. Never follow the retired junctions."""
from functools import lru_cache
from pathlib import Path
from .common import load,digest,file_sha

RELEASE=Path(__file__).resolve().parents[2]
WORKSPACE=RELEASE.parents[1]
ORIGIN=Path('C:/Users/bg012/tmf-analyzer')
INDEX_SHA='7c2f027f66e1fcf0a54075d67d36a996577f706be652ba89e7d2f16d30db3721'

@lru_cache(maxsize=1)
def index():
    data=load(RELEASE/'policies/RELOCATION.json')
    if digest(data)!=INDEX_SHA:
        raise ValueError('collector_relocation_index_changed')
    return data

def capture_path(value):
    path=Path(value)
    if not path.is_relative_to(ORIGIN):
        return path
    relative=index()['files'].get(str(path))
    if not relative:
        raise ValueError('unregistered_previous_capture')
    return WORKSPACE/relative

def binding_matches(binding, current):
    stored=Path(binding['DatabasePath'])
    if not stored.is_relative_to(ORIGIN):
        return binding['DatabasePath']==str(current)
    return (index()['bindings'].get(str(stored))==digest(binding)
            and capture_path(stored)==current)

def evidence_path(value):
    p=Path(value)
    if not p.is_relative_to(ORIGIN):
        return p
    item=index()['evidence'].get(str(p))
    if not item:
        raise ValueError('unregistered_previous_evidence')
    return WORKSPACE/item['file']

def verified_evidence(value):
    p=evidence_path(value)
    if file_sha(p)!=index()['evidence'][str(Path(value))]['sha256']:
        raise ValueError('collector_evidence_changed')
    return p
