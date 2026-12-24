"""Adopt a copy of the stopped run, then let the gap reader look at the copy and the live run (read only)."""
import sys,json,shutil,tempfile
from pathlib import Path
from datetime import datetime,timezone
import adopt_tail as A
from independent_collector import gap_coverage as G,relocation
from independent_collector.capture import storage
from independent_collector.calendar_manager import open_bundle
from independent_collector.common import load
relocation.binding_matches=G.binding_matches=lambda *a:True   # copies carry the original path
import independent_collector.capture.recovery as R
real=R.preflight
def preflight(db,tail,**k):
    b=storage.database_binding(db,k['expected_run_id'])
    return real(db,tail,**k)
A.preflight=preflight
run=load(A.META/'health.json')['capture_run_id'] if 'capture_run_id' in load(A.META/'health.json') else sorted(p.name for p in A.LIVE.glob('IMDC_R068*'))[-1]
calendar,_=open_bundle(Path(load(A.META/'calendar/active.json')['folder']))
with tempfile.TemporaryDirectory(dir=A.F,prefix='tmp-',ignore_cleanup_errors=True) as t:
    t=Path(t);folder=t/A.RUN;folder.mkdir()
    for p in (A.LIVE/A.RUN).iterdir():shutil.copy2(p,folder/p.name)
    print(json.dumps(A.adopt(folder,A.current_calendar(),t/'backup',apply=True))[:700])
    cfg={'live_storage_root':str(A.W),'archive_root':str(t/'none'),'historical_storage_root':str(t/'none'),'history_accounting':'usage_dynamic_v2'}
    out=G.observe(cfg,calendar,datetime.now(timezone.utc),A.LIVE/run/'capture.sqlite3',[folder/'capture.sqlite3'],load(A.LIVE/run/'actual_contract_catalog.json'),[],[])
    print(out['state'],out['source_review'],out['elapsed_ms'],'ms')
    print('active',run,[p.name for p in (A.LIVE/run).iterdir()])
    for r in out['rows']:
        print(r['scope']['contract'],r['scope']['channel'],r['scope']['session'],r['scope']['day'],[(c['first_total'],c['last_total'],c['run'][:9]) for c in r['coverage']],[o['anchor']['run'][:9] for o in r['observed']])
        s=r['scope']
        if s['channel']=='Tick' and s['session']=='night' and s['day']=='2026-12-28':
            print(s['contract'],r['quality'],r['warnings'],r['wait_reason'],r['interruptions'])
            for g in r['gaps']:print('  ',datetime.fromtimestamp(g['left']/1e9,timezone.utc).time(),datetime.fromtimestamp(g['right']/1e9,timezone.utc).time(),g['missing_volume'],g['reason'])
    for c in out['candidates']:print({k:c[k] for k in ('contract','day','session','query_type','query_date','civil_date','time_start','time_end','missing_volume') if k in c},c.get('gap_id','first')[:8],c['id'][:8])
