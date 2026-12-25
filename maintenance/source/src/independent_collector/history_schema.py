"""hist_v2: explicit field contract and quality classification, never SDK or I/O."""
from datetime import datetime, timezone
from bisect import bisect_right
import math
from .common import TPE, history_product, integer

SCHEMA_VERSION='hist_v2.0'
FIELDS=('ts','close','volume','bid_price','bid_volume','ask_price','ask_volume','tick_type')
QUOTES=('bid_price','bid_volume','ask_price','ask_volume')
DERIVED=('source_row','official_trading_date','civil_date','official_session')

class TickContentError(ValueError):
    """A rejected payload, distinct from a failed snapshot, calendar or storage check."""
    verified_failure_sha256 = None

class SnapshotFailure(ValueError):
    def __init__(self,reason,evidence):
        super().__init__(reason);self.evidence=evidence

def snapshot_ticks(value):
    """Detach bounded exported values; unsupported values retain explicit partial evidence."""
    issues=[];complete=True
    def take(v,depth=0):
        nonlocal complete
        if depth>12:
            complete=False;issues.append('snapshot_depth_limit');return {'$unpreserved_type':type(v).__name__}
        if type(v) is str and len(v)>1048576:
            complete=False;issues.append('snapshot_scalar_size_limit');return {'$truncated_text_length':len(v),'prefix':v[:32]}
        if type(v) in (int,float,str,bool,type(None)):return v
        if isinstance(v,(list,tuple)):
            if len(v)>2000000:
                complete=False;issues.append('history_row_memory_contract')
                return {'$truncated_array_length':len(v),'prefix':[take(x,depth+1) for x in v[:32]]}
            return [take(x,depth+1) for x in v]
        if isinstance(v,dict):
            out={}
            if len(v)>1024:complete=False;issues.append('snapshot_evidence_field_limit')
            for i,(k,x) in enumerate(v.items()):
                if i>=1024:break
                if type(k) is not str:complete=False;issues.append('non_string_SDK_key');continue
                out[k]=take(x,depth+1)
            return out
        complete=False;issues.append('unsupported_SDK_type:'+type(v).__name__)
        if type(v).__module__=='decimal' and type(v).__name__=='Decimal':return {'$unsupported_decimal':str(v)}
        return {'$unpreserved_type':type(v).__name__}
    result=take(value)
    if not isinstance(value,dict):issues.append('history_response_not_mapping');complete=False
    if issues:raise SnapshotFailure(issues[0],{'payload':result,'RawCompleteSDKExport':complete,
        'OriginalTopLevelFieldCount':len(value) if isinstance(value,dict) else None,
        'PreservedTopLevelFieldCount':len(result) if isinstance(result,dict) else None,
        'reasons':list(dict.fromkeys(issues)),'representation':'bounded_JSON_evidence_not_wire_bytes'})
    return result

def field_types(payload):
    return {k:({'Container':'array','ElementTypes':sorted({type(x).__name__ for x in v})}
               if isinstance(v,(list,tuple)) else {'Container':'scalar','Type':type(v).__name__}) for k,v in payload.items()}

def quote_quality(payload,n,*,sessions=None):
    names=('MissingQuoteRows','ValidBidRows','ValidAskRows','ValidTwoSidedQuoteRows','ZeroBidPriceRows',
           'ZeroAskPriceRows','ZeroBidVolumeRows','ZeroAskVolumeRows','OneSidedQuoteRows','AllZeroQuoteRows',
           'NegativeValueRows','NonFiniteRows','LockedQuoteRows','CrossedQuoteRows','InvalidQuoteTypeRows')
    c=dict.fromkeys(names,0);c['TotalRows']=n
    if sessions is not None:c['NightTwoSidedQuoteRows']=0
    def value(k,i):
        a=payload.get(k);return a[i] if isinstance(a,(list,tuple)) and i<len(a) else None
    def number(v):return type(v) in (int,float)
    def finite(v):return number(v) and math.isfinite(v)
    for i in range(n):
        b,bq,a,aq=[value(k,i) for k in QUOTES];vs=(b,bq,a,aq)
        c['MissingQuoteRows']+=any(v is None for v in vs)
        c['InvalidQuoteTypeRows']+=any(v is not None and not number(v) for v in vs)
        c['NonFiniteRows']+=any(number(v) and not finite(v) for v in vs)
        c['NegativeValueRows']+=any(finite(v) and v<0 for v in vs)
        vb=finite(b) and b>0 and type(bq) is int and bq>0
        va=finite(a) and a>0 and type(aq) is int and aq>0
        c['ValidBidRows']+=vb;c['ValidAskRows']+=va;c['ValidTwoSidedQuoteRows']+=vb and va
        if sessions is not None and sessions[i]=='night' and vb and va:c['NightTwoSidedQuoteRows']+=1
        c['OneSidedQuoteRows']+=vb!=va
        for k,v in [('ZeroBidPriceRows',b),('ZeroAskPriceRows',a),('ZeroBidVolumeRows',bq),('ZeroAskVolumeRows',aq)]:c[k]+=finite(v) and v==0
        c['AllZeroQuoteRows']+=all(finite(v) and v==0 for v in vs)
        c['LockedQuoteRows']+=vb and va and b==a;c['CrossedQuoteRows']+=vb and va and b>a
    return c

def wall_ns(at):
    d=at.astimezone(TPE).replace(tzinfo=None)-datetime(1970,1,1)
    return d.days*86400000000000+d.seconds*1000000000+d.microseconds*1000

def validate_ticks(payload,meta,calendar):
    if not isinstance(payload,dict):raise ValueError('ticks_response_not_mapping')
    if len(payload)>256:raise TickContentError('SDK_field_count_limit')
    if any(type(k) is not str for k in payload):raise ValueError('non_string_SDK_key')
    if set(payload)&set(DERIVED):raise TickContentError('SDK_derived_field_name_collision')
    if not isinstance(payload.get('ts'),(list,tuple)):raise TickContentError('missing_or_non_array_ts')
    n=len(payload['ts']);columns={k:list(v) for k,v in payload.items() if isinstance(v,(list,tuple))}
    if not n:raise TickContentError('empty_response_not_holiday_or_no_trade_proof')
    if any(len(v)!=n for v in columns.values()):raise TickContentError('unequal_column_lengths')
    if any(k in payload and k not in columns for k in FIELDS):raise TickContentError('standard_field_not_array')
    for k,v in payload.items():
        if isinstance(v,dict) or (isinstance(v,(list,tuple)) and any(isinstance(x,(dict,list,tuple)) for x in v)):raise TickContentError('nested_SDK_field_requires_review')
        vals=v if isinstance(v,(list,tuple)) else (v,)
        if any(type(x) not in (int,float,str,bool,type(None)) for x in vals):raise TickContentError('unsupported_SDK_scalar_type')
    for k in ('close','volume'):
        if k in columns and any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in columns[k]):raise TickContentError('invalid_trade_numeric_field')
    for k in ('volume','tick_type','bid_volume','ask_volume'):
        if k in columns and any(v is not None and type(v) is not int for v in columns[k]):raise TickContentError('invalid_integer_column:'+k)
    for k in ('bid_price','ask_price'):
        if k in columns and any(v is not None and type(v) not in (int,float) for v in columns[k]):raise TickContentError('invalid_quote_numeric_type:'+k)
    if not all(integer(t) for t in columns['ts']):raise TickContentError('invalid_integer_timestamp')
    if any(a>b for a,b in zip(columns['ts'],columns['ts'][1:])):raise TickContentError('source_time_order_decreased')
    if meta['timestamp_semantics']!='Taipei_naive_epoch_ns':raise ValueError('unverified_timestamp_semantics')
    intervals=sorted([(wall_ns(s['begin']),wall_ns(s['finish']),s) for s in calendar.sessions],key=lambda x:x[0]);starts=[v[0] for v in intervals]
    labels=[];kinds=[];civil=[];sessions={};unassigned=0
    for t in columns['ts']:
        sec,nano=divmod(t,1000000000);civil.append(datetime.fromtimestamp(sec,timezone.utc).date().isoformat());i=bisect_right(starts,t)-1
        s=intervals[i][2] if i>=0 and t<=intervals[i][1] else None
        if s:
            labels.append(s['trading_date']);kinds.append(s['kind']);key=s['trading_date']+'/'+s['kind'];sessions[key]=sessions.get(key,0)+1
        else:labels.append(None);kinds.append(None);unassigned+=1
    official=meta['requested_date'];closed=meta.get('ClosedNightScope')
    expected={r['kind'] for r in calendar.sessions if r['trading_date']==official}
    if closed:
        from .closed_nights import scope
        if closed!=scope(calendar,official):raise ValueError('closed_night_scope_mismatch')
        official=closed['day'];expected={'night'}
    elif 'day' not in expected:raise ValueError('official_day_unverified')
    if meta.get('GapRepairPlan'):
        expected={meta['GapRepairPlan']['session']}
    observed={k.split('/')[1] for k in sessions if k.startswith(official+'/')};missing=[k for k in FIELDS if k not in columns]
    null_fields=[k for k in FIELDS if k in columns and any(v is None for v in columns[k])]
    night=expected=={'night'} and meta.get('requested_query_type')=='AllDay'
    q=quote_quality(payload,n,sessions=kinds if night else None);quote_present=all(k in columns for k in QUOTES)
    availability=('MISSING_FIELDS' if not quote_present else 'TWO_SIDED_OBSERVED' if q['ValidTwoSidedQuoteRows'] else 'ONE_SIDED_ONLY' if q['OneSidedQuoteRows'] else 'ALL_ZERO' if q['AllZeroQuoteRows']==n else 'NO_VALID_TWO_SIDED_QUOTE')
    # AllDay can contain a day prefix. Validate every row's ownership, but only
    # the closed night is eligible for a coverage proof.
    extra=observed-expected
    if night:
        extra.discard('day')
    session_partial=bool(unassigned or any(d!=official for d in labels) or expected-observed or extra);review=[]
    if missing:review.append('missing_standard_fields')
    if null_fields:review.append('null_standard_values')
    if session_partial:review.append('session_coverage_partial')
    if not q['ValidTwoSidedQuoteRows']:review.append('no_valid_two_sided_quote_observed')
    if night and not q['NightTwoSidedQuoteRows']:review.append('no_valid_night_two_sided_quote')
    if q['NegativeValueRows'] or q['NonFiniteRows']:review.append('nonfinite_or_negative_quote_observed')
    if q['MissingQuoteRows']:review.append('missing_quote_values')
    partial=bool(review)
    info={'DatasetGeneration':'hist_v2','SchemaVersion':SCHEMA_VERSION,'SDKVersion':meta.get('SDKVersion','UNKNOWN'),
          'ValidationStatus':'PARTIAL' if partial else 'VALIDATED','CompletenessStatus':'PARTIAL' if partial else 'UNKNOWN',
          'FileIntegrity':'PENDING_READBACK','SchemaIntegrity':'PARTIAL' if missing or null_fields else 'VALIDATED','TemporalIntegrity':'VALIDATED',
          'SessionCoverage':{'Status':'PARTIAL' if session_partial else 'EXPECTED_SESSIONS_OBSERVED','ExpectedSessions':sorted(expected),'ObservedSessions':sorted(observed),'UnassignedRows':unassigned},
          'FormatStatus':'PARTIAL' if missing else 'VALIDATED','SourceCompleteness':'UNKNOWN','ContractVerified':False,
          'ActualContract':None,'ActualDeliveryMonth':None,'RowCount':n,'Fields':list(payload),'SDKFields':list(payload),'RawFields':list(payload),
          'RawOnlyFields':[k for k in payload if k not in columns],'FieldTypes':field_types(payload),
          'ArrayLengths':{k:len(v) for k,v in columns.items()},'MissingSDKFields':missing,'NullValueFields':null_fields,
          'SessionRows':sessions,'UnassignedRows':unassigned,'ExpectedSessions':sorted(expected),'QuoteFieldsPresent':quote_present,'QuoteAvailability':availability,
          'QuoteQuality':{'Metrics':q,'Denominator':n,'CountingUnit':'row; categories overlap','ResearchQualified':False,'SamplingSemantics':'NOT_VERIFIED'},
          'RequiresOperatorReview':bool(review),'ReviewReasons':review,'FailureReason':';'.join(review) or None,
          'FirstTimestamp':columns['ts'][0],'LastTimestamp':columns['ts'][-1],'TimestampPrecision':'integer_ns',
          'LegalDuplicateRowsRetained':True,'EqualAdjacentTimestamps':sum(a==b for a,b in zip(columns['ts'],columns['ts'][1:])),
          'SourceType':'HistoricalBackfill','ContractType':'R1','Product':history_product(meta.get('requested_contract')),'OfficialTradingDate':meta['requested_date'],
          'CivilDates':sorted(set(civil)),'LiveArrivalRateEligible':False,'ReceivedAt':None,'CallbackTimestamp':None}
    if closed:
        # OfficialTradingDate stays the ledger key of this request, as for every other response.
        info.update(TradingDateSemantics='CIVIL_QUERY_DATE_NOT_A_TRADING_DATE',MappedOfficialTradingDate=official,
                    CoverageScope='closed_night_only')
    columns.update(source_row=list(range(n)),official_trading_date=labels,civil_date=civil,official_session=kinds)
    info['ParquetFields']=list(columns)
    return info,columns
