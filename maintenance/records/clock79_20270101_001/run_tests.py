"""Isolated checks: a night marked by a wrong local clock, and a coverage scan that runs out of time. No SDK or network.
Usage: run_tests.py source|<slot>. All trades are synthetic. The real night: real_night.py."""
import json,sys,tempfile,time
from datetime import datetime
from pathlib import Path
F=Path(__file__).resolve().parent;W=F.parents[2]
sys.path.insert(0,str(F.parent/'gap69_20261224_001'))
import run_tests as g
g.F=F
from independent_collector import gap_coverage as cover,history_budget
from independent_collector.night_proof import live_reference
check=g.check;NEW=int(g.VERSION[-3:])>=79
DAY='2027-01-04';NOW=g.aware('2027-01-01T09:00:00+08:00');g.NOW=NOW
SCOPE=dict(channel='Tick',contract='TMFA7',day=DAY,start='2026-12-31T15:00:00+08:00',end='2027-01-01T05:00:00+08:00',month='202701',product='TMF',session='night')
g.service.datetime=g.Clock;g.runtime.contract_info=lambda api,code,*a:(object(),code,{'ContractMonth':'202701'})
history_budget.cost_samples=lambda requests,product='TMF':[('ticks',datetime(2026,12,24),None,5000000)]
REAL=time.time_ns
def answer(rows):
    """The closing trade keeps its milliseconds, as the supplier sends it."""
    value=g.answer(rows);value['ts']=[t+(31*10**6 if '.' in r[0] else 0) for t,r in zip(value['ts'],rows)];return value
NIGHT=g.tape('2026-12-31T15:00:30',840,step=60)
# The real night closed with two rows at the same time.
CLOSE=[('2027-01-01T05:00:00.031000',20001,1,841),('2027-01-01T05:00:00.031000',20002,2,843)]

def live(folder,name,calendar,rows,opened,closed,jump=None,codes=('TMFA7','TXFA7','MXFA7')):
    """A real capture. From row number jump on, the computer clock is 1.5 s ahead, so the store marks the rows itself."""
    root=folder/'live'/name;root.mkdir(parents=True);db=root/'capture.sqlite3'
    ingress=g.Ingress(20000,'live',run_id=name,sdk_version='x');store=g.CaptureStore(db,name,'live',g.CONTRACTS,g.bound_capture_calendar(calendar))
    try:
        for n,(at,price,lots,total) in enumerate(rows):
            if n==jump:time.time_ns=lambda:REAL()+1_500_000_000
            for code in codes:ingress.capture('Tick',None,{'code':code,'datetime':at,'close':price,'volume':lots,'total_volume':total,'tick_type':1,'simtrade':False})
        store.append_batch(g.assign_fifo(ingress.take_batch(20000,.01),0))
    finally:time.time_ns=REAL
    store.db.execute('UPDATE runs SET started_at=?,closed_at=?',(g.aware(opened).isoformat(),closed and g.aware(closed).isoformat()))
    (root/'actual_contract_catalog.json').write_text(json.dumps(g.CONTRACTS))
    if not closed:return db,store
    store.close(clean=False)
    (root/'collector_closure.json').write_text(json.dumps(dict(writer_closed=True,unknown_tail=False,CaptureRunId=name,DatabaseId=store.binding['DatabaseId'],ClosedAt=g.aware(closed).isoformat(),capture={'complete':True})))
    return db,None

class Bench(g.Bench):
    def __init__(self,tmp,rows,jump,answers,restarted):
        self.calendar=g.official();self.state=g.State(tmp/'meta/jobs.sqlite3');self.broker=g.Broker(answers);self.broker.contracts={'TMFR1':object()}
        self.broker.ticks=lambda contract,timeout,cb,**k:(self.broker.calls.append(k),cb(self.broker.answers.get(k['date'],g.answer([]))))
        self.cfg={**g.CFG,'live_storage_root':str(tmp/'live'),'archive_root':str(tmp/'archive'),'historical_storage_root':str(tmp/'history'),'metadata_root':str(tmp/'meta'),'dependency_path':str(W/'runtime/deps')}
        self.active,self.store=live(tmp,'IMDC_A_20261231T063000Z_a',self.calendar,rows,'2026-12-31T14:30:00+08:00','2027-01-01T08:00:00+08:00' if restarted else None,jump)
        if restarted:
            self.state.db.execute("INSERT INTO session_owners(run_id,record) VALUES('IMDC_A_20261231T063000Z_a','{}')")
            self.active,self.store=live(tmp,'IMDC_B_20270101T001000Z_b',self.calendar,[],'2027-01-01T08:10:00+08:00',None)
            self.store.diagnostic('x',{})
        source=g.load(W/'research_live/independent_market_collector_v3/metadata/calendar/active.json')
        folder=tmp/'meta/calendar/versions'/source['calendar_sha256'];folder.mkdir(parents=True)
        (folder/'calendar.json').write_bytes((Path(source['folder'])/'calendar.json').read_bytes())
        self.pool=g.service.history_pool()
        permit={'source_sha256':'0'*64,'history_download_approved':True,'valid_from':'2026-12-01T00:00:00+08:00','valid_until':'2027-12-31T00:00:00+08:00'}
        self.item=g.service.Service(self.cfg,permit,self.state,self.broker,self.pool,self.calendar,'TEST')
        self.item.scheduler_context=dict(writer_safe=True,resource_safe=True,resource_capacity_action=None)
        self.item.gap_observer=self.gaps=g.GapObserver(self.cfg,self.state);self.scan()
    def scan(self):
        self.gaps.last_run=-1e9
        self.gaps.poll(self.calendar,NOW,self.active,g.CONTRACTS,'k');self.gaps.work.exception(60);self.gaps.poll(self.calendar,NOW,self.active,g.CONTRACTS,'k')
        if self.gaps.error:raise AssertionError(self.gaps.error)
        return self.row()
    def row(self,code='TMFA7'):return next(r for r in self.gaps.snapshot['rows'] if (r['scope']['contract'],r['scope']['day'],r['scope']['session'])==(code,DAY,'night'))

def bench(rows,jump,answers=None,restarted=False):
    tmp=tempfile.TemporaryDirectory(dir=F,prefix='tmp-',ignore_cleanup_errors=True)
    b=Bench(Path(tmp.name),rows,jump,answers or {},restarted);b.tmp=tmp;return b

def reference():
    """The rule alone. Rows are (time, price, lots, type, running total, sequence, received)."""
    ns=lambda text:g.wall(text[:19])+(31*10**6 if '.' in text else 0)
    rows=[(ns(t),p,v,1,total,i,'x') for i,(t,p,v,total) in enumerate(NIGHT)];tail=[(ns(t),p,v,1,total,900+i,'x') for i,(t,p,v,total) in enumerate(CLOSE)]
    def ask(trades=rows,closing=tail,warn=True,clock=True,extra=(),closed=None,breaks=()):
        anchor=dict(run='A',database='d',tip='t',opened='2026-12-31T14:30:00+08:00',closed=closed)
        return live_reference(SCOPE,[dict(trades=trades,closing=closing,warn=warn,clock_only=clock,anchor=anchor),*extra],list(breaks))
    clean=ask(warn=False,clock=False);marked=ask()
    check('an unmarked night is judged as before',clean['close_observed'] and clean['volume']==843)
    if not NEW:check('old: a marked night has no reference',marked is None);return
    check('a complete marked night gives the same reference',marked==clean,marked)
    changed=lambda i,**k:[*rows[:i],tuple(k.get(n,v) for n,v in zip(('t','p','v','k','total','s','r'),rows[i])),*rows[i+1:]]
    for name,value in (('a missing trade',dict(trades=rows[:400]+rows[401:])),('a missing start',dict(trades=rows[1:])),
            ('no closing trade',dict(closing=[])),('half of the closing trades missing',dict(closing=tail[1:])),('a missing trade before the close',dict(trades=rows[:-1])),
            ('exchange time going back',dict(trades=changed(400,t=rows[398][0]))),
            ('a wrong running total',dict(trades=changed(400,total=402))),('wrong lots',dict(trades=changed(400,v=2))),
            ('any other quality mark',dict(clock=False))):
        check('marked night refused: '+name,ask(**value) is None)
    other=dict(trades=[(*rows[10][:1],19999,*rows[10][2:])],closing=[],warn=False,clock_only=False,anchor=dict(run='B',database='e',tip='u',opened='2026-12-31T14:30:00+08:00',closed=None))
    left=ask(extra=[other]);check('two runs that disagree: only the unmarked one counts, without a close',left['volume']==11 and len(left['spans'])==1,left)

def downloads():
    full=NIGHT+CLOSE;good=answer(full)
    b=bench(NIGHT[:600]+NIGHT[600:]+CLOSE,600,{DAY:good,'2027-01-01':good});row=b.row()
    flags=[json.loads(r[0])['DataQualityFlags'] for r in b.store.db.execute("SELECT record_json FROM events WHERE contract='TMFA7'")]
    check('the store marked every row after the clock moved',not any(flags[:600]) and all('wall_clock_step_detected' in f for f in flags[600:]),flags[598:603])
    if not NEW:
        check('old: the night is never asked for',row['wait_reason']=='night_live_totals_missing' and not any(c['day']==DAY for c in b.gaps.snapshot['candidates']),row);b.close();return
    check('the marked night waits for its download',row['wait_reason']=='waiting_history_eligibility' and row['night_reference']['volume']==843,(row['wait_reason'],b.gaps.snapshot['source_review']))
    check('the mark stays visible',row['warnings']==['tick_source_order_or_gap_unknown'] and row['quality']=='unknown',row['warnings'])
    done=b.request();proof=json.loads(b.state.db.execute('SELECT manifest FROM publication').fetchone()[0])['GapCoverageProof']
    check('one whole-night request, every row matched',proof.get('reason')=='night_post_session_verified' and [c['query_type'] for c in b.broker.calls]==['AllDay'],(done,proof,b.broker.calls))
    check('then it reads as verified',b.scan()['wait_reason'] in ('verified_closed_night_history','night_post_session_verified'),b.row()['wait_reason'])
    check('never asked again',not [c for c in b.gaps.candidates() if c['day']==DAY]);b.close()
    for name,rows in (('one lot missing',full[:300]+full[301:]),('one price different',full[:300]+[(full[300][0],1,1,301)]+full[301:])):
        b=bench(full,600,{DAY:answer(rows),'2027-01-01':answer(rows)});done=b.request()
        check('an answer that differs is refused: '+name,done['state']=='FAILED' and b.scan()['wait_reason']!='verified_closed_night_history',(done,b.row()['wait_reason']));b.close()
    b=bench(full,600,restarted=True);check('the same after the Collector restarted',b.row()['wait_reason']=='waiting_history_eligibility',(b.row(),b.gaps.snapshot['source_review']));b.close()
    b=bench(NIGHT[:300]+NIGHT[301:]+CLOSE,600);check('a marked night with a hole is not used',b.row()['wait_reason']=='night_live_totals_missing');b.close()
    b=bench(full,None);check('an unmarked night is unchanged',b.row()['wait_reason'] in ('waiting_history_eligibility','no_detected_volume_gap') and b.row()['warnings']==[],b.row()['wait_reason']);b.close()

def scans():
    if not NEW:return
    b=bench(NIGHT+CLOSE,600);b.gaps.progress.clear();whole=b.scan();real=cover.read_query
    check('progress is kept for TMF only',len(b.gaps.progress)==1,len(b.gaps.progress))
    pages=[]
    def counted(db,statement,args=(),**k):
        if k.get('scan_deadline'):
            pages.append(args)
            if stop and len(pages)>stop:raise cover._PageDeadline('capture_read_deadline')
        return real(db,statement,args,**k)
    cover.read_query=counted
    try:
        b.gaps.progress.clear();stop=12;seen=[]
        for _ in range(12):
            pages.clear();row=b.scan();seen.append(row['wait_reason'])
            if row['wait_reason']!='night_live_totals_missing':break
        check('a scan that runs out of time continues next time',1<len(seen)<12 and seen[0]=='night_live_totals_missing',seen)
        check('with the same result as one full read',row['night_reference']==whole['night_reference'])
        stop=0;pages.clear();b.scan();tmf=[p for p in pages if p[1]=='TMFA7'];check('a finished night is not read again',len(tmf)==1,len(tmf))
        mark=next(iter(b.gaps.progress));b.gaps.progress[mark]['tip']='0'*64
        pages.clear();again=b.scan();check('progress that no longer matches the file is dropped',len([p for p in pages if p[1]=='TMFA7'])>20 and again['night_reference']==whole['night_reference'])
        b.gaps.progress[('other','x')]={};b.scan();check('old progress is removed',('other','x') not in b.gaps.progress)
    finally:cover.read_query=real
    b.close()

if __name__=='__main__':
    reference();downloads();scans()
    (F/f'result-{g.NAME}.json').write_text(json.dumps({'version':g.VERSION,'passed':len(g.results),'checks':g.results},ensure_ascii=False,indent=1),encoding='utf-8')
    print(g.VERSION,len(g.results),'checks passed')
