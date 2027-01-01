"""Bounded, SDK-free evidence for Collector-owned capture gaps."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
import hashlib
import sqlite3
import shutil
import tempfile
import time

from .relocation import capture_path,binding_matches
from .common import Calendar, TPE, aware, canonical, digest, file_sha, load, stamp
from .boundary import POLICY as HCB
from .history_schema import wall_ns
from .night_proof import HISTORY_ONLY, live_reference

POLICY = 'IMDC_CAPTURE_COVERAGE_v1'
CLOCK_TICK = 10**9
BLOCK_FLAGS = {'collector_sequence_gap','exchange_timestamp_out_of_order','wall_clock_step_detected','normalization_failed_raw_only'}
CLOCK_FLAG = 'wall_clock_step_detected'
PAGE = 32
MIN_PAGE = 8
# Review scope is exchange-time history only. Keep all raw quality flags.
DAY_REVIEW = {'database': 'b0ebfbc9-a33f-4e53-b521-5b6b806629e8', 'proof_sha256': '636d1f6933965661c1e1731effb097d3132aad159a736efee96b3236eb164be9', 'run': 'IMDC_R036_20261214T045813Z_00b8fca4', 'sequence': 113662, 'tick_count': 11353, 'tick_sha256': '218e8353b83a24eae85423270a6e889f28564a67a2d2d23db9ad05eba8cbf1ad', 'tip': '1fe023d4a0025c1212732c09238dd6a731f2b3b646a5b23399dba8ec5faa115d', 'verdict': 'VERIFIED_EXCHANGE_HISTORY_ONLY', 'scope': {'channel': 'Tick', 'contract': 'TMFL6', 'day': '2026-12-14', 'end': '2026-12-14T13:45:00+08:00', 'month': '202612', 'product': 'TMF', 'session': 'day', 'start': '2026-12-14T08:45:00+08:00'}, 'clock': 'wall_clock_step_detected', 'request': 'a7939bffeb9742b08b7169e703634723', 'raw': 'e596e52f82f82b217ca15abb45c442c4723cda540bdb0b2fc49f47e326794a64', 'manifest': '926ef2ff7de635d89ddde3fa8f3af87629a0cfcfcf0e0e1aa115e2d7ef990112', 'pairs': {'14c67e7a2fd492b6eb6bbae8e8866eb4d78512f1164a7d9bbef213089f1969e0': ('15583803665f5d649bbfbdf6f51a60ad0fd3a825307b07803ec97c9bb1c4d890', [238393, 308374]), 'fdb78a207e740a6a0d374e0263b420b846ebe4c5abbea99670562907d8d35caf': ('c592a1a0a748353515568f9c67bd0785ccd1848cce43dcbaf8e6b3063c59a759', [308424, 308427]), '0d5ba3807e1296fc14328e13d572b5b2927a0f63c7190fdd2b3cb6de09d35347': ('bfaec4af2add1f377faa8ce4ea69faf2d3544bc54c2d4528b8b925c0d942d260', [350709, 351365]), 'ab6d80278bbe90f32776b9ada1d20cd63db2aa1797be5419cf5cf282f9932288': ('c45af87626118bdaf78100dc192e3f3c1becea063462a4d6bb7b1c89caa20766', [370174, 370238])}, 'clock_count': 7051}
MAX_TICKS = 220_000
MAX_SCAN_TICKS = 360_000
ROWS = 'id,run_id,seq,exchange_at,received_at,record_json,prev_hash,event_hash'
PARTITION = 'FROM events INDEXED BY partition_events WHERE trading_date=? AND contract=? AND kind=? AND id>? AND id<=?'


def session_scope(calendar, now):
    if not calendar.first <= now <= calendar.last:
        return []
    uncertain = getattr(calendar, 'uncertain_after', None)
    if uncertain and now >= uncertain:
        return []
    market = calendar.resolve(now)
    ended = [r for r in calendar.sessions if r['finish'] <= now and r is not market]
    target = [market, *reversed(ended[-2:])] if market else list(reversed(ended[-3:]))
    return [r for r in target if r]


def front_month(calendar, session):
    """The TMF month traded in a session: the first one that has not expired when it begins."""
    return next((month for s in calendar.sessions if s['begin']>=session['begin'] for month in s.get('end_by_contract_month',())),None)


def fully_read(sessions, runs, examined, unread):
    """Nights for which every Collector run that may have listened was read in this scan."""
    import re
    began=sorted((datetime.strptime(m[1],'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc),run)
                 for run in runs if (m:=re.search(r'_([0-9]{8}T[0-9]{6}Z)_',run)))
    result=[]
    for index,session in enumerate(sessions):
        # One run ends before the next begins. The oldest listed run must reach back before the night.
        if (session['kind']=='night' and index not in unread and len(began)==len(runs) and began and began[0][0]<=session['begin']
                and all(run in examined for i,(start,run) in enumerate(began)
                        if start<=session['finish'] and (i+1==len(began) or began[i+1][0]>=session['begin']))):
            result.append(index)
    return result


def cue(session, product, code, month, channel):
    end = session.get('end_by_contract_month',{}).get(month,session['end'])
    if month in session.get('excluded_contract_months',[]):
        return None
    return {'day':session['trading_date'],'session':session['kind'],'product':product,'contract':code,'month':month,
            'channel':channel,'start':session['start'],'end':end}


class _PageDeadline(TimeoutError):
    pass


def read_query(db, statement, args=(), *, scan_deadline=None):
    deadline=time.monotonic()+.05
    if scan_deadline is not None:deadline=min(deadline,scan_deadline)
    cancelled=False
    def check():
        nonlocal cancelled
        cancelled=time.monotonic()>=deadline
        return int(cancelled)
    db.set_progress_handler(check,200)
    try:
        rows=db.execute(statement,args).fetchall()
    except sqlite3.OperationalError as error:
        if scan_deadline is not None and cancelled and error.sqlite_errorcode==sqlite3.SQLITE_INTERRUPT:
            raise _PageDeadline('capture_read_deadline') from error
        raise
    finally:
        db.set_progress_handler(None,0)
    if time.monotonic()>=deadline:
        if scan_deadline is not None:raise _PageDeadline('capture_read_deadline')
        raise TimeoutError('capture_read_deadline')
    return rows


def unpack(row, run):
    rid, owner, sequence, exchange, received, body, previous, sha = row
    if owner!=run or hashlib.sha256(bytes.fromhex(previous)+body.encode()).hexdigest()!=sha:
        raise ValueError('capture_gap_source_hash')
    import json
    event=json.loads(body)
    if (event['CaptureRunId'],event['LocalEventSequence'],event['ExchangeTimestamp'],event['ReceivedAtUtc'])!=(run,sequence,exchange,received):
        raise ValueError('capture_gap_source_identity')
    return event


def query_anchor(db, path, closed_proof, *, original_path=None):
    import json
    db.execute('BEGIN')
    try:
        runs=read_query(db,'SELECT run_id,mode,started_at,closed_at FROM runs LIMIT 2')
        if len(runs)!=1 or runs[0][1]!='live':
            raise ValueError('capture_scope')
        run,_,opened,closed=runs[0]
        binding=json.loads(read_query(db,"SELECT details FROM diagnostics WHERE run_id=? AND kind='database_binding' LIMIT 1",(run,))[0][0])
        state=json.loads(read_query(db,'SELECT state_json FROM capture_state WHERE run_id=?',(run,))[0][0])
        triggers=read_query(db,"SELECT name,sql FROM sqlite_master WHERE type='trigger' AND name IN ('events_no_update','events_no_delete')")
        tip,=read_query(db,f'SELECT {ROWS} FROM events ORDER BY id DESC LIMIT 1')
    finally:
        db.rollback()
    if (binding['CaptureRunId']!=run or not binding_matches(binding,original_path or path)
            or len(triggers)!=2 or any('append_only_capture' not in sql for _,sql in triggers)
            or (tip[2],tip[-1])!=(state['last_sequence'],state['tip'])):
        raise ValueError('capture_prefix_changed')
    unpack(tip,run)
    if closed_proof and (not closed or closed_proof['CaptureRunId']!=run or closed_proof['DatabaseId']!=binding['DatabaseId']):
        raise ValueError('capture_closure_identity')
    if not closed_proof and closed:
        raise ValueError('capture_close_pending_review')
    return dict(run=run,database=binding['DatabaseId'],rowid=tip[0],sequence=tip[2],tip=tip[-1],opened=opened,closed=closed,
                path=str(path),closure_verified=bool(closed_proof))


def accepted_trade(event, scope):
    if event['SimTrade'] is True:
        return None
    if (event['SimTrade'] is not False or event['DataMode']!='live' or event['QuoteType']!='Tick'
            or (event['ContractCode'],event['ContractMonth'],event['TradingDate'],event['SessionKind'])!=(
                scope['contract'],scope['month'],scope['day'],scope['session'])):
        raise ValueError('capture_trade_month_or_session')
    ts=wall_ns(aware(event['ExchangeTimestamp']))
    if not wall_ns(aware(scope['start']))<=ts<=wall_ns(aware(scope['end'])):
        raise ValueError('capture_trade_outside_session')
    p,v,total,k=map(event.get,('TradePrice','TradeVolume','TotalVolume','TickType'))
    if type(p) not in (int,float) or not (0<p<float('inf') and p==int(p)) or type(v) is not int or v<=0 or type(total) is not int or total<v or type(k) is not int:
        raise ValueError('capture_trade_fields')
    return (ts,int(p),v,k,total,event['LocalEventSequence'],event['ReceivedAtUtc'])


def capture_partition(db, scope, anchor, deadline, stitch, budget, *, check_writer=None, progress=None):
    key=(scope['day'],scope['contract'],scope['channel'])
    after=0; trades=[];warn=clock=False
    first=last=None
    for label,order in (() if stitch else (('first','ASC'),('last','DESC'))):
        hits=read_query(db,f'SELECT {ROWS} {PARTITION} ORDER BY id {order} LIMIT 16',(*key,0,anchor['rowid']))
        event=next(((row,e) for row in hits if (e:=unpack(row,anchor['run']))['SimTrade'] is False
                    and e['SessionKind']==scope['session']),None)
        if event:
            row,e=event
            ref={'exchange_at':row[3],'received_at':row[4],'sequence':row[2],'event_sha':row[-1]}
            if label=='first':first=ref
            else:last=ref
    if scope['channel']=='Tick' and stitch:
        seen=0
        # Captured rows are append-only, so a later scan of the same database continues after the last row it read.
        mark=None if progress is None else (anchor['database'],digest(scope))
        kept=progress.get(mark) if mark else None
        if kept and read_query(db,'SELECT event_hash FROM events WHERE id=?',(kept['after'],))==[(kept['tip'],)]:
            after,seen,trades,warn,clock,first,tail=(kept[k] for k in ('after','seen','trades','warn','clock','first','tail'))
        proof=DAY_REVIEW
        reviewed=(scope==proof['scope'] and anchor['run']==proof['run'] and anchor['database']==proof['database'])
        if reviewed:
            mark=None  # Its exact replay hashes every row.
            seq=proof['sequence']
            if anchor['sequence']<seq or read_query(db,'SELECT run_id,seq,event_hash FROM events WHERE id=?',(seq,))!=[(proof['run'],seq,proof['tip'])]:
                raise ValueError('clock_review_tip_unavailable')
            original=hashlib.sha256()
            marked=0
        page=PAGE
        while True:
            if check_writer:check_writer()
            if time.monotonic()>=deadline:
                raise TimeoutError('capture_partition_budget')
            try:
                batch=read_query(db,f'SELECT {ROWS} {PARTITION} ORDER BY id LIMIT ?',
                                 (*key,after,anchor['rowid'],page),scan_deadline=deadline)
            except _PageDeadline:
                if time.monotonic()>=deadline:raise TimeoutError('capture_partition_budget')
                if page<=MIN_PAGE:raise
                # Same anchor and cursor. No failed-page rows enter the result or debit.
                page//=2
                continue
            page=PAGE
            if not batch:break
            budget[0]-=len(batch)
            if budget[0]<0:raise ValueError('capture_tick_limit')
            found=[]
            for row in batch:
                event=unpack(row,anchor['run'])
                # A partition can contain both Friday night and Monday day.
                if event.get('SessionKind') in ('day','night') and event['SessionKind']!=scope['session']:
                    continue
                seen+=1
                if seen>MAX_TICKS:raise ValueError('capture_tick_limit')
                tick=accepted_trade(event,scope)
                if tick:
                    if not trades and not found:
                        first={'exchange_at':row[3],'received_at':row[4],'sequence':row[2],'event_sha':row[-1]}
                    tail=row
                    blocked=BLOCK_FLAGS.intersection(event['DataQualityFlags'])
                    if reviewed:
                        if row[2]>seq:
                            raise ValueError('unreviewed_day_tail')
                        original.update(row[5].encode()+b'\n')
                        if proof['clock'] in blocked:
                            marked+=1
                            blocked.remove(proof['clock'])
                    if blocked-{CLOCK_FLAG}:warn=True
                    if CLOCK_FLAG in blocked:clock=True
                    found.append(tick)
            trades.extend(found)
            after=batch[-1][0]
            if mark:progress[mark]=dict(after=after,tip=batch[-1][-1],seen=seen,trades=trades,warn=warn,clock=clock,
                                        first=first,tail=tail if trades else None)
            time.sleep(.001)
        if reviewed and (original.hexdigest()!=proof['tick_sha256'] or len(trades)!=proof['tick_count'] or marked!=proof['clock_count']):
            raise ValueError('clock_review_partition_mismatch')
        if trades:last={'exchange_at':tail[3],'received_at':tail[4],'sequence':tail[2],'event_sha':tail[-1]}
    if not first or not last:return None
    closing=closing_rows(db,scope,anchor,tail[0]) if trades and (scope['product'],scope['session'])==('TMF','night') else []
    return {'first':first,'last':last,'trades':trades,'warn':warn or clock,'clock_only':clock and not warn,
            'anchor':anchor,'closing':closing}


def closing_rows(db,scope,anchor,after):
    """Trades of the closing auction are stamped just after the session and carry no trading date."""
    end=wall_ns(aware(scope['end']));result=[]
    for row in read_query(db,f'''SELECT {ROWS} FROM events INDEXED BY partition_events WHERE trading_date IS NULL
            AND contract=? AND kind='Tick' AND id>? AND id<=? ORDER BY id LIMIT 64''',(scope['contract'],after,anchor['rowid'])):
        event=unpack(row,anchor['run']);ts=wall_ns(aware(event['ExchangeTimestamp']))
        if not end<ts<=end+HCB['MaxOffsetNs']:break
        if event['SimTrade'] is not False:continue
        result.append((ts,int(event['TradePrice']),event['TradeVolume'],event['TickType'],event['TotalVolume'],
                       event['LocalEventSequence'],event['ReceivedAtUtc']))
    return result


def _archive(path, archive_root):
    receipt=path.with_name('collector_closure.json')
    if not receipt.is_file():return None
    closed=load(receipt,262144)
    if closed.get('unknown_tail') is not False or closed.get('writer_closed') is not True or not closed.get('capture',{}).get('complete'):
        raise ValueError('capture_unknown_tail')
    wal=path.with_name('capture.sqlite3-wal')
    if wal.exists() and wal.stat().st_size:raise ValueError('closed_capture_wal_nonempty')
    manifest=archive_root/path.parent.name/'manifest.json'
    if manifest.is_file():
        a=load(manifest,262144);archive_closed=sealed_archive(a,path)
        if (a['ClosureProof']!=closed or a['OriginalBytes']!=path.stat().st_size):
            raise ValueError('archive_binding_mismatch')
        # Memoize this check in the background worker for unchanged sealed files.
        cached_hash(path,a['OriginalSHA256'])
        closed=archive_closed
    return closed


def sealed_archive(manifest,original_path):
    verify=manifest['RoundTripVerification'];original=manifest['OriginalVerification'];closed=manifest['ClosureProof']
    binding=manifest['CollectorSource']
    if (manifest['SchemaVersion']!='IMDC_REVERSIBLE_SQLITE_ZSTD_v1' or closed['unknown_tail'] is not False
            or closed['writer_closed'] is not True or closed.get('capture',{}).get('complete') is not True
            or binding['DatabaseId']!=closed['DatabaseId'] or binding['CaptureRunId']!=closed['CaptureRunId']
            or not binding_matches(binding,original_path) or not original['FIFO'] or not original['HashChain']
            or not verify['ExactSQLiteBytesRestored'] or not verify['SQLiteAndFIFOAndHashChainVerified']
            or manifest['OriginalSHA256']!=verify['RestoredSHA256'] or verify['Rows']!=original['Rows']):
        raise ValueError('archive_integrity_unqualified')
    return {**closed,'ArchiveSHA256':manifest['CompressedSHA256'],'ArchiveTip':original['Tip']}


def restore_archived_copy(cfg,manifest,compressed,destination,deadline,*,check_writer=None):
    """Restore a D-only archive to isolated scratch. Canonical archives stay read-only."""
    from .history import _deps
    expected=manifest['OriginalBytes']
    if type(expected) is not int or not 0<expected<=8*1024**3 or shutil.disk_usage(destination.parent).free<100*1024**3+expected:
        raise ValueError('archive_restore_capacity_guard')
    def blocks(file):
        while block:=file.read(1024**2):
            if check_writer:check_writer()
            if time.monotonic()>=deadline:raise TimeoutError('archive_restore_deadline')
            yield block
    with compressed.open('rb') as file:
        check=hashlib.sha256()
        for block in blocks(file):check.update(block)
        if check.hexdigest()!=manifest['CompressedSHA256']:raise ValueError('archive_compressed_hash')
        file.seek(0)
        zstd=_deps(cfg.get('dependency_path'))
        with zstd.ZstdDecompressor().stream_reader(file) as decompressed,destination.open('xb') as target:
            check=hashlib.sha256();total=0
            for block in blocks(decompressed):
                total+=len(block)
                if total>expected:raise ValueError('archive_restore_size')
                target.write(block);check.update(block)
            if total!=expected or check.hexdigest()!=manifest['OriginalSHA256']:raise ValueError('archive_restored_hash')


_hash_cache={}
def cached_hash(path, expected):
    st=path.stat();key=(str(path),st.st_size,st.st_mtime_ns,expected)
    if key not in _hash_cache:
        if file_sha(path)!=expected:raise ValueError('capture_closed_SHA_mismatch')
        if len(_hash_cache)>=32:_hash_cache.clear()
        _hash_cache[key]=True


def anchors(records, count=12):
    return [list(t[:5]) for t in records[:count]]


def collect_trades(scope, sources):
    """Group identical proven cumulative positions across sources, never dedup by price/time."""
    points={};warnings=[];segments=[]
    for source in sources:
        rows=source['trades']
        if not rows:continue
        if source['warn'] or any(a[0]>b[0] or a[4]>=b[4] or b[4]-b[2]<a[4] for a,b in zip(rows,rows[1:])):
            warnings.append('tick_source_order_or_gap_unknown')
            continue
        begin=0
        for i,(a,b) in enumerate(zip(rows,rows[1:]),1):
            if b[4]-b[2]!=a[4]:
                segments.append((rows[begin:i],source['anchor']))
                begin=i
        segments.append((rows[begin:],source['anchor']))
        for item in rows:
            existing=points.setdefault(item[4],item[:5])
            if existing!=item[:5]:warnings.append('overlap_conflict')
    spans=[]
    for rows,anchor in segments:
        spans.append({'first':rows[0][0],'last':rows[-1][0],
                     'first_total':rows[0][4],'last_total':rows[-1][4],
                     'start_sequence':rows[0][5],'end_sequence':rows[-1][5],
                     'first_received_at':rows[0][6],'last_received_at':rows[-1][6],
                     'database':anchor['database'],'run':anchor['run'],'anchor_tip':anchor['tip'],
                     'start_overlap':anchors(rows),'end_overlap':anchors(rows[-12:]),
                     'kind':'native_capture_cumulative_segment'})
    if warnings:
        return spans,[],sorted(set(warnings))
    ordered=sorted(points.values(),key=lambda row:row[4])
    if any(a[0]>b[0] or b[4]-b[2]<a[4] for a,b in zip(ordered,ordered[1:])):
        return spans,[],['overlap_conflict']
    gaps=[]
    for i,(a,b) in enumerate(zip(ordered,ordered[1:])):
        missing=b[4]-b[2]-a[4]
        if missing>0:
            left=ordered[max(0,i-11):i+1];right=ordered[i+1:i+13]
            # Require contiguous overlap windows on both sides and boundary trades
            # in strictly different exchange seconds to avoid ambiguous endpoints.
            qualified=all(z[4]-z[2]==x[4] for side in (left,right) for x,z in zip(side,side[1:]))
            target={'left':a[0],'right':b[0],'missing_volume':missing,
                    'left_overlap':[list(v) for v in left],'right_overlap':[list(v) for v in right]}
            target['source_anchors']=[{k:span[k] for k in ('database','run','anchor_tip','start_sequence','end_sequence')}
                                      for span in spans if any(span['first_total']<=total<=span['last_total']
                                                              for total in (a[4],b[4]))]
            target['id']=digest([scope['day'],scope['session'],scope['contract'],a[:5],b[:5]])
            target['reason']='paired_cumulative_gap' if qualified else 'overlap_guard_unqualified'
            gaps.append(target)
    if ordered and ordered[0][4]!=ordered[0][2]:
        gaps.insert(0,{'left':wall_ns(aware(scope['start'])),'right':ordered[0][0],
                       'missing_volume':ordered[0][4]-ordered[0][2],'reason':'missing_session_open_anchor'})
    if not ordered:
        warnings.append('no_qualified_tick_evidence')
    return spans,gaps,warnings


def requests_for(row, priority):
    """RangeTime repairs whose two anchors lie on one civil day, day or night.

    The supplier files a night under the civil date it ends on. A second plan asks
    for the civil date of the trades, and only runs once the first one has failed.
    Neither answer counts without the overlap and lot proof."""
    from datetime import timezone
    def civil(ns):return datetime.fromtimestamp(ns//CLOCK_TICK,timezone.utc).date().isoformat()
    scope=row['scope']
    if row['quality']!='observed_prefix' or scope['product']!='TMF' or scope['channel']!='Tick':
        return []
    plans=[{**scope,**g,'priority':priority,'requested_contract':scope['contract'],
             'query_type':'RangeTime',
             'time_start':datetime.fromtimestamp(max(wall_ns(aware(scope['start']))//CLOCK_TICK,g['left_overlap'][0][0]//CLOCK_TICK-1),timezone.utc).strftime('%H:%M:%S'),
             'time_end':datetime.fromtimestamp(min(wall_ns(aware(scope['end']))//CLOCK_TICK,g['right_overlap'][-1][0]//CLOCK_TICK+1),timezone.utc).strftime('%H:%M:%S')}
            for g in row['gaps'] if g['reason']=='paired_cumulative_gap'
            and g['left']//CLOCK_TICK<g['right']//CLOCK_TICK
            and len(g['left_overlap'])>=3 and len(g['right_overlap'])>=3
            and g['left_overlap'][0][0]<g['left_overlap'][-1][0]
            and g['right_overlap'][0][0]<g['right_overlap'][-1][0]
            and civil(g['left_overlap'][0][0])==civil(g['right_overlap'][-1][0])
            and (scope['session']=='night' or civil(g['left'])==scope['day'])]
    if scope['session']=='day':return plans
    result=[];ends=aware(scope['end']).astimezone(TPE).date().isoformat()
    for p in plans:
        day=civil(p['left'])
        result.append({**p,'civil_date':day,'query_date':ends})
        if day!=ends:
            result.append({**p,'civil_date':day,'query_date':day,'gap_id':p['id'],'id':digest([p['id'],'civil_date'])})
    return result


def observe(cfg, calendar, now, active_path, recent, contracts, history, published, *, check_writer=None, progress=None):
    """Return a bounded metadata index. Only the Service publishes the result."""
    started=time.monotonic();deadline=started+55
    sessions=session_scope(calendar,now)
    rows={};reviews=[]
    if not sessions:
        return {'policy':POLICY,'observed_at':stamp(),'state':'CALENDAR_UNKNOWN','rows':[],'candidates':[]}
    root=Path(cfg['live_storage_root']).resolve();archive=Path(cfg['archive_root']).resolve()
    active=Path(active_path).resolve()
    sources=defaultdict(list);breaks=[];budget=[MAX_SCAN_TICKS];listening=defaultdict(list);heard=defaultdict(set);examined=set();unread=set()
    scope_start=min(s['begin'] for s in sessions)
    choices=[active]
    for candidate in recent[:12]:
        path=capture_path(candidate).resolve()
        if path!=active and path.is_relative_to(root) and path.name=='capture.sqlite3':
            choices.append(path)
    restored_count=0
    for path in dict.fromkeys(choices):
        if check_writer:check_writer()
        if time.monotonic()>=deadline:
            reviews.append({'reason':'coverage_worker_deadline'});break
        scratch=None
        try:
            if path!=active and path.with_name('collector_closure.json').is_file():
                ended=load(path.with_name('collector_closure.json'),262144)['ClosedAt']
                if aware(ended)<scope_start:examined.add(path.parent.name);continue
            if not path.is_relative_to(root):continue
            original_path=path
            closure=_archive(path,archive) if path!=active and path.is_file() else None
            if not path.is_file():
                folder=archive/path.parent.name
                if path==active or restored_count or not (folder/'manifest.json').is_file():
                    reviews.append({'source':path.parent.name,'reason':'source_copy_unavailable'});continue
                verified=load(folder/'manifest.json',262144)
                closure=sealed_archive(verified,original_path)
                if aware(closure['ClosedAt'])<scope_start:examined.add(path.parent.name);continue
                restored_count+=1
                scratch_root=Path(cfg['historical_storage_root']).resolve()
                if scratch_root.drive and scratch_root.drive.casefold()==original_path.drive.casefold():
                    raise ValueError('archive_restore_requires_history_volume')
                scratch=tempfile.TemporaryDirectory(prefix='.imdc-gap-restore-',dir=scratch_root)
                path=Path(scratch.name)/'capture.sqlite3'
                restore_archived_copy(cfg,verified,folder/'capture.sqlite3.zst',path,deadline,check_writer=check_writer)
            if path!=active and not closure:raise ValueError('unsealed_previous_capture')
            sidecars=all(path.with_name(path.name+s).is_file() for s in ('-wal','-shm'))
            if not closure and not sidecars:raise ValueError('active_wal_sidecars_missing')
            uri=path.as_uri()+('?mode=ro&immutable=1' if closure else '?mode=ro')
            with closing(sqlite3.connect(uri,uri=True,timeout=0,isolation_level=None)) as db:
                db.execute('PRAGMA query_only=ON')
                anchor=query_anchor(db,path,closure,original_path=original_path)
                catalog_path=original_path.with_name('actual_contract_catalog.json')
                catalog=load(catalog_path,262144) if catalog_path.is_file() else contracts if path==active else archive_catalog(db,anchor)
                stamped=list(catalog.items())[:24]
                if scratch:anchor['path']=str(archive/original_path.parent.name/'capture.sqlite3.zst')
                if closure and closure.get('ArchiveTip') and closure['ArchiveTip']!=anchor['tip']:
                    raise ValueError('sealed_capture_tip_changed')
                if aware(anchor['opened'])>max(s['finish'] for s in sessions):examined.add(anchor['run']);continue
                connection_events=read_query(db,f"""SELECT {ROWS} FROM events INDEXED BY partition_events
                    WHERE trading_date IS NULL AND contract IS NULL AND kind='Connection' AND id<=?
                    ORDER BY id LIMIT 257""",(anchor['rowid'],))
                pending=None
                for event_row in connection_events[:256]:
                    event=unpack(event_row,anchor['run'])
                    event_code=event['RawPayload'].get('event_code')
                    if event_code in (1,2,12) and not pending:pending=event_row[4]
                    if event_code in (0,13) and pending:
                        breaks.append({'from':pending,'to':event_row[4],'reason':'SDK_disconnect','run':anchor['run']})
                        pending=None
                if pending:breaks.append({'from':pending,'to':anchor['closed'] or now.isoformat(),'reason':'SDK_disconnect','run':anchor['run']})
                if len(connection_events)>256:reviews.append({'source':anchor['run'],'reason':'connection_record_limit'})
                names=[];opened_in=[]
                for index,session in enumerate(sessions):
                    if session['finish']<aware(anchor['opened']) or anchor['closed'] and session['begin']>aware(anchor['closed']):continue
                    opened_in.append(index)
                    for code,info in stamped:
                        product=info.get('Product');month=info.get('ContractMonth')
                        if product not in ('TMF','TX','MTX') or not month or code.endswith(('R1','R2')):continue
                        for kind in cfg['live_channels']:
                            target=cue(session,product,code,month,kind)
                            if not target:continue
                            name=(index,product,code,month,kind);rows.setdefault(name,target);names.append((name,target))
                # Quote edges are a few indexed rows. Of the full Tick reads, only TMF can be repaired.
                names.sort(key=lambda item:(item[0][4]=='Tick',item[0][1]!='TMF',item[0][0]))
                for name,target in names:
                    try:
                        if check_writer:check_writer()
                        subset=capture_partition(db,target,anchor,deadline,name[4]=='Tick',budget,check_writer=check_writer,
                                                 progress=progress if name[1]=='TMF' else None)
                        if subset:sources[name].append(subset)
                        if name[4]=='Tick':heard[name[0],anchor['run']].add(name[1])
                    except (sqlite3.Error,OSError,ValueError,KeyError,TimeoutError) as error:
                        reviews.append({'source':anchor['run'],'scope':list(name),'reason':str(error)[:120]})
                again=read_query(db,'SELECT run_id,seq,event_hash FROM events WHERE id=?',(anchor['rowid'],))
                if again!=[(anchor['run'],anchor['sequence'],anchor['tip'])]:
                    for name in sources:sources[name]=[s for s in sources[name] if s['anchor']['run']!=anchor['run']]
                    raise ValueError('capture_prefix_lost')
                examined.add(anchor['run'])
                unread.update(index for index in opened_in if 'TMF' not in heard[index,anchor['run']])
                for index,session in enumerate(sessions):
                    if (session['kind']=='day' and session['finish']<=now and aware(anchor['opened'])<=session['begin']
                            and (not anchor['closed'] or aware(anchor['closed'])>=session['finish'])
                            and heard[index,anchor['run']]=={'TMF','TX','MTX'}):listening[index].append(anchor['run'])
        except (sqlite3.Error,OSError,ValueError,KeyError,IndexError,TimeoutError) as error:
            reviews.append({'source':path.parent.name,'reason':str(error)[:120]})
        finally:
            if scratch:scratch.cleanup()
    for index,session in enumerate(sessions):
        for code,info in contracts.items():
            if info.get('Product') not in ('TMF','TX','MTX') or not info.get('ContractMonth') or code.endswith(('R1','R2')):continue
            # Use actual recorded month when available. A current catalog cannot
            # identify a prior session with no evidence of that contract.
            for kind in cfg['live_channels']:
                if any(k[0]==index and k[1]==info['Product'] and k[4]==kind for k in rows):continue
                if index>0:continue
                target=cue(session,info['Product'],code,info['ContractMonth'],kind)
                if target:rows.setdefault((index,target['product'],code,target['month'],kind),target)
    if progress is not None:
        # Keep only what the next scan can use.
        current={digest(scope) for scope in rows.values()}
        for mark in [m for m in progress if m[1] not in current]:del progress[mark]
    unheard={}
    complete=fully_read(sessions,[capture_path(p).parent.name for p in dict.fromkeys(choices)],examined,unread)
    for index in complete:
        session=sessions[index];month=front_month(calendar,session)
        if (session['finish']>now or not month or 'Tick' not in cfg['live_channels']
                or any(found for name,found in sources.items() if name[0]==index and name[1]=='TMF' and name[4]=='Tick')):continue
        code='TMF'+'ABCDEFGHIJKL'[int(month[4:])-1]+month[3]
        target=cue(session,'TMF',code,month,'Tick')
        if target:
            name=(index,'TMF',code,month,'Tick');rows.setdefault(name,target)
            unheard[name]=dict(basis=HISTORY_ONLY,volume=0,close_observed=False,spans=[])
    output=[];candidates=[]
    for name,scope in sorted(rows.items()):
        if check_writer:check_writer()
        found=sources[name]
        intervals=[{'first':s['first'],'last':s['last'],'anchor':s['anchor']} for s in found]
        spans,gaps,uncertain=collect_trades(scope,found) if scope['channel']=='Tick' else ([],[],[])
        if len(gaps)>32 or len(spans)>32:
            uncertain.append('coverage_segment_limit')
            spans=spans[:32];gaps=gaps[:32]
        for entry in reviews:
            if entry.get('scope')==list(name):uncertain.append('source_proof_unavailable')
        ready={p['id']:p for p in published if p.get('coverage_verified') is True
               and (p.get('contract'),p.get('month'),p.get('day'),p.get('session'))==
                   (scope['contract'],scope['month'],scope['day'],scope['session']) and published_source_valid(cfg,p['source'])}
        if scope['channel']=='Tick' and scope['product']=='TMF' and not uncertain:
            for gap in gaps:
                if gap.get('id') and gap['id'] not in ready:
                    proof=local_history_gap(cfg,scope,gap,history)
                    if proof:ready[gap['id']]=proof
                    elif scope==DAY_REVIEW['scope'] and gap['id'] in DAY_REVIEW['pairs']:
                        uncertain.append('reviewed_local_range_unavailable')
        repaired=[{**g,'verified_source':ready[g['id']]['source']} for g in gaps if g.get('id') in ready]
        # A failed rescan cannot reconstruct the two anchors. Display the exact
        # committed repair independently. Do not recreate live coverage or jobs.
        if ('source_proof_unavailable' in uncertain and
                (scope['product'],scope['channel'])==('TMF','Tick')):
            seen={r['id'] for r in repaired}
            for manifest in history:
                plan=manifest.get('GapRepairPlan',{})
                key=plan.get('gap_id',plan.get('id'))
                if (key in seen or key not in ready or plan.get('query_type')!='RangeTime'
                        or any(plan.get(k)!=v for k,v in scope.items())):continue
                source=ready[key]['source']
                proof=manifest.get('GapCoverageProof',{})
                if (manifest['request_id']!=source['request_id'] or proof.get('coverage_verified') is not True
                        or proof['gap_id']!=plan['id'] or proof['source_rows']!=source['source_rows']
                        or manifest['ContractVerified'] is not True or manifest['ActualContract']!=scope['contract']
                        or manifest['ActualDeliveryMonth']!=scope['month'] or manifest['OfficialTradingDate']!=scope['day']
                        or (proof['left'],proof['right'],proof['gap_volume'])!=(plan['left'],plan['right'],plan['missing_volume'])):
                    continue
                try:cached_hash(Path(source['folder'])/'manifest.json',digest(manifest))
                except (OSError,ValueError) as error:
                    reviews.append({'source':source['request_id'],'scope':list(name),'reason':'range_manifest_'+type(error).__name__})
                    continue
                seen.add(key)
                repaired.append(dict(id=key,left=plan['left'],right=plan['right'],missing_volume=plan['missing_volume'],
                                     reason='committed_range_during_incomplete_scan',verified_source=source))
        gaps=[g for g in gaps if g.get('id') not in ready]
        available=[{'request_id':m.get('request_id'),'kind':m.get('ContractType'),
                    'exact_month_verified':m.get('ContractVerified') is True and m.get('ActualContract')==scope['contract'],
                    'completeness':m.get('SourceCompleteness','UNKNOWN')}
                   for m in history if m.get('OfficialTradingDate')==scope['day']
                   and m.get('GapRepairPlan',{}).get('session',scope['session'])==scope['session']]
        continuity=sorted((v['anchor'] for v in found),key=lambda a:aware(a['opened']))
        start,end=aware(scope['start']),aware(scope['end'])
        offline=[{'from':a['closed'],'to':b['opened'],'reason':'collector_offline'}
                 for a,b in zip(continuity,continuity[1:]) if a['closed'] and start<aware(a['closed'])<aware(b['opened'])<end]
        if continuity and start<aware(continuity[0]['opened'])<end:
            offline.insert(0,{'from':scope['start'],'to':continuity[0]['opened'],'reason':'late_start'})
        item={'scope':scope,'priority':name[0]+1,'observed':intervals,'coverage':spans,'gaps':gaps,'repaired':repaired,
              'sources':available,'warnings':sorted(set(uncertain)),
              'interruptions':offline+[b for b in breaks if aware(b['from'])<end and aware(b['to'])>start],
              'quality':'unknown' if uncertain or not found else 'observed_prefix',
              'completeness':'NOT_PROVEN','historical_book_reconstruction':False}
        item['wait_reason']=('book_backfill_unavailable' if scope['channel']=='BidAsk' else 'product_budget_not_enabled'
                             if scope['product']!='TMF' else ('waiting_history_eligibility' if cfg.get('history_accounting')=='usage_dynamic_v2'
                                   else 'waiting_off_market_or_quota') if requests_for(item,item['priority'])
                             else 'needs_qualified_anchors' if gaps or uncertain else 'no_detected_volume_gap')
        if (scope['product'],scope['session'],scope['channel'])==('TMF','night','Tick') and 'overlap_conflict' not in uncertain:
            item['live_night']=unheard.get(name) or live_reference(scope,found,breaks)
            # A night is asked once. Do not spend it on a weaker reference while a run is still unread.
            item['live_unread']=name[0] not in complete
        output.append(item)
        candidates.extend(requests_for(item,item['priority']))
    days=[]
    for index,session in enumerate(sessions):
        if session['kind']!='day' or session['finish']>now:continue
        cut={b['run'] for b in breaks if aware(b['from'])<session['finish'] and aware(b['to'])>session['begin']}
        days.append({'day':session['trading_date'],'trades':any(found for name,found in sources.items() if name[0]==index and name[4]=='Tick'),
                     'silent_runs':[run for run in listening[index] if run not in cut]})
    from .night_plan import closed_nights
    candidates=closed_nights(cfg, calendar, now, output, published, reviews)+candidates
    return {'policy':POLICY,'observed_at':stamp(),'state':'PARTIAL' if reviews else 'ASSESSED','calendar_version':calendar.version,
            'rows':output,'days':days,'candidates':candidates,'source_review':reviews[:40],'elapsed_ms':round((time.monotonic()-started)*1000)}


def range_proof(payload, target, *, local=False):
    """Verify both ordered overlap windows and the exact missing lots."""
    from bisect import bisect_left,bisect_right
    from datetime import timezone
    ts=payload['ts'];stamps=[int(t) for t in ts]
    left,right=target['left_overlap'],target['right_overlap']
    date=datetime.fromisoformat(target.get('civil_date',target['day'])).replace(tzinfo=timezone.utc)
    def wall_clock(value):
        t=datetime.strptime(value,'%H:%M:%S')
        return int(date.replace(hour=t.hour,minute=t.minute,second=t.second).timestamp())*CLOCK_TICK
    if not ts or not local and (stamps[0]<wall_clock(target['time_start']) or stamps[-1]>wall_clock(target['time_end'])+CLOCK_TICK):
        raise ValueError('range_result_outside_approved_time')
    rows=list(zip(stamps,payload['close'],payload['volume'],payload['tick_type']))
    # The boundary seconds are padded. Match a complete equal-timestamp group
    # on each side closest to the missing range. This also rejects a distinct
    # exchange event with the same price, timestamp and quantity being elided.
    left_begin=next((i for i in range(1,len(left)) if left[i][0]>left[0][0]),None)
    right_end=next((i for i in range(len(right)-1,0,-1) if right[i-1][0]<right[-1][0]),None)
    if left_begin is None or right_end is None:raise ValueError('range_overlap_groups_unverified')
    left, right=left[left_begin:],right[:right_end]
    lo=bisect_left(stamps,left[0][0]);i=bisect_right(stamps,left[-1][0])
    j=bisect_left(stamps,right[0][0]);hi=bisect_right(stamps,right[-1][0])
    if ([tuple(v[:4]) for v in left]!=rows[lo:i] or [tuple(v[:4]) for v in right]!=rows[j:hi]
            or i>j or sum(row[2] for row in rows[i:j])!=target['missing_volume']):
        raise ValueError('range_overlap_or_volume_mismatch')
    return {'coverage_verified':True,'gap_id':target['id'],'source_rows':[i,j],
            'gap_volume':target['missing_volume'],'left':target['left'],'right':target['right'],
            'qualification':'matched_ordered_complete_overlap_groups_and_native_cumulative_lots'}


def local_history_gap(cfg,scope,gap,history):
    """Only an already proven native identity can supply a local replacement."""
    import json
    from .history import _deps, verify_files
    root=Path(cfg['historical_storage_root']).resolve()
    proof=DAY_REVIEW
    pair=proof['pairs'].get(gap['id']) if scope==proof['scope'] else None
    if pair:
        sides=[[a[k] for k in ('run','database','start_sequence','end_sequence')] for a in gap['source_anchors']]
        if digest([gap['left'],gap['right'],gap['missing_volume'],gap['left_overlap'],gap['right_overlap'],sorted(sides)])!=pair[0]:
            return None
    for manifest in reversed(history):
        if pair and (manifest.get('request_id')!=proof['request'] or manifest.get('raw_response_sha256')!=proof['raw']
                     or manifest.get('requested_query_type')!='AllDay'):
            continue
        if (manifest.get('OfficialTradingDate')!=scope['day'] or manifest.get('ContractVerified') is not True
                or (not pair and manifest.get('GapRepairPlan',{}).get('session',scope['session'])!=scope['session'])
                or manifest.get('ActualContract')!=scope['contract'] or manifest.get('ActualDeliveryMonth')!=scope['month']
                or manifest.get('TemporalIntegrity')!='VALIDATED' or manifest.get('SchemaIntegrity')!='VALIDATED'
                or not manifest.get('RoundTripVerification',{}).get('Verified')):
            continue
        try:
            folder=Path(manifest['final']).resolve()
            if not folder.is_relative_to(root):raise ValueError('history_path')
            if pair and file_sha(folder/'manifest.json')!=proof['manifest']:return None
            verify_files(folder,manifest)
            zstd=_deps(cfg.get('dependency_path'))
            maximum=manifest['RoundTripVerification']['RawDecodedBytes']
            if type(maximum) is not int or not 0<maximum<=64*1024**2:raise ValueError('coverage_raw_bound')
            with (folder/'raw.json.zst').open('rb') as file, zstd.ZstdDecompressor().stream_reader(file) as stream:
                data=stream.read(maximum+1)
            if len(data)!=maximum or hashlib.sha256(data).hexdigest()!=manifest['raw_response_sha256']:
                raise ValueError('hist_v2_raw_integrity')
            result=range_proof(json.loads(data),{**scope,**gap},local=True)
            if pair and result['source_rows']!=pair[1]:return None
            return {'id':gap['id'],'coverage_verified':True,'source':{'kind':'qualified_local_history','request_id':manifest['request_id'],
                   'raw_sha256':manifest['raw_response_sha256'],'folder':str(folder),'source_rows':result['source_rows']}}
        except (KeyError, ValueError, OSError, ImportError):
            continue
    return None


def archive_catalog(db,anchor):
    import re
    rows=read_query(db,f"""SELECT {ROWS} FROM events INDEXED BY partition_events
                WHERE trading_date IS NULL AND contract IS NULL AND kind='Subscription' AND id<=?
                ORDER BY id LIMIT 129""",(anchor['rowid'],))
    if len(rows)>128:raise ValueError('archive_subscription_catalog_bound')
    result={}
    for row in rows:
        payload=unpack(row,anchor['run'])['RawPayload']
        code,month=payload.get('actual_code',''),payload.get('ContractMonth','')
        for prefix,product in (('TMF','TMF'),('TXF','TX'),('MXF','MTX')):
            if re.fullmatch(prefix+r'[A-L]\d',code) and re.fullmatch(r'\d{6}',month):
                result[code]={'Product':product,'ContractMonth':month}
    return result


def published_source_valid(cfg,source):
    try:
        folder=Path(source['folder']).resolve()
        if not folder.is_relative_to(Path(cfg['historical_storage_root']).resolve()):return False
        for name in ('raw.json.zst','ticks.parquet'):
            integrity=source['files'][name];path=folder/name
            if path.stat().st_size!=integrity['bytes']:return False
            cached_hash(path,integrity['sha256'])
        return True
    except (OSError,KeyError,TypeError,ValueError):
        return False



