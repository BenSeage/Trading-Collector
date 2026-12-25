"""Isolated checks for the calendar second source and the boot identity query. No SDK or network.
Usage: run_tests.py source|<slot>. Slot r070 must show the old hold and the old 8 second limit."""
import sys,json,tempfile,types,time,subprocess,shutil,urllib.error
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1] if len(sys.argv)>1 else 'source'
R=MT/'source' if NAME=='source' else MT/'slots'/NAME/'payload/product'
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('network forbidden')
    if event=='sqlite3.connect':raise RuntimeError('not isolated')
sys.addaudithook(guard)
from datetime import date,datetime,timedelta,timezone
from independent_collector import VERSION,boot_start,calendar_manager as cm,calendar_review
from independent_collector.common import atomic,digest
from independent_collector.calendar_windows import window_status
NEW=int(VERSION[-3:])>=71
UTC=timezone.utc;NOW=datetime.now(UTC);YEAR=NOW.astimezone(timezone(timedelta(hours=8))).year
results=[]
def check(name,value,detail=None):
    if not value:raise AssertionError((name,detail))
    results.append(name)
class State:
    def __init__(self):self.log=[]
    def evidence(self,kind,value):self.log.append((kind,json.loads(json.dumps(value,default=str))))
    def kinds(self):return [k for k,_ in self.log]
SERVICE=types.SimpleNamespace(pending=None,processing=False,calendar=None,next_schedule_check=0)

def bundle(root):
    """Two synthetic years: weekdays open except a few holidays. Published dates only, as the parser gives."""
    days={};d=date(YEAR,1,1);closed={date(YEAR,2,16),date(YEAR+1,1,1),date(YEAR+1,3,1)}
    expiry=set()
    while d.year<=YEAR+1:
        opened=d.weekday()<5 and d not in closed
        if opened and d.day>14 and (d.year,d.month) not in expiry:expiry.add((d.year,d.month));e=True
        else:e=False
        days[d.isoformat()]={'date':d.isoformat(),'open':opened,'monthly_expiry':e};d+=timedelta(days=1)
    value,proof,_=cm.compile_calendar([{'days':days}],{},[{'url':cm.ORIGIN+'/x','sha256':'0'*64}])
    folder=root/'versions'/digest(value);folder.mkdir(parents=True)
    atomic(folder/'calendar.json',value);atomic(folder/'schedule.json',proof)
    atomic(folder/'manifest.json',{'SchemaVersion':'IMDC_CALENDAR_BUNDLE_v1','calendar_sha256':digest(value),'schedule_sha256':digest(proof),'ParserVersion':cm.PARSER_VERSION,'Sources':[]})
    return folder,digest(value),value

def rows(value,year,drop=None,extra=None):
    out=[{'Date':f'{year-1911}0104','Name':'國曆新年開始交易日'},{'Date':f'{year-1911}0201','Name':'農曆春節前最後交易日'}]
    for d in value['official_holidays']:
        if d.startswith(str(year)) and date.fromisoformat(d).weekday()<5 and d!=drop:out.append({'Date':f'{year-1911}{d[5:7]}{d[8:]}','Name':'假日'})
    if extra:out.append({'Date':extra,'Name':'臨時休市'})
    return json.dumps(out).encode()

def refused(status=403):
    def build(root,dependency):
        error=urllib.error.HTTPError(cm.URLS['calendar.html'],status,'Forbidden',{},None)
        error.calendar_failure={'source':'calendar.html','http_status':status,'transient':False,'received':{}}
        raise error
    return build

def run(tmp,name,*,age=1,answer=None,status=403,held=False,notices=False,adopted=True):
    root=Path(tmp)/name;folder,sha,value=bundle(root)
    pointer={'folder':str(folder),'calendar_sha256':sha,'previous_sha256':sha,'adopted_at':(NOW-timedelta(days=age)).isoformat()}
    if adopted:pointer['difference']={'candidate_sha256':sha}
    atomic(root/'active.json',pointer)
    if held:atomic(root/'update_hold.json',{'uncertain_after':(NOW-timedelta(hours=1)).isoformat(),'reason':'HTTPError','at':NOW.isoformat()})
    if notices:
        note=[{'NoticeId':'n1','title':'x'}]
        atomic(root/'notice_hold.json',{'uncertain_after':(NOW-timedelta(days=9)).isoformat(),'notices':note});atomic(root/'notice_current.json',{'at':NOW.isoformat(),'notices':note})
    seed=cm.open_bundle(folder)[0];calls=[]
    def get(url):
        calls.append(url)
        body=rows(value,YEAR+1) if answer is None else answer(value)
        if isinstance(body,Exception):raise body
        return body
    extra={'second':lambda c,n:cm.second_source(c,n,get=get)} if NEW else {}
    manager=cm.CalendarManager({'calendar_manager_root':str(root),'official_calendar_path':str(folder/'calendar.json')},seed,builder=refused(status),**extra)
    state=State();manager.poll(state,SERVICE,now=NOW)
    for _ in range(200):
        if manager.future.done():break
        time.sleep(.01)
    calendar=manager.poll(state,SERVICE,now=NOW);manager.close()
    return types.SimpleNamespace(m=manager,state=state,root=root,calls=calls,held=(root/'update_hold.json').exists(),
        usable=getattr(calendar,'uncertain_after',None) is None,sha=calendar.sha256==sha,market=window_status(calendar,{'historical_pause_before_open':600,'historical_query_timeout_seconds':60},NOW)['market_status'])

if int(VERSION[-3:])<72:  # r072 reads no website. See day72_20261225_001.
    with tempfile.TemporaryDirectory(prefix='.tmp-',dir=F) as tmp:
        first=run(tmp,'agree')
        if NEW:
            check('agreement_keeps_the_verified_calendar',first.usable and first.sha and not first.held and first.m.status['state']=='ACTIVE' and first.market in('OPEN','CLOSED'),first.m.status)
            check('agreement_is_recorded_and_visible',first.m.status['source_retry']['using_second_source'] is True and first.m.status['source_retry']['second_source']['years']==[YEAR+1])
            check('no_new_calendar_was_adopted','calendar_version_switched' not in first.state.kinds())
            snap=first.m.snapshot(NOW);check('projection_is_json_and_covered',json.dumps(snap) and snap['currently_covered'])
            old=run(tmp,'heldbefore',held=True)
            check('earlier_failure_hold_is_resolved_with_evidence',old.usable and not old.held and 'calendar_update_hold_resolved' in old.state.kinds(),old.m.status)
            both=run(tmp,'bothyears',answer=lambda v:json.dumps(json.loads(rows(v,YEAR))+json.loads(rows(v,YEAR+1))).encode())
            check('two_published_years_are_both_compared',both.usable and both.m.status['source_retry']['second_source']['years']==[YEAR,YEAR+1])
            cases={'missing_holiday':dict(answer=lambda v:rows(v,YEAR+1,drop=f'{YEAR+1}-03-01')),
                   'extra_closure':dict(answer=lambda v:rows(v,YEAR+1,extra=f'{YEAR+1-1911}0615')),
                   'other_year_only':dict(answer=lambda v:rows(v,YEAR+3)),'empty_answer':dict(answer=lambda v:b'[]'),
                   'html_answer':dict(answer=lambda v:b'<html>'),'second_source_down':dict(answer=lambda v:urllib.error.URLError('down')),
                   'last_full_check_too_old':dict(age=31),'last_full_check_in_future':dict(age=-1),'never_fully_checked':dict(adopted=False)}
            for name,options in cases.items():
                bad=run(tmp,name,**options)
                check('hold_when_'+name,not bad.usable and bad.held and bad.market=='UNKNOWN' and bad.m.status['state']=='UPDATE_FAILED_KEEP_LAST_VALID',bad.m.status)
            other=run(tmp,'status500',status=500)
            check('other_http_errors_do_not_ask_the_second_source',not other.usable and not other.calls)
            resolve=calendar_review.resolve
            calendar_review.resolve=lambda *a:([],['d1'],[])
            note=run(tmp,'reviewed',notices=True,held=True)
            check('reviewed_notices_stay_reviewed',note.usable and note.m.status['state']=='ACTIVE_REVIEWED' and not note.held,note.m.status)
            calendar_review.resolve=lambda cfg,state,notices,now:(notices,[],[])
            note=run(tmp,'unreviewed',notices=True)
            check('unreviewed_notice_still_blocks',not note.usable and note.m.status['state']=='REVIEW_REQUIRED',note.m.status)
            calendar_review.resolve=resolve
            for url in ('https://openapi.twse.com.tw/v1/news/newsList','https://example.com/'):
                try:cm.fetch(url)
                except ValueError as error:check('fetch_refuses_'+url.split('/')[2]+'_'+url.rsplit('/',1)[-1],str(error)=='unapproved_calendar_origin')
                else:raise AssertionError(url)
        else:check('old_version_holds_on_403',not first.usable and first.held and first.market=='UNKNOWN')

if int(VERSION[-3:])<72:  # r072 no longer reads the exchange file. See tail72_20261225_001.
    # A closed night: the operator's own download replaces the refused request, with the same checks.
    from independent_collector import night_plan
    SAVED=W/'research_live/independent_market_collector_v3/metadata/night-references'
    saved=[json.loads(p.read_bytes()) for p in sorted(SAVED.glob('*.json')) if not p.name.endswith('.attempts.json')]
    one,two=[r for r in saved if not r['reference'].get('empty_minutes')][:2]
    named=lambda r:'Daily_'+r['scope']['day'].replace('-','_')+'.zip'
    archive=lambda r:(SAVED/(r['reference']['zip_sha256']+'.zip')).read_bytes()
    fetches=[]
    def refuse(url,**kw):
        fetches.append(url);raise urllib.error.HTTPError(url,403,'Forbidden',{},None)
    cm.fetch=refuse
    def night(root,body):
        meta=Path(root)/'meta';(meta/'night-references/imports').mkdir(parents=True)
        if body:(meta/'night-references/imports'/named(one)).write_bytes(body)
        try:return meta,night_plan.official({'metadata_root':str(meta)},one['scope'],NOW)
        except (OSError,ValueError) as error:return meta,error
    with tempfile.TemporaryDirectory(prefix='.tmp-',dir=F) as tmp:
        meta,got=night(Path(tmp)/'a',archive(one))
        if NEW:
            check('downloaded_official_file_gives_the_same_reference',got==one['reference'] and not fetches,got)
            check('import_uses_no_download_attempt',not list((meta/'night-references').glob('*.attempts.json')))
            check('imported_file_is_kept_by_hash',(meta/'night-references'/(one['reference']['zip_sha256']+'.zip')).read_bytes()==archive(one))
            fetches.clear();meta,got=night(Path(tmp)/'b',archive(two))
            check('file_of_another_day_is_refused',isinstance(got,ValueError) and not fetches and not list((meta/'night-references').glob('*.zip')),got)
            meta,got=night(Path(tmp)/'c',b'<html>challenge</html>')
            check('saved_web_page_is_refused',isinstance(got,ValueError),got)
            meta,got=night(Path(tmp)/'d',None)
            check('without_a_file_the_old_request_is_used',isinstance(got,OSError) and len(fetches)==1)
        else:check('old_version_ignores_the_file',isinstance(got,OSError) and len(fetches)==1)

    # A night whose gap was repaired by a range query still needs one whole-night response.
    from independent_collector import gap_coverage
    calendar=cm.open_bundle(json.loads((SAVED.parent/'calendar/active.json').read_bytes())['folder'])[0]
    TARGET={'day':'2026-12-28','session':'night','product':'TMF','contract':'TMFA7','month':'202701','channel':'Tick','start':'2026-12-24T15:00:00+08:00','end':'2026-12-25T05:00:00+08:00'}
    KEY='01f40e95d3638cfb0aa22742a9c1289fc92d95ae9708f6a2484ad2fdc1e73ae4'
    check('scope_identity_matches_the_live_night',night_plan.identity(TARGET)==KEY)
    REF={'digest':'a'*64,'zip_sha256':'b'*64,'minutes':840,'volume':164249,'last_trade':'2026-12-25T04:59:59+08:00'}
    def planned(*,last=164249,gaps=(),repaired=(),warnings=(),published=()):
        row={'scope':dict(TARGET),'priority':1,'observed':[],'coverage':[{'last_total':last}],'gaps':list(gaps),'repaired':list(repaired),'sources':[],'warnings':list(warnings)}
        kept=night_plan.official,gap_coverage.published_source_valid
        night_plan.official=lambda *a:dict(REF);gap_coverage.published_source_valid=lambda *a:True
        try:out=night_plan.closed_nights({'night_native_repair':night_plan.POLICY},calendar,datetime(2026,12,25,4,tzinfo=UTC),[row],list(published),[])
        finally:night_plan.official,gap_coverage.published_source_valid=kept
        return out,row['wait_reason']
    span={'start':'2026-12-24T15:16:52+08:00','end':'2026-12-24T15:43:32+08:00'}
    out,why=planned(repaired=[span])
    if NEW:check('repaired_night_gets_one_whole_night_query',len(out)==1 and out[0]['id']==KEY and out[0]['query_type']=='AllDay' and why=='waiting_history_eligibility',(out,why))
    else:check('old_version_never_asks_again',out==[] and why=='no_detected_volume_gap')
    check('complete_night_is_not_queried',planned()==([],'no_detected_volume_gap'))
    check('open_gap_is_still_queried',len(planned(gaps=[span])[0])==1)
    check('published_night_is_not_queried_again',planned(repaired=[span],published=[{'id':KEY,'coverage_verified':True,'source':'x','reference':REF}])==([],'verified_closed_night_history'))
    check('more_volume_than_official_is_a_conflict',planned(last=164250,repaired=[span])==([],'night_capture_conflict'))

# Boot identity: the first Windows answers after a boot can be slow.
answer=json.dumps({'record_id':7,'start_time':'2026-12-24T23:02:15.5000000Z','current_boot':'2026-12-24T23:02:15.5000000Z'})
seen=[]
def fake(cost):
    def call(command,timeout,**kw):
        seen.append(timeout)
        if cost>timeout:raise subprocess.TimeoutExpired(command,timeout)
        return types.SimpleNamespace(stdout=answer)
    return call
real=subprocess.run
def query(cost):
    boot_start.subprocess.run=fake(cost)
    try:return boot_start.current_boot()
    except RuntimeError as error:return str(error)
    finally:boot_start.subprocess.run=real
if NEW:
    text=query(200);check('timeout_reason_is_named',text=='windows_boot_evidence_unavailable_TimeoutExpired' and text.replace('_','').isalnum(),text)
    value=query(60);check('slow_boot_is_accepted_after_an_earlier_failure',value[0]=='k12-7-20261224T230215500000Z',value)
    count=len(seen);query(60);check('one_success_is_reused_in_the_process',len(seen)==count)
    boot_start.current_boot.cache_clear()
    answer=answer.replace('"current_boot": "2026-12-24T23:02:15.5','"current_boot": "2026-12-24T23:09:15.5')
    check('mismatch_is_still_refused',query(1)=='windows_boot_evidence_mismatch')
else:check('old_version_gives_up_after_8_seconds',query(60)=='windows_boot_evidence_unavailable' and seen==[8])
print(json.dumps({'version':VERSION,'passed':len(results),'checks':results},ensure_ascii=False,indent=1))
