"""Read-only preview. Serves preview-dist on 127.0.0.1 and never forwards bootstrap or control calls.

preview.py PORT live             relay GET /api from the running Dashboard
preview.py PORT closed|fault F   replay a saved status file F as labelled synthetic data
"""
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
import datetime,http.client,json,sys,time
port,mode=int(sys.argv[1]),sys.argv[2]
dist=Path(__file__).resolve().parent/'preview-dist'
def scene():
    s=json.loads(Path(sys.argv[3]).read_bytes());h=s['health'];now=datetime.datetime.now(datetime.timezone.utc)
    s['synthetic']=True;s['observed_at']=now.isoformat()
    if mode=='closed':
        h['current_official_session']=None;s['historical_scheduler'].update(market_status='CLOSED',execution_state='downloading',queued_jobs=5);h['history_pending']=True
        for p in s['series']:p['rate']=0
    else:
        h['capture'].update(CaptureErrors=3);h['history_paused']=True
        sess=h['current_official_session'];tz=datetime.timezone(datetime.timedelta(hours=8));day=now.astimezone(tz).date().isoformat()
        sess.update(start=(now-datetime.timedelta(hours=3)).isoformat(),end=(now+datetime.timedelta(hours=2)).isoformat())
        a=now-datetime.timedelta(hours=2);b=a+datetime.timedelta(minutes=18)
        for r in s['history']['capture_gaps']['rows']:
            if r['scope']['day']==sess['trading_date'] and r['scope']['session']==sess['kind']:
                r['observed']=[{'first':sess['start'],'last':a.isoformat()},{'first':b.isoformat(),'last':now.isoformat()}]
                if r['scope']['channel']=='Tick':r['interruptions']=[{'from':a.isoformat(),'to':b.isoformat(),'reason':'SDK_disconnect'}]
        for i,r in enumerate(s['live']):
            r['last_callback_wall_ns']=int((time.time()-(400 if i==4 else 1))*1e9);r['accepted_real']=None
    return s
class H(SimpleHTTPRequestHandler):
    def __init__(self,*a):super().__init__(*a,directory=str(dist))
    def log_message(self,*a):pass
    def do_POST(self):self.send_error(403)
    def do_GET(self):
        if not self.path.startswith('/api/'):return super().do_GET()
        if self.path.startswith('/api/bootstrap') or self.path.startswith('/api/control'):return self.send_error(403)
        try:
            if mode=='live':
                c=http.client.HTTPConnection('127.0.0.1',5191,timeout=30);c.request('GET',self.path);r=c.getresponse()
                self.send_response(r.status);self.send_header('Content-Type',r.getheader('Content-Type'));self.end_headers()
                while data:=r.read1(65536):self.wfile.write(data);self.wfile.flush()
            elif self.path=='/api/events':
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
                while True:
                    self.wfile.write(('event: snapshot\ndata: '+json.dumps(scene())+'\n\n').encode());self.wfile.flush();time.sleep(1)
            else:self.send_error(404)
        except OSError:pass
        self.close_connection=True
ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
