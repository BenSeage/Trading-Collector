"""Batched append-only SQLite WAL capture with loss, clock, archive and recovery evidence."""
from datetime import datetime,timezone
from pathlib import Path
from collections import deque,defaultdict
import copy,gzip,hashlib,json,os,shutil,sqlite3,time,uuid,traceback
from dataclasses import replace,fields
from .schema import normalize
from .ingress import SOURCE_VERSION,Envelope

def database_binding(path,run_id):
    from ..relocation import capture_path,binding_matches
    path=capture_path(path).resolve()
    if path.parent.name=='shioaji' and path.name=='capture.sqlite3':raise ValueError('legacy V1 database is forbidden')
    if not path.is_file():raise ValueError('explicit existing V2 database required for recovery')
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,isolation_level=None)
    try:
        db.execute('PRAGMA query_only=ON')
        row=db.execute("SELECT details FROM diagnostics WHERE run_id=? AND kind='database_binding' ORDER BY id LIMIT 1",(run_id,)).fetchone()
        if not row:raise ValueError('V2 database binding missing')
        b=json.loads(row[0])
        if not binding_matches(b,path) or b['CaptureRunId']!=run_id or b['SourceVersion']!=SOURCE_VERSION:raise ValueError('database binding mismatch')
        if db.execute('SELECT count(*) FROM runs').fetchone()[0]!=1:raise ValueError('isolated one-run database required')
        if not db.execute('SELECT 1 FROM runs WHERE run_id=? AND mode=?',(run_id,b['Mode'])).fetchone():raise ValueError('database run mismatch')
        return b
    finally:db.close()
def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')
def sha(raw):return hashlib.sha256(raw).hexdigest()
def file_sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def now():return datetime.now(timezone.utc).isoformat()
def atomic_json(path,value):
    path=Path(path);tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.part');tmp.write_bytes(canonical(value))
    # Windows readers/scanners can briefly deny replacement. Never truncate the
    # last good view, and never spin without a bound.
    for attempt in range(8):
        try:os.replace(tmp,path);return
        except PermissionError:
            if attempt==7:raise
            time.sleep(min(.005*2**attempt,.1))
class BatchNotCommitted(RuntimeError):pass
class CommitOutcomeUnknown(RuntimeError):pass

# Ingress freezes all nested values before enqueue. Serialize the same fields
# directly, without a second recursive copy of each immutable quote.
_ENVELOPE_FIELDS=tuple(field.name for field in fields(Envelope))
def envelope_identity(e):return sha(canonical({name:getattr(e,name) for name in _ENVELOPE_FIELDS}))

class CaptureStore:
    clock_sampler = clock_review = None
    def __init__(self,path,run_id,mode,contracts=None,calendar=None,resume=False):
        path=Path(path).resolve()
        if path.parent.name=='shioaji' and path.name=='capture.sqlite3':raise ValueError('legacy V1 database is forbidden')
        if resume:
            bound=database_binding(path,run_id)
            if bound['Mode']!=mode:raise ValueError('recovery mode mismatch')
        else:
            if path.exists():raise ValueError('V2 must use a new independent database')
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb'):pass
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True);self.run_id=run_id;self.mode=mode;self.contracts=contracts or {};self.calendar=calendar
        self.db=sqlite3.connect(self.path,timeout=3,isolation_level=None);self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL');self.db.execute('PRAGMA busy_timeout=3000')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY,mode TEXT NOT NULL,started_at TEXT NOT NULL,closed_at TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,run_id TEXT NOT NULL,seq INTEGER NOT NULL,trading_date TEXT,contract TEXT,kind TEXT NOT NULL,received_at TEXT NOT NULL,exchange_at TEXT,record_json TEXT NOT NULL,prev_hash TEXT NOT NULL,event_hash TEXT NOT NULL,UNIQUE(run_id,seq));
        CREATE INDEX IF NOT EXISTS partition_events ON events(trading_date,contract,kind,id);
        CREATE INDEX IF NOT EXISTS causal_events ON events(run_id,contract,id);
        CREATE TABLE IF NOT EXISTS diagnostics(id INTEGER PRIMARY KEY,run_id TEXT NOT NULL,recorded_at TEXT NOT NULL,kind TEXT NOT NULL,details TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS worker_results(id INTEGER PRIMARY KEY,run_id TEXT NOT NULL,recorded_at TEXT NOT NULL,kind TEXT NOT NULL,details TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append_only_capture'); END;
        CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append_only_capture'); END;
        ''')
        self.db.execute('CREATE TABLE IF NOT EXISTS capture_state(run_id TEXT PRIMARY KEY, state_json TEXT NOT NULL)')
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS callback_entry_identity ON events(run_id,json_extract(record_json,'$.CallbackEntrySequence')) WHERE json_extract(record_json,'$.CallbackEntrySequence') IS NOT NULL")
        if self.db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('SQLite integrity check failed')
        self.previous_unclean=[r[0] for r in self.db.execute('SELECT run_id FROM runs WHERE closed_at IS NULL')]
        exists=self.db.execute('SELECT 1 FROM runs WHERE run_id=?',(run_id,)).fetchone()
        if exists and not resume:raise ValueError('existing run requires explicit recovery')
        if not exists:self.db.execute('INSERT INTO runs VALUES(?,?,?,NULL)',(run_id,mode,now()))
        tip=self.db.execute('SELECT event_hash FROM events ORDER BY id DESC LIMIT 1').fetchone();self.tip=tip[0] if tip else '0'*64
        self.last_sequence=0;self.last_exchange={};self.latest_book={};self.recent={};self.clock_origin=None;self.last_stats=None
        self.last_sqlite_commit_ns=None;self.last_batch_outcome=None
        self.binding=bound if resume else {'DatabaseId':str(uuid.uuid4()),'DatabasePath':str(path),'CaptureRunId':run_id,'Mode':mode,'SourceVersion':SOURCE_VERSION,'CreatedAtUtc':now()}
        if not resume:self.diagnostic('database_binding',self.binding)
        if exists:self._load_checkpoint()
        if self.previous_unclean:self.diagnostic('previous_unclean_shutdown',{'runs':self.previous_unclean,'committed_WAL_rows_recovered':True,'uncommitted_or_memory_queue_tail_not_recoverable':True})
    def diagnostic(self,kind,details):self.db.execute('INSERT INTO diagnostics(run_id,recorded_at,kind,details) VALUES(?,?,?,?)',(self.run_id,now(),kind,canonical(details).decode()))
    def append_batch(self,envelopes):
        self.last_sqlite_commit_ns=None
        if not envelopes:return 0
        if any(e.local_sequence<=0 for e in envelopes):raise ValueError('writer must assign positive local sequences')
        if envelopes[0].local_sequence<=self.last_sequence:
            if self.batch_presence(envelopes)=='PRESENT':self.last_batch_outcome='ALREADY_COMMITTED';return len(envelopes)
            raise ValueError('conflicting or partial previously assigned batch')
        staged=copy.copy(self)
        staged.last_exchange=dict(self.last_exchange);staged.latest_book=dict(self.latest_book)
        staged.recent={k:deque(v,maxlen=512) for k,v in self.recent.items()}
        deferred=[];prepared=[];tip=self.tip
        for e in envelopes:
            if e.run_id!=staged.run_id or e.mode!=staged.mode:raise ValueError('capture run or mode mismatch')
            try:record=normalize(e,staged.contracts,staged.calendar)
            except Exception as error:
                # Preserve the complete receipt even when a new SDK shape cannot be normalized.
                # This raw-only record cannot enter a model or silently repair a label.
                record=normalize(replace(e,raw={},accessors={}),{},None)
                record.update(RawPayload=e.raw,CapturedAccessors=e.accessors,ContractCode=e.raw.get('code') if isinstance(e.raw.get('code'),str) else None)
                record['DataQualityFlags'].append('normalization_failed_raw_only')
                record['NormalizationErrorType']=type(error).__name__
                deferred.append(('normalization_failure',{'sequence':e.local_sequence,'error_type':type(error).__name__,'traceback':traceback.format_exc()}))
            record['EnvelopeIdentitySha256']=envelope_identity(e)
            flags=record['DataQualityFlags'];key=(record['ContractCode'],e.kind)
            if e.local_sequence<=staged.last_sequence:raise ValueError('collector sequence order violated')
            if e.local_sequence!=staged.last_sequence+1:record['CollectorGapBefore']=[staged.last_sequence+1,e.local_sequence-1];flags.append('collector_sequence_gap')
            staged.last_sequence=e.local_sequence
            if staged.clock_origin is None:staged.clock_origin=(e.wall_ns,e.monotonic_ns)
            wall,mono=staged.clock_origin;drift=((e.wall_ns-wall)-(e.monotonic_ns-mono))/1000000;record['WallVsMonotonicDriftMs']=drift
            if staged.clock_sampler is not None:
                staged.clock_review = staged.clock_sampler.review(record,staged.clock_review)
            elif abs(drift)>250:flags.append('wall_clock_step_detected')
            at=record['ExchangeTimestamp']
            if at and key in staged.last_exchange and at<staged.last_exchange[key]:flags.append('exchange_timestamp_out_of_order')
            if at:staged.last_exchange[key]=max(at,staged.last_exchange.get(key,at))
            digest=sha(canonical(record['RawPayload']));record['RawPayloadSha256']=digest;seen=staged.recent.setdefault(key,deque(maxlen=512))
            if digest in seen:flags.append('possible_duplicate_payload_not_dropped')
            seen.append(digest)
            code=record['ContractCode']
            if e.kind=='Tick' and code in staged.latest_book and staged.latest_book[code]['ReceivedWallClockNs']<=record['ReceivedWallClockNs'] and staged.latest_book[code]['MonotonicTimestampNs']<=record['MonotonicTimestampNs']:
                previous=staged.latest_book[code];record['AlignedBidAskLocalSequence']=previous['LocalEventSequence'];record['AlignedBidAskCaptureRunId']=previous['CaptureRunId']
                record['AlignedBidAskReceivedAtUtc']=previous['ReceivedAtUtc'];record['AlignedBidAskAgeMs']=(record['ReceivedWallClockNs']-previous['ReceivedWallClockNs'])/1000000
            if e.kind=='BidAsk' and record['SimTrade'] is not True:staged.latest_book[code]=record
            if e.kind=='Connection' and record['RawPayload'].get('event_code') in [1,2,12,13]:staged.latest_book.clear()
            raw=canonical(record);event_hash=sha(bytes.fromhex(tip)+raw)
            prepared.append((e.run_id,e.local_sequence,record['TradingDate'],code,e.kind,record['ReceivedAtUtc'],at,raw.decode(),tip,event_hash));tip=event_hash
        staged.tip=tip
        try:
            self.db.execute('BEGIN IMMEDIATE')
            self._insert_prepared(prepared)
            self.db.execute('INSERT OR REPLACE INTO capture_state VALUES(?,?)',(self.run_id,canonical(staged._state()).decode()))
            for kind,details in deferred:self.diagnostic(kind,details)
            commit_started=time.perf_counter_ns()
            try:self._commit()
            finally:self.last_sqlite_commit_ns=time.perf_counter_ns()-commit_started
        except Exception as error:
            try:
                if self.db.in_transaction:self.db.execute('ROLLBACK')
                presence=self.batch_presence(envelopes)
            except Exception as resolution_error:
                self.last_batch_outcome='UNKNOWN';raise CommitOutcomeUnknown(type(resolution_error).__name__) from error
            if presence=='PRESENT':
                # The checkpoint proves this exact batch committed, so its window is current.
                self._load_checkpoint(staged.recent);self.last_batch_outcome='COMMITTED_CONFIRMED_AFTER_ERROR';return len(envelopes)
            self.last_batch_outcome='NOT_COMMITTED';raise BatchNotCommitted(type(error).__name__+': '+str(error)) from error
        self._adopt(staged._state(),staged.recent);self.last_batch_outcome='COMMITTED';return len(prepared)

    def _insert_prepared(self,prepared):
        self.db.executemany('INSERT INTO events(run_id,seq,trading_date,contract,kind,received_at,exchange_at,record_json,prev_hash,event_hash) VALUES(?,?,?,?,?,?,?,?,?,?)',prepared)
    def _commit(self):self.db.execute('COMMIT')
    def _state(self):
        return {'last_sequence':self.last_sequence,'tip':self.tip,'last_exchange':[[list(k),v] for k,v in self.last_exchange.items()],
            'latest_book':self.latest_book,'clock_origin':self.clock_origin,
            **({'clock_review':self.clock_review} if self.clock_review else {})}
    def _recent_from_events(self):
        # The duplicate window is derived from committed rows. Rewriting it with every
        # commit made the checkpoint far larger than the events it covered.
        recent={}
        for code,kind in self.db.execute('SELECT DISTINCT contract,kind FROM events').fetchall():
            rows=self.db.execute("SELECT json_extract(record_json,'$.RawPayloadSha256') FROM events WHERE run_id=? AND contract IS ? AND kind=? ORDER BY id DESC LIMIT 512",(self.run_id,code,kind)).fetchall()
            recent[(code,kind)]=deque((r[0] for r in reversed(rows)),maxlen=512)
        return recent
    def _adopt(self,state,recent):
        self.last_sequence=state['last_sequence'];self.tip=state['tip'];self.last_exchange={tuple(k):v for k,v in state['last_exchange']}
        self.latest_book=state['latest_book'];self.recent=recent
        self.clock_review=state.get('clock_review')
        self.clock_origin=tuple(state['clock_origin']) if state['clock_origin'] else None
    def _load_checkpoint(self,recent=None):
        row=self.db.execute('SELECT state_json FROM capture_state WHERE run_id=?',(self.run_id,)).fetchone()
        sql_last=self.db.execute('SELECT max(seq) FROM events WHERE run_id=?',(self.run_id,)).fetchone()[0] or 0
        if row:
            state=json.loads(row[0])
            if state['last_sequence']!=sql_last:raise ValueError('SQL and checkpoint sequence mismatch')
            tip=self.db.execute('SELECT event_hash FROM events ORDER BY id DESC LIMIT 1').fetchone()
            if tip and state['tip']!=tip[0]:raise ValueError('interleaved run recovery blocked')
            self._adopt(state,self._recent_from_events() if recent is None else recent)
        elif sql_last:raise ValueError('pre-v2 or missing state cannot be silently resumed')
    def batch_presence(self,envelopes):
        found=[]
        for e in envelopes:
            row=self.db.execute('SELECT record_json FROM events WHERE run_id=? AND seq=?',(self.run_id,e.local_sequence)).fetchone()
            if row and json.loads(row[0]).get('EnvelopeIdentitySha256')!=envelope_identity(e):raise ValueError('batch identity conflict')
            found.append(row is not None)
        if all(found):return 'PRESENT'
        if any(found):raise ValueError('partial batch requires manual review')
        return 'ABSENT'
    def recovery_binding(self):
        row=self.db.execute('SELECT state_json FROM capture_state WHERE run_id=?',(self.run_id,)).fetchone()
        count=self.db.execute('SELECT count(*) FROM events WHERE run_id=?',(self.run_id,)).fetchone()[0]
        return {**self.binding,'CheckpointSha256':sha(row[0].encode()) if row else None,'CommittedRowsAtEmergency':count,'CheckpointKnown':True}
    def health(self,stats,max_bytes,min_free_bytes):
        if stats!=self.last_stats:
            self.diagnostic('collector_counters',stats);self.last_stats=dict(stats)
        size=sum(p.stat().st_size for p in self.path.parent.glob(self.path.name+'*') if p.is_file());free=shutil.disk_usage(self.path.parent).free
        return {'CaptureRunId':self.run_id,'RawRows':self.db.execute('SELECT count(*) FROM events WHERE run_id=?',(self.run_id,)).fetchone()[0],
            'LastCommittedLocalSequence':self.last_sequence,'DatabaseAndWalBytes':size,'DiskFreeBytes':free,'CapacitySafe':size<max_bytes and free>min_free_bytes,
            'ClockSynchronizationStatus':'UNVERIFIED','ClockMonitor':'wall_vs_monotonic_drift_not_NTP_certification','ExternalArchiveStatus':'UNAVAILABLE',**stats}
    def close(self,clean=True):
        if clean:self.db.execute('UPDATE runs SET closed_at=? WHERE run_id=?',(now(),self.run_id))
        try:self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.Error:pass # Every event is already committed. The host merges the WAL again once readers are gone.
        self.db.close()
def connect_readonly(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=3);db.row_factory=sqlite3.Row;return db
def verify_database(path):
    db=connect_readonly(path);previous='0'*64;counts=defaultdict(int);last={};rows=0
    if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('SQLite integrity failure')
    for r in db.execute('SELECT * FROM events ORDER BY id'):
        record=json.loads(r['record_json']);assert r['prev_hash']==previous and sha(bytes.fromhex(previous)+r['record_json'].encode())==r['event_hash']
        assert record['CaptureRunId']==r['run_id'] and record['LocalEventSequence']==r['seq'] and r['seq']>last.get(r['run_id'],0)
        assert record['AlignedBidAskLocalSequence'] is None or record['AlignedBidAskLocalSequence']<r['seq']
        last[r['run_id']]=r['seq'];previous=r['event_hash'];counts[r['kind']]+=1;rows+=1
    modes=[dict(r) for r in db.execute('SELECT * FROM runs')];db.close();return {'status':'PASSED','rows':rows,'by_kind':dict(counts),'tip':previous,'runs':modes,'hash_chain_is_not_external_timestamp_seal':True}
def backup_database(path,output):
    output=Path(output)
    if output.exists():raise FileExistsError('backup output exists')
    output.parent.mkdir(parents=True,exist_ok=True);tmp=output.with_name(output.name+'.'+uuid.uuid4().hex+'.part')
    source=connect_readonly(path);target=sqlite3.connect(tmp);source.backup(target,pages=512,sleep=.01);target.close();source.close()
    result=verify_database(tmp);os.replace(tmp,output);manifest={'file':str(output),'sha256':file_sha(output),'created_at':now(),'verification':result}
    with output.with_suffix(output.suffix+'.manifest.json').open('xb') as f:f.write(canonical(manifest))
    return manifest
def archive_database(path,folder,after_id=0):
    folder=Path(folder);folder.mkdir(exist_ok=False,parents=True);db=connect_readonly(path);cutoff=db.execute('SELECT max(id) FROM events').fetchone()[0] or 0
    import re
    files=[]
    groups=[tuple(r) for r in db.execute('SELECT DISTINCT trading_date,contract,kind FROM events WHERE id>? AND id<=?',(after_id,cutoff))]
    for date_value,code_value,kind in groups:
        day=date_value or 'unassigned';contract=code_value or 'unassigned'
        if not re.fullmatch(r'[A-Za-z0-9_-]+',day+contract+kind):raise ValueError('unsafe archive partition')
        out=folder/day/contract/kind/'events.jsonl.gz';out.parent.mkdir(parents=True,exist_ok=True)
        count=0
        with out.open('xb') as raw:
            with gzip.GzipFile(fileobj=raw,mode='wb',mtime=0) as z:
                for row in db.execute('SELECT * FROM events WHERE trading_date IS ? AND contract IS ? AND kind=? AND id>? AND id<=? ORDER BY id',(date_value,code_value,kind,after_id,cutoff)):
                    z.write(canonical({'id':row['id'],'prev_hash':row['prev_hash'],'event_hash':row['event_hash'],'record':json.loads(row['record_json'])})+b'\n');count+=1
        files.append({'path':out.relative_to(folder).as_posix(),'rows':count,'sha256':file_sha(out)})
    db.close();manifest={'created_at':now(),'after_id':after_id,'through_id':cutoff,'files':files,'external_WORM':False}
    with (folder/'manifest.json').open('xb') as f:f.write(canonical(manifest))
    return manifest
