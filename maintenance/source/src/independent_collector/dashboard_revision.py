"""Transactional read dependencies of dashboard_projection.read_metadata only.
No capture, leases, SDK, business status or log writes. DDL runs at State startup.
"""
TABLES = ('jobs', 'legacy_observations', 'requests', 'history_dispatch', 'publication',
          'history_review_decisions', 'control', 'history_item_reviews', 'gap_repair_requests',
          'history_review_ranges', 'history_review_adjudications', 'history_item_diagnostics',
          'history_scope_qualifications', 'archives', 'history_budget_observations')


def definitions(tables):
    for table in TABLES:
        if table not in tables:
            continue
        for op in ('INSERT', 'UPDATE', 'DELETE'):
            when = tag = ''
            if table == 'control':
                refs = ('NEW', 'OLD') if op == 'UPDATE' else ('OLD' if op == 'DELETE' else 'NEW',)
                when = 'WHEN ' + ' OR '.join(f"{r}.key='history_review_required'" for r in refs)
            if table == 'publication':
                if op != 'INSERT':
                    tag = "DELETE FROM dashboard_revision WHERE k='p:'||OLD.id;"
                if op != 'DELETE':
                    tag += """INSERT OR REPLACE INTO dashboard_revision
                              SELECT 'p:'||NEW.id,seq FROM dashboard_revision WHERE k='history';"""
            name = 'dash53_' + table + '_' + op.lower()
            yield name, f"""CREATE TRIGGER {name} AFTER {op} ON {table} {when} BEGIN
                    UPDATE dashboard_revision SET seq=seq+1 WHERE k='history';
                    {tag}
                END"""


def install(db):
    # Caller holds a transaction. No backfill of existing business rows.
    db.execute('CREATE TABLE IF NOT EXISTS dashboard_revision(k TEXT PRIMARY KEY, seq INTEGER NOT NULL)')
    db.execute("INSERT OR IGNORE INTO dashboard_revision VALUES('history',0)")
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
    for name, sql in definitions(names):
        if name not in names:
            db.execute(sql)


def version(db, cache):
    # A DB without the complete tracking schema must still take the old path.
    schema = db.execute('PRAGMA schema_version').fetchone()[0]
    if cache.get('schema') != schema:
        master = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type IN ('table','trigger')"))
        tracked = 'dashboard_revision' in master and all(master.get(k)==sql for k,sql in definitions(master))
        cache.clear()
        from .dashboard_cold import available
        cache.update(schema=schema, tracked=tracked, cold=tracked and available(master))
    if cache['tracked']:
        row = db.execute("SELECT seq FROM dashboard_revision WHERE k='history'").fetchone()
        if not row:
            raise ValueError('dashboard_revision_missing')
        return ('history', schema, row[0])
    return ('database', schema, db.execute('PRAGMA data_version').fetchone()[0])
