"""Composition of existing Capture with one independent SDK owner; no Engine imports."""
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import multiprocessing,threading,contextlib,json,time,uuid,os,shutil,hashlib,sys,sqlite3
from datetime import datetime,timezone
from . import VERSION
from .relocation import capture_path
from .common import HISTORY_CONTRACTS,load,atomic,canonical,digest,file_sha,stamp,aware,calendar_from_config,validate_config,integer
from .historical_calendar import for_request
from .older_days import CLOSED,EMPTY,day_calendar,is_older
from .closed_nights import NIGHTS as CLOSED_NIGHTS, planned as closed_night
from .state import State
from .schedule import plan,quota,eligibility
from .history_budget import DYNAMIC, market_scope, usage_gate
from .history import stage,stage_minutes,publish,recover_publications,save_snapshot_failure
from .history_schema import SnapshotFailure,TickContentError
from .inventory import inventory_jobs
from .owner import Owner,CapacityRecheckPending,real_factory,own_session_failure,traffic_valid
from .diagnostics import failure,persist,redact
from .history_resources import MeasuredIngress, dispatch_resources, HistoryDispatchDeferred, STATE_LOCK_SECONDS
from .resource_supervision import ResourceSupervisor,runtime_reason
from .reliability import ObservationPublisher,bind_writer_observations
from .writer_stages import StagedIngress,bind_writer_stages,writer_snapshot
from .dashboard import Dashboard
from .operation_policy import is_long,verify_start,valid_runtime,remaining_seconds,public_status
from .calendar_windows import rest_seconds
from .sqlite_archive import settle_closed_wal

USAGE_INTERVAL_SECONDS=60

def wait_owner_operation(future,timeout,pump,phase):
    end=time.monotonic()+timeout
    while True:
        pump(phase)
        remaining=end-time.monotonic()
        if remaining<=0:return future.result(timeout=0)
        try:return future.result(timeout=min(.1,remaining))
        except TimeoutError:
            if future.done():raise

def closed_lease(receipt):
    # Without a confirmed logout the lease stays open. The next start must first prove that
    # this process ended, through the approved dead owner decision.
    return 'SESSION_LOST' if receipt.get('session_lost') else 'CLOSED'

class StopResult:
    """Keep one stop Future across host timeouts; completed failures require an explicit retry."""
    def __init__(self):self.future=None
    def ready(self,blocked):return not blocked or self.future is not None and self.future.done()
    def collect(self,owner,timeout,pump,phase):
        if self.future is None:
            self.requested={'monotonic_ns':time.monotonic_ns(),'wall_ns':time.time_ns()}
            self.future=owner.submit('stop')
        try:
            receipt=wait_owner_operation(self.future,timeout,pump,phase)
            progress=receipt.get('progress',{}) if isinstance(receipt,dict) else {}
            no_SDK=progress.get('SDK_constructed') is False and progress.get('login_attempted') is False
            closed=receipt.get('session_closed') is True and (receipt.get('logout_called') is True or no_SDK) if isinstance(receipt,dict) else False
            if not (closed or isinstance(receipt,dict) and receipt.get('session_lost')) or not isinstance(receipt.get('capture'),dict):
                raise RuntimeError('stop_receipt_not_confirmed')
            self.future=None
            return dict(receipt,stop_requested_at=self.requested)
        except BaseException:
            # A host deadline is not cancellation. Never enqueue a second stop while the first is pending.
            if self.future.done():self.future=None
            raise

def flush_failures(owner,state,metadata):
    if owner:
        for record in owner.take_failures():
            errors=persist(record,state,metadata)
            if errors and getattr(owner,'diagnostic_write_failure',None) is None:
                owner.diagnostic_write_failure={'failure_id':record['failure_id'],'errors':errors}

def publication_times(requests):
    # completed_at is recorded in the same transaction as COMMITTED. A migrated
    # observation only dates its verification, not the original publication.
    committed=[r for r in requests if r.get('publication_state')=='COMMITTED']
    latest=max((r for r in committed if r.get('budget_origin')=='publication_commit'
                and r.get('budget_completed_at') is not None),key=lambda r:r['budget_completed_at'],default=None)
    validated=next((r for r in reversed(committed) if r.get('validation_status')=='VALIDATED'),None)
    return dict(last_successful_request_at=datetime.fromtimestamp(latest['budget_completed_at'],timezone.utc).isoformat() if latest else None,
                last_publication_id=latest['id'] if latest else None,
                last_publication_status=latest['validation_status'] if latest else None,
                last_validated_download_at=validated['success_at'] if validated else None)


def source_files():
    base=Path(__file__).resolve().parent;project=base.parents[3]
    own={str(p.resolve()):file_sha(p) for p in base.glob('*.py')}
    entry=base.parent.parent/'collector.py';own[str(entry)]=file_sha(entry)
    own.update({str(p.resolve()):file_sha(p) for p in (base/'capture').glob('*.py')})
    ui=base.parents[1]/'dashboard'
    for folder in ('src','dist'):
        for p in (ui/folder).rglob('*'):
            if p.is_file():own[str(p.resolve())]=file_sha(p)
    for n in ('package.json','pnpm-lock.yaml','tsconfig.json','vite.config.ts','index.html'):
        p=ui/n
        if p.is_file():own[str(p.resolve())]=file_sha(p)
    for p in (base.parents[1]/'windows').glob('*'):
        if p.is_file() and p.suffix in ('.py','.bat','.url','.ps1'):own[str(p.resolve())]=file_sha(p)
    for p in (base.parents[1]/'operations').glob('*.py'):own[str(p.resolve())]=file_sha(p)
    for p in (base.parents[1]/'windows/tray').glob('*'):
        if p.is_file() and p.suffix in ('.cs','.ps1','.exe'):own[str(p.resolve())]=file_sha(p)
    return own

def authority(cfg,path,now=None,*,verify_recovery_claim=True):
    now=now or datetime.now(timezone.utc);a=load(path,65536)
    if a.get('approved') is not True or a.get('live_login_approved') is not True or not a.get('user_reference'):raise RuntimeError('explicit_collector_login_approval_required')
    if a.get('config_sha256')!=digest(cfg) or a.get('source_sha256')!=digest(source_files()):raise RuntimeError('collector_source_or_config_changed')
    if is_long(cfg):
        if not (Path(cfg['metadata_root'])/'jobs.sqlite3').is_file():raise RuntimeError('existing_metadata_required_no_counter_reset')
        verify_start(cfg,a,a['source_sha256'],now,verify_recovery_claim=verify_recovery_claim)
    elif not aware(a['valid_from'])<=now<=aware(a['valid_until']):raise RuntimeError('collector_authorization_expired')
    if cfg.get('session_management')!='self_only_v1' or a.get('session_management')!='self_only_v1':raise RuntimeError('explicit_self_session_policy_required')
    if a.get('trade_mutations')!=0 or a.get('Collector_only') is not True:raise RuntimeError('collector_purpose_mismatch')
    import re
    if a.get('max_logins')!=1 or a.get('max_instances')!=1 or not re.fullmatch('[a-f0-9]{64}',str(a.get('person_sha256',''))):raise RuntimeError('single_owner_and_person_binding_required')
    if a.get('calendar_sha256')!=file_sha(cfg['official_calendar_path']):raise RuntimeError('calendar_changed')
    if cfg.get('historical_window_mode')=='calendar_off_market' and a.get('historical_schedule_calendar_sha256')!=file_sha(cfg['historical_schedule_calendar_path']):raise RuntimeError('historical_schedule_calendar_changed')
    return a

class BrokerCredentials(dict):
    __slots__=('redaction_secrets',)

def credentials(cfg,permit):
    # Only invoked by the owner after explicit authorization. Never printed or exported.
    p=Path(cfg['credential_file']);values={}
    if p.stat().st_size>65536:raise RuntimeError('credential_file_size')
    for s in p.read_text(encoding='utf-8-sig').splitlines():
        s=s.strip()
        if not s or s.startswith('#'):continue
        k,v=s.split('=',1)
        if k.strip() not in ('COLLECTOR_API_KEY','COLLECTOR_SECRET_KEY','COLLECTOR_PERSON_ID') or k.strip() in values:raise RuntimeError('collector_credential_schema')
        values[k.strip()]=v.strip().strip('"').strip("'")
    if set(values)!=set(('COLLECTOR_API_KEY','COLLECTOR_SECRET_KEY','COLLECTOR_PERSON_ID')) or not all(values.values()):raise RuntimeError('collector_credentials_incomplete')
    if hashlib.sha256(values['COLLECTOR_PERSON_ID'].encode()).hexdigest()!=permit.get('person_sha256'):raise RuntimeError('collector_person_binding')
    result=BrokerCredentials(api_key=values['COLLECTOR_API_KEY'],secret_key=values['COLLECTOR_SECRET_KEY'])
    result.redaction_secrets=tuple(values.values())
    return result

class Singleton:
    def __init__(self,path):self.path=Path(path)
    def __enter__(self):
        self.path.parent.mkdir(parents=True,exist_ok=True);self.f=self.path.open('a+b')
        try:
            if self.path.stat().st_size==0:self.f.write(b'0');self.f.flush()
            self.f.seek(0)
            if os.name=='nt':
                import msvcrt;msvcrt.locking(self.f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl;fcntl.flock(self.f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:self.f.close();raise RuntimeError('independent_collector_singleton_owned')
        return self
    def __exit__(self,*exc):self.f.close()

def make_capture(cfg,run,permit,calendar=None):
    from .capture.runtime import ResearchSidecar
    from .capture.ingress import SOURCE_VERSION
    class Capture(ResearchSidecar):
        def status(self):
            # The inherited status() reads ingress.stats() under the same RLock.
            if not self.ingress._state_lock.acquire(timeout=STATE_LOCK_SECONDS):
                return {'CaptureRunId':self.ingress.run_id,'FIFOReadError':'fifo_status_lock_timeout'}
            try:return super().status()
            finally:self.ingress._state_lock.release()

        def _publish_health(self,store):
            self.database_id=store.binding['DatabaseId'];self._health['DatabaseId']=self.database_id
            if not self._writer_health_clock_bound:
                self._writer_health_clock_bound=True
                self._health['ResourceWriterSampleMonotonic']=self._writer_created_monotonic
                self._health_view=ObservationPublisher(self.health_path)
                bind_writer_observations(store,self._health,self.ingress)
                bind_writer_stages(store,self.ingress)
            view=self._health_view
            # Readiness concerns the Writer and the committed store. The view is disposable.
            self._health.update(HealthFileCurrent=view.published and view.error is None,HealthViewAvailable=view.error is None,
                                HealthPublishFailures=view.failures,LastHealthPublishErrorType=view.error)
            view.offer(canonical(self._health))
            if not self.stop_event.is_set() and self.ingress.enabled and self._health.get('CapacitySafe'):
                self.ready.set()

        def _publish_health_view_after_close(self):
            if self._writer_health_clock_bound:
                self._health_view.offer(canonical(self._health))
                self._health_view.close()

        def refresh(self):
            prior=self._error
            super().refresh()
            if self._error!=prior and isinstance(self._error,str) and self._error.startswith('control_'):
                self._health['ControlViewError']=self._error
                self._error=prior
            elif self._error is None:
                self._health.pop('ControlViewError',None)
    folder=Path(cfg['live_storage_root'])/run
    capture_cfg={'root':str(folder.resolve()),'capture_run_id':run,'calendar_file':cfg['official_calendar_path'],'run_mode':'collector_only','shadow_enabled':False,
                 'queue_capacity':cfg['live_queue_capacity'],'batch_size':256,'max_database_bytes':cfg['live_max_database_bytes'],'minimum_free_bytes':cfg['minimum_free_bytes'],
                 'local_research_storage_confirmed':True,'additional_subscriptions_approved':False,'startup_timeout_seconds':5,'stop_timeout_seconds':10,
                 'deployment_authorization_file':str(folder/'deployment_authorization.json')}
    folder.mkdir(parents=True,exist_ok=False)
    from .capture import runtime
    sources={n:file_sha(Path(runtime.__file__).parent/n) for n in ('runtime.py','storage.py','schema.py','ingress.py','recovery.py')}
    atomic(folder/'deployment_authorization.json',{'approved':True,'user_authorization_reference':permit['user_reference'],'registered_at':stamp(),'run_mode':'collector_only','source_version':SOURCE_VERSION,'config_sha256':digest(capture_cfg),'capture_run_id':run,'root':str(folder.resolve()),'source_sha256':sources})
    capture=Capture(capture_cfg)
    ingress=capture.ingress
    capture.ingress=StagedIngress(ingress.queue.maxsize,ingress.mode,run_id=ingress.run_id,sdk_version=ingress.sdk_version)
    capture._writer_health_clock_bound=False
    capture._writer_created_monotonic=time.monotonic()
    if calendar:
        from .calendar_manager import bound_capture_calendar
        capture.calendar=bound_capture_calendar(calendar)
    return capture

def live_healthy(stats,owner):
    return bool(stats.get('WriterAlive') and stats.get('CapacitySafe') and not stats.get('DroppedEvents') and not stats.get('CaptureErrors') and not owner.error and owner.connection=='CONNECTED')

def maintenance_probe(marker):
    """Only absence permits background work. Never write Metadata from the SDK thread."""
    try:marker.stat()
    except FileNotFoundError:return False,None
    except OSError as error:return True,error
    return True,None

def history_pool():
    return ProcessPoolExecutor(max_workers=1,mp_context=multiprocessing.get_context('spawn'))

class Service:
    def __init__(self,cfg,permit,state,owner,pool,calendar,run):
        self.cfg=cfg;self.permit=permit;self.state=state;self.owner=owner;self.pool=pool;self.calendar=calendar;self.run=run;self.pending=None;self.processing=None;self.paused=False;self.pause_reason='initializing';self.last_result=None;self.current_product='TMF'
        self.scheduler_state=None;self.scheduler_context={};self.next_schedule_check=0;self.current_minute=None
        self.history_storage_ready=True
        self.gap_observer=None;self.current_repair=None;self.history_not_before=0
        self.last_resource_deferral=()
        self.local_losses=0
    def submit_work(self,function,*args):
        try:return self.pool.submit(function,*args)
        except BrokenProcessPool:
            # The payload is still in memory. Replace the dead local worker once, with no SDK call.
            self.pool.shutdown(wait=False)
            self.pool=history_pool()
            self.state.evidence('history_worker_replaced',{'run_id':self.run})
            return self.pool.submit(function,*args)
    def note_local_loss(self):
        # One loss stays with its own request. A repeat means a local fault that would waste traffic.
        self.local_losses+=1
        if self.local_losses>=2:self.paused=True;self.pause_reason='history_local_failure_repeated'
    def repairs(self):
        candidates=self.gap_observer.candidates() if self.gap_observer else ()
        if self.cfg.get('history_accounting')!=DYNAMIC or self.cfg.get('night_native_repair')!='closed_all_day_v1':
            return [r for r in candidates if r['query_type']=='RangeTime']
        return candidates
    def minute_jobs(self,now):
        if not self.gap_observer or not self.gap_observer.ready:
            return []
        tried={row[0] for row in self.state.db.execute("""SELECT d.minute_plan FROM history_dispatch d
            JOIN requests r ON r.id=d.request_id WHERE d.minute_plan IS NOT NULL
            AND (r.state!='NOT_DISPATCHED' OR d.dispatched_at IS NOT NULL OR d.sdk_entered_at IS NOT NULL OR d.response_at IS NOT NULL)""")}
        recent=set(self.calendar.completed(now)[-3:])
        jobs=[]
        for row in self.gap_observer.snapshot.get('rows',[]):
            scope=row['scope']
            if (scope['product'],scope['channel'],scope['session'])!=('TMF','Tick','day') or scope['day'] not in recent:
                continue
            if (now<=aware(scope['end']) or not any(g['right']-g['left']>=60*10**9 for g in row['gaps'])
                    or any(source['exact_month_verified'] and source['completeness']=='COMPLETE' for source in row['sources'])):
                continue
            minute={k:scope[k] for k in ('day','month','contract','session','start','end')}
            if canonical(minute).decode() in tried:
                continue
            jobs.append({'product':'TMF','day':scope['day'],'requested_contract':scope['contract'],'method':'kbars',
                         'priority':2,'priority_name':'recent_minute_gap','minute':minute})
        return jobs

    def refresh_schedule(self,now,free_bytes,live_healthy):
        if self.cfg.get('historical_window_mode')!='calendar_off_market':return
        if time.monotonic()<self.next_schedule_check:return
        self.next_schedule_check=time.monotonic()+5
        permit=self.permit
        # Take one published sample before dating this check. The loop timestamp
        # can predate a concurrent periodic usage completion.
        reading=getattr(self.owner,'reading',None)
        if reading is not None:
            usage,observed,started,failed=reading
            now=datetime.now(timezone.utc)
        else:
            usage,observed,started,failed=(self.owner.usage,self.owner.usage_at,
                                           getattr(self.owner,'usage_started_at',None),self.owner.usage_failed)
        context={**self.scheduler_context,'authorized':self.cfg['historical_enabled'] and permit.get('history_download_approved') is True and valid_runtime(permit,now),
                 'paused':self.paused or not self.history_storage_ready,'review':bool(self.state.history_review()),'session_state':self.owner.connection,
                 'connections_control':'monitor_only','usage_at':observed,'usage_failed':failed,
                 'queue_safe':live_healthy,'inflight':bool(self.pending or self.processing),'valid_until':permit['valid_until'],
                 'repairs':self.repairs(),'coverage_startup_pending':bool(self.gap_observer and not self.gap_observer.ready and not self.gap_observer.error)}
        dynamic=self.cfg.get('history_accounting')==DYNAMIC
        if dynamic:context.update(gap_screen=self.gap_observer.incremental_screen if self.gap_observer else None,
                                  minute_jobs=self.minute_jobs(now),paused=self.paused,storage_ready=self.history_storage_ready)
        requests=self.state.history_requests() if dynamic else [dict(r) for r in self.state.db.execute('SELECT * FROM requests')]
        if dynamic:
            context['usage_started_at']=started
            if (started is not None and not context.get('owner_busy') and
                    any(r['budget_completed_at'] is not None and not r['budget_released'] for r in requests)):
                cycle,problem=usage_gate(self.calendar,now,usage,context['usage_at'],context['usage_failed'],started)
                if not problem:
                    self.state.release_observed(requests,cycle,usage,started,context['usage_at'],now.timestamp())
        self.scheduler_state=eligibility(self.calendar,self.cfg,now,requests,
                                         self.state.jobs()+self.state.legacy_jobs(),usage,free_bytes,context)
        self.next_history_candidate=self.scheduler_state.pop('_candidate',None)
        if dynamic:
            self.scheduler_state.update(publication_times(requests))
            current=next((r for r in requests if r['state'] in ('INFLIGHT','UNKNOWN')),None)
            scope=json.loads(current.get('repair_plan') or current.get('minute_plan') or '{}') if current else {}
            self.scheduler_state['current_work']=({'product':current['product'],'date':current['day'],
                'session':scope.get('session','all_day'),'contract':scope.get('contract',HISTORY_CONTRACTS[current['product']]),
                'method':current.get('dispatch_method') or 'ticks'} if current else None)
            latest=next((r for r in reversed(requests) if r.get('usage_after') and 'bytes' in json.loads(r['usage_after'])),None)
            self.scheduler_state['last_usage_delta_bytes']=(
                json.loads(latest['usage_after'])['bytes']-json.loads(latest['usage_before'])['bytes'] if latest else None)
            self.scheduler_state['scan_pending']=context['coverage_startup_pending']
            self.scheduler_state['scan_error']=getattr(self.gap_observer,'error',None)
            if requests:
                latest_request=requests[-1]
                self.scheduler_state['last_request_state']=latest_request['state']
                self.scheduler_state['last_request_reason']=latest_request['reason']
                self.scheduler_state['last_request_phase']=('response_received' if latest_request.get('response_at') else
                    'sdk_entered' if latest_request.get('sdk_entered_at') else
                    'dispatch_fenced' if latest_request.get('dispatch_at') is not None else 'locally_reserved') if latest_request['state']=='INFLIGHT' else latest_request['state']
                diagnostic=json.loads(latest_request.get('local_diagnostic') or '{}')
                self.scheduler_state['last_dispatch_resources']=json.loads(latest_request.get('resource_snapshot') or 'null') or diagnostic.get('resources')
                self.scheduler_state['last_request']={key:latest_request.get(key) for key in
                    ('id','day','state','response_at','publication_state','validation_status','contract_verified','source_completeness','review_reason')}
            self.scheduler_state['dispatch_resources']=context.get('dispatch_resources')
            if context.get('dispatch_resources'):
                self.record_resource_deferral(context['dispatch_resources'])
                # Keep every original blocker, but lead with the concrete cause of the outer gates.
                decision=context['dispatch_resources']
                reasons=self.scheduler_state['blocking_reasons']
                if reasons and (decision['reasons'] or context.get('owner_busy')):
                    specific=[]
                    if decision.get('archive_inflight'):specific.append('history_archive_inflight')
                    if decision.get('coverage_inflight'):specific.append('history_coverage_inflight')
                    if context.get('owner_busy'):specific.append('history_owner_busy')
                    specific.extend(reason for reason in decision['reasons'] if reason!='history_background_work_inflight')
                    at=next((i for i,x in enumerate(reasons) if x in ('queue_not_drained_or_unsafe','resource_supervision_unqualified')),len(reasons))
                    self.scheduler_state['blocking_reasons']=list(dict.fromkeys(reasons[:at]+specific+reasons[at:]))
            self.scheduler_state['execution_state']=('validating' if self.processing else 'downloading' if self.pending else
                self.scheduler_state['blocking_reasons'][0] if not self.scheduler_state['current_historical_eligibility'] else 'waiting_next_job')
    def diagnose(self,error,stage):
        if callable(getattr(self.owner,'record_failure',None)):self.owner.record_failure(error,stage)
        else:persist(failure(error,stage,{'run_id':self.run,'source_version':VERSION,'source_sha256':self.permit.get('source_sha256')}),self.state,self.cfg['metadata_root'])

    def record_resource_deferral(self,decision):
        reasons=tuple(decision['reasons'])
        if reasons and reasons!=self.last_resource_deferral:
            self.state.evidence('history_resource_wait',decision)
            self.last_resource_deferral=reasons
    def history_step(self,now,free_bytes,live_healthy=True,*,recheck=None):
        c=self.cfg;s=self.state;dynamic=c.get('history_accounting')==DYNAMIC
        self.refresh_schedule(now,free_bytes,live_healthy)
        if self.processing:
            r,work,after=self.processing
            if not work.done():return
            try:
                m=work.result()
                if m.get('FailureRecordOnly'):
                    failure=load(m['evidence_path'])
                    s.fail(r,'historical_snapshot_failed',now.timestamp(),c['historical_retry_backoff'],0,review='snapshot_preservation_boundary',failure_manifest=failure)
                    s.evidence('snapshot_failure_evidence',m)
                    if self.current_product!='TMF':self.pause_reason='mtx_history_day_unfinished';return
                    self.paused=not (self.current_repair or self.current_minute);self.pause_reason='gap_repair_review_required' if self.current_repair or self.current_minute else 'history_review_required'
                    return
                s.staged(r,m['OfficialTradingDate'],m);publish(m,c['historical_storage_root']);s.commit_publication(r,after)
                self.local_losses=0
                if m.get('RequiresOperatorReview') and s.history_review():self.paused=True;self.pause_reason='history_review_required'
                if not self.current_repair and not self.current_minute and self.current_product=='TMF':
                    if m['ValidationStatus']=='PARTIAL':s.db.execute("UPDATE jobs SET next_retry=? WHERE product='TMF' AND day=?",(now.timestamp()+c['historical_retry_backoff'],m['OfficialTradingDate']))
                    s.db.execute("INSERT OR REPLACE INTO control VALUES('backfill_cursor',?)",(m['OfficialTradingDate'],))
                # The capture-gap reader rescans for each new result here. MTX cannot change a TMF gap.
                if self.current_product=='TMF':self.last_result=m
            except BaseException as error:
                self.diagnose(error,'history_worker_or_publication')
                uncertain=s.db.execute('SELECT 1 FROM publication WHERE id=?',(r,)).fetchone() is not None
                failure_path=Path(c['historical_storage_root'])/'.staging'/r/'validation_failure.json'
                try:
                    failure=load(failure_path) if failure_path.exists() else None
                    if failure is not None and (not isinstance(failure,dict) or not isinstance(failure.get('request'),dict)):
                        raise ValueError('history_failure_receipt_invalid')
                except Exception as read_error:
                    self.diagnose(read_error,'history_failure_receipt_read')
                    failure=None
                scoped_job=self.current_repair or self.current_minute
                proof=None
                if (dynamic and not uncertain and not scoped_job and isinstance(error,TickContentError)
                        and failure and failure['request'].get('SourceSHA256')==self.permit['source_sha256']):
                    proof=error.verified_failure_sha256
                    if proof and digest(failure)!=proof:
                        self.diagnose(ValueError('history_failure_receipt_changed'),'history_failure_receipt_read')
                        failure=proof=None
                lost=dynamic and not uncertain and not failure_path.exists()
                closed=bool(proof and failure['reason']==EMPTY and is_older(c,self.current_product,failure['request']['requested_date']))
                isolated=s.fail(r,CLOSED if closed else 'history_validation_or_publication_failed',now.timestamp(),c['historical_retry_backoff'],0,
                                unknown=uncertain,review=None if lost else 'validation_or_publication_boundary',
                                failure_manifest=failure,verified_failure=proof)
                # No general resume: manual pauses and independent safety holds survive completion.
                if lost:
                    if not self.paused:self.pause_reason='history_local_failure_recorded'
                    self.note_local_loss()
                elif not isolated:
                    if uncertain or not scoped_job:self.paused=True
                    self.pause_reason='gap_repair_review_required' if scoped_job else 'history_review_required'
                s.evidence('history_validation_failure',{'id':r,'type':type(error).__name__,
                    'reason':redact(str(error),getattr(self.owner,'secrets',()))[:256]})
            finally:
                # The Future is terminal. A failed ledger transaction leaves its durable
                # claim in place; do not replay this Future on each service iteration.
                self.processing=None;self.current_repair=None;self.current_minute=None;self.next_schedule_check=0
            return
        if self.pending:
            r,day,f,started,usage,reported=self.pending
            # The callback sets its timestamps before completing the Future. If
            # completion races this observation, consume it on the next pass.
            done=f.done()
            entry=getattr(f,'SDK_entry_at',None)
            response=getattr(f,'response_received_at',None)
            if dynamic and entry and (entry,response)!=getattr(f,'observed_history_boundary',None):
                s.observe_history_sdk(r,entry,response)
                f.observed_history_boundary=(entry,response)
            if not done:
                if not reported and now.timestamp()-started>=c['historical_query_timeout_seconds']:
                    s.fail(r,'SDK_timeout_completion_unknown_no_resubmit',now.timestamp(),c['historical_retry_backoff'],0,unknown=True);self.pending=(r,day,f,started,usage,True)
                return
            payload=None;after={'usage_unknown':True};delta=None
            if dynamic and getattr(f,'SDK_entry_perf_ns',None):
                try:
                    after=self.owner.submit('usage').result(5)
                    if not traffic_valid(after):raise ValueError('post_history_usage_invalid')
                    delta=after['bytes']-usage['bytes']
                    s.db.execute('UPDATE requests SET usage_after=? WHERE id=?',(canonical(after).decode(),r))
                except Exception as error:
                    self.diagnose(error,'post_history_usage');after={'usage_unknown':True};self.owner.usage_failed=True
            try:
                payload=f.result()
                if not dynamic:
                    try:after=self.owner.submit('usage').result(5);delta=after['bytes']-usage['bytes']
                    except Exception as error:self.diagnose(error,'post_history_usage');self.pause_reason='post_response_usage_unknown'
                if delta is not None and delta<0:
                    self.pause_reason='shared_usage_reset_or_inconsistency'
                    if dynamic:self.owner.usage_failed=True
                    else:self.paused=True
                s.evidence('shared_usage_delta',{'request_id':r,'delta':delta,'attribution':'shared_person_usage_not_exact_request_cost'})
                # Account usage may include other applications. Preserve the request's own planned reservation.
                data_calendar=self.calendar if self.current_repair or self.current_minute else for_request(c,day,self.calendar,self.current_product)
                older=is_older(c,self.current_product,day)
                if older:data_calendar=day_calendar(day,payload.get('ts') or () if isinstance(payload,dict) else (),s.history_requests())
                meta={'requested_contract':HISTORY_CONTRACTS[self.current_product],'requested_date':day,'requested_query_type':'AllDay','resolved_contract_at_request':self.owner.capture.contracts,
                      'actual_contract_code':None,'actual_delivery_month':None,'contract_verified':False,'contract_type':'R1','SDKVersion':'1.8.0','source':'Shioaji_HistoricalTicks',
                      'timestamp_semantics':'Taipei_naive_epoch_ns','timestamp_semantics_qualification':'SDK_contract_and_existing_reader_not_real_market_validated','request_id':r,
                      'SourceSHA256':self.permit.get('source_sha256'),'CalendarSHA256':getattr(data_calendar,'sha256',digest(data_calendar.value)),'CalendarVersion':data_calendar.version,
                      'fetched_at':getattr(f,'response_received_at',stamp()),'SDKQueryMs':getattr(f,'query_elapsed_ms',None)}
                if self.current_repair:
                    repair=self.current_repair
                    meta.update(requested_contract=repair['contract'],requested_query_type=repair['query_type'],
                                GapRepairPlan=repair,contract_type='ACTUAL_MONTH_NIGHT' if repair['query_type']=='AllDay' else 'ACTUAL_MONTH_RANGE')
                elif older:
                    meta['SessionHours']=data_calendar.value
                    if 'ClosedNight' in data_calendar.value:meta['ClosedNightScope']=data_calendar.value['ClosedNight']
                elif self.current_product=='MTX' and 'ClosedNight' in data_calendar.value:
                    meta['ClosedNightScope']=data_calendar.value['ClosedNight']
                elif not self.current_minute and day in CLOSED_NIGHTS:
                    meta['ClosedNightScope']=closed_night(day)
                if self.current_minute:
                    meta.update(MinuteBarPlan=self.current_minute,requested_contract=self.current_minute['contract'],
                                requested_query_type='SingleDate',source='Shioaji_HistoricalKbars')
                    work=self.submit_work(stage_minutes,c['historical_storage_root'],r,payload,meta,self.calendar.value,c.get('dependency_path'))
                else:
                    work=self.submit_work(stage,c['historical_storage_root'],r,payload,meta,data_calendar.value,268435456,c.get('dependency_path'))
                self.processing=(r,work,after)
            except SnapshotFailure as error:
                self.diagnose(error,'history_callback_snapshot')
                if self.current_product!='TMF':self.pause_reason='mtx_history_day_unfinished'
                else:self.paused=not (self.current_repair or self.current_minute);self.pause_reason='gap_repair_review_required' if self.current_repair or self.current_minute else 'history_review_required'
                meta={'requested_contract':HISTORY_CONTRACTS[self.current_product],'requested_date':day,'requested_query_type':'AllDay','SDKVersion':'1.8.0','SourceSHA256':self.permit.get('source_sha256'),'request_id':r,'fetched_at':response or stamp()}
                if self.current_repair:
                    repair=self.current_repair
                    meta.update(GapRepairPlan=repair,requested_contract=repair['contract'],requested_query_type=repair['query_type'],
                                contract_type='ACTUAL_MONTH_NIGHT' if repair['query_type']=='AllDay' else 'ACTUAL_MONTH_RANGE')
                if self.current_minute:meta.update(MinuteBarPlan=self.current_minute,requested_contract=self.current_minute['contract'],requested_query_type='SingleDate')
                try:self.processing=(r,self.submit_work(save_snapshot_failure,c['historical_storage_root'],r,error.evidence,meta,268435456,c.get('dependency_path')),{'usage_unknown':True})
                except Exception as dispatch:
                    s.fail(r,'snapshot_evidence_worker_unavailable',now.timestamp(),c['historical_retry_backoff'],0,review='unpreserved_snapshot_boundary')
                    s.evidence('history_preservation_boundary',{'id':r,'RawCompleteSDKExport':False,'reason':type(dispatch).__name__,'snapshot_reasons':error.evidence.get('reasons')})
            except BaseException as error:
                self.diagnose(error,'history_response_or_worker_dispatch')
                received=payload is not None
                if received and not dynamic and not (self.current_repair or self.current_minute):self.paused=True;self.pause_reason='history_review_required'
                entered=getattr(f,'SDK_entry_perf_ns',None) is not None
                safe_message=redact(str(error),getattr(self.owner,'secrets',()))[:256]
                diagnostic={'exception_type':type(error).__name__,'exception_message':safe_message}
                if isinstance(error,HistoryDispatchDeferred):
                    diagnostic['resources']=error.evidence
                reason=str(error) if isinstance(error,HistoryDispatchDeferred) else 'history_local_preflight_rejected'
                if dynamic and not entered and not received and not getattr(self.owner,'query_pending',False) and s.not_dispatched(
                        r,reason,now.timestamp()+30,diagnostic):
                    self.history_not_before=time.monotonic()+5
                    self.pause_reason=reason
                else:
                    if received:
                        reason='history_response_persistence_failed'
                    elif dynamic:
                        reason='history_sdk_query_failed_completion_unknown' if entered else 'history_sdk_completion_unknown'
                    else:
                        reason='query_'+type(error).__name__
                    s.fail(r,reason,now.timestamp(),c['historical_retry_backoff'],0 if received else c['historical_max_retries'],
                           unknown=dynamic and not received,review='unpreserved_response_boundary' if received and not dynamic else None)
                    if received and dynamic:
                        self.pause_reason=reason
                        self.note_local_loss()
                    s.evidence('history_query_failure',{'id':r,**diagnostic,'RawCompleteSDKExport':False,'SDK_response_received':received})
            self.pending=None
            if not self.processing:self.current_repair=None;self.current_minute=None
            self.next_schedule_check=0;return
        if c.get('historical_window_mode')=='calendar_off_market':
            if not self.scheduler_state or not self.scheduler_state['current_historical_eligibility']:
                self.pause_reason=(self.scheduler_state or {}).get('blocking_reasons',['scheduler_unavailable'])[0];return
            # One bounded decision per five seconds. Pending/Worker completion is still polled above.
            # Never reuse an eligible cached decision after this attempt.
            if getattr(self,'last_attempted_schedule',None)==self.scheduler_state['observed_at']:return
            self.last_attempted_schedule=self.scheduler_state['observed_at']
        if not self.history_storage_ready:
            self.pause_reason='history_storage_recovery_required';return
        if getattr(self.owner,'usage_failed',False):
            self.pause_reason='usage_unavailable';return
        if s.history_review():self.paused=True;self.pause_reason='history_review_required';return
        if self.paused or not c['historical_enabled'] or self.permit.get('history_download_approved') is not True:self.pause_reason=self.pause_reason if self.paused else 'historical_not_authorized';return
        if not valid_runtime(self.permit,now):self.pause_reason='authorization_expired';return
        if dynamic and time.monotonic()<self.history_not_before:
            self.pause_reason='history_local_retry_wait';return
        if not dynamic:
            if self.gap_observer and not self.gap_observer.ready and not self.gap_observer.error:
                self.pause_reason='coverage_startup_pending';return
            proposed=plan(self.calendar,s.jobs()+s.legacy_jobs(),c,now,self.repairs())
            if not proposed['jobs']:self.pause_reason=proposed['reason'] if proposed['reason']!='ok' else 'no_eligible_TMF_job';return
            ok,reason=quota(s,self.calendar,c,now,self.owner.usage,free_bytes,live_healthy,usage_at=self.owner.usage_at)
            if not ok:self.pause_reason=reason;return
        try:
            previous_sample=self.owner.usage_at
            usage=self.owner.submit('usage').result(5)
        except Exception as error:
            if own_session_failure(error):
                raise
            self.owner.usage_failed=True
            self.diagnose(error,'history_pre_dispatch_usage')
            self.pause_reason='usage_unavailable'
            return
        if dynamic and self.owner.usage_at<=previous_sample:
            self.pause_reason='usage_stale';return
        if recheck is not None:
            decision=recheck()
            if decision['reasons']:
                self.scheduler_state['dispatch_resources']=decision
                self.record_resource_deferral(decision)
                self.history_not_before=time.monotonic()+5
                self.pause_reason='history_resource_changed_before_dispatch'
                return
        if c.get('historical_window_mode')=='calendar_off_market':
            # Re-evaluate current time, same-cycle usage, source review and all safety conditions.
            now=datetime.now(timezone.utc);self.next_schedule_check=0;self.refresh_schedule(now,free_bytes,live_healthy)
            self.last_attempted_schedule=self.scheduler_state['observed_at']
            if not self.scheduler_state['current_historical_eligibility']:self.pause_reason=self.scheduler_state['blocking_reasons'][0];return
            if not dynamic:
                proposed=plan(self.calendar,s.jobs()+s.legacy_jobs(),c,now,self.repairs())
                if not proposed['jobs']:self.pause_reason='no_eligible_TMF_job';return
        if dynamic:
            candidate=self.next_history_candidate
            cycle=self.scheduler_state['current_quota_cycle']
            reserved=self.scheduler_state['next_estimated_cost_bytes']
            held=self.scheduler_state['traffic']['unsettled_estimate_bytes']
        else:
            ok,cycle=quota(s,self.calendar,c,now,usage,free_bytes,live_healthy,usage_at=self.owner.usage_at)
            if not ok:self.pause_reason=cycle;return
            candidate=proposed['jobs'][0]
            reserved=c['historical_request_reservation_bytes']
        day=candidate['day'];r=uuid.uuid4().hex
        repair=candidate.get('repair');minute=candidate.get('minute')
        night=repair and repair['query_type']=='AllDay'
        product=candidate['product']
        data_calendar=self.calendar if repair or minute else for_request(c,day,self.calendar,product)
        s.reserve(r,day,cycle,reserved,usage,now.timestamp(),product=product,repair=repair,
                  method=candidate.get('method','ticks') if dynamic else None,minute=minute)
        s.evidence('history_request_calendar',{'request_id':r,'CalendarSHA256':getattr(data_calendar,'sha256',digest(data_calendar.value)),'CalendarVersion':data_calendar.version,'before_SDK':True})
        calendar=self.calendar
        def check_dispatch():
            current=datetime.now(timezone.utc)
            decision=None
            if recheck is not None:
                decision=recheck()
                if decision['reasons']:
                    raise HistoryDispatchDeferred(decision)
            if not valid_runtime(self.permit,current) or self.calendar is not calendar or calendar.cycle(current)!=cycle:
                raise RuntimeError('history_window_or_reserved_cycle_changed')
            if dynamic:
                _,problem=usage_gate(calendar,current,self.owner.usage,self.owner.usage_at,
                                     self.owner.usage_failed,getattr(self.owner,'usage_started_at',None))
                if problem:raise RuntimeError(problem)
                state,reason=market_scope(calendar,c,current)
                live=state['current_session']
                if reason or live and not (repair or minute):
                    raise RuntimeError('history_window_or_reserved_cycle_changed')
                if night and (c.get('night_native_repair')!='closed_all_day_v1' or current<=aware(repair['end'])):
                    raise RuntimeError('night_repair_not_authorized_or_session_open')
                s.fence_history(s.path,r,current.timestamp(),live['trading_date'] if live else None,
                                not (repair or minute),resource_snapshot=decision)
            elif not calendar.history_window(current,c)[0] or repair and current<=aware(repair['end']):
                raise RuntimeError('repair_session_or_calendar_changed')
        self.current_repair=repair;self.current_minute=minute;self.current_product=product
        # The SDK Owner checks actual remaining bytes again. Only the new estimate is reserved in SQLite.
        extra=(repair,reserved+held,minute) if dynamic else (repair,) if repair else ()
        if night and dynamic:extra+=(calendar,)
        elif product!='TMF':extra+=(None,HISTORY_CONTRACTS[product])
        f=self.owner.submit(candidate.get('method','ticks'),day,self.permit,check_dispatch,*extra);self.pending=(r,day,f,now.timestamp(),usage,False);self.pause_reason=None;self.next_schedule_check=0

def run(cfg,authorization):
    cfg=validate_config(cfg);permit=authority(cfg,authorization);calendar=calendar_from_config(cfg)
    # Dedicated Collector lock; never shares Trading Engine's Singleton or writable state.
    fixed_lock=Path(__file__).resolve().parents[4]/'.cache/independent-market-collector.lock'
    with Singleton(fixed_lock):
        state=State(Path(cfg['metadata_root'])/'jobs.sqlite3');state.recover()
        # Keep optional metadata contention shorter than either Live evidence budget.
        state.db.execute('PRAGMA busy_timeout=250')
        recovery_decisions=[]
        if is_long(cfg):
            from .session_recovery import apply_dead_owner_decisions
            recovery_decisions=apply_dead_owner_decisions(state,cfg,permit,singleton_held=True)
        state.lease(cfg['run_id'],allow_invalidation=is_long(cfg))
        owner=None;pool=None;service=None;capture=None;normal=False;boot=uuid.uuid4().hex;archive_work=None;archive_maintenance=None;calendar_manager=None;stage_name='initialization';resource_peak={};supervision=None;supervision_final=None;stop_result=StopResult();gaps=None
        context={'source_version':VERSION,'source_sha256':permit.get('source_sha256'),'run_id':cfg['run_id'],'boot_id':boot};dashboard=None
        context['dead_owner_decisions']=[v.get('DecisionId') for v in recovery_decisions]
        monitor={'last_revision':-1,'last_health':0,'stop_requested':False,'reason':None,'snapshot':None}
        meta=Path(cfg['metadata_root'])
        observation_errors={};first_observation_errors={}
        health_view=ObservationPublisher(meta/'health.json')
        def note_observation(stage,error):
            kind=type(error).__name__
            if observation_errors.get(stage)==kind:
                return
            observation_errors[stage]=kind
            first_observation_errors.setdefault(stage,{'type':kind,'at':stamp(),'run_id':cfg['run_id'],'boot_id':boot})
            try:
                state.evidence('optional_observation_unavailable',{'stage':stage,'error_type':kind,'boot_id':boot})
            except Exception:
                first_observation_errors[stage]['metadata_evidence_unavailable']=True
        def observe(stage,operation,default=None):
            try:
                value=operation()
                observation_errors.pop(stage,None)
                return value
            except Exception as error:
                note_observation(stage,error)
                return default
        def publish_health(value):
            if dashboard:value['dashboard']=observe('dashboard_info',dashboard.info,{'state':'UNAVAILABLE'})
            value['observation_errors']={**observation_errors,**(
                {'health_publication':health_view.error} if health_view.error else {})}
            value['health_publication_failures']=health_view.failures
            value['health_publication_first_error']=health_view.first_error
            value['first_observation_errors']=dict(first_observation_errors)
            if owner and getattr(owner,'diagnostic_write_failure',None):
                value['diagnostic_write_failure']=owner.diagnostic_write_failure
            recovery_path=meta/'collector_recovery'/'watchdog_status.json'
            value['recovery_watchdog']=observe('recovery_projection',lambda:load(recovery_path,8192) if recovery_path.is_file() else None)
            value['background_work_paused']=bool((value.get('resource_supervision') or {}).get('C_watermark_policy')
                                                  and not (value.get('resource_supervision') or {}).get('background_IO_safe'))
            observe('health_publication_queue',lambda:health_view.offer(canonical(value)))
            if dashboard:
                observe('dashboard_offer',lambda:dashboard.offer(value,owner.secrets if owner else ()))
        def read_command():
            return observe('control_read',lambda:load(meta/'control.json',65536) if (meta/'control.json').exists() else {},{})
        def drain_dashboard_diagnostics():
            if dashboard:
                for diagnostic in observe('dashboard_diagnostics',dashboard.take_diagnostics,[]):
                    observe('dashboard_evidence',lambda:state.evidence('dashboard_failure',diagnostic))
        def pump(phase):
            command=read_command()
            if command.get('boot_id')==boot and command.get('action')=='stop':
                monitor['stop_requested']=True
                monitor['reason']=monitor['reason'] or ('scheduled_shutdown' if command.get('scheduled_shutdown') is True else 'operator_stop')
            if phase.startswith('STOP') or monitor['stop_requested']:supervision.begin_stop()
            stats=capture.status() if capture is not None else None
            if stats and not phase.startswith('STOP') and not monitor['stop_requested']:
                supervision.note_writer(capture.db_path,stats,running=phase=='RUNNING',capture=capture)
            snap=supervision.snapshot();monitor['snapshot']=snap
            if snap['stop_required']:monitor['stop_requested']=True;monitor['reason']=monitor['reason'] or snap['reason']
            if phase=='RUNNING' and stats:
                reason=runtime_reason(stats)
                if reason:monitor['stop_requested']=True;monitor['reason']=monitor['reason'] or reason
            if snap['revision']!=monitor['last_revision']:
                observe('resource_observation_evidence',lambda:state.evidence('resource_supervision_check',{**context,'phase':phase,'resource_supervision':snap,
                    'capture':stats,'session_state':owner.connection if owner else 'OFFLINE','stop_reason':monitor['reason']}))
                monitor['last_revision']=snap['revision']
            if phase!='RUNNING' and time.monotonic()-monitor['last_health']>=cfg['health_update_interval']:
                publish_health({'observed_at':stamp(),'boot_id':boot,'run_id':cfg['run_id'],'pid':os.getpid(),
                    'mode':'independent_research_collector','state':'STOP_BLOCKED' if phase=='STOP_BLOCKED' else 'STOPPING' if phase.startswith('STOP') else 'STARTING','phase':phase,
                    'config_sha256':digest(cfg),'resource_supervision':snap,'capture':stats,
                    'usage':owner.usage if owner else None,'session_state':owner.connection if owner else 'OFFLINE','stop_reason':monitor['reason']})
                monitor['last_health']=time.monotonic()
            drain_dashboard_diagnostics()
            return snap
        previous_sdk_home=os.environ.get('SJ_HOME_PATH')
        try:
            if cfg.get('calendar_manager_enabled'):
                from .calendar_manager import CalendarManager
                calendar_manager=observe('calendar_start',lambda:CalendarManager(cfg,calendar))
                if calendar_manager:
                    calendar=calendar_manager.calendar
                else:
                    now=datetime.now(timezone.utc)
                    calendar.uncertain_after=min(getattr(calendar,'uncertain_after',now),now)
            if cfg.get('archive_format')=='sqlite_zstd':
                from .archive_maintenance import ArchiveMaintenance
                archive_maintenance=observe('archive_start',lambda:ArchiveMaintenance(cfg,state,boot))
            dashboard=observe('dashboard_start',lambda:Dashboard(cfg,permit,calendar,boot).start())
            stage_name='resource_preflight'
            supervision=ResourceSupervisor(cfg,remaining_seconds=remaining_seconds(permit,datetime.now(timezone.utc))).start()
            supervision.await_initial(pump)
            if monitor['stop_requested']:raise RuntimeError('startup_stop_requested')
            sdk_home=Path(cfg['metadata_root'])/'sdk-home'/cfg['run_id'];sdk_home.mkdir(parents=True,exist_ok=False)
            os.environ['SJ_HOME_PATH']=str(sdk_home.resolve()) # This process only; no shared Engine SDK runtime cache.
            if cfg.get('existing_inventory_path'):
                if file_sha(cfg['existing_inventory_path'])!=permit.get('inventory_sha256'):raise RuntimeError('existing_inventory_source_changed')
                inventory=load(cfg['existing_inventory_path'])
                if inventory.get('CalendarSHA256')!=file_sha(cfg['official_calendar_path']):raise RuntimeError('legacy_calendar_binding_changed')
                for j in inventory_jobs(inventory):
                    if j['day'] in calendar.dates:state.imported(j['day'],json.loads(j['manifest']))
            def restore_history_storage():
                Path(cfg['historical_storage_root']).mkdir(parents=True,exist_ok=True)
                results=recover_publications(state,cfg['historical_storage_root'])
                return all(item['recovered'] for item in results)
            history_storage_ready=False if supervision.options['reserve_watermarks'] else observe('history_storage_recovery',restore_history_storage,False)
            stage_name='capture_construction';capture=make_capture(cfg,cfg['run_id'],permit,calendar if calendar_manager else None)
            def resources_ready():
                active=owner.capture if owner is not None else capture
                supervision.note_writer(active.db_path,active.status(),capture=active)
                ready=supervision.qualified()
                if not ready and supervision._capacity_pending():
                    raise CapacityRecheckPending('resource_supervision_unqualified')
                return ready and not monitor['stop_requested']
            # Recheck the same sealed authority immediately before construction on the owner.
            owner=Owner(capture,lambda:(authority(cfg,authorization),real_factory(permit))[1],lambda:credentials(cfg,permit),None,cfg['live_contracts'],context=context,
                        resource_gate=resources_ready,kinds=cfg['live_channels'])
            owner_record={'boot_id':boot,'run_id':cfg['run_id'],'pid':os.getpid(),'config_sha256':digest(cfg),'started_at':stamp(),'state':'STARTING_NOT_SESSION_PROOF','source_sha256':permit['source_sha256']}
            state.register_owner(owner_record);atomic(Path(cfg['metadata_root'])/'owner.json',owner_record)
            pool=history_pool()
            service=Service(cfg,permit,state,owner,pool,calendar,cfg['run_id'])
            service.history_storage_ready=history_storage_ready
            # Only this operation constructs/login; no background or replacement attempt.
            stage_name='SDK_open';wait_owner_operation(owner.submit('open'),45,pump,'SDK_OPEN');state.lease_state(cfg['run_id'],'RUNNING')
            from .gap_worker import GapObserver
            if cfg.get('capture_gap_policy')=='off_market_range_v1':
                gaps=observe('capture_gap_setup',lambda:GapObserver(cfg,state))
            service.gap_observer=gaps
            meta=Path(cfg['metadata_root']);last_usage=0;last_catalog=0;last_health=0;last_history_recovery=time.monotonic();last_calendar=0;last_background_init=time.monotonic();last_policy=0;last_archive_paths=0;policy_event_recorded=False;policy_state=public_status(cfg,permit);stop_requested=False;stop_blocked=False;last_revision=None;expiry_consumed=False;capacity_consumed=False;capture_fault_consumed=False;generation=0;retention_state={'state':'NOT_APPROVED','eligible':False}
            history_baseline=None
            if cfg.get('dependency_path'):sys.path.insert(0,cfg['dependency_path'])
            psutil=observe('process_metrics_import',lambda:__import__('psutil'))
            process=observe('process_metrics_open',psutil.Process) if psutil else None
            usage_future=None
            refresh_future=None
            last_valid_policy=time.monotonic()
            while True:
                now=datetime.now(timezone.utc)
                resource_snapshot=pump('STOP_BLOCKED' if stop_blocked else 'STOPPING' if stop_requested else 'RUNNING')
                if monitor['stop_requested']:
                    stop_requested=True;service.paused=True;service.pause_reason='safe_stop:'+str(monitor['reason'])
                flush_failures(owner,state,cfg['metadata_root'])
                v=read_command()
                if v.get('boot_id')==boot and v.get('revision')!=last_revision:
                    last_revision=v.get('revision')
                    if v.get('action')=='stop':stop_requested=True;stop_blocked=False
                    elif v.get('action') in ('history-pause','history-resume'):service.paused=bool(v.get('history_paused',False))
                    if service.paused:service.pause_reason='operator_pause'
                if not valid_runtime(permit,now) and not expiry_consumed:
                    stop_requested=True;expiry_consumed=True;monitor['reason']=monitor['reason'] or 'operation_expired'
                if time.monotonic()-last_policy>=5:
                    policy_state=public_status(cfg,permit);last_policy=time.monotonic()
                    if policy_state['state']=='APPROVED':last_valid_policy=last_policy
                policy_transient=policy_state.get('observation_IO_error') is True and 0<=time.monotonic()-last_valid_policy<15
                if is_long(cfg) and policy_state['state']!='APPROVED' and not policy_transient:
                    if not policy_event_recorded:
                        event={**policy_state,'at':stamp(),'current_run':cfg['run_id']}
                        observe('policy_event',lambda:state.db.execute('INSERT INTO policy_events VALUES(?,?,?)',(digest(event),str(policy_state.get('PolicyId')),canonical(event).decode())))
                        observe('policy_event_evidence',lambda:state.evidence('operation_policy_revoked_or_changed',event));policy_event_recorded=True
                    monitor['stop_requested']=True;monitor['reason']=policy_state.get('reason','long_term_policy_unavailable');stop_requested=True;service.paused=True
                if stop_requested and archive_maintenance:
                    observe('archive_stop_signal',archive_maintenance.stop)
                if stop_requested and stop_result.ready(stop_blocked) and service.pending is None and service.processing is None:
                    try:
                        receipt=stop_result.collect(owner,15,pump,'STOPPING');atomic(meta/('shutdown_'+boot+'.json'),{**receipt,'resource_supervision':supervision.snapshot(),'writer_final':writer_snapshot(capture.ingress,recent=True)});normal=True;state.lease_state(cfg['run_id'],closed_lease(receipt));break
                    except BaseException as error:
                        owner.record_failure(error,'shutdown_host_wait');flush_failures(owner,state,cfg['metadata_root'])
                        state.lease_state(cfg['run_id'],'STOP_BLOCKED');atomic(meta/'stop-blocked.json',{'boot_id':boot,'reason':type(error).__name__,'no_replacement_login':True,'no_force_kill':True,'explicit_stop_required_to_retry':True});stop_blocked=True
                stats=capture.status()
                # An unreadable status says nothing about the Writer or the disk. pump() reads it again and
                # stops with a recorded reason, which the watchdog can judge. Here it would stop without one.
                if stats.get('FIFOReadError'):continue
                healthy=live_healthy(stats,owner)
                if time.monotonic()-last_archive_paths>=5:
                    last_archive_paths=time.monotonic()
                    paths=observe('archive_inventory_paths',lambda:state.db.execute("SELECT db_path,status FROM archives WHERE status IN ('PENDING','PROCESSING','FAILED','VALIDATED') LIMIT 4097").fetchall())
                    supervision.options['archive_path_list_complete']=paths is not None and len(paths)<=4096
                    supervision.options['pending_source_paths']=frozenset(os.path.normcase(os.path.abspath(capture_path(r['db_path']))) for r in (paths or [])[:4096] if r['status']!='VALIDATED')
                    supervision.options['verified_C_paths']=frozenset(os.path.normcase(os.path.abspath(capture_path(r['db_path']))) for r in (paths or [])[:4096] if r['status']=='VALIDATED')
                    supervision.options['active_db_path']=os.path.normcase(os.path.abspath(capture.db_path))
                history_healthy=healthy and stats.get('QueueDepth',0)==0 and stats.get('WriterInFlight',0)==0
                if not stop_requested and time.monotonic()-last_background_init>=60:
                    last_background_init=time.monotonic()
                    if cfg.get('archive_format')=='sqlite_zstd' and archive_maintenance is None:
                        archive_maintenance=observe('archive_start',lambda:ArchiveMaintenance(cfg,state,boot))
                    if cfg.get('calendar_manager_enabled') and calendar_manager is None and history_healthy and not service.pending and not service.processing:
                        recovered=observe('calendar_start',lambda:CalendarManager(cfg,calendar_from_config(cfg)))
                        if recovered:
                            from .calendar_manager import bound_capture_calendar
                            previous=getattr(calendar,'sha256',None)
                            replacement=bound_capture_calendar(recovered.calendar)
                            capture.calendar=replacement
                            calendar_manager=recovered;calendar=recovered.calendar;service.calendar=calendar
                            if previous!=getattr(calendar,'sha256',None):
                                capture.capture('CalendarChange',None,{'old_sha256':previous,
                                    'calendar_sha256':calendar.sha256,'version':calendar.version,
                                    'historical_request_inflight':False})
                            service.next_schedule_check=0
                            if dashboard:dashboard.calendar=calendar;dashboard.metadata_version=None
                if calendar_manager and time.monotonic()-last_calendar>=5:
                    last_calendar=time.monotonic()
                    try:
                        calendar=calendar_manager.poll(state,service,capture=capture,dashboard=dashboard,now=now,live_safe=history_healthy and not stop_requested,snapshot=service.gap_observer.snapshot if service.gap_observer else None)
                        observation_errors.pop('calendar_switch',None)
                    except Exception as error:
                        note_observation('calendar_switch',error)
                        calendar.uncertain_after=min(getattr(calendar,'uncertain_after',now),now)
                        service.pause_reason='calendar_update_review_required'
                if not healthy:service.pause_reason='live_capture_unhealthy'
                if owner.disconnect_expired() or not owner.thread.is_alive():
                    stop_requested=True
                    monitor['reason']=monitor['reason'] or ('SDK_reconnect_deadline' if owner.disconnect_expired() else 'SDK_owner_thread_exited')
                if owner.error in ('SDK_subscription_or_payload_integrity_rejected','capture_rejected'):
                    stop_requested=True;monitor['reason']=monitor['reason'] or owner.error
                if not capture_fault_consumed and (not stats.get('WriterAlive') or stats.get('DroppedEvents') or stats.get('CaptureErrors')):
                    stop_requested=True;capture_fault_consumed=True
                if usage_future is not None and usage_future.done():
                    try:usage_future.result()
                    except Exception as error:
                        owner.record_failure(error,'periodic_usage')
                        owner.usage_failed=True;service.pause_reason='usage_unavailable'
                        if own_session_failure(error):stop_requested=True;monitor['reason']=monitor['reason'] or 'own_SDK_session_failure'
                    usage_future=None
                if refresh_future is not None and refresh_future.done():
                    # A completed SDK subscription/refresh failure can compromise
                    # Capture. Merely waiting for the owner is not that failure.
                    refresh_future.result()
                    refresh_future=None
                tick=time.monotonic()
                if not stop_requested and refresh_future is None and usage_future is None:
                    if tick-last_usage>USAGE_INTERVAL_SECONDS and owner.connection=='CONNECTED':
                        usage_future=owner.submit('usage');last_usage=tick
                    elif tick-last_catalog>1:
                        refresh_future=owner.submit('refresh');last_catalog=tick
                free=(resource_snapshot.get('latest') or {}).get('D_free_bytes') or 0
                if resource_snapshot.get('safety_retry_inflight'):free=0
                split=bool(resource_snapshot.get('C_watermark_policy'))
                marker=meta/'collector_recovery/maintenance.json'
                maintenance_pending,probe_error=maintenance_probe(marker)
                if probe_error:note_observation('maintenance_probe',probe_error)
                else:observation_errors.pop('maintenance_probe',None)
                archive_busy=archive_work is not None or bool(archive_maintenance and archive_maintenance.work)
                history_space=resource_snapshot['history_IO_safe'] if split else free>=cfg['historical_minimum_free_bytes']
                history_free=free if history_space and not policy_transient and not maintenance_pending and not archive_busy else 0
                if not service.history_storage_ready and history_free>=cfg['historical_minimum_free_bytes'] and not stop_requested and tick-last_history_recovery>=60:
                    last_history_recovery=tick
                    service.history_storage_ready=observe('history_storage_recovery',restore_history_storage,False)
                if stop_requested:service.paused=True
                if gaps and not stop_requested:
                    from .gap_coverage import session_scope
                    scope=tuple((s['trading_date'],s['kind'],s['start']) for s in session_scope(calendar,now))
                    key=(str(capture.db_path),calendar.version,scope,owner.capture_boundary_revision,
                         tuple(sorted(owner.subscriptions)),(service.last_result or {}).get('request_id'))
                    def gap_poll():
                        sample=resource_snapshot.get('latest') or {}
                        gaps.poll(calendar,now,str(capture.db_path),capture.contracts,key,
                                  live=history_healthy and supervision.qualified() and not policy_transient and not maintenance_pending
                                  and not archive_busy and not service.pending and not service.processing and service.history_storage_ready
                                  and (resource_snapshot['coverage_IO_safe'] if split else sample.get('background_IO_safe') is True)
                                  and not resource_snapshot.get('safety_retry_inflight'))
                    try:gap_poll()
                    except Exception as error:
                        gaps.error=type(error).__name__;gaps.ready=False
                        note_observation('capture_gap_reader',error)
                service.scheduler_context={'writer_safe':bool(stats.get('WriterAlive') and stats.get('CapacitySafe') and not stats.get('DroppedEvents') and not stats.get('CaptureErrors') and not owner.error),
                                           'resource_safe':supervision.qualified() and not stop_requested and not policy_transient and not maintenance_pending
                                           and not resource_snapshot.get('safety_retry_inflight')
                                           and (not split or history_space) and not archive_busy and not (gaps and gaps.work),
                                           'disk_free_bytes':(resource_snapshot.get('latest') or {}).get('D_free_bytes') or 0,
                                           'resource_capacity_action':resource_snapshot.get('capacity_action')}
                def history_resources_current(fresh=None, writer=None):
                    # Reuse the loop observation for scheduling only. Recheck at both dispatch gates.
                    blocked,problem=(maintenance_pending,probe_error) if fresh is not None else maintenance_probe(marker)
                    capacity=fresh if fresh is not None else supervision.snapshot()
                    sample=dispatch_resources(
                        writer if writer is not None else capture.ingress.history_evidence(),
                        capacity, history_baseline,
                        live=live_healthy(capture.status(),owner),
                        maintenance=blocked,
                        archive=archive_work is not None or bool(archive_maintenance and archive_maintenance.work),
                        coverage=bool(gaps and gaps.work), stopping=stop_requested, policy_transition=policy_transient)
                    if problem:sample['maintenance_probe_error']=type(problem).__name__
                    return {**sample,'sampled_at':stamp(),'capture_run':capture.ingress.run_id,
                            'capacity_snapshot_age_ms':(time.monotonic()-capacity['checked_monotonic'])*1000}
                dispatch_safe=history_healthy
                if split and cfg.get('history_accounting')==DYNAMIC:
                    writer=capture.ingress.history_evidence()
                    decision=history_resources_current(resource_snapshot,writer)
                    # An optional reader admitted on an empty FIFO must yield if the
                    # Writer subsequently falls behind. Keep mutual exclusion until exit.
                    if gaps and gaps.work and not gaps.writer_hold:
                        gaps.writer_hold=next((r for r in decision['reasons'] if r in (
                            'history_writer_backlog','history_writer_oldest_pending','writer_unhealthy')),None)
                    service.scheduler_context['dispatch_resources']=decision
                    service.scheduler_context['owner_busy']=usage_future is not None or refresh_future is not None
                    dispatch_safe=not decision['reasons']
                    if history_baseline is None or writer['observed_monotonic_ns']-history_baseline['observed_monotonic_ns']>=2_000_000_000:
                        history_baseline=writer
                try:service.history_step(now,history_free,dispatch_safe and usage_future is None and refresh_future is None and not archive_busy,
                                         recheck=history_resources_current if split and cfg.get('history_accounting')==DYNAMIC else None)
                except Exception as error:
                    owner.record_failure(error,'history_preflight')
                    if own_session_failure(error):
                        stop_requested=True;monitor['reason']=monitor['reason'] or 'own_SDK_session_failure'
                    service.paused=True;service.pause_reason='history_preflight_'+type(error).__name__
                    note_observation('history_preflight',error)
                # Rotate only outside all official sessions/buffers, and never during historical IO.
                window,_=observe('history_window',lambda:calendar.history_window(now,cfg),(False,'calendar_unavailable'))
                # A qualification call later in this same iteration may already
                # have opened a recheck. Do not rotate using the earlier view.
                if window and not stop_requested and resource_snapshot['revision']!=supervision.revision:
                    resource_snapshot=supervision.snapshot()
                    if resource_snapshot['stop_required']:
                        monitor['reason']=monitor['reason'] or resource_snapshot['reason']
                        stop_requested=True
                if not stop_requested and resource_snapshot['status']!='WRITER_RECHECK' and window and service.pending is None and service.processing is None and archive_work is None and cfg.get('live_rotate_after_bytes') and stats.get('DatabaseAndWalBytes',0)>=cfg['live_rotate_after_bytes']:
                    generation+=1;replacement=make_capture(cfg,cfg['run_id']+'_g'+str(generation),permit,calendar if calendar_manager else None)
                    rotated=owner.submit('rotate',replacement).result(20)
                    capture=replacement
                    history_baseline=None
                    observe('capture_rotation_registration',lambda:state.db.execute("INSERT INTO archives VALUES(?,?,?,'PENDING',NULL)",(rotated['closed_run'],rotated['db_path'],rotated['closure'])))
                    observe('capture_rotation_evidence',lambda:state.evidence('capture_rotation',rotated))
                if archive_work and archive_work[1].done():
                    row,work=archive_work
                    try:
                        result=work.result();state.db.execute("UPDATE archives SET status='VALIDATED',manifest=? WHERE run_id=?",(canonical(result).decode(),row['run_id']));state.evidence('live_archive_validated',{'run_id':row['run_id'],'format':result.get('Format'),'roundtrip':result.get('RoundTripVerification')})
                    except BaseException as error:state.db.execute("UPDATE archives SET status='FAILED',manifest=? WHERE run_id=?",(canonical({'reason':type(error).__name__}).decode(),row['run_id']));state.evidence('live_archive_failure',{'run_id':row['run_id'],'type':type(error).__name__,'C_source_retained':True})
                    archive_work=None
                if cfg.get('archive_format')!='sqlite_zstd' and cfg.get('archive_enabled') and not stop_requested and window and history_healthy and (not resource_snapshot.get('C_watermark_policy') or resource_snapshot['archive_IO_safe']) and free>=cfg['historical_minimum_free_bytes'] and not service.pending and not service.processing and archive_work is None and not maintenance_pending and not (gaps and gaps.work):
                    row=state.db.execute("SELECT * FROM archives WHERE status='PENDING' LIMIT 1").fetchone()
                    if row:
                        from .archive import closed_archive
                        state.db.execute("UPDATE archives SET status='PROCESSING' WHERE run_id=?",(row['run_id'],))
                        archive_work=(dict(row),service.submit_work(closed_archive,row['db_path'],row['closure'],cfg['live_storage_root'],cfg['archive_root']))
                        state.evidence('live_archive_started',{'run_id':row['run_id'],'format':cfg.get('archive_format','events_jsonl_gz')})
                if archive_maintenance:
                    try:archive_maintenance.poll(window=window,live_safe=history_healthy and not policy_transient and not service.pending and not service.processing and not maintenance_pending and not (gaps and gaps.work),
                                                 free_bytes=free,resource_snapshot=resource_snapshot,stopping=stop_requested,rest_seconds=lambda:rest_seconds(calendar,cfg,now))
                    except Exception as error:
                        archive_maintenance.next_check=time.monotonic()+60
                        archive_maintenance.status.update(state='PAUSED_TEMPORARILY',error=type(error).__name__)
                        note_observation('archive_dispatch',error)
                    else:
                        released=archive_maintenance.take_completed_release()
                        if released:supervision.note_release(released)
                if not stats.get('CapacitySafe') and not capacity_consumed:stop_requested=True;capacity_consumed=True
                if time.monotonic()-last_health>=cfg['health_update_interval']:
                    last_health=time.monotonic()
                    def process_metrics():
                        children=[]
                        for child in process.children(recursive=True):
                            try:children.append({'pid':child.pid,'rss_bytes':child.memory_info().rss,'CPU_seconds':sum(child.cpu_times()[:2])})
                            except (psutil.NoSuchProcess,psutil.AccessDenied):children.append({'pid':child.pid,'unavailable':True})
                        memory=process.memory_info().rss;cpu=sum(process.cpu_times()[:2])
                        resource_peak.update(ObservedRSSBytes=max(resource_peak.get('ObservedRSSBytes',0),memory+sum(v.get('rss_bytes',0) for v in children)),
                                             SamplingIntervalSeconds=cfg['health_update_interval'],ParentCPUSecondsLast=cpu)
                        return {'parent_rss_bytes':memory,'parent_CPU_seconds':cpu,'children':children,
                                'OS_io':dict(process.io_counters()._asdict()),'includes_device_physical_write':False,'observed_peak':dict(resource_peak)}
                    usage_metrics=observe('process_metrics',process_metrics,{'state':'UNAVAILABLE'}) if process else {'state':'UNAVAILABLE'}
                    def archive_status():
                        if archive_maintenance:return archive_maintenance.snapshot()
                        progress=meta/'archive_progress.json'
                        return {'inflight':bool(archive_work),'format':cfg.get('archive_format','events_jsonl_gz'),
                                'retention':retention_state,'progress':load(progress,65536) if progress.is_file() else None}
                    reading=owner.reading
                    publish_health({'observed_at':stamp(),'boot_id':boot,'run_id':cfg['run_id'],'pid':os.getpid(),'mode':'independent_research_collector','state':'STOP_BLOCKED' if stop_blocked else 'STOPPING' if stop_requested else 'RUNNING' if healthy else 'DEGRADED','SDK_owner':owner.thread.ident,'usage':reading.usage,'usage_at':reading.observed_at,
                        'session_state':owner.connection,'actual_contracts':dict(capture.contracts),'usage_diagnostics':owner.last_usage_observation,'usage_monitor':owner.monitor(reading=reading),
                        'recent_owner_events':list(owner.observations.copy()),'history_started_at':service.pending[3] if service.pending else None,
                        'history_accounting':cfg.get('history_accounting','collector_only_v1'),
                        'resource_supervision':resource_snapshot,'stop_reason':monitor['reason'],'operation_policy':policy_state,'session_recovery':{'decisions_this_start':len(recovery_decisions),'state':'INVALIDATED_DEAD_OWNER' if recovery_decisions else 'NORMAL_ADMISSION','unattended_relogin':False},
                        'calendar_manager':observe('calendar_projection',lambda:calendar_manager.snapshot(now),{'state':'UNAVAILABLE'}) if calendar_manager else {'state':'STATIC','version':calendar.version,'calendar_sha256':getattr(calendar,'sha256',None),'coverage_end':calendar.last.isoformat()},
                        'archive_status':observe('archive_projection',archive_status,{'state':'UNAVAILABLE'}),
                        'resources':usage_metrics,
                        'calendar_version':calendar.version,'current_official_session':observe('session_projection',lambda:calendar.public_session(now)),'calendar_covered':calendar.first<=now<=calendar.last,
                        'requested_subscriptions':[list(k) for k in owner.subscriptions],'received_channels':dict(owner.channels),'capture':stats,'DatabaseId':getattr(capture,'database_id',None),'queue_metrics':capture.ingress.metrics(),
                        'history_priority':'Recent TMF Capture Gaps First','historical_scheduler':service.scheduler_state,'history_paused':service.paused,'history_reason':service.pause_reason,'history_pending':service.pending[0:2] if service.pending else None,'history_processing':bool(service.processing),
                        'capture_coverage':{'ready':gaps.ready,'error':gaps.error,'inflight':bool(gaps.work)} if gaps else None,
                        'disk_free_bytes':free,'trade_mutations':0,'automatic_relogin':False,'config_sha256':digest(cfg)})
                time.sleep(.1)
        except BaseException as error:
            failure_context=owner.diagnostic_context() if owner else context
            record=failure(error,'host.'+stage_name,failure_context,owner.secrets if owner else ())
            persist(record,state,cfg['metadata_root']);flush_failures(owner,state,cfg['metadata_root'])
            observe('host_failure_evidence',lambda:state.evidence('host_failure',{'type':type(error).__name__,'session_boundary_unknown':owner is not None}))
            if owner is not None:
                try:
                    receipt=stop_result.collect(owner,15,pump,'STOPPING_AFTER_FAILURE');atomic(Path(cfg['metadata_root'])/('shutdown_'+boot+'.json'),{**receipt,'resource_supervision':supervision.snapshot(),'writer_final':writer_snapshot(capture.ingress,recent=True)});normal=True
                except BaseException as cleanup_error:
                    owner.record_failure(cleanup_error,'cleanup_after_host_failure');flush_failures(owner,state,cfg['metadata_root'])
                    state.lease_state(cfg['run_id'],'UNKNOWN');atomic(Path(cfg['metadata_root'])/'stop-blocked.json',{'boot_id':boot,'reason':'host_failure_stop_unknown','no_force_kill':True})
                    # Keep the SDK owner and Singleton alive. Only a matching explicit stop retries closing.
                    last_stop_revision=None
                    while True:
                        pump('STOP_BLOCKED')
                        v=read_command()
                        explicit=bool(v.get('boot_id')==boot and v.get('stop_requested') and v.get('revision')!=last_stop_revision)
                        if explicit or stop_result.ready(True):
                            if explicit:last_stop_revision=v.get('revision')
                            try:
                                receipt=stop_result.collect(owner,15,pump,'STOPPING_RETRY');atomic(Path(cfg['metadata_root'])/('shutdown_'+boot+'.json'),{**receipt,'resource_supervision':supervision.snapshot(),'writer_final':writer_snapshot(capture.ingress,recent=True)});normal=True;break
                            except BaseException as cleanup_error:owner.record_failure(cleanup_error,'explicit_stop_retry');flush_failures(owner,state,cfg['metadata_root'])
                        time.sleep(.5)
            elif owner is None:
                # Failure before creating the owner cannot have constructed or logged in a SDK.
                state.lease_state(cfg['run_id'],'CLOSED')
            raise RuntimeError('collector_run_stopped_or_blocked:'+type(error).__name__) from None
        finally:
            if archive_maintenance:
                archive_blocked=False
                def archive_close_progress(phase):
                    nonlocal archive_blocked
                    if phase=='STOP_BLOCKED' and not archive_blocked:
                        archive_blocked=True
                        observe('archive_wait_receipt',lambda:atomic(meta/'stop-blocked.json',{
                            'boot_id':boot,'reason':'archive_worker_exit_pending',
                            'SDK_session_closed':normal,'no_force_kill':True,'no_replacement_login':True}))
                    pump(phase)
                observe('archive_close',lambda:archive_maintenance.close(pump=archive_close_progress if supervision else None,note=note_observation))
            if dashboard:
                observe('dashboard_close',dashboard.close)
                drain_dashboard_diagnostics()
            flush_failures(owner,state,cfg['metadata_root'])
            if normal:
                state.lease_state(cfg['run_id'],closed_lease(receipt))
                if gaps:observe('capture_gap_close_checkpoint',lambda:gaps.closed(capture.ingress.run_id,boot,receipt))
                closure=capture.root/'collector_closure.json' if capture is not None else None
                if closure and closure.is_file() and receipt.get('capture',{}).get('complete'):
                    observe('closed_capture_archive_registration',lambda:state.db.execute("INSERT OR IGNORE INTO archives VALUES(?,?,?,'PENDING',NULL)",(capture.ingress.run_id,str(capture.db_path),str(closure))))
            if service:pool=service.pool # A replaced history worker is owned here too.
            if pool:pool.shutdown(wait=True,cancel_futures=False)
            if normal and closure and closure.is_file() and receipt.get('capture',{}).get('complete'):
                # A gap scan may still have been reading when the writer closed. No reader of ours is left now.
                merged=observe('closed_capture_wal',lambda:settle_closed_wal(capture.db_path,load(closure,262144)))
                if merged:observe('closed_capture_wal_evidence',lambda:state.evidence('closed_capture_wal_merged',merged))
            if supervision:
                supervision_final=supervision.close()
                observe('resource_close_evidence',lambda:state.evidence('resource_supervision_closed',{**context,'resource_supervision':supervision_final}))
            health_view.close()
            if normal:atomic(Path(cfg['metadata_root'])/'closed.json',{'boot_id':boot,'run_id':cfg['run_id'],'closed_at':stamp(),'closed_monotonic_ns':time.monotonic_ns(),'Session_logout_called':bool(receipt.get('logout_called')),'Session_closed':not receipt.get('session_lost'),'Session_lost':receipt.get('session_lost'),'SDK_constructed':owner is not None and owner.api is not None,'login_attempts':getattr(owner.api,'login_attempts',0) if owner is not None else 0,'Capture_complete':bool(receipt.get('capture',{}).get('complete')),'no_unknown_tail':bool(receipt.get('capture',{}).get('complete') and capture is not None and capture.ingress.drained()),'resources_peak_observed':resource_peak,'resource_supervision':supervision_final,'stop_reason':monitor['reason'],'raw_live_and_history_kept_separate':True,
                       'diagnostics':{'health_publication_failures':health_view.failures,'health_publication_first_error':health_view.first_error,
                                      'first_observation_errors':first_observation_errors}})
            state.close()
            if previous_sdk_home is None:os.environ.pop('SJ_HOME_PATH',None)
            else:os.environ['SJ_HOME_PATH']=previous_sdk_home
