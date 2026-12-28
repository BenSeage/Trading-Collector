"""Settles the stored MTX answers from their own kept responses. Usage: make_release.py <out> [day ...]
Reads the live ledger and the D archive only. No SDK, network or change to any original. Run it with the market closed.
One day at a time with a pause between days, so the live Collector keeps the disk. It stops ten minutes before a session and then writes no manifest."""
import sys,json,sqlite3,ctypes,hashlib,time
from collections import Counter
from pathlib import Path
F=Path(__file__).resolve().parent;W=F.parents[2]
sys.path[:0]=[str(F/'cand/payload/product/src'),str(W/'runtime/deps')]
from independent_collector import cli
from independent_collector.boundary import NO_NIGHT,classify
from independent_collector.common import Calendar,digest,file_sha
from independent_collector.historical_calendar import archive,YEARS
from independent_collector.history_schema import FIELDS,validate_ticks
from independent_collector.older_days import day_calendar
MINUTE=60*10**9;SCP=['session_coverage_partial'];TRADES='no_valid_two_sided_quote_observed'
CFG=json.loads((F/'cand/payload/product/operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());STAGING=Path(CFG['historical_storage_root'])/'.staging'
def need(value,*what):
    if not value:raise ValueError(what)
def spans(ids):
    out=[]
    for i in ids:
        if out and i==out[-1][1]+1:out[-1][1]=i
        else:out.append([i,i])
    return out
def response(folder,sha):
    import zstandard
    with (folder/'raw.json.zst').open('rb') as f:b=zstandard.ZstdDecompressor().stream_reader(f).read()
    need(hashlib.sha256(b).hexdigest()==sha,'raw changed',folder);return json.loads(b)
def order(day,a):
    """Which source rows stay. Only the two shapes already seen in the same TMF answers are accepted."""
    t=a['ts'];turns=[i for i in range(1,len(t)) if t[i]<t[i-1]];removed={}
    if len(turns)==1:
        # The same trades twice, slightly different. TMF's minute bars proved the first copy complete on these
        # dates. Its minutes win, the second copy only adds the minutes the first one does not have.
        n=turns[0];first,second=({v//MINUTE for v in x} for x in (t[:n],t[n:]));both=first&second
        lots=[sum(v for s,v in zip(t[a0:b0],a['volume'][a0:b0]) if s//MINUTE in both) for a0,b0 in ((0,n),(n,len(t)))]
        need(both and lots[0]>lots[1],day,'the first copy is not the fuller one',lots)
        removed={i:'ALTERNATE_OVERLAPPING_RUN' for i in range(n,len(t)) if t[i]//MINUTE in both}
        need(len(spans(sorted(removed)))==1,day,'overlap is not one block');proof=dict(overlap_minutes=len(both),overlap_lots=lots)
    else:
        need(day=='2025-09-09',day,'unknown shape');rows=list(zip(*(a[k] for k in FIELDS)));best=(0,0,[])
        def pairs(i):
            out=[]
            while True:
                k=next((k for k in range(400,0,-1) if rows[i:i+k]==rows[i+k:i+2*k]),None)
                if k is None:return i,out
                out.append((i+k,k));i+=2*k
        for s in range(turns[0]-80,turns[0]):
            end,blocks=pairs(s)
            if end-s>best[1]-best[0]:best=(s,end,blocks)
        for s,k in best[2]:removed.update({i:'SECOND_EXACT_BLOCK' for i in range(s,s+k)})
        proof=dict(blocks=len(best[2]),range=[best[0],best[1]-1])
    keep=[i for i in range(len(t)) if i not in removed]
    need(all(t[i]<=t[j] for i,j in zip(keep,keep[1:])),day,'still out of order')
    return keep,removed,dict(proof,turns=len(turns),minute_bars='NOT_CHECKED')
def one(job):
    out,rid,day,text,same=job;live=cli.effective_calendar(CFG)
    cal=archive(CFG['tmf_historical_calendar_sha256']) if int(day[:4]) in YEARS else live
    if text is None:
        folder=STAGING/rid;failure=json.loads((folder/'validation_failure.json').read_text(encoding='utf-8-sig'));meta=json.loads((folder/'request.json').read_text(encoding='utf-8-sig'))
        need(failure['reason']=='source_time_order_decreased',day,failure['reason']);sha=failure['raw_response_sha256'];a=response(folder,sha)
        keep,removed,proof=order(day,a);data={k:[a[k][i] for i in keep] for k in FIELDS};info,col=validate_ticks(data,meta,cal)
        close=classify(data,meta,cal,info,dict.fromkeys(('Verified','RawDecodedBytesSHAEqual','AllParquetColumnsRowsEqual'),True))
        need(info['SchemaIntegrity']=='VALIDATED' and not info['MissingSDKFields'] and (not info['RequiresOperatorReview'] or close['EligibleNonblockingBoundaryOnly']),day,info['ReviewReasons'],close.get('Reason'))
        import pyarrow as pa,pyarrow.parquet as pq
        col['source_row']=keep;sessions={}
        for kind in ('night','day'):
            at=[i for i,k in enumerate(col['official_session']) if k==kind];table=pa.table({k:[v[i] for i in at] for k,v in col.items()});name=f'{day}_{kind}.parquet'
            pq.write_table(table,Path(out)/name,compression='zstd');need(pq.read_table(Path(out)/name,use_threads=False).equals(table),day,'readback')
            minutes={col['ts'][i]//MINUTE for i in at}
            sessions[kind]=dict(file=name,sha256=file_sha(Path(out)/name),rows=len(at),lots=sum(col['volume'][i] for i in at),minutes=len(minutes),source_ranges=spans([keep[i] for i in at]))
        outside=[keep[i] for i,k in enumerate(col['official_session']) if not k]
        need(sum(p['rows'] for p in sessions.values())+len(outside)+len(removed)==len(a['ts']),day,'rows lost')
        return dict(id=rid,day=day,category='REPAIRED_ORDER',needs_night=False,raw_sha256=sha,failure_sha256=digest(failure),proof=proof,raw_rows=len(a['ts']),
                    removed={k:dict(rows=n,source_ranges=spans(sorted(i for i,v in removed.items() if v==k))) for k,n in Counter(removed.values()).items()},outside_session=outside,sessions=sessions)
    m=json.loads(text);a=response(Path(m['final']),m['raw_response_sha256'])
    info,_=validate_ticks(a,m,cal);need(all(info[k]==m[k] for k in ('RowCount','SessionRows','ReviewReasons','UnassignedRows')),day,'replay differs')
    close=classify(a,m,cal,info,m['RoundTripVerification']);reasons=m['ReviewReasons'];lacks=day+'/night' not in m['SessionRows'];expected='night' in m['ExpectedSessions']
    base=dict(id=rid,day=day,needs_night=expected and lacks,raw_sha256=m['raw_response_sha256'],manifest_sha256=digest(m),unassigned=m['UnassignedRows'],close=close.get('Reason'))
    if close['EligibleNonblockingBoundaryOnly']:return dict(base,category='CLOSE_ROWS')
    if expected and lacks and reasons==SCP and close['Reason']==NO_NIGHT and len(close['BoundaryExceptions'])==m['UnassignedRows']:return dict(base,category='NIGHT_ELSEWHERE')
    if sorted(m['SessionRows'])==[day+'/night'] and reasons==SCP and not m['UnassignedRows']:
        need(same,day,'TMF has day trades');return dict(base,category='DAY_CLOSED')  # neither product traded that day (D22)
    if TRADES in reasons:
        # Quotes were not supplied. The rest is judged by the times alone.
        ends=[s for s in cal.sessions if s['trading_date']==day];from independent_collector.history_schema import wall_ns
        inside=lambda t:any(wall_ns(s['begin'])<=t<=wall_ns(s['finish'])+10**8 for s in ends)
        need(all(map(inside,a['ts'])) and m['SchemaIntegrity']=='VALIDATED',day,'rows outside the hours')
        q=m['QuoteQuality']['Metrics'];return dict(base,category='TRADES_ONLY',quotes={k:q[k] for k in ('TotalRows','AllZeroQuoteRows','OneSidedQuoteRows')})
    if not expected:
        fixed=day_calendar(day,a['ts']);i2,_=validate_ticks(a,m,fixed);c2=classify(a,m,fixed,i2,m['RoundTripVerification'])
        need(not i2['RequiresOperatorReview'] or c2['EligibleNonblockingBoundaryOnly'],day,i2['ReviewReasons'],c2.get('Reason'))
        return dict(base,category='NIGHT_BEFORE_CALENDAR',session_rows=i2['SessionRows'],hours=[(s['kind'],s['start'],s['end']) for s in fixed.sessions])
    need(not lacks and reasons==SCP and m['UnassignedRows']<100 and day in ('2025-11-24','2025-12-08'),day,'not a known case',reasons,close['Reason'])
    return dict(base,category='SESSION_ONLY')  # Saturday rows of a system test, as in the same TMF answers
def quiet(now):
    """now is '<weekday> HH:MM' in Taipei, Sunday is 0. Sessions run 08:45-13:45 and 15:00-05:00."""
    day,t=now.split()
    return day=='0' or '05:05'<=t<'08:35' or '13:50'<=t<'14:50' or day=='6' and t>='05:05'
def main():
    ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1),0x4000);need(quiet(time.strftime('%w %H:%M')),'market hours')
    out=Path(sys.argv[1]).resolve();out.mkdir();days=set(sys.argv[2:])
    db=sqlite3.connect((W/'research_live/independent_market_collector_v3/metadata/jobs.sqlite3').as_uri()+'?mode=ro',uri=True)
    jobs=[(str(out),*r) for r in db.execute("""SELECT r.id,r.day,p.manifest,EXISTS(SELECT 1 FROM requests t JOIN publication q ON q.id=t.id WHERE t.product='TMF' AND t.day=r.day
        AND json_extract(q.manifest,'$.SessionRows') LIKE '%/night%' AND json_extract(q.manifest,'$.SessionRows') NOT LIKE '%/day%') FROM requests r LEFT JOIN publication p ON p.id=r.id
        WHERE r.product='MTX' AND r.day>='2024-07-29' AND (r.state='FAILED' OR json_extract(p.manifest,'$.ValidationStatus')='PARTIAL') ORDER BY r.day""") if not days or r[1] in days];db.close()
    entries={};skipped=[]
    for job in jobs:
        need(quiet(time.strftime('%w %H:%M')),'stopped before the night session',len(entries),'of',len(jobs))
        try:e=one(job);entries[e.pop('id')]=e
        except ValueError as error:skipped.append((job[2],str(error)[:300]))
        time.sleep(1)
    b=json.dumps(dict(version='IMDC-MTX-REVIEW-v1',entries=entries),ensure_ascii=False,sort_keys=True,indent=1).encode();(out/'manifest.json').write_bytes(b)
    print(len(jobs),Counter(e['category'] for e in entries.values()),'needs night',sum(e['needs_night'] for e in entries.values()));print('manifest',hashlib.sha256(b).hexdigest());print('left open',skipped)
if __name__=='__main__':main()
