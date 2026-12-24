"""Redo one listed Run on a full copy. The original is only read. Usage: rehearse.py <run_id>"""
import json,shutil,sys,tempfile,time
from pathlib import Path
F=Path(__file__).resolve().parent;W=F.parents[2]
sys.path[:0]=[str(W/'maintenance/source/src'),str(W/'runtime/deps')]
import psutil
me=psutil.Process();me.nice(psutil.IDLE_PRIORITY_CLASS);me.ionice(psutil.IOPRIO_VERYLOW)
from independent_collector import sqlite_archive as a
from independent_collector.archive_redo import REDO
from independent_collector.capture import storage
from independent_collector import relocation
run=sys.argv[1];source=W/'research_live/independent_market_collector_v3/live'/run
def facts():return {p.name:(p.stat().st_size,p.stat().st_mtime_ns) for p in source.iterdir()}
before=facts();out={'run_id':run}
with tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True) as folder:
    tmp=Path(folder);copy=tmp/'live'/run;copy.mkdir(parents=True)
    t=time.perf_counter()
    for name in ('capture.sqlite3','capture.sqlite3-wal','collector_closure.json'):
        if (source/name).exists():shutil.copyfile(source/name,copy/name)
    out['copy_s']=round(time.perf_counter()-t,1)
    # The copy sits at another path. Every other part of the binding check stays.
    relocation.binding_matches=lambda binding,path:Path(binding['DatabasePath']).parent.name==Path(path).parent.name
    a.binding_matches=relocation.binding_matches
    size=(copy/'capture.sqlite3').stat().st_size;needed,limit=a.archive_seconds(size,1800)
    t=time.perf_counter()
    m=a.archive_sqlite(copy/'capture.sqlite3',copy/'collector_closure.json',tmp/'live',tmp/'archive',minimum_free_bytes=0,timeout_seconds=limit,dependencies=str(W/'runtime/deps'),redo=REDO[run])
    out.update(seconds=round(time.perf_counter()-t,1),needed_s=round(needed),limit_s=round(limit),rows=m['OriginalVerification']['Rows'],bytes=m['OriginalBytes'],compressed=m['CompressedBytes'],restored=m['RoundTripVerification']['ExactSQLiteBytesRestored'])
out['original_unchanged']=before==facts()
(F/f'rehearsal-{run[:9]}.json').write_text(json.dumps(out,indent=1));print(out)
