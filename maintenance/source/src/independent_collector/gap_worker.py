"""One optional in-process reader. No SDK, Writer waits, or persistent service."""
from concurrent.futures import Future
from pathlib import Path
import json
import threading
import time

from . import night16
from .relocation import capture_path
from .common import atomic, canonical, digest, file_sha, load, stamp
from .gap_coverage import observe, POLICY, published_source_valid, range_proof, requests_for


# A single historical index correction, bound to the R001 readback.
TARGET = ('2026-12-08','day','TMFL6','202612','Tick')
REQUEST = 'e729df4cf3a145ae8f4909647d1c2115'
ORIGINAL = '0070a1538a5a02cb58d2aeaa1ced2fb60d3164f27cffcc3b304492940038462e'
REPAIRED = '6b67fe9458a6d1dcb74f68d7d69563b9ff59266f02c36345b1b0115e1ea5daf7'
MANIFEST = '67c1ad52d231161ff26f272b3d956371c63852b44dc383f487eeb1642834821a'


def verified_range(cfg, row, projected):
    """Run the file and overlap checks on the existing background reader."""
    from .history import _deps
    record=json.loads(row['record'])
    m=json.loads(row['manifest'])
    plan=m['GapRepairPlan']
    proof=m['GapCoverageProof']
    if (digest(m)!=MANIFEST or json.loads(row['plan'])!=plan or row['gap_id']!=plan['id']
            or row['work_key']!='range:'+plan['id'] or row['response_at']!=m['fetched_at']):
        raise ValueError('target_ledger_mismatch')
    fingerprint=digest(record)
    # Already verified and projected. Do not touch the historical volume on later scans or restart.
    if fingerprint==REPAIRED and record in projected:return record,False
    folder=Path(m['final']).resolve()
    if (not folder.is_relative_to(Path(cfg['historical_storage_root']).resolve())
            or file_sha(folder/'manifest.json')!=MANIFEST):
        raise ValueError('target_publication_mismatch')
    source={'kind':'verified_history_range','request_id':REQUEST,'raw_sha256':m['raw_response_sha256'],
            'files':m['files'],'folder':m['final'],'source_rows':proof['source_rows']}
    if not published_source_valid(cfg,source):raise ValueError('target_source_invalid')
    if fingerprint==REPAIRED:return record,False
    if fingerprint!=ORIGINAL or requests_for(record,plan['priority'])!=[plan]:
        raise ValueError('target_original_gap_mismatch')
    zstd=_deps(cfg['dependency_path'])
    with (folder/'raw.json.zst').open('rb') as raw,zstd.ZstdDecompressor().stream_reader(raw) as stream:
        payload=json.loads(stream.read(m['RoundTripVerification']['RawDecodedBytes']+1))
    if range_proof(payload,plan)!=proof:raise ValueError('target_range_unconfirmed')
    record['repaired'].append(dict(record['gaps'].pop(),verified_source=source))
    record['sources'].append({'request_id':REQUEST,'kind':m['ContractType'],'exact_month_verified':True,
                              'completeness':m['SourceCompleteness']})
    record['wait_reason']='no_detected_volume_gap'
    if digest(record)!=REPAIRED:raise ValueError('target_postcondition_mismatch')
    return record,True


class CoverageDeferredForWriter(RuntimeError):
    """Stop the optional scan without publishing a partial replacement."""


class GapObserver:
    def __init__(self,cfg,state):
        self.cfg=cfg;self.state=state
        self.path=Path(cfg['metadata_root'])/'capture_coverage.json'
        self.previous={}
        try:
            previous=load(self.path,2097152)
            if previous.get('policy')==POLICY:self.previous=previous
        except (OSError,ValueError):pass
        self.snapshot={};self.work=None;self.key=None;self.last_run=0
        self.ready=False;self.error=None
        self.writer_hold=None
        self.progress={}  # Used only by the one scan in flight.

    def check_writer(self):
        if self.writer_hold:raise CoverageDeferredForWriter(self.writer_hold)

    def _sources(self,active):
        root=Path(self.cfg['live_storage_root'])
        recent=[str(capture_path(r['db_path'])) for r in self.state.db.execute(
            'SELECT db_path FROM archives ORDER BY rowid DESC LIMIT 12')]
        # Session owners predating the archive queue include abrupt exits and
        # manually closed cohorts. Limit the ledger seek, never scan the disk.
        owners=self.state.db.execute('SELECT run_id FROM session_owners ORDER BY rowid DESC LIMIT 12')
        return list(dict.fromkeys([*recent,*(str(root/r['run_id']/'capture.sqlite3') for r in owners
                                  if Path(r['run_id']).name==r['run_id'] and Path(active).parent.name!=r['run_id'])]))[:12]

    def _history(self,backlog=()):
        records=[json.loads(r['manifest']) for r in self.state.db.execute(
            "SELECT manifest FROM jobs WHERE acquired=1 AND manifest IS NOT NULL ORDER BY day DESC LIMIT 12")]
        available=[]
        recent=list(self.state.db.execute("""SELECT p.manifest FROM publication p JOIN gap_repair_requests g
                                            ON p.id=g.request_id WHERE p.state='COMMITTED'
                                            ORDER BY p.rowid DESC LIMIT 32"""))
        from .night_plan import identity
        known={r['manifest'] for r in recent}
        for entry in backlog:
            if not entry['bound']:continue
            for row in self.state.db.execute("""SELECT p.manifest FROM gap_repair_requests g
                    JOIN publication p ON p.id=g.request_id WHERE g.gap_id=? AND p.state='COMMITTED'""",
                    (identity(entry['scope']),)):
                if row['manifest'] not in known:recent.append(row)
        for row in recent:
            m=json.loads(row['manifest']);p=m['GapRepairPlan'];verified=m.get('GapCoverageProof',{})
            if verified.get('coverage_verified') and verified.get('gap_id')==p['id']:
                p={**p,'id':p.get('gap_id',p['id']),'coverage_verified':True,'total_verified':verified.get('total_verified',True),'answer_volume':verified.get('volume'),'source':{'kind':'verified_history_range','request_id':m['request_id'],
                   'raw_sha256':m['raw_response_sha256'],'files':m['files'],'folder':m['final'],
                   'source_rows':verified['source_rows']}}
                available.append(p)
                records.append(m)
        return records,available

    def poll(self,calendar,now,active,contracts,key,*,live=True):
        if self.work and self.work.done():
            try:
                snapshot=self.work.result()
                self.check_writer()
                if key==self.key:
                    self._publish(snapshot)
                    self.ready=True;self.error=None
            except CoverageDeferredForWriter as error:
                self.ready=False;self.error=str(error)
            except Exception as error:
                self.error=type(error).__name__
                self.ready=False
            finally:self.work=None
        changed=self.key!=key
        if changed:self.ready=False
        if self.work and time.monotonic()-self.last_run>65:
            self.ready=False;self.error='coverage_worker_deadline'
        if not live or self.work or not changed and time.monotonic()-self.last_run<300:return
        from .session_quality import backlog
        targets=backlog(self.state.db)
        history,published=self._history(targets)
        night=night16.read_ledger(self.state.db)
        target=self.state.db.execute("""SELECT i.record,p.manifest,g.plan,g.gap_id,d.work_key,d.response_at
            FROM capture_coverage_index i JOIN requests r ON r.id=?
            JOIN history_dispatch d ON d.request_id=r.id JOIN gap_repair_requests g ON g.request_id=r.id
            JOIN publication p ON p.id=r.id AND p.day=r.day
            WHERE i.scope=? AND r.state='VALIDATED' AND r.day=? AND r.product='TMF'
              AND p.state='COMMITTED' AND d.method='ticks' AND d.dispatched_at<=d.sdk_entered_at""",
            (REQUEST,canonical(TARGET).decode(),TARGET[0])).fetchone()
        projected=(self.snapshot or self.previous).get('rows',())
        args=(dict(self.cfg,_night_backlog=targets,_night_fenced=self.attempted()),calendar,now,active,self._sources(active),dict(contracts),history,published)
        self.writer_hold=None
        future=Future();self.last_run=time.monotonic();self.key=key;self.work=future
        def scan():
            try:
                result=observe(*args,check_writer=self.check_writer,progress=self.progress)
                self.check_writer()
                if target and result['state']!='CALENDAR_UNKNOWN':
                    try:result['_verified_range']=verified_range(args[0],target,projected)
                    except (OSError,ValueError,ImportError) as error:
                        result['state']='PARTIAL'
                        result.setdefault('source_review',[]).append({'scope':list(TARGET),'reason':str(error)})
                if night and result['state']!='CALENDAR_UNKNOWN':
                    result['_tails']={}
                    for row in night:
                        self.check_writer()
                        try:
                            tail=night16.verified_source(args[0],calendar,row)
                            if tail:result['_tails'][row['gap_id']]=tail
                        except (OSError,ValueError,KeyError,TypeError) as error:
                            result.setdefault('source_review',[]).append(
                                {'request_id':row['id'],'reason':str(error)[:120]})
                future.set_result(result)
            except Exception as error:future.set_exception(error)
        threading.Thread(target=scan,name='capture-gap-reader',daemon=True).start()

    def _publish(self,snapshot):
        # Keep bounded older known gaps for lower priorities. A fresh
        # examination of a scope supersedes its old scheduler projection.
        def identity(row):
            s=row['scope'];return tuple(s[k] for k in ('day','session','contract','month','channel'))
        old=self.snapshot or self.previous
        seen={identity(row) for row in snapshot['rows']}
        observed_sessions={(r['scope']['day'],r['scope']['session']) for r in snapshot['rows']}
        # Retain the repaired scope in JSON even on a restart with a stale projection.
        # Only its first verification goes through the existing SQLite upsert.
        carried,changed=snapshot.pop('_verified_range',(None,False))
        if carried and TARGET not in seen:
            snapshot['rows'].append(carried)
            if changed:seen.add(TARGET)
        tails=snapshot.pop('_tails',{})
        # When a closed night has left the short live scan, recover its original
        # coverage record from SQLite. Never replace a fresh observation.
        restored=set()
        for key,source in tails.items():
            scope=identity(source)
            if scope in seen:continue
            prior=self.state.db.execute('SELECT record FROM capture_coverage_index WHERE scope=?',
                                        (canonical(scope).decode(),)).fetchone()
            if prior:
                record=json.loads(prior['record'])
                if record['scope']==source['scope'] and record.get('night_request_id')==key:
                    snapshot['rows'].append(record)
                    restored.add(scope)
        older=[{**r,'priority':4} for r in old.get('rows',[])
               if identity(r) not in (seen | restored) and not (carried and identity(r)==TARGET) and (r['gaps'] or r.get('night_request_id')) and
                  (r['scope']['day'],r['scope']['session']) not in observed_sessions][:24]
        earlier=[{**c,'priority':4} for c in old.get('candidates',[])
                 if any(identity(r)==tuple(c[k] for k in ('day','session','contract','month','channel'))
                        for r in older)]
        attempts={r['gap_id']:{'request_id':r['request_id'],'state':r['state'],'reason':r['reason']}
                  for r in self.state.db.execute("""SELECT g.gap_id,g.request_id,r.state,r.reason
                      FROM gap_repair_requests g JOIN requests r ON r.id=g.request_id ORDER BY r.at,r.rowid""")}
        ids={g.get('id') for r in snapshot['rows']+older for g in r['gaps']}
        ids.update(r.get('night_request_id') for r in snapshot['rows']+older)
        snapshot.update(rows=snapshot['rows']+older,candidates=(snapshot['candidates']+earlier)[:64],
                        attempts={k:attempts[k] for k in ids if k in attempts})
        rows=snapshot['rows']
        # Derived reads only. Keep native gaps, attempts and repair authority separate.
        from .inventory import upgrade_scope
        ranges=upgrade_scope()['ranges'] if self.cfg.get('historical_legacy_upgrade_enabled') else {}
        for i,item in enumerate(rows):
            previous=item.pop('local_history',None)
            if ranges and item['gaps'] and item['scope']['channel']=='Tick':
                proof=ranges.get(digest([item['scope'],item['coverage'],item['gaps']]))
                if proof:
                    pub=self.state.db.execute("SELECT manifest FROM publication WHERE id=? AND day=? AND state='COMMITTED'",
                        (proof['request_id'],item['scope']['day'])).fetchone()
                    if pub and digest(json.loads(pub[0]))==proof['manifest']:
                        item['local_history']=proof
            if previous!=item.get('local_history'):seen.add(identity(item))
            key=item.get('night_request_id')
            if key:
                rows[i]=night16.project(item,tails.get(key),attempts.get(key))
                if rows[i]!=item:seen.add(identity(item))
        verified={r['night_request_id'] for r in rows if r.get('wait_reason') in night16.USABLE}
        snapshot['candidates']=[c for c in snapshot['candidates'] if c['id'] not in verified]
        with self.state.transaction():
            self.state.db.executemany("""INSERT INTO capture_coverage_index VALUES(?,?,?)
                ON CONFLICT(scope) DO UPDATE SET observed_at=excluded.observed_at,record=excluded.record""",
                [(canonical(identity(r)).decode(),snapshot['observed_at'],canonical(r).decode())
                 for r in snapshot['rows'] if identity(r) in seen])
        atomic(self.path,snapshot)
        self.snapshot=snapshot;self.previous={}

    def attempted(self):
        return {r['gap_id'] for r in self.state.db.execute("""
            SELECT g.gap_id FROM gap_repair_requests g JOIN requests r ON r.id=g.request_id
            LEFT JOIN history_dispatch d ON d.request_id=g.request_id
            WHERE r.state!='NOT_DISPATCHED' OR d.request_id IS NULL
                OR d.dispatched_at IS NOT NULL OR d.sdk_entered_at IS NOT NULL OR d.response_at IS NOT NULL""")}

    def answered_without_proof(self,gap_id):
        """The first query date was answered, and its answer did not prove the gap."""
        return self.state.db.execute("""SELECT 1 FROM gap_repair_requests g JOIN requests r ON r.id=g.request_id
            JOIN history_dispatch d ON d.request_id=r.id
            WHERE g.gap_id=? AND r.state='FAILED' AND d.response_at IS NOT NULL LIMIT 1""",(gap_id,)).fetchone() is not None

    def candidates(self):
        self.incremental_screen=None
        if not self.ready or self.snapshot.get('state')=='CALENDAR_UNKNOWN':return []
        attempts=self.attempted()
        # A carried RangeTime is only a hint. Regenerate both anchors from the current scope.
        # A local reference (even a complete set of bars) supplies no cumulative anchors.
        hints=self.snapshot.get('candidates',[])
        pending=[j for j in hints if j['id'] not in attempts]
        anchors={}
        if any(j['query_type']=='RangeTime' for j in pending):
            anchors={g['id']:g for row in self.snapshot['rows'] for g in requests_for(row,0)}
        qualified={}
        for job in pending:
            if job['query_type']=='RangeTime':
                if job.get('gap_id') and not self.answered_without_proof(job['gap_id']):continue
                proof=anchors.get(job['id'])
                if not proof or any(job.get(k)!=v for k,v in proof.items() if k!='priority'):continue
            qualified.setdefault(job['id'],job)
        self.incremental_screen=dict(indexed=len(hints),
            attempted=len(hints)-len(pending),
            unproven=sum(j['query_type']=='RangeTime' and j['id'] not in qualified for j in pending))
        return list(qualified.values())

    def closed(self,run,boot,receipt):
        original=self.snapshot or self.previous or {'policy':POLICY,'rows':[],'candidates':[]}
        value={'at':stamp(),'run':run,'boot':boot,'capture':receipt.get('capture',{}).get('complete',False),
               **{k:receipt[k] for k in ('gate_boundary','excluded_after_boundary','callback_exclusions','accepted_channel_edges') if k in receipt},
               'needs_scan_on_start':True}
        self.state.evidence('capture_closed_gap_checkpoint',value)
        atomic(self.path,{**original,'last_closure':value})

