"""The adopted calendar is a forecast. The broker's own trades decide whether a day was open. No network access."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
import json
from .common import load,atomic,digest,file_sha,stamp,aware,Calendar
from .calendar_windows import coverage

def broker_answer(state,day):
    """What the finished whole-day broker query says about the day session: True, False or None when it cannot tell."""
    row=state.db.execute("SELECT acquired,manifest FROM jobs WHERE product='TMF' AND day=?",(day,)).fetchone()
    if not row or not row['manifest']:return None
    m=json.loads(row['manifest'])
    if row['acquired']:
        if m.get('requested_query_type')!='AllDay' or m.get('requested_date')!=day:return None
        return day+'/day' in m['SessionRows']
    # A complete answer with no rows. Errors, timeouts and partial exports never count.
    if (m.get('reason')=='empty_response_not_holiday_or_no_trade_proof' and m.get('RawCompleteSDKExport') is True
            and m.get('RawRoundTripVerified') is True and m.get('OfficialTradingDate')==day):return False
    return None

def without_day(root,calendar,folder,day,evidence):
    """Next version after a forecast day turned out closed. The night that began before it belongs to the next open day."""
    later=min(d for d in calendar.dates if d>day)
    sessions=[{k:v for k,v in s.items() if k not in ('begin','finish')} for s in calendar.sessions]
    moved=[{**s,'trading_date':later,'session_id':later+'-night'} for s in sessions if (s['trading_date'],s['kind'])==(day,'night')]
    sessions=sorted([s for s in sessions if s['trading_date']!=day and (s['trading_date'],s['kind'])!=(later,'night')]+moved,key=lambda s:s['start'])
    old=calendar.value
    value={**old,'sessions':sessions,'official_holidays':sorted({*old.get('official_holidays',[]),day}),
           'version':old['version'].split('-closed-')[0]+'-closed-'+day,'BrokerClosedDays':[*old.get('BrokerClosedDays',[]),evidence]}
    ranges=[]
    for r in calendar.historical_schedule['coverage']:
        a,b=aware(r['start']),aware(r['end'])
        ranges.append({**r,'sessions_sha256':digest([s for s in sessions if aware(s['start'])<b and aware(s['end'])>a])})
    proof={**calendar.historical_schedule,'PrimaryCalendarSHA256':digest(value),'coverage':ranges}
    target=Path(root)/'versions'/digest(value);target.mkdir(parents=True,exist_ok=True)
    if not (target/'manifest.json').exists():
        atomic(target/'calendar.json',value);atomic(target/'schedule.json',proof)
        atomic(target/'manifest.json',{**load(Path(folder)/'manifest.json'),'calendar_sha256':digest(value),'schedule_sha256':digest(proof),
               'created_at':stamp(),'PreviousCalendarSHA256':calendar.sha256})
    open_bundle(target)
    return str(target.resolve())

def open_bundle(folder):
    folder=Path(folder);manifest=load(folder/'manifest.json');v=load(folder/'calendar.json');proof=load(folder/'schedule.json')
    if manifest['SchemaVersion']!='IMDC_CALENDAR_BUNDLE_v1' or file_sha(folder/'calendar.json')!=manifest['calendar_sha256'] or file_sha(folder/'schedule.json')!=manifest['schedule_sha256']:raise ValueError('calendar_bundle_hash_mismatch')
    cal=Calendar(v);cal.historical_schedule=proof;cal.sha256=manifest['calendar_sha256']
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
    def __init__(self,cfg,bootstrap):
        self.cfg=cfg;self.calendar=bootstrap;self.calendar.sha256=getattr(bootstrap,'sha256',file_sha(cfg['official_calendar_path']));self.review_resolved=False
        self.root=Path(cfg['calendar_manager_root']);self.pending=None;self.notices=[];self.review_signature=None;self.observed=None
        self.status={'state':'BOOTSTRAP','version':bootstrap.version,'calendar_sha256':self.calendar.sha256,'coverage_end':bootstrap.last.isoformat(),'last_update':None,'error':None,'pending_candidate':None,'days':[]}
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
        holds=self.root/'notice_hold.json'
        if holds.is_file():
            hold=load(holds);self.notices=hold['notices'];self.calendar.uncertain_after=aware(hold['uncertain_after']);self.status.update(state='REVIEW_REQUIRED',error='unparsed_official_market_notice',unresolved_notices=self.notices)
        current=self.root/'notice_current.json'
        if current.is_file():self.notices=load(current)['notices']
    def release_hold(self,state):
        """Older versions held history when the exchange website could not be read. That no longer matters."""
        path=self.root/'update_hold.json'
        if path.exists():
            state.evidence('calendar_update_hold_resolved',{'previous':load(path),'reason':'website_checks_retired','calendar_sha256':self.calendar.sha256,'at':stamp()})
            path.unlink()
    def observe_days(self,state,snapshot):
        """A forecast day is closed only if both broker channels agree: a live feed that listened to the whole
        day session without one trade, and a finished whole-day query without one day trade."""
        if not snapshot or snapshot.get('calendar_version')!=self.calendar.version or snapshot['observed_at']==self.observed:return
        days=[]
        for row in snapshot.get('days',[]):
            history=broker_answer(state,row['day'])
            verdict=('OPEN' if row['trades'] or history else 'CLOSED' if row['silent_runs'] and history is False else 'UNKNOWN')
            days.append({**row,'history_day_trades':history,'verdict':verdict})
        self.status['days']=days
        closed=next((r for r in days if r['verdict']=='CLOSED'),None)
        if closed:
            evidence={**closed,'observed_at':snapshot['observed_at']}
            self.pending={'candidate':without_day(self.root,self.calendar,load(self.root/'active.json')['folder'],closed['day'],evidence)}
            state.evidence('calendar_day_closed_by_broker',evidence)
        self.observed=snapshot['observed_at']
    def poll(self,state,service,*,capture=None,dashboard=None,now=None,live_safe=True,snapshot=None):
        now=now or datetime.now(timezone.utc)
        self.release_hold(state)
        if not self.pending and live_safe and not service.pending and not service.processing:self.observe_days(state,snapshot)
        if self.notices and not service.pending and not service.processing and live_safe:
            from .calendar_review import resolve
            unresolved,decisions,blocks=resolve(self.cfg,state,self.notices,now)
            self.review_resolved=not unresolved and not blocks
            signature=digest({'unresolved':unresolved,'decisions':decisions,'blocks':blocks})
            if signature!=self.review_signature:
                self.review_signature=signature
                state.evidence('calendar_notice_review_status',{'unresolved':unresolved,'decisions':decisions,'active_service_blocks':blocks,'original_hold_preserved':True})
                self.status.update(unresolved_notices=unresolved,review_decision_ids=decisions,active_service_blocks=blocks)
            if not unresolved and not blocks:
                transitioned=self.status.get('state')!='ACTIVE_REVIEWED'
                if hasattr(self.calendar,'uncertain_after'):del self.calendar.uncertain_after
                self.status.update(state='ACTIVE_REVIEWED',error=None)
                if capture and transitioned:
                    capture.calendar=bound_capture_calendar(self.calendar)
                    capture.capture('CalendarReview',None,{'decisions':decisions,'calendar_sha256':self.calendar.sha256,'original_hold_preserved':True})
                if transitioned:service.next_schedule_check=0
            else:
                self.calendar.uncertain_after=min(getattr(self.calendar,'uncertain_after',now),now)
                self.status.update(state='SERVICE_WINDOW_BLOCKED' if not unresolved and blocks else 'REVIEW_REQUIRED')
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
            self.status.update(state='ACTIVE_REVIEWED' if self.notices else 'ACTIVE',error=None,version=cal.version,calendar_sha256=cal.sha256,coverage_end=cal.last.isoformat(),last_update=pointer['adopted_at'],pending_candidate=None,sources=manifest['Sources'],parser_version=manifest['ParserVersion'],last_difference=difference)
            self.pending=None
        return self.calendar
    def snapshot(self,now=None):
        now=now or datetime.now(timezone.utc)
        return {**self.status,'coverage_start':self.calendar.first.isoformat(),'coverage_end':self.calendar.last.isoformat(),'currently_covered':self.calendar.first<=now<=self.calendar.last and not (getattr(self.calendar,'uncertain_after',None) and now>=self.calendar.uncertain_after),
                'expires_within_7days':self.calendar.last-now<timedelta(days=7),'no_SDK_calls':True,'no_network':True}
