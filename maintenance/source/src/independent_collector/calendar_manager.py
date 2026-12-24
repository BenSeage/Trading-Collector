"""One bounded SDK-free updater. Immutable candidates, atomic pointer, safe Service adoption."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import date,datetime,timezone,timedelta
from urllib.parse import quote
import urllib.request,urllib.error,re,time,os,json
from http.client import IncompleteRead
from .common import load,atomic,digest,file_sha,stamp,aware,Calendar,TPE
from .calendar_parser import parse_annual,rule_evidence,compile_calendar,relevant_notices,ORIGIN,PARSER_VERSION
from .calendar_review import notice_is_pdf

RETRY_DELAYS=(30,120,600,1800,3600)
CHECK_INTERVAL=86400
# When TAIFEX refuses programs, the TWSE open data schedule can confirm that the last verified calendar still
# holds. It never supplies a calendar, and the last full TAIFEX check must be recent.
SECOND_SOURCE='https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule'
SECOND_SOURCE_MAX_AGE=timedelta(days=30)

URLS={'calendar.html':ORIGIN+'/cht/4/calendar','tx_rules.html':ORIGIN+'/cht/2/tX','tmf_rules.html':ORIGIN+'/cht/2/tMF',
      'night_rules.html':ORIGIN+'/cht/4/aHIntroduction','announcements.xml':ORIGIN+'/cht/11/RSS1'}

def fetch(url,timeout=10,*,limit=2097152):
    if not url.startswith(ORIGIN+'/') and url!=SECOND_SOURCE:raise ValueError('unapproved_calendar_origin')
    # Encode the HTTP request target only. Keep the original RSS link and NoticeId for review.
    uri=quote(url,safe=":/?#[]@!$&'()*+,;=%")
    request=urllib.request.Request(uri,headers={'User-Agent':'IMDC-CalendarManager/1.0'})
    try:response=urllib.request.urlopen(request,timeout=timeout)
    except (OSError,IncompleteRead) as exc:
        exc.calendar_stage='connect_or_headers'
        raise
    with response:
        if response.url!=SECOND_SOURCE if url==SECOND_SOURCE else not response.url.startswith(ORIGIN+'/'):raise ValueError('calendar_redirect_origin')
        body=bytearray();deadline=time.monotonic()+15
        while True:
            try:
                if time.monotonic()>deadline:raise TimeoutError('calendar_source_deadline')
                chunk=response.read1(min(65536,limit+1-len(body)))
            except (OSError,IncompleteRead) as exc:
                exc.calendar_stage='body'
                raise
            if not chunk:break
            body.extend(chunk)
            if len(body)>limit:raise ValueError('calendar_source_capacity')
        return bytes(body)

def second_source(calendar,now,*,get=fetch):
    """Compare weekday closures for every year TWSE publishes. Any difference is an error, never a new calendar."""
    raw=get(SECOND_SOURCE);years={}
    for row in json.loads(raw):
        text=row['Date']
        if not re.fullmatch(r'\d{7}',text):raise ValueError('second_source_format_changed')
        day=date(int(text[:3])+1911,int(text[3:5]),int(text[5:]));closed=years.setdefault(day.year,set())
        # The first and last trading days around a holiday are listed too, and they are open.
        if '\u958b\u59cb\u4ea4\u6613' not in row['Name'] and '\u6700\u5f8c\u4ea4\u6613' not in row['Name'] and day.weekday()<5:closed.add(day.isoformat())
    year=now.astimezone(TPE).year
    if not years or not set(years)<={year,year+1}:raise ValueError('second_source_year_unexpected')
    known=calendar.value['official_holidays']
    for y,closed in years.items():
        if closed!={d for d in known if d.startswith(str(y)) and date.fromisoformat(d).weekday()<5}:raise ValueError('second_source_calendar_mismatch')
    return {'url':SECOND_SOURCE,'sha256':__import__('hashlib').sha256(raw).hexdigest(),'years':sorted(years),'calendar_sha256':calendar.sha256,'at':stamp()}

def build_candidate(root,dependency_path,*,get=fetch,now=None):
    now=(now or datetime.now(timezone.utc)).astimezone(TPE);root=Path(root);rawroot=root/'sources';rawroot.mkdir(parents=True,exist_ok=True)
    began=time.monotonic();docs={};records=[]
    def acquire(name,url):
        start=time.monotonic()
        try:
            if start-began>85:
                exc=TimeoutError('calendar_update_total_deadline');exc.calendar_stage='batch_deadline'
                raise exc
            body=get(url)
        except (OSError,IncompleteRead) as exc:
            cause=getattr(exc,'reason',exc)
            transient=isinstance(cause,(TimeoutError,ConnectionError,IncompleteRead))
            exc.calendar_failure={'source':name,'stage':getattr(exc,'calendar_stage','fetch'),
                'elapsed_ms':round((time.monotonic()-start)*1000),'batch_ms':round((time.monotonic()-began)*1000),
                'cause':type(cause).__name__,'http_status':getattr(exc,'code',None),'transient':transient,
                'received':{r['name']:r['sha256'] for r in records}}
            raise
        sha=__import__('hashlib').sha256(body).hexdigest();path=rawroot/(sha+Path(name).suffix)
        if not path.exists():
            with path.open('xb') as f:f.write(body);f.flush();os.fsync(f.fileno())
        records.append({'name':name,'url':url,'sha256':sha,'fetched_at':stamp(),'bytes':len(body),'path':str(path.resolve())});docs[name]=body
        return path
    for name,url in URLS.items():acquire(name,url)
    found=sorted(set(int(y) for y in re.findall(r'/file/taifex/CHINESE/4/(20\d\d)Calendar\.pdf',docs['calendar.html'].decode('utf-8'))))
    years=[y for y in found if now.year<=y<=now.year+1]
    if now.year not in years:raise ValueError('current_official_annual_calendar_not_published')
    annuals=[parse_annual(acquire(str(y)+'.pdf',ORIGIN+f'/file/taifex/CHINESE/4/{y}Calendar.pdf'),y,dependency_path) for y in years]
    rules=rule_evidence(docs);notices=relevant_notices(docs['announcements.xml'])
    # Freeze annual and rule inputs before downloading any notice PDF.
    rule_sources=[r for r in records if r['name'].endswith('.pdf') or r['name'] in ('tx_rules.html','tmf_rules.html','night_rules.html')]
    for notice in notices[:16]:
        suffix='.pdf' if notice_is_pdf(notice) else '.html'
        name='notice-'+notice['NoticeId']+suffix
        path=acquire(name,notice['link'])
        if suffix=='.pdf' and not docs[name].startswith(b'%PDF-'):raise ValueError('notice_pdf_format_changed')
        notice.update(ContentSHA256=file_sha(path),ContentPath=str(path),ContentFetchedAt=stamp())
    if len(notices)>16:raise ValueError('notice_full_content_fetch_bound')
    # HTML decoration and news ordering do not make a new trading calendar version.
    value,proof,days=compile_calendar(annuals,rules,rule_sources)
    folder=root/'versions'/digest(value);folder.mkdir(parents=True,exist_ok=True)
    manifest={'SchemaVersion':'IMDC_CALENDAR_BUNDLE_v1','calendar_sha256':digest(value),'schedule_sha256':digest(proof),'ParserVersion':PARSER_VERSION,
              'Sources':records,'created_at':stamp(),'CoverageStart':value['CoverageStart'],'CoverageEnd':value['CoverageEnd'],'unresolved_notices':notices,
              'official_published_years':found,'parsed_years':years,'explicit_civil_days':len(days)}
    if not (folder/'manifest.json').exists():
        atomic(folder/'calendar.json',value);atomic(folder/'schedule.json',proof);atomic(folder/'days.json',days);atomic(folder/'manifest.json',manifest)
    else:
        existing=load(folder/'manifest.json')
        if existing['calendar_sha256']!=digest(value) or file_sha(folder/'calendar.json')!=digest(value):raise ValueError('existing_calendar_version_conflict')
    # Each check remains auditable even if trading sessions did not change.
    check={'at':stamp(),'candidate':str(folder.resolve()),'notices':notices,'Sources':records,'parsed_years':years,'status':'REVIEW_REQUIRED' if notices else 'VALIDATED'}
    checks=root/'checks';checks.mkdir(exist_ok=True);atomic(checks/(str(time.time_ns())+'.json'),check)
    return check

def open_bundle(folder):
    folder=Path(folder);manifest=load(folder/'manifest.json');v=load(folder/'calendar.json');proof=load(folder/'schedule.json')
    if manifest['SchemaVersion']!='IMDC_CALENDAR_BUNDLE_v1' or file_sha(folder/'calendar.json')!=manifest['calendar_sha256'] or file_sha(folder/'schedule.json')!=manifest['schedule_sha256']:raise ValueError('calendar_bundle_hash_mismatch')
    cal=Calendar(v);cal.historical_schedule=proof;cal.sha256=manifest['calendar_sha256']
    from .calendar_windows import coverage
    if proof['PrimaryCalendarSHA256']!=cal.sha256 or not coverage(cal):raise ValueError('calendar_bundle_coverage_invalid')
    for left,right in zip(cal.sessions,cal.sessions[1:]):
        if left['finish']>=right['begin']:raise ValueError('calendar_session_overlap')
    return cal,manifest

def retain_explicit_prefix(candidate,old,root):
    cal,manifest=open_bundle(candidate)
    prefix=[{k:v for k,v in s.items() if k not in ('begin','finish')} for s in old.sessions if s['finish']<cal.first]
    if not prefix:
        # The shipped seed is immutable input, not an external active pointer.
        folder=Path(root)/'versions'/cal.sha256;folder.mkdir(parents=True,exist_ok=True)
        if not (folder/'manifest.json').exists():
            for name in ('calendar.json','schedule.json','days.json'):
                if (Path(candidate)/name).is_file():atomic(folder/name,load(Path(candidate)/name))
            atomic(folder/'manifest.json',manifest)
        open_bundle(folder)
        return str(folder.resolve())
    value={**cal.value,'sessions':prefix+cal.value['sessions'],'HistoricalPrefixSHA256':digest(prefix),
           'quarantined_dates':old.value.get('quarantined_dates',[]),'quarantine_reasons':old.value.get('quarantine_reasons',[])}
    value['version']=cal.version+'-prefix-'+digest(prefix)[:12]
    proof={**cal.historical_schedule,'PrimaryCalendarSHA256':digest(value)}
    folder=Path(root)/'versions'/digest(value);folder.mkdir(parents=True,exist_ok=True)
    if not (folder/'manifest.json').exists():
        atomic(folder/'calendar.json',value);atomic(folder/'schedule.json',proof)
        atomic(folder/'manifest.json',{**manifest,'calendar_sha256':digest(value),'schedule_sha256':digest(proof),
               'PreservedPrefixEvidenceSHA256':old.sha256,'PrefixNotRequalified':True,'CandidateCalendarSHA256':cal.sha256})
    return str(folder.resolve())

def bound_capture_calendar(calendar):
    from .capture.schema import Calendar as RawCalendar
    class BoundCalendar(RawCalendar):
        def resolve(self,exchange_time,month):
            result=super().resolve(exchange_time,month)
            if result and month in result.get('excluded_contract_months',[]):return None
            # A pending review blocks history, repair and scans on its own. Events are
            # append only, so keep the last verified label and mark it for review.
            uncertain=getattr(calendar,'uncertain_after',None)
            if result and uncertain and aware(exchange_time)>=uncertain:result['review_pending']=True
            return result
    result=BoundCalendar(calendar.value);result.version=calendar.version+'@sha256:'+calendar.sha256
    return result

class CalendarManager:
    def __init__(self,cfg,bootstrap,*,builder=build_candidate,second=second_source,clock=time.monotonic):
        self.cfg=cfg;self.second=second;self.calendar=bootstrap;self.calendar.sha256=getattr(bootstrap,'sha256',file_sha(cfg['official_calendar_path']));self.review_resolved=False
        self.root=Path(cfg['calendar_manager_root']);self.builder=builder;self.clock=clock;self.pool=None;self.future=None;self.started=None;self.next_check=0;self.pending=None;self.notices=[];self.review_signature=None
        self.retry_count=0;self.regular_due=0;self.reuse_until=None
        self.status={'state':'BOOTSTRAP','version':bootstrap.version,'calendar_sha256':self.calendar.sha256,'coverage_end':bootstrap.last.isoformat(),'last_update':None,'error':None,'pending_candidate':None,'source_check_interval_seconds':CHECK_INTERVAL}
        pointer=self.root/'active.json'
        if not pointer.is_file() and cfg.get('calendar_seed_bundle_path'):
            seed=Path(cfg['calendar_seed_bundle_path'])
            if file_sha(seed/'manifest.json')!=cfg.get('calendar_seed_manifest_sha256'):raise ValueError('calendar_seed_source_changed')
            folder=retain_explicit_prefix(seed,bootstrap,self.root);cal,manifest=open_bundle(folder)
            atomic(pointer,{'folder':folder,'calendar_sha256':cal.sha256,'previous_sha256':bootstrap.sha256,'adopted_at':stamp()})
        if pointer.is_file():
            try:
                active=load(pointer);folder=Path(active['folder']).resolve()
                if not folder.is_relative_to((self.root/'versions').resolve()):raise ValueError('calendar_pointer_outside_owned_versions')
                self.calendar,manifest=open_bundle(folder)
                self.status.update(state='ACTIVE',version=self.calendar.version,calendar_sha256=self.calendar.sha256,coverage_end=self.calendar.last.isoformat(),last_update=active['adopted_at'],sources=manifest['Sources'],parser_version=manifest['ParserVersion'])
            except (ValueError,OSError,KeyError) as error:
                self.status.update(state='BOOTSTRAP_RECOVERY_REQUIRED',error=type(error).__name__)
                self.calendar.uncertain_after=datetime.now(timezone.utc)
        update_hold=self.root/'update_hold.json'
        if update_hold.is_file():
            self.calendar.uncertain_after=aware(load(update_hold)['uncertain_after'])
            self.status.update(state='UPDATE_FAILED_KEEP_LAST_VALID',error='previous_source_update_unverified')
        holds=self.root/'notice_hold.json'
        if holds.is_file():
            hold=load(holds);self.notices=hold['notices'];self.calendar.uncertain_after=aware(hold['uncertain_after']);self.status.update(state='REVIEW_REQUIRED',error='unparsed_official_market_notice',unresolved_notices=self.notices)
        current=self.root/'notice_current.json'
        if current.is_file():self.notices=load(current)['notices']
    def prior_evidence(self,now,received):
        # Only bridge a short transport failure. Never clear an existing uncertainty.
        if (not self.notices or not self.review_resolved or self.status['state']!='ACTIVE_REVIEWED'
            or getattr(self.calendar,'uncertain_after',None) or (self.root/'update_hold.json').exists()
            or not self.calendar.first<=now<=self.calendar.last or self.status.get('parser_version')!=PARSER_VERSION):
            return None
        try:
            pointer=load(self.root/'active.json');current=load(self.root/'notice_current.json')
            checked=aware(current['at']);adopted=aware(pointer['adopted_at'])
            if not (checked<=adopted<=now<checked+timedelta(seconds=CHECK_INTERVAL)):return None
            if (pointer['calendar_sha256']!=self.calendar.sha256 or pointer['difference']['candidate_sha256']!=self.calendar.sha256
                or pointer['adopted_at']!=self.status['last_update'] or current['notices']!=self.notices
                or file_sha(self.root/'notice_sets'/(digest(current)+'.json'))!=digest(current)):return None
            # The immutable bundle can be older than the last RSS check. A mismatch
            # is conservative: keep the hold and still retry the full check.
            known={r['name']:r['sha256'] for r in self.status['sources']}
            if any(known.get(name)!=sha for name,sha in received.items()):return None
            return checked
        except (OSError,KeyError,ValueError,TypeError):return None
    def check_sources(self):
        """Runs in the worker thread. A refusal by TAIFEX is still a failure, with the second source attached."""
        try:return self.builder(self.root,self.cfg.get('calendar_dependency_path'))
        except OSError as error:
            detail=getattr(error,'calendar_failure',{})
            if detail.get('http_status')==403:
                try:detail['second_source']=self.second(self.calendar,datetime.now(timezone.utc))
                except (OSError,IncompleteRead,ValueError,KeyError,TypeError) as other:detail['second_source_error']=str(other)[:128]
            raise
    def confirmed(self,now,evidence):
        """Keep using the last verified calendar while a full TAIFEX check is recent."""
        if not evidence or self.pending or evidence['calendar_sha256']!=self.calendar.sha256:return False
        try:pointer=load(self.root/'active.json')
        except (OSError,ValueError):return False
        if pointer['calendar_sha256']!=self.calendar.sha256 or not pointer.get('difference'):return False
        return timedelta()<=now-aware(pointer['adopted_at'])<SECOND_SOURCE_MAX_AGE
    def release_hold(self,state,evidence):
        # Append the resolution before removing the derived failure latch.
        path=self.root/'update_hold.json'
        if path.exists():
            state.evidence('calendar_update_hold_resolved',{'previous':load(path),'second_source':evidence,'calendar_sha256':self.calendar.sha256,'at':stamp()})
            path.unlink()
        # Reviewed notices are checked again below before their own uncertainty is lifted.
        if not self.notices:
            if hasattr(self.calendar,'uncertain_after'):del self.calendar.uncertain_after
            self.status.update(state='ACTIVE',error=None)
    def hold_update(self,now,reason):
        self.reuse_until=None
        self.calendar.uncertain_after=min(getattr(self.calendar,'uncertain_after',now),now)
        path=self.root/'update_hold.json'
        if not path.exists():atomic(path,{'uncertain_after':self.calendar.uncertain_after.isoformat(),'reason':reason,'at':stamp()})
        self.status.update(state='UPDATE_FAILED_KEEP_LAST_VALID',error=reason)
    def poll(self,state,service,*,capture=None,dashboard=None,now=None,live_safe=True):
        now=now or datetime.now(timezone.utc)
        if self.reuse_until and (now>=self.reuse_until[0] or self.clock()>=self.reuse_until[1]):
            self.hold_update(now,'prior_source_check_expired')
            self.status['source_retry']['using_prior']=False
            state.evidence('calendar_prior_check_expired',self.status['source_retry'])
        if self.future and self.future.done():
            try:
                result=self.future.result();self.status.update(last_check=result['at'],error=None)
                state.evidence('calendar_update_checked',result)
                if result['status']=='REVIEW_REQUIRED':
                    self.notices=result['notices']
                    sets=self.root/'notice_sets';sets.mkdir(parents=True,exist_ok=True);record={'at':result['at'],'notices':self.notices};atomic(sets/(digest(record)+'.json'),record);atomic(self.root/'notice_current.json',record)
                    self.status.update(state='REVIEW_REQUIRED',error='unparsed_official_market_notice',unresolved_notices=result['notices'])
                    self.calendar.uncertain_after=min(getattr(self.calendar,'uncertain_after',now),now);self.pending=result if result.get('candidate') else None;self.status['pending_candidate']=result.get('candidate')
                    if not (self.root/'notice_hold.json').exists():atomic(self.root/'notice_hold.json',{'uncertain_after':now.isoformat(),'notices':result['notices'],'automatic_clear':False})
                else:self.pending=result;self.status.update(state='CANDIDATE_READY',pending_candidate=result['candidate'])
            except BaseException as error:
                detail=getattr(error,'calendar_failure',{})
                delay=None;checked=None;clock=self.clock()
                if detail.get('transient') and self.retry_count<len(RETRY_DELAYS):
                    delay=RETRY_DELAYS[self.retry_count]
                    if not self.pending and live_safe and not service.pending and not service.processing:
                        checked=self.prior_evidence(now,detail['received'])
                    self.retry_count+=1
                self.next_check=min(clock+delay,self.regular_due) if delay else self.regular_due
                agreed=self.confirmed(now,detail.get('second_source'))
                self.pending=None
                if agreed:
                    self.reuse_until=None;self.release_hold(state,detail['second_source'])
                elif checked:
                    until=checked+timedelta(seconds=CHECK_INTERVAL)
                    if not self.reuse_until:self.reuse_until=(until,clock+(until-now).total_seconds())
                else:self.hold_update(now,type(error).__name__)
                retry={'type':type(error).__name__,'previous_calendar_retained':True,**detail,
                       'using_prior':bool(checked),'using_second_source':agreed,'prior_checked_at':checked.isoformat() if checked else None,
                       'retry_number':self.retry_count if delay else None,'retry_delay_s':delay,
                       'next_check_at':(now+timedelta(seconds=max(0,self.next_check-clock))).isoformat()}
                self.status.update(last_failure_at=stamp(),pending_candidate=None,source_retry=retry)
                state.evidence('calendar_update_failure',retry)
            else:
                self.retry_count=0;self.reuse_until=None;self.next_check=self.started+CHECK_INTERVAL
                self.status.pop('source_retry',None)
            self.future=None;self.started=None
        if self.notices and not service.pending and not service.processing and live_safe:
            from .calendar_review import resolve
            unresolved,decisions,blocks=resolve(self.cfg,state,self.notices,now)
            self.review_resolved=not unresolved and not blocks
            signature=digest({'unresolved':unresolved,'decisions':decisions,'blocks':blocks})
            if signature!=self.review_signature:
                self.review_signature=signature
                state.evidence('calendar_notice_review_status',{'unresolved':unresolved,'decisions':decisions,'active_service_blocks':blocks,'original_hold_preserved':True})
                self.status.update(unresolved_notices=unresolved,review_decision_ids=decisions,active_service_blocks=blocks)
            if not unresolved and not blocks and not (self.root/'update_hold.json').is_file():
                transitioned=self.status.get('state')!='ACTIVE_REVIEWED'
                if hasattr(self.calendar,'uncertain_after'):del self.calendar.uncertain_after
                self.status.update(state='ACTIVE_REVIEWED',error=None)
                if capture and transitioned:
                    capture.calendar=bound_capture_calendar(self.calendar)
                    capture.capture('CalendarReview',None,{'decisions':decisions,'calendar_sha256':self.calendar.sha256,'original_hold_preserved':True})
                if transitioned:service.next_schedule_check=0
            elif unresolved or blocks:
                self.calendar.uncertain_after=min(getattr(self.calendar,'uncertain_after',now),now)
                self.status.update(state='SERVICE_WINDOW_BLOCKED' if not unresolved and blocks else 'REVIEW_REQUIRED')
            elif self.status['state']!='UPDATE_FAILED_KEEP_LAST_VALID':
                self.status.update(state='UPDATE_FAILED_KEEP_LAST_VALID',error='previous_source_update_unverified')
        if self.future and self.clock()-self.started>100:
            self.reuse_until=None
            if 'source_retry' in self.status:self.status['source_retry']['using_prior']=False
            self.status.update(state='UPDATE_TIMEOUT_KEEP_LAST_VALID',error='updater_inflight_no_replacement_thread')
            self.calendar.uncertain_after=min(getattr(self.calendar,'uncertain_after',now),now)
            if not (self.root/'update_hold.json').exists():atomic(self.root/'update_hold.json',{'uncertain_after':self.calendar.uncertain_after.isoformat(),'reason':'update_timeout','at':stamp()})
        if self.pending and not service.pending and not service.processing and live_safe and (not self.notices or self.review_resolved):
            old=self.calendar;folder=retain_explicit_prefix(self.pending['candidate'],old,self.root);cal,manifest=open_bundle(folder)
            before={s['session_id']:{k:v for k,v in s.items() if k not in ('begin','finish')} for s in old.sessions}
            after={s['session_id']:{k:v for k,v in s.items() if k not in ('begin','finish')} for s in cal.sessions}
            added=sorted(after.keys()-before.keys());removed=sorted(before.keys()-after.keys());changed=sorted(k for k in before.keys()&after.keys() if before[k]!=after[k])
            difference={'added_count':len(added),'removed_count':len(removed),'modified_count':len(changed),'sample_limit':32,
                        'added_sample':added[:32],'removed_sample':removed[:32],'modified_sample':changed[:32],
                        'previous_records_not_rewritten':True,'previous_sha256':old.sha256,'candidate_sha256':cal.sha256}
            state.evidence('calendar_candidate_difference_validated',difference)
            pointer={'folder':folder,'calendar_sha256':cal.sha256,'previous_sha256':old.sha256,'adopted_at':stamp(),'difference':difference}
            atomic(self.root/'active.json',pointer)
            self.calendar=cal;service.calendar=cal;service.next_schedule_check=0
            if capture:
                capture.calendar=bound_capture_calendar(cal)
                capture.capture('CalendarChange',None,{'old_sha256':old.sha256,'calendar_sha256':cal.sha256,'version':cal.version,'historical_request_inflight':False})
            if dashboard:dashboard.calendar=cal;dashboard.metadata_version=None
            state.evidence('calendar_version_switched',pointer)
            # Append the resolution before removing the derived failure latch.
            if (self.root/'update_hold.json').exists():
                state.evidence('calendar_update_hold_resolved',{'previous':load(self.root/'update_hold.json'),'calendar_sha256':cal.sha256,'at':stamp()})
                (self.root/'update_hold.json').unlink()
            self.status.update(state='ACTIVE_REVIEWED' if self.notices else 'ACTIVE',error=None,version=cal.version,calendar_sha256=cal.sha256,coverage_end=cal.last.isoformat(),last_update=pointer['adopted_at'],pending_candidate=None,sources=manifest['Sources'],parser_version=manifest['ParserVersion'],last_difference=difference)
            self.pending=None;self.reuse_until=None
        if not self.future and self.clock()>=self.next_check:
            if self.pool is None:self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='calendar-source-check')
            self.started=self.clock()
            if self.started>=self.regular_due:
                self.retry_count=0;self.regular_due=self.started+CHECK_INTERVAL
            self.next_check=self.regular_due
            self.future=self.pool.submit(self.check_sources)
        return self.calendar
    def snapshot(self,now=None):
        now=now or datetime.now(timezone.utc)
        return {**self.status,'coverage_start':self.calendar.first.isoformat(),'coverage_end':self.calendar.last.isoformat(),'currently_covered':self.calendar.first<=now<=self.calendar.last and not (getattr(self.calendar,'uncertain_after',None) and now>=self.calendar.uncertain_after),
                'expires_within_7days':self.calendar.last-now<timedelta(days=7),'update_inflight':self.future is not None,'no_SDK_calls':True}
    def close(self):
        if self.pool:self.pool.shutdown(wait=False,cancel_futures=True)
