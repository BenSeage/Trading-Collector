"""Explicit recovery: validate the complete plan read-only before opening for writes."""
from dataclasses import asdict,replace
from pathlib import Path
from datetime import datetime,timezone
import json,os,sqlite3
from .ingress import Envelope,freeze,SOURCE_VERSION
from .storage import CaptureStore,canonical,sha,envelope_identity,database_binding

def assign_fifo(batch,last_sequence):return [replace(e,local_sequence=last_sequence+n) for n,e in enumerate(batch,1)]

def save_emergency(path,pending,counters,diagnostics=None,database_binding=None):
    payload={'source_version':SOURCE_VERSION,'run_id':counters['CaptureRunId'],'mode':counters['Mode'],'database_binding':database_binding,'counters':counters,'envelopes':[asdict(e) for e in pending],'diagnostics':diagnostics or [],'order':'writer_batch_then_queue_fifo','final_test_eligible':False}
    data={'payload':payload,'sha256':sha(canonical(payload))}
    with Path(path).open('xb') as f:f.write(canonical(data));f.flush();os.fsync(f.fileno())
    return data['sha256']

def preflight(database,path,*,expected_run_id,expected_database_id):
    database=Path(database).resolve();raw=Path(path).read_bytes();data=json.loads(raw);p=data['payload'];c=p['counters']
    if sha(canonical(p))!=data['sha256'] or p['source_version']!=SOURCE_VERSION or p['run_id']!=expected_run_id:raise ValueError('emergency source or explicit run mismatch')
    binding=database_binding(database,expected_run_id);saved=p.get('database_binding')
    if not saved or not saved.get('CheckpointKnown'):raise ValueError('durable database checkpoint evidence unavailable')
    if binding['DatabaseId']!=expected_database_id or any(saved.get(k)!=v for k,v in binding.items()):raise ValueError('explicit database identity mismatch')
    for k in ['ReceivedCallbacks','SnapshotInFlight','Accepted','DroppedEvents','QueueDepth','WriterInFlight','CommittedEvents','UncommittedEvents','CaptureErrors','QueueOverflow','DisabledEvents','DiagnosticDroppedEvents']:
        if type(c.get(k)) is not int or c[k]<0:raise ValueError('invalid lifecycle counter '+k)
    if c['CaptureRunId']!=expected_run_id or c['SourceVersion']!=SOURCE_VERSION or c['Mode']!=p['mode']:raise ValueError('counter identity mismatch')
    if c['ReceivedCallbacks']!=c['Accepted']+c['DroppedEvents']+c['SnapshotInFlight']:raise ValueError('received conservation mismatch')
    if c['Accepted']!=c['CommittedEvents']+c['QueueDepth']+c['WriterInFlight']+c['UncommittedEvents']:raise ValueError('accepted conservation mismatch')
    if c['QueueDepth'] or c['WriterInFlight']:raise ValueError('emergency must explicitly collect the entire known tail')
    if c['DroppedEvents']!=c['CaptureErrors']+c['QueueOverflow']+c['DisabledEvents']:raise ValueError('rejection counters mismatch')
    events=[Envelope(**dict(e,raw=freeze(e['raw']),accessors=freeze(e['accessors']),exchange=freeze(e['exchange']))) for e in p['envelopes']]
    if len(events)!=c['UncommittedEvents'] or len({e.callback_entry_sequence for e in events})!=len(events):raise ValueError('pending count or identity duplication')
    for e in events:
        if e.run_id!=expected_run_id or e.mode!=p['mode'] or e.source_version!=SOURCE_VERSION or not 1<=e.callback_entry_sequence<=c['ReceivedCallbacks']:raise ValueError('pending event identity mismatch')
    positive=[e for e in events if e.local_sequence>0];tail=[e for e in events if e.local_sequence==0]
    if events!=positive+tail:raise ValueError('assigned prefix must precede FIFO tail')
    if positive and [e.local_sequence for e in positive]!=list(range(positive[0].local_sequence,positive[0].local_sequence+len(positive))):raise ValueError('assigned sequence gap')
    db=sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,isolation_level=None)
    try:
        db.execute('PRAGMA query_only=ON')
        count,maximum=db.execute('SELECT count(*),max(seq) FROM events WHERE run_id=?',(expected_run_id,)).fetchone();maximum=maximum or 0
        if count!=maximum:raise ValueError('V2 persisted sequence gap')
        row=db.execute('SELECT state_json FROM capture_state WHERE run_id=?',(expected_run_id,)).fetchone();checkpoint_sha=sha(row[0].encode()) if row else None
        if count:
            if not row:raise ValueError('checkpoint missing')
            state=json.loads(row[0]);tip=db.execute('SELECT event_hash FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1',(expected_run_id,)).fetchone()[0]
            if state['last_sequence']!=maximum or state['tip']!=tip:raise ValueError('checkpoint sequence or tip mismatch')
        if checkpoint_sha!=saved['CheckpointSha256']:
            audits=[json.loads(r[0]) for r in db.execute("SELECT details FROM diagnostics WHERE run_id=? AND kind='emergency_recovery_completed'",(expected_run_id,))]
            if not any(a.get('SourceFileSha256')==sha(raw) and a.get('CheckpointSha256')==checkpoint_sha for a in audits):raise ValueError('checkpoint changed without matching completed recovery audit')
        present=[];missing=[];next_sequence=maximum+1;missing_started=False
        for e in events:
            row=db.execute("SELECT seq,record_json FROM events WHERE run_id=? AND json_extract(record_json,'$.CallbackEntrySequence')=?",(expected_run_id,e.callback_entry_sequence)).fetchone()
            if row:
                assigned=replace(e,local_sequence=row[0])
                if missing_started or (e.local_sequence>0 and e.local_sequence!=row[0]) or json.loads(row[1]).get('EnvelopeIdentitySha256')!=envelope_identity(assigned):raise ValueError('pending identity or FIFO conflict')
                present.append(assigned)
            else:
                missing_started=True
                if e.local_sequence>0 and e.local_sequence!=next_sequence:raise ValueError('pending sequence conflicts with checkpoint')
                missing.append(replace(e,local_sequence=next_sequence));next_sequence+=1
        if count-len(present)!=c['CommittedEvents'] or count+len(missing)!=c['Accepted']:raise ValueError('SQL and emergency accounting mismatch')
        if count<saved['CommittedRowsAtEmergency']:raise ValueError('database lost previously observed commits')
        return {'payload':p,'binding':binding,'checkpoint_sha':checkpoint_sha,'present':present,'missing':missing,'SourceFileSha256':sha(raw)}
    finally:db.close()

def recover_emergency(database,path,*,expected_run_id,expected_database_id,contracts=None,calendar=None):
    plan=preflight(database,path,expected_run_id=expected_run_id,expected_database_id=expected_database_id)
    store=CaptureStore(database,expected_run_id,plan['payload']['mode'],contracts,calendar,resume=True)
    try:
        # Recheck the durable watermark after writable open. No automatic second writer is supported.
        current=store.recovery_binding()
        if current['CheckpointSha256']!=plan['checkpoint_sha']:raise ValueError('checkpoint changed after preflight')
        started=datetime.now(timezone.utc).isoformat()
        audit={'SourceFileSha256':plan['SourceFileSha256'],'RecoveryStartedAtUtc':started,'DatabaseId':expected_database_id,'ObservedByShadow':False,'FinalTestEligible':False,'RunQuarantinedForForward':True}
        store.diagnostic('emergency_recovery_started',audit)
        for offset in range(0,len(plan['missing']),256):store.append_batch(plan['missing'][offset:offset+256])
        c=dict(plan['payload']['counters']);c.update(CommittedEvents=c['Accepted'],UncommittedEvents=0,QueueDepth=0,WriterInFlight=0,Enabled=False,DataQualificationValid=False,RecoveryCoverageUnknown=bool(c['SnapshotInFlight']))
        audit.update(RecoveryCompletedAtUtc=datetime.now(timezone.utc).isoformat(),CheckpointSha256=store.recovery_binding()['CheckpointSha256'],AlreadyCommitted=len(plan['present']),NewlyCommitted=len(plan['missing']))
        store.diagnostic('emergency_recovery_completed',audit)
        return {'counters':c,'audit':audit,'received_conservation':c['ReceivedCallbacks']==c['Accepted']+c['DroppedEvents']+c['SnapshotInFlight'],'accepted_conservation':c['Accepted']==c['CommittedEvents'],'requires_new_run_before_any_live_resume':True,'final_test_eligible':False}
    finally:store.close(clean=False)

def inspect_restart(database,run_id):
    database_binding(database,run_id)
    db=sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro',uri=True)
    try:count=db.execute('SELECT count(*) FROM events WHERE run_id=?',(run_id,)).fetchone()[0]
    finally:db.close()
    return {'CommittedEvents':count,'Accepted':None,'UncommittedEvents':None,'SnapshotInFlight':None,'RecoveryCoverageUnknown':True,'final_test_eligible':False}
