"""Loopback-only embedded observability. Bounded HTTP/SSE, no SDK access."""
from pathlib import Path
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from collections import deque,OrderedDict
from queue import Queue,Empty,Full
from urllib.parse import urlsplit,parse_qs
import sys,sqlite3,threading,time,socket,json,secrets,hmac,re,hashlib
from . import VERSION
from .common import canonical,stamp,aware,digest
from .dashboard_projection import clean,read_metadata,historical,logs,schedule_projection
from .control import request_control

def options(cfg):
    if type(cfg.get('dashboard_enabled',True)) is not bool:raise ValueError('dashboard_boolean_required')
    if cfg.get('dashboard_host','127.0.0.1')!='127.0.0.1':raise ValueError('dashboard_loopback_only')
    port=cfg.get('dashboard_port',5190)
    if type(port) is not int or not 1024<=port<=65535:raise ValueError('dashboard_port_range')
    return port

class Dashboard:
    def __init__(self,cfg,permit,calendar,boot):
        self.cfg=cfg;self.permit=permit;self.calendar=calendar;self.boot=boot;self.run=cfg['run_id'];self.port=options(cfg)
        self.metadata_cache={}
        from .dashboard_projection import DateReader
        self.detail=DateReader(Path(cfg['metadata_root'])/'jobs.sqlite3')
        self.response_aborts={'count':0}
        self.origin='http://127.0.0.1:'+str(self.port);self.control_token=secrets.token_urlsafe(32)
        self.queue=Queue(1);self.stop_event=threading.Event();self.lock=threading.RLock();self.control_lock=threading.Lock()
        self.diagnostics=deque(maxlen=32);self.series=deque(maxlen=300);self.requests=OrderedDict();self.sequence=0
        self.health={};self.history=None;self.metadata_at=None;self.metadata_attempted_at=None;self.metadata_error=None;self.sensitive=();self.server=None;self.thread=None;self.projector=None
        self.snapshot_bytes=b'{}';self.snapshot={};self.metadata_version=None;self.metadata_connection=None;self.assets={};self.state='DISABLED';self.started_at=stamp();self.previous_channels={};self.previous_channels_at=None
    def diagnose(self,stage,error):
        record={'at':stamp(),'kind':'dashboard_failure','stage':stage,'exception_type':type(error).__name__,'message':'Dashboard unavailable; Collector continues','run_id':self.run,'boot_id':self.boot}
        if stage in ('metadata','http_read') and isinstance(error,sqlite3.Error):
            # Only function names and line numbers. Never log SQL, paths or frame locals.
            from traceback import walk_tb
            from .diagnostics import redact
            record.update(exception_message=redact(str(error),self.sensitive)[:256],
                          sqlite_errorcode=getattr(error,'sqlite_errorcode',None),
                          sqlite_errorname=getattr(error,'sqlite_errorname',None),
                          operation=[f'{f.f_code.co_name}@{line}' for f,line in walk_tb(error.__traceback__)])
        if hasattr(error,'metadata_read'):record['metadata_read']=error.metadata_read
        with self.lock:self.diagnostics.append(record)
    def take_diagnostics(self):
        with self.lock:out=list(self.diagnostics);self.diagnostics.clear();return out
    def start(self):
        if not self.cfg.get('dashboard_enabled',True):return self
        try:
            root=Path(__file__).resolve().parents[2]/'dashboard/dist'
            if not (root/'index.html').is_file():raise ValueError('dashboard_production_build_missing')
            total=0
            for f in root.rglob('*'):
                if f.is_symlink():raise ValueError('dashboard_static_symlink_forbidden')
                if not f.is_file():continue
                if f.stat().st_size>4194304:raise ValueError('dashboard_asset_bound')
                total+=f.stat().st_size
                if total>8388608:raise ValueError('dashboard_static_total_bound')
                self.assets['/'+f.relative_to(root).as_posix()]=f.read_bytes()
            self.server=BoundedServer(('127.0.0.1',self.port),Handler,self)
            self.state='LISTENING'
            self.projector=threading.Thread(target=self.project,name='collector-dashboard-projection',daemon=True);self.projector.start()
            self.thread=threading.Thread(target=self.serve,name='collector-dashboard-http',daemon=True);self.thread.start()
        except BaseException as e:self.state='UNAVAILABLE';self.diagnose('http_start_or_port_conflict',e)
        return self
    def serve(self):
        try:
            self.server.timeout=.2
            while not self.stop_event.is_set():self.server.handle_request()
        except BaseException as e:
            if not self.stop_event.is_set():self.state='UNAVAILABLE';self.diagnose('http_server',e)
    def offer(self,health,sensitive=()):
        if self.state!='LISTENING':return
        self.sensitive=tuple(sensitive)
        try:self.queue.put_nowait(health)
        except Full:
            try:self.queue.get_nowait()
            except Empty:pass
            try:self.queue.put_nowait(health)
            except Full:pass # only latest status projection; Capture events never enter this queue
    def project(self):
        while not self.stop_event.is_set():
            previous_attempt=self.metadata_at
            try:
                try:health=self.queue.get(timeout=.25)
                except Empty:continue
                self.update(health)
                if previous_attempt!=self.metadata_at and self.history is not None and self.detail.db is None:
                    try:self.detail.read(prime=True)
                    except Exception as e:self.diagnose('http_read',e)
            except BaseException as e:
                if self.metadata_at!=previous_attempt:self.metadata_error='metadata_publication_failed'
                self.diagnose('projection',e)
        self.detail.close()
        if self.metadata_connection:
            try:self.metadata_connection.close()
            except Exception:pass
    def update(self,health):
        now=datetime.now(timezone.utc)
        hist=self.history
        refreshed=False
        if self.metadata_at is None or time.monotonic()-self.metadata_at>10:
            self.metadata_at=time.monotonic()
            self.metadata_attempted_at=now.isoformat()
            try:
                # data_version is observed on one persistent read-only connection, never per browser.
                from .dashboard_projection import connection
                path=Path(self.cfg['metadata_root'])/'jobs.sqlite3'
                if self.metadata_connection is None and path.is_file():self.metadata_connection=connection(path)
                pending_cache=self.metadata_cache.copy()
                if self.metadata_connection:
                    # Refresh the progress-handler deadline for each bounded operation.
                    began=time.perf_counter();self.metadata_connection.set_progress_handler(lambda:int(time.perf_counter()-began>.05),200)
                    from .dashboard_revision import version as history_version
                    try:version=history_version(self.metadata_connection,pending_cache)
                    finally:self.metadata_connection.set_progress_handler(None,0)
                else:version=None
                # A finished trading day can change the denominator without a DB write.
                from .dashboard_projection import completed_dates
                closes=pending_cache.get('calendar_closes')
                if closes is None or pending_cache.get('calendar_pin')!=self.calendar.sha256:
                    closes=completed_dates(self.cfg,self.calendar)
                    pending_cache.update(calendar_closes=closes,calendar_pin=self.calendar.sha256)
                period=sum(end<=now for end in closes.values())
                if hist is None or self.metadata_error or version!=self.metadata_version or pending_cache.get('period')!=period:
                    pending_cache['period']=period
                    data=read_metadata(path,pending_cache,self.metadata_connection)
                    if not data['initialized']:raise FileNotFoundError('metadata_unavailable')
                    current=historical(self.cfg,self.calendar,data,now)
                    pending_cache['native_records']=data['native_records']
                    pending_cache['review_inputs']=(current['item_reviews'],current['summary']['review_counts'],current['requests'])
                    pending_cache['plan_inputs']=(data['jobs'],data['legacy'])
                else:
                    from .dashboard_projection import timed_plan
                    current=dict(hist,**timed_plan(self.cfg,self.calendar,*self.metadata_cache['plan_inputs'],now))
                from .dashboard_projection import gap_projection
                from .session_quality import project
                gaps=gap_projection(path.with_name('capture_coverage.json'))
                quality=project(pending_cache['plan_inputs'][0],self.calendar,gaps,pending_cache['native_records'])
                from .night16 import review_projection
                original,counts,requests=pending_cache['review_inputs']
                items,counts=review_projection(quality['post_session_nights'],original,counts)
                views={i['request_id']:i['current'] for i in items if i['current'].get('post_session')}
                requests=[dict(r,current=views[r['id']],review_status=views[r['id']]['label'])
                          if r['id'] in views else r for r in requests]
                rows=dict(current['rows'])
                for day,record in quality['dates'].items():
                    if day in rows:rows[day]=dict(rows[day],session_quality=record)
                for day,row in rows.items():
                    if 'post_session_nights' in row:
                        rows[day]={k:v for k,v in row.items() if k!='post_session_nights'}
                for verified in quality['post_session_nights'].values():
                    day=verified['scope']['day']
                    if day in rows:
                        rows[day]=dict(rows[day],post_session_nights=[*rows[day].get('post_session_nights',[]),verified])
                hist=dict(current,rows=rows,capture_gaps=gaps,item_reviews=items,requests=requests,
                          summary=dict(current['summary'],review_counts=counts,
                          session_quality=quality['counts'],quality_scope=quality['scope']))
                refreshed=True
            except Exception as e:self.metadata_error=type(e).__name__+': bounded metadata unavailable';self.diagnose('metadata',e)
        self.health=health
        stats=health.get('capture') or {};channels=health.get('received_channels') or {};resource=health.get('resource_supervision') or {}
        metric=stats.get('IngressMetrics') or stats
        received=metric.get('Received',stats.get('ReceivedCallbacks'));accepted=metric.get('Accepted',stats.get('AcceptedEvents'));persisted=metric.get('CommittedEvents',stats.get('PersistedEvents'))
        t=time.monotonic();previous=self.series[-1] if self.series else None
        rate=(received-previous['received'])/(t-previous['mono']) if type(received) is int and previous and type(previous['received']) is int and received>=previous['received'] and t>previous['mono'] else None
        self.series.append({'at':health.get('observed_at'),'mono':t,'received':received,'rate':rate,'queue':stats.get('QueueDepth'),'difference':accepted-persisted if type(accepted) is int and type(persisted) is int else None,'total_bytes':(resource.get('latest') or {}).get('total_bytes')})
        contracts=health.get('actual_contracts') or {};live=[];requested=health.get('requested_subscriptions') or []
        for product in ('TMF','TX','MTX'):
            for kind in self.cfg['live_channels']:
                contract=next(((code,info) for code,info in contracts.items() if info.get('Product')==product and [code,kind] in requested),None)
                code=contract[0] if contract else None;info=channels.get(str(code)+'/'+kind,{})
                old=self.previous_channels.get(str(code)+'/'+kind,{});elapsed=t-self.previous_channels_at if self.previous_channels_at is not None else None
                channel_rate=(info['events_this_run']-old['events_this_run'])/elapsed if elapsed and type(info.get('events_this_run')) is int and type(old.get('events_this_run')) is int and info['events_this_run']>=old['events_this_run'] else None
                live.append({'product':product,'kind':kind,'actual_code':code,'month':contract[1].get('ContractMonth') if contract else None,
                    'subscription_call_returned':bool([code,kind] in requested) if code else None,'broker_confirmed':None,'persisted':None,
                    **info,'rate':channel_rate})
        self.previous_channels=channels;self.previous_channels_at=t
        usage=health.get('usage');age=time.time()-health.get('usage_at',0) if health.get('usage_at') else None
        error=None if refreshed else self.metadata_error
        freshness={'metadata_error':error,'metadata_stale':error is not None,
                   'metadata_attempted_at':self.metadata_attempted_at}
        public_hist=None
        if hist:
            public_hist={k:v for k,v in hist.items() if k not in ('rows','requests')}
            public_hist.update(cached=True,**freshness)
        scheduler=schedule_projection(health,now) if self.cfg.get('historical_window_mode')=='calendar_off_market' else None
        if scheduler and public_hist is not None:public_hist['scheduler']=scheduler
        snapshot={'version':VERSION,'source_sha256':self.permit.get('source_sha256'),'run_id':self.run,'boot_id':self.boot,'pid':health.get('pid'),
                  'started_at':self.started_at,'valid_until':self.permit.get('valid_until'),'observed_at':health.get('observed_at'),'state':health.get('state','UNKNOWN'),
                  'health':{k:health.get(k) for k in ('session_state','current_official_session','calendar_covered','capture','capture_coverage','history_paused','history_reason','history_pending','history_processing','history_started_at','stop_reason','resources','DatabaseId','recent_owner_events','observation_errors','first_observation_errors','background_work_paused','recovery_watchdog')},
                  'live':live,'counters':{'received':received,'accepted':accepted,'persisted':persisted},'usage':usage,'usage_at':health.get('usage_at'),'usage_age_seconds':age,'usage_stale':age is None or not 0<=age<=90 or health.get('usage_monitor',{}).get('stale',False),'usage_monitor':health.get('usage_monitor'),
                  'storage':resource,'history':public_hist,'historical_scheduler':scheduler,'series':[{k:v for k,v in q.items() if k!='mono'} for q in self.series],
                  'operation_policy':health.get('operation_policy'),'session_recovery':health.get('session_recovery'),'history_accounting':health.get('history_accounting'),
                  'calendar_manager':health.get('calendar_manager'),'archive_status':health.get('archive_status'),
                  'policies':{k:self.cfg.get(k) for k in ('historical_daily_request_budget','historical_request_reservation_bytes','historical_daily_bytes_budget','historical_minimum_remaining_bytes','live_rotate_after_bytes','live_max_database_bytes','archive_enabled')},
                  'synthetic':health.get('synthetic',False),'dashboard':{'state':self.state,'origin':self.origin,'SDK_calls':0,'response_aborts':self.response_aborts},**freshness}
        if hist:
            try:
                cycle=self.calendar.cycle(now);reqs=[r for r in hist['requests'] if r['cycle']==cycle]
                snapshot['quota']={'cycle':cycle,'own_requests':len(reqs) if len(hist['requests'])<512 else None,'reserved_bytes':sum(r['reserved_bytes'] for r in reqs) if len(hist['requests'])<512 else None,'next_reset_at':next((d+'T08:00:00+08:00' for d in self.calendar.dates if aware(d+'T08:00:00+08:00')>now),None),'reset_qualification':'calendar scheduling boundary; supplier actual reset NOT_VERIFIED'}
            except ValueError:snapshot['quota']={'cycle':None,'reason':'calendar_outside_coverage'}
        payload=clean(snapshot,self.sensitive)
        with self.lock:
            payload['sequence']=self.sequence+1
            raw=canonical(payload)
            if len(raw)>1048576:raise ValueError('dashboard_snapshot_bound')
            # Commit the data_version only with the history and SSE bytes it describes.
            if refreshed:
                self.metadata_cache=pending_cache
                self.metadata_version=version
                self.metadata_error=None
            self.sequence=payload['sequence']
            self.history=hist;self.snapshot=payload;self.snapshot_bytes=raw
    def info(self):return {'state':self.state,'origin':self.origin,'connections_limit':16,'SSE_limit':8,'snapshot_limit_bytes':1048576}
    def close(self):
        self.stop_event.set()
        if self.server:
            try:self.server.server_close()
            except Exception as e:self.diagnose('http_close',e)
        for thread in (self.thread,self.projector):
            if thread:thread.join(.25)
        self.state='CLOSED'

class BoundedServer(ThreadingHTTPServer):
    daemon_threads=True;block_on_close=False;request_queue_size=8;allow_reuse_address=False
    def __init__(self,address,handler,app):
        self.app=app;self.slots=threading.BoundedSemaphore(16);self.streams=threading.BoundedSemaphore(8)
        super().__init__(address,handler)
    def process_request(self,request,client_address):
        if not self.slots.acquire(False):self.shutdown_request(request);return
        try:super().process_request(request,client_address)
        except BaseException:self.slots.release();raise
    def process_request_thread(self,*args):
        try:super().process_request_thread(*args)
        finally:self.slots.release()
    def handle_error(self,*args):self.app.diagnose('http_handler',sys.exception())

class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1';server_version='Collector';sys_version=''
    def setup(self):super().setup();self.connection.settimeout(2)
    def log_message(self,*args):pass # no raw paths, bodies, authorization or SDK payloads in access logs
    @property
    def app(self):return self.server.app
    def headers_ok(self,mutation=False):
        # Opening the public static document from a link/extension is normal navigation.
        # No API data or control token is included in HTML; API/SSE keep strict same-origin rules.
        public_navigation=(not mutation and self.path=='/' and self.headers.get('Sec-Fetch-Mode')=='navigate' and self.headers.get('Sec-Fetch-Dest')=='document')
        return (self.headers.get('Host')=='127.0.0.1:'+str(self.app.port)
            and self.headers.get('Origin') in ((self.app.origin,) if mutation else (None,self.app.origin))
            and (public_navigation or self.headers.get('Sec-Fetch-Site') not in ('cross-site','same-site')))
    def respond(self,value,status=200,content_type='application/json; charset=utf-8',head=False):
        raw=value if isinstance(value,bytes) else canonical(clean(value,self.app.sensitive))
        if len(raw)>1048576 and content_type.startswith('application/json'):raw=b'{"error":"response_bound"}';status=503
        self.send_response(status);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(raw)))
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header('Referrer-Policy','no-referrer');self.send_header('Connection','close')
        self.close_connection=True
        # Socket errors after starting a response must never trigger a second HTTP response.
        phase='headers'
        try:
            self.end_headers()
            if not head:
                phase='body'
                self.wfile.write(raw)
        except (ConnectionAbortedError,ConnectionResetError,BrokenPipeError,TimeoutError) as error:
            with self.app.lock:
                self.app.response_aborts=dict(count=self.app.response_aborts['count']+1,at=stamp(),
                    response_phase=phase,intended_status=status,exception_type=type(error).__name__,
                    winerror=getattr(error,'winerror',None),route='coverage' if self.path.partition('?')[0]=='/api/history/coverage' else 'other')
        except OSError as error:
            self.app.diagnose('http_write',error)
    def do_HEAD(self):self.route(True)
    def do_GET(self):self.route(False)
    def route(self,head):
        try:
            if not self.headers_ok():return self.respond({'error':'host_or_origin_rejected'},403,head=head)
            if len(self.path)>2048:return self.respond({'error':'path_bound'},414,head=head)
            u=urlsplit(self.path);path=u.path;query=parse_qs(u.query)
            if path=='/api/bootstrap':return self.respond({'run_id':self.app.run,'boot_id':self.app.boot,'controlToken':self.app.control_token,'origin':self.app.origin},head=head)
            if path=='/api/events' and not head:return self.stream()
            with self.app.lock:snap=self.app.snapshot;history=self.app.history
            if path=='/api/status':return self.respond(snap,head=head)
            if path=='/api/live':return self.respond({'observed_at':snap.get('observed_at'),'rows':snap.get('live',[])},head=head)
            if path in ('/api/storage','/api/usage','/api/calendar'):return self.respond({'observed_at':snap.get('observed_at'),'snapshot':snap.get('calendar_manager' if path.endswith('calendar') else path[5:]),'archive_status':snap.get('archive_status') if path.endswith('storage') else None,'quota':snap.get('quota') if path.endswith('usage') else None},head=head)
            if path.startswith('/api/history/'):
                if history is None:
                    return self.respond({'error':'metadata_unavailable','observed_at':None,'metadata_stale':True,
                                         'metadata_attempted_at':snap.get('metadata_attempted_at'),'metadata_error':snap.get('metadata_error')},503,head=head)
                freshness={k:snap['history'][k] for k in ('observed_at','metadata_error','metadata_stale','metadata_attempted_at')}
            if path in ('/api/history/status','/api/history/plan'):return self.respond(snap['history'],head=head)
            if re.fullmatch(r'/api/history/(minutes|observations)/\d{4}-\d{2}-\d{2}',path):
                if freshness['metadata_stale']:return self.respond(freshness,503,head=head)
                from .reference_minutes import read_night,read_repair
                row=history['rows'].get(path.rsplit('/',1)[1],{})
                obs=path.startswith('/api/history/observations/')
                session=query.get('session',['night'])[0]
                if query.get('view')==['night-close']:
                    day=path.rsplit('/',1)[1]
                    matches=[x for x in history['capture_gaps']['rows'] if x.get('post_session') and x['scope']['day']==day] if history.get('capture_gaps') else []
                    if obs or session!='night' or len(matches)!=1:
                        return self.respond({'error':'night_not_qualified'},404,head=head)
                    from .night16 import read_minutes
                    return self.respond({**freshness,**read_minutes(self.app.cfg,self.app.calendar,day,
                        matches[0]['post_session']['request_id'])},head=head)
                if query.get('view',[''])[0]=='processed-eight':
                    from .processed_eight import page as read_processed
                    scope=row.get('processed_release')
                    if not obs or not scope or session not in scope['sessions']:
                        return self.respond({'error':'processed_eight_not_qualified'},404,head=head)
                    result=read_processed(self.app.cfg,scope,session,int(query.get('offset',['0'])[0]),int(query.get('limit',['100'])[0]))
                    return self.respond({**freshness,**result},head=head)
                item=row.get('repair')
                part=item and item['sessions'].get(session)
                reference=query.get('view',[''])[0]=='trade-reference'
                if reference and not (obs and part and part.get('order_reference')):
                    return self.respond({'error':'order_scope_not_qualified'},404,head=head)
                if part and (not obs or part['observation']):
                    page=read_repair(self.app.cfg,item,session,obs,int(query.get('offset',['0'])[0]),int(query.get('limit',['100'])[0]),trade_reference=reference)
                    return self.respond({**freshness,**page},head=head)
                if obs or session!='night':return self.respond({'error':'scope_not_qualified'},404,head=head)
                scope=row.get('local_evidence')
                if not scope or scope['minute']!='LOCAL_R1_1M_ONLY':
                    return self.respond({'error':'night_not_qualified'},404,head=head)
                return self.respond({**freshness,**read_night(scope)},head=head)
            if path=='/api/history/coverage':
                year=int(query.get('year',[str(datetime.now().year)])[0])
                if not 1970<=year<=2100:raise ValueError('year_range')
                return self.respond({**freshness,'rows':[{k:v for k,v in r.items() if k!='sources'} for d,r in history['rows'].items() if d.startswith(str(year))],'official_holidays':history['official_holidays'],'calendar_version':history['calendar_version']},head=head)
            if re.fullmatch(r'/api/history/dates/\d{4}-\d{2}-\d{2}',path):
                day=path.rsplit('/',1)[1];datetime.fromisoformat(day)
                detail=self.app.detail.read(history['rows'].get(day))
                return self.respond({**freshness,'row':detail},head=head)
            if path=='/api/history/requests':
                offset=int(query.get('offset',['0'])[0]);limit=int(query.get('limit',['30'])[0])
                if not 0<=offset<=512 or not 1<=limit<=50:raise ValueError('page_bound')
                return self.respond({**freshness,'rows':history['requests'][offset:offset+limit],'limit':512,'usage_delta_attribution':'shared_person_not_exact_request_cost'},head=head)
            if path=='/api/logs':
                before=int(query.get('before',['9223372036854775807'])[0]);limit=int(query.get('limit',['30'])[0])
                if not 1<=before<=9223372036854775807 or not 1<=limit<=50:raise ValueError('page_bound')
                result=logs(Path(self.app.cfg['metadata_root'])/'jobs.sqlite3',before,limit,query.get('kind',[''])[0],query.get('severity',[''])[0],query.get('day',[''])[0])
                result['owner_events']=snap.get('health',{}).get('recent_owner_events') or []
                return self.respond(result,head=head)
            asset='/index.html' if path=='/' else path
            if asset not in self.app.assets:return self.respond({'error':'not_found'},404,head=head)
            kind='text/html; charset=utf-8' if asset.endswith('.html') else 'text/css' if asset.endswith('.css') else 'text/javascript' if asset.endswith('.js') else 'image/svg+xml' if asset.endswith('.svg') else 'application/octet-stream'
            return self.respond(self.app.assets[asset],content_type=kind,head=head)
        except (ValueError,OverflowError):self.respond({'error':'invalid_query'},400,head=head)
        except (BrokenPipeError,ConnectionResetError,TimeoutError):pass
        except Exception as e:self.app.diagnose('http_read',e);self.respond({'error':'bounded_read_unavailable'},503,head=head)
    def stream(self):
        if not self.server.streams.acquire(False):return self.respond({'error':'SSE_connection_limit'},503)
        try:
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Cache-Control','no-cache, no-transform');self.send_header('X-Accel-Buffering','no');self.send_header('Cross-Origin-Resource-Policy','same-origin');self.send_header('Connection','close');self.end_headers();self.close_connection=True
            while not self.app.stop_event.is_set():
                with self.app.lock:raw=self.app.snapshot_bytes;seq=self.app.sequence
                self.wfile.write(b'id: '+(self.app.boot+':'+str(seq)).encode()+b'\nevent: snapshot\ndata: '+raw+b'\n\n');self.wfile.flush()
                self.app.stop_event.wait(1)
        except (OSError,TimeoutError):pass
        finally:self.server.streams.release()
    def do_POST(self):
        try:
            if not self.headers_ok(True):return self.respond({'error':'host_or_origin_rejected'},403)
            token=self.headers.get('X-Collector-Control','')
            if len(token)>128 or not hmac.compare_digest(token,self.app.control_token):return self.respond({'error':'control_authorization_required'},403)
            if self.headers.get('Content-Type')!='application/json' or self.headers.get('Transfer-Encoding'):return self.respond({'error':'json_required'},415)
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=4096:return self.respond({'error':'body_bound'},413)
            body=json.loads(self.rfile.read(n));rid=body.get('requestId','')
            if body.get('run_id')!=self.app.run or body.get('boot_id')!=self.app.boot:return self.respond({'error':'stale_run_or_boot'},409)
            if not isinstance(rid,str) or not re.fullmatch('[a-zA-Z0-9_-]{8,64}',rid):return self.respond({'error':'request_id_required'},400)
            action={'/api/control/history/pause':'history-pause','/api/control/history/resume':'history-resume','/api/control/stop':'stop'}.get(self.path)
            if action is None:return self.respond({'error':'control_forbidden'},404)
            if action=='stop' and body.get('confirmed') is not True:return self.respond({'error':'explicit_stop_confirmation_required'},400)
            with self.app.control_lock:
                prior=self.app.requests.get(rid)
                if prior:
                    if prior['action']!=action:return self.respond({'error':'request_id_conflict'},409)
                    return self.respond(prior['receipt'])
                try:result=request_control(self.app.cfg,action,expected_boot=self.app.boot,request_id=rid)
                except RuntimeError as e:return self.respond({'error':str(e)},409)
                self.app.requests[rid]={'action':action,'receipt':result}
                if len(self.app.requests)>128:self.app.requests.popitem(last=False)
            return self.respond(result,202)
        except (ValueError,TypeError):self.respond({'error':'invalid_request'},400)
        except (OSError,TimeoutError):pass
        except Exception as e:self.app.diagnose('http_control',e);self.respond({'error':'control_not_confirmed'},503)
