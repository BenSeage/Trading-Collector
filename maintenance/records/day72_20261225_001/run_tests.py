"""Isolated checks: the broker's own trades decide whether a forecast day was open. No SDK, network or live store.
Usage: run_tests.py source|<slot>. All trades are synthetic. Real answers: see real_days.py."""
import sys,json,tempfile
from pathlib import Path
F=Path(__file__).resolve().parent;W=F.parents[2]
sys.path.insert(0,str(F.parent/'gap69_20261224_001'))
import run_tests as g
g.F=F
from independent_collector import calendar_manager as cm
from independent_collector.calendar_windows import window_status
from independent_collector.common import atomic,aware,digest,load
from independent_collector.gap_coverage import observe
check=g.check;g.service.datetime=g.Clock;g.runtime.contract_info=lambda api,code,*a:(object(),code,{'ContractMonth':'202701'})
DAY,NEXT='2026-12-29','2026-12-30'
NIGHT=g.tape('2026-12-28T15:00:00',60)
NOW=aware('2026-12-29T14:10:00+08:00')
# Captured events carry the wall clock. Keep it before the opening, or a lost connection falls after the session.
import time
BEGAN=time.time_ns();OPENING=int(aware('2026-12-28T14:40:00+08:00').timestamp())*10**9;REAL=time.time_ns
time.time_ns=lambda:REAL()-BEGAN+OPENING
from independent_collector import history_budget
# The live ledger has earlier whole-day answers to size the next one. This empty ledger needs one stand-in.
from datetime import datetime
history_budget.cost_samples=lambda requests,product='TMF':[('ticks',datetime(2026,12,24),None,5000000)]

class Bench(g.Bench):
    """Night trades in a closed run, then an active run that listens on the forecast day."""
    def __init__(self,tmp,answers,day,opened='2026-12-29T08:20:00',lost=None,simulated=False,only=None):
        g.NOW=NOW;self.tmp_path=tmp
        self.calendar=g.official();self.state=g.State(tmp/'meta/jobs.sqlite3');self.broker=g.Broker(answers);self.broker.contracts={'TMFR1':object()}
        self.cfg={**g.CFG,'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'historical_storage_root':str(tmp/'history'),'metadata_root':str(tmp/'meta'),
            'calendar_manager_root':str(tmp/'calendar'),'dependency_path':str(W/'runtime/deps'),'backfill_start_date':DAY}
        g.run(tmp,'A_NIGHT',self.calendar,NIGHT,'2026-12-28T14:30:00+08:00','2026-12-29T05:20:00+08:00')
        self.active,self.store=self.listen(tmp,day,opened,lost,simulated,only)
        self.state.db.execute("INSERT INTO session_owners(run_id,record) VALUES('A_NIGHT','{}')")
        self.pool=g.service.history_pool()
        permit={'source_sha256':'0'*64,'history_download_approved':True,'valid_from':'2026-12-01T00:00:00+08:00','valid_until':'2026-12-31T00:00:00+08:00'}
        self.item=g.service.Service(self.cfg,permit,self.state,self.broker,self.pool,self.calendar,'TEST')
        self.item.scheduler_context=dict(writer_safe=True,resource_safe=True,resource_capacity_action=None)
        self.item.gap_observer=self.gaps=g.GapObserver(self.cfg,self.state)
        source=load(W/'research_live/independent_market_collector_v3/metadata/calendar/active.json')
        folder=tmp/'calendar/versions'/source['calendar_sha256'];folder.mkdir(parents=True)
        for name in ('calendar.json','schedule.json','manifest.json'):(folder/name).write_bytes((Path(source['folder'])/name).read_bytes())
        atomic(tmp/'calendar/active.json',{**source,'folder':str(folder)})
        atomic(tmp/'calendar/update_hold.json',{'uncertain_after':'2026-12-28T00:00:00+08:00','reason':'HTTPError','at':'x'})
        self.manager=cm.CalendarManager(self.cfg,self.calendar);self.scan()
    def listen(self,tmp,day,opened,lost,simulated,only):
        root=tmp/'live/B_DAY';root.mkdir(parents=True);db=root/'capture.sqlite3'
        ingress=g.Ingress(20000,'live',run_id='B_DAY',sdk_version='x');store=g.CaptureStore(db,'B_DAY','live',g.CONTRACTS,g.bound_capture_calendar(self.calendar))
        for at,price,lots,total in day:
            for code in only or g.CONTRACTS:ingress.capture('Tick',None,{'code':code,'datetime':at,'close':price,'volume':lots,'total_volume':total,'tick_type':1,'simtrade':simulated})
        ingress.capture('Connection',None,{'event_code':0,'info':'x','event':'x'})
        if lost:ingress.capture('Connection',None,{'event_code':12,'info':'x','event':'x'})
        store.append_batch(g.assign_fifo(ingress.take_batch(20000,.01),0))
        store.db.execute('UPDATE runs SET started_at=?',(aware(opened+'+08:00').isoformat(),))
        (root/'actual_contract_catalog.json').write_text(json.dumps(g.CONTRACTS));return db,store
    def scan(self):
        self.snapshot=observe(self.cfg,self.item.calendar,NOW,self.active,self.gaps._sources(self.active),g.CONTRACTS,[],[])
        self.gaps.snapshot=self.snapshot;self.gaps.ready=True;return self.snapshot
    def poll(self):
        self.calendar=self.manager.poll(self.state,self.item,now=NOW,snapshot=self.snapshot);return self.calendar
    def verdict(self):return next(r['verdict'] for r in self.manager.status['days'] if r['day']==DAY)

def case(answers,day=(),**options):
    tmp=tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True)
    b=Bench(Path(tmp.name),answers,day,**options);b.tmp=tmp;b.poll();return b

def main():
    night=g.answer(NIGHT);trades=g.tape('2026-12-29T08:45:00',30)
    b=case({DAY:night})
    check('the old website hold is released with evidence',not (b.tmp_path/'calendar/update_hold.json').exists() and b.state.db.execute("SELECT 1 FROM evidence WHERE kind='calendar_update_hold_resolved'").fetchone() is not None)
    check('a silent day alone is not closed',b.verdict()=='UNKNOWN' and DAY in b.calendar.dates,b.manager.status['days'])
    # The stand-in broker takes a time range only for range queries.
    b.broker.ticks=lambda contract,timeout,cb,**k:(b.broker.calls.append(k),cb(b.broker.answers.get(k['date'],g.answer([]))))
    done=b.request()
    if not done:raise AssertionError(b.item.scheduler_state)
    check('the routine whole-day query answers, no extra query',done['day']==DAY and len(b.broker.calls)==1,(done,b.broker.calls))
    check('night rows alone say no day trades',cm.broker_answer(b.state,DAY) is False,done)
    before=b.calendar.sha256;b.scan();b.poll();cal=b.calendar
    check('both channels agree: closed',DAY not in cal.dates and cal.sha256!=before and b.item.calendar is cal,b.manager.status)
    moved=[(s['start'],s['end']) for s in cal.sessions if (s['trading_date'],s['kind'])==(NEXT,'night')]
    check('the night now belongs to the next open day',moved==[('2026-12-28T15:00:00+08:00','2026-12-29T05:00:00+08:00')],moved)
    check('the corrected calendar still covers now',window_status(cal,b.cfg,NOW)['market_status']=='CLOSED' and b.manager.snapshot(NOW)['currently_covered'])
    check('evidence is kept in the calendar',cal.value['BrokerClosedDays'][0]['day']==DAY and DAY in cal.value['official_holidays'])
    check('one change only',len([s for s in g.official().sessions if s['trading_date'] not in (DAY,NEXT)])==len([s for s in cal.sessions if s['trading_date']!=NEXT]))
    again=cm.without_day(b.tmp_path/'calendar',cal,load(b.tmp_path/'calendar/active.json')['folder'],NEXT,{'day':NEXT})
    second=cm.open_bundle(again)[0]
    check('two closed days in a row',[s['start'] for s in second.sessions if (s['trading_date'],s['kind'])==('2026-12-31','night')]==['2026-12-28T15:00:00+08:00'])
    restarted=cm.CalendarManager(b.cfg,g.official());check('a restart keeps the correction',restarted.calendar.sha256==cal.sha256)
    b.snapshot={**b.snapshot};check('nothing repeats',b.poll().sha256==cal.sha256);b.close()

    b=case({});b.broker.ticks=lambda contract,timeout,cb,**k:cb(g.answer([]));done=b.request()
    check('an empty answer is a complete no-trade answer',done['state']=='FAILED' and cm.broker_answer(b.state,DAY) is False and not b.item.paused,(done,b.item.pause_reason))
    b.scan();b.poll();check('silent feed and empty answer: closed',DAY not in b.calendar.dates);b.close()

    b=case({},day=trades);check('live trades: open',b.verdict()=='OPEN');b.close()
    b=case({},day=trades,only=['MXFA7']);check('one product is enough',b.verdict()=='OPEN');b.close()
    def forced(answer,**options):
        b=case({},**options);value={**answer};day=value.pop('acquired',0)
        b.state.db.execute("INSERT OR REPLACE INTO jobs(product,day,status,acquired,attempts,next_retry,reason,manifest) VALUES('TMF',?,'FAILED',?,1,1e30,'x',?)",(DAY,day,json.dumps(value)))
        b.manager.observed=None;b.poll();result=b.verdict(),DAY in b.calendar.dates;b.close();return result
    empty=dict(reason='empty_response_not_holiday_or_no_trade_proof',RawCompleteSDKExport=True,RawRoundTripVerified=True,OfficialTradingDate=DAY)
    check('simulated trades do not count',forced(empty,day=trades,simulated=True)==('CLOSED',False))
    for name,value,options in (
            ('disconnected',empty,dict(lost=True)),('late_start',empty,dict(opened='2026-12-29T09:00:00')),
            ('query_timeout',dict(reason='SDK_snapshot_failed',OfficialTradingDate=DAY),{}),
            ('incomplete_export',{**empty,'RawCompleteSDKExport':False},{}),
            ('another_date',{**empty,'OfficialTradingDate':NEXT},{}),
            ('order_error',{**empty,'reason':'source_time_order_decreased'},{})):
        check('not closed when '+name,forced(value,**options)==('UNKNOWN',True),name)
    full=dict(acquired=1,requested_query_type='AllDay',requested_date=DAY,SessionRows={DAY+'/day':5,DAY+'/night':9})
    check('history has trades the live feed missed: open',forced(full)==('OPEN',True))

    check('no website code is left',not {'fetch','second_source','build_candidate','urllib'}&set(vars(cm)) and 'http' not in Path(cm.__file__).read_text(encoding='utf-8'))
if __name__=='__main__':
    main();print(g.VERSION,len(g.results),'checks passed')
