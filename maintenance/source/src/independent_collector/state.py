"""Only collector-owned job metadata; never opens a Capture or trading DB."""
import sqlite3,json,time
from pathlib import Path
from contextlib import contextmanager
from .common import canonical,stamp,atomic,digest
from .item_reviews import DATA_HOLD, effective_history_review, isolate, isolate_failed_ticks, item_reviews
STATES={'PENDING','DOWNLOADING','VALIDATED','PARTIAL','FAILED','NOT_AVAILABLE','NOT_APPLICABLE','UNKNOWN'}
WORK_KEY_SQL = """CASE WHEN d.minute_plan IS NOT NULL THEN 'minute:' || d.minute_plan
    WHEN g.gap_id IS NOT NULL THEN 'range:' || g.gap_id ELSE 'all_day:' || r.product || ':' || r.day END"""
HISTORY_JOINS = """FROM requests r LEFT JOIN history_dispatch d ON d.request_id=r.id
    LEFT JOIN gap_repair_requests g ON g.request_id=r.id"""


def history_work_key(day, *, product='TMF', repair=None, minute=None):
    if minute:
        return 'minute:' + canonical(minute).decode()
    if repair:
        return 'range:' + repair['id']
    return 'all_day:' + product + ':' + day


class State:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.path,isolation_level=None);self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS jobs(product TEXT,day TEXT,status TEXT,acquired INTEGER DEFAULT 0,attempts INTEGER DEFAULT 0,next_retry REAL DEFAULT 0,reason TEXT,manifest TEXT,PRIMARY KEY(product,day));
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,product TEXT,day TEXT,cycle TEXT,at REAL,reserved_bytes INTEGER,state TEXT,usage_before TEXT,usage_after TEXT,reason TEXT);
        CREATE TABLE IF NOT EXISTS history_dispatch(request_id TEXT PRIMARY KEY REFERENCES requests(id),
            method TEXT NOT NULL, market_day TEXT, dispatched_at REAL, minute_plan TEXT);
        CREATE TABLE IF NOT EXISTS publication(id TEXT PRIMARY KEY,day TEXT,state TEXT,manifest TEXT);
        CREATE TABLE IF NOT EXISTS history_budget_observations(
            request_id TEXT PRIMARY KEY REFERENCES requests(id),completed_at REAL NOT NULL,
            origin TEXT NOT NULL,failure_sha256 TEXT,release_record TEXT);
        CREATE TABLE IF NOT EXISTS leases(id TEXT PRIMARY KEY,state TEXT,at TEXT);
        CREATE TABLE IF NOT EXISTS control(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS evidence(at TEXT,kind TEXT,value TEXT);
        CREATE TABLE IF NOT EXISTS archives(run_id TEXT PRIMARY KEY,db_path TEXT,closure TEXT,status TEXT,manifest TEXT);
        CREATE TABLE IF NOT EXISTS gap_repair_requests(request_id TEXT PRIMARY KEY,gap_id TEXT NOT NULL,plan TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS capture_coverage_index(scope TEXT PRIMARY KEY,observed_at TEXT NOT NULL,record TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS capture_coverage_observed ON capture_coverage_index(observed_at);
        CREATE INDEX IF NOT EXISTS archives_by_status ON archives(status);
        CREATE TABLE IF NOT EXISTS legacy_observations(day TEXT PRIMARY KEY,manifest TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history_review_decisions(id TEXT PRIMARY KEY,request_id TEXT NOT NULL,hold_sha TEXT NOT NULL,record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history_item_reviews(request_id TEXT PRIMARY KEY REFERENCES requests(id), record TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS history_item_no_update BEFORE UPDATE ON history_item_reviews BEGIN SELECT RAISE(ABORT,'history item reviews append only'); END;
        CREATE TRIGGER IF NOT EXISTS history_item_no_delete BEFORE DELETE ON history_item_reviews BEGIN SELECT RAISE(ABORT,'history item reviews append only'); END;
        CREATE TABLE IF NOT EXISTS session_owners(run_id TEXT PRIMARY KEY,record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS session_invalidations(id TEXT PRIMARY KEY,lease_id TEXT NOT NULL,lease_sha TEXT NOT NULL,record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS policy_events(id TEXT PRIMARY KEY,policy_id TEXT NOT NULL,record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS calendar_review_decisions(id TEXT PRIMARY KEY,notice_id TEXT NOT NULL,hold_sha TEXT NOT NULL,record TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS calendar_review_no_update BEFORE UPDATE ON calendar_review_decisions BEGIN SELECT RAISE(ABORT,'calendar reviews append only'); END;
        CREATE TRIGGER IF NOT EXISTS calendar_review_no_delete BEFORE DELETE ON calendar_review_decisions BEGIN SELECT RAISE(ABORT,'calendar reviews append only'); END;
        CREATE TABLE IF NOT EXISTS retention_actions(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,record TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS retention_action_phase ON retention_actions(json_extract(record,'$.phase'));
        CREATE INDEX IF NOT EXISTS retention_action_plan ON retention_actions(json_extract(record,'$.PlannedActionId'));
        CREATE TRIGGER IF NOT EXISTS session_owner_no_update BEFORE UPDATE ON session_owners BEGIN SELECT RAISE(ABORT,'owners append only'); END;
        CREATE TRIGGER IF NOT EXISTS session_owner_no_delete BEFORE DELETE ON session_owners BEGIN SELECT RAISE(ABORT,'owners append only'); END;
        CREATE TRIGGER IF NOT EXISTS session_invalidation_no_update BEFORE UPDATE ON session_invalidations BEGIN SELECT RAISE(ABORT,'invalidations append only'); END;
        CREATE TRIGGER IF NOT EXISTS session_invalidation_no_delete BEFORE DELETE ON session_invalidations BEGIN SELECT RAISE(ABORT,'invalidations append only'); END;
        CREATE TRIGGER IF NOT EXISTS policy_event_no_update BEFORE UPDATE ON policy_events BEGIN SELECT RAISE(ABORT,'policy events append only'); END;
        CREATE TRIGGER IF NOT EXISTS policy_event_no_delete BEFORE DELETE ON policy_events BEGIN SELECT RAISE(ABORT,'policy events append only'); END;
        CREATE TRIGGER IF NOT EXISTS retention_action_no_update BEFORE UPDATE ON retention_actions BEGIN SELECT RAISE(ABORT,'retention actions append only'); END;
        CREATE TRIGGER IF NOT EXISTS retention_action_no_delete BEFORE DELETE ON retention_actions BEGIN SELECT RAISE(ABORT,'retention actions append only'); END;
        CREATE INDEX IF NOT EXISTS history_review_binding ON history_review_decisions(request_id,hold_sha);
        CREATE TRIGGER IF NOT EXISTS history_review_no_update BEFORE UPDATE ON history_review_decisions BEGIN SELECT RAISE(ABORT,'review decisions are append only'); END;
        CREATE TRIGGER IF NOT EXISTS history_review_no_delete BEFORE DELETE ON history_review_decisions BEGIN SELECT RAISE(ABORT,'review decisions are append only'); END;
        ''')
        self.migrate_history_dispatch()
        from .dashboard_revision import install
        with self.transaction():
            install(self.db)
        # Older COMMITTED rows lack a commit clock. Use the time we verified
        # completion, before opening the Owner. Never backdate to DownloadedAt.
        self._observe_completed()
        with self.transaction():self._observe_local_loss()

    def _observe_local_loss(self,request_id=None):
        """The SDK answered, then local work failed and published nothing. Its traffic is
        already in the account counter, so the next valid usage sample may end the hold.
        The work claim stays: this never makes a request eligible for another dispatch."""
        rows=self.db.execute("""SELECT r.id,r.day,r.reason,d.response_at FROM requests r
            JOIN history_dispatch d ON d.request_id=r.id
            WHERE r.state='FAILED' AND d.dispatched_at IS NOT NULL AND d.sdk_entered_at IS NOT NULL
              AND d.response_at IS NOT NULL AND (? IS NULL OR r.id=?)
              AND NOT EXISTS(SELECT 1 FROM publication WHERE id=r.id)
              AND NOT EXISTS(SELECT 1 FROM history_budget_observations WHERE request_id=r.id)""",(request_id,request_id)).fetchall()
        for row in rows:
            record=dict(row,data_preserved='UNVERIFIED',redownload=False)
            self.db.execute('INSERT INTO history_budget_observations(request_id,completed_at,origin,failure_sha256) VALUES(?,?,?,?)',
                            (row['id'],time.time(),'local_failure_without_receipt',digest(record)))
            self.evidence('history_local_loss_settled',record)

    def _observe_completed(self,request_id=None):
        where=' AND r.id=?' if request_id is not None else ''
        args=(time.time(),'publication_commit' if where else 'existing_publication')
        self.db.execute("""INSERT INTO history_budget_observations(request_id,completed_at,origin)
            SELECT r.id,?,? FROM requests r JOIN history_dispatch d ON d.request_id=r.id
            JOIN publication p ON p.id=r.id AND p.day=r.day
            WHERE p.state='COMMITTED' AND r.state IN ('VALIDATED','PARTIAL','FAILED')
              AND d.dispatched_at IS NOT NULL AND d.sdk_entered_at IS NOT NULL AND d.response_at IS NOT NULL
              AND json_extract(p.manifest,'$.fetched_at')=d.response_at
              AND json_extract(p.manifest,'$.request_id')=r.id
              AND json_extract(p.manifest,'$.OfficialTradingDate')=r.day
              AND json_extract(p.manifest,'$.requested_date')=r.day
              AND json_extract(p.manifest,'$.ValidationStatus') IN ('VALIDATED','PARTIAL')
              AND (r.state!='FAILED' OR json_extract(p.manifest,'$.ValidationStatus')='PARTIAL')
              AND NOT EXISTS (SELECT 1 FROM history_budget_observations b WHERE b.request_id=r.id)"""
            +where, args+(request_id,) if where else args)

    def release_observed(self,rows,cycle,usage,started_at,observed_at,now):
        # The caller supplies one qualified Owner observation. Initial usage
        # before local completion (including a call spanning commit) cannot pay it down.
        pending=[r for r in rows if r['budget_completed_at'] is not None and not r['budget_released']
                 and r['budget_completed_at']<started_at and r['state'] in ('VALIDATED','PARTIAL','FAILED')
                 and (r['publication_state']=='COMMITTED' or
                      (r['state']=='FAILED' and r['publication_state'] is None and r['budget_failure_sha256']))
                 and r['response_at'] and r['sdk_entered_at'] is not None
                 and r['dispatch_at'] is not None]
        if not pending:return
        with self.transaction():
            for r in pending:
                receipt=dict(request_id=r['id'],estimated_bytes=r['reserved_bytes'],request_cycle=r['cycle'],
                    completion_observed_at=r['budget_completed_at'],origin=r['budget_origin'],failure_sha256=r['budget_failure_sha256'],
                    usage_cycle=cycle,usage_started_at=started_at,usage_observed_at=observed_at,usage=usage,
                    released_at=now,reason='released_by_usage_policy',policy_version='post_completion_usage_v1',
                    per_request_settlement_proven=False)
                self.db.execute("""UPDATE history_budget_observations SET release_record=?
                    WHERE request_id=? AND release_record IS NULL""",(canonical(receipt).decode(),r['id']))
        for r in pending:r['budget_released']=1

    def migrate_history_dispatch(self):
        with self.transaction():
            columns={r['name'] for r in self.db.execute('PRAGMA table_info(history_dispatch)')}
            for name, datatype in (('work_key','TEXT'),('local_retry_at','REAL'),('sdk_entered_at','REAL'),
                                   ('response_at','TEXT'),('local_diagnostic','TEXT'),('resource_snapshot','TEXT')):
                if name not in columns:
                    self.db.execute(f'ALTER TABLE history_dispatch ADD COLUMN {name} {datatype}')
            self.db.execute('DROP INDEX IF EXISTS history_minute_once')
            if any(r['origin']=='u' for r in self.db.execute('PRAGMA index_list(gap_repair_requests)')):
                self.db.execute('ALTER TABLE gap_repair_requests RENAME TO gap_repair_requests_previous')
                self.db.execute('CREATE TABLE gap_repair_requests(request_id TEXT PRIMARY KEY,gap_id TEXT NOT NULL,plan TEXT NOT NULL)')
                self.db.execute('INSERT INTO gap_repair_requests SELECT request_id,gap_id,plan FROM gap_repair_requests_previous')
                self.db.execute('DROP TABLE gap_repair_requests_previous')
            self.db.execute('CREATE INDEX IF NOT EXISTS history_gap_attempts ON gap_repair_requests(gap_id)')
            self.db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS history_work_claim ON history_dispatch(work_key)
                WHERE work_key IS NOT NULL AND local_retry_at IS NULL''')
            if not self.db.execute("SELECT 1 FROM control WHERE key='history_dispatch_schema_r026'").fetchone():
                stranded=self.db.execute("""SELECT j.day,j.attempts,j.next_retry,j.reason,count(*) local_refusals
                    FROM jobs j JOIN requests r ON (j.product,j.day)=(r.product,r.day)
                    JOIN history_dispatch d ON d.request_id=r.id LEFT JOIN gap_repair_requests g ON g.request_id=r.id
                    WHERE j.product='TMF' AND j.status='FAILED' AND j.acquired=0 AND j.manifest IS NULL
                        AND r.state='NOT_DISPATCHED' AND d.method='ticks' AND d.dispatched_at IS NULL
                        AND d.sdk_entered_at IS NULL AND d.response_at IS NULL AND d.minute_plan IS NULL AND g.request_id IS NULL
                        AND NOT EXISTS (SELECT 1 FROM requests other LEFT JOIN history_dispatch proof ON proof.request_id=other.id
                            LEFT JOIN gap_repair_requests scoped ON scoped.request_id=other.id
                            WHERE (other.product,other.day)=(j.product,j.day) AND proof.minute_plan IS NULL
                                AND scoped.request_id IS NULL AND (other.state!='NOT_DISPATCHED' OR proof.request_id IS NULL
                                    OR proof.dispatched_at IS NOT NULL OR proof.sdk_entered_at IS NOT NULL OR proof.response_at IS NOT NULL))
                    GROUP BY j.day HAVING j.attempts=count(*)""").fetchall()
                for job in stranded:
                    self.db.execute("""UPDATE jobs SET status='PENDING',attempts=0,next_retry=0,reason=NULL
                        WHERE product='TMF' AND day=?""",(job['day'],))
                    self.evidence('history_legacy_local_attempts_reclassified',dict(job))
                self.db.execute("INSERT INTO control VALUES('history_dispatch_schema_r026',?)",(stamp(),))
            hold=self.history_review_original()
            if (hold and hold.get('reason')==DATA_HOLD and hold.get('reference')
                    and not self.db.execute("SELECT 1 FROM history_item_reviews WHERE request_id=?",(hold['reference'],)).fetchone()
                    and self.history_review()):
                isolate(self.db,hold['reference'],hold)
    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:yield;self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
    def jobs(self):return [dict(r,generation='hist_v2') for r in self.db.execute('SELECT * FROM jobs ORDER BY day')]
    def legacy_jobs(self):
        from .inventory import inventory_jobs
        return inventory_jobs({'SchemaVersion':'legacy_inventory_v1','observations':[json.loads(r['manifest']) for r in self.db.execute('SELECT manifest FROM legacy_observations ORDER BY day')]})
    def history_review_original(self):
        r=self.db.execute("SELECT value FROM control WHERE key='history_review_required'").fetchone()
        return json.loads(r[0]) if r else None
    def history_review(self):
        return effective_history_review(self.db,self.history_review_original())[0]
    def history_item_reviews(self,limit=None):
        return item_reviews(self.db,limit)
    def _append_boundary_review(self,m,classification,reviewer_sha=None,manifest_sha=None):
        from .boundary import decision,effective
        from .common import file_sha
        original=self.history_review_original()
        if not original or original.get('reference')!=m['request_id']:raise ValueError('review_active_hold_binding_mismatch')
        if self.db.execute("SELECT 1 FROM requests WHERE state IN ('INFLIGHT','UNKNOWN') LIMIT 1").fetchone():raise ValueError('review_unknown_or_inflight_request')
        req=self.db.execute("SELECT * FROM requests WHERE id=? AND state='VALIDATED'",(m['request_id'],)).fetchone()
        pub=self.db.execute("SELECT manifest FROM publication WHERE id=? AND state='COMMITTED'",(m['request_id'],)).fetchone()
        if not req or not pub or json.loads(pub[0])!=m:raise ValueError('review_published_request_binding_mismatch')
        for text in (req['usage_before'],req['usage_after']):
            usage=json.loads(text or '{}')
            if any(type(usage.get(k)) is not int or usage[k]<0 for k in ('connections','bytes','limit_bytes','remaining_bytes')) or usage['connections']>5 or usage['limit_bytes']<1 or usage['bytes']+usage['remaining_bytes']>usage['limit_bytes']:raise ValueError('review_original_usage_unknown_or_invalid')
        before=json.loads(req['usage_before']);after=json.loads(req['usage_after'])
        if after['bytes']<before['bytes'] or after['connections']!=before['connections'] or after['limit_bytes']!=before['limit_bytes']:raise ValueError('review_usage_reset_or_inconsistency')
        remaining,existing=effective(self.db,original)
        if remaining is None and existing and existing.get('OriginalPublicationManifestDigest')==digest(m) and existing.get('AllowsSubsequentHistoricalJobs') is True:return existing
        manifest_path=Path(m['final'])/'manifest.json'
        actual_sha=file_sha(manifest_path)
        if manifest_sha and manifest_sha!=actual_sha:raise ValueError('review_manifest_changed')
        if json.loads(manifest_path.read_text(encoding='utf-8-sig'))!=m:raise ValueError('review_disk_manifest_binding_mismatch')
        value=decision(m,classification,original,actual_sha,reviewer_sha or m.get('SourceSHA256'))
        path=self.path.parent/'review_decisions'/('review_'+value['DecisionId']+'.json')
        if path.exists():
            if json.loads(path.read_text(encoding='utf-8-sig'))!=value:raise ValueError('review_sidecar_conflict')
        else:atomic(path,value)
        self.db.execute('INSERT INTO history_review_decisions VALUES(?,?,?,?)',(value['DecisionId'],m['request_id'],digest(original),canonical(value).decode()))
        self.evidence('history_boundary_review_applied',{'DecisionId':value['DecisionId'],'RequestId':m['request_id'],'sidecar':str(path),'original_hold_preserved':True})
        return value
    def apply_boundary_review(self,m,classification,reviewer_sha,manifest_sha):
        with self.transaction():
            if self.session_blockers():raise ValueError('offline_review_requires_closed_collector_leases_or_audited_invalidation')
            return self._append_boundary_review(m,classification,reviewer_sha,manifest_sha)
    def _hold(self,reason,reference):
        self.db.execute("INSERT OR REPLACE INTO control VALUES('history_review_required',?)",(canonical({'reason':reason,'reference':reference,'at':stamp()}).decode(),))
    def ensure(self,day):self.db.execute("INSERT OR IGNORE INTO jobs(product,day,status) VALUES('TMF',?,'PENDING')",(day,))
    def imported(self,day,manifest):
        if manifest.get('DatasetGeneration')!='legacy_v1' or manifest.get('OfficialTradingDate')!=day:raise ValueError('qualified_legacy_day_binding_required')
        previous=self.db.execute('SELECT manifest FROM legacy_observations WHERE day=?',(day,)).fetchone()
        encoded=canonical(manifest).decode()
        # Unchanged inventory already belongs to this day. Avoid replacing
        # identical rows and invalidating the Dashboard during startup.
        if previous and previous[0]==encoded:return
        if previous and json.loads(previous[0]).get('TradeObserved') and not manifest.get('TradeObserved'):
            self.evidence('legacy_zero_metadata_did_not_erase_observation',{'day':day});return
        self.db.execute('INSERT OR REPLACE INTO legacy_observations VALUES(?,?)',(day,encoded))
    def recover(self):
        with self.transaction():
            self.db.execute("UPDATE jobs SET status='UNKNOWN',reason='interrupted_request_no_automatic_retry' WHERE status='DOWNLOADING'")
            self.db.execute("UPDATE requests SET state='UNKNOWN',reason='process_interrupted_completion_unconfirmed' WHERE state='INFLIGHT'")
            self.db.execute("UPDATE archives SET status='PENDING' WHERE status='PROCESSING'")
    def evidence(self,kind,value):self.db.execute('INSERT INTO evidence VALUES(?,?,?)',(stamp(),kind,canonical(value).decode()))
    def session_blockers(self):
        result=[]
        for row in self.db.execute("SELECT * FROM leases WHERE state!='CLOSED'"):
            lease=dict(row);record=self.db.execute('SELECT record FROM session_invalidations WHERE lease_id=? AND lease_sha=?',(lease['id'],digest(lease))).fetchone()
            if record:
                value=json.loads(record[0])
                if value.get('DecisionId')==digest({k:v for k,v in value.items() if k!='DecisionId'}) and value.get('OriginalLeaseSHA256')==digest(lease) and value.get('OriginalLeaseStateUnchanged') is True:continue
            result.append(lease)
        return result
    def append_session_invalidation(self,value):
        with self.transaction():
            lease=self.db.execute('SELECT * FROM leases WHERE id=?',(value['LeaseId'],)).fetchone()
            if not lease or digest(dict(lease))!=value['OriginalLeaseSHA256'] or value['DecisionId']!=digest({k:v for k,v in value.items() if k!='DecisionId'}):raise ValueError('invalidation_binding_changed')
            self.db.execute('INSERT OR IGNORE INTO session_invalidations VALUES(?,?,?,?)',(value['DecisionId'],value['LeaseId'],value['OriginalLeaseSHA256'],canonical(value).decode()))
            self.evidence('session_invalidation_decision',value)
    def register_owner(self,value):
        self.db.execute('INSERT INTO session_owners VALUES(?,?)',(value['run_id'],canonical(value).decode()))
    def lease(self,run,allow_invalidation=False):
        with self.transaction():
            blocked=self.session_blockers() if allow_invalidation else self.db.execute("SELECT 1 FROM leases WHERE state!='CLOSED' LIMIT 1").fetchone()
            if blocked:raise RuntimeError('unresolved_session_lease_no_replacement_login')
            self.db.execute("INSERT INTO leases VALUES(?,'LOGIN_PENDING',?)",(run,stamp()))
    def lease_state(self,run,state):self.db.execute('UPDATE leases SET state=?,at=? WHERE id=?',(state,stamp(),run))
    def history_requests(self):
        rows=self.db.execute(f"""SELECT r.*, d.method dispatch_method,
              d.market_day, d.dispatched_at dispatch_at, d.minute_plan, g.gap_id repair_id, g.plan repair_plan,
              {WORK_KEY_SQL} work_key, d.local_retry_at, d.sdk_entered_at, d.response_at, d.local_diagnostic,
              d.resource_snapshot, p.state publication_state,
              b.completed_at budget_completed_at,b.origin budget_origin,b.release_record IS NOT NULL budget_released,
              b.failure_sha256 budget_failure_sha256,
              CASE WHEN p.state='COMMITTED' THEN json_extract(p.manifest,'$.DownloadedAt') END success_at,
              CASE WHEN p.state='COMMITTED' THEN json_extract(p.manifest,'$.files."raw.json.zst".bytes') END published_raw_zstd_bytes,
              CASE WHEN p.state='COMMITTED' THEN json_extract(p.manifest,'$.ValidationStatus') END validation_status,
              CASE WHEN p.state='COMMITTED' THEN json_extract(p.manifest,'$.SourceCompleteness') END source_completeness,
              CASE WHEN p.state='COMMITTED' THEN json_type(p.manifest,'$.ContractVerified') END contract_verified,
              json_extract(i.record,'$.reason') review_reason,
              CASE WHEN p.state='COMMITTED' AND r.product!='TMF' THEN json_extract(p.manifest,'$.SessionRows') END session_rows,
              CASE WHEN p.state='COMMITTED' AND r.product!='TMF' THEN json_extract(p.manifest,'$.UnassignedRows','$.ReviewReasons') END review_detail,
              CASE WHEN p.state='COMMITTED' AND r.product!='TMF' THEN json_extract(p.manifest,'$.HistoricalCloseBoundaryReview.Reason') END close_reason,
              CASE WHEN p.state='COMMITTED' AND r.product!='TMF' THEN json_array_length(p.manifest,'$.HistoricalCloseBoundaryReview.BoundaryExceptions') END close_rows
            {HISTORY_JOINS}
            LEFT JOIN history_item_reviews i ON i.request_id=r.id
            LEFT JOIN history_budget_observations b ON b.request_id=r.id
            LEFT JOIN publication p ON p.id=r.id ORDER BY r.at""")
        return [dict(row,contract_verified={'false':False,'true':True}.get(row['contract_verified'])) for row in rows]
    def reserve(self,r,day,cycle,reserved,usage,now,*,repair=None,method=None,minute=None,product='TMF'):
        with self.transaction():
            if self.db.execute("SELECT 1 FROM requests WHERE state IN ('INFLIGHT','UNKNOWN') LIMIT 1").fetchone():raise RuntimeError('history_inflight_or_unknown')
            key=history_work_key(day,product=product,repair=repair,minute=minute)
            if method and self.db.execute(f"""SELECT 1 {HISTORY_JOINS} WHERE ({WORK_KEY_SQL})=?
                AND (r.state!='NOT_DISPATCHED' OR d.request_id IS NULL OR d.dispatched_at IS NOT NULL
                    OR d.sdk_entered_at IS NOT NULL OR d.response_at IS NOT NULL OR COALESCE(d.local_retry_at,0)>?) LIMIT 1""",(key,now)).fetchone():
                raise RuntimeError('history_work_already_claimed_or_waiting')
            if repair and not method and self.db.execute('SELECT 1 FROM gap_repair_requests WHERE gap_id=?',(repair['id'],)).fetchone():
                raise sqlite3.IntegrityError('history_gap_already_claimed')
            self.db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?)',(r,product,day,cycle,now,reserved,'INFLIGHT',canonical(usage).decode(),None,None))
            if method:
                self.db.execute('INSERT INTO history_dispatch(request_id,method,minute_plan,work_key) VALUES(?,?,?,?)',
                                (r,method,canonical(minute).decode() if minute else None,key))
            if repair:
                self.db.execute('INSERT INTO gap_repair_requests VALUES(?,?,?)',(r,repair['id'],canonical(repair).decode()))
            elif not minute and product=='TMF':  # jobs is the TMF day ledger. MTX days live in requests.
                self.ensure(day)
                if not method:
                    self.db.execute("UPDATE jobs SET status='DOWNLOADING',attempts=attempts+1 WHERE product='TMF' AND day=?",(day,))

    def not_dispatched(self,r,reason,retry_at,diagnostic):
        with self.transaction():
            result=self.db.execute("""UPDATE history_dispatch SET local_retry_at=?,local_diagnostic=?
                WHERE request_id=? AND dispatched_at IS NULL AND sdk_entered_at IS NULL AND response_at IS NULL AND local_retry_at IS NULL
                AND EXISTS (SELECT 1 FROM requests WHERE id=? AND state='INFLIGHT')""",
                (retry_at,canonical(diagnostic).decode(),r,r))
            if result.rowcount!=1:
                return False
            self.db.execute("UPDATE requests SET state='NOT_DISPATCHED',reason=? WHERE id=?",(reason,r))
            self.evidence('history_not_dispatched',{'request_id':r,'reason':reason,**diagnostic})
            return True

    @staticmethod
    def fence_history(path,r,at,market_day,whole_day,resource_snapshot=None):
        from contextlib import closing
        with closing(sqlite3.connect(path,timeout=.25,isolation_level=None)) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            result=db.execute("""UPDATE history_dispatch SET dispatched_at=?,market_day=?,resource_snapshot=?
                WHERE request_id=? AND dispatched_at IS NULL AND local_retry_at IS NULL
                AND EXISTS (SELECT 1 FROM requests WHERE id=? AND state='INFLIGHT')""",
                (at,market_day,canonical(resource_snapshot).decode() if resource_snapshot is not None else None,r,r))
            if result.rowcount!=1:
                raise RuntimeError('history_dispatch_already_recorded')
            if whole_day:
                db.execute("""UPDATE jobs SET status='DOWNLOADING',attempts=attempts+1
                    WHERE (product,day)=(SELECT product,day FROM requests WHERE id=?)""",(r,))
            db.commit()

    def observe_history_sdk(self,r,entry_at,response_at=None):
        self.db.execute("""UPDATE history_dispatch
            SET sdk_entered_at=COALESCE(sdk_entered_at,?),response_at=COALESCE(response_at,?)
            WHERE request_id=? AND dispatched_at IS NOT NULL""",(entry_at,response_at,r))
    def fail(self,r,reason,now,backoff,retries,unknown=False,review=None,failure_manifest=None,*,verified_failure=None):
        row=self.db.execute('SELECT product,day,state FROM requests WHERE id=?',(r,)).fetchone();day=row['day']
        # A matching terminal validation failure is budget evidence only. A
        # PREPARED publication or an unknown SDK call stays blocked.
        def completed_failure():
            if unknown or not failure_manifest or failure_manifest.get('status')!='FAILED':return
            request=failure_manifest.get('request',{})
            if request.get('request_id')!=r or request.get('requested_date')!=day:return
            self.db.execute("""INSERT INTO history_budget_observations(request_id,completed_at,origin,failure_sha256)
                SELECT d.request_id,?,'local_failure_receipt',? FROM history_dispatch d
                WHERE d.request_id=? AND d.dispatched_at IS NOT NULL AND d.sdk_entered_at IS NOT NULL
                  AND d.response_at=? AND NOT EXISTS(SELECT 1 FROM publication WHERE id=d.request_id)
                  AND NOT EXISTS(SELECT 1 FROM history_budget_observations WHERE request_id=d.request_id)""",
                (time.time(),digest(failure_manifest),r,request.get('fetched_at')))
        def settle():
            completed_failure()
            self._observe_local_loss(r)
        if self.db.execute("SELECT 1 FROM history_dispatch WHERE request_id=? AND method='kbars'",(r,)).fetchone():
            with self.transaction():
                self.db.execute('UPDATE requests SET state=?,reason=? WHERE id=?',('UNKNOWN' if unknown else 'FAILED',reason,r))
                settle()
            return
        if self.db.execute('SELECT 1 FROM gap_repair_requests WHERE request_id=?',(r,)).fetchone():
            with self.transaction():
                self.db.execute('UPDATE requests SET state=?,reason=? WHERE id=?',('UNKNOWN' if unknown else 'FAILED',reason,r))
                self.evidence('gap_repair_unclosed',{'request_id':r,'reason':reason,'review':review,'failure_manifest':failure_manifest})
                settle()
            return
        if row['product']!='TMF':
            # One MTX date fails alone: no TMF day, no hold on other history, no second request.
            unknown=unknown or row['state']=='UNKNOWN'
            with self.transaction():
                if row['state']!='UNKNOWN':
                    self.db.execute('UPDATE requests SET state=?,reason=? WHERE id=?',('UNKNOWN' if unknown else 'FAILED',reason,r))
                self.evidence('mtx_history_unfinished',{'request_id':r,'day':day,'reason':reason,'review':review,
                    'detail':(failure_manifest or {}).get('reason'),'redownload':False})
                settle()
            return not unknown
        with self.transaction():
            job=self.db.execute("SELECT attempts,status,acquired FROM jobs WHERE product='TMF' AND day=?",(day,)).fetchone()
            attempts=job['attempts']
            prior=self.db.execute('SELECT state FROM requests WHERE id=?',(r,)).fetchone()[0]
            if prior=='FAILED' and verified_failure:
                item=self.db.execute('SELECT record FROM history_item_reviews WHERE request_id=?',(r,)).fetchone()
                if item and json.loads(item[0])['manifest_sha256']==verified_failure==digest(failure_manifest):
                    return True
                raise ValueError('history_failure_receipt_conflict')
            if prior=='UNKNOWN':
                # A late invalid payload is evidence, not resolution of an earlier timeout.
                unknown=True
            else:
                self.db.execute('UPDATE requests SET state=?,reason=? WHERE id=?',('UNKNOWN' if unknown else 'FAILED',reason,r))
                self.db.execute("UPDATE jobs SET status=?,reason=?,next_retry=? WHERE product='TMF' AND day=?",('UNKNOWN' if unknown else 'FAILED',reason,now+backoff*2**max(0,attempts-1) if attempts<=retries else 1e30,day))
            if failure_manifest:self.db.execute("UPDATE jobs SET manifest=? WHERE product='TMF' AND day=? AND acquired=0",(canonical(failure_manifest).decode(),day))
            settle()
            if (verified_failure and not unknown and prior=='INFLIGHT' and job['status']=='DOWNLOADING'
                    and not job['acquired'] and isolate_failed_ticks(self.db,r,failure_manifest,verified_failure)):
                self.evidence('history_failed_response_scoped',dict(request_id=r,scope='request',day=day,
                    reason=failure_manifest['reason'],manifest_sha256=verified_failure,publication=False,redownload=False))
                return True
            if review and not self.history_review():self._hold(review,r)
    def staged(self,r,day,manifest):
        self.db.execute("INSERT INTO publication VALUES(?,?,'PREPARED',?)",(r,day,canonical(manifest).decode()))
    def commit_publication(self,r,usage):
        with self.transaction():
            row=self.db.execute("""SELECT p.day,p.manifest,r.product,r.state,r.usage_after,d.dispatched_at,
                                  d.sdk_entered_at,d.response_at
                FROM publication p JOIN requests r ON r.id=p.id AND r.day=p.day
                LEFT JOIN history_dispatch d ON d.request_id=r.id
                WHERE p.id=? AND p.state='PREPARED' AND r.state IN ('INFLIGHT','UNKNOWN')""",(r,)).fetchone()
            if not row:raise ValueError('history_publication_not_prepared')
            m=json.loads(row['manifest'])
            if row['state']=='UNKNOWN':
                # Crash recovery may verify the files, but files alone cannot resolve an unknown dispatch.
                if (row['dispatched_at'] is None or row['sdk_entered_at'] is None or not row['response_at']
                        or m.get('fetched_at')!=row['response_at'] or m.get('request_id')!=r
                        or m.get('requested_date')!=row['day'] or m.get('OfficialTradingDate')!=row['day']):
                    raise ValueError('history_publication_dispatch_unconfirmed')
                if row['usage_after']:usage=json.loads(row['usage_after'])
            if m.get('MinuteBarPlan'):
                saved=self.db.execute("SELECT minute_plan FROM history_dispatch WHERE request_id=? AND method='kbars'",(r,)).fetchone()
                if not saved or json.loads(saved[0])!=m['MinuteBarPlan'] or m['request_id']!=r:
                    raise ValueError('minute_publication_identity')
                self.db.execute("UPDATE publication SET state='COMMITTED' WHERE id=?",(r,))
                self.db.execute('UPDATE requests SET state=?,usage_after=?,reason=? WHERE id=?',
                    (m['ValidationStatus'],canonical(usage).decode(),None if m['ValidationStatus']=='VALIDATED' else 'minute_coverage_partial',r))
                if m['ValidationStatus']=='PARTIAL':isolate(self.db,r)
                self._observe_completed(r)
                return
            gap=self.db.execute('SELECT gap_id,plan FROM gap_repair_requests WHERE request_id=?',(r,)).fetchone()
            if gap:
                if m.get('GapRepairPlan')!=json.loads(gap['plan']) or m.get('request_id')!=r:
                    raise ValueError('gap_repair_publication_identity')
                ok=m.get('GapCoverageProof',{}).get('coverage_verified') is True
                self.db.execute("UPDATE publication SET state='COMMITTED' WHERE id=?",(r,))
                self.db.execute('UPDATE requests SET state=?,usage_after=?,reason=? WHERE id=?',
                    ('VALIDATED' if ok else 'FAILED',canonical(usage).decode(),None if ok else 'gap_coverage_review_required',r))
                self.evidence('gap_repair_publication',{'request_id':r,'gap_id':gap['gap_id'],'coverage_verified':ok})
                if m.get('ValidationStatus')=='PARTIAL':isolate(self.db,r)
                self._observe_completed(r)
                return
            self.db.execute("UPDATE publication SET state='COMMITTED' WHERE id=?",(r,))
            self.db.execute('UPDATE requests SET state=?,usage_after=? WHERE id=?',('VALIDATED',canonical(usage).decode(),r))
            if row['product']!='TMF':
                if m.get('Product')!=row['product']:raise ValueError('history_publication_product')
                self._observe_completed(r)
                return
            self.db.execute("UPDATE jobs SET acquired=1,status=?,manifest=?,reason=? WHERE product='TMF' AND day=?",(m['ValidationStatus'],canonical(m).decode(),m.get('FailureReason'),row['day']))
            self._observe_completed(r)
            if m.get('RequiresOperatorReview'):
                if isolate(self.db,r):return
                self._hold(DATA_HOLD,r)
            boundary=m.get('HistoricalCloseBoundaryReview',{})
            if m.get('RequiresOperatorReview') and boundary.get('EligibleNonblockingBoundaryOnly') is True:
                # Original PARTIAL, job, publication, and hold remain; only an append-only data-review decision is added.
                try:self._append_boundary_review(m,boundary)
                except (ValueError,OSError) as error:self.evidence('boundary_review_not_applied',{'request_id':r,'reason':str(error),'original_hold_preserved':True})
    def close(self):self.db.close()

def read_state(path, *, include_review_index=False, include_acquisition=False):
    """No create, migration, checkpoint or SDK side effect from status/plan."""
    p=Path(path)
    if not p.exists():return {'jobs':[],'legacy_observations':[],'history_review':None,'requests':[],'leases':[],'initialized':False}
    if include_review_index:
        from .review_index import index_inputs,build_index,counts_for_hold,project_reviews,current_batch,review_sources
        batch=current_batch()
    db=sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05);db.row_factory=sqlite3.Row
    started=time.perf_counter();db.execute('PRAGMA query_only=ON')
    db.set_progress_handler(lambda: int(time.perf_counter()-started>.05),1000)
    try:
        db.execute('BEGIN')
        if include_review_index:
            review_inputs=index_inputs(db)
            sources=review_sources(db,batch['records'])
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        review=db.execute("SELECT value FROM control WHERE key='history_review_required'").fetchone()
        original=json.loads(review[0]) if review else None
        effective_review,decision=effective_history_review(db,original)
        if include_review_index:
            extra=counts_for_hold(db,effective_review)
        # Do not sort multi-MiB manifests or build review proofs under the SQL deadline.
        job_rows=list(db.execute('SELECT * FROM jobs NOT INDEXED'))
        legacy=list(db.execute('SELECT manifest FROM legacy_observations ORDER BY day')) if 'legacy_observations' in tables else []
        findings=list(db.execute('SELECT record FROM history_item_reviews ORDER BY rowid DESC')) if 'history_item_reviews' in tables else []
        if include_acquisition:
            from .session_quality import native_records
            nights=native_records(db)
            from .joined_night import read_nights
            whole_nights=read_nights(db)
            hcb=list(db.execute('SELECT record FROM history_review_decisions ORDER BY rowid DESC LIMIT 512')) if 'history_review_decisions' in tables else []
        requests=list(db.execute('SELECT * FROM requests ORDER BY at DESC LIMIT 100'))
        leases=list(db.execute('SELECT * FROM leases'))
    finally:db.close()
    items=[json.loads(r[0]) for r in findings]
    if include_review_index:
        index=build_index(review_inputs)
        counts=project_reviews(items,index,len(items),extra,batch=batch,sources=sources,jobs=job_rows,
                               prior={r[0] for r in review_inputs.records or ()} if review_inputs else ())
    return {'jobs':[dict(r,generation='hist_v2') for r in sorted(job_rows,key=lambda r:r['day'])],
        'legacy_observations':[json.loads(r[0]) for r in legacy],
        'history_review':effective_review,'history_review_original':original,'history_review_decision':decision,
        'history_item_reviews':items,
        **({'native_records':nights,'whole_nights':whole_nights,'hcb_reviews':[json.loads(r[0]) for r in hcb]} if include_acquisition else {}),
        **({'review_index':index,'review_counts':counts} if include_review_index else {}),
        'requests':[dict(r) for r in requests],'leases':[dict(r) for r in leases],'initialized':True}
