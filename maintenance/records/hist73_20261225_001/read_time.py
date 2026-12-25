"""Dashboard read time on the live ledger, read-only. Usage: read_time.py <slot>"""
import sys,json,time,statistics,sqlite3
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent;R=MT/'slots'/sys.argv[1]/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]):raise RuntimeError('read only')
sys.addaudithook(guard)
from datetime import datetime,timezone
from independent_collector import cli,dashboard_projection as dp
path=W/'research_live/independent_market_collector_v3/metadata/jobs.sqlite3'
cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());cal=cli.effective_calendar(cfg)
cache={};read=[];show=[];failed=0
for n in range(60):
    a=time.perf_counter()
    try:d=dp.read_metadata(path,cache)
    except (TimeoutError,sqlite3.OperationalError):failed+=1;time.sleep(.3);continue
    b=time.perf_counter();time.sleep(.1);b2=time.perf_counter();v=dp.historical(cfg,cal,d,datetime.now(timezone.utc));c=time.perf_counter()
    read.append((b-a)*1000);show.append((c-b2)*1000)
s=v['summary'];print(sys.argv[1],'days',s['processed_eight_days'],'/',s['completed_days'],'read ms median',round(statistics.median(read),1),'max',round(max(read),1),'| view ms',round(statistics.median(show),1),'max',round(max(show),1),'| timeouts',failed)
