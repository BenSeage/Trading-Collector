"""Shioaji 1.8 FOP semantics: preserve payload, never invent exchange sequences."""
from bisect import bisect_right
from datetime import datetime,time,timedelta,timezone
import math,re
TPE=timezone(timedelta(hours=8));UTC=timezone.utc
def utc_ns(ns):
    sec,nano=divmod(ns,1000000000)
    return datetime.fromtimestamp(sec,UTC).strftime('%Y-%m-%dT%H:%M:%S')+f'.{nano:09d}+00:00'
def scalar(value):
    if isinstance(value,dict) and '$decimal' in value:return value['$decimal']
    return value
def numeric(value,integer=False):
    if value is None or isinstance(value,bool):return None
    try:v=float(scalar(value))
    except (ValueError,TypeError,OverflowError):return None
    if not math.isfinite(v) or (integer and not v.is_integer()):return None
    return int(v) if integer else v
def exchange_clock(raw,accessors):
    value=raw.get('datetime',accessors.get('datetime'))
    if isinstance(value,(list,tuple)):at=datetime(*value)
    elif isinstance(value,str):at=datetime.fromisoformat(value)
    elif raw.get('date') and raw.get('time'):at=datetime.fromisoformat(str(raw['date'])+'T'+str(raw['time']))
    else:return None
    if at.tzinfo is None:at=at.replace(tzinfo=TPE)
    return at.astimezone(UTC).isoformat()
class Calendar:
    def __init__(self,value):
        self.value=value;self.version=value['version'];self.sessions=value['sessions']
        # One index per published calendar. Both callback and writer use it.
        self._bounds=[]
        disjoint=True
        previous_end=None
        for row in self.sessions:
            start=datetime.fromisoformat(row['start'])
            end=datetime.fromisoformat(row['end'])
            overrides={k:datetime.fromisoformat(v) for k,v in row.get('end_by_contract_month',{}).items()}
            if start.tzinfo is None or end.tzinfo is None or any(t.tzinfo is None for t in overrides.values()):
                raise ValueError('aware official session boundaries required')
            # Both endpoints are inclusive. Retain original first-match order
            # if sessions touch, overlap or arrive out of chronological order.
            if previous_end is not None and start<=previous_end:disjoint=False
            previous_end=max([start,end,*overrides.values()])
            self._bounds.append((start,end,overrides,row))
        self._starts=[item[0] for item in self._bounds] if disjoint else None
    def resolve(self,exchange_time,month):
        if exchange_time is None:return None
        at=datetime.fromisoformat(exchange_time)
        candidates=self._bounds
        if self._starts is not None:
            index=bisect_right(self._starts,at)-1
            if index<0:return None
            candidates=(self._bounds[index],)
        for start,end,overrides,row in candidates:
            if start<=at<=overrides.get(month,end):
                label=row.get('end_by_contract_month',{}).get(month,row['end'])
                return dict(row,end=label,calendar_version=self.version)
        return None
def normalize(envelope,contracts,calendar):
    raw=envelope.raw;flags=[];code=str(raw.get('code') or '') or None;contract=contracts.get(code,{})
    try:exchange=exchange_clock(raw,envelope.accessors)
    except (ValueError,TypeError,OverflowError):exchange=None;flags.append('invalid_exchange_timestamp')
    if envelope.kind!='Connection' and not contract:flags.append('unknown_actual_contract')
    if envelope.kind in ['Tick','BidAsk'] and not contract.get('ContractMonth'):flags.append('actual_contract_month_unavailable')
    session=calendar.resolve(exchange,contract.get('ContractMonth')) if calendar else None
    if envelope.kind!='Connection' and session is None:flags.append('official_calendar_unavailable_for_event')
    if session and session.get('review_pending'):flags.append('calendar_review_pending')
    def vector(key):
        value=raw.get(key)
        if value is None:return None
        if not isinstance(value,(list,tuple)):flags.append('invalid_'+key);return None
        parsed=[numeric(x,integer=key.endswith('volume')) for x in value]
        if any(x is None for x in parsed):flags.append('invalid_'+key+'_value')
        return parsed
    price=numeric(raw.get('close'));volume=numeric(raw.get('volume'),True);sim=raw.get('simtrade')
    if envelope.kind=='Tick':
        if price is None or price<=0 or volume is None or volume<=0:flags.append('invalid_trade_price_or_volume')
        if sim is None:flags.append('simtrade_status_unavailable')
    received=utc_ns(envelope.wall_ns)
    if exchange is not None and datetime.fromisoformat(exchange)>datetime.fromisoformat(received)+timedelta(seconds=1):flags.append('exchange_clock_ahead_of_receive_over_one_second')
    return {'CaptureRunId':envelope.run_id,'LocalEventSequence':envelope.local_sequence,'CallbackEntrySequence':envelope.callback_entry_sequence or None,
        'SourceVersion':envelope.source_version,'EnqueuedPerfCounterNs':envelope.enqueued_perf_ns,'DurationClock':'perf_counter_ns','LocalSequenceDefinition':'single_writer_fifo_dequeue_v2_not_exchange_or_callback_entry_order','ReceivedAtUtc':received,'ReceivedWallClockNs':envelope.wall_ns,
        'MonotonicTimestampNs':envelope.monotonic_ns,'ExchangeTimestamp':exchange,'ExchangeEventSequence':None,
        'ContractCode':code,'ContractMonth':contract.get('ContractMonth'),'Product':contract.get('Product'),'SubscriptionAlias':contract.get('SubscriptionAlias'),
        'TradingDate':session['trading_date'] if session else None,'SessionId':session['session_id'].replace('TX-',(contract.get('Product') or 'unknown')+'-',1) if session else None,
        'SessionKind':session['kind'] if session else None,'CalendarVersion':calendar.version if calendar else None,'QuoteType':envelope.kind,
        'TradePrice':price,'TradeVolume':volume,'TotalVolume':numeric(raw.get('total_volume'),True),'TickType':numeric(raw.get('tick_type'),True),
        'BidPrices':vector('bid_price'),'BidVolumes':vector('bid_volume'),'AskPrices':vector('ask_price'),'AskVolumes':vector('ask_volume'),
        'SimTrade':sim if isinstance(sim,bool) else None,'RawPayload':raw,'CapturedAccessors':envelope.accessors,'Exchange':envelope.exchange,
        'DataQualityFlags':flags,'Source':'existing_Shioaji_callback' if envelope.kind in ['Tick','BidAsk','Connection'] else 'research_controller_metadata','SDKVersion':envelope.sdk_version,'DataMode':envelope.mode,
        'TickTypeInterpretation':'provider_classification_not_verified_exchange_aggressor','VolumeUnit':'provider_one_sided_contracts_no_division_by_two',
        'RawPayloadIsSDKDecodedObject':envelope.kind in ['Tick','BidAsk'],'SourceRawWireBytes':'unavailable','AlignedBidAskLocalSequence':None,'AlignedBidAskCaptureRunId':None}
