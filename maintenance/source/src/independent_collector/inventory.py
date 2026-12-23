"""Metadata-only legacy_v1 official-session observations; never follows source file paths."""
import json
from functools import lru_cache
from pathlib import Path
from .common import digest,load

SCOPE_SHA='8ae0e63427ee984e8ea351cee93c406ab97d8a77e816bc6b425052982cc3d65e'

@lru_cache(maxsize=1)
def upgrade_scope():
    value=load(Path(__file__).resolve().parents[2]/'policies/UPGRADE_SCOPE.json')
    if digest(value)!=SCOPE_SHA:raise ValueError('upgrade_evidence_changed')
    return value

def legacy_evidence(m):
    item=upgrade_scope()['days'].get(m['OfficialTradingDate'])
    return item if item and digest(m)==item['binding'] else None


def inventory_jobs(value):
    if value.get('SchemaVersion')!='legacy_inventory_v1':raise ValueError('qualified_session_inventory_required')
    rows=[]
    for m in value['observations']:
        if m.get('DatasetGeneration')!='legacy_v1' or not m.get('OfficialTradingDate'):raise ValueError('legacy_inventory_identity')
        rows.append({'product':'TMF','day':m['OfficialTradingDate'],'generation':'legacy_v1',
            'acquired':int(m.get('TradeObserved',False)),'attempts':0,'next_retry':0,
            'status':'PARTIAL' if m.get('ConfirmedGap') or m.get('TemporalAnomaly') else 'UNKNOWN',
            'reason':'legacy_trade_observation_not_hist_v2','manifest':json.dumps(m,ensure_ascii=False)})
    return rows
