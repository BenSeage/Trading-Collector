"""SDK-free, file-only coordination of approved owners. No market/account/SDK access."""
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime,timezone
import ctypes,hashlib,json,msvcrt,os,time,uuid

def canonical(v):return json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def read(p):
    p=Path(p)
    if p.stat().st_size>262144:raise RuntimeError('coordination_metadata_bound')
    return json.loads(p.read_text(encoding='utf-8-sig'))
def atomic(p,v):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.part')
    with tmp.open('xb') as f:f.write(canonical(v));f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)

def process_identity(pid):
    from ctypes import wintypes as w
    k=ctypes.WinDLL('kernel32',use_last_error=True);k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD];k.OpenProcess.restype=w.HANDLE
    k.GetProcessTimes.argtypes=[w.HANDLE]+[ctypes.POINTER(w.FILETIME)]*4;k.GetExitCodeProcess.argtypes=[w.HANDLE,ctypes.POINTER(w.DWORD)];k.CloseHandle.argtypes=[w.HANDLE]
    h=k.OpenProcess(0x1000,False,pid) # QUERY_LIMITED_INFORMATION only; no unnecessary SYNCHRONIZE right.
    if not h:
        if ctypes.get_last_error()==87:return {'exists':False}
        raise RuntimeError('registered_owner_process_identity_unavailable')
    try:
        code=w.DWORD();a,b,c,d=(w.FILETIME() for _ in range(4))
        if not k.GetExitCodeProcess(h,ctypes.byref(code)) or not k.GetProcessTimes(h,*(ctypes.byref(x) for x in (a,b,c,d))):raise RuntimeError('registered_owner_process_identity_unavailable')
        return {'exists':code.value==259,'created_100ns':(a.dwHighDateTime<<32)+a.dwLowDateTime}
    finally:k.CloseHandle(h)

class Coordination:
    def __init__(self,policy_path,*,expected_sha=None,clock=time.time,mono=time.monotonic_ns,inspect=process_identity):
        self.path=Path(policy_path);raw=self.path.read_bytes();self.sha=hashlib.sha256(raw).hexdigest();self.p=read(self.path)
        if expected_sha is not None and self.sha!=expected_sha:raise RuntimeError('coordination_policy_changed')
        if self.p.get('SchemaVersion')!='IMDC_OWNER_COORDINATION_v1' or self.p.get('Approved') is not True or not self.p.get('ApprovalReference'):raise RuntimeError('coordination_not_approved')
        if self.p.get('MaxConnections')!=5 or self.p.get('LoginDeadlineSeconds')!=180 or self.p.get('LogoutDeadlineSeconds')!=120 or self.p.get('HealthMaximumAgeSeconds')!=90:raise RuntimeError('coordination_limits_changed')
        self.root=Path(self.p['Root']);self.root.mkdir(parents=True,exist_ok=True);self.clock=clock;self.mono=mono;self.inspect=inspect
    def stamp(self):return datetime.fromtimestamp(self.clock(),timezone.utc).isoformat()
    @contextmanager
    def locked(self):
        with (self.root/'lock').open('a+b') as f:
            if f.tell()==0:f.write(b'0');f.flush()
            end=time.monotonic()+2
            while True:
                try:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1);break
                except OSError:
                    if time.monotonic()>end:raise RuntimeError('coordination_lock_timeout')
                    time.sleep(.01)
            try:yield
            finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
    def load(self):
        if hashlib.sha256(self.path.read_bytes()).hexdigest()!=self.sha:raise RuntimeError('coordination_policy_changed')
        p=self.root/'state.json'
        if not p.exists():
            if any((self.root/'events').glob('*.json')):raise RuntimeError('coordination_state_missing_preserve_attempts')
            return {'SchemaVersion':'IMDC_OWNER_STATE_v1','policy_sha256':self.sha,'owners':{},'attempts':{},'active':None,'event_sequence':0,'last_event_sha256':None}
        s=read(p);check=dict(s);stored=check.pop('record_sha256',None)
        if digest(check)!=stored or s['policy_sha256']!=self.sha:raise RuntimeError('coordination_state_integrity_or_policy')
        events=list((self.root/'events').glob('*.json'))
        if len(events)>4096 or len(events)!=s['event_sequence'] or not set(s['owners']).issubset(self.p['Owners']):raise RuntimeError('coordination_journal_or_owner_set_inconsistent')
        return check
    def save(self,s,kind=None,detail=None):
        if kind:
            n=s['event_sequence']+1;e={'sequence':n,'previous_sha256':s['last_event_sha256'],'at':self.stamp(),'kind':kind,'detail':detail};sha=digest(e);p=self.root/'events'/(str(n).zfill(12)+'-'+sha+'.json');p.parent.mkdir(exist_ok=True)
            with p.open('xb') as f:f.write(canonical(e));f.flush();os.fsync(f.fileno())
            s.update(event_sequence=n,last_event_sha256=sha)
        atomic(self.root/'state.json',{**s,'record_sha256':digest(s)})
    def binding(self,i):
        p=self.p['Owners'].get(i.get('owner_id'))
        if not p or any(i.get(k)!=p.get(k) for k in ('role','source_sha256','tool_sha256')):raise RuntimeError('registered_owner_source_or_tool_mismatch')
        if p.get('run_id') is not None and i.get('run_id')!=p['run_id']:raise RuntimeError('registered_owner_run_mismatch')
        if not i.get('run_id') or not i.get('boot_id') or i.get('pid')!=os.getpid():raise RuntimeError('owner_must_publish_own_identity')
        actual=self.inspect(i['pid'])
        if actual.get('exists') is not True or actual.get('created_100ns')!=i.get('process_created_100ns'):raise RuntimeError('registered_owner_PID_reused_or_unknown')
        return p
    def identity(self,owner_id,source_sha,tool_sha,run_id,boot_id):
        return {'owner_id':owner_id,'role':self.p['Owners'][owner_id]['role'],'source_sha256':source_sha,'tool_sha256':tool_sha,'run_id':run_id,'boot_id':boot_id,'pid':os.getpid(),'process_created_100ns':self.inspect(os.getpid())['created_100ns']}
    def register(self,i,*,dead_owner_decisions=()):
        self.binding(i)
        with self.locked():
            s=self.load();old=s['owners'].get(i['owner_id'])
            if old and i['owner_id'] in s.get('cleanup',{}) and (old['run_id'],old['boot_id'])!=(i['run_id'],i['boot_id']):raise RuntimeError('owner_cleanup_awaiting_peer_usage')
            if old and any(old.get(k)!=i[k] for k in ('run_id','boot_id','pid','process_created_100ns')) and old['state'] not in ('CLOSED','OFFLINE'):
                if i['role']!='collector' or not dead_owner_decisions or self.inspect(old['pid']).get('exists') is not False:raise RuntimeError('previous_owner_boundary_unknown')
                self.save(s,'COLLECTOR_DEAD_OWNER_INVALIDATION',{'old':old,'existing_decisions':list(dead_owner_decisions),'logout_invented':False})
                if s.get('active',{} ) and s['active']['owner_id']==i['owner_id']:s['active']=None
            if old and all(old.get(k)==i[k] for k in ('run_id','boot_id')):raise RuntimeError('owner_run_already_registered_no_replacement')
            s['owners'][i['owner_id']]={**i,'state':'OFFLINE','actual_sessions':0,'observed_at':self.stamp(),'observed_epoch':self.clock(),'changed_epoch':self.clock(),'closed_evidence':None}
            self.save(s,'OWNER_REGISTERED',i)
    def own(self,s,i):
        self.binding(i);o=s['owners'].get(i['owner_id'])
        if not o or any(o.get(k)!=i[k] for k in ('run_id','boot_id','pid','process_created_100ns','source_sha256','tool_sha256')):raise RuntimeError('owner_identity_changed')
        return o
    def heartbeat(self,i):
        with self.locked():
            s=self.load();o=self.own(s,i);o.update(observed_at=self.stamp(),observed_epoch=self.clock());self.save(s)
    def check_record(self,o):
        p=self.p['Owners'][o['owner_id']]
        if any(o.get(k)!=p.get(k) for k in ('role','source_sha256','tool_sha256')) or p.get('run_id') is not None and p['run_id']!=o['run_id']:raise RuntimeError('registered_owner_binding_changed')
        if o['state']=='CLOSED':
            if not o.get('closed_evidence',{}).get('closed'):raise RuntimeError('closed_owner_proof_missing')
            return
        age=self.clock()-o['observed_epoch']
        if age<0:raise RuntimeError('registered_owner_clock_anomaly')
        if age>90:raise RuntimeError('registered_owner_health_stale')
        actual=self.inspect(o['pid'])
        if actual.get('exists') is not True or actual.get('created_100ns')!=o['process_created_100ns']:raise RuntimeError('registered_owner_PID_reused_or_unknown')
        if o['state']=='UNKNOWN':raise RuntimeError('registered_owner_session_unknown')
    def begin(self,i,action):
        if action not in ('LOGIN_PENDING','LOGOUT_PENDING'):raise ValueError('transition_action')
        if action=='LOGOUT_PENDING':return self.begin_cleanup(i)
        with self.locked():
            s=self.load();o=self.own(s,i);active=s['active']
            if s.get('cleanup'):raise RuntimeError('owner_cleanup_inflight_no_new_login')
            if active and active['owner_id']!=i['owner_id']:
                prior=s['owners'][active['owner_id']]
                if prior['state']!='CLOSED' or not prior.get('closed_evidence',{}).get('closed'):raise RuntimeError('another_owner_transition_inflight')
                s['active']=None # normal terminal proof, not a guessed expiration or Collector dependency
            elif active and active['owner_id']==i['owner_id'] and active['action']==action:
                self.deadline(active)
                if action=='LOGIN_PENDING':raise RuntimeError('login_attempt_already_consumed')
                return active['id'] # checking a pending logout does not renew its deadline
            for other in s['owners'].values():
                if other['owner_id']!=i['owner_id']:self.check_record(other)
            if action=='LOGIN_PENDING':
                key=i['owner_id']+':'+i['run_id']
                if key in s['attempts'] or o['state']!='OFFLINE':raise RuntimeError('login_attempt_already_consumed')
                if len(s['attempts'])>=4096:raise RuntimeError('coordination_attempt_history_bound')
                s['attempts'][key]={'reserved_at':self.stamp(),'source_sha256':i['source_sha256'],'tool_sha256':i['tool_sha256']}
                before=sum((x.get('actual_sessions') or 0) for x in s['owners'].values());after=before+1;actual=None;deadline=180
            else:
                if o['state']=='CLOSED':return None
                before=sum((x.get('actual_sessions') if x.get('actual_sessions') is not None else 1) for x in s['owners'].values());after=max(0,before-1);actual=o.get('actual_sessions');deadline=120
            if not 0<=before<=5 or not 0<=after<=5:raise RuntimeError('coordination_capacity_exceeded')
            token={'id':uuid.uuid4().hex,'owner_id':i['owner_id'],'run_id':i['run_id'],'action':action,'before_count':before,'after_count':after,'created_epoch':self.clock(),'deadline_epoch':self.clock()+deadline,'deadline_monotonic_ns':self.mono()+deadline*10**9,'duration_seconds':deadline}
            s['active']=token;o.update(state=action,actual_sessions=actual,changed_epoch=self.clock(),observed_epoch=self.clock(),observed_at=self.stamp())
            self.save(s,action,token);return token['id']
    def begin_cleanup(self,i):
        """Reduction-only own logout. Peer faults never grant or deny this responsibility."""
        with self.locked():
            s=self.load();o=self.own(s,i)
            if o['state']=='CLOSED':return None
            cleanup=s.setdefault('cleanup',{})
            if i['owner_id'] in cleanup:return cleanup[i['owner_id']]['id'] # never renew an expired observation window
            superseded=s['active'] if s['active'] and s['active']['owner_id']==i['owner_id'] else None
            # Only this owner's transition can be superseded by its cleanup. Never remove a peer UNKNOWN/transition.
            if superseded:s['active']=None
            token={'id':uuid.uuid4().hex,'owner_id':i['owner_id'],'run_id':i['run_id'],'action':'LOGOUT_PENDING',
                   'created_epoch':self.clock(),'deadline_epoch':self.clock()+120,'deadline_monotonic_ns':self.mono()+120*10**9,
                   'duration_seconds':120,'reduction_only':True,'new_login_or_shared_operation_allowed':False,
                   'own_prior_state':o['state'],'own_prior_actual_sessions':o['actual_sessions'],'superseded_own_transition':superseded}
            cleanup[i['owner_id']]=token;o.update(state='LOGOUT_PENDING',changed_epoch=self.clock(),observed_epoch=self.clock(),observed_at=self.stamp())
            self.save(s,'OWN_REDUCTION_ONLY_CLEANUP',token);return token['id']
    def login_returned(self,i):
        with self.locked():
            s=self.load();o=self.own(s,i)
            if o['state']!='LOGIN_PENDING':raise RuntimeError('login_return_without_transition')
            o['actual_sessions']=1;self.save(s,'LOGIN_RETURNED',{'owner_id':i['owner_id'],'not_yet_qualified':True})
    def connected(self,i,usage):
        with self.locked():
            s=self.load();o=self.own(s,i);t=s['active'];self.deadline(t)
            if not t or t['owner_id']!=i['owner_id'] or t['action']!='LOGIN_PENDING' or type(usage.get('connections')) is not int or usage['connections']!=t['after_count']:raise RuntimeError('same_API_first_usage_not_exact')
            o.update(state='CONNECTED',actual_sessions=1,changed_epoch=self.clock(),observed_epoch=self.clock(),observed_at=self.stamp(),last_same_API_usage=usage)
            if not any(x['owner_id']!=i['owner_id'] and x['state']=='CONNECTED' for x in s['owners'].values()):s['active']=None
            self.save(s,'CONNECTED',{'owner_id':i['owner_id'],'usage':usage,'awaiting_peer_observation':s['active'] is not None})
    def closed(self,i,proof):
        with self.locked():
            s=self.load();o=self.own(s,i)
            # Capacity Session closure is separate from Engine admission / lifecycle review.
            confirmed=type(proof.get('logoutConfirmed')) is int and proof['logoutConfirmed']==1
            no_sdk=proof.get('no_SDK_created') is True and proof.get('registryClean') is True
            if proof.get('closed') is not True or not (confirmed or no_sdk):raise RuntimeError('normal_logout_proof_required')
            o.update(state='CLOSED',actual_sessions=0,closed_evidence=proof,changed_epoch=self.clock(),observed_epoch=self.clock(),observed_at=self.stamp())
            peers=[x for x in s['owners'].values() if x['owner_id']!=i['owner_id']]
            if all(x['state'] in ('CLOSED','OFFLINE') for x in peers):
                for oid in list(s.get('cleanup',{})):
                    if s['owners'][oid]['state']=='CLOSED':del s['cleanup'][oid]
            if s['active'] and s['active']['owner_id']==i['owner_id'] and not any(x['owner_id']!=i['owner_id'] and x['state']=='CONNECTED' for x in s['owners'].values()):s['active']=None
            self.save(s,'CLOSED',{'owner_id':i['owner_id'],'proof':proof})
    def unknown(self,i,reason):
        with self.locked():
            s=self.load();o=self.own(s,i);o.update(state='UNKNOWN',actual_sessions=None,observed_epoch=self.clock(),observed_at=self.stamp());self.save(s,'UNKNOWN',{'owner_id':i['owner_id'],'reason':reason})
    def deadline(self,t):
        state=self.deadline_state(t)
        if state=='EXPIRED':raise RuntimeError('owner_transition_expired')
    def deadline_state(self,t):
        if not t:return 'NONE'
        if self.clock()<t['created_epoch']:raise RuntimeError('owner_transition_clock_anomaly')
        if self.clock()>t['deadline_epoch'] or self.mono()>t['deadline_monotonic_ns']:return 'EXPIRED'
        return 'CURRENT'
    def observe(self,observer_id,own_sessions=1,*,purpose='admission'):
        if purpose not in ('admission','continuation','history'):raise ValueError('capacity_observation_purpose')
        with self.locked():
            s=self.load();t=s['active'];minimum=maximum=own_sessions;owners=[];blocked=[]
            continuing=purpose=='continuation'
            if continuing:
                own=s['owners'].get(observer_id)
                if own_sessions!=1 or not own or own['state']!='CONNECTED' or own.get('actual_sessions')!=1:raise RuntimeError('existing_own_session_not_connected')
                self.check_record(own)
            for token in ([t] if t else [])+list(s.get('cleanup',{}).values()):
                state=self.deadline_state(token)
                if state=='EXPIRED':
                    if not continuing or token['owner_id']==observer_id:self.deadline(token)
                    blocked.append('peer_transition_expired:'+token['owner_id'])
            for oid,p in self.p['Owners'].items():
                if oid==observer_id:continue
                o=s['owners'].get(oid)
                if o is None:
                    if p.get('AbsentMeansNotStarted') is True:continue
                    raise RuntimeError('registered_owner_health_unavailable')
                uncertain=continuing and (o['state']=='UNKNOWN' or any(x.endswith(':'+oid) for x in blocked))
                if uncertain:
                    # A previously registered, exact owner occupies up to its ONE approved
                    # SDK slot. Neither a deadline nor PID exit proves remote logout.
                    if any(o.get(k)!=p.get(k) for k in ('role','source_sha256','tool_sha256')) or p.get('run_id') is not None and p['run_id']!=o['run_id']:raise RuntimeError('registered_owner_binding_changed')
                    if o['role'] not in ('collector','engine_production','engine_simulation'):raise RuntimeError('unknown_peer_capacity_unbounded')
                    actual=self.inspect(o['pid'])
                    if actual.get('exists') is True and actual.get('created_100ns')!=o['process_created_100ns']:raise RuntimeError('registered_owner_PID_reused_or_unknown')
                    lo,hi=0,1;blocked.append('peer_session_unresolved:'+oid)
                else:
                    self.check_record(o)
                    lo=hi=None
                if uncertain:pass
                elif oid in s.get('cleanup',{}) and o['state'] in ('LOGOUT_PENDING','CLOSED'):lo,hi=0,1
                elif t and t['owner_id']==oid:lo,hi=0,1
                elif o['state']=='CONNECTED':lo=hi=1
                elif o['state'] in ('OFFLINE','CLOSED'):lo=hi=0
                else:raise RuntimeError('owner_transition_evidence_missing')
                minimum+=lo;maximum+=hi
                if hi:owners.append({**{k:o[k] for k in ('role','source_sha256','tool_sha256','pid','run_id','boot_id','state','actual_sessions')},'session_lower_bound':lo,'session_upper_bound':hi,'effective_state':'UNKNOWN' if uncertain else o['state']})
            if maximum>5:raise RuntimeError('coordination_capacity_exceeded')
            return {'purpose':purpose,'allowed_connections':list(range(minimum,maximum+1)),'nominal_connections':maximum,'owners':owners,'transition':t,'cleanup':s.get('cleanup',{}),'unresolved_reasons':blocked,'history_pause_required':bool(t or s.get('cleanup') or blocked),'policy_sha256':self.sha}
    def acknowledge_usage(self,observer_id,actual,sample_started):
        with self.locked():
            s=self.load();t=s['active']
            # Retire only proven CLOSED cleanup windows after a fresh peer sample equals the fully known stable count.
            known=all(x['state'] in ('CONNECTED','CLOSED','OFFLINE') and type(x.get('actual_sessions')) is int for x in s['owners'].values())
            retired=[]
            if known:
                expected=sum(x['actual_sessions'] for x in s['owners'].values())
                for oid,cleanup in list(s.get('cleanup',{}).items()):
                    owner=s['owners'][oid]
                    if oid!=observer_id and owner['state']=='CLOSED' and sample_started>=owner['changed_epoch'] and actual==expected:
                        del s['cleanup'][oid];retired.append(cleanup['id'])
            if retired:self.save(s,'CLOSED_CLEANUP_OBSERVED',{'observer_id':observer_id,'cleanup_ids':retired,'actual_connections':actual})
            if not t or t['owner_id']==observer_id:return
            if self.deadline_state(t)=='EXPIRED':return # continuation observation never retires an unresolved peer
            o=s['owners'][t['owner_id']]
            if o['state'] in ('CONNECTED','CLOSED') and actual==t['after_count'] and sample_started>=o['changed_epoch']:
                s['active']=None;self.save(s,'TRANSITION_OBSERVED',{'observer_id':observer_id,'transition_id':t['id'],'actual_connections':actual})
