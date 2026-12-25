"""Make and verify a trades-only copy of one closed capture. Sources are read only; nothing is deleted here.

  python -I -B -X utf8 trades_only.py <run_id> [...]    write out/<run_id>/{capture.sqlite3.zst,manifest.json}
"""
import hashlib,json,shutil,sqlite3,sys,time
from collections import Counter
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'runtime/deps'))
import zstandard

HERE=Path(__file__).resolve().parent
LIVE=HERE.parents[2]/'research_live/independent_market_collector_v3/live'
OUT=HERE/'out'
COLS='id,run_id,seq,trading_date,contract,kind,received_at,exchange_at,record_json,prev_hash,event_hash'
DROP='BidAsk'

def sha(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while b:=f.read(4<<20):h.update(b)
    return h.hexdigest()

def open_ro(path,immutable):
    return closing(sqlite3.connect(Path(path).as_uri()+('?mode=ro&immutable=1' if immutable else '?mode=ro'),uri=True))

def feed(h,row):
    h.update(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode()+b'\n')

def scan(db,full):
    """Every row is checked against its own hash; full also checks the chain and sequence without a break."""
    kinds=Counter();ticks=Counter();lots=Counter();bytes_=Counter();h=hashlib.sha256()
    tail=db.execute('SELECT max(id) FROM events').fetchone()[0];previous='0'*64;last=0;tip=None
    for r in db.execute(f'SELECT {COLS} FROM events ORDER BY id'):
        if hashlib.sha256(bytes.fromhex(r[9])+r[8].encode()).hexdigest()!=r[10]:raise ValueError(f'row hash {r[0]}')
        if full:
            if r[9]!=previous or r[2]!=last+1:raise ValueError(f'chain or sequence break at {r[0]}')
            previous=r[10]
        elif r[2]<=last:raise ValueError(f'order {r[0]}')
        last=r[2];tip=r[10];kinds[r[5]]+=1;bytes_[r[5]]+=len(r[8])
        if r[5]!=DROP or r[0]==tail:feed(h,r)
        if r[5]=='Tick':
            v=json.loads(r[8]);k=f"{v['Product']} {v['TradingDate']} {v['SessionKind']} {v['SimTrade']}"
            ticks[k]+=1;lots[k]+=v['TradeVolume'] or 0
    return {'kinds':dict(kinds),'json_bytes':dict(bytes_),'ticks':dict(sorted(ticks.items())),'lots':dict(sorted(lots.items())),
            'last_sequence':last,'tip':tip,'kept_rows_sha256':h.hexdigest()}

def others(db):
    out={}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='events' ORDER BY name").fetchall():
        h=hashlib.sha256();n=0
        for r in db.execute(f'SELECT * FROM "{name}" ORDER BY rowid'):feed(h,r);n+=1
        out[name]=[n,h.hexdigest()]
    return out

def convert(run):
    began=time.monotonic();source=LIVE/run/'capture.sqlite3';folder=OUT/run;folder.mkdir(parents=True)
    wal=source.with_name('capture.sqlite3-wal');walled=wal.exists() and wal.stat().st_size>0
    origin={'path':str(source),'bytes':source.stat().st_size,'sha256':sha(source),'wal_bytes':wal.stat().st_size if walled else 0,'wal_sha256':sha(wal) if walled else None}
    db_path=source
    if walled: # Its last commits exist only in the WAL, so read a scratch copy that SQLite may recover.
        scratch=folder/'scratch';scratch.mkdir();db_path=scratch/'capture.sqlite3'
        shutil.copyfile(source,db_path);shutil.copyfile(wal,scratch/'capture.sqlite3-wal')
    target=folder/'capture.sqlite3'
    with open_ro(db_path,not walled) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('source integrity')
        before=scan(db,True);tables=others(db);runs=db.execute('SELECT * FROM runs').fetchall()
        schema=[r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE type='table'")];rest=[r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE type!='table' AND sql IS NOT NULL")]
        with closing(sqlite3.connect(target,isolation_level=None)) as new:
            new.execute('PRAGMA journal_mode=OFF');new.execute('PRAGMA synchronous=OFF');new.execute('BEGIN')
            for s in schema:new.execute(s)
            marks=','.join('?'*11);tail=db.execute('SELECT max(id) FROM events').fetchone()[0]
            # The final row stays even if it is BidAsk: readers compare it with capture_state.
            new.executemany(f'INSERT INTO events({COLS}) VALUES({marks})',db.execute(f'SELECT {COLS} FROM events WHERE kind!=? OR id=? ORDER BY id',(DROP,tail)))
            for name in tables:
                cur=db.execute(f'SELECT rowid,* FROM "{name}" ORDER BY rowid');cols=[d[0] for d in cur.description][1:]
                new.executemany(f'INSERT INTO "{name}"(rowid,{",".join(cols)}) VALUES({",".join("?"*(len(cols)+1))})',cur)
            for s in rest:new.execute(s)
            new.execute('COMMIT')
    if walled:shutil.rmtree(folder/'scratch')
    packed=folder/'capture.sqlite3.zst'
    with target.open('rb') as i,packed.open('xb') as o:zstandard.ZstdCompressor(level=10).copy_stream(i,o)
    small=sha(target);size=target.stat().st_size;target.unlink()
    # Judge only what can be restored from the packed file.
    back=folder/'restored.sqlite3'
    with packed.open('rb') as i,back.open('xb') as o:zstandard.ZstdDecompressor().copy_stream(i,o)
    if sha(back)!=small:raise ValueError('restore mismatch')
    with open_ro(back,True) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('copy integrity')
        after=scan(db,False);same=others(db)==tables
    kept=after['kinds'].pop(DROP,0);dropped=before['kinds'].get(DROP,0)-kept
    checks={'kept_rows_identical':after['kept_rows_sha256']==before['kept_rows_sha256'],'other_tables_identical':same,
            'ticks_identical':(after['ticks'],after['lots'])==(before['ticks'],before['lots']),
            'every_other_kind_kept':after['kinds']=={k:v for k,v in before['kinds'].items() if k!=DROP},
            'only_final_bidask_kept':kept<=1,'same_tip':(after['tip'],after['last_sequence'])==(before['tip'],before['last_sequence']),
            'source_unchanged':sha(source)==origin['sha256'] and (not walled or sha(wal)==origin['wal_sha256'])}
    m={'SchemaVersion':'IMDC_TRADES_ONLY_v1','CaptureRunId':run,'created_at':datetime.now(timezone.utc).isoformat(),'origin':origin,'runs':runs,
       'has_normal_closure':(source.parent/'collector_closure.json').is_file(),'before':before,'removed_bidask_rows':dropped,'kept_final_bidask_rows':kept,
       'database_bytes':size,'database_sha256':small,'packed_bytes':packed.stat().st_size,'packed_sha256':sha(packed),'checks':checks,'seconds':round(time.monotonic()-began)}
    (folder/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=1),encoding='utf8')
    back.unlink()
    print(run,'PASS' if all(checks.values()) else 'FAIL',f"{origin['bytes']/1e9:.2f} GB -> {m['packed_bytes']/1e9:.3f} GB",f"ticks {before['kinds'].get('Tick',0)} bidask {dropped}",f"{m['seconds']} s",flush=True)
    if not all(checks.values()):raise SystemExit(f'{run}: {checks}')

if __name__=='__main__':
    for run in sys.argv[1:]:convert(run)
