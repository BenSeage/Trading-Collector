"""Single low-priority SDK-free disk worker; only Service writes central Metadata."""
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import multiprocessing,json,time
from datetime import datetime,timezone,timedelta
from .relocation import capture_path
from .common import load,atomic,canonical,digest,stamp
from .sqlite_archive import archive_seconds,archive_sqlite,prepare_release,execute_release
from .archive_redo import REDO

def scheduled_close_window(now,timeout):
    # Match the existing daily Windows trigger, including the trigger minute.
    local=now.astimezone(timezone(timedelta(hours=8)))
    close=local.replace(hour=5,minute=40,second=0,microsecond=0)
    return -60 < (close-local).total_seconds() <= timeout

def seconds_to_close(now):
    local=now.astimezone(timezone(timedelta(hours=8)))
    close=local.replace(hour=5,minute=40,second=0,microsecond=0)
    return (close+timedelta(days=close<=local)-local).total_seconds()

class ArchiveMaintenance:
    def __init__(self,cfg,state,boot):
        self.cfg=cfg;self.state=state;self.pool=None;self.work=None;self.next_check=0;self.retention_attempted=set();self.recovery_hold=False
        self.cancel_path=Path(cfg['metadata_root'])/('maintenance_stop_'+boot+'.json')
        self.status={'state':'IDLE','format':'complete SQLite Zstd','inflight':False,'retention':{'state':'NOT_APPROVED','eligible':False}}
        latest=state.db.execute("SELECT manifest FROM archives WHERE status IN ('VALIDATED','VALIDATED_C_RELEASED') ORDER BY rowid DESC LIMIT 1").fetchone()
        if latest:
            previous=json.loads(latest[0] or '{}');self.status['last_verification']=previous.get('RoundTripVerification')
        self.recover_release_outcomes()
        self.reset_retention_scan()
        self.refresh_failed()
    def refresh_failed(self):
        """Failed sources stay on C and are never retried by themselves, so a person has to see them."""
        self.status['failed']=[]
        for row in self.state.db.execute("SELECT run_id,db_path,manifest FROM archives WHERE status='FAILED' ORDER BY rowid"):
            source=capture_path(row['db_path'])
            if source.exists():
                record=json.loads(row['manifest'] or '{}')
                self.status['failed'].append({'run_id':row['run_id'],'reason':record.get('detail') or record.get('reason'),
                    'source_bytes':source.stat().st_size,'redo_planned':row['run_id'] in REDO and not record.get('redo')})
    def next_archive(self,seconds_left):
        """The oldest pending source that fits the remaining rest, then an approved redo. A redo is claimed once, durably."""
        self.status['deferred']=None
        rows=self.state.db.execute("SELECT * FROM archives WHERE status='PENDING' ORDER BY rowid").fetchall()
        for run in REDO:
            row=self.state.db.execute("SELECT * FROM archives WHERE run_id=? AND status='FAILED'",(run,)).fetchone()
            if row and not json.loads(row['manifest'] or '{}').get('redo'):rows.append(row)
        for row in rows:
            source=capture_path(row['db_path'])
            needed,limit=archive_seconds(source.stat().st_size if source.exists() else 0,self.cfg.get('archive_timeout_seconds',1800))
            if needed<=seconds_left:return dict(row),min(limit,seconds_left)
            self.status['deferred']=self.status['deferred'] or row['run_id']
        return None,None
    def reset_retention_scan(self):
        # Volatile seek position only. The database and run IDs remain authoritative.
        self.retention_cursor=0;self.retention_deferred=False
        self.retention_scan={'checked':0,'protected':0,'out_of_scope':0,'complete':False}
        if self.status['retention']['state']=='NO_AUTHORIZED_SOURCE':
            self.status['retention']={'state':'NOT_APPROVED','eligible':False}
    def recover_release_outcomes(self):
        """Recover only a bound worker receipt; an absent C file alone proves nothing."""
        plans=self.state.db.execute("""SELECT id,record FROM retention_actions AS plan
            WHERE json_extract(plan.record,'$.phase')='PLANNED' AND NOT EXISTS(
            SELECT 1 FROM retention_actions AS done WHERE json_extract(done.record,'$.PlannedActionId')=plan.id
            AND json_extract(done.record,'$.phase')='COMPLETED') ORDER BY plan.rowid LIMIT 256""").fetchall()
        rows=[(row['id'],json.loads(row['record'])) for row in plans]
        completed={r.get('PlannedActionId') for _,r in rows if r.get('phase')=='COMPLETED'}
        for action,plan in rows:
            if plan.get('phase')!='PLANNED' or action in completed:continue
            run=plan['run_id'];self.retention_attempted.add(run)
            outcome=Path(self.cfg['metadata_root'])/('retention_result_'+action+'.json')
            try:
                if not outcome.is_file():raise ValueError('no_worker_outcome_C_absence_is_not_completion')
                result=load(outcome,65536)
                if result.get('PlannedActionId')!=action or result.get('phase')!='COMPLETED' or result.get('CSourceRemoved') is not True:raise ValueError('unbound_retention_outcome')
                for key in ('run_id','OriginalSHA256','ArchiveManifestSHA256','SourcePath','PolicySHA256'):
                    if result.get(key)!=plan.get(key):raise ValueError('retention_outcome_binding_changed')
                record=self.state.db.execute('SELECT manifest FROM archives WHERE run_id=?',(run,)).fetchone()
                manifest=json.loads(record[0]) if record and record[0] else {}
                path=Path(self.cfg['archive_root'])/run/'manifest.json'
                from .common import file_sha
                if not path.is_file() or file_sha(path)!=plan['ArchiveManifestSHA256'] or manifest!=load(path):raise ValueError('durable_D_archive_registration_missing')
                if not (path.parent/'capture.sqlite3.zst').is_file() or capture_path(plan['SourcePath']).exists():raise ValueError('retention_outcome_files_changed')
                recovered={**result,'RecoveredWorkerOutcomeAt':stamp()}
                self.state.db.execute('INSERT INTO retention_actions VALUES(?,?,?)',(digest(recovered),run,canonical(recovered).decode()))
                self.state.db.execute("UPDATE archives SET status='VALIDATED_C_RELEASED' WHERE run_id=?",(run,))
                self.state.evidence('retention_worker_outcome_recovered',recovered)
                self.status.update(state='C_RELEASE_COMPLETION_RECOVERED',retention={'state':'COMPLETED','eligible':True,'run_id':run})
            except (OSError,ValueError,KeyError) as error:
                self.recovery_hold=True
                self.state.evidence('retention_recovery_review_required',{'run_id':run,'PlannedActionId':action,'reason':str(error)[:256],'no_automatic_delete_or_retry':True})
                self.status.update(state='REVIEW_REQUIRED',retention={'state':'RECOVERY_REVIEW_REQUIRED','eligible':False,'run_id':run})
    def executor(self):
        if self.pool is None:self.pool=ProcessPoolExecutor(max_workers=1,mp_context=multiprocessing.get_context('spawn'))
        return self.pool
    def stop(self):
        if self.work and not self.work[2].done() and not self.cancel_path.exists():atomic(self.cancel_path,{'at':stamp(),'normal_stop':True,'source_must_be_retained':True})
    def poll(self,*,window,live_safe,free_bytes,resource_snapshot,stopping=False,rest_seconds=lambda:float('inf')):
        self.latest_resource=resource_snapshot
        archival_safe=not resource_snapshot.get('C_watermark_policy') or resource_snapshot.get('archive_IO_safe') is True
        reserved=(self.cfg.get('operation_mode')=='long_term' and
                  scheduled_close_window(datetime.now(timezone.utc),self.cfg.get('archive_timeout_seconds',1800)))
        self.status['scheduled_close_reserved']=reserved
        if stopping:self.stop()
        if self.work and self.work[2].done():
            phase,record,future=self.work;self.work=None
            try:
                value=future.result()
                if phase=='ARCHIVE':
                    self.state.db.execute("UPDATE archives SET status='VALIDATED',manifest=? WHERE run_id=?",(canonical(value).decode(),record['run_id']))
                    self.state.evidence('live_archive_validated',{'run_id':record['run_id'],'RoundTripVerification':value['RoundTripVerification']})
                    self.status.update(state='VALIDATED',last_verification=value['RoundTripVerification'],last_run=record['run_id'])
                    self.reset_retention_scan() # The reserved latest run may have changed.
                elif phase=='PREPARE_RELEASE':
                    if not stopping and not reserved and (not resource_snapshot.get('C_watermark_policy') or
                                         (archival_safe and window and live_safe)):
                        plan=value['record'];action=digest(plan)
                        self.state.db.execute('INSERT INTO retention_actions VALUES(?,?,?)',(action,plan['run_id'],canonical(plan).decode()))
                        self.state.evidence('retention_release_planned',plan)
                        self.work=('RELEASE',value,self.executor().submit(execute_release,value,self.cfg,action,str(self.cancel_path)))
                        self.status.update(state='RELEASING_VERIFIED_C_COPY',retention={'state':'DURABLE_ACK','eligible':True,'run_id':plan['run_id']})
                elif phase=='RELEASE':
                    self.state.db.execute('INSERT INTO retention_actions VALUES(?,?,?)',(digest(value),value['run_id'],canonical(value).decode()))
                    self.state.evidence('retention_release_completed',value)
                    self.state.db.execute("UPDATE archives SET status='VALIDATED_C_RELEASED' WHERE run_id=?",(value['run_id'],))
                    self.completed_release=value['SourcePath']
                    self.status.update(state='C_RELEASE_COMPLETED',retention={'state':'COMPLETED','eligible':True,'run_id':value['run_id']})
            except BaseException as error:
                if phase=='ARCHIVE':self.state.db.execute("UPDATE archives SET status='FAILED',manifest=? WHERE run_id=?",(canonical({'reason':type(error).__name__,'detail':str(error)[:256],'source_retained':True,**({'redo':1} if record['redo'] else {})}).decode(),record['run_id']))
                run=(record['record'] if phase=='RELEASE' else record)['run_id']
                self.state.evidence('live_archive_or_retention_failure',{'phase':phase,'run_id':run,
                    'type':type(error).__name__,'reason':str(error)[:256],'no_unsafe_retry':True})
                self.status.update(state='REVIEW_REQUIRED' if phase=='RELEASE' else 'FAILED_SOURCE_RETAINED',error=type(error).__name__,retention={'state':'WAITING_SAFETY_CONDITIONS','eligible':False,'reason':str(error)[:256]})
            self.refresh_failed()
        self.status['inflight']=bool(self.work)
        if self.work or stopping or time.monotonic()<self.next_check:return
        self.next_check=time.monotonic()+5
        if reserved or not window or not live_safe:return
        if not archival_safe:
            self.status.update(state='RESOURCE_INVENTORY_PAUSED');return
        if free_bytes<self.cfg['historical_minimum_free_bytes']:
            self.status.update(state='D_RESERVE_PAUSED_LIVE_CONTINUES');return
        if self.status['state']=='RESOURCE_INVENTORY_PAUSED':
            self.status.update(state='IDLE')
        seconds_left=rest_seconds()
        if self.cfg.get('operation_mode')=='long_term':seconds_left=min(seconds_left,seconds_to_close(datetime.now(timezone.utc)))
        if self.cfg.get('archive_enabled'):
            row,limit=self.next_archive(seconds_left)
            if row:
                # A redo interrupted by a restart comes back as PENDING and keeps its claim.
                row['redo']=row['status']=='FAILED' or bool(json.loads(row['manifest'] or '{}').get('redo'))
                self.state.db.execute("UPDATE archives SET status='PROCESSING',manifest=? WHERE run_id=?",(canonical({'redo':1}).decode() if row['redo'] else row['manifest'],row['run_id']))
                self.work=('ARCHIVE',row,self.executor().submit(archive_sqlite,row['db_path'],row['closure'],self.cfg['live_storage_root'],self.cfg['archive_root'],
                    minimum_free_bytes=self.cfg['historical_minimum_free_bytes'],timeout_seconds=limit,redo=REDO[row['run_id']] if row['redo'] else None,dependencies=self.cfg.get('dependency_path'),
                    progress_path=str(Path(self.cfg['metadata_root'])/'archive_progress.json'),cancel_path=str(self.cancel_path)))
                self.status.update(state='ARCHIVING',inflight=True,last_run=row['run_id']);self.state.evidence('live_archive_started',{'run_id':row['run_id'],'format':'complete SQLite Zstd','timeout_seconds':round(limit),'redo':row['redo']});return
        if self.cfg.get('retention_policy_path'):
            if self.recovery_hold:return # An unresolved release never becomes a fresh automatic deletion attempt.
            retention=load(self.cfg['retention_policy_path'],65536)
            if retention.get('Approved') is not True or retention.get('AllowCClosedRelease') is not True:return
            work_bytes=(resource_snapshot.get('latest') or {}).get('C_work_bytes')
            if work_bytes is None or work_bytes<self.cfg.get('long_term_capacity',{}).get('C_work_low_bytes',2**63):return
            scan=self.retention_scan
            if scan['complete']:return
            reserved=[r[0] for r in self.state.db.execute("SELECT run_id FROM archives WHERE status='VALIDATED' ORDER BY rowid DESC LIMIT ?",(retention.get('KeepLatestClosedCopies',1),))]
            batch=self.state.db.execute("SELECT rowid AS pos,* FROM archives WHERE rowid>? AND status='VALIDATED' ORDER BY rowid LIMIT 32",(self.retention_cursor,)).fetchall()
            allowed=retention['AllowedCollectorSourceSHA256']
            for row in batch:
                self.retention_cursor=row['pos']
                scan['checked']+=1
                if row['run_id'] in reserved:
                    scan['protected']+=1
                    continue
                m=json.loads(row['manifest'])
                if m.get('CollectorSourceSHA256') and m['CollectorSourceSHA256'] not in allowed:
                    scan['out_of_scope']+=1
                    continue
                if row['run_id'] in self.retention_attempted:continue
                if m.get('SchemaVersion')!='IMDC_REVERSIBLE_SQLITE_ZSTD_v1' or not capture_path(m['OriginalPath']).exists():continue
                needed,limit=archive_seconds(m['OriginalBytes'],self.cfg.get('archive_timeout_seconds',1800))
                if needed>seconds_left:
                    self.retention_deferred=True
                    continue
                self.retention_attempted.add(row['run_id'])
                self.work=('PREPARE_RELEASE',dict(row),self.executor().submit(prepare_release,Path(self.cfg['archive_root'])/row['run_id']/'manifest.json',{**self.cfg,'archive_timeout_seconds':min(limit,seconds_left)},retention,m,reserved,str(self.cancel_path)))
                self.status.update(state='VERIFYING_C_RELEASE_ELIGIBILITY',inflight=True);return
            if len(batch)<32 and self.retention_deferred:self.reset_retention_scan() # Look again in a longer rest.
            elif len(batch)<32:
                scan['complete']=True
                if (scan['out_of_scope'] and scan['checked']==scan['out_of_scope']+scan['protected']
                        and self.status['retention']['state']=='NOT_APPROVED'):
                    self.status['retention']={'state':'NO_AUTHORIZED_SOURCE','eligible':False,'reason':'retention_source_not_authorized'}
    def take_completed_release(self):
        result=getattr(self,'completed_release',None)
        self.completed_release=None
        return result
    def snapshot(self):
        progress=Path(self.cfg['metadata_root'])/'archive_progress.json'
        try:value=load(progress) if progress.is_file() else None
        except (OSError,ValueError):value={'state':'OBSERVATION_UNAVAILABLE'}
        latest=getattr(self,'latest_resource',{}).get('latest') or {}
        try:policy=load(self.cfg['retention_policy_path'],65536) if self.cfg.get('retention_policy_path') else {}
        except (OSError,ValueError):policy={}
        approved=policy.get('Approved') is True;release=approved and policy.get('AllowCClosedRelease') is True
        work_state=(self.status.get('retention') or {}).get('state')
        # Approval and current release eligibility are different facts.
        retention={**self.status.get('retention',{}),'policy_approved':approved,'C_release_approved':release,'archive_enabled':bool(self.cfg.get('archive_enabled')),
                   'work_state':work_state,'eligible':bool(release and self.work and self.work[0]=='RELEASE' and work_state=='DURABLE_ACK'),
                   'scan':dict(self.retention_scan),
                   'state':('APPROVED_IDLE' if release else 'RELEASE_NOT_APPROVED' if approved else 'NOT_APPROVED') if work_state=='NOT_APPROVED' else work_state}
        return {**self.status,'inflight':bool(self.work),'progress':value,'single_disk_worker':True,'SDK_calls':0,
                'retention':retention,
                'pending_source_bytes':latest.get('C_pending_archive_bytes'),'verified_C_retained_bytes':latest.get('C_verified_retained_bytes')}
    def close(self, pump=None, note=None):
        try:
            self.stop()
        except OSError as error:
            if note is not None:note('archive_stop_signal',error)
            else:raise
        if self.work and pump:
            # The archive/retention worker still owns its work until its result
            # or cooperative cancellation. Keep the Singleton and show the wait.
            from concurrent.futures import TimeoutError as FutureTimeout
            future=self.work[2];started=time.monotonic()
            while not future.done():
                try:future.result(timeout=.25)
                except FutureTimeout:
                    if not future.done():
                        pump('STOP_BLOCKED' if time.monotonic()-started>=15 else 'STOPPING_ARCHIVE')
                except Exception:break # outcome is reconciled below
        try:
            if self.work and pump:
                self.poll(window=False,live_safe=False,free_bytes=0,
                          resource_snapshot=getattr(self,'latest_resource',{}),stopping=True)
        finally:
            if self.pool:self.pool.shutdown(wait=True,cancel_futures=True)
