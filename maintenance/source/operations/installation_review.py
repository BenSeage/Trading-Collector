"""Explicit session-close/data-tail separation. Never promotes incomplete Capture quality."""
from pathlib import Path
import hashlib,json,sqlite3,time
from contextlib import closing

def capture_gate(meta,owner,closed,review_path=None):
    if not all(closed.get(k) is True for k in ('Session_closed','Session_logout_called')):raise RuntimeError('session_not_normally_closed')
    if closed.get('run_id')!=owner.get('run_id') or closed.get('boot_id')!=owner.get('boot_id'):raise RuntimeError('normal_close_identity_mismatch')
    start=time.monotonic()
    with closing(sqlite3.connect((Path(meta)/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=.05)) as db:
        db.set_progress_handler(lambda:1 if time.monotonic()-start>.05 else 0,1000)
        row=db.execute('SELECT state FROM leases WHERE id=?',(owner['run_id'],)).fetchone()
    if row!=('CLOSED',):raise RuntimeError('original_lease_not_closed')
    if closed.get('Capture_complete') is True and closed.get('no_unknown_tail') is True:return {'capture_quarantined':False}
    if review_path is None:raise RuntimeError('incomplete_capture_requires_explicit_quarantine_review')
    path=Path(review_path)
    if path.stat().st_size>65536:raise RuntimeError('review_bound')
    raw=path.read_bytes();r=json.loads(raw)
    if r.get('SchemaVersion')!='IMDC_CLOSED_SESSION_CAPTURE_QUARANTINE_v1' or r.get('Approved') is not True or not r.get('ApprovalReference'):raise RuntimeError('explicit_quarantine_approval_missing')
    if (r.get('RunId'),r.get('BootId'))!=(owner['run_id'],owner['boot_id']):raise RuntimeError('quarantine_review_identity')
    shutdown=Path(meta)/('shutdown_'+owner['boot_id']+'.json')
    if r.get('OriginalClosedSHA256')!=hashlib.sha256((Path(meta)/'closed.json').read_bytes()).hexdigest() or r.get('OriginalShutdownSHA256')!=hashlib.sha256(shutdown.read_bytes()).hexdigest():raise RuntimeError('quarantine_original_receipt_changed')
    result=json.loads(shutdown.read_text(encoding='utf-8'));c=result['capture']['counters']
    if not (result.get('session_closed') is True and result.get('logout_called') is True and result['capture'].get('writer_alive') is False and c['Accepted']==c['CommittedEvents']==r.get('Accepted')==r.get('Persisted') and all(c.get(k)==0 for k in ('QueueDepth','WriterInFlight','SnapshotInFlight','UncommittedEvents','DroppedEvents','QueueOverflow','CaptureErrors'))):raise RuntimeError('quarantine_requires_drained_exact_prefix')
    if r.get('CaptureComplete') is not False or r.get('UnknownTail') is not True or not all(r.get(k) is True for k in ('NoUnknownLeaseClearing','NoDataQualificationUpgrade','NoAdditionalLoginBudget')):raise RuntimeError('cannot_upgrade_capture_or_admission')
    return {'capture_quarantined':True,'review_path':str(path),'review_sha256':hashlib.sha256(raw).hexdigest(),'original_capture_complete':False,'original_unknown_tail':True,'original_receipts_preserved':True}
