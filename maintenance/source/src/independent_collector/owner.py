"""Single SDK owner for this collector only. No Engine, Web or trading imports."""
from concurrent.futures import Future
from queue import Queue,Empty
from types import SimpleNamespace
from collections import Counter,deque,namedtuple
from datetime import datetime,timezone
import threading,time,hashlib,importlib,importlib.metadata
from .common import HISTORY_CONTRACTS,load,integer
from .history_schema import snapshot_ticks,SnapshotFailure
from .capture_lifecycle import prepare as prepare_capture,attach as attach_capture,finish as finish_capture, wait_for_writer_exit
from .diagnostics import failure

class CapacityRecheckPending(RuntimeError):
    """A bounded local hold before admission, never a broker failure."""

def usage_snapshot(value,expected=None):
    """Decoded same-API observations. Connections are monitoring, never admission."""
    result={k:(value.get(k) if isinstance(value,dict) else getattr(value,k,None)) for k in ('connections','bytes','limit_bytes','remaining_bytes')}
    # Preserve absent/invalid connections as unavailable, never infer a count.
    for key in result:
        if not integer(result[key]):result[key]=None
    return result

def traffic_valid(value):
    return bool(value and all(integer(value.get(k)) for k in ('bytes','limit_bytes','remaining_bytes')) and value['bytes']+value['remaining_bytes']<=value['limit_bytes'])

def own_session_failure(error):
    # An authentication failure concerns this Session. A usage endpoint
    # connection failure alone provides no evidence about the quote transport.
    return type(error).__name__ in ('AuthError','LoginError','TokenError')


class Capabilities:
    ALLOWED=frozenset(('login','logout','usage','ticks','kbars','subscribe','unsubscribe','set_event_callback','set_on_tick_fop_v1_callback','set_on_bidask_fop_v1_callback'))
    def __init__(self,raw,ident):self._raw=raw;self.ident=ident;self.calls=Counter();self.login_attempts=0
    def check(self):
        if threading.get_ident()!=self.ident:raise RuntimeError('SDK_owner_thread_required')
    @property
    def contracts(self):
        self.check()
        raw=self._raw.contracts;parent=self
        class Contracts:
            def get(self,code):parent.check();return raw.get(code)
            def info(self,c):parent.check();return raw.info(c)
        return Contracts()
    def __getattr__(self,name):
        if name not in self.ALLOWED:raise RuntimeError('collector_SDK_method_forbidden:'+name)
        def call(*a,**kw):
            self.check()
            if name=='login':
                if self.login_attempts or kw.get('subscribe_trade') is not False:raise RuntimeError('single_quote_login_only')
                self.login_attempts+=1
            self.calls[name]+=1
            return getattr(self._raw,name)(*a,**kw)
        return call

def real_factory(permit):
    # The only Shioaji construction site; never imported by status/plan/worker/tests.
    if permit.get('approved') is not True or permit.get('live_login_approved') is not True:raise RuntimeError('explicit_live_login_authorization_required')
    if importlib.metadata.version('shioaji')!='1.8.0':raise RuntimeError('installed_SDK_version_changed')
    sdk=importlib.import_module('shioaji')
    return sdk.Shioaji(simulation=False),sdk

class Gate:
    """Same bounded admission/inflight contract as the existing host CallbackGate."""
    def __init__(self):
        self.cv=threading.Condition();self.closed=False;self.inflight=0;self.excluded=0;self.boundary=None
        self.codes=frozenset();self.exclusions={}
    def wrap(self,fn,kind='Unknown'):
        def callback(*a):
            with self.cv:
                if self.closed:
                    self.excluded+=1
                    at={'wall_ns':time.time_ns(),'monotonic_ns':time.monotonic_ns()}
                    key=kind
                    if kind in ('Tick','BidAsk'):
                        payload=a[0] if a else None
                        code=payload.get('code') if isinstance(payload,dict) else getattr(payload,'code',None)
                        key=(code if type(code) is str and code in self.codes else 'unattributed')+'/'+kind
                    previous=self.exclusions.get(key,{})
                    self.exclusions[key]={'count':previous.get('count',0)+1,'first':previous.get('first',at),'last':at}
                    return
                self.inflight+=1
            try:return fn(*a)
            finally:
                with self.cv:self.inflight-=1;self.cv.notify_all()
        return callback
    def close(self,timeout=5):
        with self.cv:
            self.closed=True;self.boundary={'wall_ns':time.time_ns(),'monotonic_ns':time.monotonic_ns()};end=time.monotonic()+timeout
            while self.inflight and time.monotonic()<end:self.cv.wait(max(.001,end-time.monotonic()))
            if self.inflight:raise RuntimeError('callback_boundary_inflight_unknown')
    def receipt(self,channels):
        # Replacement-only group values keep this cut immutable if an old callback races detach.
        with self.cv:
            return {'gate_boundary':self.boundary,'excluded_after_boundary':self.excluded,
                    'callback_exclusions':{'unit':'closed_gate_callback','through_wall_ns':time.time_ns(),
                        'through_monotonic_ns':time.monotonic_ns(),'groups':dict(self.exclusions)},
                    'accepted_channel_edges':{key:v['accepted_real'] for key,v in channels.items() if v.get('accepted_real')}}

UsageReading=namedtuple('UsageReading','usage observed_at started_at failed')

class Owner:
    @property
    def usage(self):return self.reading.usage
    @property
    def usage_at(self):return self.reading.observed_at
    @property
    def usage_started_at(self):return self.reading.started_at
    @property
    def usage_failed(self):return self.reading.failed
    @usage_failed.setter
    def usage_failed(self,failed):self.reading=self.reading._replace(failed=failed)

    def __init__(self,capture,factory,credentials,expected_connections,aliases=None,context=None,resource_gate=None,kinds=('Tick',)):
        self.capture=capture;self.factory=factory;self.credentials=credentials;self.expected=expected_connections
        self.control=Queue(16);self.history=Queue(1);self.api=None;self.gate=Gate();self.subscriptions={};self.channels={};self.connection='OFFLINE';self.query_pending=False;self.pending_future=None
        self.reading=UsageReading(None,0,None,False);self.error=None;self.closed=False;self.open_used=False;self.reconnect_needed=False
        self.disconnected_since=None;self.catalog_error=None
        self.usage_checked_once=False;self.last_usage_observation=None
        self.stop_receipt=None
        self.observations=deque(maxlen=128)
        self.capture_boundary_revision=0
        self.context=context or {};self.stage='created';self.secrets=();self.failures=[];self.failure_lock=threading.Lock();self.resource_gate=resource_gate
        self.progress={'SDK_constructed':False,'login_attempted':False,'login_completed':False,'usage_obtained':False,'usage_validated':False,'capture_started':False,'capture_contracts_bound':False,'subscription_calls':0,'subscription_call_returns':0,'subscriptions_confirmed':None,'subscription_confirmation':'NOT_VERIFIED','history_requests_sent':0,'history_callbacks':0}
        self.kinds=tuple(kinds);self.aliases=aliases or {'TMF':'TMFR1','TX':'TXFR1','MTX':'MXFR1'};self.last_catalog=0
        self.thread=threading.Thread(target=self.run,name='independent-collector-sdk-owner',daemon=True);self.thread.start()
    def diagnostic_context(self):
        return {**self.context,**self.progress,'SDK_owner_stage':self.stage,'usage_observation':self.last_usage_observation}
    def record_failure(self,error,stage=None):
        value=failure(error,stage or self.stage,self.diagnostic_context(),self.secrets)
        with self.failure_lock:self.failures.append(value)
        return value
    def take_failures(self):
        with self.failure_lock:values=self.failures[:];self.failures.clear()
        return values
    def require_resources(self):
        if self.resource_gate is not None and not self.resource_gate():raise RuntimeError('resource_supervision_unqualified')
    def submit(self,op,*args):
        f=Future()
        if self.closed:
            if op=='stop' and self.stop_receipt is not None:f.set_result(self.stop_receipt)
            else:f.set_exception(RuntimeError('SDK_owner_closed_no_replacement'))
            return f
        try:(self.history if op in ('ticks','kbars') else self.control).put_nowait((op,args,f))
        except Exception:f.set_exception(RuntimeError('bounded_owner_queue_full'))
        return f
    def run(self):
        while not self.closed:
            try:
                try:item=self.control.get_nowait()
                except Empty:
                    try:item=self.history.get(timeout=.05)
                    except Empty:continue
                op,args,f=item
                try:
                    if op=='open':value=self.open()
                    elif op=='usage':value=self.query_usage()
                    elif op=='subscriptions':value=self.subscribe_all()
                    elif op in ('ticks','kbars'):self.ticks(*args,method=op,future=f);continue
                    elif op=='refresh':value=self.refresh()
                    elif op=='rotate':value=self.rotate(*args)
                    elif op=='stop':value=self.stop()
                    else:raise RuntimeError('owner_operation_not_allowed')
                    f.set_result(value)
                except BaseException as e:
                    self.record_failure(e)
                    if op=='usage':self.usage_failed=True
                    elif op not in ('ticks','kbars'):self.error=type(e).__name__
                    f.set_exception(e)
            except BaseException:self.error='owner_loop_failure'
    def query_usage(self):
        self.stage='usage';self.progress['usage_validated']=False
        self.last_usage_observation={'at':datetime.now(timezone.utc).isoformat(),'phase':'runtime' if self.usage_checked_once else 'startup',
            'source':'same_Collector_API','connections_control':'monitor_only_user_managed','actual_fields':None,'validated':False,
            'run_id':self.context.get('run_id'),'boot_id':self.context.get('boot_id')}
        try:
            # Match the scheduler's UTC microsecond clock at both ends, even on
            # Windows when a usage response and the next check share one clock tick.
            started_at=datetime.now(timezone.utc).timestamp()
            value=self.api.usage(timeout=3000);self.progress['usage_obtained']=True
            sample=usage_snapshot(value);observed_at=datetime.now(timezone.utc).timestamp()
            self.last_usage_observation['actual_fields']={k:v if integer(v) or v is None else {'invalid_type':type(v).__name__} for k,v in sample.items()}
            valid=traffic_valid(sample)
            self.reading=UsageReading(sample,observed_at,started_at,not valid)
            self.progress['usage_validated']=valid
            self.usage_checked_once=True;self.last_usage_observation['validated']=valid
            if not valid:self.last_usage_observation['failure_reason']='traffic_fields_missing_invalid_or_inconsistent'
            return dict(sample)
        except BaseException as error:
            self.usage_failed=True;self.last_usage_observation.update(failure_reason=type(error).__name__,validated=False)
            # Last successful sample/time remain visible as historical monitoring evidence.
            if own_session_failure(error):self.error=type(error).__name__
            raise
    def monitor(self,now=None,*,reading=None):
        reading=reading or self.reading
        now=datetime.now(timezone.utc).timestamp() if now is None else now
        age=now-reading.observed_at if reading.observed_at else None
        count=(reading.usage or {}).get('connections');warnings=[]
        if count is None:warnings.append('connections_unavailable')
        elif count>5:warnings.append('broker_limit_exceeded_observation')
        elif count>=4:warnings.append('broker_limit_near_observation')
        stale=age is None or not 0<=age<=90 or reading.failed
        return {'connections':count,'observed_at':reading.observed_at or None,'age_seconds':age,'stale':stale,
                'warnings':warnings,'traffic_qualified':not stale and traffic_valid(reading.usage),'control':'monitor_only_user_managed'}
    def observe_usage_for_live(self):
        try:return self.query_usage()
        except Exception as error:
            self.record_failure(error,'usage_monitor')
            if own_session_failure(error):raise
            return None
    def receive(self,kind,payload):
        code=str(getattr(payload,'code',payload.get('code') if isinstance(payload,dict) else ''))
        at=time.time_ns();mono=time.perf_counter_ns();accepted=self.capture.capture(kind,None,payload)
        key=code+'/'+kind;previous=self.channels.get(key,{})
        value={'events_this_run':previous.get('events_this_run',0)+1,'last_callback_wall_ns':at,'last_callback_perf_ns':mono,'last_accepted':accepted,'by_official_date_recent':dict(previous.get('by_official_date_recent',{}))}
        simulation=payload.get('simtrade') if isinstance(payload,dict) else getattr(payload,'simtrade',None)
        # Lightweight counters only; no UI serialization, history query or I/O on callback.
        for name in ('non_simulated_events','simulated_events','unclassified_simulation_events'):value[name]=previous.get(name,0)
        label='non_simulated_events' if type(simulation) in (bool,int) and simulation==0 else 'simulated_events' if type(simulation) in (bool,int) and simulation==1 else 'unclassified_simulation_events'
        value[label]+=1;value['last_non_simulated_wall_ns']=at if label=='non_simulated_events' else previous.get('last_non_simulated_wall_ns')
        value['accepted_real']=previous.get('accepted_real')
        try:
            from .capture.schema import exchange_clock
            stamp_value=payload.get('datetime') if isinstance(payload,dict) else getattr(payload,'datetime',None)
            if hasattr(stamp_value,'isoformat'):stamp_value=stamp_value.isoformat()
            exchange=exchange_clock({'datetime':stamp_value},{})
            session=self.capture.calendar.resolve(exchange,self.capture.contracts[code]['ContractMonth']) if self.capture.calendar else None
            value['last_exchange_timestamp']=exchange;value['last_official_date']=session['trading_date'] if session else None
            if session:
                d=session['trading_date'];value['by_official_date_recent'][d]=value['by_official_date_recent'].get(d,0)+1
                value['by_official_date_recent']={d:value['by_official_date_recent'][d] for d in sorted(value['by_official_date_recent'])[-2:]}
                # Callback references only. Final event quality, sequence and persistence come from CaptureStore.
                if accepted and simulation is False and code in self.gate.codes:
                    edge={'wall_ns':at,'perf_ns':mono,'exchange':exchange,'trading_date':d,'session':session['kind'],
                          'month':self.capture.contracts[code]['ContractMonth']}
                    value['accepted_real']={'first':(previous.get('accepted_real') or {}).get('first',edge),'last':edge}
        except Exception:value['last_official_date']=None
        self.channels[key]=value
        if not accepted:self.error='capture_rejected'
    def connection_event(self,resp,event,info,text):
        self.capture.connection(resp,event)
        self.observations.append({'at_wall_ns':time.time_ns(),'kind':'SDK_connection_event','response_code':resp if type(resp) is int else None,'event_code':event if type(event) is int else None})
        if event in (0,1,2,12,13):self.capture_boundary_revision+=1
        if event in (1,2,12):
            self.connection='DEGRADED'
            if self.disconnected_since is None:self.disconnected_since=time.monotonic()
        elif event in (0,13):
            self.connection='CONNECTED';self.disconnected_since=None
            # Shioaji owns its reconnect. Existing subscriptions are retained;
            # later catalogue checks apply only actual contract differences.
        elif event in (4,5):
            self.error='SDK_subscription_or_payload_integrity_rejected'

    def disconnect_expired(self, now=None):
        disconnected=self.disconnected_since
        return disconnected is not None and (time.monotonic() if now is None else now)-disconnected>=60
    def open(self):
        if self.open_used:raise RuntimeError('no_relogin_or_replacement')
        self.require_resources()
        self.open_used=True;self.stage='capture_writer_init';prepare_capture(self.capture);self.progress['capture_started']=True
        self.require_resources();self.stage='SDK_construction';raw,self.sdk=self.factory();self.api=Capabilities(raw,threading.get_ident());self.progress['SDK_constructed']=True
        self.api.set_event_callback(self.gate.wrap(self.connection_event,'Connection'))
        self.stage='credential_validation';creds=self.credentials();self.secrets=tuple(creds.values())+tuple(getattr(creds,'redaction_secrets',()))
        self.require_resources();self.stage='login';self.progress['login_attempted']=True
        self.api.login(**creds,subscribe_trade=False);self.progress['login_completed']=True
        self.connection='CONNECTED';self.observe_usage_for_live()
        # Original Capture startup/deployment authorization remains in force.
        self.stage='capture_contract_binding';primary=self.api.contracts.get('TMFR1');attach_capture(self.capture,self.api,primary);self.progress['capture_contracts_bound']=True
        self.api.set_on_tick_fop_v1_callback(self.gate.wrap(lambda p:self.receive('Tick',p),'Tick'))
        if 'BidAsk' in self.kinds:self.api.set_on_bidask_fop_v1_callback(self.gate.wrap(lambda p:self.receive('BidAsk',p),'BidAsk'))
        return self.subscribe_all()
    def subscribe_all(self):
        self.require_resources()
        from .capture.runtime import contract_info
        if self.connection!='CONNECTED' or not self.progress['login_completed']:raise RuntimeError('live_connection_unqualified')
        self.stage='subscription'
        wanted={};catalog={}
        for product,alias in self.aliases.items():
            _,code,info=contract_info(self.api,alias)
            info['Product']=product
            if not info['ContractMonth'] or code.endswith(('R1','R2')):raise RuntimeError('actual_month_unverified')
            actual=self.api.contracts.get(code)
            if actual is None:raise RuntimeError('actual_contract_missing')
            catalog[code]=info
            for kind in self.kinds:wanted[(code,kind)]=actual
        # Metadata exists before any corresponding quote can enter the writer.
        self.capture.contracts.update(catalog)
        self.gate.codes=frozenset(catalog)
        for key,c in wanted.items():
            if key not in self.subscriptions or self.reconnect_needed:
                self.require_resources()
                kind=getattr(self.sdk.QuoteType,key[1]);self.progress['subscription_calls']+=1
                self.subscriptions[key]=c # retain even an uncertain call for cleanup
                self.api.subscribe(c,quote_type=kind);self.progress['subscription_call_returns']+=1
                self.observations.append({'at_wall_ns':time.time_ns(),'kind':'subscription_call_returned','actual_code':key[0],'quote_kind':key[1],'broker_confirmed':None})
                self.capture.capture('Subscription',None,{'actual_code':key[0],'kind':key[1],'ContractMonth':catalog[key[0]]['ContractMonth'],'status':'requested_not_receipt_validated'})
        for key,c in self.subscriptions.items():
            if key not in wanted:self.api.unsubscribe(c,quote_type=getattr(self.sdk.QuoteType,key[1]))
        self.subscriptions=wanted;self.reconnect_needed=False;self.last_catalog=time.monotonic()
        from .common import atomic
        try:atomic(self.capture.root/'actual_contract_catalog.json',self.capture.contracts)
        except OSError as error:
            if self.catalog_error!=type(error).__name__:self.record_failure(error,'catalog_view')
            self.catalog_error=type(error).__name__
        else:self.catalog_error=None
        return {'requested':[list(k) for k in wanted],'actual_received':dict(self.channels)}
    def ticks(self,day,authorization,check_dispatch=None,repair=None,estimated_bytes=None,minute=None,night_calendar=None,contract='TMFR1',*,method='ticks',future):
        self.require_resources()
        if authorization.get('history_download_approved') is not True:raise RuntimeError('explicit_history_authorization_required')
        if self.usage_failed or not self.progress['usage_validated'] or not 0<=time.time()-self.usage_at<=90:raise RuntimeError('history_usage_unqualified')
        # The owner repeats traffic qualification at the final dispatch boundary.
        from .history_budget import traffic
        budget=traffic(self.usage)
        if not budget or (budget['remaining_bytes'] < 356*1024**2 if estimated_bytes is None else
                          not integer(estimated_bytes,1) or estimated_bytes > budget['available_bytes']):
            raise RuntimeError('history_remaining_traffic_reserve')
        if self.query_pending:raise RuntimeError('one_history_request_inflight')
        if check_dispatch is None:raise RuntimeError('history_reservation_cycle_guard_required')
        if contract not in HISTORY_CONTRACTS.values() or contract!='TMFR1' and (repair or minute or method!='ticks'):
            raise RuntimeError('history_contract_not_authorized')
        code=contract;kwargs={'query_type':self.sdk.TicksQueryType.AllDay}
        if minute:
            import re
            from .capture.runtime import contract_info
            code=minute['contract']
            if method!='kbars' or repair or minute['day']!=day or minute['session']!='day' or not re.fullmatch(r'TMF[A-L]\d',code):
                raise RuntimeError('minute_history_scope')
            c,actual,detail=contract_info(self.api,code)
            if actual!=code or detail['ContractMonth']!=minute['month']:
                raise RuntimeError('minute_history_wrong_month')
            kwargs={'start':day,'end':day}
        elif method!='ticks':
            raise RuntimeError('minute_history_scope')
        elif repair:
            from .capture.runtime import contract_info
            import re
            code=repair['requested_contract']
            if (repair['product'],repair['channel'],repair['day'])!=('TMF','Tick',day) or not re.fullmatch(r'TMF[A-L]\d',code):
                raise RuntimeError('gap_range_authorization_mismatch')
            if (repair['session'],repair['query_type'])==('night','AllDay'):
                if night_calendar is None or estimated_bytes is None:
                    raise RuntimeError('night_repair_not_authorized')
                from .night_plan import validate_plan
                validate_plan(repair,night_calendar)
            elif repair['session'] in ('day','night') and repair['query_type']=='RangeTime':
                if not all(re.fullmatch(r'\d\d:\d\d:\d\d',repair[k]) for k in ('time_start','time_end')) or not repair['time_start']<repair['time_end']:
                    raise RuntimeError('gap_range_time_unqualified')
                kwargs={'query_type':self.sdk.TicksQueryType.RangeTime,'time_start':repair['time_start'],'time_end':repair['time_end']}
            else:
                raise RuntimeError('gap_range_authorization_mismatch')
            c,actual,detail=contract_info(self.api,code)
            if actual!=code or detail['ContractMonth']!=repair['month']:raise RuntimeError('gap_actual_month_mismatch')
        else:
            c=self.api.contracts.get(code)
        if c is None:raise RuntimeError('history_contract_not_available')
        check_dispatch()
        self.query_pending=True;self.pending_future=future
        def complete(value):
            callback_started=time.perf_counter_ns();self.progress['history_callbacks']+=1
            try:
                from .common import stamp
                future.response_received_at=stamp()
                # Historical callback snapshots decoded fields. Heavy validation/IO is spawned SDK-free.
                decoded=value.dict() if hasattr(value,'dict') else value
                if method=='kbars':
                    if not isinstance(decoded,dict) or not isinstance(decoded.get('ts'),(tuple,list)) or len(decoded['ts'])>2880:
                        raise ValueError('minute_snapshot_unbounded')
                    result={k:list(v) if isinstance(v,(tuple,list)) else v for k,v in decoded.items()}
                else:
                    result=snapshot_history(decoded)
                future.query_elapsed_ms=(time.perf_counter_ns()-future.SDK_entry_perf_ns)/1000000
                if not future.done():future.set_result(result)
            except BaseException as error:
                self.record_failure(error,'history_callback')
                if not future.done():future.set_exception(error if isinstance(error,SnapshotFailure) else SnapshotFailure('historical_export_failed',{'payload':None,'RawCompleteSDKExport':False,'reasons':[type(error).__name__]}))
            finally:self.query_pending=False
        self.stage='history_request';future.SDK_entry_at=time.time();future.SDK_entry_perf_ns=time.perf_counter_ns();self.progress['history_requests_sent']+=1
        if method=='ticks':
            # A night is filed under the civil date it ends on, not its trading date.
            night=repair and repair['session']=='night'
            kwargs['date']=(repair.get('query_date') or repair['end'][:10]) if night else day
        try:getattr(self.api,method)(contract=c,timeout=0,cb=complete,**kwargs)
        except BaseException:self.query_pending=False;raise
    def refresh(self):
        self.capture.refresh()
        if self.connection=='CONNECTED' and time.monotonic()-self.last_catalog>300:
            # Only defer the periodic check before any subscription is sent.
            # last_catalog remains due. SDK and hard resource failures propagate.
            calls=self.progress['subscription_calls']
            try:
                self.require_resources()
                self.observe_usage_for_live()
                if self.connection=='CONNECTED':return self.subscribe_all()
            except CapacityRecheckPending:
                if self.progress['subscription_calls']!=calls:raise
                return {'deferred':'capacity_recheck'}
    def session_lost(self):
        # The quote link is down, our token was refused, or login never returned.
        # The broker then has nothing left to log out through this process.
        return (self.disconnected_since is not None or not self.progress['login_completed']
                or self.error in ('AuthError','LoginError','TokenError'))
    def stop(self):
        self.stage='shutdown'
        if self.stop_receipt is not None:
            self.connection='OFFLINE';self.closed=True;return self.stop_receipt
        if self.query_pending:raise RuntimeError('history_completion_unknown_no_force_logout')
        self.gate.close()
        cleanup=[]
        # The callback gate has drained. Commit its accepted events before SDK cleanup can stall.
        try:result=finish_capture(self.capture)
        except BaseException as error:
            cleanup.append(self.record_failure(error,'shutdown.capture'))
            result={'complete':False,'counters':self.capture.ingress.stats(),'unknown_tail':True,'writer_alive':bool(self.capture.writer and self.capture.writer.is_alive())}
        if result.get('writer_alive'):
            cleanup.append(self.record_failure(RuntimeError('capture_writer_still_running_no_forced_exit'),'shutdown.capture_wait'))
            result=wait_for_writer_exit(self.capture,result)
        logout=False;value=None;lost=None
        if self.api is not None:
            for method in ('set_on_tick_fop_v1_callback','set_on_bidask_fop_v1_callback','set_event_callback'):
                try:getattr(self.api,method)(lambda *a:None)
                except BaseException as error:cleanup.append(self.record_failure(error,'shutdown.callback_detach'))
            for (code,kind),c in list(self.subscriptions.items()):
                try:self.api.unsubscribe(c,quote_type=getattr(self.sdk.QuoteType,kind));del self.subscriptions[(code,kind)]
                except BaseException as error:cleanup.append(self.record_failure(error,'shutdown.unsubscribe'))
            self.stage='shutdown.logout'
            try:
                value=self.api.logout()
                if value is False:raise RuntimeError('logout_unconfirmed')
                logout=True
            except BaseException as error:
                # A lost session can never confirm logout. Waiting for it kept a stopped
                # process alive on 2026-12-25 and 12-27, which blocked every recovery.
                if not self.session_lost() or not result['complete']:raise
                lost=type(error).__name__;cleanup.append(self.record_failure(error))
        gate_receipt=self.gate.receipt(self.channels)
        self.stop_receipt={'complete':bool(result['complete'] and not cleanup),'session_closed':lost is None,'session_lost':lost,'logout_called':logout,
                           'logout_return':('None_SDK_1_8_signature' if value is None else 'True') if logout else None,
                           'capture':result,'cleanup_failures':[r['failure_id'] for r in cleanup],
                           **gate_receipt,'progress':dict(self.progress)}
        if result['complete'] and getattr(self.capture,'database_id',None):
            from .common import atomic,stamp
            try:atomic(self.capture.root/'collector_closure.json',{'writer_closed':True,'unknown_tail':False,'CaptureRunId':self.capture.ingress.run_id,
                       'DatabaseId':self.capture.database_id,'ClosedAt':stamp(),'CollectorSourceSHA256':self.context.get('source_sha256'),
                       'OwnerBoot':self.context.get('boot_id'),'capture':result,'Session_logout_called':logout,**gate_receipt,
                       'scope':'clean_closed_prefix_not_wire_completeness'})
            except BaseException as error:
                record=self.record_failure(error,'shutdown.closed_source_manifest');self.stop_receipt['cleanup_failures'].append(record['failure_id']);self.stop_receipt['complete']=False
        self.connection='OFFLINE';self.closed=True
        return self.stop_receipt
    def rotate(self,replacement):
        if self.query_pending:raise RuntimeError('rotation_requires_no_history_inflight')
        self.gate.close()
        old=self.capture;result=old.stop()
        if not result['complete']:raise RuntimeError('rotation_capture_stop_incomplete')
        for method in ('set_on_tick_fop_v1_callback','set_on_bidask_fop_v1_callback','set_event_callback'):getattr(self.api,method)(lambda *a:None)
        from .common import atomic
        proof={'writer_closed':True,'unknown_tail':False,'CaptureRunId':old.ingress.run_id,'DatabaseId':old.database_id,**self.gate.receipt(self.channels),'ClosedAt':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),'CollectorSourceSHA256':self.context.get('source_sha256'),'OwnerBoot':self.context.get('boot_id'),
               'scope':'closed_capture_prefix_only','cross_run_callback_boundary':'intentional_gap_not_continuous_received_stream','Session_logout_called':False,'capture':result}
        atomic(old.root/'collector_closure.json',proof)
        self.capture=replacement;self.gate=Gate();self.capture.start(self.api,self.api.contracts.get('TMFR1'));self.channels={}
        self.api.set_event_callback(self.gate.wrap(self.connection_event,'Connection'))
        self.api.set_on_tick_fop_v1_callback(self.gate.wrap(lambda p:self.receive('Tick',p),'Tick'))
        if 'BidAsk' in self.kinds:self.api.set_on_bidask_fop_v1_callback(self.gate.wrap(lambda p:self.receive('BidAsk',p),'BidAsk'))
        self.subscribe_all()
        for code,kind in self.subscriptions:self.capture.capture('Subscription',None,{'actual_code':code,'kind':kind,'status':'retained_same_SDK_session_receipt_not_yet_validated'})
        self.capture.capture('Connection',None,{'resp_code':'rotation','event_code':0,'previous_run':old.ingress.run_id,'scope_gap':True})
        return {'closed_run':old.ingress.run_id,'db_path':str(old.db_path),'closure':str(old.root/'collector_closure.json'),'new_run':replacement.ingress.run_id}

def snapshot_history(value):
    return snapshot_ticks(value)
