"""Remove the ten unarchived captures that still hold BidAsk, after their trades-only copies are safe on D.

  remove.py check   read only: compare every original and copy with the list
  remove.py apply   needs APPROVAL.json with the same list digest; copies to D, reads back, then deletes
"""
import hashlib,json,os,shutil,sys
from datetime import datetime,timezone,timedelta
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from trades_only import HERE,LIVE,OUT,sha
import zstandard
KEEP=Path('D:/market-data-independent/trades_only_v1')
RUNS=['IMDC_R012_20261207T031401Z_6dab35f3','IMDC_R020_20261208T232156Z_3d44afa1','IMDC_R020_20261209T013226Z_4290d343','IMDC_R022_20261210T003953Z_74370e44',
      'IMDC_R022_20261211T082930Z_60e9ec83','IMDC_R036_20261214T060928Z_9b586755','IMDC_R038_20261215T060754Z_24bbfe79','IMDC_R039_20261215T145902Z_54244dbc',
      'IMDC_R043_20261217T170326Z_999323b1','IMDC_R044_20261217T231456Z_411c446f']

def items():
    out=[]
    for run in RUNS:
        m=json.loads((OUT/run/'manifest.json').read_text(encoding='utf8'));o=m['origin']
        if not all(m['checks'].values()):raise SystemExit(f'{run}: copy not verified')
        out.append({'run':run,'bytes':o['bytes'],'sha256':o['sha256'],'wal_bytes':o['wal_bytes'],'wal_sha256':o['wal_sha256'],'packed_sha256':m['packed_sha256'],'database_sha256':m['database_sha256']})
    return out
def list_digest(rows):return hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()

def original_ok(x):
    db=LIVE/x['run']/'capture.sqlite3';wal=db.with_name(db.name+'-wal')
    if db.resolve()!=db or not db.is_file():raise SystemExit(f"{x['run']}: original missing or redirected")
    active=json.loads((LIVE.parent/'metadata/active_start.json').read_text(encoding='utf8'))
    if x['run'] in json.dumps(active):raise SystemExit('active run')
    size=wal.stat().st_size if wal.exists() else 0
    if size!=x['wal_bytes'] or size and sha(wal)!=x['wal_sha256'] or sha(db)!=x['sha256']:raise SystemExit(f"{x['run']}: original changed")

def copy_ok(folder,x):
    if sha(folder/'capture.sqlite3.zst')!=x['packed_sha256']:raise SystemExit(f'{folder}: packed copy differs')
    h=hashlib.sha256()
    with (folder/'capture.sqlite3.zst').open('rb') as f,zstandard.ZstdDecompressor().stream_reader(f) as r:
        while b:=r.read(4<<20):h.update(b)
    if h.hexdigest()!=x['database_sha256']:raise SystemExit(f'{folder}: restored copy differs')

def market_closed():
    # Weekday sessions only; the holiday closure on 2026-12-25 to 12-27 is covered by the approval window.
    now=datetime.now(timezone(timedelta(hours=8)));w=APPROVAL['window'];return datetime.fromisoformat(w[0])<=now<=datetime.fromisoformat(w[1])

if __name__=='__main__':
    mode=sys.argv[1];rows=items();digest=list_digest(rows)
    if mode=='check':
        for x in rows:original_ok(x);copy_ok(OUT/x['run'],x);print(x['run'],x['bytes']+x['wal_bytes'],'ok',flush=True)
        print('list',digest,'total',sum(x['bytes']+x['wal_bytes'] for x in rows))
    elif mode=='apply':
        APPROVAL=json.loads((HERE/'APPROVAL.json').read_text(encoding='utf8'))
        if APPROVAL.get('approved') is not True or APPROVAL['list_sha256']!=digest or not market_closed():raise SystemExit('not approved for this list and time')
        for x in rows:
            run=x['run'];live=LIVE/run;receipt=KEEP/run/'REMOVED.json'
            if receipt.exists():continue
            original_ok(x);copy_ok(OUT/run,x);target=KEEP/run
            if not target.exists():
                part=KEEP/(run+'.part');part.mkdir(parents=True)
                for name in ('capture.sqlite3.zst','manifest.json'):
                    with (OUT/run/name).open('rb') as i,(part/name).open('xb') as o:shutil.copyfileobj(i,o);o.flush();os.fsync(o.fileno())
                part.rename(target)
            copy_ok(target,x);times=live.stat()
            for name in ('capture.sqlite3-wal','capture.sqlite3-shm','capture.sqlite3'):(live/name).unlink(missing_ok=True)
            # Trading Engine looks at the eight most recently changed folders, so an old one must not look new.
            os.utime(live,ns=(times.st_atime_ns,times.st_mtime_ns))
            receipt.write_text(json.dumps({**x,'removed_at':datetime.now(timezone.utc).isoformat(),'approval':APPROVAL},ensure_ascii=False,indent=1),encoding='utf8')
            print(run,'removed',flush=True)
