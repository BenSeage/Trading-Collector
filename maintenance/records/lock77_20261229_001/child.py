"""Test process only. The stop76 stand-in service, with a thread that holds the queue lock for HOLD seconds."""
import runpy,sys,threading,time
from pathlib import Path
hold=sys.argv.pop();only_loop=hold=='loop';hold=0 if only_loop else float(hold);release=Path(sys.argv[1]);sys.path[:0]=[str(release/'src'),sys.argv[4]]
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
    if only_loop:
        read,began=capture.status,time.monotonic()
        def status():
            nonlocal began
            if began and time.monotonic()-began>6 and sys._getframe(1).f_code.co_name=='run':
                began=None;print('UNREADABLE',flush=True)
                return {'CaptureRunId':capture.ingress.run_id,'FIFOReadError':'fifo_status_lock_timeout'}
            return read()
        capture.status=status
    threading.Thread(target=busy,daemon=True).start();return capture
service.make_capture=wrapped
runpy.run_path(str(Path(__file__).resolve().parents[1]/'stop76_20261228_001/child.py'),run_name='__main__')
