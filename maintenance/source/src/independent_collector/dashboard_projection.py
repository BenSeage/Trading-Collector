"""SDK-free bounded read-only metadata. No Capture DB, Raw, Parquet or credentials."""
from pathlib import Path
from datetime import datetime,timedelta,timezone,date
import json,sqlite3,time,math,hashlib,marshal
from time import thread_time_ns
from .common import aware,stamp,canonical,digest
from .diagnostics import redact
from .schedule import plan

MAX_METADATA=2097152
# Raw UTF-8 fields before projection. The measured 416-job batch uses ~6 MiB.
MAX_STAGED_BYTES=16*1024*1024
# Read only fields consumed by the calendar, plan, review and cost projections.
# Keep the digest of the original canonical JSON, never of the reduced view.
_SUMMARY_FIELDS=('request_id','requested_query_type','RowCount','TradeObserved',
    'FullEightFieldsAcquired','RequiresOperatorReview','SessionRows','SessionCoverage',
    'FirstTimestamp','LastTimestamp','CalendarVersion','CalendarSHA256','ValidationStatus',
    'ContractVerified','SourceCompleteness','SDKQueryMs','Timings','QuoteQuality','files')

class DateReader:
    # HTTP threads never borrow the projector's connection or WAL snapshot.
    # One reader, exclusive access, no retained transaction or raw manifest.
    def __init__(self,path):
        from threading import Lock
        self.path=path
        self.db=None
        self.lock=Lock()
        self.closed=False

    def read(self,row=None,*,prime=False):
        if not prime and (not row or not any(s.get('_binding') for s in row['sources'])):return row
        began=time.perf_counter()
        phase='reader_lock'
        cancelled=False
        checks=0
        def interrupt():
            nonlocal cancelled,checks
            checks+=1
            cancelled=time.perf_counter()-began>.05
            return int(cancelled)
        if not self.lock.acquire(timeout=.05):raise RuntimeError('dashboard_detail_reader_busy')
        try:
            fresh=self.db is None
            if self.closed:raise RuntimeError('dashboard_detail_closed')
            phase='open'
            if fresh:self.db=connection(self.path,shared=True)
            db=self.db
            db.set_progress_handler(interrupt,200)
            db.execute('BEGIN')
            if prime:
                # Load schema without touching any date or returning user data.
                phase='schema'
                db.execute('SELECT manifest FROM jobs LIMIT 0').fetchall()
                if time.perf_counter()-began>.05:raise RuntimeError('dashboard_detail_schema_deadline')
                return
            sources=[]
            for source in row['sources']:
                public=source.copy()
                binding=public.pop('_binding',None)
                if binding:
                    product,day,sha=binding
                    phase='lookup'
                    found=db.execute('SELECT manifest FROM jobs WHERE product=? AND day=?',(product,day)).fetchone()
                    # A warm lookup is shorter than the 200-instruction interval.
                    if time.perf_counter()-began>.05:raise RuntimeError('dashboard_detail_read_deadline')
                    if not found or not found[0] or hashlib.sha256(found[0].encode()).hexdigest()!=sha:
                        raise RuntimeError('dashboard_detail_version_changed')
                    public['manifest']=json.loads(found[0])
                sources.append(public)
            return dict(row,sources=sources)
        except (sqlite3.Error,RuntimeError) as error:
            error.metadata_read=dict(phase=phase,group='date_detail',sqlite_budget_ms=50,
                read_elapsed_ms=round((time.perf_counter()-began)*1000,3),
                group_checks=checks,progress_cancelled=cancelled,reused_reader=self.db is not None and not fresh,
                deadline_exceeded=time.perf_counter()-began>.05,day=None if prime else row.get('date'))
            raise
        finally:
            try:
                if self.db is not None:
                    self.db.set_progress_handler(None,0)
                    self.db.rollback()
            finally:self.lock.release()

    def close(self):
        with self.lock:
            self.closed=True
            if self.db is not None:self.db.close()
            self.db=None

def date_detail(path,row):
    reader=DateReader(path)
    try:return reader.read(row)
    finally:reader.close()

def clean(value,secrets=(),depth=0):
    if depth>18:return 'Unavailable: depth limit'
    if isinstance(value,dict):return {str(k):clean(v,secrets,depth+1) for k,v in value.items() if str(k).lower() not in ('api_key','secret_key','person_id','person_sha256','credential_file','password','token','redaction_secrets')}
    if isinstance(value,(list,tuple)):return [clean(v,secrets,depth+1) for v in value[:4096]]
    if isinstance(value,str):return redact(value[:65536],secrets)
    if value is None or type(value) in (bool,int):return value
    if isinstance(value,float):return value if math.isfinite(value) else None
    return 'Unavailable: unsupported metadata type'

def connection(path,*,shared=False):
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.05,check_same_thread=not shared);db.row_factory=sqlite3.Row
    db.execute('PRAGMA query_only=ON');db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,262144);start=time.perf_counter()
    db.set_progress_handler(lambda:int(time.perf_counter()-start>.05),200)
    return db

def read_metadata(path,previous=None,reader=None):
    # Only the projector borrows its own data_version connection. Detail and
    # log HTTP handlers use separate connections with independent deadlines.
    if reader is None and not Path(path).is_file():return {'jobs':[],'legacy':[],'requests':[],'reviews':[],'hold':None,'initialized':False}
    from .item_reviews import effective_history_review,item_reviews
    from .review_index import index_inputs, build_index, counts_for_hold, current_batch, review_sources
    batch=current_batch()

    # One snapshot, two bounded SQL groups. Bound transient input as well as
    # the original canonical output. Never retain raw manifests across polls.
    began=time.perf_counter()
    db=reader if reader is not None else connection(path)
    marks={'reader_ready':time.perf_counter()}
    # Two independently bounded sets, one WAL end mark. No per-statement
    # renewal. A slow first set cannot spend the second set's time.
    group='jobs_legacy'
    group_start=began
    cancelled=False
    # Keep one checkpoint, not a trace per row. These are elapsed gaps
    # between callbacks, not measurements of I/O or time executing SQL.
    last_check=began
    last_phase='begin'
    phase_start=began
    phase_cpu=thread_time_ns()
    checks=phase_rows=0
    largest_gap=0.
    gap_phases=None
    def interrupt():
        nonlocal cancelled,last_check,last_phase,checks,largest_gap,gap_phases
        tick=time.perf_counter()
        if 'first_check' not in marks:marks['first_check']=tick
        checks+=1
        if tick-last_check>largest_gap:
            largest_gap=tick-last_check
            gap_phases=(last_phase,phase)
        last_check,last_phase=tick,phase
        cancelled=tick-group_start>.05
        return int(cancelled)
    db.set_progress_handler(interrupt,200)
    staged=0
    def rows(query,parameters=()):
        nonlocal staged,phase_start,phase_cpu,phase_rows
        phase_start=time.perf_counter()
        phase_cpu=thread_time_ns()
        phase_rows=0
        cursor=db.execute(query,parameters)
        if phase=='jobs':marks['jobs_first_step']=time.perf_counter()
        cursor.row_factory=None
        names=tuple(c[0] for c in cursor.description)
        out=[]
        for row in cursor:
            for x in row:
                if type(x) is bytes:staged+=len(x)
                elif type(x) is str:staged+=len(x.encode())
            if len(out)>=4096 or staged>MAX_STAGED_BYTES:
                raise ValueError('dashboard_metadata_bound_exceeded')
            out.append(row)
            phase_rows+=1
        return names,out
    packs={}
    def records(table,sql):
        nonlocal staged
        if table not in packs:return rows(sql)
        staged+=packs[table][0]
        if staged>MAX_STAGED_BYTES:raise ValueError('dashboard_metadata_bound_exceeded')
        return None
    try:
        phase='begin'
        db.execute('BEGIN')
        # Read optional packs and the rest of the data at ONE WAL end mark.
        if reader is not None and (previous or {}).get('cold') and db.execute('PRAGMA schema_version').fetchone()[0]==previous['schema']:
            phase='cold_inputs'
            phase_start=time.perf_counter()
            phase_cpu=thread_time_ns()
            packs={r[0]:tuple(r)[1:] for r in db.execute('SELECT source,charged,sha,packed FROM dashboard_cold_v1 LIMIT 2')}
            phase_rows=len(packs)
            marks['cold_done']=time.perf_counter()
            if marks['cold_done']-group_start>.05:raise TimeoutError('dashboard_cold_read_budget')
        phase='jobs'
        marks['jobs_start']=time.perf_counter()
        jobs=rows("""SELECT product,day,status,acquired,attempts,next_retry,reason,
            CAST(manifest AS BLOB) AS manifest FROM jobs NOT INDEXED""")
        marks['jobs_done']=time.perf_counter()
        if marks['jobs_done']-group_start>.05:raise TimeoutError('dashboard_jobs_read_budget')
        # A date-ordered scan used to visit the day index then seek back
        # into the table for every manifest. Sort the small keys after release.
        phase='legacy'
        legacy=records('legacy_observations','SELECT day,CAST(manifest AS BLOB) AS manifest FROM legacy_observations NOT INDEXED')
        split=time.perf_counter()
        if split-group_start>.05:raise TimeoutError('dashboard_jobs_read_budget')
        group='requests_reviews_archives'
        group_start=last_check=split
        checks=0
        largest_gap=0.
        gap_phases=None
        last_phase='dispatch_schema'
        phase='dispatch_schema'
        dispatch=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_dispatch'").fetchone()
        phase='requests_publication'
        marks['requests_start']=time.perf_counter()
        # Each publication tag changes with the same SQLite commit as its bytes.
        # No identity inference from the job, date, or request state.
        tracked=dispatch and reader is not None and (previous or {}).get('tracked')
        known=previous.get('published',{}) if tracked else {}
        if dispatch:
            tag="coalesce(v.seq,0)" if tracked else "0"
            join="LEFT JOIN dashboard_revision v ON v.k='p:'||p.id" if tracked else ""
            body="NULL" if known else "CAST(p.manifest AS BLOB)"
            requests=rows(f"""SELECT r.*,d.method dispatch_method,d.market_day,d.dispatched_at,
                p.state publication_state,{tag} publication_tag,{body} publication_raw
                FROM requests r LEFT JOIN history_dispatch d ON d.request_id=r.id
                LEFT JOIN publication p ON p.id=r.id {join} ORDER BY r.rowid DESC LIMIT 512""")
        else:
            requests=rows('SELECT * FROM requests ORDER BY rowid DESC LIMIT 512')
        missing_publications={}
        if known:
            cols,result=requests
            rid=cols.index('id')
            needed=[r[rid] for r in result if r[-3] is not None and (r[rid],r[-2]) not in known]
            if needed:
                phase='publication_changes'
                missing_publications=dict(rows(f"""SELECT id,CAST(manifest AS BLOB) FROM publication
                    WHERE id IN ({','.join('?' for _ in needed)})""",needed)[1])
        marks['requests_done']=time.perf_counter()
        if marks['requests_done']-group_start>.05:raise TimeoutError('dashboard_requests_read_budget')
        phase='reviews'
        reviews=records('history_review_decisions','SELECT CAST(record AS BLOB) AS record FROM history_review_decisions ORDER BY rowid DESC LIMIT 512')
        marks['reviews_done']=time.perf_counter()
        if marks['reviews_done']-group_start>.05:raise TimeoutError('dashboard_requests_read_budget')
        phase='control'
        hold=db.execute("SELECT value FROM control WHERE key='history_review_required'").fetchone()
        marks['hold_start']=time.perf_counter()
        phase='hold_items'
        original=json.loads(hold[0]) if hold else None;effective_hold,_=effective_history_review(db,original)
        items=item_reviews(db,limit=32)
        phase='review_index'
        review=index_inputs(db)
        sources=review_sources(db,batch['records'])
        prior_ids={r[0] for r in review.records or ()} if review else set()
        missing=tuple((batch['records'].keys() | prior_ids | (review.inputs.keys() if review else set()))-{i['request_id'] for i in items})
        extra=rows(f"SELECT record FROM history_item_reviews WHERE request_id IN ({','.join('?' for _ in missing)}) ORDER BY rowid DESC",missing) if missing else ((),[])
        item_count=db.execute('SELECT count(*) FROM history_item_reviews').fetchone()[0] if items else 0
        extra_hold=counts_for_hold(db,effective_hold)
        marks['archives_start']=time.perf_counter()
        phase='night_publications'
        from .session_quality import native_records
        qualified_nights=native_records(db)
        from .joined_night import read_nights
        whole_nights=read_nights(db)
        phase='archives'
        archives=rows('SELECT run_id,db_path,closure,status FROM archives ORDER BY rowid DESC LIMIT 32')
        if time.perf_counter()-group_start>.05:raise TimeoutError('dashboard_requests_read_budget')
    except (sqlite3.Error,TimeoutError) as error:
        ended=time.perf_counter()
        error.metadata_read={'phase':phase,'group_checks':checks,
                             'max_checkpoint_gap_ms':round(largest_gap*1000,3),'gap_phases':gap_phases,
                             'read_elapsed_ms':round((ended-began)*1000,3),
                             'staged_bytes':staged,'sqlite_budget_ms':50,'group':group,
                             'group_elapsed_ms':round((ended-group_start)*1000,3),
                             'progress_cancelled':cancelled,'reused_reader':reader is not None,
                             'milestones_ms':{k:round((v-began)*1000,3) for k,v in marks.items()}}
        if phase in ('cold_inputs','jobs','legacy','requests_publication','publication_changes','reviews','archives'):
            error.metadata_read.update(rows_staged=phase_rows,
                phase_elapsed_ms=round((ended-phase_start)*1000,3),
                phase_thread_cpu_ms=round((thread_time_ns()-phase_cpu)/1e6,3),
                remaining_at_start_ms=round(50-(phase_start-group_start)*1000,3))
        raise
    finally:
        if reader is None:
            db.close()
        else:
            # Release the WAL snapshot even on cancellation. Never transfer a
            # callback deadline to the next version check or a later refresh.
            db.set_progress_handler(None,0)
            db.rollback()

    # No more SQL. The publication and job can differ (including PREPARED).
    # Compare their actual bytes, never infer a match from the date or ID.
    from .dashboard_cold import unpack
    if legacy is None:legacy=unpack('legacy_observations',packs['legacy_observations'])
    if reviews is None:reviews=unpack('history_review_decisions',packs['history_review_decisions'])
    index=build_index(review)
    jobs,legacy,requests,reviews,extra,archives=(
        [dict(zip(names,row)) for row in records]
        for names,records in (jobs,legacy,requests,reviews,extra,archives))
    jobs.sort(key=lambda row:(row['product'],row['day']))
    legacy.sort(key=lambda row:row['day'])
    for row in legacy:row['manifest']=row['manifest'].decode('utf-8')
    for row in reviews:row['record']=row['record'].decode('utf-8')
    prior=previous or {}
    summaries=prior.get('summaries',{})
    old_sizes=prior.get('sizes',{})
    sizes={};next_summaries={};by_content={}
    total=len(canonical(index))
    def charge(q):
        nonlocal total
        key=(tuple(q),marshal.dumps(tuple(q.values()),2))
        size=old_sizes.get(key)
        if size is None:size=len(canonical(q))
        total+=size
        if total>MAX_METADATA:raise ValueError('dashboard_metadata_bound_exceeded')
        sizes[key]=size

    def publication_fields(m):
        # Single-path json_extract exposes JSON booleans as SQLite integers.
        return tuple(int(v) if type(v) is bool else v for v in
                     (m.get('ValidationStatus'),m.get('ContractVerified'),m.get('SourceCompleteness')))

    for q in jobs:
        raw=q['manifest']
        sha=hashlib.sha256(raw).hexdigest() if raw else None
        q['manifest_sha256']=sha
        if raw is not None:
            result=summaries.get(sha)
            if result is None:
                m=json.loads(raw)
                summary=canonical([m.get(k) for k in _SUMMARY_FIELDS]).decode()
                reduced=canonical({k:m[k] for k in _SUMMARY_FIELDS if m.get(k) is not None}).decode()
                result=(summary,reduced,publication_fields(m))
            next_summaries[sha]=result
            by_content[raw]=result[2]
            q['manifest']=result[0]
        charge(q)
        if raw is not None:q['manifest']=result[1]
    published={}
    for q in requests:
        if dispatch:
            raw=q.pop('publication_raw')
            key=(q['id'],q.pop('publication_tag'))
            fields=known.get(key)
            if q['publication_state'] is None:
                fields=(None,None,None)
            else:
                if fields is None:
                    if known:raw=missing_publications[q['id']]
                    fields=by_content.get(raw)
                    if fields is None:
                        fields=publication_fields(json.loads(raw) if raw is not None else {})
                published[key]=fields
            q['validation_status'],q['contract_verified'],q['source_completeness']=fields
        charge(q)
    from .relocation import capture_path
    for row in archives:
        for key in ('db_path','closure'):
            row[key]=str(capture_path(row[key]))
    for group in (legacy,reviews,extra,archives):
        for row in group:charge(row)
    items.extend(json.loads(r['record']) for r in extra)
    if total>MAX_METADATA:raise ValueError('dashboard_metadata_bound_exceeded')
    if previous is not None:
        previous.update(summaries=next_summaries,sizes=sizes)
        if tracked:previous['published']=published
    return {'native_records':qualified_nights,'whole_nights':whole_nights,'jobs':jobs,'legacy':[json.loads(r['manifest']) for r in legacy],'requests':requests,'reviews':[json.loads(r['record']) for r in reviews],'hold':original,'effective_hold':effective_hold,'item_reviews':items,'review_index':index,'review_sources':sources,'prior':prior_ids,'item_count':item_count,'extra_hold':extra_hold,'archives':archives,'initialized':True,'request_history_limit':512}

def logs(path,before=9223372036854775807,limit=30,kind='',severity='',day=''):
    if not Path(path).is_file():return {'rows':[],'next_cursor':None}
    db=connection(path)
    try:
        # rowid seek: at most 100 examined records, no unindexed full-log filtering.
        records=list(db.execute('SELECT rowid,at,kind,value FROM evidence WHERE rowid<? ORDER BY rowid DESC LIMIT 100',(before,)))
        result=[];examined=0;size=0
        for r in records:
            examined=r['rowid']
            if len(r['value'])>131072:payload={'exception_message':'Unavailable: oversized diagnostic'}
            else:
                try:payload=json.loads(r['value'])
                except Exception:payload={}
            level='error' if any(s in r['kind'] for s in ('failure','error','unknown')) else 'warning' if any(s in r['kind'] for s in ('review','boundary','pause')) else 'info'
            local_day=aware(r['at']).astimezone(timezone(timedelta(hours=8))).date().isoformat()
            if kind and kind not in r['kind'] or severity and severity!=level or day and local_day!=day:continue
            item={'id':r['rowid'],'at':r['at'],'kind':r['kind'],'severity':level,
                  'stage':payload.get('failure_stage'),'message':payload.get('exception_message',payload.get('reason',payload.get('Reason',payload.get('stop_reason',payload.get('phase',payload.get('status')))))),
                  'traceback':payload.get('traceback'),'exception_type':payload.get('exception_type'),'request_id':payload.get('request_id',payload.get('RequestId')),
                  'DecisionId':payload.get('DecisionId'),'resource_reason':(payload.get('resource_supervision') or {}).get('reason')}
            if r['kind']=='dashboard_failure':
                item.update(stage=payload.get('stage'),message=payload.get('exception_message',payload.get('message')))
                item.update({k:payload[k] for k in ('sqlite_errorcode','sqlite_errorname','operation','metadata_read') if k in payload})
            size+=len(canonical(item))
            if size>262144:break
            result.append(item)
            if len(result)>=limit:break
        return {'rows':result,'next_cursor':examined if records else None,'examined_limit':100,'date_filter_timezone':'Asia/Taipei'}
    finally:db.close()

def completed_dates(cfg,calendar):
    # For the archived years use the same clock as the retrospective reader.
    from .historical_calendar import archive,YEARS
    fixed=archive(cfg.get('tmf_historical_calendar_sha256'))
    closes={}
    for cal in (calendar,fixed):
        if cal is None:continue
        for slot in cal.sessions:
            if slot['kind']!='day':continue
            day=slot['trading_date']
            if cal is fixed and int(day[:4]) not in YEARS:continue
            closes[day]=slot['finish']
    return closes


def acquisition_source(job,manifest,reviews,items,index,hold,nights=None):
    """Current disposition for one original publication. Never rewrite its status."""
    rid=manifest.get('request_id')
    original=job.get('manifest_sha256') or digest(manifest)
    review=reviews.get(rid)
    if review:
        from .boundary import POLICIES
        if (review.get('RequestId')!=rid or review.get('PolicySHA256') not in POLICIES or
            review.get('OriginalPublicationManifestDigest')!=original or
            review.get('DecisionId')!=digest({k:v for k,v in review.items() if k!='DecisionId'})):
            review=None
    item=items.get(rid)
    bound=bool(item and manifest.get('requested_query_type')=='AllDay' and item['manifest_sha256']==original)
    # Rejected order-regression responses have a preserved raw descriptor, no publication ID.
    if not rid and job['status']=='FAILED':
        item=next((i for i in items.values() if i['day']==job['day'] and i['manifest_sha256']==original),None)
        bound=item is not None
        if bound:rid=item['request_id']
    limited=bool(bound and item['current'].get('approved_uses'))
    adjudicated=bool(bound and rid in index and index[rid]['manifest_sha256']==original and index[rid]['decision'])
    exception=bool(review and review.get('AllowsSubsequentHistoricalJobs') is True)
    pending=bool((hold and hold.get('reference')==rid) or
                 ((job['status']=='PARTIAL' or manifest.get('RequiresOperatorReview')) and
                  not (limited or adjudicated or exception)))
    joined=None
    if pending and nights and not (hold and hold.get('reference')==rid):
        joined=nights.get(rid)
        if joined and (job['status'],joined['day_manifest_sha256'])!=('PARTIAL',original):joined=None
        pending=joined is None
    pub=item['current'].get('processed_release') if limited else None
    if pub and pub['original']=='FAILED' and job['status']=='FAILED' and not pending:
        return dict(review=None,limited_decision=True,review_required=False,published_eight=True,processed_release=pub,joined_night=None)
    return dict(review=review,limited_decision=limited,review_required=pending,joined_night=joined,processed_release=pub if not pending else None,
                published_eight=job['status'] in ('VALIDATED','PARTIAL') and manifest.get('FullEightFieldsAcquired') is True)

def acquisition_day(sources,raw_only):
    # Paired night/day publications must each qualify, but count one official date.
    published=any(s['published_eight'] for s in sources)
    pending=any(s['review_required'] for s in sources)
    partial=any(s['status']=='PARTIAL' for s in sources)
    processed=published and not pending and all(s['published_eight'] for s in sources)
    return dict(processed_eight=processed,pending_eight=published and pending,
                source_partial=partial,resolved_partial=partial and processed,
                review_required=pending,raw_eight=published or raw_only,eight_fields=published,
                raw_only=raw_only and not published)

def acquisition_counts(days):
    return {('eight_field' if key=='eight_fields' else key)+'_days':sum(day[key] for day in days)
            for key in ('processed_eight','pending_eight','source_partial','resolved_partial','raw_eight','raw_only','eight_fields')}

def historical(cfg,calendar,data,now):
    by_day={};reviews={r.get('RequestId'):r for r in data['reviews']};costs={}
    items={i['request_id']:dict(i) for i in data.get('item_reviews',[])}
    index=data.get('review_index',{})
    from .review_index import project_reviews
    from .review_index import current_batch
    counts=project_reviews(items.values(),index,data.get('item_count',len(items)),data.get('extra_hold',0),
                           batch=current_batch(),sources=data.get('review_sources',()),jobs=data['jobs'],prior=data.get('prior',()))
    effective_hold=data.get('effective_hold',data['hold'])
    corrected_holidays=set()
    from .joined_night import joined_days,overlay
    nights=joined_days(data.get('whole_nights',()),calendar);joined={}
    known=set(calendar.dates);quarantine=set(calendar.value.get('quarantined_dates',[]))
    for m in data['legacy']:
        d=m.get('OfficialTradingDate')
        if d:by_day.setdefault(d,{'date':d,'sources':[]})['sources'].append({'generation':'legacy_v1','manifest':m,'status':'OBSERVED' if m.get('TradeObserved') else 'EMPTY'})
    from .closed_nights import NIGHTS,official_day
    # A holiday query adds a night to its trading date, after that date's own publication.
    for j in sorted(data['jobs'],key=lambda j:j['day'] in NIGHTS):
        m=json.loads(j['manifest']) if j.get('manifest') else {}
        if m.get('request_id'):
            quality=m.get('QuoteQuality') or {};quality=quality.get('Metrics',quality)
            costs[m['request_id']]={'SDKQueryMs':m.get('SDKQueryMs'),'Timings':m.get('Timings'),'RowCount':m.get('RowCount'),
                'raw_bytes':m.get('files',{}).get('raw.json.zst',{}).get('bytes'),'parquet_bytes':m.get('files',{}).get('ticks.parquet',{}).get('bytes'),
                'quote_ratio':quality['ValidTwoSidedQuoteRows']/quality['TotalRows'] if quality.get('TotalRows',0)>0 and quality.get('ValidTwoSidedQuoteRows') is not None else None}
        day=j['day']
        source={'generation':'hist_v2','manifest':m,'status':j['status'],'attempts':j['attempts'],'reason':j.get('reason'),**acquisition_source(j,m,reviews,items,index,effective_hold,nights)}
        if source['joined_night']:joined[m['request_id']]=source['joined_night']
        item=items.get(m.get('request_id'))
        if j.get('manifest_sha256'):
            source['_binding']=(j['product'],day,j['manifest_sha256'])
        if item and m.get('requested_query_type')=='AllDay' and (j.get('manifest_sha256') or digest(m))==item['manifest_sha256']:
            coverage=m.get('SessionCoverage') or {}
            # SDK tick nanoseconds encode Taipei wall time. Keep exact digits through JSON.
            times=[]
            if all(type(m.get(field)) is int for field in ('FirstTimestamp','LastTimestamp')):
                for field in ('FirstTimestamp','LastTimestamp'):
                    sec,ns=divmod(m[field],1000000000)
                    times.append(datetime.fromtimestamp(sec,timezone.utc).strftime('%Y-%m-%d %H:%M:%S')+f'.{ns:09d}')
            item['original']={'expected':coverage.get('ExpectedSessions'),'observed':coverage.get('ObservedSessions'),
                'calendar_version':m.get('CalendarVersion'),'calendar_sha256':m.get('CalendarSHA256'),
                'times':times,'validation_status':m.get('ValidationStatus'),'contract_verified':m.get('ContractVerified'),
                'source_completeness':m.get('SourceCompleteness')}
            source['item_review']=item
            if item['request_id'] in index and index[item['request_id']]['manifest_sha256']==item['manifest_sha256']:
                evidence=index[item['request_id']]
                note=evidence['diagnostic']
                item.update(diagnostic=note,decision=evidence['decision'],coverage=[
                    {k:c[k] for k in ('session','first_row','last_row','rows','volume')} for c in evidence['coverage']])
                # The manifest and request dates remain original. Only the derived
                # coverage bucket moves; no second source entry under the query day.
                if evidence['decision']=='CALENDAR_CORRECTED':
                    mapped=note['mapped_day']
                    if day!=mapped:
                        by_day.setdefault(day,{'date':day,'sources':[]})['mapped_to']=mapped
                        corrected_holidays.add(day)
                    day=mapped
                    known.add(day)
                    quarantine.discard(day)
        day=official_day(day)
        by_day.setdefault(day,{'date':day,'sources':[]})['sources'].append(source)
    known.difference_update(corrected_holidays)
    quarantine.difference_update(corrected_holidays)
    for d in known:by_day.setdefault(d,{'date':d,'sources':[]})
    counters={'known_official_days':len(known),'trade_observed_days':0,'missing_days':0,'legacy_days':0,'eight_field_days':0,'partial_days':0,'review_days':0,'reviewed_exception_days':0,'declared_rows':0,'raw_bytes':0,'parquet_bytes':0,'two_sided_quote_days':0}
    closes=completed_dates(cfg,calendar)
    counters.update(review_counts=counts,completed_days=0,not_due_days=0,unknown_close_days=0,
                    raw_eight_days=0,raw_only_days=0,legacy_overlap_days=0,legacy_unpublished_days=0,
                    restricted_dates=[],repaired_order_days=0)
    from .reference_minutes import projection,inventory,repair_projection,repair_counts,by_official
    local=inventory()
    counters.update(local_nights=[],local_minutes=0,order_conflicts=[])
    if index:
        counters['review_batch']={
            'corrected_requests':sum(x['decision']=='CALENDAR_CORRECTED' for x in index.values()),
            'session_rows':sum(c['rows'] for x in index.values() for c in x['coverage']),
            'session_volume':sum(c['volume'] for x in index.values() for c in x['coverage']),
            'unassigned_rows':sum(x['unassigned_rows'] for x in index.values()),
            'unassigned_volume':sum(x['unassigned_volume'] for x in index.values())}
    for d,row in by_day.items():
        sources=row['sources'];new=next((s for s in sources if s['generation']=='hist_v2'),None);old=next((s for s in sources if s['generation']=='legacy_v1'),None)
        m=new['manifest'] if new else old['manifest'] if old else {};review=new.get('review') if new else None
        histories=[s for s in sources if s['generation']=='hist_v2']
        state='missing' if d in known else 'unknown'
        if old and old['manifest'].get('TradeObserved'):state='legacy_v1'
        official=d in known
        due=official and d in closes and closes[d]<=now
        if official:
            if due:counters['completed_days']+=1
            elif d in closes:
                counters['not_due_days']+=1
                if not sources:state='not_due'
            else:
                counters['unknown_close_days']+=1
                if not sources:state='unknown'
        if new:
            state=new['status'].lower()
            if any(s['review'] and s['review'].get('AllowsSubsequentHistoricalJobs') for s in histories):
                counters['reviewed_exception_days']+=1
            two_sided=False
            for src in sources:
                if src['generation']!='hist_v2':continue
                quality=src['manifest'].get('QuoteQuality') or {};quality=quality.get('Metrics',quality)
                two_sided|=quality.get('ValidTwoSidedQuoteRows',0)>0
                for n,f in src['manifest'].get('files',{}).items():
                    if n=='raw.json.zst':counters['raw_bytes']+=f.get('bytes',0)
                    if n=='ticks.parquet':counters['parquet_bytes']+=f.get('bytes',0)
            if two_sided:counters['two_sided_quote_days']+=1
        observed=any(s['manifest'].get('TradeObserved',s['manifest'].get('RowCount',0)>0) for s in sources)
        if observed:counters['trade_observed_days']+=1
        if not observed and due:counters['missing_days']+=1
        if d in quarantine:state='calendar_unknown'
        # Raw records stay visible. Never add generations or repeated whole-session copies.
        counted=sources
        if old and new and m.get('RowCount',0)>0:
            counted=[s for s in sources if s['generation']=='hist_v2']
        count=sum(s['manifest'].get('RowCount',0) for s in counted)
        if old and old in counted and cfg.get('historical_legacy_upgrade_enabled'):
            from .inventory import legacy_evidence
            proof=legacy_evidence(old['manifest'])
            if proof:
                count=proof['observed_rows']
                row['legacy_observation']=proof['reason']
                row['legacy_readable_rows']=count
                if count is None:counters['legacy_order_unresolved_days']=counters.get('legacy_order_unresolved_days',0)+1
        if count is not None:counters['declared_rows']+=count
        extra=None
        if new and d in local['nights']:
            extra=projection(cfg,calendar,d,new['status'],new['_binding'][2] if '_binding' in new else digest(m))
            if extra:
                counters['local_nights'].append(d)
                counters['local_minutes']+=extra['minutes']
        elif old and old in counted and d in local['regressions']:
            extra=projection(cfg,calendar,d,'legacy_v1',digest(old['manifest']))
            if extra:counters['order_conflicts'].append(d)
        if extra:row['local_evidence']=extra
        repaired=by_official(repair_projection(cfg,calendar,s['_binding'][1],s['status'],s['_binding'][2],index)
                             for s in sources if '_binding' in s)
        if d in repaired:row['repair']=repaired[d]
        restricted=any(v.get('order_reference') for v in repaired.get(d,{}).get('sessions',{}).values())
        row.update(acquisition_day(histories,restricted),restricted_order=restricted,history_due=due)
        received=row['raw_eight'];published=row['eight_fields']
        legacy=bool(old and old['manifest'].get('TradeObserved'))
        if new and new['processed_release']:
            row['processed_release']=new['processed_release']
            if new['status']=='FAILED':counters['repaired_order_days']+=1
            if d in repaired:row['repair']['post_release']=True
        if restricted and not published:counters['restricted_dates'].append(d)
        if row['review_required']:counters['review_days']+=1
        if d not in quarantine:
            if row['processed_eight']:state='hist_v2'
            elif row['pending_eight']:state='eight_review'
            elif row['review_required']:state='review'
            elif row['raw_only']:state='raw_only'
            elif row['source_partial']:state='partial'
        if row['source_partial'] and not row['resolved_partial']:counters['partial_days']+=1
        if legacy:
            if not received:counters['legacy_days']+=1
            if not published:counters['legacy_unpublished_days']+=1
            else:counters['legacy_overlap_days']+=1
        sessions={}
        for kind in ('day','night'):
            expected=any(s['trading_date']==d and s['kind']==kind for s in calendar.sessions) if d in known else None
            counts=[n for s in counted for key,n in s['manifest'].get('SessionRows',{}).items() if key==d+'/'+kind and type(n) is int]
            observed=any((isinstance(s['manifest'].get('SessionCoverage'),dict) and kind in s['manifest']['SessionCoverage'].get('ObservedSessions',[])) or any(k==d+'/'+kind and type(n) is int and n>0 for k,n in s['manifest'].get('SessionRows',{}).items()) for s in counted)
            if not observed and any(s['manifest'].get('SessionCoverage')=='NOT_VERIFIED' for s in counted):
                observed=None
            sessions[kind]={'expected':expected,'observed':observed if sources else None,'declared_rows':sum(counts) if counts else None,'source_completeness':'UNKNOWN'}
        row.update(state=state,calendar='official_trading_day' if d in known else 'quarantined' if d in quarantine else 'unknown',summary=m.get('SessionRows'),review=review,sessions=sessions,legacy_only=legacy and not received)
        if row.get('processed_release'):
            for k,p in row['processed_release']['sessions'].items():
                sessions[k].update(observed=True,processed_rows=p['rows'],processed_lots=p['lots'])
        if new and new['joined_night']:
            row['joined_night']=new['joined_night']
            sessions['night'].update(observed=True)
        if d in corrected_holidays:
            row.update(calendar='official_holiday',state='holiday')
        reviewed=[s['item_review'] for s in sources if s.get('item_review',{}).get('decision')]
        if reviewed:
            row.update(summary={},review_status=reviewed[0]['diagnostic']['review_status'],
                       full_day='NOT_PROVEN',contract_verified=False,native_tick_promoted=False)
            for item in reviewed:
                for c in item['coverage']:
                    kind=c['session']
                    sessions[kind].update(expected=True,observed=True,declared_rows=c['rows'],volume=c['volume'])
                    sessions[kind]['qualification']=next((q for q in item['current']['scopes'] if q['session']==kind),None)
                    row['summary'][d+'/'+kind]=c['rows']
    counters['restricted_dates'].sort()
    overlay(items.values(),counters['review_counts'],joined)
    counters['repair']=repair_counts(r['repair'] for r in by_day.values() if 'repair' in r)
    for request in data['requests']:
        if request['id'] in items:
            current=items[request['id']]['current']
            request.update(mapped_day=current['mapped_day'],review_status=current['label'],current=current)
    timing=timed_plan(cfg,calendar,data['jobs'],data['legacy'],now)
    counters.update(acquisition_counts(by_day.values()))
    return {'observed_at':stamp(),'rows':by_day,'summary':counters,'coverage_unique_trades':False,'official_holidays':sorted(set(calendar.value.get('official_holidays',[]))|corrected_holidays),
            'calendar_version':calendar.version,'calendar_qualification':calendar.value.get('qualification'),'calendar_denominator_qualified':calendar.value.get('historical_denominator_qualified',True),
            'target_start':cfg.get('backfill_start_date'),'earliest':min((d for d,r in by_day.items() if r['sources']),default=None),'latest':max((d for d,r in by_day.items() if r['sources']),default=None),
            **timing,'review_hold':effective_hold,'original_review_hold':data['hold'],'item_reviews':list(items.values()),'requests':data['requests'],'costs':costs,
            'statuses':{s:sum(j['status']==s for j in data['jobs']) for s in ('PENDING','DOWNLOADING','VALIDATED','PARTIAL','FAILED','UNKNOWN')},'archives':data.get('archives',[]),'initialized':data['initialized']}

def timed_plan(cfg,calendar,jobs,legacy,now):
    proposed=plan(calendar,[dict(j,generation='hist_v2') for j in jobs]+__import__('independent_collector.inventory',fromlist=['inventory_jobs']).inventory_jobs({'SchemaVersion':'legacy_inventory_v1','observations':legacy}),cfg,now)
    upcoming=[w for w in cfg.get('historical_allowed_windows',[]) if aware(w['end'])>=now]
    if cfg.get('historical_window_mode')=='calendar_off_market':
        from .calendar_windows import next_window
        window=next_window(calendar,cfg,now);upcoming=[window] if window else []
    return dict(plan=proposed,next_window=upcoming[0] if upcoming else None)

def schedule_projection(health,now):
    """Only projects the Service decision; never queries SDK or infers authority."""
    value=dict(health.get('historical_scheduler') or {})
    if not value:return {'current_historical_eligibility':False,'blocking_reasons':['scheduler_not_available'],'earliest_estimated_request_time':None}
    reasons=list(value['blocking_reasons'])
    observed=value.get('observed_at')
    if not observed or not 0<=(now-aware(observed)).total_seconds()<=10:reasons.append('scheduler_snapshot_stale')
    if health.get('state')!='RUNNING':reasons.append('collector_not_running')
    if health.get('history_pending') or health.get('history_processing'):reasons.append('historical_work_inflight')
    if health.get('history_paused'):reasons.append('operator_or_safety_pause')
    if len(reasons)>len(value['blocking_reasons']):
        value.update(current_historical_eligibility=False,earliest_estimated_request_time=None,blocking_reasons=list(dict.fromkeys(reasons)))
    return value


def gap_projection(path):
    from .common import load
    try:
        snapshot=load(path,2097152)
        if snapshot.get('policy')!='IMDC_CAPTURE_COVERAGE_v1':return None
        rows=[]
        for pos,row in enumerate(snapshot['rows']):
            if pos>=42 and not row.get('audited_night') and row['wait_reason'] not in ('night_post_session_verified','night_total_unverified'):continue
            scope=row['scope'];wait=row['wait_reason']
            night_attempt=snapshot.get('attempts',{}).get(row.get('night_request_id'))
            if (wait=='waiting_history_eligibility' and night_attempt and night_attempt['state']=='FAILED'
                and night_attempt['reason']=='gap_coverage_review_required'):
                wait=night_attempt['reason']
            post=None
            if wait in ('night_post_session_verified','night_total_unverified'):
                source,=[s for s in row['sources'] if s.get('kind')=='night_ohlcv_review']
                if (not night_attempt or source['request_id']!=night_attempt['request_id']
                        or source['scope']!=scope or source['gap_id']!=row['night_request_id']
                        or source['reference'].get('digest',source['digest'])!=source['digest']):
                    raise ValueError('night_projection_mismatch')
                post={k:source[k] for k in ('request_id','source_rows','manifest_sha256','decision_sha256','review_sha256',
                    'minutes','volume','groups','last_ohlcv',
                    'exact_month_verified','ordered_groups_verified','minute_ohlcv_verified','post_session_only',
                    'native_tick_repair_eligible','completeness')}
                post.update(basis=source.get('basis'),tail_rows=source.get('tail_rows',1),tail_total_lots=source.get('tail_total_lots',source.get('tail_lots')),
                            **{k:source.get(k) for k in ('tail_row','tail_lots','tail_price','tail_offset_ns','live_total','verified_until','unverified_rows','unverified_lots')},
                            total_verified=source.get('total_verified',True))
            covered=[{k:segment.get(k) for k in ('first','last','first_total','last_total','run')} for segment in row['coverage'][:16]]
            gaps=[{**{k:g.get(k) for k in ('id','left','right','missing_volume','reason')},
                   'attempt':snapshot.get('attempts',{}).get(g.get('id'))} for g in row['gaps'][:16]]
            rebuilt=[{k:g.get(k) for k in ('id','left','right','missing_volume','verified_source')} for g in row['repaired'][:16]]
            observed=[{'first':v['first']['exchange_at'],'last':v['last']['exchange_at']} for v in row['observed'][:12]]
            rows.append({'scope':scope,'post_session':post,'coverage':covered,'gaps':gaps,'repaired':rebuilt,
                         'audited_night':row.get('audited_night',False),'confirmed':row.get('confirmed',[]),
                         'verified_request':(row.get('verified_night') or {}).get('request_id'),
                         'local_history':row.get('local_history'),'night_attempt':night_attempt,'sources':row['sources'][:12],'observed':observed,'interruptions':row['interruptions'][:8],
                         'quality':row['quality'],'wait_reason':wait,'completeness':row['completeness'],'priority':row['priority']})
        return {'state':snapshot['state'],'observed_at':snapshot.get('observed_at'),'rows':rows}
    except (ValueError,OSError,KeyError,TypeError):
        return None

