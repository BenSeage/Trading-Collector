"""Historical-only close exceptions; never changes timestamps, calendars, or row labels."""
from bisect import bisect_right
from collections import Counter
from .common import aware,digest,stamp
from .history_schema import FIELDS,wall_ns

POLICY={'Version':'HCB-001-r001','MaxOffsetNs':100000000,'MaxRowsPerSessionKind':1,
        'HistoricalCompletedOfficialDayOnly':True,'OfficialCalendarExtension':False,
        'NormalInSessionClassification':False,'TradingEngineOrSignalUse':False,
        'ResearchEligibilityGranted':False,'SupplierTimingBoundVerified':False}
POLICY_SHA=digest(POLICY)
# A closing auction often prints several trades. They stay isolated exactly like a single one.
SEVERAL={**POLICY,'Version':'HCB-002-r001','MaxRowsPerSessionKind':None}
POLICIES={digest(p):p for p in (POLICY,SEVERAL)}
NO_NIGHT='expected_session_not_observed'

def classify(payload,meta,calendar,info,roundtrip):
    result={'Policy':dict(POLICY),'PolicySHA256':POLICY_SHA,'EligibleNonblockingBoundaryOnly':False,
            'BoundaryExceptions':[],'OriginalReviewReasons':list(info.get('ReviewReasons',[]))}
    def reject(reason):return {**result,'Reason':reason}
    if meta.get('requested_contract') not in ('TMFR1','MXFR1') or meta.get('requested_query_type')!='AllDay' or meta.get('source')!='Shioaji_HistoricalTicks':return reject('not_authorized_historical_TMF_AllDay_source')
    day=meta.get('requested_date')
    # An MTX night asked under a civil holiday. Its own calendar holds the night, so no day session is needed.
    closed=meta.get('ClosedNightScope') if meta['requested_contract']=='MXFR1' else None
    if closed:day=closed['day']
    try:completed=calendar.completed(aware(meta.get('fetched_at') or meta.get('FetchedAt')))
    except (TypeError,ValueError):return reject('completed_day_evidence_missing')
    if (not closed and day not in completed) or info.get('MappedOfficialTradingDate' if closed else 'OfficialTradingDate')!=day:return reject('official_day_not_completed_or_mismatched')
    if not all(roundtrip.get(k) is True for k in ['Verified','RawDecodedBytesSHAEqual','AllParquetColumnsRowsEqual']):return reject('full_roundtrip_not_verified')
    if info.get('SchemaIntegrity')!='VALIDATED' or info.get('TemporalIntegrity')!='VALIDATED' or info.get('MissingSDKFields') or info.get('NullValueFields'):return reject('schema_or_temporal_block')
    if result['OriginalReviewReasons']!=['session_coverage_partial']:return reject('not_isolated_session_boundary_review')
    n=info.get('RowCount')
    if type(n) is not int or n<1 or any(not isinstance(payload.get(k),(list,tuple)) or len(payload[k])!=n for k in FIELDS):return reject('eight_field_alignment_failed')
    if any(isinstance(a,(list,tuple)) and len(a)!=n for a in payload.values()):return reject('SDK_array_alignment_failed')
    times=payload['ts']
    if any(type(t) is not int or t<0 for t in times) or any(a>b for a,b in zip(times,times[1:])):return reject('time_order_or_type_invalid')
    metrics=info.get('QuoteQuality',{}).get('Metrics',{})
    if not metrics.get('ValidTwoSidedQuoteRows') or any(metrics.get(k,0) for k in ['MissingQuoteRows','NegativeValueRows','NonFiniteRows','InvalidQuoteTypeRows','LockedQuoteRows','CrossedQuoteRows']):return reject('other_quote_quality_block')
    expected={s['kind'] for s in calendar.sessions if s['trading_date']==day}
    coverage=info.get('SessionCoverage',{})
    if closed:expected={'night'}
    if not closed and 'day' not in expected or set(coverage.get('ExpectedSessions',[]))!=expected:return reject(NO_NIGHT)
    intervals=sorted([(wall_ns(s['begin']),wall_ns(s['finish']),s) for s in calendar.sessions],key=lambda x:x[0]);starts=[s[0] for s in intervals]
    target=[v for v in intervals if v[2]['trading_date']==day];seen=set();counts=Counter()
    for row,t in enumerate(times):
        i=bisect_right(starts,t)-1
        normal=intervals[i][2] if i>=0 and t<=intervals[i][1] else None
        if normal:
            if normal['trading_date']!=day:return reject('row_in_another_official_day_or_session')
            seen.add(normal['kind']);continue
        matches=[(end,s) for begin,end,s in target if 0<t-end<=POLICY['MaxOffsetNs']]
        if len(matches)!=1:
            result['RejectedRow']={'source_row':row,'TimestampNs':t}
            return reject('unclassified_row_not_unique_permitted_close_exception')
        end,s=matches[0];counts[s['kind']]+=1
        result['BoundaryExceptions'].append({'BoundaryException':True,'source_row':row,'TimestampNs':t,
            'OffsetNs':t-end,'OfficialSessionEnd':s['end'],'OfficialSessionId':s['session_id'],
            'ExpectedOfficialTradingDate':day,'ExpectedSessionKind':s['kind'],
            'NormalInSession':False,'ResearchEligible':False,'TradingOrSignalEligible':False,
            'OriginalSDKRow':{k:payload[k][row] for k in FIELDS}})
    policy=SEVERAL if max(counts.values(),default=0)>POLICY['MaxRowsPerSessionKind'] else POLICY
    result.update(Policy=dict(policy),PolicySHA256=digest(policy))
    for e in result['BoundaryExceptions']:e['PolicyVersion']=policy['Version']
    # Every row was checked first, so the closing trades of a day without its night stay proven.
    if not expected<=set(coverage.get('ObservedSessions',[])):return reject(NO_NIGHT)
    if not expected<=seen:return reject('expected_session_not_actually_observed')
    if not result['BoundaryExceptions'] or len(result['BoundaryExceptions'])!=info.get('UnassignedRows'):return reject('unassigned_count_mismatch')
    return {**result,'EligibleNonblockingBoundaryOnly':True,'Reason':'isolated_historical_close_exception',
            'OfficialCalendarUnchanged':True,'OriginalRowsAndLabelsUnchanged':True}

def decision(manifest,classification,original_hold,manifest_sha,reviewer_sha):
    policy=POLICIES.get(classification.get('PolicySHA256'))
    if classification.get('EligibleNonblockingBoundaryOnly') is not True or policy is None:raise ValueError('boundary_review_not_eligible')
    if classification.get('Policy')!=policy or manifest.get('FullEightFieldsAcquired') is not True or manifest.get('ReviewReasons')!=['session_coverage_partial']:raise ValueError('boundary_review_policy_or_quality_mismatch')
    exceptions=classification.get('BoundaryExceptions',[]);counts=Counter()
    if not exceptions or len(exceptions)!=manifest.get('UnassignedRows'):raise ValueError('boundary_review_count_mismatch')
    for e in exceptions:
        counts[e['ExpectedSessionKind']]+=1
        if type(e.get('OffsetNs')) is not int or not 0<e['OffsetNs']<=POLICY['MaxOffsetNs'] or (policy is POLICY and counts[e['ExpectedSessionKind']]>1) or e.get('NormalInSession') is not False or e.get('ExpectedOfficialTradingDate')!=manifest['requested_date']:raise ValueError('boundary_review_exception_contract')
    v={'ReviewedAt':stamp(),'RequestId':manifest['request_id'],'OriginalHold':original_hold,
       'OriginalHoldSHA256':digest(original_hold),'OriginalManifestSHA256':manifest_sha,
       'OriginalPublicationManifestDigest':digest(manifest),'OriginalDataFiles':manifest['files'],
       'OriginalQualification':{k:manifest.get(k) for k in ['ValidationStatus','CompletenessStatus','ReviewReasons','SessionCoverage','SourceCompleteness','ContractVerified']},
       'Classification':classification,'PolicyVersion':policy['Version'],'PolicySHA256':digest(policy),
       'ReviewerSourceSHA256':reviewer_sha,'OriginalSourceSHA256':manifest.get('SourceSHA256'),
       'AllowsSubsequentHistoricalJobs':True,'RuntimeSafetyQualification':'MUST_RECHECK_EXISTING_SESSION_QUOTA_DISK_AND_INFLIGHT_GATES',
       'SourceCompleteness':'UNKNOWN','ContractVerified':False,'QuoteRelativeTradeTime':'NOT_VERIFIED',
       'ResearchEligibilityGranted':False,'TradingEngineUseAllowed':False,'OriginalHoldAndJobsPreserved':True}
    return {**v,'DecisionId':digest(v)}

def effective(db,original):
    if not original:return None,None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_review_decisions'").fetchone():return original,None
    row=db.execute('SELECT record FROM history_review_decisions WHERE request_id=? AND hold_sha=? ORDER BY rowid DESC LIMIT 1',(original.get('reference'),digest(original))).fetchone()
    if not row:return original,None
    import json
    v=json.loads(row[0]);core={k:x for k,x in v.items() if k!='DecisionId'}
    if v.get('DecisionId')!=digest(core) or v.get('PolicySHA256') not in POLICIES or v.get('AllowsSubsequentHistoricalJobs') is not True:return original,v
    pub=db.execute("SELECT manifest FROM publication WHERE id=? AND state='COMMITTED'",(original.get('reference'),)).fetchone()
    if not pub or digest(json.loads(pub[0]))!=v.get('OriginalPublicationManifestDigest'):return original,v
    if db.execute("SELECT 1 FROM requests WHERE state IN ('UNKNOWN','INFLIGHT') LIMIT 1").fetchone():return original,v
    return None,v

def inspect_existing(manifest_path,cfg):
    """One explicit owned hist_v2 source, fully bounded, no SDK or source Capture SQL."""
    from pathlib import Path
    import json,hashlib
    from .common import load,Calendar,file_sha
    from .history import verify_files,verify_roundtrip,_deps
    from .history_schema import validate_ticks
    path=Path(manifest_path).resolve();folder=path.parent;root=Path(cfg['historical_storage_root']).resolve()/'TMF/R1'
    if path.name!='manifest.json' or not folder.is_relative_to(root):raise ValueError('review_explicit_owned_hist_v2_required')
    m=load(path)
    if Path(m['final']).resolve()!=folder or m.get('DatasetGeneration')!='hist_v2' or m.get('RawCompleteSDKExport') is not True:raise ValueError('review_source_binding_invalid')
    if set(m.get('files',{}))!={'raw.json.zst','ticks.parquet'} or sum(x['bytes'] for x in m['files'].values())>268435456:raise ValueError('review_source_capacity_or_file_contract')
    verify_files(folder,m);zstd=_deps(cfg.get('dependency_path'))
    with (folder/'raw.json.zst').open('rb') as stream:
        with zstd.ZstdDecompressor().stream_reader(stream) as reader:decoded=reader.read(268435457)
    if len(decoded)>268435456:raise ValueError('review_decoded_capacity_boundary')
    if hashlib.sha256(decoded).hexdigest()!=m['raw_response_sha256']:raise ValueError('review_raw_decoded_SHA_mismatch')
    from .historical_calendar import archive, PIN
    payload=json.loads(decoded)
    if m.get('CalendarSHA256')==PIN:
        calendar=archive(cfg.get('tmf_historical_calendar_sha256'))
        if calendar is None:raise ValueError('review_requires_original_tmf_calendar')
    else:
        calendar=Calendar(load(cfg['official_calendar_path']))
    info,columns=validate_ticks(payload,m,calendar)
    for key in ['RowCount','SessionRows','ReviewReasons','UnassignedRows','SchemaIntegrity','TemporalIntegrity','MissingSDKFields','NullValueFields']:
        if info[key]!=m[key]:raise ValueError('review_original_validation_mismatch:'+key)
    if info['QuoteQuality']['Metrics']!=m['QuoteQuality']['Metrics']:raise ValueError('review_quote_metrics_mismatch')
    if set(columns)!=set(m.get('ParquetFields',[])):raise ValueError('review_Parquet_field_set_mismatch')
    # Raw JSON sorts keys; bind only column order to the original manifest, never row order or values.
    columns={k:columns[k] for k in m['ParquetFields']}
    roundtrip=verify_roundtrip(folder,payload,columns,{'sha256':m['raw_response_sha256'],'decoded_bytes':len(decoded)},268435456,cfg.get('dependency_path'))
    classification=classify(payload,m,calendar,info,roundtrip)
    zero=[]
    for i in range(len(payload['ts'])):
        if all(payload[k][i]==0 for k in ('bid_price','bid_volume','ask_price','ask_volume')) and len(zero)<32:
            zero.append({'source_row':i,**{k:payload[k][i] for k in FIELDS}})
    assessment={'ManifestPath':str(path),'ManifestSHA256':file_sha(path),'SourceFiles':m['files'],
                'DecodedRawSHA256':m['raw_response_sha256'],'DecodedRawBytes':len(decoded),'RoundTripVerification':roundtrip,
                'Classification':classification,'ZeroQuoteRowsFirst32':zero,'AllZeroQuoteRowCount':info['QuoteQuality']['Metrics']['AllZeroQuoteRows'],
                'RawAndParquetUnmodified':True,'OfficialCalendarSHA256':PIN if m.get('CalendarSHA256')==PIN else file_sha(cfg['official_calendar_path'])}
    return m,classification,assessment
