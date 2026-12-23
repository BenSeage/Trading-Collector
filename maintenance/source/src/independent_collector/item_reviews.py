"""Separate data-quality quarantine from global dispatch and publication holds."""
import json

from .boundary import effective as boundary_effective
from .common import canonical, digest, stamp

DATA_HOLD = 'history_data_qualification_requires_review'


def item_reviews(db, limit=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_item_reviews'").fetchone():
        return []
    return [json.loads(r[0]) for r in db.execute(
        'SELECT record FROM history_item_reviews ORDER BY rowid DESC LIMIT ?', (-1 if limit is None else limit,))]


def item_scope(db, request_id):
    return validate_scope(request_id, *scope_inputs(db, request_id))


def scope_inputs(db, request_id):
    # Only the durable response and a committed publication prove a content issue.
    # A work claim, SDK entry or validation state alone never suffices.
    row = db.execute("""SELECT r.day,r.state,r.reason,d.work_key,d.method,d.response_at,
                               p.manifest,d.minute_plan,g.plan,g.gap_id
        FROM requests r JOIN history_dispatch d ON d.request_id=r.id
        JOIN publication p ON p.id=r.id AND p.day=r.day
        LEFT JOIN gap_repair_requests g ON g.request_id=r.id
        WHERE r.id=? AND r.product='TMF' AND p.state='COMMITTED'
          AND d.dispatched_at IS NOT NULL AND d.sdk_entered_at IS NOT NULL
          AND d.response_at IS NOT NULL AND d.local_retry_at IS NULL""",(request_id,)).fetchone()
    job = None
    if row and not row['minute_plan'] and not row['plan']:
        job = db.execute("""SELECT manifest FROM jobs WHERE product='TMF' AND day=? AND status='PARTIAL'
                             AND acquired=1""",(row['day'],)).fetchone()
    return row, job


def validate_scope(request_id, row, job):
    if not row:
        return
    day = row['day']
    m = json.loads(row['manifest'])
    proof = m.get('RoundTripVerification', {})
    if (m.get('request_id') != request_id or m.get('OfficialTradingDate') != day or m.get('requested_date') != day
            or m.get('fetched_at') != row['response_at'] or m.get('ValidationStatus') != 'PARTIAL'
            or m.get('RawCompleteSDKExport') is not True or not m.get('SourceSHA256')
            or not m.get('raw_response_sha256') or not proof.get('Rows')
            or not all(proof.get(k) is True for k in ('Verified','RawDecodedBytesSHAEqual','AllParquetColumnsRowsEqual'))):
        return
    if row['minute_plan']:
        plan = json.loads(row['minute_plan'])
        if m.get('MinuteBarPlan') != plan or row['state'] != 'PARTIAL' or row['plan']:
            return
        key,method,source,query = 'minute:'+row['minute_plan'],'kbars','Shioaji_HistoricalKbars','SingleDate'
    elif row['plan']:
        plan = json.loads(row['plan'])
        if m.get('GapRepairPlan') != plan or row['state'] not in ('FAILED','VALIDATED'):
            return
        query='AllDay' if plan['session']=='night' else 'RangeTime'
        key,method,source = 'range:'+row['gap_id'],'ticks','Shioaji_HistoricalTicks'
    else:
        plan = {'contract':'TMFR1','session':'all_day'}
        key,method,source,query = 'all_day:TMF:'+day,'ticks','Shioaji_HistoricalTicks','AllDay'
        if (row['state'] != 'VALIDATED' or m.get('RequiresOperatorReview') is not True
                or m.get('HistoricalCloseBoundaryReview',{}).get('EligibleNonblockingBoundaryOnly') is True
                or m.get('GapRepairPlan') or m.get('MinuteBarPlan')
                or m.get('ContractVerified') is not False or m.get('SourceCompleteness') != 'UNKNOWN'):
            return
        if not job or json.loads(job[0]) != m:
            return
    if (row['work_key'] != key or row['method'] != method or m.get('source') != source
            or m.get('requested_query_type') != query or m.get('requested_contract') != plan['contract']):
        return
    return {'request_id':request_id,'work_key':key,'source':source,'source_sha256':m['SourceSHA256'],
            'manifest_sha256':digest(m),'raw_sha256':m['raw_response_sha256'],'contract':plan['contract'],'day':day,
            'range':{'query':query,'session':plan['session'],'start':plan.get('time_start',plan.get('start')),
                     'end':plan.get('time_end',plan.get('end')),'first_ns':m.get('FirstTimestamp'),
                     'last_ns':m.get('LastTimestamp'),'rows':proof['Rows']},
            'reason':m.get('FailureReason') or row['reason'] or 'history_data_partial',
            'reasons':m.get('ReviewReasons',[]),'unassigned_rows':m.get('UnassignedRows'),
            'boundary_reason':m.get('HistoricalCloseBoundaryReview',{}).get('Reason'),
            'scope':'request','status':'PENDING_REVIEW'}


def isolate(db, request_id, original=None):
    """Called inside the publication/migration transaction. No change to evidence or HCB."""
    scope = item_scope(db, request_id)
    if scope is None:
        return False
    record = dict(scope, original_hold=original, recorded_at=stamp())
    db.execute("INSERT INTO history_item_reviews(request_id,record) VALUES(?,?)",
               (request_id,canonical(record).decode()))
    return True


def isolate_failed_ticks(db, request_id, failure, proof):
    """Bind a worker-verified, unpublished AllDay export to its completed dispatch."""
    q=failure['request']
    if (failure['RawRoundTripVerified'] is not True or failure['RawCompleteSDKExport'] is not True
            or failure['FileIntegrity']!='RAW_RETAINED_NOT_PUBLISHED' or failure['PreservationBoundary'] is not None
            or q['request_id']!=request_id or q['source']!='Shioaji_HistoricalTicks'
            or q['requested_query_type']!='AllDay' or q['requested_contract']!='TMFR1' or q['contract_type']!='R1'):
        return False
    row=db.execute("""SELECT d.work_key FROM requests r JOIN history_dispatch d ON d.request_id=r.id
        JOIN history_budget_observations b ON b.request_id=r.id
        WHERE r.id=? AND r.product='TMF' AND r.day=? AND r.state='FAILED'
          AND d.method='ticks' AND d.work_key='all_day:TMF:'||r.day AND d.minute_plan IS NULL
          AND d.local_retry_at IS NULL AND d.dispatched_at<=d.sdk_entered_at AND d.response_at=?
          AND b.origin='local_failure_receipt' AND b.failure_sha256=?
          AND NOT EXISTS(SELECT 1 FROM publication WHERE id=r.id)""",
        (request_id,q['requested_date'],q['fetched_at'],proof)).fetchone()
    if not row:
        return False
    record=dict(request_id=request_id,day=q['requested_date'],work_key=row['work_key'],
        scope='request',status='PENDING_REVIEW',reason=failure['reason'],reasons=[failure['reason']],
        source=q['source'],source_sha256=q['SourceSHA256'],calendar_sha256=q['CalendarSHA256'],
        contract=q['requested_contract'],manifest_sha256=proof,manifest_kind='validation_failure.json',
        raw_sha256=failure['raw_response_sha256'],raw_zst_sha256=failure['files']['raw.json.zst']['sha256'],
        range=dict(query='AllDay',session='all_day',rows=failure['RowCount'],start=None,end=None,first_ns=None,last_ns=None),
        publication='NOT_PUBLISHED',data_qualified=False,redownload=False,contract_verified=False,
        source_completeness='UNKNOWN',recorded_at=stamp())
    db.execute('INSERT INTO history_item_reviews(request_id,record) VALUES(?,?)',(request_id,canonical(record).decode()))
    return True


def effective_history_review(db, original):
    if (original and original.get('reason') == DATA_HOLD and original.get('reference') and
            db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_item_reviews'").fetchone()):
        request_id = original['reference']
        row = db.execute("SELECT record FROM history_item_reviews WHERE request_id=?",(request_id,)).fetchone()
        if row:
            record = json.loads(row[0])
            # Never supersede a different global hold, a different data set or a broken ledger.
            if (record.get('original_hold') == original and
                    {k:v for k,v in record.items() if k not in ('original_hold','recorded_at')} == item_scope(db, request_id)):
                return None,None
            return original,None
    return boundary_effective(db, original)
