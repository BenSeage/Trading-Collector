"""Checks of the MTX review fix. Usage: run_tests.py cand|<slot>  [part]
No SDK, network, live store or approval. Trades are synthetic. Reuses the isolated benches of mtx74 and older75."""
import sys,json,subprocess,importlib.util
from pathlib import Path
F=Path(__file__).resolve().parent;SHOWN=sys.argv[1] if len(sys.argv)>1 else 'cand';PART=sys.argv[2] if len(sys.argv)>2 else None
sys.argv=[sys.argv[0],f'../records/{F.name}/cand' if SHOWN=='cand' else SHOWN]
spec=importlib.util.spec_from_file_location('older75',F.parent/'older75_20261225_001/run_tests.py');o75=importlib.util.module_from_spec(spec);spec.loader.exec_module(o75)
m74=o75.m74;NOW=m74.NOW;rows,day,night,before=o75.rows,o75.day,o75.night,o75.before
from datetime import date,datetime,timedelta
from independent_collector import VERSION,history_budget as hb,mtx_review as mr,schedule
from independent_collector.boundary import classify
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
def late(payload,at,ms,n=1):
    """n closing trades printed ms after an official end."""
    t=int((datetime.fromisoformat(at)-datetime(1970,1,1)).total_seconds())*10**9+ms*10**6
    r=sorted([*zip(*payload.values()),*[(t,20000.0,1,19999.0,1,20001.0,1,1)]*n]);return dict(zip(payload,map(list,zip(*r))))
class Old(m74.Bench):
    """Every MTX day already saved except the ones under test."""
    def __init__(self,name,open_days):
        super().__init__(name);x=self.state.db.execute;u=lambda n:json.dumps(dict(bytes=n,limit_bytes=524288000,remaining_bytes=524288000-n))
        with self.state.transaction():
            for i,d in enumerate(m74.MTX):
                if d in open_days:continue
                x("INSERT INTO requests VALUES(?,'MTX',?,'2026-12-10T08:00:00+08:00',?,1,'VALIDATED',?,?,NULL)",(f'done{i}',d,NOW.timestamp()-86400,u(0),u(9000000)))
                key={f'{m74.NIGHTS[d][0]}/night':1} if d in m74.NIGHTS else {d+'/day':1,d+'/night':1}
                x("INSERT INTO publication VALUES(?,?,'COMMITTED',?)",(f'done{i}',d,o75.canonical(dict(SessionRows=key,ValidationStatus='VALIDATED',UnassignedRows=0,ReviewReasons=[])).decode()))
    def ask(self,d,answer):
        row=self.run('MTX',d,answer);p=self.state.db.execute('SELECT manifest FROM publication WHERE id=?',(row['id'],)).fetchone();return row,json.loads(p[0]) if p else None
    def mtx(self):return self.view()['mtx_history']

def closing():
    for name,d,n in (('a','2026-12-24',1),('b','2025-08-13',3)):
        b=Old('closing'+name,(d,));tmf=b.tmf();row,m=b.ask(d,late(m74.trades(m74.CAL if d>'2026' else o75_cal(),d),d+'T13:45',21,n));p=b.mtx()
        check(f'{n} closing trades are settled',m['ValidationStatus']=='PARTIAL' and m['UnassignedRows']==n and m['HistoricalCloseBoundaryReview']['EligibleNonblockingBoundaryOnly'] is True and p['partial_days']==0 and p['saved_days']==587,(m['ReviewReasons'],p))
        check(f'{n}: nothing touched TMF or paused history',b.tmf()==tmf and not b.state.history_review() and not b.state.db.execute('SELECT 1 FROM history_review_decisions').fetchone());b.close()
    d='2026-12-24';b=Old('closing_late',(d,));_,m=b.ask(d,late(m74.trades(m74.CAL,d),d+'T13:45',101));check('a trade 101 ms after the close stays marked',b.mtx()['partial_days']==1 and m['HistoricalCloseBoundaryReview']['EligibleNonblockingBoundaryOnly'] is False);b.close()
def o75_cal():
    from independent_collector.historical_calendar import archive,PIN
    return archive(PIN)

def holidays():
    for name,d,civil,start in (('a','2025-10-13','2025-10-10','2025-10-09'),('b','2025-01-06','2025-01-04','2025-01-03'),('c','2026-10-12','2026-10-09','2026-10-08')):
        b=Old('holiday'+name,(d,));_,m=b.ask(d,late(rows(day(d)),d+'T13:45',21,2));v=b.view();p=v['mtx_history']
        check(d+' lacks its night and asks for it',p['partial_days']==1 and p['queued_days']==1 and v['next_candidate_trading_date']==civil and v['next_candidate_kind']=='mtx_holiday_night',(p,v['next_candidate'],m['HistoricalCloseBoundaryReview'].get('Reason')))
        row,m=b.ask(civil,late(rows(night(start)),civil+'T05:00',30));p=b.mtx()
        check(d+' night keeps its trading date',m['SessionRows']=={d+'/night':168} and m['ClosedNightScope']['day']==d and m['HistoricalCloseBoundaryReview']['EligibleNonblockingBoundaryOnly'] is True,(m['SessionRows'],m['HistoricalCloseBoundaryReview'].get('Reason')))
        check(d+' is complete and counted once',(p['partial_days'],p['saved_days'],p['target_days'],p['queued_days'])==(0,587,587,0),p)
        check(d+' then older days follow',b.view()['next_candidate_kind']=='mtx_before_calendar');b.close()
    d,civil='2025-10-13','2025-10-10';b=Old('holiday_empty',(d,));b.ask(d,rows(day(d)));row,_=b.ask(civil,o75.EMPTY);p=b.mtx()
    check('an empty holiday night is asked once and stays marked',row['state']=='FAILED' and p['partial_days']==1 and p['queued_days']==0 and not p['stopped'],p);b.close()
    b=Old('reviewed',('2026-01-02',));b.ask('2026-01-02',rows(day('2026-01-02')));p=b.mtx();check('a night already stored is joined without a request',p['partial_days']==0 and p['queued_days']==0,p);b.close()
    b=Old('ordinary',('2025-08-13',));b.ask('2025-08-13',rows(day('2025-08-13')));p=b.mtx();check('a missing ordinary night stays marked and is not asked again',p['partial_days']==1 and p['queued_days']==0,p);b.close()

def older():
    b=o75.Bench('older');b.ask('2024-07-26',late(rows(night('2024-07-25'),day('2024-07-26')),'2024-07-26T13:45',40,4));o=b.older()
    check('closing trades are settled on older days too',(o['saved_days'],o['partial_days'])==(1,0),o)
    b.ask('2024-07-25',late(rows(day('2024-07-25')),'2024-07-25T13:45',40));b.ask('2024-07-24',o75.EMPTY);o=b.older()
    check('after a holiday the missing night and closing trades are settled',o['partial_days']==0,o)
    b.ask('2024-07-23',late(rows(night('2024-07-22'),day('2024-07-23')),'2024-07-23T14:10',0));check('rows well outside the hours stay marked',b.older()['partial_days']==1,b.older())
    b.ask('2024-07-22',o75.EMPTY);_,m=b.ask('2024-07-19',late(rows(night('2024-07-18')),'2024-07-19T05:00',40));check('a closed weekday holding a night with closing trades is settled',m['SessionRows']=={'2024-07-23/night':168} and b.older()['partial_days']==1,(m['SessionRows'],b.older()));b.close()

def pinned():
    rel=mr.release();check('the release is sealed',len(rel)>0)
    fake=lambda e,i:dict(id=i,day=e['day'],product='MTX',state='FAILED' if e['category']=='REPAIRED_ORDER' else 'VALIDATED')
    by={}
    for i,e in rel.items():by.setdefault(e['category'],(i,e))
    for c,(i,e) in by.items():check(c+' is settled',mr.settled(fake(e,i),{e['day']}) and mr.repaired(fake(e,i))==(c=='REPAIRED_ORDER'))
    check('a day without its night waits for it',all(not mr.settled(fake(e,i),set()) for i,e in rel.items() if e['needs_night']))
    i,e=next(iter(by.values()));check('another request of the same day is not covered',mr.entry(dict(fake(e,'0'*32)))is None and mr.entry(dict(fake(e,i),day='2020-01-02')) is None)
    from independent_collector.common import file_sha
    check('every repaired file matches its hash',all(file_sha(mr.ROOT/s['file'])==s['sha256'] for e in rel.values() for s in e.get('sessions',{}).values()))

def unreadable():
    """A changed or missing manifest leaves the days marked. It must not pause TMF or MTX history."""
    root=mr.ROOT;row=dict(id=next(iter(mr.release())),state='VALIDATED',product='MTX');row['day']=mr.release()[row['id']]['day']
    for name,data,why in (('changed',b'{"entries":{}}','mtx_review_manifest_changed'),('missing',None,'mtx_review_manifest_unreadable')):
        b=Old('unreadable_'+name,());mr.ROOT=b.tmp/'policy';mr.ROOT.mkdir();mr.release.cache_clear()
        if data:(mr.ROOT/'manifest.json').write_bytes(data)
        v=b.view();check(name+' manifest is reported and settles nothing',v['mtx_history']['review_problem']==why and mr.entry(row) is None and not mr.repaired(row),v['mtx_history'])
        check(name+' manifest pauses nothing',not b.item.paused and v['next_candidate'] is not None and not v['blocking_reasons'],v['blocking_reasons']);b.close()
    mr.ROOT=root;mr.release.cache_clear()

def tmf_same():
    meta=dict(requested_contract='TMFR1',requested_query_type='AllDay',source='Shioaji_HistoricalTicks',requested_date='2026-01-01',fetched_at='2026-12-01T00:00:00+08:00',ClosedNightScope=dict(day='2026-01-02'))
    r=classify(dict(ts=[]),meta,m74.CAL,dict(OfficialTradingDate='2026-01-02'),{});check('a TMF holiday night is judged as before',r['Reason']=='official_day_not_completed_or_mismatched',r['Reason'])
    check('no MTX night job before any answer',schedule.mtx_night_jobs(m74.CAL,m74.CFG,[])==[])

def live():
    """Read-only copy of the live ledger without its evidence rows. Run by name only, as it changes with the ledger."""
    import sqlite3
    from contextlib import closing as close
    from independent_collector.state import State
    from independent_collector import cli
    out=m74.T/'live.sqlite3';path=Path(m74.CFG['metadata_root'])/'jobs.sqlite3'
    with close(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as src,close(sqlite3.connect(out)) as db:
        src.execute('BEGIN');later=[]
        for kind,name,sql in src.execute('SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL').fetchall():
            if name.startswith('sqlite_'):continue
            if kind!='table':later.append(sql);continue
            db.execute(sql)
            if name in ('evidence','capture_coverage_index'):continue
            cur=src.execute(f'SELECT * FROM "{name}"');db.executemany(f'INSERT INTO "{name}" VALUES({",".join("?"*len(cur.description))})',cur)
        for sql in later:db.execute(sql)
        db.commit()
    s=State(out)
    try:rows=s.history_requests()
    finally:s.close()
    cal=cli.effective_calendar(m74.CFG);jobs=schedule.mtx_night_jobs(cal,m74.CFG,rows)
    from datetime import timezone
    days=[j['day'] for j in schedule.mtx_plan(cal,m74.CFG,datetime.now(timezone(timedelta(hours=8))))]
    p=hb.mtx_progress(rows,days,cal.value['quarantined_dates'])
    print(json.dumps(p,ensure_ascii=False)[:1500]);print(len(jobs),[j if isinstance(j,str) else j.get('day',str(j)[:80]) for j in jobs])
    check('no failed day is left',p.get('failed_days')==0,p)
    check('every marked day only waits for its night',p['partial_days']==len(jobs),(p,len(jobs)))

PARTS=(closing,holidays,older,pinned,unreadable,tmf_same)
if __name__=='__main__':
    if PART:next(p for p in (*PARTS,live) if p.__name__==PART)();print(json.dumps(results));raise SystemExit
    from concurrent.futures import ThreadPoolExecutor
    jobs=[(F/'run_tests.py',SHOWN,p.__name__) for p in PARTS]
    if SHOWN=='cand':  # the older suites on the same candidate. Their live-ledger part is run on the sealed slot.
        jobs+=[(F.parent/'older75_20261225_001/run_tests.py',sys.argv[1],p.__name__) for p in o75.PARTS]+[(F.parent/'mtx74_20261225_001/run_tests.py',sys.argv[1],p.__name__) for p in m74.PARTS if p.__name__!='real_ledger']
    def run(j):return subprocess.run([sys.executable,'-I','-B','-X','utf8',*map(str,j)],capture_output=True,text=True,encoding='utf-8',creationflags=0x4000)
    with ThreadPoolExecutor(1) as pool:done=list(pool.map(run,jobs))
    bad=0
    for j,r in zip(jobs,done):
        if r.returncode:bad+=1;print('FAILED',j[0].parent.name,j[2],r.stderr[-1300:]);continue
        got=json.loads(r.stdout.strip().splitlines()[-1]);results+=got;print(j[0].parent.name,j[2],len(got))
    if bad:raise SystemExit(1)
    (F/f'result-{SHOWN}.json').write_text(json.dumps(dict(version=VERSION,passed=len(results),checks=results),ensure_ascii=False,indent=1),encoding='utf-8');print(VERSION,len(results),'passed')
