"""r058 isolated-purpose decisions. The normal installer calls this after clean stop and backup."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import json
import sqlite3
from independent_collector import night16
from independent_collector.common import canonical, digest, file_sha, load, stamp
from independent_collector.item_reviews import item_scope
from independent_collector.review_index import DECISIONS_SHA, decision_record, review_readback
from independent_collector.reference_minutes import scope_index
from independent_collector.state import State

ROOT=Path(__file__).resolve().parents[1]
FILES='c5e609fef48fc77b7bfa8ad696d2ea0fad66a5d420101eb323a67e967cb8f41d'


def check_files(cfg):
    files=load(ROOT/'verification/files.json')
    if digest(files)!=FILES:
        raise ValueError('review_file_list_changed')
    root=Path(cfg['historical_storage_root']).resolve()
    for key,sha in files.items():
        path=Path(key).resolve(strict=True)
        if not path.is_relative_to(root) or file_sha(path)!=sha:
            raise ValueError('review_evidence_changed:'+path.parent.name)


def status(db):
    batch=review_readback()
    records=batch['records']
    approved=batch['scoped']
    index=scope_index()['days']
    actual={}
    for rid,entry in records.items():
        row=db.execute('SELECT record FROM history_item_reviews WHERE request_id=?',(rid,)).fetchone()
        if not row or digest(json.loads(row[0]))!=entry['finding']:
            raise ValueError('original_review_changed:'+rid)
        original=json.loads(row[0])
        day=entry['day']
        if rid==night16.REQUEST:
            item=night16.read_ledger(db)
            if not item or digest(json.loads(item['manifest']))!=night16.MANIFEST:
                raise ValueError('night16_source_changed')
        else:
            job=db.execute("SELECT status,manifest FROM jobs WHERE day=? AND product='TMF'",(day,)).fetchone()
            if (not job or job[0]!=index[day]['status'] or digest(json.loads(job[1]))!=entry['manifest']
                or index[day]['request_id']!=rid or index[day]['raw_sha256']!=original['raw_sha256']):
                raise ValueError('review_job_changed:'+day)
        if original.get('publication')=='NOT_PUBLISHED':
            failure=json.loads(job[1])
            if (failure['request']['request_id']!=rid or failure['raw_response_sha256']!=original['raw_sha256']
                or not db.execute("""SELECT 1 FROM requests r JOIN history_dispatch d ON r.id=d.request_id
                    JOIN history_budget_observations b ON r.id=b.request_id
                    WHERE r.id=? AND r.day=? AND r.product='TMF' AND r.state='FAILED' AND d.work_key=?
                    AND d.dispatched_at<=d.sdk_entered_at AND d.response_at=? AND b.failure_sha256=?
                    AND b.origin='local_failure_receipt' AND NOT EXISTS(SELECT 1 FROM publication WHERE id=r.id)""",
                    (rid,day,original['work_key'],failure['request']['fetched_at'],entry['manifest'])).fetchone()):
                raise ValueError('failed_source_changed:'+rid)
        elif item_scope(db,rid)!={k:v for k,v in original.items() if k not in ('original_hold','recorded_at')}:
            raise ValueError('publication_changed:'+rid)
        saved=db.execute('SELECT manifest_sha256,record FROM history_review_adjudications WHERE request_id=?',(rid,)).fetchone()
        if saved:
            data=json.loads(saved[1])
            if (rid not in approved or saved[0]!=entry['manifest'] or not data.get('applied_at')
                or data!=decision_record(approved[rid],data['applied_at'])):
                raise ValueError('adjudication_changed:'+rid)
            actual[rid]=data['decision_sha256']
    if actual and actual.keys()!=approved.keys():
        raise ValueError('incomplete_scope_batch')
    return dict(status='APPLIED' if actual else 'PENDING',batch=DECISIONS_SHA,applied=len(actual),
                waiting=len(records)-len(approved),scopes=sum(len(approved[r]['uses']) for r in actual),
                decision_hashes=actual)


def preflight(path):
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        db.row_factory=sqlite3.Row
        db.execute('BEGIN')
        return status(db)


def append_stopped(path):
    # Existing installer lock, backup and full stop validation are required by the caller.
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=rw',uri=True,timeout=.25)) as db:
        db.row_factory=sqlite3.Row
        with db:
            db.execute('BEGIN IMMEDIATE')
            if (State.session_blockers(SimpleNamespace(db=db))
                or db.execute("SELECT 1 FROM requests WHERE state IN ('INFLIGHT','UNKNOWN') LIMIT 1").fetchone()
                or db.execute("SELECT 1 FROM history_dispatch WHERE dispatched_at IS NOT NULL AND response_at IS NULL LIMIT 1").fetchone()
                or db.execute("SELECT 1 FROM publication WHERE state='PREPARED' LIMIT 1").fetchone()
                or db.execute("SELECT 1 FROM archives WHERE status='PROCESSING' LIMIT 1").fetchone()):
                raise ValueError('review_requires_closed_idle_state')
            before=status(db)
            if before['status']=='PENDING':
                at=stamp()
                for rid,scope in review_readback()['scoped'].items():
                    db.execute('INSERT INTO history_review_adjudications(request_id,manifest_sha256,record) VALUES(?,?,?)',
                               (rid,scope['manifest_sha256'],canonical(decision_record(scope,at)).decode()))
            after=status(db)
            if after['status']!='APPLIED':
                raise ValueError('review_not_applied')
    if preflight(path)!=after:
        raise ValueError('scope_commit_readback_mismatch')
    return dict(after,inserted=after['applied']-before['applied'],checked_at=stamp())


def compare_stopped(before,after,backup,path):
    """Used by the maintenance coordinator, before task rebind and first launch."""
    prior=preflight(backup)
    post=preflight(path)
    if post['status']!='APPLIED':
        raise ValueError('missing_scope_records')
    delta=post['applied']-prior['applied']
    counts=dict(before['counts'])
    counts['history_review_adjudications']+=delta
    if after!=dict(before,counts=counts,digests=dict(before['digests'],
            history_review_adjudications=after['digests']['history_review_adjudications'])):
        raise ValueError('unexpected_business_data_delta')
    def originals(p):
        with closing(sqlite3.connect(p.resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as db:
            return [r for r in db.execute('SELECT * FROM history_review_adjudications ORDER BY request_id')
                    if r[0] not in post['decision_hashes']]
    if originals(backup)!=originals(path) or (not delta and prior!=post):
        raise ValueError('prior_review_modified')
    return dict(status='VERIFIED',delta=delta,old_records_preserved=True,batch=DECISIONS_SHA)
