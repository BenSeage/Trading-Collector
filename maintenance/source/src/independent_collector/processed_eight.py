"""Pinned post-session releases. No authority to dispatch or mutate the original ledger."""
import json
from functools import lru_cache
from pathlib import Path
from .common import digest, file_sha

ROOT = Path(__file__).resolve().parents[2]/'policies'/'processed15'
PIN = '8ff0ddc736db4eea02314a1ca0e39c48a9b556bfdc307d04ad39bfbf6f85f7aa'
LABEL = {'TRADES_ONLY':'已處理八欄，零報價只讀成交',
         'SESSION_ONLY':'已處理八欄，未歸盤列隔離',
         'REPAIRED_ORDER':'已處理八欄，時間倒退修復版'}

@lru_cache(maxsize=1)
def release():
    from hashlib import sha256
    b=(ROOT/'manifest.json').read_bytes()
    if sha256(b).hexdigest()!=PIN:raise ValueError('processed_eight_manifest_changed')
    return json.loads(b)

def verify_files():
    data=release()
    checks=dict(data['files'])
    for rec in data['entries'].values():
        for v in rec['sessions'].values():checks[v['file']]=v['sha256']
    for f,h in checks.items():
        if file_sha(ROOT/f)!=h:raise ValueError('processed_eight_file_changed:'+f)
    return PIN

def qualify(record):
    scopes={k:{field:p[field] for field in ('rows','lots','minutes','valid_two_sided','excluded_or_absent','use','sha256')}
            for k,p in record['sessions'].items()}
    return dict(day=record['day'],request_id=record['request_id'],category=record['category'],
                version=release()['version'],release_sha256=PIN,manifest_sha256=record['manifest_sha256'],
                decision_sha256=digest(record),decided_at=release()['checked_at'],
                label=LABEL[record['category']],remaining=record['remaining'],sessions=scopes,
                original=record['state'],quote_promotion=False,full_day='NOT_PROVEN',source_completeness='UNKNOWN',
                post_session_only=True,native_gap_repair=False,non_additive=True)

def page(cfg, scope, session, offset, limit):
    if offset<0 or not 1<=limit<=1000:raise ValueError('invalid_page')
    record=release()['entries'][scope['request_id']]
    if scope!=qualify(record):raise ValueError('processed_eight_scope_changed')
    part=record['sessions'][session]
    path=ROOT/part['file']
    if file_sha(path)!=part['sha256']:raise ValueError('processed_eight_parquet_changed')
    from .history import _deps
    _deps(cfg['dependency_path'])
    import pyarrow.parquet as pq
    with pq.ParquetFile(path) as pf:
        if pf.metadata.num_rows!=part['rows']:raise ValueError('processed_eight_count_changed')
        rows=pf.read(use_threads=False).slice(offset,limit).to_pylist()
    for row in rows:
        row['ts']=str(row['ts'])
        row['source_row0']=row.pop('source_row')
    return dict(qualification=scope,rows=rows,offset=offset,request_id=record['request_id'],session=session,
                official_day=record['day'],columns_ts='Asia/Taipei wall ns',eligible_live=False,
                non_additive=True,broker_jobs=False,native_gap_repair=False,
                next_offset=offset+len(rows) if offset+len(rows)<part['rows'] else None)
