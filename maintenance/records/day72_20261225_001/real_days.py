"""Read-only check of the closed-day rule against real broker data. No SDK, network or writes.
Usage: real_days.py source|<slot>            every stored whole-day answer since 2024-07
       real_days.py source|<slot> 12:00      also today, a real closure, as if it had been forecast open until that time"""
import sys,json,sqlite3,types
from datetime import datetime,timezone
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
R=MT/'source' if sys.argv[1]=='source' else MT/'slots'/sys.argv[1]/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and 'mode=ro' not in str(args[0]):raise RuntimeError('read only')
sys.addaudithook(guard)
from independent_collector import VERSION,calendar_manager as cm,gap_coverage
from independent_collector.common import Calendar,load,TPE
M=W/'research_live/independent_market_collector_v3/metadata'
calendar=cm.open_bundle(Path(load(M/'calendar/active.json')['folder']))[0]
dates=set(calendar.dates)|{s['trading_date'] for s in load(R/'policies/TMF_HISTORY_2024_2025.json')['sessions']}
db=sqlite3.connect((M/'jobs.sqlite3').as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
state=types.SimpleNamespace(db=db);tally={}
for (day,) in db.execute("SELECT day FROM jobs WHERE product='TMF'").fetchall():
    tally.setdefault(('open' if day in dates else 'closed',cm.broker_answer(state,day)),[]).append(day)
print(json.dumps({f'{k[0]} day, day trades {k[1]}':[len(v),sorted(v)[:8]] for k,v in tally.items()},ensure_ascii=False,indent=1))
# Both were typhoon closures announced the evening before. The annual calendar still lists them as open.
assert tally.get(('open',False),[])==['2026-07-10','2026-10-23'] and ('closed',True) not in tally
if len(sys.argv)>2:
    now=datetime.now(timezone.utc);today=now.astimezone(TPE).date().isoformat()
    assert today not in dates,'today is an open day'
    sessions=[{k:v for k,v in s.items() if k not in ('begin','finish')} for s in calendar.sessions]
    sessions.append({'session_id':today+'-day','trading_date':today,'kind':'day','start':today+'T08:45:00+08:00','end':today+'T'+sys.argv[2]+':00+08:00','end_by_contract_month':{}})
    forecast=Calendar({**calendar.value,'sessions':sessions})
    cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());live=Path(cfg['live_storage_root'])
    active=max(live.glob('IMDC_*/capture.sqlite3'),key=lambda p:p.parent.stat().st_ctime)
    contracts=load(active.with_name('actual_contract_catalog.json'))
    out=gap_coverage.observe(cfg,forecast,now,active,[],contracts,[],[])
    print(active.parent.name,out['days'],[r for r in out['source_review']][:4],out['elapsed_ms'])
    row=next(r for r in out['days'] if r['day']==today);assert row=={'day':today,'trades':False,'silent_runs':[active.parent.name]},row
print(VERSION,'ok')
