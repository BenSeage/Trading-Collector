"""Bounded safety and inventory scans. Service alone acts on stop decisions."""
from pathlib import Path
from datetime import datetime,timezone
import errno,math,os,re,shutil,stat,threading,time,traceback
from .reliability import active_sqlite_bytes
from .writer_stages import writer_snapshot

# A slow disk can hold one commit for well over 15 seconds. Reception does not
# depend on it, so wait while the queue is less than half full.
MAX_STALL_SECONDS=60.0
RECHECK_PERIOD=.2
MAX_RECHECKS=int(MAX_STALL_SECONDS/RECHECK_PERIOD)
CATCH_UP_SECONDS=MAX_STALL_SECONDS # another slow commit may follow the first
MAX_PENDING_NS=61_000_000_000
# Only for a known, still committing batch;
# never carry the previous safe pair past the original pending-age ceiling.
CAPACITY_RECHECK_SECONDS=MAX_STALL_SECONDS
CAPACITY_MAX_AGE=MAX_PENDING_NS/1e9

GiB=1073741824
# Local workspace for one bounded 256 MiB decoded export, columnar conversion and staging.
# The scheduler's broker traffic allowance is unchanged.
HISTORY_STAGE_HEADROOM=2*GiB
INVENTORY_INTERVAL_SECONDS=300
INVENTORY_TIMEOUT_SECONDS=60
RESERVE_WATERMARKS='live_reserve_work_watermarks_v1'
MAX_TRACKED_C_FILES=16384
SCAN_FAILURES=frozenset(('resource_scan_timeout','resource_scan_failed','resource_supervisor_exception','resource_result_stale','resource_supervisor_thread_exited'))

def settings(cfg):
    interval=cfg.get('resource_check_interval_seconds',5)
    timeout=cfg.get('resource_scan_timeout_seconds',4)
    if type(interval) not in (int,float) or interval!=5:raise ValueError('resource_interval_must_be_five_seconds')
    if type(timeout) not in (int,float) or not math.isfinite(timeout) or not 0<timeout<interval:raise ValueError('bounded_resource_scan_timeout_required')
    budget=cfg.get('resource_budget_bytes',32*GiB);early=cfg.get('resource_early_stop_bytes',24*GiB)
    long=cfg.get('operation_mode')=='long_term';capacity=cfg.get('long_term_capacity',{})
    if long:
        if any(type(capacity.get(k)) is not int or capacity[k]<=0 for k in ('C_work_high_bytes','C_work_low_bytes','C_minimum_free_bytes','D_minimum_free_bytes')) or capacity['C_work_low_bytes']>=capacity['C_work_high_bytes']:raise ValueError('long_term_capacity_policy')
        if cfg['minimum_free_bytes']!=capacity['C_minimum_free_bytes'] or cfg['historical_minimum_free_bytes']!=capacity['D_minimum_free_bytes']:raise ValueError('capacity_reserves_must_match_config')
    elif type(budget) is not int or budget!=32*GiB or type(early) is not int or early!=24*GiB:raise ValueError('approved_32GiB_24GiB_resource_policy_required')
    extra=cfg.get('resource_extra_roots',[])
    if not isinstance(extra,list) or any(not isinstance(p,str) or not Path(p).is_absolute() for p in extra):raise ValueError('explicit_absolute_resource_roots_required')
    supplied=[cfg[k] for k in ('live_storage_root','metadata_root','historical_storage_root','archive_root')]+extra
    roots=[];removed=[]
    for value in sorted({os.path.normcase(os.path.abspath(p)) for p in supplied},key=lambda p:(len(Path(p).parts),p)):
        p=Path(value)
        if p==Path(p.anchor):raise ValueError('whole_volume_capacity_scan_forbidden')
        if any(p.is_relative_to(Path(q)) for q in roots):removed.append(value)
        else:roots.append(value)
    volumes={'C':Path(cfg['metadata_root']).anchor,'D':Path(cfg['historical_storage_root']).anchor}
    roles={os.path.normcase(os.path.abspath(cfg[k])):role for k,role in [('live_storage_root','C_work'),('metadata_root','C_work'),('historical_storage_root','D_history'),('archive_root','D_archive')]}
    for p in extra:
        normalized=os.path.normcase(os.path.abspath(p));label=Path(normalized).name.lower()
        roles.setdefault(normalized,'C_work' if Path(normalized).anchor.lower()==volumes['C'].lower() else 'D_history' if 'histor' in label else 'D_archive' if 'archive' in label else 'D_retained')
    reserve=cfg.get('live_resource_policy')==RESERVE_WATERMARKS
    if reserve and not long:raise ValueError('reserve_watermarks_require_long_term')
    return {'interval':float(interval),'timeout':float(timeout),'roots':roots,'overlapping_roots_removed':removed,'root_roles':roles,'mode':'long_term' if long else 'finite','capacity_policy':capacity,
            'reserve_watermarks':reserve,'active_database_limit':cfg.get('live_max_database_bytes'),
            'volume_paths':volumes,'budget_bytes':None if long else budget,'early_stop_bytes':capacity['C_work_high_bytes'] if long else early,
            'minimum_C_free_bytes':cfg['minimum_free_bytes'],'minimum_D_free_bytes':cfg['historical_minimum_free_bytes']}

def live_options(options):
    """The current C work set and volume free space are safety inputs, not D inventory size."""
    if options['mode'] != 'long_term':
        return options
    if options['reserve_watermarks']:
        return {**options,'roots':[],'coverage':'C_volume_only','volume_paths':{'C':options['volume_paths']['C']}}
    return {**options, 'roots': [root for root in options['roots']
                                if options['root_roles'][root] == 'C_work'],
            'coverage': 'C_work_and_C_free', 'volume_paths': {'C': options['volume_paths']['C']}}


def scan_capacity(options,deadline,clock=time.monotonic,cancel=None):
    def check():
        if cancel and cancel.is_set():raise InterruptedError('scan_cancelled_on_close')
        if clock()>=deadline:raise TimeoutError('capacity_scan_deadline')
    def reparse(info):return stat.S_ISLNK(info.st_mode) or bool(getattr(info,'st_file_attributes',0)&0x400)
    def ident(path,info):return (info.st_dev,info.st_ino) if info.st_ino else ('path',os.path.normcase(os.path.abspath(path)))
    started=clock()
    # At most one bounded retry for a file disappearing during atomic rename/rotation.
    for attempt in (1,2):
        try:
            seen_files=set();seen_dirs=set();rows=[];skipped=0;pending_bytes=0;verified_C_bytes=0;active_bytes=0;c_files={}
            pending_paths=options.get('pending_source_paths',frozenset());verified_paths=options.get('verified_C_paths',frozenset());active_path=options.get('active_db_path')
            categories={k:0 for k in ('sqlite','wal','shm','history_raw','history_parquet','temporary','other')}
            for root in options['roots']:
                check();folder=Path(root);total=0;files=0
                try:root_stat=folder.lstat()
                except FileNotFoundError:rows.append({'root':root,'exists':False,'bytes':0,'files':0,'role':options.get('root_roles',{}).get(root,'UNKNOWN')});continue
                if reparse(root_stat):raise ValueError('capacity_root_is_reparse_point')
                if not stat.S_ISDIR(root_stat.st_mode):raise ValueError('capacity_root_not_directory')
                stack=[folder]
                while stack:
                    check();directory=stack.pop();info=directory.lstat();key=ident(directory,info)
                    if reparse(info):skipped+=1;continue
                    if key in seen_dirs:continue
                    seen_dirs.add(key)
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            check();info=entry.stat(follow_symlinks=False)
                            if reparse(info):skipped+=1;continue
                            if stat.S_ISDIR(info.st_mode):stack.append(Path(entry.path));continue
                            if not stat.S_ISREG(info.st_mode):continue
                            # Windows DirEntry.stat on Python 3.11 may omit inode/device values.
                            if not info.st_ino:
                                check();info=os.stat(entry.path,follow_symlinks=False)
                                if reparse(info):skipped+=1;continue
                                if not stat.S_ISREG(info.st_mode):raise OSError('capacity_entry_changed_type')
                                if not info.st_ino:raise OSError('capacity_file_identity_unavailable')
                            key=ident(entry.path,info)
                            if key in seen_files:continue
                            seen_files.add(key);total+=info.st_size;files+=1
                            name=Path(entry.path).name.lower()
                            category='wal' if name.endswith('-wal') else 'shm' if name.endswith('-shm') else 'sqlite' if name.endswith(('.sqlite3','.sqlite','.db')) else 'history_raw' if name=='raw.json.zst' else 'history_parquet' if name.endswith('.parquet') else 'temporary' if name.endswith(('.part','.tmp')) else 'other'
                            categories[category]+=info.st_size
                            normalized=os.path.normcase(os.path.abspath(entry.path));base=normalized[:-4] if normalized.endswith(('-wal','-shm')) else normalized
                            if options.get('record_work_files') and options['root_roles'][root]=='C_work':
                                if len(c_files)>=MAX_TRACKED_C_FILES:raise ValueError('C_work_inventory_index_limit')
                                c_files[normalized]=(info.st_size,info.st_mtime_ns,info.st_dev,info.st_ino)
                            if base in pending_paths:pending_bytes+=info.st_size
                            if base in verified_paths:verified_C_bytes+=info.st_size
                            if base==active_path:active_bytes+=info.st_size
                rows.append({'root':root,'exists':True,'bytes':total,'files':files,'role':options.get('root_roles',{}).get(root,'UNKNOWN')})
            free={};volumes={}
            for role,path in options['volume_paths'].items():
                check();usage=shutil.disk_usage(path);free[role]=usage.free;volumes[role]={'total_bytes':usage.total,'used_bytes':usage.used,'free_bytes':usage.free}
                if type(free[role]) is not int or free[role]<0:raise ValueError('invalid_volume_free_bytes')
            check()
            return {'at':datetime.now(timezone.utc).isoformat(),'C_free_bytes':free['C'],'D_free_bytes':free.get('D'),
                    'volume_paths':options['volume_paths'],'volumes':volumes,'categories':categories,'roots':rows,'total_bytes':sum(r['bytes'] for r in rows),
                    'stat_duration_ms':(clock()-started)*1000,'scan_attempts':attempt,'skipped_reparse_entries':skipped,
                    'overlapping_roots_removed':options['overlapping_roots_removed'],'hard_links_counted_once':True,
                    'C_work_bytes':sum(r['bytes'] for r in rows if r['role']=='C_work'),
                    'D_archive_bytes':sum(r['bytes'] for r in rows if r['role']=='D_archive'),
                    'D_history_bytes':sum(r['bytes'] for r in rows if r['role']=='D_history'),
                    'D_retained_bytes':sum(r['bytes'] for r in rows if r['role'].startswith('D_')),
                    'background_IO_safe':'D' in free and free['D']>=options['minimum_D_free_bytes'],
                    'C_active_SQLite_bytes':active_bytes,'C_pending_archive_bytes':pending_bytes if options.get('archive_path_list_complete',True) else None,
                    'C_verified_retained_bytes':verified_C_bytes if options.get('archive_path_list_complete',True) else None,
                    'coverage':options.get('coverage','all_configured_roots'),
                    'file_size_semantics':'apparent lengths, including WAL/SHM/parts; not physical allocation',
                    **({'_C_work_files':c_files} if options.get('record_work_files') else {})}
        except FileNotFoundError:
            if attempt==2:raise

def capacity_reason(snapshot,options):
    if options.get('mode')=='long_term':
        capacity=options['capacity_policy']
        if snapshot['C_free_bytes']<capacity['C_minimum_free_bytes']:return 'C_disk_reserve'
        if options['reserve_watermarks']:return None
        if snapshot['C_work_bytes']>=capacity['C_work_high_bytes']:return 'C_work_high_watermark_no_safe_release_completed'
        return None # D low space pauses history/archive. Healthy C Live is independent.
    if snapshot['total_bytes']>=options['early_stop_bytes']:return 'cumulative_capacity_24GiB'
    if snapshot['C_free_bytes']<options['minimum_C_free_bytes']:return 'C_disk_reserve'
    if snapshot['D_free_bytes']<options['minimum_D_free_bytes']:return 'D_disk_reserve'
    return None

def runtime_reason(stats):
    if not stats.get('WriterAlive') or stats.get('WriterThreadAlive') is False:return 'capture_writer_unhealthy'
    if not stats.get('CapacitySafe'):return 'capture_capacity_unsafe'
    if any(stats.get(k,0) for k in ('DroppedEvents','CaptureErrors','QueueOverflow','DiagnosticDroppedEvents')):return 'capture_queue_or_writer_error'
    return None # review hold, ordinary queue backlog, and reconnect are not new stop thresholds

class ResourceSupervisor:
    _active=None
    _registry_lock=threading.Lock()
    def __init__(self,cfg,*,remaining_seconds=None,scanner=scan_capacity,clock=time.monotonic,interval=None,timeout=None):
        self.options=settings(cfg);self.clock=clock;self.scanner=scanner
        self.inventory_thread=None;self.inventory_latest=None;self.inventory_completed=None
        self.inventory_error=None;self.inventory_started=None
        self.data_free=None;self.data_sample_at=None;self.data_error=None
        self.safety_retry_count=0;self.last_recovered_scan_error=None;self.safety_retrying=False
        self.interval=self.options['interval'] if interval is None else interval
        self.timeout=self.options['timeout'] if timeout is None else timeout
        if not 0<self.timeout<self.interval:raise ValueError('resource_timeout_interval')
        self.deadline=None if remaining_seconds is None else clock()+max(0,remaining_seconds)
        self.lock=threading.RLock();self.done=threading.Event();self.closing=threading.Event();self.thread=None
        self.started=False;self.closed=False;self.inflight=None;self.latest=None;self.last_success=None;self.last_success_at=None;self.last_safe=None
        self.stop_reason=None;self.error=None;self.scan_failure_reason=None;self.revision=0;self.scans_started=0;self.scans_completed=0
        self.active_evidence=None;self.active_expected=False;self.transient_volume_error=None;self.quiescing=False
        self.active_probe=None;self.active_probe_error=None
        self.capacity_recheck=None
        self.observer_view=None
        self.live_probe_stage=None
        self.work_files=None;self.work_untracked_changes=None;self.work_dirty=False
        self.active_path=None;self.work_epoch=0;self.released_files=set();self.archival_priority=False
        self.mutable_footprint=None;self.mutable_checked_at=None
        metadata=Path(os.path.normcase(os.path.abspath(cfg['metadata_root'])))
        self.metadata=metadata
        self.mutable_files={str(metadata/name) for name in
            ('jobs.sqlite3','jobs.sqlite3-wal','jobs.sqlite3-shm','health.json','health.json.collector-view.part','archive_progress.json','control.json',
             'capture_coverage.json')}
        run=cfg.get('run_id')
        self.sdk_token_pool=Path(os.path.normcase(str(metadata/'sdk-home'/run/'token_pool'))) if self.options['reserve_watermarks'] and (
            isinstance(run,str) and re.fullmatch(r'[A-Za-z0-9_-]+',run)) else None
        self.sdk_token_path=None
        self.sdk_token_paths=set()
        self.run_id=run
        self.queue_limit=cfg.get('live_queue_capacity',20000)
        self.recheck=None
        self.writer_ack_ns=self.writer_oldest_ns=None
        self.health_anchor=None
        self.sustained_commit_health=None
        self.stop_at=None
        self.stop_writer=None
        self.writer_capture=self.writer_fifo=self.writer_run=None
        self.writer_committed=self.writer_accepted=self.writer_observed_ns=None
        self.writer_backlog_since=self.last_progress_check=None

    @staticmethod
    def related(path,db):
        return bool(db and path in (db,db+'-wal',db+'-shm'))

    def _reviewing(self):
        return self.recheck is not None and self.recheck['outcome']=='pending'

    def _capacity_pending(self):
        return self.capacity_recheck is not None and self.capacity_recheck['outcome']=='pending'

    def _observe_progress(self,stats,now,*,deadline=False):
        if type(stats) is not dict:return 'invalid_progress_snapshot'
        if stats.get('FIFOReadError'):return stats['FIFOReadError']
        if self.writer_fifo is not None:
            if getattr(self.writer_capture,'ingress',None) is not self.writer_fifo:return 'fifo_replaced'
            if getattr(self.writer_fifo,'run_id',None)!=self.writer_run or stats.get('CaptureRunId')!=self.writer_run:
                return 'capture_run_mismatch'
            for key in ('Accepted','CommittedEvents','QueueDepth','WriterInFlight','UncommittedEvents','FIFOObservedPerfNs'):
                if key not in stats:return 'missing_'+key
                if type(stats[key]) is not int or stats[key]<0:return 'invalid_'+key
            if stats['UncommittedEvents']:return 'uncommitted_events'
            if stats['Accepted']!=stats['CommittedEvents']+stats['QueueDepth']+stats['WriterInFlight']:
                return 'counter_conservation_failed'
            if self.writer_observed_ns is not None and stats['FIFOObservedPerfNs']<self.writer_observed_ns:
                # A regular pump can have sampled before a concurrent deadline read.
                return 'stale_deadline_snapshot' if deadline else None
            if self.writer_accepted is not None and stats['Accepted']<self.writer_accepted:
                return 'accepted_regressed'
            observed=stats['FIFOObservedPerfNs']
            ack=stats.get('LastCommitAckPerfNs')
            oldest=stats.get('OldestPendingPerfNs')
            if stats['CommittedEvents']:
                if type(ack) is not int or not 0<=ack<=observed:return 'invalid_commit_ack'
                if (self.writer_observed_ns is not None and stats['CommittedEvents']>self.writer_committed
                        and ack<self.writer_observed_ns):return 'ack_before_prior_observation'
                if self.writer_ack_ns is not None:
                    if ack<self.writer_ack_ns:return 'ack_regressed'
                    if (stats['CommittedEvents']>self.writer_committed)!=(ack>self.writer_ack_ns):
                        return 'ack_count_mismatch'
            elif ack is not None:return 'unexpected_commit_ack'
            if stats['QueueDepth']>=self.queue_limit:return 'queue_capacity_reached'
            if any(stats.get(k) for k in ('DroppedEvents','QueueOverflow','CaptureErrors','DiagnosticDroppedEvents')):
                return 'fifo_loss_or_writer_error'
            if stats['QueueDepth']+stats['WriterInFlight']:
                if type(oldest) is not int or not 0<=oldest<=observed:return 'invalid_oldest_pending'
            elif oldest is not None:return 'unexpected_pending_timestamp'
            if self.writer_committed is not None and stats['CommittedEvents']<self.writer_committed:return 'committed_regressed'
            if (self.writer_oldest_ns is not None and self.writer_committed==stats['CommittedEvents']
                    and oldest!=self.writer_oldest_ns):return 'pending_prefix_changed_without_commit'
            if oldest is not None and observed-oldest>=MAX_PENDING_NS:return 'oldest_pending_limit'
            self.writer_oldest_ns=oldest
            self.writer_accepted=stats['Accepted']
            self.writer_observed_ns=observed
            self.writer_ack_ns=ack
        committed=stats.get('CommittedEvents')
        if type(committed) is not int:return 'missing_committed_events'
        if self.writer_committed is not None and committed<self.writer_committed:return 'committed_regressed'
        pending=stats.get('QueueDepth',0)+stats.get('WriterInFlight',0)
        if deadline and committed==self.writer_committed and pending and not self._reviewing():
            return 'no_commit_progress'
        if not self._reviewing():
            if not pending:self.writer_backlog_since=None
            elif self.writer_backlog_since is None or committed!=self.writer_committed:
                # Do not refresh the clock merely by observing an old acknowledgement.
                age_ns=observed-max(oldest,ack or 0) if self.writer_fifo is not None else 0
                self.writer_backlog_since=now-age_ns/1e9
        self.writer_committed=committed
        return None

    def note_writer(self, db, stats, *, running=False, capture=None):
        if not self.options['reserve_watermarks']:return
        normalized=os.path.normcase(os.path.abspath(db))
        with self.lock:
            if self.stop_reason or self.quiescing:return
            fifo=getattr(capture,'ingress',None)
            if capture is not None and (fifo is None or os.path.normcase(os.path.abspath(capture.db_path))!=normalized):
                self.last_progress_check={'reason':'capture_binding_missing_or_mismatched','checked_at':self.clock()}
                self._latch('writer_commit_progress_unavailable')
                return
            if self.active_path!=normalized:
                if self._reviewing() or self._capacity_pending():
                    self._latch('writer_capture_changed_during_recheck')
                    return
                self.capacity_recheck=None
                self.writer_ack_ns=self.writer_oldest_ns=self.health_anchor=self.sustained_commit_health=None
                self.recheck=None
                if fifo is not None:
                    run=getattr(fifo,'run_id',None)
                    if (type(run) is not str or not run or os.path.normcase(run)!=os.path.basename(os.path.dirname(normalized))
                            or (self.run_id and not re.fullmatch(re.escape(self.run_id)+r'(?:_g[1-9]\d*)?',run))):
                        self.last_progress_check={'reason':'capture_path_or_run_mismatch','checked_at':self.clock()}
                        self._latch('writer_commit_progress_unavailable')
                        return
                self.work_dirty=self.active_path is not None or self.inventory_started is not None
                self.active_path=normalized;self.work_epoch+=1;self.active_evidence=None;self.active_probe=None
                self.writer_capture=capture;self.writer_fifo=fifo;self.writer_run=fifo.run_id if fifo is not None else None
                self.writer_committed=self.writer_accepted=self.writer_observed_ns=None
                self.writer_backlog_since=self.last_progress_check=None
            # Owner resource checks can update capacity, never clear a running
            # pump's deadline. The service always supplies the Capture binding.
            failure=None
            if capture is not self.writer_capture or fifo is not self.writer_fifo:failure='capture_or_fifo_replaced'
            elif capture is not None and not running and (type(stats) is not dict or stats.get('CaptureRunId')!=self.writer_run):
                failure='capture_run_mismatch'
            elif running and (capture is not None or (stats and 'CommittedEvents' in stats)):
                failure=self._observe_progress(stats,self.clock())
            if failure:
                self.last_progress_check={'capture_run':self.writer_run,'reason':failure,'checked_at':self.clock(),
                                          'baseline':self.writer_committed,'pending_since':self.writer_backlog_since,
                                          'current':{k:stats[k] for k in ('Accepted','CommittedEvents','QueueDepth',
                                              'WriterInFlight','FIFOObservedPerfNs','LastCommitAckPerfNs','OldestPendingPerfNs')
                                              if type(stats) is dict and type(stats.get(k)) is int}}
                self._latch('writer_commit_progress_unavailable')
                return
            if not stats:return
            if running and capture is not None and not self.stop_reason:
                hard=runtime_reason(stats)
                if hard:
                    self._latch(hard)
                    return
                # Five-second samples, not five seconds of unchanged heartbeat.
                t=int(self.clock()*1e9)
                if self._reviewing() or self._capacity_pending():self.health_anchor=None
                elif not self.sustained_commit_health:
                    h=self.health_anchor
                    if not h or not 0<=t-h[2]<=10_000_000_000:
                        self.health_anchor=(t,self.writer_committed,t,self.writer_committed)
                    elif t-h[2]>=5_000_000_000:
                        if self.writer_committed<=h[3]:
                            self.health_anchor=(t,self.writer_committed,t,self.writer_committed)
                        elif t-h[0]>=300_000_000_000:
                            self.sustained_commit_health=dict(eligible=True,start_ns=h[0],end_ns=t,
                                start_committed=h[1],end_committed=self.writer_committed)
                        else:self.health_anchor=(*h[:2],t,self.writer_committed)
            sample=(stats.get('ResourceWriterSampleMonotonic'),stats.get('DiskFreeBytes'),stats.get('DatabaseAndWalBytes'))
            self.active_expected=self.active_expected or running or type(sample[0]) in (int,float)
            if (Path(normalized).anchor.lower()==self.options['volume_paths']['C'].lower()
                    and stats.get('WriterAlive') and stats.get('WriterThreadAlive',True)
                    and type(sample[0]) in (float,int) and all(type(x) is int and x>=0 for x in sample[1:])):
                self.active_evidence=sample
            elif self.active_expected:
                self.active_evidence=None

    def begin_stop(self):
        with self.lock:
            self.quiescing=True
            if self._capacity_pending():
                self.capacity_recheck=dict(self.capacity_recheck,outcome='stop_requested',finished_at=self.clock())
            if self._reviewing():
                self.recheck=dict(self.recheck,outcome='stop_requested',finished_at=self.clock())

    def note_release(self,path):
        if not self.options['reserve_watermarks']:return
        with self.lock:
            self.released_files.add(os.path.normcase(os.path.abspath(path)))
            self.work_epoch+=1

    def _mutable_work_sizes(self):
        if self.sdk_token_path:
            # Verify the SDK directory chain before sampling its known regular outputs.
            for folder in (self.sdk_token_pool.parent.parent,self.sdk_token_pool.parent,
                           self.sdk_token_pool,Path(self.sdk_token_path).parent):
                info=folder.lstat()
                if (not stat.S_ISDIR(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400):
                    raise ValueError('sdk_token_directory_not_regular')
        sizes={}
        for name in self.mutable_files:
            try:info=os.stat(name,follow_symlinks=False)
            except FileNotFoundError:sizes[name]=0;continue
            if (not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400):
                raise ValueError('mutable_work_path_not_regular')
            if name in self.sdk_token_paths and info.st_size>65536:
                raise ValueError('mutable_SDK_token_bound_exceeded')
            sizes[name]=info.st_size
        return sizes

    def _bind_sdk_token_file(self,files):
        if self.sdk_token_pool is None:
            return
        # The SDK home is created exclusively for this Run. Bind a validated
        # output family for one person folder; never inspect token contents.
        tokens=[]
        for name,identity in files.items():
            if not re.fullmatch(r'token_[1-9][0-9]?\.json',os.path.basename(name)) or identity[0]>65536:
                continue
            path=Path(name)
            if path.parent.parent==self.sdk_token_pool and re.fullmatch(r'person_[a-f0-9]{16}',path.parent.name):
                tokens.append(name)
        parents={Path(v).parent for v in tokens}
        if 0<len(tokens)<=16 and len(parents)==1 and (not self.sdk_token_path or Path(self.sdk_token_path).parent in parents):
            self.sdk_token_path=min(tokens)
            self.sdk_token_paths.update(tokens)
            self.mutable_files.update(tokens)

    def _durable_output(self,name):
        path=Path(name)
        if not path.is_relative_to(self.metadata):
            return False
        parts=path.relative_to(self.metadata).parts
        if len(parts)==1:
            return bool(re.fullmatch(r'(?:failure|shutdown)_[0-9a-f]{32}\.json(?:\.[0-9a-f]{32}\.part)?',parts[0])
                        or parts[0] in ('owner.json','closed.json','active_start.json','stop-blocked.json'))
        if len(parts)==2 and parts[0]=='collector_recovery':
            return parts[1] in ('intent.json','watchdog_status.json','watchdog_status.part','maintenance.json')
        if len(parts)==3:
            root,run,leaf=parts
            if root=='collector_recovery' and run=='attempts':
                return bool(re.fullmatch(r'[a-f0-9]{32}\.json',leaf))
            if root=='starts' and re.fullmatch(r'imdc_[a-z0-9_]+',run,re.I):
                return leaf.upper() in ('START_REQUESTED.JSON','START_RECEIPT.JSON','CONFIG.APPROVED.JSON','AUTHORIZATION.APPROVED.JSON')
            if root in ('manual_background','collector_recovery') and re.fullmatch('[a-f0-9]{32}',run):
                return leaf.upper() in ('ENTRY.JSON','REQUEST.JSON','CLAIMED.JSON','RESULT.JSON','COLLECTOR.STDOUT.LOG','COLLECTOR.STDERR.LOG')
        return False

    def _reconcile_work(self,scanned,epoch):
        files=scanned.pop('_C_work_files',None)
        if files is None or epoch!=self.work_epoch:return False
        self._bind_sdk_token_file(files)
        previous=self.work_files
        unknown=0
        if previous is not None:
            # Count changes to closed files and unexpected temporary/metadata files.
            # A full scan observes the change. It cannot prove no changes between scans.
            for name in previous.keys() | files.keys():
                if previous.get(name)==files.get(name):continue
                current_folder=self.active_path and os.path.dirname(self.active_path)
                leaf=os.path.basename(name)
                own_sidecar=(os.path.dirname(name)==current_folder and (
                    leaf in ('actual_contract_catalog.json','capture_health.json','control.json',
                             'deployment_authorization.json','sidecar_owner.lock','collector_closure.json',
                             'run_'+os.path.basename(current_folder or '')+'.json')
                    or any(leaf.startswith(prefix) and leaf.endswith('.part') for prefix in
                           ('capture_health.json.','actual_contract_catalog.json.','control.json.'))))
                if (name in self.mutable_files or name in self.released_files or self._durable_output(name)
                    or any(self.related(name,source) for source in self.released_files)
                    or own_sidecar
                    or self.related(name,self.active_path)
                    or (self.work_dirty and self.related(name,(self.inventory_latest or {}).get('_active_capture_at_scan')))):
                    continue
                unknown+=1
        self.work_files=files;self.work_untracked_changes=unknown;self.released_files.clear()
        self.work_dirty=False
        scanned['_active_capture_at_scan']=self.active_path
        self.inventory_latest=scanned
        return True

    def _active_capacity(self, now):
        maximum=self.options['active_database_limit']
        view=getattr(self.writer_fifo,'capacity_observation',None)
        self.observer_view=view
        if view and (view['capture']!=self.writer_run or view['path']!=self.active_path or
                     self.writer_capture.ingress is not self.writer_fifo or self.writer_fifo.run_id!=self.writer_run):
            if not self.closed:self._latch('writer_capacity_binding_mismatch')
            return None,False
        direct=view and view['sample']
        samples=(direct,self.active_evidence,self.active_probe)
        fresh=[value for value in samples if value and 0<=now-value[0]<self.interval+self.timeout]
        reason=None
        for sample in fresh:
            _,free,size=sample
            if free<self.options['minimum_C_free_bytes'] or (sample is direct and free==self.options['minimum_C_free_bytes']):
                reason='C_disk_reserve';break
            if type(maximum) is int and size>=maximum:reason='active_database_limit';break
        if reason and self.started and not self.closed:self._latch(reason)
        return max(fresh,default=None),bool(fresh and type(maximum) is int and not reason)

    def _capacity_gate(self,now,safe):
        if self.stop_reason:return
        if self._capacity_pending():
            review=self.capacity_recheck
            if now>=review['deadline']:
                self.capacity_recheck=dict(review,outcome='timeout',finished_at=now)
                self._latch('active_writer_capacity_evidence_unavailable',self.transient_volume_error)
            elif safe:
                self.capacity_recheck=dict(review,outcome='fresh_capacity',finished_at=now)
                self.revision+=1
            return
        if safe:return
        stage=writer_snapshot(self.writer_fifo)
        batch=stage.get('active') or {}
        latest=max((x for x in (self.active_evidence,self.active_probe,
                    (self.observer_view or {}).get('sample')) if x),default=None)
        # Absence is never a new capacity proof. Only delay the irreversible
        # latch during the identified COMMIT. FIFO and progress gates stay live.
        if (latest and self.interval+self.timeout<=now-latest[0]<CAPACITY_MAX_AGE
                and latest[1]>self.options['minimum_C_free_bytes']
                and type(self.options['active_database_limit']) is int and latest[2]<self.options['active_database_limit']
                and self.last_safe is not None and self.writer_committed is not None
                and stage.get('capture')==self.writer_run and not stage.get('error') and not stage.get('sqlite_error')
                and batch.get('stage')==batch.get('operation')=='commit'
                and batch.get('first_seq')==self.writer_committed+1):
            self.capacity_recheck=dict(outcome='pending',started_at=now,previous=latest,
                deadline=min(now+CAPACITY_RECHECK_SECONDS,latest[0]+CAPACITY_MAX_AGE),
                capture=self.writer_run,batch_id=batch.get('batch_id'),first_seq=batch['first_seq'],
                last_seq=batch['last_seq'],observer=self.observer_view,volume=self.live_probe_stage)
            self.health_anchor=None
            self.revision+=1
        else:
            self._latch('active_writer_capacity_evidence_unavailable',self.transient_volume_error)

    def _progress_at_deadline(self):
        with self.lock:
            since=self.writer_backlog_since
            if (since is None or self.stop_reason or self.quiescing or not self.started or self.closed
                    or self.clock()-since<self.interval+self.timeout):return None
            if (self._reviewing() and self.writer_accepted!=self.writer_committed
                    and self.clock()<min(self.recheck['next_check'],self.recheck['deadline'])):
                return None
            fifo=self.writer_fifo
            baseline=self.writer_committed
        # Never acquire the FIFO lock under the supervisor lock. Revalidate
        # the binding and deadline afterwards in case a pump ran in between.
        if fifo is None:return fifo,baseline,since,None,'missing_fifo'
        try:
            return fifo,baseline,since,fifo.progress_snapshot(),None
        except Exception as error:
            return fifo,baseline,since,None,'fifo_read_'+type(error).__name__

    def _live_evidence(self,now,check):
        active,safe=self._active_capacity(now)
        current=(self.last_success is not None and 0<=now-self.last_success<self.interval+self.timeout
                 and self.transient_volume_error is None
                 and (self.inflight is None or 0<=now-self.inflight<self.timeout))
        if current and self.latest and self.latest['C_free_bytes']<self.options['minimum_C_free_bytes']:
            safe=False
            self._latch('C_disk_reserve')
        if self.last_safe is None:
            if self.transient_volume_error is not None:
                error=self.transient_volume_error
                self._latch('resource_scan_timeout' if error['exception_type']=='TimeoutError' else 'resource_scan_failed',error)
            elif self.inflight is not None and now-self.inflight>=self.timeout:
                self._latch('resource_scan_timeout')
        if self.active_expected and not self.quiescing:
            self._capacity_gate(now,safe)
            if check and not self.stop_reason:
                fifo,baseline,since,stats,failure=check
                if fifo is self.writer_fifo and baseline==self.writer_committed and since==self.writer_backlog_since:
                    reason=failure or self._observe_progress(stats,now,deadline=True)
                    current_counts={k:stats[k] for k in ('Accepted','CommittedEvents','QueueDepth','WriterInFlight',
                        'FIFOObservedPerfNs','LastCommitAckPerfNs','OldestPendingPerfNs')
                        if type(stats) is dict and type(stats.get(k)) is int}
                    if not self._reviewing() or reason:
                        self.last_progress_check={'capture_run':self.writer_run,'baseline':baseline,'pending_since':since,
                            'checked_at':now,'reason':reason or 'commit_advanced','current':current_counts}
                        self.revision+=1
                    if reason=='no_commit_progress':
                        self.health_anchor=None
                        self.recheck=dict(outcome='pending',started_at=now,checks=0,next_check=now+RECHECK_PERIOD,
                            deadline=min(since+MAX_STALL_SECONDS,
                                now+(MAX_PENDING_NS-(stats['FIFOObservedPerfNs']-stats['OldestPendingPerfNs']))/1e9),
                            original_through=stats['Accepted'],baseline=baseline,
                            observed_ns=stats['FIFOObservedPerfNs'],
                            writer_at_detection=writer_snapshot(fifo))
                    elif reason:self._latch('writer_commit_progress_unavailable')
                    elif self._reviewing():
                        prior=self.recheck
                        self.recheck=dict(prior,checks=prior['checks']+1,next_check=now+RECHECK_PERIOD,
                            sample_at=now,current=current_counts,accepted_delta=stats['Accepted']-prior['original_through'],
                            committed_delta=stats['CommittedEvents']-prior['baseline'])
                        if (now<prior['deadline'] and stats['CommittedEvents']>=prior['original_through']
                                and stats['Accepted']==stats['CommittedEvents']):
                            self.recheck.update(outcome='drained',finished_at=now)
                            self.writer_backlog_since=None
                            self.revision+=1
                        elif now<prior['deadline'] and stats['CommittedEvents']>prior['baseline']:
                            # Only a FIFO acknowledgement of the *actual* transaction
                            # seen in COMMIT can start one bounded catch-up phase.
                            view=prior['writer_at_detection']
                            batch=view.get('active') or {}
                            pending=stats['Accepted']-stats['CommittedEvents']
                            if 'catch_up_through' in prior:
                                if (stats['CommittedEvents']>=prior['catch_up_through']
                                        and pending<=128 and stats['FIFOObservedPerfNs']-stats['OldestPendingPerfNs']<1_000_000_000):
                                    self.recheck.update(outcome='caught_up',finished_at=now)
                                    self.writer_backlog_since=now-(stats['FIFOObservedPerfNs']-max(
                                        stats['OldestPendingPerfNs'],stats['LastCommitAckPerfNs']))/1e9
                                    self.revision+=1
                            elif (view.get('capture')==self.writer_run and not view.get('error') and not view.get('sqlite_error')
                                    and batch.get('stage')=='commit' and batch.get('operation')=='commit'
                                    and batch.get('first_seq')==prior['baseline']+1
                                    and prior['baseline']<batch['last_seq']<=stats['CommittedEvents']
                                    and stats['LastCommitAckPerfNs']>prior['observed_ns']
                                    and pending<=min(4096,self.queue_limit//4)):
                                self.recheck.update(catch_up_through=stats['Accepted'],initial_deadline=prior['deadline'],
                                    catch_up_at=now,deadline=now+CATCH_UP_SECONDS)
                                self.revision+=1
            if self._reviewing() and (now>=self.recheck['deadline'] or self.recheck.get('current',{}).get('QueueDepth',0)>=self.queue_limit//2
                    or self.recheck['checks']>=(
                    MAX_RECHECKS+int(CATCH_UP_SECONDS/RECHECK_PERIOD) if 'catch_up_through' in self.recheck else MAX_RECHECKS)):
                self.recheck=dict(self.recheck,outcome='timeout',finished_at=now)
                self._latch('writer_commit_progress_unavailable')
        return current,active,safe

    def _run_live(self):
        while not self.closing.is_set():
            with self.lock:
                if self.stop_reason:break
                began=self.clock();self.inflight=began;self.scans_started+=1
                self.live_probe_stage=dict(phase='volume',began=began)
                active_path=self.active_path if self.active_expected else None
            try:
                result=self.scanner(live_options(self.options),began+self.timeout,self.clock,self.closing)
                self.live_probe_stage=dict(phase='active_files',began=began,volume_done=self.clock())
                active_size=None;active_error=None
                if active_path and self.clock()-began<self.timeout:
                    try:active_size=active_sqlite_bytes(active_path)
                    except (OSError,ValueError) as error:active_error=self._diagnostic(error)
                completed=self.clock()
                self.live_probe_stage=dict(self.live_probe_stage,phase='returned',finished=completed)
                if not 0<=completed-began<self.timeout:raise TimeoutError('C_volume_probe_deadline')
                with self.lock:
                    if self.closing.is_set() or self.stop_reason:break
                    self.latest=result;self.last_success=began;self.last_success_at=result['at']
                    if active_path==self.active_path and active_path is not None:
                        self.active_probe_error=active_error
                        if active_size is not None:
                            self.active_probe=(began,result['C_free_bytes'],active_size)
                    self.scans_completed+=1;self.transient_volume_error=None;self.revision+=1
                    reason=capacity_reason(result,self.options)
                    if reason:self._latch(reason)
                    else:self.last_safe=completed
            except Exception as error:
                with self.lock:
                    if self.closing.is_set():break
                    self.transient_volume_error=self._diagnostic(error);self.revision+=1
            finally:
                with self.lock:self.inflight=None;self.done.set()
            self.closing.wait(max(0,began+self.interval-self.clock()))
    def _latch(self,reason,error=None):
        with self.lock:
            if self.stop_reason is None:
                self.stop_at={'monotonic_ns':int(self.clock()*1e9),'wall_ns':time.time_ns()}
                if self._reviewing():self.recheck=dict(self.recheck,outcome='hard_stop',finished_at=self.clock())
                if self._capacity_pending():self.capacity_recheck=dict(self.capacity_recheck,outcome='hard_stop',finished_at=self.clock())
                self.stop_writer=writer_snapshot(self.writer_fifo,recent=True)
                self.stop_reason=reason;self.error=error;self.revision+=1
            if reason in SCAN_FAILURES and self.scan_failure_reason is None:
                self.scan_failure_reason=reason;self.revision+=1
            if error is not None and self.error is None:self.error=error;self.revision+=1
    @staticmethod
    def _diagnostic(error):
        # File-system error text can contain SDK-cache filenames; retain code frames/errno, not paths from payloads.
        return {'exception_type':type(error).__name__,'errno':getattr(error,'errno',None),
                'message':'resource check failed; filesystem error arguments omitted',
                'frames':[{'file':f.filename,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(error.__traceback__)]}
    def start(self):
        with self._registry_lock:
            if self.started:raise RuntimeError('resource_supervisor_already_started')
            active=ResourceSupervisor._active
            if active and any(t and t.is_alive() for t in (active.thread,active.inventory_thread)):
                raise RuntimeError('resource_scan_already_active_in_process')
            self.started=True;ResourceSupervisor._active=self
            self.thread=threading.Thread(target=self._run,name='imdc-resource-scan',daemon=True);self.thread.start()
            if self.options['mode']=='long_term':
                self.inventory_thread=threading.Thread(target=self._run_inventory,name='imdc-resource-inventory',daemon=True)
                self.inventory_thread.start()
        return self
    def _safety_sample(self, began):
        # Keep both attempts inside the original check deadline. A failed or late
        # observation is never refreshed from last cycle's directory/volume data.
        hard=began+self.timeout
        options=live_options(self.options.copy())
        soft=began+self.timeout/2
        try:
            result=self.scanner(options,soft,self.clock,self.closing)
            if self.clock()>=soft:
                raise TimeoutError('capacity_first_attempt_late')
            return result
        except OSError as transient:
            retryable=(isinstance(transient,(TimeoutError,FileNotFoundError,PermissionError,BlockingIOError))
                       or transient.errno in (errno.EAGAIN,errno.EBUSY,errno.EACCES)
                       or getattr(transient,'winerror',None) in (32,33))
            if not retryable:
                raise
            with self.lock:
                self.safety_retrying=True;self.revision+=1
            if self.closing.is_set() or self.clock()>=hard:
                raise
            result=self.scanner(options,hard,self.clock,self.closing)
            if self.clock()>=hard:
                raise TimeoutError('capacity_retry_late')
            with self.lock:
                self.safety_retry_count+=1
                self.last_recovered_scan_error=self._diagnostic(transient)
            return result

    def _run(self):
        try:
            if self.options['reserve_watermarks']:
                self._run_live()
                return
            while not self.closing.is_set():
                with self.lock:
                    if self.scan_failure_reason:break
                    began=self.clock();self.inflight=began;self.scans_started+=1
                try:
                    result=self._safety_sample(began)
                    completed=self.clock()
                    with self.lock:
                        if self.closing.is_set() or self.scan_failure_reason:
                            break # result from a cancelled/watched-out scan is not evidence
                        if not 0<=completed-began<self.timeout:
                            self._latch('resource_scan_timeout')
                        else:
                            reason=capacity_reason(result,self.options)
                            self.latest=result;self.scans_completed+=1;self.revision+=1
                            self.last_success=began;self.last_success_at=result.get('at')
                            if reason:self._latch(reason)
                            elif not self.stop_reason:self.last_safe=completed
                except BaseException as error:
                    if not (self.closing.is_set() and isinstance(error,InterruptedError)):
                        self._latch('resource_scan_timeout' if isinstance(error,TimeoutError) else 'resource_scan_failed',self._diagnostic(error))
                finally:
                    with self.lock:self.inflight=None;self.safety_retrying=False
                    self.done.set()
                if self.scan_failure_reason:break
                self.closing.wait(max(0,began+self.interval-self.clock()))
        except BaseException as error:self._latch('resource_supervisor_exception',self._diagnostic(error));self.done.set()
    def _run_inventory(self):
        # Volume D is a history/archive gate. This worker may be busy or fail
        # while C safety continues on its own worker and schedule.
        while not self.done.wait(.05):
            if self.closing.is_set():
                return
        if self.last_safe is None:
            return
        next_inventory=self.clock()
        while not self.closing.is_set():
            began=self.clock()
            try:
                free=shutil.disk_usage(self.options['volume_paths']['D']).free
                if type(free) is not int or free<0:
                    raise ValueError('invalid_data_volume_free_bytes')
                with self.lock:
                    if self.closing.is_set():
                        return
                    if self.clock()-began>=self.timeout:
                        raise TimeoutError('data_volume_probe_deadline')
                    self.data_free=free;self.data_sample_at=began;self.data_error=None
            except Exception as error:
                with self.lock:
                    self.data_free=None;self.data_sample_at=None;self.data_error=self._diagnostic(error)
            if began>=next_inventory and not self.closing.is_set():
                next_inventory=began+INVENTORY_INTERVAL_SECONDS
                inventory_began=self.clock()
                with self.lock:
                    self.inventory_started=inventory_began;epoch=self.work_epoch
                try:
                    options={**self.options,'record_work_files':self.options['reserve_watermarks']}
                    scanned=self.scanner(options,inventory_began+INVENTORY_TIMEOUT_SECONDS,self.clock,self.closing)
                    completed=self.clock()
                    if not 0<=completed-inventory_began<INVENTORY_TIMEOUT_SECONDS:
                        raise TimeoutError('inventory_scan_deadline')
                    with self.lock:
                        if not self.closing.is_set():
                            if self.options['reserve_watermarks']:
                                accepted=self._reconcile_work(scanned,epoch)
                            else:self.inventory_latest=scanned;accepted=True
                            if accepted:
                                self.inventory_completed=completed
                                self.inventory_error=None
                except Exception as error:
                    if not self.closing.is_set():
                        with self.lock:
                            self.inventory_error=self._diagnostic(error)
                finally:
                    with self.lock:
                        self.inventory_started=None
                        self.revision+=1
            if self.options['reserve_watermarks'] and not self.closing.is_set():
                try:
                    checked=self.clock();sizes=self._mutable_work_sizes()
                    if not 0<=self.clock()-checked<self.timeout:raise TimeoutError('mutable_work_sample_deadline')
                    with self.lock:self.mutable_footprint=sizes;self.mutable_checked_at=checked
                except Exception:
                    with self.lock:self.mutable_footprint=None;self.mutable_checked_at=None
            self.closing.wait(max(0,began+self.interval-self.clock()))

    def snapshot(self):
        check=self._progress_at_deadline()
        with self.lock:
            now=self.clock()
            split=self.options['reserve_watermarks'];current=True;writer=False
            active_sample=None;capacity_safe=False
            if not self.closed and self.started:
                if self.deadline is not None and now>=self.deadline:self._latch('operation_expired')
                if split:
                    current,active_sample,capacity_safe=self._live_evidence(now,check)
                    writer=capacity_safe and not self.stop_reason
                else:
                    if self.inflight is not None and now-self.inflight>=self.timeout:self._latch('resource_scan_timeout')
                    if self.last_success is not None and not 0<=now-self.last_success<self.interval+self.timeout:self._latch('resource_result_stale')
                if self.thread and not self.thread.is_alive() and not self.closing.is_set() and not self.stop_reason and not writer:self._latch('resource_supervisor_thread_exited')
            elif split and self.closed:
                active_sample,capacity_safe=self._active_capacity(now)
            latest=self.latest
            inventory_age=None if self.inventory_completed is None else now-self.inventory_completed
            inventory_valid=(inventory_age is not None and 0<=inventory_age<=INVENTORY_INTERVAL_SECONDS+INVENTORY_TIMEOUT_SECONDS
                             and self.inventory_error is None
                             and (self.inventory_started is None or now-self.inventory_started<=INVENTORY_TIMEOUT_SECONDS))
            data_age=None if self.data_sample_at is None else now-self.data_sample_at
            data_current=data_age is not None and 0<=data_age<self.interval+self.timeout and self.data_error is None
            if latest and self.options['mode']=='long_term':
                latest={**latest,'D_free_bytes':self.data_free if data_current else None,
                        'background_IO_safe':bool(data_current and self.data_free>=self.options['minimum_D_free_bytes'])}
                for key in ('total_bytes','D_archive_bytes','D_history_bytes','D_retained_bytes'):
                    latest[key]=self.inventory_latest.get(key) if inventory_valid else None
            tracking=None;archive_safe=False
            if split and latest:
                # Whole working-root totals are scheduling observations only. The
                # current volume and own writer's bounded SQLite are Live gates.
                mutable_current=self.mutable_checked_at is not None and 0<=now-self.mutable_checked_at<self.interval+self.timeout
                work_valid=inventory_valid and mutable_current and self.work_files is not None and not self.work_dirty and self.work_untracked_changes==0
                observed=self.inventory_latest['C_work_bytes'] if self.inventory_latest else None
                active=active_sample[2] if writer else None
                estimate=None
                if work_valid and (active is not None or not self.active_expected):
                    old=sum(self.work_files.get(self.active_path+suffix,(0,))[0] for suffix in ('','-wal','-shm')) if self.active_path else 0
                    growth=sum(max(0,size-self.work_files.get(path,(0,))[0]) for path,size in self.mutable_footprint.items())
                    released=sum(self.work_files.get(path+suffix,(0,))[0] for path in self.released_files for suffix in ('','-wal','-shm'))
                    estimate=observed+(max(0,active-old) if active is not None else 0)+growth-released
                    if estimate>=self.options['capacity_policy']['C_work_high_bytes']:self.archival_priority=True
                    if estimate<=self.options['capacity_policy']['C_work_low_bytes']:self.archival_priority=False
                archive_safe=bool(estimate is not None and current and writer and not self._reviewing() and latest['background_IO_safe'] and not self.stop_reason)
                latest.update(C_work_bytes=estimate,C_active_SQLite_bytes=active,
                              C_pending_archive_bytes=self.inventory_latest.get('C_pending_archive_bytes') if work_valid else None,
                              C_verified_retained_bytes=self.inventory_latest.get('C_verified_retained_bytes') if work_valid else None,
                              background_IO_safe=archive_safe and not self.archival_priority)
                if not current:latest['C_free_bytes']=active_sample[1] if writer else None
                tracking={'observed_inventory_bytes':observed,'current_work_estimate_bytes':estimate,
                          'external_changes_detected':self.work_untracked_changes,'lifecycle_reconciliation_pending':self.work_dirty,
                          'mutable_sizes_current':mutable_current,'SDK_token_file_tracked':self.sdk_token_path is not None,
                          'not_a_global_capacity_proof':True,'active_limit_bytes':self.options['active_database_limit'],
                          'active_writer_evidence_fresh':bool(self.active_evidence and 0<=now-self.active_evidence[0]<self.interval+self.timeout),
                          'active_capacity_evidence_fresh':active_sample is not None,'active_capacity_safe':capacity_safe,
                          'active_capacity_sample_age_ms':(now-active_sample[0])*1000 if active_sample else None,
                          'recheck':self.recheck,'sustained_commit_health':self.sustained_commit_health,
                          'capacity_recheck':self.capacity_recheck,'capacity_observer':self.observer_view,
                          'live_probe_stage':self.live_probe_stage,
                          'stop_latch':self.stop_at,'writer_at_stop':self.stop_writer,
                          'writer_stage':writer_snapshot(self.writer_fifo),
                          'last_progress_check':self.last_progress_check,'active_probe_error':self.active_probe_error,
                          'active_capacity_source':'observer' if active_sample and active_sample is (self.observer_view or {}).get('sample') else 'active_file_probe' if active_sample and active_sample is self.active_probe else 'writer' if active_sample else 'unavailable',
                          'C_headroom_source':'volume_probe' if current else 'fresh_writer' if writer else 'unavailable'}
            # Archive retention requires a current C inventory; D staging and
            # the gap reader depend on the current C/Writer and D volume proofs.
            d_work_safe=bool(split and current and writer and not self._reviewing() and data_current and not self.stop_reason and not self.safety_retrying
                             and self.options['volume_paths']['D']!=self.options['volume_paths']['C'])
            return {'checked_monotonic':now,'data_volume':{'fresh':data_current,'age_seconds':data_age,'error':self.data_error},
                    'safety_retry_count':self.safety_retry_count,'last_recovered_scan_error':self.last_recovered_scan_error,
                    'inventory':{'latest':self.inventory_latest,'observed_age_seconds':inventory_age,
                                 'current_for_reporting':inventory_valid,'error':self.inventory_error,
                                 'inflight':self.inventory_started is not None,
                                 'deadline_exceeded':self.inventory_started is not None and now-self.inventory_started>INVENTORY_TIMEOUT_SECONDS,
                                 'interval_seconds':INVENTORY_INTERVAL_SECONDS},
                    'status':'CLOSED' if self.closed else 'STOP_REQUIRED' if self.stop_reason else 'WRITER_RECHECK' if self._reviewing() or self._capacity_pending() else 'CHECK_RETRY' if self.safety_retrying or (split and not current) else 'HEALTHY' if self.last_safe is not None else 'INITIALIZING',
                    'safety_retry_inflight':self.safety_retrying,
                    'C_work_tracking':tracking,'C_watermark_policy':RESERVE_WATERMARKS if split else None,
                    'archive_IO_safe':archive_safe if split else None,'C_volume_transient_error':self.transient_volume_error,
                    'history_IO_safe':d_work_safe and self.data_free>=self.options['minimum_D_free_bytes']+HISTORY_STAGE_HEADROOM,
                    'coverage_IO_safe':d_work_safe and self.data_free>=self.options['minimum_D_free_bytes'],
                    'stop_required':self.stop_reason is not None,'reason':self.stop_reason,'revision':self.revision,
                    'latest':latest,'last_successful_check_at':self.last_success_at,
                    'last_success_age_ms':(now-self.last_success)*1000 if self.last_success is not None else None,
                    'inflight_age_ms':(now-self.inflight)*1000 if self.inflight is not None else None,
                    'scan_inflight':self.inflight is not None,'scan_thread_alive':bool(self.thread and self.thread.is_alive()),
                    'scans_started':self.scans_started,'scans_completed':self.scans_completed,
                    'interval_seconds':self.interval,'timeout_seconds':self.timeout,'stale_after_seconds':self.interval+self.timeout,
                    'error':self.error,'scan_failure_reason':self.scan_failure_reason,'budget_bytes':self.options['budget_bytes'],'early_stop_bytes':self.options['early_stop_bytes'],
                    'total_budget_is_hard_cap':False,'external_watchdog':False,'capacity_mode':self.options['mode'],'long_term_capacity':self.options['capacity_policy'],
                    'background_IO_safe':bool(latest and latest.get('background_IO_safe',False) and not self.safety_retrying and not self.stop_reason),
                    'capacity_action':('ARCHIVE_PRIORITY' if self.archival_priority else 'NORMAL') if split else
                        'ARCHIVE_PRIORITY' if self.options['mode']=='long_term' and self.latest and self.latest['C_work_bytes']>=self.options['capacity_policy']['C_work_low_bytes'] else 'NORMAL'}
    def qualified(self):
        value=self.snapshot()
        return not self.closed and not value['stop_required'] and self.last_safe is not None and not self._capacity_pending()
    def await_initial(self,pump=None):
        while not self.done.wait(.01):
            if pump:pump('RESOURCE_PREFLIGHT')
            if self.snapshot()['stop_required']:break
        if pump:pump('RESOURCE_PREFLIGHT')
        if not self.qualified():raise RuntimeError('resource_prelogin_rejected:'+str(self.snapshot()['reason']))
        return self.snapshot()
    def close(self):
        self.closing.set()
        if self.thread:self.thread.join(timeout=.05)
        if self.inventory_thread:self.inventory_thread.join(timeout=.05)
        self.closed=True
        return self.snapshot()
