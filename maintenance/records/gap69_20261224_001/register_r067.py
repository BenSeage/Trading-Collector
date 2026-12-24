"""Register r067 in the archive list once, with the statement a normal close uses.

The operator approved this single row on 2026-12-24 16:15 Asia/Taipei. To undo it before
the archive worker takes it: DELETE FROM archives WHERE run_id=<RUN> AND status='PENDING'."""
import hashlib,json,sqlite3
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path

F=Path(__file__).resolve().parent;ROOT=F.parents[2]/'research_live/independent_market_collector_v3'
RUN='IMDC_R067_20261224T054652Z_7eac9686'
folder=ROOT/'live'/RUN;db_path,closure=folder/'capture.sqlite3',folder/'collector_closure.json'
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()

if __name__=='__main__':
    adopted=json.loads((F/'backup/adoption.json').read_bytes()) if (F/'backup/adoption.json').exists() else json.loads((F/'adoption.json').read_bytes())
    closed=json.loads(closure.read_bytes())
    assert sha(db_path)==adopted['database_sha256'] and closed['CaptureRunId']==RUN and closed['writer_closed'] is True and closed['unknown_tail'] is False
    row=(RUN,str(db_path),str(closure))
    with closing(sqlite3.connect((ROOT/'metadata/jobs.sqlite3').as_uri()+'?mode=rw',uri=True,timeout=2,isolation_level=None)) as db:
        before=db.execute('SELECT rowid,* FROM archives ORDER BY rowid').fetchall()
        assert not any(r[1]==RUN for r in before)
        with (F/'backup/archives_before.json').open('x',encoding='utf8') as out:json.dump(before,out,ensure_ascii=False)
        db.execute('BEGIN IMMEDIATE')
        changed=db.execute("INSERT OR IGNORE INTO archives VALUES(?,?,?,'PENDING',NULL)",row).rowcount
        after=db.execute('SELECT rowid,* FROM archives ORDER BY rowid').fetchall()
        if changed!=1 or [r for r in after if r[1]!=RUN]!=before:
            db.execute('ROLLBACK');raise SystemExit('rolled_back')
        db.execute('COMMIT')
    result={'at':datetime.now(timezone.utc).isoformat(),'rows_before':len(before),'rows_after':len(after),'added':after[-1]}
    (F/'registration.json').write_text(json.dumps(result,ensure_ascii=False,indent=1),encoding='utf8');print(result)
