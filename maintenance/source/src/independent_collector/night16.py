"""Index an independently matched TMF close tail for post-session use only."""
from pathlib import Path
import json
from .boundary import POLICY, POLICY_SHA
from .common import digest
from .gap_coverage import cached_hash, published_source_valid
from .night_plan import validate_plan
from .night_proof import LIVE
from .night_receipts import REPLAY

VERIFIED = 'night_post_session_verified'


def read_ledger(db, *, request_id=None):
    # Same bounded horizon as GapObserver._history, plus the two sealed replays.
    ids = dict.fromkeys(REPLAY)
    ids.update(dict.fromkeys(r[0] for r in db.execute(
        'SELECT request_id FROM gap_repair_requests ORDER BY rowid DESC LIMIT 32')))
    if request_id is not None:ids={request_id:None}
    return list(db.execute("""SELECT p.id,p.day,p.manifest,g.gap_id,g.plan,i.record,d.response_at,d.work_key
        FROM gap_repair_requests g JOIN publication p ON p.id=g.request_id
        JOIN history_item_reviews i ON p.id=i.request_id JOIN history_dispatch d ON p.id=d.request_id
        JOIN requests r ON p.id=r.id
        WHERE g.request_id IN (""" + ','.join('?' for _ in ids) + """)
        AND p.state='COMMITTED' AND r.state='FAILED' AND r.product='TMF'
        AND r.day=p.day AND r.reason='gap_coverage_review_required'
        AND d.method='ticks' AND d.dispatched_at<=d.sdk_entered_at AND d.sdk_entered_at<=d.response_at
        AND json_extract(g.plan,'$.session')='night'""",tuple(ids)))


def verified_source(cfg, calendar, row):
    """Only on the gap reader. Both replays and new publications use the same proof."""
    rid = row['id']
    m, item = json.loads(row['manifest']), json.loads(row['record'])
    pin = REPLAY.get(rid)
    manifest, review = digest(m), digest(item)
    if pin:
        if (manifest, review) != (pin['manifest'], pin['review']):
            raise ValueError('night_replay_binding_changed')
        proof = pin['proof']
    else:
        proof=m['GapCoverageProof']
        if proof.get('reason') != VERIFIED:return None
    plan = m['GapRepairPlan']
    validate_plan(plan, calendar)
    # A pinned night may be judged by the live feed although it was requested before r072.
    key, ref = plan['id'], (pin or {}).get('reference') or plan['reference']
    if (row['gap_id'] != key or json.loads(row['plan']) != plan or row['day'] != plan['day']
            or row['response_at'] != m['fetched_at'] or row['work_key'] != 'range:'+key
            or (m['request_id'], m['requested_contract'], m['requested_date'], m['requested_query_type'],
                m['contract_type'], m['timestamp_semantics']) !=
               (rid, plan['contract'], plan['day'], 'AllDay', 'ACTUAL_MONTH_NIGHT','Taipei_naive_epoch_ns')
            or (item['status'], item['scope'], item['request_id'], item['day'], item['contract'],
                item['manifest_sha256'], item['raw_sha256'], item['reasons']) !=
               ('PENDING_REVIEW','request',rid,plan['day'],plan['contract'],manifest,
                m['raw_response_sha256'],['session_coverage_partial'])):
        raise ValueError('night_tail_ledger_changed')
    live = ref.get('basis')==LIVE
    evidence = ((proof['volume'],proof.get('reference_sha256'))!=(ref['volume'],digest(ref)) if live else
                any(proof.get(k)!=v for k,v in ref.items() if k!='zip_sha256'))
    check = m['RoundTripVerification']
    tails = proof.get('tail_rows',1)
    if (not (m['FullEightFieldsAcquired'] and check['Verified'] and check['AllParquetColumnsRowsEqual']
             and check['RawDecodedBytesSHAEqual'] and check['Rows']==m['RowCount'])
            or m['ReviewReasons']!=['session_coverage_partial'] or m['UnassignedRows']!=tails
            or proof['gap_id']!=key or proof['policy_sha256']!=POLICY_SHA
            or not 0 < proof['tail_offset_ns'] <= POLICY['MaxOffsetNs']
            or proof['source_rows']!=[0,proof['tail_row']+1] or proof['tail_row']>=m['RowCount']
            or proof['coverage_verified'] or proof['native_tick_repair_eligible']
            or not (proof['minute_ohlcv_verified'] and proof['ordered_groups_verified'] and
                    proof['exact_month_verified'] and proof['post_session_only'])
            or evidence):
        raise ValueError('night_tail_evidence_changed')
    if not published_source_valid(cfg,dict(folder=m['final'],files=m['files'])):
        raise ValueError('night_tail_files_changed')
    cached_hash(Path(m['final'])/'manifest.json',manifest)
    meta = Path(cfg['metadata_root'])
    cached_hash(meta/'calendar'/'versions'/m['CalendarSHA256']/'calendar.json',m['CalendarSHA256'])
    scope = {k:plan[k] for k in ('day','session','channel','product','contract','month','start','end')}
    return dict(proof,kind='night_ohlcv_review',request_id=rid,manifest_sha256=manifest,
                raw_sha256=m['raw_response_sha256'],review_sha256=review,reference=ref,scope=scope,
                decision_sha256=digest([rid,manifest,review,proof]),completeness=m['SourceCompleteness'],
                original_request_state='FAILED',
                prior_decision_sha256=('c10c30c8b3a3af83e2a9a22e8b42bd6a2a38d6bb2e9b189c1b3d872122443c46'
                    if rid=='45f78748001b4bec964a056f8a3b4626' else None))


def project(record, source, attempt):
    # Never change the live spans, gaps, unassigned rows or native completeness.
    sources=[s for s in record['sources'] if s.get('kind')!='night_ohlcv_review']
    wait=record['wait_reason']
    if wait==VERIFIED:
        wait='gap_coverage_review_required'
    if (source and source['scope']==record['scope'] and source['gap_id']==record.get('night_request_id')
            and attempt and attempt['request_id']==source['request_id'] and attempt['state']=='FAILED'
            and attempt['reason']=='gap_coverage_review_required'
            and record.get('source_bound',True) and not record.get('verified_night')
            and wait in ('waiting_history_eligibility','night_already_attempted','gap_coverage_review_required')
            and record.get('night_reference',source['reference'])['volume']==source['volume']
            and 'overlap_conflict' not in record['warnings']
            and all(span['last_total']<=source['volume'] for span in record['coverage'])):
        sources.insert(0,source)
        wait=VERIFIED
    return dict(record,sources=sources,wait_reason=wait)


def read_minutes(cfg, calendar, day, rid):
    """On demand only. Rebind the actual publication, never add to the R1 chart."""
    from contextlib import closing
    from .dashboard_projection import connection
    from .night_proof import _bounds, _summary
    import sys
    from .common import canonical
    with closing(connection(Path(cfg['metadata_root'])/'jobs.sqlite3')) as db:
        db.execute('BEGIN')
        match, = [r for r in read_ledger(db,request_id=rid) if r['day']==day]
        plan=json.loads(match['plan'])
        identity=canonical([day,'night',plan['contract'],plan['month'],'Tick']).decode()
        saved=db.execute('SELECT record FROM capture_coverage_index WHERE scope=?',(identity,)).fetchone()
    source=verified_source(cfg,calendar,match)
    if not source or not saved:raise ValueError('night_not_qualified')
    record=json.loads(saved['record'])
    if (record.get('night_request_id')!=source['gap_id'] or record['scope']!=source['scope']
            or record['wait_reason']!=VERIFIED or source not in record['sources']):
        raise ValueError('night_index_binding_changed')
    m=json.loads(match['manifest'])
    first,stop=source['source_rows']
    if cfg['dependency_path'] not in sys.path:sys.path.insert(0,cfg['dependency_path'])
    import pyarrow.parquet as pq
    ticks=pq.ParquetFile(Path(m['final'])/'ticks.parquet').read(
        columns=['ts','close','volume'],use_threads=False).slice(first,stop-first).to_pydict()
    minutes=[]
    proof=_summary(((t//10**9,int(px),qty) for t,px,qty in zip(
        ticks['ts'],ticks['close'],ticks['volume'])),plan,*_bounds(plan),
        expected=source['reference'],minute_rows=minutes)
    if proof['digest']!=source['digest']:raise ValueError('night_minute_digest_changed')
    return dict(scope=source['scope'],request_id=rid,decision_sha256=source['decision_sha256'],
                manifest_sha256=source['manifest_sha256'],timezone='Asia/Taipei',label='START',
                non_additive=True,post_session_only=True,native_gap_repair=False,eligible_live=False,
                full_day='NOT_PROVEN',source_completeness=source['completeness'],
                columns=['start','open','high','low','close','volume'],minutes=minutes)


def review_projection(post, items, counts):
    """Overlay automatic uses on copies. Never overwrite a historical decision."""
    result=[]
    totals=dict(counts)
    totals['night_post_session']=0
    for item in items:
        proof=post.get(item['request_id'])
        current=item['current']
        if (proof and proof['manifest_sha256']==item['manifest_sha256'] and
                proof['review_sha256']==digest({k:v for k,v in item.items() if k!='current'})):
            totals['night_post_session']+=1
            cur=dict(current,post_session=proof)
            if current['status']=='UNREVIEWED':
                cur.update(status='NIGHT_POST_SESSION',label='原月夜盤事後核驗通過',
                           mapped_day=proof['scope']['day'],readable='夜盤分鐘與有序秒級價量',
                           remaining='原始尾列未歸盤，逐筆缺口與五檔未補證')
                totals['unreviewed_items']-=1
                totals['unreviewed']-=1
                totals['scope_checked']+=1
            item=dict(item,current=cur)
        result.append(item)
    return result,totals
