"""Checks of MTX days before 2024-07-29. Usage: run_tests.py source|<slot>
No SDK, network, live store or approval. Trades are synthetic. Uses the isolated bench of the r074 record."""
import sys,json,subprocess,time,importlib.util
from datetime import date,datetime,timedelta
from pathlib import Path
F=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('mtx74',F.parent/'mtx74_20261225_001/run_tests.py');m74=importlib.util.module_from_spec(spec);spec.loader.exec_module(m74)
from independent_collector import VERSION,history_budget as hb,older_days as od
from independent_collector.common import validate_config,canonical
from independent_collector.history_schema import SnapshotFailure
CFG,NOW,NAME=m74.CFG,m74.NOW,m74.NAME;results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
EMPTY={k:[] for k in ('ts','close','volume','bid_price','bid_volume','ask_price','ask_volume','tick_type')}
def rows(*spans,step=300):
    ts=[]
    for a,b in spans:
        a,b=(int((datetime.fromisoformat(v)-datetime(1970,1,1)).total_seconds()) for v in (a,b));ts+=[t*10**9+10**6 for t in range(a,b,step)]
    n=len(ts);return dict(ts=ts,close=[20000.0]*n,volume=[1]*n,bid_price=[19999.0]*n,bid_volume=[1]*n,ask_price=[20001.0]*n,ask_volume=[1]*n,tick_type=[1]*n)
def day(d):return f'{d}T08:45',f'{d}T13:45'
def night(d):return f'{d}T15:00',f'{date.fromisoformat(d)+timedelta(days=1)}T05:00'
def before(d):return next(od.weekdays(str(date.fromisoformat(d)-timedelta(days=1)),'2000-01-01'))
class Bench(m74.Bench):
    """All 587 reviewed days are already saved, so the older range is next."""
    def __init__(self,name,**k):
        super().__init__(name,**k);u=lambda n:json.dumps(dict(bytes=n,limit_bytes=524288000,remaining_bytes=524288000-n))
        with self.state.transaction():
            for i,d in enumerate(m74.MTX):self.add(f'done{i}',d,{d+'/day':1,d+'/night':1},u)
        # Mocked samples are small, and 128 MiB stays free.
    def add(self,rid,d,sessions,u=None,state='VALIDATED',reason=None):
        x=self.state.db.execute
        x("INSERT INTO requests VALUES(?,'MTX',?,'2026-12-10T08:00:00+08:00',?,1,?,?,?,?)",(rid,d,NOW.timestamp()-86400,state,u and u(0),u and u(9000000),reason))
        if sessions:x("INSERT INTO publication VALUES(?,?,'COMMITTED',?)",(rid,d,canonical(dict(SessionRows=sessions,ValidationStatus='VALIDATED',UnassignedRows=0,ReviewReasons=[])).decode()))
    def ask(self,d,answer):
        row=self.run('MTX',d,answer);p=self.state.db.execute('SELECT manifest FROM publication WHERE id=?',(row['id'],)).fetchone()
        return row,json.loads(p[0]) if p else None
    def older(self):return self.view()['mtx_history']['older']

def configuration():
    check('the floor date is accepted',validate_config(dict(CFG))['historical_mtx_floor_date']=='2017-05-16')
    check('the older range can be left out',validate_config({k:v for k,v in CFG.items() if k!='historical_mtx_floor_date'}))
    for name,c in {'before the fixed hours':'2017-05-15','inside the reviewed range':'2024-07-29','not a date':'2020-3-2','a number':20200302}.items():
        try:validate_config({**CFG,'historical_mtx_floor_date':c})
        except (ValueError,TypeError):check('refused floor: '+name,True)
        else:raise AssertionError(name)
    check('no older work without the setting',od.progress({k:v for k,v in CFG.items() if k!='historical_mtx_floor_date'},[]) is None)

def order():
    b=m74.Bench('order');v=b.view()
    check('the 587 days come first',v['next_candidate_trading_date']=='2026-12-24' and v['mtx_history']['older']['checked_weekdays']==0 and v['mtx_history']['target_days']==587,v['mtx_history']);b.close()
    b=Bench('order2',missing=('2026-12-23',));check('a missing TMF day comes before older MTX',b.view()['next_candidate']['product']=='TMF')
    b.run('TMF','2026-12-23');tmf=b.tmf();v=b.view()
    check('then the weekday before the range is asked',v['next_candidate_trading_date']=='2024-07-26' and v['next_candidate']['kind']=='mtx_before_calendar',v['next_candidate'])
    row,m=b.ask('2024-07-26',rows(day('2024-07-26')))
    check('the broker is asked for MTX',b.broker.calls[-1][2]=='MXFR1' and row['product']=='MTX')
    check('a day without its night is kept and marked',m['ValidationStatus']=='PARTIAL' and m['SessionRows']=={'2024-07-26/day':60} and b.older()['partial_days']==1,m['ReviewReasons'])
    check('the hours used are saved with the file',m['SessionHours']['version']=='IMDC_FIXED_HOURS_v1' and m['CalendarVersion']=='IMDC_FIXED_HOURS_v1')
    row,m=b.ask('2024-07-25',EMPTY);o=b.older()
    check('an empty weekday is closed, not failed',row['state']=='FAILED' and row['reason']==od.CLOSED and (o['closed_days'],o['failed_days'])==(1,0),(row,o))
    check('the missing night after a closed day is not a gap',o['partial_days']==0,o)
    row,m=b.ask('2024-07-24',rows(night('2024-07-23')))
    check('a night that ended on a closed day keeps its real trading date',row['state']=='VALIDATED' and m['ValidationStatus']=='VALIDATED' and m['SessionRows']=={'2024-07-26/night':168} and m['MappedOfficialTradingDate']=='2024-07-26',m['SessionRows'])
    check('it is not counted as a trading day',(b.older()['saved_days'],b.older()['closed_days'])==(1,2),b.older())
    row,m=b.ask('2024-07-23',rows(night('2024-07-22'),day('2024-07-23')));check('an ordinary day is complete',m['ValidationStatus']=='VALIDATED' and m['ExpectedSessions']==['day','night'])
    row,m=b.ask('2024-07-22',rows(night('2024-07-19'),day('2024-07-22')))
    check('a Monday has the Friday night',m['ValidationStatus']=='VALIDATED' and m['SessionRows']['2024-07-22/night']==168)
    b.ask('2024-07-19',rows(night('2024-07-17'),day('2024-07-19')))
    row,m=b.ask('2024-07-18',EMPTY);o=b.older();check('a night that began before a closed weekday is accepted',o['partial_days']==0 and o['saved_days']==4,o)
    row,m=b.ask('2024-07-17',rows(day('2024-07-17')));b.ask('2024-07-16',rows(night('2024-07-15'),day('2024-07-16')))
    check('a missing night after an open day stays marked',b.older()['partial_days']==1,b.older())
    late=rows(night('2024-07-12'),day('2024-07-15'),('2024-07-15T13:50','2024-07-15T13:51'));row,m=b.ask('2024-07-15',late)
    check('rows outside the hours stay marked',m['UnassignedRows']==1 and m['ValidationStatus']=='PARTIAL' and b.older()['partial_days']==2)
    check('nothing touched TMF or paused history',b.tmf()==tmf and not b.item.paused and not b.state.history_review() and b.view()['queued_jobs']==0)
    check('the reviewed 587 days are counted alone',b.view()['mtx_history']['saved_days']==587 and b.view()['mtx_history']['target_days']==587)
    b.state.db.execute("DELETE FROM jobs WHERE day='2026-12-18'");check('new TMF work goes first again',b.view()['next_candidate']['product']=='TMF')
    b.close()

def failures():
    b=Bench('failures');d='2024-07-26'
    broken=lambda:SnapshotFailure('historical_export_failed',{'payload':None,'RawCompleteSDKExport':False,'reasons':['X']})
    row,_=b.ask(d,broken());check('a broken export is a failure, not a holiday',row['reason']!=od.CLOSED and b.older()['failed_days']==1,row)
    for _ in range(9):d=before(d);b.ask(d,EMPTY)
    o=b.older();check('a nine-weekday holiday stops nothing',o['closed_days']==9 and not b.view()['mtx_history']['stopped'] and o['next_day']==before(d),o)
    d=before(d);row,m=b.ask(d,rows(night(before(before(d)))))
    check('a failed day above a holiday leaves the night without a trading date',m['SessionRows']=={} and m['ValidationStatus']=='PARTIAL',m['SessionRows'])
    d=before(d);b.ask(d,broken());check('closed days do not hide failures in a row',not b.view()['mtx_history']['stopped'])
    for _ in range(2):d=before(d);b.ask(d,broken())
    v=b.view();check('three real failures in a row stop MTX',v['mtx_history']['stopped'] and v['next_candidate'] is None and 'mtx_repeated_failure' in v['blocking_reasons'],v['blocking_reasons']);b.close()
    b=Bench('unmapped');b.ask('2024-07-26',broken());row,m=b.ask('2024-07-25',rows(night('2024-07-24')))
    check('an unknown next open date is never guessed',m['ValidationStatus']=='PARTIAL' and m['SessionRows']=={} and m['UnassignedRows']==168,m['SessionRows']);b.close()
    b=Bench('timeout');b.broker.answers['MXFR1','2024-07-26']=None;b.step();b.item.pending=(*b.item.pending[:3],NOW.timestamp()-60,*b.item.pending[4:]);b.step()
    v=b.view();check('no answer stays unknown and is never read as closed','unknown_request' in v['blocking_reasons'] and v['mtx_history']['older']['closed_days']==0 and v['mtx_history']['older']['failed_days']==1);b.close()

def supply_end():
    b=Bench('end');d='2024-07-26'
    with b.state.transaction():
        for i in range(1130):b.add(f'o{i}',d,{d+'/day':1,d+'/night':1});last=d;d=before(d)
        for i in range(14):b.add(f'e{i}',d,None,state='FAILED',reason=od.CLOSED);d=before(d)
    o=b.older();check('fourteen empty weekdays are not yet the end',not o['finished'] and o['next_day']==d,o)
    b.ask(d,EMPTY);v=b.view();o=v['mtx_history']['older']
    check('fifteen empty weekdays end the search',o['finished'] and o['next_day'] is None and o['oldest_saved']==last and (o['saved_days'],o['closed_days'])==(1130,0),o)
    ledger=b.state.history_requests();n=len(b.broker.calls);b.step();check('nothing more is asked',len(b.broker.calls)==n and 'no_eligible_TMF_date' in v['blocking_reasons'] and not v['mtx_history']['stopped'],v['blocking_reasons'])
    ms=[]
    for _ in range(5):t=time.perf_counter();od.progress(CFG,ledger);ms.append((time.perf_counter()-t)*1000)
    check('the older range adds little to each schedule check',min(ms)<50,ms);b.close()

def restart():
    from independent_collector.history import recover_publications
    from independent_collector.state import State
    b=Bench('restart');d='2024-07-26';b.broker.answers['MXFR1',d]=rows(night('2024-07-25'),day(d));b.step();b.step()
    rid=b.item.processing[0];m=b.item.processing[1].result(60);b.state.staged(rid,d,m);b.pool.shutdown();b.state.db.close()
    b.state=State(b.tmp/'jobs.sqlite3');b.state.recover();got=recover_publications(b.state,b.cfg['historical_storage_root']);b.start()
    check('a restart finishes a checked older day',got==[{'id':rid,'recovered':True}] and b.older()['saved_days']==1 and b.older()['next_day']=='2024-07-25',b.older());b.close()

PARTS=(configuration,order,failures,supply_end,restart)
if __name__=='__main__':
    if len(sys.argv)>2:
        next(p for p in PARTS if p.__name__==sys.argv[2])();print(json.dumps(results));raise SystemExit
    from concurrent.futures import ThreadPoolExecutor
    def part(p):return subprocess.run([sys.executable,'-I','-B','-X','utf8',str(F/'run_tests.py'),NAME,p.__name__],capture_output=True,text=True,encoding='utf-8')
    with ThreadPoolExecutor(5) as pool:done=list(pool.map(part,PARTS))
    failed=[(p.__name__,r.stderr[-1800:]) for p,r in zip(PARTS,done) if r.returncode]
    for x in failed:print('FAILED',*x)
    if failed:raise SystemExit(1)
    for p,r in zip(PARTS,done):
        *notes,last=r.stdout.strip().splitlines();results+=json.loads(last);print(p.__name__,len(json.loads(last)),*notes)
    (F/f'result-{NAME}.json').write_text(json.dumps(dict(version=VERSION,passed=len(results),checks=results),ensure_ascii=False,indent=1),encoding='utf-8');print(VERSION,len(results),'passed')
