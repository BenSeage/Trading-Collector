"""Bounded FIFO snapshots; no try-lock rejection; single writer assigns local sequence."""
from collections import deque
from dataclasses import dataclass,replace
from datetime import datetime,date,time as clock_time
from decimal import Decimal
from enum import Enum
from queue import Queue,Full,Empty
import math,threading,time,uuid
SOURCE_VERSION='collector_fifo_v2_candidate_001_r003'
SEQUENCE_DEFINITION='single_writer_fifo_dequeue_v2_not_exchange_or_callback_entry_order'
class FrozenDict(dict):
    def _immutable(self,*args,**kwargs):raise TypeError('immutable captured snapshot')
    __setitem__=__delitem__=clear=pop=popitem=setdefault=update=__ior__=_immutable
    def __deepcopy__(self,memo):return self

def freeze(value,depth=0):
    if depth>12:raise ValueError('quote nesting exceeds bounded snapshot depth')
    if isinstance(value,Enum):return freeze(value.value,depth+1)
    if value is None or type(value) in (bool,str,int):return value
    if isinstance(value,str):return str(value)
    if isinstance(value,int):return int(value)
    if isinstance(value,float):return value if math.isfinite(value) else FrozenDict({'$nonfinite':str(value)})
    if isinstance(value,Decimal):return FrozenDict({'$decimal':str(value)})
    if isinstance(value,(datetime,date,clock_time)):return value.isoformat()
    if isinstance(value,dict):
        if len(value)>256:raise ValueError('quote field count exceeds bound')
        return FrozenDict((str(k),freeze(v,depth+1)) for k,v in value.items())
    if isinstance(value,(list,tuple)):
        if len(value)>4096:raise ValueError('quote vector exceeds bound')
        return tuple(freeze(v,depth+1) for v in value)
    raise TypeError('unsupported quote scalar '+type(value).__name__)

@dataclass(frozen=True,slots=True)
class Envelope:
    run_id:str
    local_sequence:int
    wall_ns:int
    monotonic_ns:int
    kind:str
    exchange:object
    raw:dict
    accessors:dict
    mode:str
    sdk_version:str='test_fixture'
    callback_entry_sequence:int=0
    enqueued_perf_ns:int=0
    source_version:str=SOURCE_VERSION

class Ingress:
    def __init__(self,capacity=20000,mode='live',run_id=None,sdk_version='unknown',diagnostic_capacity=256):
        if mode not in ['live','test_fixture']:raise ValueError('explicit capture mode required')
        if capacity<=0 or diagnostic_capacity<=0:raise ValueError('bounded positive capacities required')
        self.queue=Queue(maxsize=capacity);self.mode=mode;self.run_id=run_id or str(uuid.uuid4());self.sdk_version=sdk_version
        self._state_lock=threading.RLock();self._available=threading.Event();self._enabled=True
        self._counts={k:0 for k in ['ReceivedCallbacks','SnapshotInFlight','Accepted','DroppedEvents','QueueDepth','WriterInFlight','CommittedEvents','UncommittedEvents','CaptureErrors','QueueOverflow','DisabledEvents','DiagnosticDroppedEvents','LastLocalEventSequence','MaxQueueDepth']}
        self._diagnostics=deque();self._diagnostic_capacity=diagnostic_capacity
        self._metrics={};self._writer_ids=set();self._failed=[];self.last_error_type=None;self._recovery_unknown=False
    @property
    def enabled(self):
        with self._state_lock:return self._enabled
    @enabled.setter
    def enabled(self,value):
        with self._state_lock:
            if value and getattr(self,'_admission_closed',False):raise RuntimeError('stopped ingress cannot be re-enabled')
            self._enabled=bool(value)
    def begin_stop(self):
        with self._state_lock:self._enabled=False;self._admission_closed=True
    def mark_stop_timeout(self):
        with self._state_lock:self._recovery_unknown=True;self.last_error_type='stop_timeout'
    def drained(self):
        with self._state_lock:return all(self._counts[k]==0 for k in ['SnapshotInFlight','QueueDepth','WriterInFlight']) and not self._diagnostics
    def _observe(self,name,ns):
        m=self._metrics.setdefault(name,{'samples':deque(maxlen=4096),'count':0,'max':0})
        m['samples'].append(ns);m['count']+=1;m['max']=max(m['max'],ns)
    def observe(self,name,ns):
        if ns is None:return
        with self._state_lock:self._observe(name,ns)
    def _reject(self,entry,kind,code,wall,mono,reason,counter):
        c=self._counts;c['DroppedEvents']+=1;c[counter]+=1;self.last_error_type=reason
        event={'CallbackEntrySequence':entry,'EventKind':kind,'ContractCode':code,'ReceivedWallClockNs':wall,'MonotonicTimestampNs':mono,'FailureReason':reason,'QueueDepth':c['QueueDepth'],'RetryCount':0}
        if len(self._diagnostics)<self._diagnostic_capacity:self._diagnostics.append(event)
        else:c['DiagnosticDroppedEvents']+=1
    def capture(self,kind,exchange,payload):
        start=time.perf_counter_ns();wall=time.time_ns();mono=time.monotonic_ns();code=None;kind=str(kind)
        if isinstance(payload,dict) and type(payload.get('code')) is str:code=payload['code'][:64]
        with self._state_lock:
            c=self._counts;c['ReceivedCallbacks']+=1;entry=c['ReceivedCallbacks']
            if not self._enabled:
                self._reject(entry,kind,code,wall,mono,'disabled','DisabledEvents');self._observe('CallbackDuration',time.perf_counter_ns()-start);return False
            c['SnapshotInFlight']+=1
        snapshot_start=time.perf_counter_ns()
        try:
            if isinstance(payload,dict):raw=freeze(payload)
            elif hasattr(payload,'to_dict'):raw=freeze(payload.to_dict())
            elif hasattr(payload,'model_dump'):raw=freeze(payload.model_dump())
            elif hasattr(payload,'dict'):raw=freeze(payload.dict())
            else:raw=freeze(vars(payload))
            if not isinstance(raw,dict):raise TypeError('SDK snapshot must be mapping')
            code=raw.get('code') if type(raw.get('code')) is str else code
            accessors={}
            if hasattr(payload,'to_dict'):
                try:accessors['sdk_raw_view']=freeze(payload.to_dict(raw=True));accessors['sdk_raw_view_status']='available'
                except Exception as error:accessors['sdk_raw_view_status']='unavailable_'+type(error).__name__
            if 'datetime' not in raw and hasattr(payload,'datetime'):accessors['datetime']=freeze(payload.datetime)
            if exchange is None and hasattr(payload,'exchange'):exchange=payload.exchange;accessors['exchange']=freeze(exchange)
            e=Envelope(self.run_id,0,wall,mono,kind,freeze(exchange),raw,freeze(accessors),self.mode,self.sdk_version,entry)
        except Exception as error:
            with self._state_lock:
                c['SnapshotInFlight']-=1;self._observe('SnapshotDuration',time.perf_counter_ns()-snapshot_start)
                self._reject(entry,kind,code,wall,mono,'snapshot_error_'+type(error).__name__,'CaptureErrors');self._observe('CallbackDuration',time.perf_counter_ns()-start)
            return False
        snapshot_end=time.perf_counter_ns();enqueue_start=snapshot_end
        # Only bounded Queue operations and accounting: no SDK, conversion or I/O.
        with self._state_lock:
            c['SnapshotInFlight']-=1;self._observe('SnapshotDuration',snapshot_end-snapshot_start)
            if not self._enabled:self._reject(entry,kind,code,wall,mono,'disabled_after_snapshot','DisabledEvents');ok=False
            else:
                try:
                    e=replace(e,enqueued_perf_ns=time.perf_counter_ns());self.queue.put_nowait(e)
                    c['Accepted']+=1;c['QueueDepth']+=1;c['MaxQueueDepth']=max(c['MaxQueueDepth'],c['QueueDepth']);self._available.set();ok=True
                except Full:self._reject(entry,kind,code,wall,mono,'queue_overflow','QueueOverflow');ok=False
                except Exception as error:self._reject(entry,kind,code,wall,mono,'enqueue_error_'+type(error).__name__,'CaptureErrors');ok=False
            self._observe('QueueEnqueueDuration',time.perf_counter_ns()-enqueue_start);self._observe('CallbackDuration',time.perf_counter_ns()-start)
            return ok
    def connection(self,resp_code,event_code):return self.capture('Connection',None,{'resp_code':str(resp_code),'event_code':int(event_code)})
    def take_batch(self,limit=256,timeout=.2):
        if limit<=0:raise ValueError('positive batch limit required')
        self._available.wait(timeout)
        with self._state_lock:
            batch=[]
            for _ in range(limit):
                try:e=self.queue.get_nowait()
                except Empty:break
                batch.append(e);self._writer_ids.add(e.callback_entry_sequence);self._observe('QueueAge',max(0,time.perf_counter_ns()-e.enqueued_perf_ns))
            n=len(batch);self._counts['QueueDepth']-=n;self._counts['WriterInFlight']+=n
            if self.queue.empty():self._available.clear()
            return batch
    def assigned(self,batch):
        with self._state_lock:
            if batch:self._counts['LastLocalEventSequence']=max(self._counts['LastLocalEventSequence'],batch[-1].local_sequence)
    def committed(self,batch):
        with self._state_lock:
            ids={e.callback_entry_sequence for e in batch}
            if len(ids)!=len(batch) or not ids<=self._writer_ids:raise ValueError('duplicate or unknown acknowledgement')
            self._writer_ids-=ids;self._counts['WriterInFlight']-=len(batch);self._counts['CommittedEvents']+=len(batch)
    def fail_pending(self,batch):
        with self._state_lock:
            self._enabled=False;tail=[]
            while not self.queue.empty():tail.append(self.queue.get_nowait())
            pending=list(batch)+tail
            if len(batch)!=self._counts['WriterInFlight']:raise ValueError('writer accounting mismatch')
            self._counts['WriterInFlight']=0;self._counts['QueueDepth']=0;self._writer_ids.clear();self._available.clear()
            self._counts['UncommittedEvents']+=len(pending);self._failed.extend(pending)
            return pending
    def drain_diagnostics(self):
        with self._state_lock:
            items=list(self._diagnostics);self._diagnostics.clear();return items
    def peek_diagnostics(self):
        with self._state_lock:return list(self._diagnostics)
    def ack_diagnostic(self,entry):
        with self._state_lock:
            if not self._diagnostics or self._diagnostics[0]['CallbackEntrySequence']!=entry:raise ValueError('diagnostic acknowledgement order')
            self._diagnostics.popleft()
    def stats(self):
        with self._state_lock:
            c=dict(self._counts)
            c.update(CaptureRunId=self.run_id,Mode=self.mode,Enabled=self._enabled,AdmissionClosed=getattr(self,'_admission_closed',False),QueueCapacity=self.queue.maxsize,DiagnosticQueueDepth=len(self._diagnostics),DiagnosticCapacity=self._diagnostic_capacity,LastErrorType=self.last_error_type,SourceVersion=SOURCE_VERSION,LocalSequenceDefinition=SEQUENCE_DEFINITION,LegacyCaptureContentionStatus='not_applicable_v2_no_try_lock_rejection',DataQualificationValid=(self._enabled and c['DroppedEvents']==0 and c['DiagnosticDroppedEvents']==0 and c['UncommittedEvents']==0 and not self._recovery_unknown),RecoveryCoverageUnknown=self._recovery_unknown)
            c['ReceivedConservationValid']=c['ReceivedCallbacks']==c['Accepted']+c['DroppedEvents']+c['SnapshotInFlight']
            c['AcceptedConservationValid']=c['Accepted']==c['CommittedEvents']+c['QueueDepth']+c['WriterInFlight']+c['UncommittedEvents']
            return c
    def metrics(self):
        with self._state_lock:
            snapshot={name:{'samples':list(m['samples']),'count':m['count'],'max':m['max']} for name,m in self._metrics.items()}
        out={}
        for name,m in snapshot.items():
            s=sorted(m['samples']);out[name]={'count':m['count'],'sample_count':len(s),'window':'last_4096','max_ms':m['max']/1e6}
            for p in [50,95,99]:out[name]['p'+str(p)+'_ms']=s[min(len(s)-1,math.ceil(p/100*len(s))-1)]/1e6
        return out
