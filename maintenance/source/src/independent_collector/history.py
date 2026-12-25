"""SDK-free hist_v2 Raw/Parquet write, readback and recoverable publication."""
from pathlib import Path
import json,os,hashlib,math,time
from .common import Calendar,file_sha,atomic,load,stamp,digest,history_product
from .history_schema import FIELDS,SCHEMA_VERSION,TickContentError,validate_ticks,quote_quality,field_types

def _deps(dependencies):
    if dependencies:
        import sys;sys.path.insert(0,str(Path(dependencies).resolve()))
    import zstandard as zstd
    return zstd

def _write_raw(folder,payload,max_bytes,zstd):
    part=folder/'raw.json.zst.part';count=0;digest=hashlib.sha256()
    try:
        with part.open('xb') as f:
            try:
                with zstd.ZstdCompressor(level=3).stream_writer(f,closefd=False) as writer:
                    for chunk in json.JSONEncoder(sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=True).iterencode(payload):
                        b=chunk.encode('utf-8')
                        if count+len(b)>max_bytes:raise ValueError('raw_serialization_capacity_boundary')
                        writer.write(b);count+=len(b);digest.update(b)
            finally:f.flush();os.fsync(f.fileno())
    except Exception as error:
        error.preservation_boundary={'reason':type(error).__name__,'decoded_prefix_bytes_passed_to_compressor':count,
            'decoded_limit_bytes':max_bytes,'decoded_prefix_sha256':digest.hexdigest(),'partial_file':'raw.json.zst.part','full_raw_verified':False}
        raise
    part.rename(folder/'raw.json.zst')
    return {'sha256':digest.hexdigest(),'decoded_bytes':count,'complete':True}

def _failed(folder,payload,meta,error,raw_state=None,boundary=None,*,verified=False):
    n=len(payload.get('ts',[])) if isinstance(payload,dict) and isinstance(payload.get('ts'),(list,tuple)) else None
    domain=('preservation' if raw_state is None else 'temporal' if str(error) in ('source_time_order_decreased','invalid_integer_timestamp','official_day_unverified','unverified_timestamp_semantics') else 'readback' if 'readback' in str(error) or 'Parquet_' in str(error) else 'schema')
    v={'status':'FAILED','DatasetGeneration':'hist_v2','SchemaVersion':SCHEMA_VERSION,'FailureDomain':domain,
       'RowCount':n or 0,'TradeObserved':bool(n and isinstance(payload,dict) and isinstance(payload.get('close'),(list,tuple)) and isinstance(payload.get('volume'),(list,tuple))),
       'FullEightFieldsAcquired':False,'SourceType':'HistoricalBackfill','ContractType':'R1','Product':history_product(meta.get('requested_contract')),
       'OfficialTradingDate':meta.get('requested_date'),'TradingDateSemantics':'REQUESTED_DATE_PAYLOAD_NOT_QUALIFIED','path':str(folder.resolve()),
       'FileIntegrity':'RAW_RETAINED_NOT_PUBLISHED' if raw_state else 'INCOMPLETE',
       'SchemaIntegrity':'FAILED' if domain=='schema' else 'NOT_VERIFIED',
       'TemporalIntegrity':'FAILED' if domain=='temporal' else 'NOT_VERIFIED',
       'QuoteAvailability':'NOT_QUALIFIED','SessionCoverage':'NOT_VERIFIED','SourceCompleteness':'UNKNOWN','ContractVerified':False,
       'reason':str(error)[:256],'error_type':type(error).__name__,'row_count':n,'request':meta,
       'raw_response_sha256':raw_state.get('sha256') if raw_state else None,
       'RawCompleteSDKExport':bool(raw_state and raw_state.get('complete') and boundary is None),
       'RawEncoding':'SDK_decoded_JSON; Python_nonfinite_extensions_when_present; not_wire_bytes',
       'PreservationBoundary':boundary,'retained_files':[p.name for p in folder.iterdir() if p.is_file()],
       'RawRoundTripVerified':verified,'no_completed_day':True,'RequiresOperatorReview':True}
    if isinstance(payload,dict):
        v['SDKFields']=list(payload)[:1024]
        v['RawFields']=list(payload)[:1024] if raw_state else [];v['ParquetFields']=[]
        v['FieldTypes']=field_types(payload);v['RawOnlyFields']=[k for k,x in payload.items() if not isinstance(x,(list,tuple))]
        v['ArrayLengths']={k:len(x) for k,x in payload.items() if isinstance(x,(list,tuple))}
        v['MissingSDKFields']=[k for k in FIELDS if k not in payload]
        if n is not None:v['QuoteQuality']={'Metrics':quote_quality(payload,n),'Denominator':n}
    v['files']={p.name:{'sha256':file_sha(p),'bytes':p.stat().st_size} for p in folder.iterdir() if p.is_file()}
    v['RetainedFileSHA256']={k:x['sha256'] for k,x in v['files'].items()}
    atomic(folder/'validation_failure.json',v)
    return v

def save_snapshot_failure(root,request_id,evidence,meta,max_bytes=268435456,dependencies=None):
    folder=Path(root)/'.staging'/request_id;folder.mkdir(parents=True,exist_ok=False)
    atomic(folder/'request.json',meta);raw=None
    try:raw=_write_raw(folder,evidence.get('payload'),max_bytes,_deps(dependencies))
    except Exception as error:evidence={**evidence,'raw_save_error':type(error).__name__}
    boundary={k:v for k,v in evidence.items() if k!='payload'}
    v=_failed(folder,evidence.get('payload'),meta,ValueError('SDK_snapshot_failed'),raw,boundary)
    return {'FailureRecordOnly':True,'OfficialTradingDate':meta['requested_date'],
            'evidence_path':str(folder/'validation_failure.json'),'reason':v['reason']}

def _same(a,b):
    if isinstance(a,float) and isinstance(b,float) and math.isnan(a) and math.isnan(b):return True
    if isinstance(a,bool)!=isinstance(b,bool):return False
    if isinstance(a,float) and isinstance(b,float):return a.hex()==b.hex()
    return a==b

def _verify_raw(folder,raw_state,max_bytes,zstd):
    digest=hashlib.sha256();size=0
    with (folder/'raw.json.zst').open('rb') as f:
        with zstd.ZstdDecompressor().stream_reader(f) as reader:
            while True:
                b=reader.read(min(65536,max_bytes-size+1))
                if not b:break
                size+=len(b)
                if size>max_bytes:raise ValueError('raw_readback_capacity_boundary')
                digest.update(b)
    if size!=raw_state['decoded_bytes'] or digest.hexdigest()!=raw_state['sha256']:raise ValueError('raw_readback_mismatch')
    return size

def verify_roundtrip(folder,payload,columns,raw_state,max_bytes,dependencies=None,*,parquet='ticks.parquet'):
    zstd=_deps(dependencies)
    import pyarrow.parquet as pq
    size=_verify_raw(folder,raw_state,max_bytes,zstd)
    pf=pq.ParquetFile(folder/parquet)
    if pf.schema_arrow.names!=list(columns):raise ValueError('Parquet_field_mismatch')
    offset=0
    for batch in pf.iter_batches(batch_size=4096,use_threads=False):
        actual=batch.to_pydict()
        for k,values in actual.items():
            expected=columns[k][offset:offset+len(values)]
            if len(values)!=len(expected) or any(not _same(a,b) for a,b in zip(values,expected)):
                raise ValueError('Parquet_value_or_precision_mismatch:'+k)
        offset+=batch.num_rows
    if offset!=len(payload['ts']):raise ValueError('Parquet_row_count_mismatch')
    return {'RawDecodedBytesSHAEqual':True,'AllParquetColumnsRowsEqual':True,'Rows':offset,
            'SDKArrayFieldsChecked':[k for k in payload if isinstance(payload[k],(list,tuple))],
            'RawDecodedBytes':size,'Verified':True}

def stage_minutes(root,request_id,payload,meta,calendar_value,dependencies=None):
    from datetime import timezone
    zstd=_deps(dependencies)
    import pyarrow as pa
    import pyarrow.parquet as pq
    from .common import aware,integer
    plan=meta['MinuteBarPlan'];day=plan['day']
    folder=Path(root)/'.staging'/request_id;folder.mkdir(parents=True,exist_ok=False)
    atomic(folder/'request.json',meta)
    max_bytes=4*1024**2  # decoded worker safety limit, unrelated to broker usage
    raw=None
    try:
        raw=_write_raw(folder,payload,max_bytes,zstd)
        fields=('ts','Open','High','Low','Close','Volume','Amount')
        if set(payload)!=set(fields) or not all(isinstance(payload[k],list) for k in fields):
            raise ValueError('minute_history_schema')
        rows=len(payload['ts'])
        if not 0<rows<=2880 or any(len(payload[k])!=rows for k in fields):
            raise ValueError('minute_history_shape')
        session=next(s for s in Calendar(calendar_value).sessions if s['trading_date']==day and s['kind']=='day')
        if (session['start']!=plan['start'] or session.get('end_by_contract_month',{}).get(plan['month'],session['end'])!=plan['end']
                or plan['month'] in session.get('excluded_contract_months',[])):
            raise ValueError('minute_history_official_session')
        beginning=int(aware(plan['start']).replace(tzinfo=timezone.utc).timestamp())*10**9
        ending=int(aware(plan['end']).replace(tzinfo=timezone.utc).timestamp())*10**9
        interval=60*10**9
        last=0;qualified=[]
        for ts,o,h,l,c,v,a in zip(*(payload[k] for k in fields)):
            if (not integer(ts,1) or ts<=last or ts%interval or not integer(v)
                    or not all(type(x) in (int,float) and math.isfinite(x) for x in (o,h,l,c,a))
                    or not 0<l<=min(o,c)<=max(o,c)<=h or a<0):
                raise ValueError('minute_history_values')
            last=ts
            if beginning<ts<=ending:qualified.append(ts)
        expected=list(range(beginning+interval,ending+1,interval))
        # An empty or incomplete day is still saved with its exact row scope.
        data=folder/'kbars.parquet'
        cols={k:payload[k] for k in fields}
        arrow=pa.table(cols)
        pq.write_table(arrow,data,compression='zstd')
        with data.open('r+b') as f:os.fsync(f.fileno())
        readback=verify_roundtrip(folder,payload,cols,raw,max_bytes,dependencies,parquet=data.name)
    except Exception as error:
        _failed(folder,payload,meta,error,raw)
        raise
    final=Path(root)/'TMF/minute'/plan['contract']/day[:4]/day[5:7]/day/request_id
    m={**meta,'SchemaVersion':'minute_bars_v1','OfficialTradingDate':day,'request_id':request_id,
       'ValidationStatus':'VALIDATED' if qualified==expected else 'PARTIAL',
       'MinuteRowsInOfficialSession':len(qualified),'ExpectedMinutes':len(expected),
       'NativeTickCompleteness':'NOT_APPLICABLE','RawCompleteSDKExport':True,
       'raw_response_sha256':raw['sha256'],'RoundTripVerification':readback,
       'files':{p.name:{'sha256':file_sha(p),'bytes':p.stat().st_size} for p in (folder/'raw.json.zst',data)},
       'stage':str(folder.resolve()),'final':str(final.resolve()),'DownloadedAt':stamp()}
    atomic(folder/'manifest.json',m)
    return m

def stage(root,request_id,payload,meta,calendar_value,max_bytes=268435456,dependencies=None):
    zstd=_deps(dependencies)
    import pyarrow as pa
    import pyarrow.parquet as pq
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    folder=Path(root)/'.staging'/request_id;folder.mkdir(parents=True,exist_ok=False)
    atomic(folder/'request.json',meta);raw_state=None;timings={};stage_start=time.perf_counter_ns()
    try:
        t=time.perf_counter_ns()
        raw_state=_write_raw(folder,payload,max_bytes,zstd)
        timings['RawSaveMs']=(time.perf_counter_ns()-t)/1000000;t=time.perf_counter_ns()
        calendar=Calendar(calendar_value)
        info,columns=validate_ticks(payload,meta,calendar)
        timings['SchemaValidationMs']=(time.perf_counter_ns()-t)/1000000;t=time.perf_counter_ns()
        data=folder/'ticks.parquet';pq.write_table(pa.table(columns),data,compression='zstd')
        with data.open('r+b') as f:os.fsync(f.fileno())
        timings['ParquetWriteMs']=(time.perf_counter_ns()-t)/1000000;t=time.perf_counter_ns()
        verified=verify_roundtrip(folder,payload,columns,raw_state,max_bytes,dependencies)
        timings['FullRoundTripMs']=(time.perf_counter_ns()-t)/1000000
        schema=pq.ParquetFile(data).schema_arrow
        for field in schema:
            if field.name in info['FieldTypes']:info['FieldTypes'][field.name]['ParquetType']=str(field.type)
    except TickContentError as error:
        # Only the history worker reads the compressed export. No reordering or publication.
        if (meta.get('GapRepairPlan') or meta.get('MinuteBarPlan') or
            meta.get('timestamp_semantics')!='Taipei_naive_epoch_ns' or
            not meta.get('ClosedNightScope') and
            not any(s['trading_date']==meta['requested_date'] and s['kind']=='day' for s in calendar.sessions)):
            _failed(folder,payload,meta,error,raw_state)
            raise
        try:
            _verify_raw(folder,raw_state,max_bytes,zstd)
            if file_sha(folder/'request.json')!=digest(meta):raise ValueError('request_readback_mismatch')
        except Exception as verification:
            _failed(folder,payload,meta,error,raw_state,{'reason':'failure_readback_failed','error':type(verification).__name__})
            raise
        failure=_failed(folder,payload,meta,error,raw_state,verified=True)
        # Carry proof of this invocation across the process boundary, not just an error string.
        error.verified_failure_sha256=digest(failure)
        raise
    except Exception as error:
        _failed(folder,payload,meta,error,raw_state,None if raw_state else getattr(error,'preservation_boundary',{'reason':'raw_save_incomplete_or_capacity'}))
        raise
    day=meta['requested_date'];repair=meta.get('GapRepairPlan')
    if repair:
        from .gap_coverage import range_proof
        import re
        code=repair['contract']
        night=repair['query_type']=='AllDay'
        if not re.fullmatch(r'TMF[A-L]\d',code):raise ValueError('invalid_actual_contract_path')
        try:
            if info['SchemaIntegrity']!='VALIDATED' or (not night and info['SessionCoverage']['Status']=='PARTIAL'):
                raise ValueError('repair_schema_or_session_unverified')
            if night:
                from .night_plan import validate_plan
                from .night_proof import night_proof
                validate_plan(repair,Calendar(calendar_value))
                if (meta['requested_contract'],day,meta['requested_query_type'],meta['contract_type'])!=(
                        code,repair['day'],'AllDay','ACTUAL_MONTH_NIGHT'):
                    raise ValueError('night_request_or_quality_mismatch')
                partial = info['SessionCoverage']['Status']=='PARTIAL'
                if info['RequiresOperatorReview'] and not partial:
                    raise ValueError('night_request_or_quality_mismatch')
                proof=night_proof(payload,repair,partial=(info,columns) if partial else None)
                if not partial and not proof['coverage_verified']:
                    # Published for use, but nothing proves its total. Keep it listed for review.
                    info.update(RequiresOperatorReview=True,ValidationStatus='PARTIAL')
            else:
                proof=range_proof(payload,repair)
        except (ValueError,KeyError,TypeError) as error:
            proof={'coverage_verified':False,'reason':str(error)[:120]}
            info.update(RequiresOperatorReview=True,ValidationStatus='PARTIAL')
        ok=proof['coverage_verified']
        info.update(ContractType='ACTUAL_MONTH_NIGHT' if night else 'ACTUAL_MONTH_RANGE',ContractVerified=ok,ActualContract=code if ok else None,
                    ActualDeliveryMonth=repair['month'] if ok else None,GapCoverageProof=proof,
                    actual_contract_code=code if ok else None,actual_delivery_month=repair['month'] if ok else None,
                    contract_verified=ok,
                    CoverageScope='closed_night_only' if night else 'bounded_trade_gap_only',LiveArrivalRateEligible=False)
        if night and ok:info['SourceCompleteness']='VERIFIED_CLOSED_NIGHT' if proof.get('total_verified',True) else 'CLOSED_NIGHT_TOTAL_UNVERIFIED'
        final=Path(root)/'TMF/actual'/code/day[:4]/day[5:7]/day/request_id
    else:
        final=Path(root)/info['Product']/'R1'/day[:4]/day[5:7]/day/request_id
    m={**meta,**info,'request_id':request_id,'DownloadedAt':stamp(),'FetchedAt':meta.get('fetched_at'),
       'SourceSHA256':meta.get('SourceSHA256'),'raw_response_sha256':raw_state['sha256'],'RawCompleteSDKExport':True,
       'RawEncoding':'SDK_decoded_JSON; Python_nonfinite_extensions_when_present; not_wire_bytes',
       'RoundTripVerification':verified,'FileIntegrity':'VALIDATED',
       'FullEightFieldsAcquired':not info['MissingSDKFields'] and info['SchemaIntegrity']=='VALIDATED',
       'files':{p.name:{'sha256':file_sha(p),'bytes':p.stat().st_size} for p in (folder/'raw.json.zst',data)},
       'stage':str(folder.resolve()),'final':str(final.resolve()),'SourceRawWireBytes':'unavailable_SDK_decoded_response',
       'resolved_contract_is_not_historical_month_proof':True,'Timings':{**timings,'WorkerStageMs':(time.perf_counter_ns()-stage_start)/1000000}}
    if not repair:
        from .boundary import classify
        m['HistoricalCloseBoundaryReview']=classify(payload,meta,Calendar(calendar_value),info,verified)
    atomic(folder/'manifest.json',m)
    return m

def verify_files(folder,m):
    for name,info in m['files'].items():
        if Path(name).name!=name:raise ValueError('publication_path_escape')
        p=folder/name
        if p.stat().st_size!=info['bytes'] or file_sha(p)!=info['sha256']:raise ValueError('publication_hash_mismatch')
    if load(folder/'manifest.json')!=m:raise ValueError('publication_manifest_mismatch')

def publish(m,root):
    root=Path(root).resolve();src=Path(m['stage']);final=Path(m['final'])
    minute=m.get('MinuteBarPlan')
    target=root/('TMF/minute' if minute else 'TMF/actual' if m.get('GapRepairPlan') else history_product(m.get('requested_contract'))+'/R1')
    if not src.resolve().is_relative_to(root/'.staging') or not final.resolve().is_relative_to(target):raise ValueError('publication_outside_owned_root')
    if m.get('GapRepairPlan'):
        plan=m['GapRepairPlan'];day=plan['day']
        expected=target/plan['contract']/day[:4]/day[5:7]/day/m['request_id']
        if final.resolve()!=expected.resolve():raise ValueError('gap_publication_path_identity')
    if minute:
        day=minute['day']
        if final.resolve()!=(target/minute['contract']/day[:4]/day[5:7]/day/m['request_id']).resolve():
            raise ValueError('minute_publication_path_identity')
    if m.get('SchemaVersion')!=('minute_bars_v1' if minute else SCHEMA_VERSION) or not m.get('RoundTripVerification',{}).get('Verified'):raise ValueError('hist_v2_readback_required')
    if final.exists():verify_files(final,m);return
    verify_files(src,m);final.parent.mkdir(parents=True,exist_ok=True)
    os.rename(src,final) # Same-volume directory rename. No replacement of a previous day/version.
    verify_files(final,m)

def recover_publications(state,root):
    results=[]
    for r in state.db.execute("SELECT * FROM publication WHERE state='PREPARED'").fetchall():
        m=json.loads(r['manifest'])
        try:publish(m,root);state.commit_publication(r['id'],{'recovered':True,'shared_usage_delta':'UNKNOWN'});results.append({'id':r['id'],'recovered':True})
        except (OSError,ValueError):results.append({'id':r['id'],'recovered':False,'reason':'missing_or_mismatched_publication'})
    return results
