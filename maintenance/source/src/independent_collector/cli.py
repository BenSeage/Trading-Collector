"""Read-only status/plan paths do not create DBs, start owners, or import Shioaji."""
from pathlib import Path
from datetime import datetime,timezone
import argparse,json,time,uuid,shutil
from .relocation import ORIGIN, RELEASE
from .common import load,atomic,stamp,calendar_from_config,validate_config,digest
from .state import read_state
from .schedule import plan
from .inventory import inventory_jobs

def effective_calendar(cfg):
    pointer=Path(cfg['calendar_manager_root'])/'active.json' if cfg.get('calendar_manager_enabled') else None
    if not pointer or not pointer.exists():return calendar_from_config(cfg)
    from .calendar_manager import open_bundle
    active=load(pointer)
    cal,_=open_bundle(active['folder'])
    if cal.sha256!=active['calendar_sha256']:raise ValueError('active_calendar_binding_changed')
    return cal

def coverage(jobs,proposed=None,review_index=None,cfg=None,calendar=None,acquisition=None):
    if acquisition is not None:
        from .dashboard_projection import acquisition_source,acquisition_day,acquisition_counts
        reviews={r['RequestId']:r for r in acquisition.get('hcb_reviews',[])}
        items={i['request_id']:i for i in acquisition.get('history_item_reviews',[])}
        from .joined_night import joined_days
        nights=joined_days(acquisition.get('whole_nights',()),calendar) if calendar is not None else {};joined={}
        grouped={}
    from .closed_nights import official_day
    rows=[];total=0;size=0;complete=[]
    for j in jobs:
        m=json.loads(j['manifest']) if j.get('manifest') else {};n=m.get('RowCount',m.get('rows',0));total+=n
        size+=sum(f.get('bytes',0) for f in m.get('files',{}).values()) if m.get('files') else m.get('bytes',0)
        if m.get('CompletenessStatus')=='COMPLETE' and j['status']=='VALIDATED':complete.append(j['day'])
        rows.append({'Product':j['product'],'DatasetGeneration':j.get('generation',m.get('DatasetGeneration','UNKNOWN')),
                     'TradeObserved':bool(m.get('TradeObserved',n>0)), 'FullEightFieldsAcquired':m.get('FullEightFieldsAcquired',False),
                     'QuoteFieldsPresent':m.get('QuoteFieldsPresent',False),'QuoteAvailability':m.get('QuoteAvailability','NOT_AVAILABLE_LEGACY' if j.get('generation')=='legacy_v1' else 'NOT_VERIFIED'),
                     'QuoteQuality':m.get('QuoteQuality'),'SourceCompleteness':m.get('SourceCompleteness','UNKNOWN'),
                     'FileIntegrity':m.get('FileIntegrity','UNKNOWN'),'SchemaIntegrity':m.get('SchemaIntegrity','LEGACY_FOUR_FIELDS_ONLY' if j.get('generation')=='legacy_v1' else 'NOT_VERIFIED'),
                     'TemporalIntegrity':m.get('TemporalIntegrity','NOT_VERIFIED'),'TradingDateSemantics':m.get('TradingDateSemantics','AS_RECORDED'),
                     'SessionCoverage':m.get('SessionCoverage'),'SchemaVersion':m.get('SchemaVersion'),
                     'ContractType':m.get('ContractType','R1'),'ActualContract':m.get('ActualContract'),'ActualDeliveryMonth':m.get('ActualDeliveryMonth'),
                     'OfficialTradingDate':j['day'],'CivilDate':m.get('CivilDates'),'Session':m.get('SessionRows'),'SourceType':m.get('SourceType','HistoricalBackfill'),
                     'RowCount':n,'FirstTimestamp':m.get('FirstTimestamp'),'LastTimestamp':m.get('LastTimestamp'),'FilePath':m.get('final',m.get('path')),
                     'FileSize':sum(f.get('bytes',0) for f in m.get('files',{}).values()) if m.get('files') else m.get('bytes'), 'FileSHA256':m.get('files',{}),
                     'DownloadedAt':m.get('DownloadedAt',m.get('fetched_at')),'ValidationStatus':j['status'],'CompletenessStatus':m.get('CompletenessStatus','UNKNOWN'),
                     'ContractVerified':m.get('ContractVerified',False),'FailureReason':j.get('reason'),'RetryCount':max(0,j['attempts']-1),'NextRetryAt':j['next_retry'] or None})
        if official_day(j['day'])!=j['day']:
            rows[-1].update(SupplierQueryDate=j['day'],OfficialTradingDate=official_day(j['day']))
        item=(review_index or {}).get(m.get('request_id'))
        if item:
            if digest(m)!=item['manifest_sha256']:
                raise ValueError('review_manifest_changed')
            note=item['diagnostic']
            sessions={c['mapped_day']+'/'+c['session']:c['rows'] for c in item['coverage']}
            if sum(sessions.values())+item['unassigned_rows']!=n:
                raise ValueError('review_source_row_count_mismatch')
            rows[-1].update(RequestId=m['request_id'],SupplierQueryDate=item['query_day'],
                OriginalOfficialTradingDate=j['day'],OfficialTradingDate=note['mapped_day'],
                OriginalSession=m['SessionRows'],Session=sessions,InSessionRows=sum(sessions.values()),
                OriginalSessionCoverage=m.get('SessionCoverage'),
                SessionCoverage={'Status':'PARTIAL','ObservedSessions':[x['session'] for x in item['coverage']],
                    'PairedObservedSessions':note['mapped_sessions'],'UnassignedRows':item['unassigned_rows']},
                TradingDateSemantics='REVIEWED_OFFICIAL_OBSERVATIONS',Review=item,
                FullDay='NOT_PROVEN', NativeTickPromoted=False)
        if acquisition is not None and rows[-1]['DatasetGeneration']=='hist_v2':
            result=acquisition_source(j,m,reviews,items,review_index or {},acquisition.get('history_review'),nights)
            if result['joined_night']:joined[m['request_id']]=result['joined_night']
            if result['processed_release']:rows[-1]['ProcessedRelease']=result['processed_release']
            grouped.setdefault(rows[-1]['OfficialTradingDate'],[]).append(dict(status=j['status'],**result))
    from .reference_minutes import repair_projection,repair_counts,by_official
    parts=[];destinations={}
    projected=0
    published={j['day'] for j,r in zip(jobs,rows) if r['DatasetGeneration']=='hist_v2' and r['RowCount']>0}
    for j,r in zip(jobs,rows):
        count=r['RowCount']
        if r['DatasetGeneration']=='legacy_v1' and (proposed or {}).get('legacy_upgrade_enabled'):
            from .inventory import legacy_evidence
            proof=legacy_evidence(json.loads(j['manifest']))
            if proof:
                count=0 if j['day'] in published else proof['observed_rows']
                r.update(LegacyObservation=proof['reason'],CountedRows=count,ReadableSessionRows=proof['by_session'])
        if calendar is not None:
            from .reference_minutes import inventory,projection
            d=j['day']
            legacy=r['DatasetGeneration']=='legacy_v1'
            if not legacy and j['product']=='TMF' and j['manifest']:
                repair=repair_projection(cfg,calendar,d,j['status'],digest(json.loads(j['manifest'])),review_index)
                if repair:
                    parts.append(repair)
                    if d==repair['day'] or repair['day'] not in destinations:destinations[repair['day']]=r
            if (legacy and d not in published and d in inventory()['regressions']) or (not legacy and d in inventory()['nights']):
                extra=projection(cfg,calendar,d,'legacy_v1' if legacy else j['status'],digest(json.loads(j['manifest'] or '{}')))
                if extra:r['local_evidence']=extra
        projected+=count or 0
    repairs=by_official(parts)
    for official,scope in repairs.items():
        destinations[official]['repair']=scope
    acquisition_view={}
    if acquisition is not None:
        dates={d:acquisition_day(sources,any(part.get('order_reference') for part in repairs.get(d,{}).get('sessions',{}).values()))
               for d,sources in grouped.items()}
        for row in rows:
            if row['DatasetGeneration']=='hist_v2':row['OfficialDayAcquisition']=dates[row['OfficialTradingDate']]
        acquisition_view['acquisition']=acquisition_counts(dates.values())
        acquisition_view['joined_nights']=joined
        from .session_quality import project
        from .dashboard_projection import gap_projection
        acquisition_view['session_quality']=project(jobs,calendar,
            gap_projection(Path(cfg['metadata_root'])/'capture_coverage.json'),acquisition.get('native_records',()))
    denominator=(proposed or {}).get('target_count')
    observed=[row['OfficialTradingDate'] for row,j in zip(rows,jobs) if j['acquired']]
    return {**acquisition_view,'mode':'Strict TMF Priority','rows':rows,'repair':repair_counts(r['repair'] for r in rows if 'repair' in r),'observed_dates':len({row['OfficialTradingDate'] for row in rows}),'TMF_tick_rows_declared':total,'TMF_rows_projected':projected,'bytes_declared':size,
            'earliest_observed':min(observed,default=None),'latest_observed':max(observed,default=None),
            'complete_dates':len(complete),'complete_date_list':complete,'target_count':denominator,'coverage_percent':100*len(complete)/denominator if denominator else None,
            'coverage_denominator':'explicit approved calendar range; unknown if calendar prefix is absent','statuses':{s:sum(j['status']==s for j in jobs) for s in ('PENDING','DOWNLOADING','VALIDATED','PARTIAL','FAILED','NOT_AVAILABLE','NOT_APPLICABLE','UNKNOWN')},
            'row_counts_may_overlap':True,'counts_by_generation':{g:sum(r['DatasetGeneration']==g for r in rows) for g in ('legacy_v1','hist_v2')},
            'daily_download_capacity':None,'ETA':None,'TX_history_enabled':False,'MTX_history_enabled':(cfg or {}).get('historical_mtx_enabled') is True}

def main():
    p=argparse.ArgumentParser();p.add_argument('operation',choices=('start','stop','status','history-status','history-pause','history-resume','history-plan','coverage','history-minutes','history-observations','validate','storage-status','history-review','calendar-review','policy-status','policy-revoke'))
    p.add_argument('--config',required=True,type=Path);p.add_argument('--authorization',type=Path);p.add_argument('--json',action='store_true');p.add_argument('--manifest',type=Path)
    p.add_argument('--decision-output',type=Path)
    p.add_argument('--night-close',action='store_true',help='history-minutes only. Verified post-session actual month, non-additive.')
    p.add_argument('--trade-reference',action='store_true',help='history-observations only. Non-additive retrospective trade reference for reviewed clock reversals.')
    p.add_argument('--processed-eight',action='store_true',help='Bound post-session observations, distinct from raw source and Kbars')
    p.add_argument('--reason')
    p.add_argument('--trading-date',help='Reviewed TMFR1 official trading date (history-status or history-minutes)')
    p.add_argument('--session',choices=('day','night'))
    p.add_argument('--offset',type=int,default=0)
    p.add_argument('--limit',type=int,default=100)
    args=p.parse_args();recorded=load(args.config)
    cfg=recorded
    if args.operation=='status' and Path(recorded['metadata_root']).is_relative_to(ORIGIN):
        # Status reads current storage, preserving the original config digest.
        template=load(RELEASE/'operations/LONG_TERM_CONFIG.TEMPLATE.json')
        expected=Path(template['metadata_root'])/'starts'/recorded['run_id']/'CONFIG.APPROVED.json'
        if args.config.resolve()!=expected:raise ValueError('unbound_status_config')
        cfg=dict(template,run_id=recorded['run_id'])
    validate_config(cfg);meta=Path(cfg['metadata_root']);db=meta/'jobs.sqlite3'
    if args.processed_eight:
        if args.operation!='history-observations' or args.trade_reference or not args.trading_date or not args.session:
            raise ValueError('processed_eight_requires_date_session_observations')
        from .processed_eight import page
        state=read_state(db,include_review_index=True,include_acquisition=True)
        rows=coverage(state['jobs'],review_index=state['review_index'],acquisition=state)['rows']
        scope=next((r.get('ProcessedRelease') for r in rows if r['OfficialTradingDate']==args.trading_date),None)
        if not scope:raise ValueError('processed_eight_not_qualified')
        print(json.dumps(page(cfg,scope,args.session,args.offset,args.limit),ensure_ascii=False));return
    if args.trade_reference and args.operation!='history-observations':raise ValueError('trade_reference_requires_observations')
    if args.night_close:
        if args.operation!='history-minutes' or not args.trading_date or args.session!='night':
            raise ValueError('night_close_requires_night_minutes')
        from .night16 import read_minutes
        from .dashboard_projection import gap_projection
        projected=gap_projection(meta/'capture_coverage.json')
        matches=[r for r in (projected or {}).get('rows',[]) if r.get('post_session') and r['scope']['day']==args.trading_date]
        if len(matches)!=1:raise ValueError('night_not_qualified')
        print(json.dumps(read_minutes(cfg,effective_calendar(cfg),args.trading_date,
                         matches[0]['post_session']['request_id']),ensure_ascii=False));return
    if args.operation in ('history-minutes','history-observations'):
        from .reference_minutes import projection,read_night,repair_projection,read_repair
        if not args.trading_date or not args.session:raise ValueError('requires_trading_date_and_session')
        from .dashboard_projection import connection
        from contextlib import closing
        from .reference_minutes import scope_index
        from .review_index import read_index
        query=scope_index()['routes'].get(args.trading_date,{}).get(args.session,args.trading_date)
        cal=effective_calendar(cfg)
        with closing(connection(db)) as reader:
            reader.execute('BEGIN')
            job=reader.execute("SELECT day,status,manifest FROM jobs WHERE product='TMF' AND day=?",(query,)).fetchone()
            reviews=read_index(reader) if query!=args.trading_date else None
        item=job and job['manifest'] and repair_projection(cfg,cal,query,job['status'],digest(json.loads(job['manifest'])),reviews)
        if item and item['day']!=args.trading_date:raise ValueError('use_corrected_official_day')
        obs=args.operation=='history-observations'
        part=item and item['sessions'].get(args.session)
        if args.trade_reference and not (part and part.get('order_reference')):raise ValueError('order_scope_not_qualified')
        if part and (not obs or part['observation']):
            print(json.dumps(read_repair(cfg,item,args.session,obs,args.offset,args.limit,trade_reference=args.trade_reference),ensure_ascii=False));return
        if obs or args.session!='night' or not job or job['status']!='PARTIAL':raise ValueError('scope_not_qualified')
        scope=job and projection(cfg,cal,job['day'],job['status'],digest(json.loads(job['manifest'])))
        if not scope:raise ValueError('night_not_qualified')
        print(json.dumps(read_night(scope),ensure_ascii=False));return
    if args.trading_date is not None or args.session is not None:
        if args.operation!='history-status' or not args.trading_date or not args.session or not 1<=args.limit<=1000 or args.offset<0:
            raise ValueError('history-status_requires_day_session_offset_ge_0_limit_1_to_1000')
        from .review_index import read_scope
        state=read_state(db,include_review_index=True)
        scope,table=read_scope(state,cfg,args.trading_date,args.session)
        page=table.slice(args.offset,args.limit).to_pylist()
        for row in page:
            row['ts']=str(row['ts'])  # nanoseconds exceed the safe JSON integer range in browsers
        print(json.dumps(dict(scope={**scope,'first_ns':str(scope['first_ns']),'last_ns':str(scope['last_ns'])},
            offset=args.offset,rows=page,review_counts=state['review_counts'],review=state['review_index'][scope['request_id']]['diagnostic']),ensure_ascii=False))
        return
    if args.operation=='calendar-review':
        if not args.manifest:raise ValueError('explicit_review_decision_required')
        from .calendar_review import queue
        print(json.dumps(queue(cfg,args.manifest),ensure_ascii=False));return
    if args.operation in ('policy-status','policy-revoke'):
        from .operation_policy import public_status,revoke
        from .service import source_files
        if args.operation=='policy-revoke':value=revoke(cfg,args.reason)
        else:value=public_status(cfg,{'source_sha256':digest(source_files())})
        print(json.dumps(value,ensure_ascii=False,indent=2));return
    if args.operation=='history-review':
        if not args.manifest or not args.decision_output:raise ValueError('explicit_manifest_and_new_review_output_required')
        from .boundary import inspect_existing
        from .common import file_sha
        from .service import Singleton,source_files
        from .state import State
        fixed_lock=Path(__file__).resolve().parents[4]/'.cache/independent-market-collector.lock'
        if not db.is_file():raise ValueError('review_existing_metadata_required_no_create')
        # Same cross-checkout lock as the actual Collector. No SDK construction/import/login.
        with Singleton(fixed_lock):
            if any(p.exists() for p in [args.decision_output,args.decision_output.with_name(args.decision_output.stem+'.assessment.json'),args.decision_output.with_name(args.decision_output.stem+'.application.json')]):raise ValueError('review_output_already_exists')
            if args.decision_output.resolve().is_relative_to(Path(cfg['historical_storage_root']).resolve()):raise ValueError('review_cannot_write_original_history_source')
            for key,reserve in [('metadata_root',cfg['minimum_free_bytes']),('historical_storage_root',cfg['historical_minimum_free_bytes'])]:
                if shutil.disk_usage(Path(cfg[key])).free<reserve:raise ValueError('review_disk_safety_block')
            state=State(db)
            try:
                if state.session_blockers():raise ValueError('offline_review_requires_closed_collector_leases_or_audited_invalidation')
                m,classification,assessment=inspect_existing(args.manifest,cfg)
                atomic(args.decision_output.with_name(args.decision_output.stem+'.assessment.json'),assessment)
                if classification.get('EligibleNonblockingBoundaryOnly') is not True:raise ValueError('boundary_review_not_eligible:'+classification['Reason'])
                original=state.history_review_original()
                result=state.apply_boundary_review(m,classification,digest(source_files()),assessment['ManifestSHA256'])
                atomic(args.decision_output,result)
                receipt={'DecisionId':result['DecisionId'],'RequestId':m['request_id'],'MetadataApplied':True,
                         'OriginalHoldPreserved':state.history_review_original()==original,'EffectiveDataReviewBlocking':state.history_review() is not None,
                         'NewLoginOrDownloadAuthorized':False,'RuntimeSafetyMustBeRechecked':True}
                atomic(args.decision_output.with_name(args.decision_output.stem+'.application.json'),receipt)
                print(json.dumps(receipt,ensure_ascii=False));return
            finally:state.close()
    if args.operation=='start':
        if not args.authorization:raise RuntimeError('separate_live_authorization_required')
        from .service import run
        run(cfg,args.authorization);return
    if args.operation in ('stop','history-pause','history-resume'):
        from .control import request_control
        print(json.dumps(request_control(cfg,args.operation)));return
    if args.operation=='validate':
        if not args.manifest:raise RuntimeError('explicit_historical_manifest_required_no_Capture_DB_scan')
        from .history import verify_files
        m=load(args.manifest);folder=args.manifest.resolve().parent
        if not folder.is_relative_to(Path(cfg['historical_storage_root']).resolve()):raise RuntimeError('only_owned_history_files_not_existing_Capture_sources')
        if sum(f['bytes'] for f in m['files'].values())>268435456:raise RuntimeError('bounded_validation_limit')
        verify_files(folder,m);value={'files_SHA_verified':True,'source_completeness':m['CompletenessStatus'],'contractVerified':m['ContractVerified']}
    elif args.operation=='status':
        value=load(meta/'health.json') if (meta/'health.json').exists() else {'state':'UNKNOWN','reason':'independent_candidate_not_started','observed_at':None}
        if value.get('observed_at'):
            from .common import aware
            age=time.time()-aware(value['observed_at']).timestamp();value={**value,'health_age_seconds':age,'stale':not 0<=age<=max(5,cfg['health_update_interval']*3)}
            if value['stale']:value.update(recorded_state=value.get('state'),state='UNKNOWN',current_state='UNKNOWN_STALE_HEALTH')
        if (meta/'owner.json').exists() and value.get('run_id')!=cfg['run_id']:
            owner=load(meta/'owner.json')
            if owner.get('run_id')==cfg['run_id'] and owner.get('config_sha256')==digest(recorded):
                value={**owner,'state':'UNKNOWN','owner':owner,'stale':True}
        if (meta/'stop-blocked.json').exists():value={**value,'stop_blocked':load(meta/'stop-blocked.json')}
        if (meta/'closed.json').exists():
            closed=load(meta/'closed.json')
            if closed.get('run_id')==cfg['run_id'] and closed.get('boot_id')==value.get('boot_id'):
                value={**value,'state':'STOPPED_CLEAN','close_receipt':closed,
                       'stop_reason':closed.get('stop_reason'),
                       'reliability_state':{'operator_stop':'OPERATOR_STOPPED','scheduled_shutdown':'SCHEDULED_STOPPED'}.get(closed.get('stop_reason'),'SAFETY_STOPPED')}
                if 'stop_blocked' in value:
                    value['previous_stop_blocked']=value.pop('stop_blocked')
        try:
            recovery=meta/'collector_recovery'/'watchdog_status.json'
            if recovery.is_file():value['recovery_watchdog']=load(recovery,8192)
        except (OSError,ValueError):
            value['recovery_watchdog']={'state':'UNKNOWN'}
    elif args.operation=='storage-status':
        value={'at':stamp(),'paths':{}}
        for key in ('live_storage_root','historical_storage_root','metadata_root','archive_root'):
            folder=Path(cfg[key]);existing=folder
            while not existing.exists():existing=existing.parent
            d=shutil.disk_usage(existing);value['paths'][key]={'root_exists':folder.exists(),'volume_free_bytes':d.free,'volume_total_bytes':d.total}
        value.update(daily_growth=None,days_until_capacity=None,reason='no_qualified_growth_sample_yet; no raw data scanned')
    else:
        show_acquisition=args.operation in ('coverage','history-status','history-plan')
        state=read_state(db,include_review_index=True,include_acquisition=show_acquisition);cal=effective_calendar(cfg);inventory_basis=None
        if not state['initialized'] and cfg.get('existing_inventory_path') and Path(cfg['existing_inventory_path']).exists():
            inventory=load(cfg['existing_inventory_path'])
            from .common import file_sha
            if inventory.get('CalendarSHA256')!=file_sha(cfg['official_calendar_path']):raise ValueError('legacy_calendar_binding_changed')
            state['jobs']=inventory_jobs(inventory)
            inventory_basis={'source':'qualified_session_level_legacy_index_not_running_collector','source_coverage_sha256':inventory.get('SourceCoverageSHA256'),'hist_v2_promoted':False}
        elif state.get('legacy_observations'):
            state['jobs']+=inventory_jobs({'SchemaVersion':'legacy_inventory_v1','observations':state['legacy_observations']})
        proposed=plan(cal,state['jobs'],cfg,datetime.now(timezone.utc))
        if state.get('history_review'):proposed.update(reason='operator_review_required',jobs=[])
        summary=coverage(state['jobs'],proposed,state.get('review_index'),cfg,cal,state if show_acquisition else None)
        value=dict(proposed,repair=summary['repair']) if args.operation=='history-plan' else summary
        if args.operation=='history-plan':
            value['post_session_nights']=summary['session_quality']['post_session_nights']
            value['night_backlog']={day:r['night'] for day,r in summary['session_quality']['dates'].items()
                                    if r.get('night',{}).get('repair')}
        value['initialized']=state['initialized']
        value['inventory_basis']=inventory_basis
        value['history_review']=state.get('history_review')
        value['history_review_original']=state.get('history_review_original')
        value['history_review_decision']=state.get('history_review_decision')
        value['review_counts']=state.get('review_counts')
        value['history_item_reviews']=state.get('history_item_reviews',[])
        if value['review_counts'] and 'session_quality' in summary:
            from .night16 import review_projection
            from .joined_night import overlay
            overlay(value['history_item_reviews'],value['review_counts'],summary['joined_nights'])
            value['history_item_reviews'],value['review_counts']=review_projection(
                summary['session_quality']['post_session_nights'],value['history_item_reviews'],value['review_counts'])
    print(json.dumps(value,ensure_ascii=False,indent=2))

if __name__=='__main__':
    try:main()
    except Exception as error:print(json.dumps({'blocked':True,'reason':str(error) if isinstance(error,(ValueError,RuntimeError)) else type(error).__name__},ensure_ascii=False));raise SystemExit(1)
