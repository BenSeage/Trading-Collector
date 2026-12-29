"""Test process only. The stop76 stand-in service, with a thread that holds the queue lock for HOLD seconds."""
import runpy,sys,threading,time
from pathlib import Path
hold=float(sys.argv.pop());release=Path(sys.argv[1]);sys.path[:0]=[str(release/'src'),sys.argv[4]]
from independent_collector import service
make=service.make_capture
def wrapped(*a,**k):
    capture=make(*a,**k)
    def busy():
        time.sleep(4)
        for _ in range(5):
            capture.ingress.connection('200',16);time.sleep(.3)
        with capture.ingress._state_lock:time.sleep(hold)
        print('HELD',flush=True)
        while capture.ingress.enabled:capture.ingress.connection('200',16);time.sleep(.2)
    threading.Thread(target=busy,daemon=True).start();return capture
service.make_capture=wrapped
runpy.run_path(str(Path(__file__).resolve().parents[1]/'stop76_20261228_001/child.py'),run_name='__main__')
