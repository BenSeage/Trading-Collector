"""Primary-process sidecar owner. Standard library only; reuses caller's API instance."""
from datetime import datetime,timezone
from pathlib import Path
from queue import Empty
import math,importlib.metadata,json,os,sys,threading,time,uuid,traceback,hashlib
from .ingress import Ingress,freeze,SOURCE_VERSION,SEQUENCE_DEFINITION
from .recovery import assign_fifo,save_emergency
from .schema import Calendar
from .storage import CaptureStore,atomic_json,connect_readonly
ROOT=Path(__file__).resolve().parents[2]

def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))
def contract_info(api,alias,contract=None):
    c=contract or api.contracts.get(alias)
    if c is None:raise ValueError('subscription contract unavailable')
    target=getattr(c,'target_code',None) or c.code
    actual=api.contracts.get(target) if target!=c.code else c
    actual=actual or c;code=getattr(actual,'code',target)
    info_object=getattr(actual,'info',None)
    # Contract V2 returns a BaseContract, not a legacy Future with detail fields.
    # The installed ContractsApi.futures is a method, not ContractCategory.
    metadata_status='direct_or_unavailable'
    if callable(getattr(api.contracts,'info',None)):
        try:info_object=api.contracts.info(actual);metadata_status='ContractV2_info_for_actual_base'
        except Exception as error:metadata_status='unavailable_'+type(error).__name__
    else:
        category=getattr(api.contracts,'futures',None)
        if category is not None and not callable(category) and callable(getattr(category,'get',None)):
            resolved=category.get(target)
            if resolved is not None:actual=resolved;code=getattr(actual,'code',target);info_object=getattr(actual,'info',None)
    def field(obj,key):
        if isinstance(obj,dict):return obj.get(key)
        value=getattr(obj,key,None)
        if value is None and callable(getattr(obj,'dict',None)):return obj.dict().get(key)
        return value
    month=str(field(actual,'delivery_month') or field(info_object,'delivery_month') or '').replace('/','').replace('-','') or None
    if month is not None and (len(month)!=6 or not month.isdigit()):month=None
    product={'TMFR1':'TMF','TXFR1':'TX','MXFR1':'MTX'}.get(alias)
    return c,str(code),{'ContractMonth':month,'Product':product,'SubscriptionAlias':alias,'ContractCode':str(code),
        'DeliveryDate':str(field(actual,'delivery_date') or field(info_object,'delivery_date') or '') or None,'MetadataSource':metadata_status}

class ResearchSidecar:
    def __init__(self,config,root=None,mode='live'):
        self.config=dict(config);
        for key in ['startup_timeout_seconds','stop_timeout_seconds']:
            value=float(config.get(key,5))
            if not math.isfinite(value) or value<=0:raise ValueError('finite positive lifecycle timeouts required')
        self.root=Path(root or config['root']).resolve()
        self.run_mode=config.get('run_mode','collector_only')
        if self.run_mode!='collector_only' or config.get('shadow_enabled',False):raise ValueError('only collector_only with shadow disabled is supported')
        if mode!='live':self.root.mkdir(parents=True,exist_ok=True)
        if mode=='live' and not config.get('local_research_storage_confirmed'):raise ValueError('user research-storage scope confirmation required')
        self.mode=mode;self.ingress=Ingress(config.get('queue_capacity',20000),mode,run_id=config.get('capture_run_id'),sdk_version=importlib.metadata.version('shioaji') if mode=='live' else 'test_fixture');self.stop_event=threading.Event();self.ready=threading.Event();self.writer=None;self.worker=None
        self.contracts={};self._api=None;self._owned_subscriptions=[];self._last_control=0.;self._last_catalog=0.;self._error=None;self._health={};self._capacity_paused=False;self._lock_path=self.root/'sidecar_owner.lock'
        self._worker_generation=0;self._last_worker_reload_token=None;self._worker_reload_pending=None
        self._last_capture_recover_token=None;self._capture_recover_pending=None;self._health_publish_failures=0
        self._recovery_tail=None;self._recovery_tail_file=None;self._stop_deadline=None;self._stop_timed_out=False;self._stopped=threading.Event()
        self._parent_sources={n:hashlib.sha256((Path(__file__).parent/n).read_bytes()).hexdigest() for n in ['runtime.py','storage.py','schema.py','ingress.py','recovery.py']}
        self.control=self.root/'control.json';self.health_path=self.root/'capture_health.json';self.db_path=self.root/'capture.sqlite3';self.stop_path=self.root/('worker_stop_'+self.ingress.run_id)
        self.calendar=Calendar(read(config['calendar_file'])) if config.get('calendar_file') and Path(config['calendar_file']).exists() else None
    def start(self,api,primary_contract):
        if self.writer is not None:raise RuntimeError('sidecar already started')
        self._assert_deployment_authorized()
        self.root.mkdir(parents=True,exist_ok=True)
        with self._lock_path.open('xb') as f:f.write(str(os.getpid()).encode())
        self._api=api
        try:
            _,code,info=contract_info(api,'TMFR1',primary_contract);self.contracts[code]=info
            if not self.control.exists():atomic_json(self.control,{'enabled':True,'shadow_enabled':False})
            self._last_worker_reload_token=read(self.control).get('worker_reload_token')
            self._last_capture_recover_token=read(self.control).get('capture_recover_token')
            self._start_writer()
            if not self.ready.wait(float(self.config.get('startup_timeout_seconds',5))):raise RuntimeError('collector did not become ready')
            return self
        except Exception:
            if self.writer:self.stop()
            if not self.writer or not self.writer.is_alive():self._lock_path.unlink(missing_ok=True)
            raise
    def _start_writer(self):
        manifest={'ConfigurationSha256':hashlib.sha256(json.dumps(self.config,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),'DeploymentAuthorizationSha256':getattr(self,'_approved_authorization_sha256',None),'RunMode':'collector_only','ShadowWorkerEnabled':False,'FinalTestEligible':False,'SourceVersion':SOURCE_VERSION,'LocalSequenceDefinition':SEQUENCE_DEFINITION,'started_at':datetime.now(timezone.utc).isoformat(),'mode':self.mode,'capture_run_id':self.ingress.run_id,
            'SDKVersion':importlib.metadata.version('shioaji') if self.mode=='live' else 'test_fixture','host_pid':os.getpid(),
            'same_primary_API_instance':True,'research_creates_API_instances':0,'research_login_calls':0,'local_research_storage_confirmed':self.config.get('local_research_storage_confirmed',False),
            'additional_subscriptions_approved':self.config.get('additional_subscriptions_approved',False),'confirmation_status':'BLOCKED','capture_parent_source_sha256':self._parent_sources}
        with (self.root/('run_'+self.ingress.run_id+'.json')).open('x',encoding='utf-8') as f:json.dump(manifest,f,indent=2)
        self._health['IndependentCaptureRecoverySupported']=False
        self.writer=threading.Thread(target=self._write_loop,name='research-capture-writer',daemon=True);self.writer.start()
    def subscribe_requested(self):
        if not self.config.get('additional_subscriptions_approved'):
            self._health['AdditionalSubscriptions']='PENDING_APPROVAL';return []
        from shioaji import QuoteType
        for item in self.config.get('additional_subscriptions',[]):
            alias=item['alias'];kind=item['kind']
            if (alias,kind) in [('TMFR1','Tick')]:continue
            if alias!='TXFR1' or kind not in ['Tick','BidAsk']:raise ValueError('only reviewed TXFR1 Tick/BidAsk additions allowed')
            try:
                contract,code,info=contract_info(self._api,alias);self.contracts[code]=info
                qt=QuoteType.Tick if kind=='Tick' else QuoteType.BidAsk
                self._api.subscribe(contract,quote_type=qt);self._owned_subscriptions.append((contract,qt))
                atomic_json(self.root/'actual_contract_catalog.json',self.contracts)
                self.ingress.capture('Subscription',None,{'alias':alias,'kind':kind,'actual_code':code,'ContractMonth':info['ContractMonth'],'status':'requested_not_yet_receipt_validated'})
            except Exception as error:self._error='subscription_'+type(error).__name__
        return [(getattr(c,'code',None),str(q)) for c,q in self._owned_subscriptions]
    def capture(self,kind,exchange,payload):
        try:return self.ingress.capture(kind,exchange,payload)
        except Exception as error:self._error='capture_shield_'+type(error).__name__;return False
    def connection(self,resp_code,event_code):
        try:return self.ingress.connection(resp_code,event_code)
        except Exception as error:self._error='connection_shield_'+type(error).__name__;return False
    def refresh(self):
        # Called only from the host's background loop, never its quote callback.
        if self.stop_event.is_set():return
        clock=time.monotonic()
        if clock-self._last_control>1:
            self._last_control=clock
            try:
                control=read(self.control);self.ingress.enabled=bool(control.get('enabled',False)) and not self._capacity_paused
                token=None  # collector-only ignores all shadow worker controls
                if token and token!=self._last_worker_reload_token:
                    self._last_worker_reload_token=token;self._worker_reload_pending=token;self.stop_path.touch(exist_ok=True)
                capture_token=control.get('capture_recover_token')
                if capture_token and capture_token!=self._last_capture_recover_token:
                    self._last_capture_recover_token=capture_token
                    if self.writer and self.writer.is_alive():self._health['CaptureRecoveryRejected']='writer_still_running'
                    else:
                        self._capture_recover_pending=capture_token;self.ingress.enabled=False
                        control['enabled']=False;atomic_json(self.control,control)
            except Exception as error:self._error='control_'+type(error).__name__
        if self._capture_recover_pending:
            # Let the old worker acknowledge paused/invalidation before it exits.
            paused=self.worker is None or self.worker.poll() is not None
            if not paused:
                try:
                    state=read(self.root/'shadow_health.json')
                    paused=state.get('CaptureRunId')==self.ingress.run_id and state.get('State')=='LiveDataCollectionPaused'
                except Exception:pass
                if paused:self.stop_path.touch(exist_ok=True)
            if paused and (self.worker is None or self.worker.poll() is not None):
                try:self._recover_capture()
                except Exception as error:self._error='capture_recovery_'+type(error).__name__
            return
        if self._worker_reload_pending and (self.worker is None or self.worker.poll() is not None):
            # The writer and API keep running. Replace only the exited owned NumPy
            # child; no callback, login or subscription changes are made here.
            self.stop_path.unlink(missing_ok=True);self._worker_generation+=1
            try:self._launch_worker()
            except Exception as error:
                self._error='worker_reload_'+type(error).__name__
                atomic_json(self.root/('worker_reload_failure_'+self.ingress.run_id+'_g'+str(self._worker_generation)+'.json'),{'error_type':type(error).__name__,'traceback':traceback.format_exc(),'token':self._worker_reload_pending,'capture_continues':True})
            self._worker_reload_pending=None
        if clock-self._last_catalog>300:
            self._last_catalog=clock
            for alias in ['TMFR1','TXFR1']:
                if alias=='TXFR1' and not self.config.get('additional_subscriptions_approved'):continue
                try:
                    _,code,info=contract_info(self._api,alias)
                    if self.contracts.get(code)!=info:
                        self.contracts[code]=info;self.ingress.capture('ContractMapping',None,info)
                except Exception as error:self._error='contract_catalog_'+type(error).__name__
    def _assert_deployment_authorized(self):
        if self.mode!='live':return
        file=self.config.get('deployment_authorization_file')
        if not file:raise RuntimeError('explicit collector-only deployment authorization required')
        raw=Path(file).read_bytes();a=json.loads(raw)
        if not (a.get('approved') is True and a.get('user_authorization_reference') and a.get('registered_at') and a.get('run_mode')=='collector_only' and a.get('source_version')==SOURCE_VERSION):raise RuntimeError('invalid deployment authorization')
        registered=datetime.fromisoformat(a['registered_at'])
        if registered.tzinfo is None or registered>datetime.now(timezone.utc):raise RuntimeError('invalid pre-registration timestamp')
        config_sha=hashlib.sha256(json.dumps(self.config,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        if a.get('config_sha256')!=config_sha:raise RuntimeError('deployment configuration hash mismatch')
        if a.get('capture_run_id')!=self.ingress.run_id or not self.config.get('capture_run_id'):raise RuntimeError('pre-registered run mismatch')
        if Path(a.get('root','')).resolve()!=self.root or a.get('source_sha256')!=self._parent_sources:raise RuntimeError('deployment path or source hash mismatch')
        if self.root.name=='shioaji' or self.db_path.exists():raise RuntimeError('V2 requires an independent new database')
        self._approved_authorization_sha256=hashlib.sha256(raw).hexdigest()
    def _launch_worker(self):
        # No worker creation code exists in this collector-only runtime.
        self._health.update(ShadowWorkerEnabled=False,WorkerPid=None)
        return False
    def _recover_capture(self):
        raise RuntimeError('v2 requires explicit emergency recovery and a separately registered new live run')
    def _publish_health(self,store):
        try:
            self._health.update(HealthFileCurrent=True,HealthPublishFailures=self._health_publish_failures)
            atomic_json(self.health_path,self._health)
        except PermissionError as error:
            # This view is expendable. A Windows reader must not stop raw SQL.
            self._health_publish_failures+=1;self._health.update(HealthFileCurrent=False,HealthPublishFailures=self._health_publish_failures,LastHealthPublishErrorType=type(error).__name__)
            store.diagnostic('health_view_publish_failure',{'error_type':type(error).__name__,'raw_capture_continues':True,'count':self._health_publish_failures})
    def _write_loop(self):
        store=None
        try:
            store=CaptureStore(self.db_path,self.ingress.run_id,self.mode,self.contracts,self.calendar)
            store.diagnostic('collector_started',{'RunMode':'collector_only','SourceVersion':SOURCE_VERSION,'FinalTestEligible':False})
            last_health=0.
            while True:
                if self.stop_event.is_set() and self._stop_deadline is None:self._stop_deadline=time.perf_counter()+float(self.config.get('stop_timeout_seconds',5))
                if self.stop_event.is_set() and self.ingress.drained():break
                if self.stop_event.is_set() and self._stop_deadline is not None and time.perf_counter()>=self._stop_deadline:
                    self.ingress.mark_stop_timeout();self._stop_timed_out=True
                    raise TimeoutError('snapshot or queue shutdown deadline exceeded')
                if not self.stop_event.is_set() and not self.ready.is_set():
                    self._health.update(store.health(self.ingress.stats(),self.config.get('max_database_bytes',20000000000),self.config.get('minimum_free_bytes',5000000000)))
                    if not self._health['CapacitySafe']:raise RuntimeError('storage_capacity_guard')
                    self._health.update(WriterAlive=True,CollectorReady=True,CollectorState='RUNNING',RunMode='collector_only',ShadowWorkerEnabled=False,WorkerPid=None,UpdatedAtUtc=datetime.now(timezone.utc).isoformat())
                    self._publish_health(store)
                    if self._health.get('HealthFileCurrent') and not self.stop_event.is_set() and self.ingress.enabled:self.ready.set()
                batch=[];batch_committed=False
                batch=assign_fifo(self.ingress.take_batch(self.config.get('batch_size',256),.02 if self.stop_event.is_set() else .2),store.last_sequence)
                self.ingress.assigned(batch)
                if batch:
                    store.contracts=dict(self.contracts);store.calendar=self.calendar
                    batch_started=time.perf_counter_ns()
                    try:store.append_batch(batch)
                    finally:
                        self.ingress.observe('WriterBatchDuration',time.perf_counter_ns()-batch_started)
                        self.ingress.observe('SQLiteCommitDuration',store.last_sqlite_commit_ns)
                    self.ingress.committed(batch);batch_committed=True
                for diagnostic in self.ingress.peek_diagnostics():
                    store.diagnostic('capture_rejected',diagnostic)
                    self.ingress.ack_diagnostic(diagnostic['CallbackEntrySequence'])
                if time.monotonic()-last_health>=1:
                    last_health=time.monotonic();stats=self.ingress.stats();self._health.update(store.health(stats,self.config.get('max_database_bytes',20000000000),self.config.get('minimum_free_bytes',5000000000)))
                    if not self._health['CapacitySafe']:self.ingress.enabled=False;self._capacity_paused=True;self._error='storage_capacity_guard'
                    self._health.update(WriterAlive=True,LastErrorType=self._error,UpdatedAtUtc=datetime.now(timezone.utc).isoformat());self._publish_health(store)
            store.diagnostic('collector_final_counters',self.ingress.stats());store.close(clean=not self._stop_timed_out);store=None
            self._health.update(self.ingress.stats());self._health.update(CollectorReady=False,CollectorState='STOPPED',WriterAlive=False,UpdatedAtUtc=datetime.now(timezone.utc).isoformat());self._publish_health_view_after_close()
        except Exception as error:
            self.ingress.begin_stop();self._capacity_paused=True;self._error='writer_'+type(error).__name__
            pending=self.ingress.fail_pending(batch if 'batch' in locals() and not batch_committed else [])
            failure={'error_type':type(error).__name__,'traceback':traceback.format_exc(),'counters':self.ingress.stats(),'batch_commit_returned_successfully':bool(batch_committed) if 'batch_committed' in locals() else False,'uncommitted_batch_sequences':[e.local_sequence for e in pending],'requires_review':True}
            # Best-effort separate emergency evidence; never silently count it as
            # committed SQL data or feed it back into issued forecasts.
            try:
                from dataclasses import asdict
                emergency=self.root/('uncommitted_batch_'+self.ingress.run_id+'.json')
                failure['emergency_sha256']=save_emergency(emergency,pending,self.ingress.stats(),self.ingress.peek_diagnostics(),database_binding=store.recovery_binding() if store else None)
                failure['emergency_batch_file']=emergency.name
            except Exception as salvage_error:failure['emergency_batch_error_type']=type(salvage_error).__name__
            atomic_json(self.root/('writer_failure_'+self.ingress.run_id+'.json'),failure)
            self._health.update(self.ingress.stats());self._health.update(WriterAlive=False,CollectorReady=False,CollectorState='STOP_INCOMPLETE',LastErrorType=self._error,UpdatedAtUtc=datetime.now(timezone.utc).isoformat());atomic_json(self.health_path,self._health)
        finally:
            self.ready.clear();self._stopped.set()
            if store is not None:store.close(clean=False)
    def status(self):return {**self._health,**self.ingress.stats(),'WriterThreadAlive':bool(self.writer and self.writer.is_alive()),'WorkerProcessAlive':bool(self.worker and self.worker.poll() is None),'WorkerReloadPending':self._worker_reload_pending,'CaptureRecoveryPending':self._capture_recover_pending,'LastErrorType':self._error}
    def _publish_health_view_after_close(self):
        try:atomic_json(self.health_path,self._health)
        except Exception as error:self._health['FinalHealthPublishError']=type(error).__name__
    def stop(self,timeout=None):
        limit=float(self.config.get('stop_timeout_seconds',5) if timeout is None else timeout)
        if not math.isfinite(limit) or limit<=0:raise ValueError('positive finite stop timeout required')
        self.ingress.begin_stop();self.ready.clear();self._stop_deadline=time.perf_counter()+limit;self.stop_event.set()
        if self.writer:self.writer.join(timeout=limit)
        complete=bool(self._stopped.is_set() and not self._stop_timed_out and not self._error and self.ingress.stats()['UncommittedEvents']==0 and self.ingress.drained())
        if not complete:
            self._stop_timed_out=True;self.ingress.mark_stop_timeout()
            atomic_json(self.root/('stop_incomplete_'+self.ingress.run_id+'_'+uuid.uuid4().hex+'.json'),{'counters':self.ingress.stats(),'WriterMayStillRun':bool(self.writer and self.writer.is_alive()),'FinalTestEligible':False,'RecordedAtUtc':datetime.now(timezone.utc).isoformat()})
        if self.writer and not self.writer.is_alive():self._lock_path.unlink(missing_ok=True)
        # API and subscriptions belong to the host; never stop or unsubscribe here.
        return {'complete':complete,'counters':self.ingress.stats(),'writer_alive':bool(self.writer and self.writer.is_alive()),'final_test_eligible':False}

def load_runtime(config_path,api,primary_contract):
    cfg=read(config_path);root=Path(cfg['root'])
    if not root.is_absolute():cfg['root']=str((ROOT/root).resolve())
    for key in ['calendar_file','research_python','M_model_file','K_model_file']:
        if cfg.get(key) and not Path(cfg[key]).is_absolute():cfg[key]=str((ROOT/cfg[key]).resolve())
    return ResearchSidecar(cfg).start(api,primary_contract)
