"""Optional read accelerator for two scattered, rarely changed Dashboard inputs.

Built only by offline maintenance on stopped metadata. The authoritative tables
are never edited. An invalidated entry falls back to the ordinary bounded SQL.
"""
import hashlib,json,zlib

INPUTS={
    'legacy_observations': ('day','manifest'),
    'history_review_decisions': ('record',),
}
DDL='CREATE TABLE dashboard_cold_v1(source TEXT PRIMARY KEY, charged INTEGER NOT NULL, sha TEXT NOT NULL, packed BLOB NOT NULL)'
def invalidations():
    for table in INPUTS:
        for op in ('INSERT','UPDATE','DELETE'):
            name='dash_cold_'+table+'_'+op.lower()
            yield name,(f"CREATE TRIGGER {name} AFTER {op} ON {table} BEGIN "
                        f"DELETE FROM dashboard_cold_v1 WHERE source='{table}'; END")

def available(master):
    return (master.get('dashboard_cold_v1')==DDL and
            all(master.get(k)==sql for k,sql in invalidations()))

def prepare(db):
    """Offline only. Caller owns a single explicit write transaction."""
    if not db.in_transaction:raise RuntimeError('dashboard_prepare_transaction_required')
    master=dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type IN ('table','trigger')"))
    if 'dashboard_cold_v1' not in master:
        db.execute(DDL)
        for _,sql in invalidations():db.execute(sql)
    elif not available(master):
        raise RuntimeError('dashboard_cold_schema_mismatch')
    result={}
    for table,cols in INPUTS.items():
        order='NOT INDEXED LIMIT 4097' if table=='legacy_observations' else 'ORDER BY rowid DESC LIMIT 512'
        rows=[];charged=0
        for row in db.execute(f"SELECT {','.join(cols)} FROM {table} {order}"):
            lengths=[len(v.encode()) for v in row]
            if sum(lengths)>262144:raise ValueError('dashboard_cold_row_bound')
            charged+=sum(lengths)
            if charged>2097152 or len(rows)>=4096:raise ValueError('dashboard_metadata_bound_exceeded')
            rows.append(tuple(row))
        raw=json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode()
        packed=zlib.compress(raw)
        if len(packed)>250000 or len(raw)>4194304:raise ValueError('dashboard_cold_pack_bound')
        sha=hashlib.sha256(raw).hexdigest()
        db.execute('INSERT OR REPLACE INTO dashboard_cold_v1 VALUES(?,?,?,?)',(table,charged,sha,packed))
        result[table]=dict(rows=len(rows),charged=charged,packed=len(packed),sha256=sha)
    return result

def unpack(table,entry):
    charged,sha,packed=entry
    decoder=zlib.decompressobj()
    raw=decoder.decompress(packed,4194305)
    if len(raw)>4194304 or not decoder.eof or decoder.unused_data or hashlib.sha256(raw).hexdigest()!=sha:
        raise ValueError('dashboard_cold_digest')
    data=json.loads(raw)
    if len(data)>(512 if table=='history_review_decisions' else 4096) or sum(len(v.encode()) for row in data for v in row)!=charged:
        raise ValueError('dashboard_cold_size')
    # Match CAST(... AS BLOB) and leave the normal post-SQL checks intact.
    return INPUTS[table],[(*row[:-1],row[-1].encode()) for row in data]
