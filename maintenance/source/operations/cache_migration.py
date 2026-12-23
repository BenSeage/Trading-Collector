"""Stopped installer and rollback helper. Only derived Dashboard data changes."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import sqlite3

from independent_collector import dashboard_cold as cold
from independent_collector.dashboard_revision import version
from independent_collector.common import file_sha,stamp
from independent_collector.state import State
import scope_migration


def _verify(db):
    cache={}
    version(db,cache)
    if not cache['cold']:raise ValueError('dashboard_cold_schema_or_revision')
    entries={row[0]:tuple(row)[1:] for row in db.execute(
        'SELECT source,charged,sha,packed FROM dashboard_cold_v1 LIMIT 3')}
    if entries.keys()!=cold.INPUTS.keys():raise ValueError('dashboard_cold_source_set')
    result={}
    for table,entry in entries.items():
        _,decoded=cold.unpack(table,entry)
        sql=('SELECT day,CAST(manifest AS BLOB) FROM legacy_observations NOT INDEXED LIMIT 4097'
             if table=='legacy_observations' else
             'SELECT CAST(record AS BLOB) FROM history_review_decisions ORDER BY rowid DESC LIMIT 512')
        if decoded!=[tuple(row) for row in db.execute(sql)]:
            raise ValueError('dashboard_cold_original_mismatch:'+table)
        result[table]=dict(rows=len(decoded),charged=entry[0],sha256=entry[1],packed=len(entry[2]))
    return result


def readback(path):
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        db.execute('BEGIN')
        return _verify(db)


def apply_stopped(path,proof,*,remove=False):
    """Under the installation/maintenance lock. Rollback uses a NEW stopped backup."""
    saved=Path(proof['backup']).resolve(strict=True)
    if saved==path.resolve(strict=True) or proof['backup_sha256']!=file_sha(saved):
        raise ValueError('dashboard_backup_mismatch')
    before=proof['limited_before']
    if before['status']!='APPLIED':raise ValueError('r058_required')
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=rw',uri=True,timeout=.25)) as db:
        db.row_factory=sqlite3.Row
        with db:
            db.execute('BEGIN IMMEDIATE')
            if (State.session_blockers(SimpleNamespace(db=db)) or
                db.execute("SELECT 1 FROM requests WHERE state IN ('INFLIGHT','UNKNOWN') LIMIT 1").fetchone() or
                db.execute("SELECT 1 FROM history_dispatch WHERE dispatched_at IS NOT NULL AND response_at IS NULL LIMIT 1").fetchone() or
                db.execute("SELECT 1 FROM publication WHERE state='PREPARED' LIMIT 1").fetchone() or
                db.execute("SELECT 1 FROM archives WHERE status='PROCESSING' LIMIT 1").fetchone()):
                raise ValueError('dashboard_requires_closed_idle_state')
            if scope_migration.status(db)!=before or db.execute('SELECT count(*) FROM evidence').fetchone()[0]!=proof['evidence_rows']:
                raise ValueError('predecessor_or_backup_changed')
            master=dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type IN ('table','trigger')"))
            exists='dashboard_cold_v1' in master
            if exists and not cold.available(master):raise ValueError('dashboard_cold_schema_mismatch')
            if remove:
                changed=exists
                if exists:
                    for name,_ in cold.invalidations():db.execute('DROP TRIGGER '+name)
                    db.execute('DROP TABLE dashboard_cold_v1')
                expected={}
            else:
                changed=not exists or db.execute('SELECT COUNT(*) FROM dashboard_cold_v1').fetchone()[0]!=len(cold.INPUTS)
                if changed:cold.prepare(db)
                expected=_verify(db)
    if remove:
        with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as db:
            names={r[0] for r in db.execute("SELECT name FROM sqlite_master")}
            if 'dashboard_cold_v1' in names or any(k in names for k,_ in cold.invalidations()):
                raise ValueError('cache_removal_unverified')
    elif readback(path)!=expected:raise ValueError('dashboard_cold_reopen_mismatch')
    if scope_migration.preflight(path)!=before:raise ValueError('prior_scope_changed')
    return dict(at=stamp(),mode='REMOVE' if remove else 'BUILD',changed=changed,entries=expected,
                backup_sha256=proof['backup_sha256'],scope_delta=0,independent_readback=True)
