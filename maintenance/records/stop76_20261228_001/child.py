"""Test process only. Runs the real service loop with a stand-in broker interface. No SDK or network."""
import json,sys,threading,time,types,uuid
from pathlib import Path
release,cfg_path,fault=Path(sys.argv[1]),sys.argv[2],sys.argv[3]
sys.path[:0]=[str(release/'src'),sys.argv[4]]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event=='socket.connect' and args[1][0] not in ('127.0.0.1','::1'):raise RuntimeError('network forbidden')
sys.addaudithook(guard)
from independent_collector import service,owner as om,operation_policy,session_recovery
from independent_collector.capture import runtime
from independent_collector.common import digest
class TokenError(Exception):pass
class ServerError(Exception):pass
class Api:
    def __init__(self):
        self.dead=False;self.contracts=types.SimpleNamespace(get=lambda c:types.SimpleNamespace(code=c),info=None)
    def login(self,**kw):
        if fault=='login':raise ServerError('login failed')
        if fault in ('link','token','flaky','unsub'):threading.Timer(3,self.fail).start()
    def fail(self):
        self.dead=True
        if fault in ('link','unsub'):self.event(0,12,'','')
    def usage(self,timeout):
        if self.dead and fault=='token':raise TokenError('StatusCode: 401, Detail: Token is expired')
        return {'connections':1,'bytes':1,'limit_bytes':100,'remaining_bytes':99}
    def subscribe(self,c,quote_type):pass
    def unsubscribe(self,c,quote_type):
        if self.dead:raise ServerError('NotReady')
    def logout(self):
        if self.dead and fault!='unsub' or fault=='login':raise ServerError('SessionNotEstablished')
    def set_event_callback(self,f):self.event=f
    def set_on_tick_fop_v1_callback(self,f):pass
    def set_on_bidask_fop_v1_callback(self,f):pass
cfg=json.loads(Path(cfg_path).read_bytes())
permit={'source_sha256':'0'*64,'policy_sha256':'1'*64,'operation_mode':'long_term','history_download_approved':True,'user_reference':'synthetic test','valid_until':None}
service.authority=lambda *a,**k:permit;service.credentials=lambda *a:{};service.validate_config=lambda c:c
service.real_factory=lambda p:(Api(),types.SimpleNamespace(QuoteType=types.SimpleNamespace(Tick='Tick')))
service.public_status=lambda *a:{'state':'APPROVED'};service.USAGE_INTERVAL_SECONDS=1
operation_policy.policy=lambda *a:{'AllowConfirmedDeadOwnerInvalidation':True}
om.attach_capture=lambda *a:None
names={'TMFR1':'TMFA7','TXFR1':'TXFA7','MXFR1':'MXFA7'}
runtime.contract_info=lambda a,alias,*x:(None,names.get(alias,alias),{'ContractMonth':'202701'})
om.Owner.disconnect_expired=lambda self,now=None:self.disconnected_since is not None
try:service.run(cfg,'unused')
except BaseException as error:
    import traceback
    cause=error.__context__
    if cause:traceback.print_exception(type(cause),cause,cause.__traceback__,chain=False)
    raise
