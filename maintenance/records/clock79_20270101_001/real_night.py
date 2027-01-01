"""The actual 2026-12-31 night, read only, through the same scan. Run only while the market is closed. No SDK, network or write.
Usage: real_night.py source|<slot>"""
import json,sys,time
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent;NAME=sys.argv[1]
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
from independent_collector import VERSION,gap_coverage as cover
from independent_collector.calendar_manager import open_bundle
from independent_collector.common import aware,load
new=int(VERSION[-3:])>=79
calendar=open_bundle(Path(load(W/'research_live/independent_market_collector_v3/metadata/calendar/active.json')['folder']))[0]
run=W/'research_live/independent_market_collector_v3/live/IMDC_R077_20261231T020333Z_54f3d8c6'
cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes());cfg['night_repair_seed']={}
keep={};seconds=[]
for _ in range(3):
    t=time.monotonic()
    result=cover.observe(cfg,calendar,aware('2027-01-01T09:30:00+08:00'),run/'capture.sqlite3',[],load(run/'actual_contract_catalog.json'),[],[],**({'progress':keep} if new else {}))
    seconds.append(round(time.monotonic()-t,1))
    row=next(r for r in result['rows'] if (r['scope']['day'],r['scope']['session'],r['scope']['product'])==('2027-01-04','night','TMF'))
    print(seconds[-1],'s',row['wait_reason'],row['warnings'],[(r.get('scope',[''])[:2],r['reason']) for r in result['source_review']])
ref=row.get('night_reference')
value=dict(version=VERSION,seconds=seconds,wait_reason=row['wait_reason'],planned=any(c['day']=='2027-01-04' for c in result['candidates']),
           reference=ref and dict(basis=ref['basis'],volume=ref['volume'],close_observed=ref['close_observed'],spans=len(ref['spans']),rows=sum(s['rows'] for s in ref['spans'])))
(F/f'real-{NAME}.json').write_text(json.dumps(value,indent=1),encoding='utf-8');print(value)
