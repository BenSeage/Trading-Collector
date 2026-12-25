"""Judge a stored whole-night answer again with the broker's own live feed. Read-only. Prints or saves the pin.
Usage: replay.py <out.json>"""
import sys,json,hashlib,sqlite3
from pathlib import Path
F=Path(__file__).resolve().parent;W=F.parents[2];sys.path[:0]=[str(W/'maintenance/source/src'),str(W/'runtime/deps')]
import zstandard as zs
from independent_collector.common import digest,Calendar,file_sha
from independent_collector.history import verify_roundtrip,verify_files
from independent_collector.history_schema import validate_ticks,FIELDS
from independent_collector.night_plan import validate_plan
from independent_collector.night_proof import live_reference,night_proof
from independent_collector.gap_coverage import capture_partition,query_anchor,_archive
RID='ea7bb835105c42a3b73de6445a977121'
RUNS=('IMDC_R067_20261224T054652Z_7eac9686','IMDC_R068_20261224T074329Z_d7835273','IMDC_R069_20261224T081200Z_33d39e7c')
ROOT=W/'research_live/independent_market_collector_v3';M=ROOT/'metadata'
KEYS=('day','session','product','contract','month','channel','start','end')

def live(scope,runs=RUNS):
    """The same reads as the running gap scan, on the closed captures."""
    import time
    found=[]
    for run in runs:
        path=(ROOT/'live'/run/'capture.sqlite3').resolve();closure=_archive(path,Path('D:/market-data-independent/archive_imdc_v2'))
        db=sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True,isolation_level=None)
        try:
            part=capture_partition(db,scope,query_anchor(db,path,closure),time.monotonic()+120,True,[360_000])
            if part:found.append(part)
        finally:db.close()
    return found

def stored(rid=RID):
    db=sqlite3.connect((M/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True)
    p=json.loads(db.execute("select manifest from publication where id=? and state='COMMITTED'",(rid,)).fetchone()[0])
    review=json.loads(db.execute('select record from history_item_reviews where request_id=?',(rid,)).fetchone()[0]);db.close()
    folder=Path(p['final']);path=M/'calendar/versions'/p['CalendarSHA256']/'calendar.json';assert file_sha(path)==p['CalendarSHA256']
    calendar=Calendar(json.loads(path.read_bytes()));verify_files(folder,p)
    assert review['manifest_sha256']==digest(p)==file_sha(folder/'manifest.json')
    with (folder/'raw.json.zst').open('rb') as z:raw=zs.ZstdDecompressor().stream_reader(z).read(268435457)
    assert hashlib.sha256(raw).hexdigest()==p['raw_response_sha256']==review['raw_sha256']
    a=json.loads(raw);payload={k:a[k] for k in FIELDS};info,cols=validate_ticks(payload,json.loads((folder/'request.json').read_bytes()),calendar)
    res=verify_roundtrip(folder,payload,cols,dict(sha256=p['raw_response_sha256'],decoded_bytes=len(raw)),268435456,str(W/'runtime/deps'))
    assert res['AllParquetColumnsRowsEqual'] and res['Rows']==p['RowCount']
    return p,review,payload,info,cols,calendar

if __name__=='__main__':
    p,review,payload,info,cols,calendar=stored();plan=p['GapRepairPlan'];scope={k:plan[k] for k in KEYS}
    reference=live_reference(scope,live(scope),[]);judged={**plan,'reference':reference};validate_plan(judged,calendar)
    pin={'manifest':digest(p),'review':digest(review),'reference':reference,'proof':night_proof(payload,judged,partial=(info,cols))}
    Path(sys.argv[1]).write_text(json.dumps(pin),encoding='utf-8');print(json.dumps(pin,indent=1))
