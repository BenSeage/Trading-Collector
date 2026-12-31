"""Test process only. The stop76 stand-in service, with COMMITs that hang for the given seconds.
Arguments added to those of stop76: <seconds,seconds,...> <0|1 also hang the C volume probes>."""
import runpy,shutil,sys,threading,time
from pathlib import Path
probes=sys.argv.pop()=='1';plan=[float(x) for x in sys.argv.pop().split(',')];release=Path(sys.argv[1]);sys.path[:0]=[str(release/'src'),sys.argv[4]]
from independent_collector import service,writer_stages
began=time.monotonic();free=threading.Event();free.set()
class HungDB:
    """Below the writer's own stage journal, so the stage reads as a real COMMIT."""
    def __init__(self,db):self.db=db
    def __getattr__(self,key):return getattr(self.db,key)
    def execute(self,sql,*args):
        if sql.startswith('COMMIT') and plan and time.monotonic()-began>12:
            if probes:free.clear()
            print('HUNG',flush=True);time.sleep(plan.pop(0));free.set()
            if not plan:print('RELEASED',flush=True)
        return self.db.execute(sql,*args)
original=writer_stages._WriterDB.__init__
def bind(self,db,journal):original(self,HungDB(db),journal)
writer_stages._WriterDB.__init__=bind
usage=shutil.disk_usage
def disk_usage(path):
    free.wait();return usage(path)
shutil.disk_usage=disk_usage
make=service.make_capture
def wrapped(*a,**k):
    capture=make(*a,**k)
    def busy():
        while capture.ingress.enabled:capture.ingress.connection('200',16);time.sleep(.1)
    threading.Thread(target=busy,daemon=True).start();return capture
service.make_capture=wrapped
runpy.run_path(str(Path(__file__).resolve().parents[1]/'stop76_20261228_001/child.py'),run_name='__main__')
