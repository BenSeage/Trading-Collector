"""Lossless closed SQLite Zstd, verified before publication; source retention is separate."""
from pathlib import Path
from datetime import datetime,timezone
import os,time,json,sqlite3,hashlib,shutil
from contextlib import closing
from .relocation import capture_path,binding_matches
from .common import load,atomic,digest,stamp,canonical

_cancel_path=None
_work_deadline=float('inf')
_next_cancel_check=0

def archive_seconds(size,base):
    """(needed, limit): the rest time a source needs before it may start, and its upper bound once started."""
    return size/6e6,max(base,size/3e6)

def cancelled():
    # Checking the file for every row took a third of the verification time.
    global _next_cancel_check
    tick=time.monotonic()
    if not _cancel_path or tick<_next_cancel_check:return False
    if Path(_cancel_path).exists():return True
    _next_cancel_check=tick+.25
    return False

def guard(deadline=None):
    if time.monotonic()>(deadline or _work_deadline):raise TimeoutError('archive_deadline')
    if cancelled():raise InterruptedError('normal_stop_archive_cancelled_source_retained')

def file_sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as f:
        while True:
            guard();block=f.read(1048576)
            if not block:break
            value.update(block)
    return value.hexdigest()

def settle_closed_wal(db_path,proof):
    """Merge the WAL a reader left behind after one clean close. Returns None when there is nothing to merge."""
    db=Path(db_path).resolve();wal=db.with_name(db.name+'-wal')
    if not wal.exists() or not wal.stat().st_size:return None
    if proof.get('writer_closed') is not True or proof.get('unknown_tail') is not False or not proof.get('capture',{}).get('complete'):raise ValueError('clean_closed_capture_proof_required')
    if (db.parent/'sidecar_owner.lock').exists():raise ValueError('capture_writer_lock_present')
    size=wal.stat().st_size
    # Closing a writable connection merges the WAL by itself, so qualify through a read-only one first.
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=3)) as link:
        runs=link.execute('SELECT run_id,closed_at FROM runs').fetchall()
        rows,last=link.execute('SELECT count(*),max(seq) FROM events').fetchone()
        if len(runs)!=1 or runs[0][0]!=proof['CaptureRunId'] or not runs[0][1]:raise ValueError('archive_run_not_closed')
        if rows!=proof['capture']['counters']['CommittedEvents'] or (last or 0)!=rows:raise ValueError('archive_closure_conservation_mismatch')
    with closing(sqlite3.connect(db.as_uri()+'?mode=rw',uri=True,timeout=3)) as link:
        busy=link.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]
    if busy or wal.exists() and wal.stat().st_size:raise RuntimeError('closed_WAL_still_in_use')
    return {'run_id':proof['CaptureRunId'],'WALBytes':size,'Rows':rows}

def safe_source(db_path,closure_path,live_root,redo=None):
    root=Path(live_root).resolve();db=capture_path(db_path).resolve();closure=capture_path(closure_path).resolve()
    if not db.is_relative_to(root) or not closure.is_relative_to(db.parent) or db.name!='capture.sqlite3':raise ValueError('own_closed_SQLite_scope_required')
    if db.is_symlink() or db.parent.is_symlink() or closure.is_symlink():raise ValueError('archive_reparse_source_forbidden')
    proof=load(closure)
    if proof.get('writer_closed') is not True or proof.get('unknown_tail') is not False or not proof.get('capture',{}).get('complete'):raise ValueError('clean_closed_capture_proof_required')
    if (db.parent/'sidecar_owner.lock').exists():raise ValueError('capture_writer_lock_present')
    if redo:
        if (proof['CaptureRunId'],proof['DatabaseId'],file_sha(closure))!=(redo['run_id'],redo['DatabaseId'],redo['ClosureSHA256']):raise ValueError('archive_redo_binding_mismatch')
        settle_closed_wal(db,proof)
    wal=db.with_name(db.name+'-wal')
    if wal.exists() and wal.stat().st_size:raise ValueError('nonempty_closed_WAL_retained_no_unsafe_checkpoint')
    from .capture.storage import database_binding
    binding=database_binding(db,proof['CaptureRunId'])
    if binding['DatabaseId']!=proof['DatabaseId']:raise ValueError('archive_database_identity_mismatch')
    return db,closure,proof,binding

def verify_closed(db_path,proof,deadline):
    db=sqlite3.connect(Path(db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.1);db.row_factory=sqlite3.Row
    db.execute('PRAGMA query_only=ON');db.set_progress_handler(lambda:int(time.monotonic()>deadline or cancelled()),1000)
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('archive_SQLite_integrity_failure')
        rows=0;previous='0'*64;last=0;counts={}
        for r in db.execute('SELECT * FROM events ORDER BY id'):
            guard(deadline)
            value=json.loads(r['record_json'])
            if r['run_id']!=proof['CaptureRunId'] or value['CaptureRunId']!=r['run_id'] or r['seq']!=last+1 or value['LocalEventSequence']!=r['seq']:raise ValueError('archive_FIFO_mismatch')
            if r['prev_hash']!=previous or hashlib.sha256(bytes.fromhex(previous)+r['record_json'].encode()).hexdigest()!=r['event_hash']:raise ValueError('archive_hash_chain_mismatch')
            aligned=value.get('AlignedBidAskLocalSequence')
            if aligned is not None and not aligned<r['seq']:raise ValueError('archive_asof_causality_mismatch')
            previous=r['event_hash'];last=r['seq'];rows+=1;counts[r['kind']]=counts.get(r['kind'],0)+1
        runs=list(db.execute('SELECT * FROM runs'))
        if len(runs)!=1 or runs[0]['run_id']!=proof['CaptureRunId'] or not runs[0]['closed_at']:raise ValueError('archive_run_not_closed')
        counters=proof['capture'].get('counters') or proof['capture'].get('final_counters') or {}
        expected=counters.get('CommittedEvents',counters.get('PersistedEvents'))
        if expected is None or expected!=rows or counters.get('Accepted')!=rows:raise ValueError('archive_closure_conservation_mismatch')
        return {'SQLiteIntegrity':'ok','FIFO':True,'HashChain':True,'Rows':rows,'Tip':previous,'ByKind':counts,'SourceCompleteness':'UNKNOWN'}
    except sqlite3.OperationalError:
        guard(deadline) # Name a deadline or a normal stop instead of SQLite's bare "interrupted".
        raise
    finally:db.close()

def verify_archive(folder,*,deadline=None,minimum_free_bytes=0,dependencies=None,cancel_path=None):
    global _cancel_path,_work_deadline
    _cancel_path=cancel_path;_work_deadline=deadline or time.monotonic()+1800
    from .history import _deps
    zstd=_deps(dependencies);folder=Path(folder);m=load(folder/'manifest.json');deadline=deadline or time.monotonic()+1800
    compressed=folder/'capture.sqlite3.zst'
    if m.get('SchemaVersion')!='IMDC_REVERSIBLE_SQLITE_ZSTD_v1' or file_sha(compressed)!=m['CompressedSHA256']:raise ValueError('archive_compressed_hash_mismatch')
    restore=folder/('restore-'+__import__('uuid').uuid4().hex+'.tmp');total=0;sha=hashlib.sha256()
    try:
        with compressed.open('rb') as raw, zstd.ZstdDecompressor().stream_reader(raw) as reader, restore.open('xb') as out:
            while True:
                guard(deadline)
                chunk=reader.read(1048576)
                if not chunk:break
                if total+len(chunk)>m['OriginalBytes']:raise ValueError('archive_decompression_bound')
                if shutil.disk_usage(folder).free<minimum_free_bytes+len(chunk):raise ValueError('archive_restore_disk_reserve')
                out.write(chunk);sha.update(chunk);total+=len(chunk)
            out.flush();os.fsync(out.fileno())
        if total!=m['OriginalBytes'] or sha.hexdigest()!=m['OriginalSHA256']:raise ValueError('archive_exact_SQLite_roundtrip_mismatch')
        verification=verify_closed(restore,m['ClosureProof'],deadline)
        if verification!=m['OriginalVerification']:raise ValueError('archive_restored_integrity_mismatch')
        return {'ExactSQLiteBytesRestored':True,'RestoredSHA256':sha.hexdigest(),'SQLiteAndFIFOAndHashChainVerified':True,'VerifiedAt':stamp(),'Rows':verification['Rows']}
    finally:
        # Only the derived temporary restoration, never the C source, may be removed here.
        if restore.resolve().parent==folder.resolve():restore.unlink(missing_ok=True)

def archive_sqlite(db_path,closure_path,live_root,archive_root,*,minimum_free_bytes,max_source_bytes=50000000000,timeout_seconds=1800,dependencies=None,progress_path=None,cancel_path=None,redo=None):
    global _cancel_path,_work_deadline
    _cancel_path=cancel_path;_work_deadline=time.monotonic()+timeout_seconds
    from .history import _deps
    zstd=_deps(dependencies)
    try:
        import psutil
        if os.name=='nt':psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except (ImportError,OSError):pass
    began=time.monotonic();deadline=began+timeout_seconds;db,closure,proof,binding=safe_source(db_path,closure_path,live_root,redo)
    size=db.stat().st_size
    if size>max_source_bytes:raise ValueError('archive_source_size_bound')
    root=Path(archive_root).resolve();root.mkdir(parents=True,exist_ok=True);target=root/proof['CaptureRunId'];part=target.with_name(target.name+('.redo1.part' if redo else '.part'))
    if target.exists():
        m=load(target/'manifest.json')
        if m.get('CollectorSource')!=binding or m['OriginalSHA256']!=file_sha(db):raise ValueError('existing_archive_source_mismatch')
        verify_archive(target,deadline=deadline,minimum_free_bytes=minimum_free_bytes,dependencies=dependencies,cancel_path=cancel_path);return m
    if shutil.disk_usage(root).free<minimum_free_bytes+2*size+16777216:raise ValueError('archive_D_working_and_restore_reserve')
    part.mkdir(exist_ok=False) # Preserve interrupted .part evidence; never overwrite it.
    def progress(phase,done):
        if progress_path:atomic(progress_path,{'run_id':proof['CaptureRunId'],'phase':phase,'bytes':done,'source_bytes':size,'at':stamp(),'source_retained':True})
    try:
        progress('VERIFY_CLOSED_SOURCE',0);original=file_sha(db);verification=verify_closed(db,proof,deadline);done=0;last=0
        with db.open('rb') as src,(part/'capture.sqlite3.zst').open('xb') as out:
            with zstd.ZstdCompressor(level=3).stream_writer(out,closefd=False) as writer:
                while True:
                    guard(deadline)
                    block=src.read(1048576)
                    if not block:break
                    if shutil.disk_usage(root).free<minimum_free_bytes+size+16777216:raise ValueError('archive_D_disk_reserve')
                    writer.write(block);done+=len(block)
                    if time.monotonic()-last>=1:progress('COMPRESS_SQLITE',done);last=time.monotonic()
            out.flush();os.fsync(out.fileno())
        if file_sha(db)!=original or db.stat().st_size!=size:raise ValueError('closed_source_changed_during_archive')
        m={'SchemaVersion':'IMDC_REVERSIBLE_SQLITE_ZSTD_v1','CaptureRunId':proof['CaptureRunId'],'DatabaseId':proof['DatabaseId'],'CollectorSource':binding,
           'OriginalPath':str(db),'OriginalSHA256':original,'OriginalBytes':size,'OriginalVerification':verification,'ClosureProof':proof,
           'ClosureSHA256':file_sha(closure),'CompressedSHA256':file_sha(part/'capture.sqlite3.zst'),'CompressedBytes':(part/'capture.sqlite3.zst').stat().st_size,
           'CreatedAt':stamp(),'CollectorSourceSHA256':proof.get('CollectorSourceSHA256'),'Format':'complete SQLite bytes Zstd, not JSONL export',
           'SourceCompleteness':'UNKNOWN','CReleaseRequiresSeparatePolicy':True}
        atomic(part/'manifest.json',m);progress('RESTORE_AND_VERIFY',done)
        check=verify_archive(part,deadline=deadline,minimum_free_bytes=minimum_free_bytes,dependencies=dependencies,cancel_path=cancel_path)
        m['RoundTripVerification']=check;m['DurationSeconds']=time.monotonic()-began;atomic(part/'manifest.json',m)
        os.rename(part,target);progress('PUBLISHED_SOURCE_RETAINED',done);return m
    except BaseException as error:
        atomic(part/'failure.json',{'at':stamp(),'type':type(error).__name__,'reason':str(error)[:256],'source_retained':db.exists(),'no_C_release':True})
        raise

def prepare_release(manifest_path,cfg,policy,registered_manifest,reserved_runs,cancel_path=None):
    """Heavy verification runs only in the SDK-free Archive Worker."""
    global _cancel_path,_work_deadline
    _cancel_path=cancel_path;_work_deadline=time.monotonic()+cfg.get('archive_timeout_seconds',1800)
    guard()
    if policy.get('Approved') is not True or policy.get('AllowCClosedRelease') is not True or not policy.get('ApprovalReference'):raise RuntimeError('explicit_C_retention_approval_required')
    folder=Path(manifest_path).resolve().parent;archive_root=Path(cfg['archive_root']).resolve()
    if not folder.is_relative_to(archive_root):raise ValueError('owned_archive_required')
    m=load(folder/'manifest.json');run=m['CaptureRunId']
    if registered_manifest!=m:raise ValueError('durable_archive_registration_required')
    if m.get('CollectorSourceSHA256') not in policy.get('AllowedCollectorSourceSHA256',[]):raise ValueError('retention_source_not_authorized')
    source=capture_path(m['OriginalPath']).resolve();live_root=Path(cfg['live_storage_root']).resolve()
    if not source.is_relative_to(live_root) or source.name!='capture.sqlite3':raise ValueError('retention_C_source_scope')
    if (not binding_matches(m['CollectorSource'],source) or m['CollectorSource']['CaptureRunId']!=run
            or m['CollectorSource']['DatabaseId']!=m['DatabaseId'] or m['DatabaseId']!=m['ClosureProof']['DatabaseId']):
        raise ValueError('retention_database_identity_mismatch')
    health_path=Path(cfg['metadata_root'])/'health.json'
    health=load(health_path) if health_path.is_file() else {}
    if (health.get('capture') or {}).get('CaptureRunId')==run or (source.parent/'sidecar_owner.lock').exists():raise ValueError('active_source_cannot_be_released')
    closed_at=m['ClosureProof'].get('ClosedAt')
    if not closed_at or (datetime.now(timezone.utc)-__import__('datetime').datetime.fromisoformat(closed_at)).total_seconds()<policy.get('MinimumClosedAgeHours',24)*3600:raise ValueError('retention_C_age_not_qualified')
    keep=policy.get('KeepLatestClosedCopies',1)
    if type(keep) is not int or keep<0:raise ValueError('retention_keep_count')
    if run in reserved_runs:raise ValueError('retention_latest_C_copy_reserved')
    wal=source.with_name(source.name+'-wal')
    if wal.exists() and wal.stat().st_size:raise ValueError('retention_nonempty_WAL')
    verify_archive(folder,deadline=_work_deadline,minimum_free_bytes=cfg['historical_minimum_free_bytes'],dependencies=cfg.get('dependency_path'),cancel_path=cancel_path)
    if source.exists() and file_sha(source)!=m['OriginalSHA256']:raise ValueError('retention_C_SHA_changed')
    if not source.exists():raise ValueError('missing_C_source_requires_retention_recovery_review')
    record={'SchemaVersion':'IMDC_C_RETENTION_v1','run_id':run,'ArchiveManifestSHA256':file_sha(folder/'manifest.json'),'OriginalSHA256':m['OriginalSHA256'],
            'SourcePath':str(source),'PolicySHA256':digest(policy),'phase':'PLANNED','at':stamp(),'DArchiveRetained':True}
    return {'record':record,'manifest':m,'manifest_path':str(folder/'manifest.json'),'policy':policy,'prepared_at':stamp()}

def execute_release(prepared,cfg,planned_id,cancel_path=None):
    """Deletion follows a durable central Metadata ACK. Never writes the Metadata DB."""
    global _cancel_path,_work_deadline
    _cancel_path=cancel_path;_work_deadline=time.monotonic()+cfg.get('archive_timeout_seconds',1800);guard()
    record=prepared['record'];m=prepared['manifest'];source=Path(record['SourcePath']);folder=Path(prepared['manifest_path']).parent
    current=load(cfg['retention_policy_path'],65536)
    if current!=prepared['policy'] or current.get('Approved') is not True or current.get('AllowCClosedRelease') is not True:raise RuntimeError('retention_policy_changed_before_release')
    if cfg.get('operation_mode')=='long_term':
        from .operation_policy import policy as operation_policy
        operation_policy(cfg,load(cfg['long_term_policy_path'])['SourceSHA256'])
    if digest(record)!=planned_id:raise ValueError('retention_durable_ACK_mismatch')
    if not source.resolve().is_relative_to(Path(cfg['live_storage_root']).resolve()) or source.name!='capture.sqlite3':raise ValueError('retention_C_scope_changed')
    if file_sha(folder/'manifest.json')!=record['ArchiveManifestSHA256'] or file_sha(folder/'capture.sqlite3.zst')!=m['CompressedSHA256']:raise ValueError('D_archive_changed_before_C_release')
    if file_sha(source)!=m['OriginalSHA256'] or (source.parent/'sidecar_owner.lock').exists():raise ValueError('C_source_changed_or_active_before_release')
    wal=source.with_name(source.name+'-wal')
    if wal.exists() and wal.stat().st_size:raise ValueError('C_WAL_changed_before_release')
    guard()
    source.unlink()
    for suffix in ('-wal','-shm'):
        path=source.with_name(source.name+suffix)
        if path.exists():path.unlink()
    complete={**record,'phase':'COMPLETED','at':stamp(),'CSourceRemoved':True,'PlannedActionId':planned_id}
    atomic(Path(cfg['metadata_root'])/('retention_result_'+planned_id+'.json'),complete)
    return complete

def release_closed_copy(state,manifest_path,cfg,policy):
    """Offline/manual adapter; Service uses the two asynchronous worker phases."""
    m=load(manifest_path);row=state.db.execute("SELECT manifest FROM archives WHERE run_id=? AND status='VALIDATED'",(m['CaptureRunId'],)).fetchone()
    reserved=[r[0] for r in state.db.execute("SELECT run_id FROM archives WHERE status='VALIDATED' ORDER BY rowid DESC LIMIT ?",(policy.get('KeepLatestClosedCopies',1),))]
    prepared=prepare_release(manifest_path,cfg,policy,json.loads(row[0]) if row else None,reserved);record=prepared['record'];action=digest(record)
    state.db.execute('INSERT INTO retention_actions VALUES(?,?,?)',(action,m['CaptureRunId'],canonical(record).decode()));state.evidence('retention_release_planned',record)
    complete=execute_release(prepared,cfg,action)
    state.db.execute('INSERT INTO retention_actions VALUES(?,?,?)',(digest(complete),m['CaptureRunId'],canonical(complete).decode()));state.evidence('retention_release_completed',complete)
    state.db.execute("UPDATE archives SET status='VALIDATED_C_RELEASED' WHERE run_id=?",(m['CaptureRunId'],))
    return complete
