"""Read the trades-only copies with Trading Engine's own capture reader. Originals are opened immutable, only where the reader allows it.

  python -I -B -X utf8 engine_read.py <engine scripts folder>
"""
import json,sqlite3,sys,tempfile,time
from contextlib import closing
from datetime import datetime,timedelta
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path[:0]=[sys.argv[1],str(HERE.parents[2]/'runtime/deps')]
import zstandard
from trading_engine import collector_snapshot as engine
BIG=10**8
engine.Reader.read=lambda self,db,operation:operation() # Its 0.25 s disk budget is for live use; this test compares content.

def report(reader):
    out={}
    with reader.connection() as db:
        anchor=reader.anchor(db);out['anchor']={k:v for k,v in anchor.items() if k!='observedAt'}
        for day,code in db.execute("SELECT DISTINCT trading_date,contract FROM events WHERE kind='Tick' AND trading_date IS NOT NULL AND contract LIKE 'TMF%'").fetchall():
            rows=list(reader.partition(db,(day,code,'Tick'),anchor,limit=BIG,deadline=time.monotonic()+900))
            for kind in ('day','night'):
                mine=[r for r in rows if json.loads(r[6])['SessionKind']==kind and json.loads(r[6])['SimTrade'] is False]
                if not mine:continue
                times=[engine.wall(r[5]) for r in mine];month=json.loads(mine[0][6])['ContractMonth']
                out[f'{day} {code} {kind}']=engine.inspect_ticks(mine,anchor,code=code,month=month,official_date=day,kind=kind,start=min(times),end=max(times)+timedelta(seconds=1))
        # Some runs could not label the trading date. The Engine reads those rows through its unclassified path.
        for (code,) in db.execute("SELECT DISTINCT contract FROM events WHERE kind='Tick' AND trading_date IS NULL AND contract LIKE 'TMF%'").fetchall():
            rows=[engine.verify(r,anchor['runId']) for r in reader.partition(db,('none',code,'Tick'),anchor,limit=BIG,deadline=time.monotonic()+900,unclassified=True)]
            out[f'undated {code}']={'officialTicks':sum(r['SimTrade'] is False for r in rows),'rows':[r['EnvelopeIdentitySha256'] for r in rows]}
        reader.check_anchor(db,anchor)
    return out

ok=True
for folder in sorted((HERE/'out').iterdir()):
    m=json.loads((folder/'manifest.json').read_text(encoding='utf8'));original=Path(m['origin']['path']);closed=bool(m['runs'][0][3])
    with tempfile.TemporaryDirectory(dir=HERE) as scratch:
        copy=Path(scratch)/'capture.sqlite3'
        with (folder/'capture.sqlite3.zst').open('rb') as i,copy.open('xb') as o:zstandard.ZstdDecompressor().copy_stream(i,o)
        hold=None
        if not closed: # The reader accepts an unclosed run only as an active WAL database.
            hold=sqlite3.connect(copy);hold.execute('PRAGMA journal_mode=WAL');hold.execute('BEGIN IMMEDIATE');hold.execute('CREATE TABLE _w(x)');hold.rollback()
            hold.execute('SELECT 1 FROM runs').fetchone()
        reader=engine.Reader(copy,closed=closed,archived_source_path=original if closed else None);reader.recorded_path=original
        try:mine=report(reader)
        finally:
            if hold:hold.close()
        same='n/a (unclosed)'
        if closed and not m['origin']['wal_bytes']:
            same=report(engine.Reader(original,closed=True))==mine;ok&=same
        sessions=[k for k in mine if k!='anchor']
        print(folder.name,'sessions',len(sessions),'ticks',sum(mine[k]['officialTicks'] for k in sessions),'same as original:',same,flush=True)
print('PASS' if ok else 'FAIL');sys.exit(not ok)
