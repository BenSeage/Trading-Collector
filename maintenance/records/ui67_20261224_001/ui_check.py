"""Isolated browser check of the redesigned Dashboard. Usage: ui_check.py <slot>

Runs the slot's real Dashboard server against a temporary metadata folder and drives a fresh
headless Brave profile. All status data is synthetic. No SDK, no live store, loopback only.
Control buttons write only the temporary control.json."""
import copy,json,os,shutil,socket,subprocess,sys,tempfile,threading,time
from datetime import datetime,timedelta,timezone
from pathlib import Path
F=Path(__file__).resolve().parent;MT=F.parents[1];W=MT.parent
NAME=sys.argv[1];R=MT/'slots'/NAME/'payload/product'
OUT=F/('verify-'+NAME);OUT.mkdir(exist_ok=True)
sys.path[:0]=[str(R/'src'),str(W/'runtime/deps')]
def guard(event,args):
    if event=='import' and args[0].split('.')[0]=='shioaji':raise RuntimeError('SDK forbidden')
    if event=='socket.connect' and args[1][0]!='127.0.0.1':raise RuntimeError('network forbidden')
    if event=='sqlite3.connect' and not str(args[0]).replace('file:///','').replace('\\','/').startswith(OUT.as_posix()):raise RuntimeError('not isolated')
sys.addaudithook(guard)
from independent_collector import cli,dashboard,relocation
from independent_collector.common import digest,stamp
relocation.WORKSPACE=W
cfg=json.loads((R/'operations/LONG_TERM_CONFIG.TEMPLATE.json').read_bytes())
cal=cli.effective_calendar(cfg)
work=Path(tempfile.mkdtemp(dir=OUT,prefix='offline-'))
shutil.copyfile(MT/'records/night64/fixture/jobs.sqlite3',work/'jobs.sqlite3')
shutil.copyfile(MT/'records/night64/fixture/capture_coverage.json',work/'capture_coverage.json')
with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
cfg.update(metadata_root=str(work),dashboard_port=port,run_id='TEST_UI067')
app=dashboard.Dashboard(cfg,{'source_sha256':'0'*64},cal,'TEST_BOOT')
TPE=timezone(timedelta(hours=8));scene='day'
def health():
    now=datetime.now(TPE);ns=time.time_ns();night=scene=='night'
    start=now-timedelta(hours=9 if night else 2);end=now+timedelta(hours=5 if night else 3)
    day=now.date().isoformat();kind='night' if night else 'day';codes={'TMFA7':'TMF','TXFA7':'TX','MXFA7':'MTX'}
    seen={'exchange':now.isoformat(),'trading_date':day,'session':kind};n=int(time.time()*10)%10**7
    chan={f'{c}/{k}':{'events_this_run':n,'last_callback_wall_ns':ns-(400*10**9 if scene=='fault' and c=='MXFA7' and k=='Tick' else 0),
          'accepted_real':{'first':{**seen,'exchange':start.isoformat()},'last':seen}} for c in codes for k in cfg['live_channels']}
    session=None if scene in ('closed','archive') else dict(trading_date=day,kind=kind,start=start.isoformat(),end=end.isoformat(),session_id=day+'-'+kind)
    cap=dict(Received=n,Accepted=n,CommittedEvents=n,QueueDepth=0,WriterInFlight=0,WriterAlive=True,CaptureErrors=3 if scene=='fault' else 0,DroppedEvents=0,
             QueueOverflow=0,AcceptedConservationValid=True,ReceivedConservationValid=True)
    paused=json.loads((work/'control.json').read_bytes()).get('history_paused',False) if (work/'control.json').exists() else False
    limit=524288000
    return dict(synthetic=True,run_id='TEST_UI067',boot_id='TEST_BOOT',config_sha256=digest(cfg),state='RUNNING',observed_at=stamp(),
        session_state='DISCONNECTED' if scene=='offline' else 'CONNECTED',current_official_session=session,calendar_covered=True,capture=cap,received_channels=chan,
        actual_contracts={c:{'Product':p,'ContractMonth':'202701'} for c,p in codes.items()},requested_subscriptions=[[c,k] for c in codes for k in cfg['live_channels']],
        history_paused=paused,history_pending=None,history_processing=False,usage={'bytes':9000000,'limit_bytes':limit,'remaining_bytes':limit-9000000,'connections':1},
        usage_at=time.time(),usage_monitor={'stale':False,'warnings':[]},recovery_watchdog={'state':'STANDBY'},operation_policy={'state':'APPROVED','mode':'long_term'},
        archive_status={'inflight':False,'pending_source_bytes':22659117056,'state':'IDLE','failed':[] if scene!='archive' else [
            {'run_id':'IMDC_TEST_A','reason':'archive_deadline','source_bytes':11116388352,'redo_planned':False},{'run_id':'IMDC_TEST_B','reason':'nonempty_closed_WAL_retained_no_unsafe_checkpoint','source_bytes':3946205184,'redo_planned':False}]},
        historical_scheduler=dict(policy='usage_dynamic_v2',blocking_reasons=[],observed_at=stamp(),market_status='CLOSED' if scene in ('closed','archive') else 'OPEN',queued_jobs=6,execution_state='waiting_off_market',
            **({'mtx_history':dict(target_days=587,saved_days=120,partial_days=30,failed_days=2,queued_days=471,stopped=scene=='fault',**({'older':dict(saved_days=300,partial_days=8,failed_days=1,closed_days=19,checked_weekdays=320,expected_weekdays=1135,next_day='2023-05-04',finished=False,oldest_saved='2023-05-05')} if int(NAME[1:4])>=75 else {}))} if int(NAME[1:4])>=74 else {}),
            last_request={},traffic=dict(limit_bytes=limit,used_bytes=9000000,available_bytes=limit-61428800,reserve_bytes=52428800,percent_used=1.7,usage_reason=None)),
        resource_supervision=dict(status='HEALTHY',stop_required=False,capacity_mode='long_term',long_term_capacity=dict(C_minimum_free_bytes=53687091200,D_minimum_free_bytes=107374182400),
            latest=dict(C_free_bytes=2.8e11,D_free_bytes=1.5e12,volumes={'C':dict(total_bytes=2e12,used_bytes=1.72e12,free_bytes=2.8e11)})))
from independent_collector.common import atomic
stop=threading.Event();feed=threading.Event();feed.set()
def pump():
    while not stop.is_set():
        if feed.is_set():
            h=health();atomic(work/'health.json',h);app.offer(h)
        time.sleep(.4)
assert app.start().state=='LISTENING',list(app.diagnostics)
threading.Thread(target=pump,daemon=True).start()
profile=Path(tempfile.mkdtemp(dir=OUT,prefix='profile-'))
node=subprocess.Popen([str(MT/'toolchain/node.exe'),str(F/'ui_check.mjs'),'C:/Program Files/BraveSoftware/Brave-Browser/Application/brave.exe',str(profile),app.origin,str(OUT)],
    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf8',creationflags=subprocess.CREATE_NO_WINDOW)
results=[]
def ask(**m):
    node.stdin.write(json.dumps(m)+'\n');node.stdin.flush();line=node.stdout.readline()
    if not line:raise RuntimeError(node.stderr.read()[-1500:])
    v=json.loads(line)
    if 'error' in v:raise RuntimeError(v['error'])
    return v['value']
def check(name,ok,detail=None):
    results.append(dict(check=name,passed=bool(ok),detail=detail));print('PASS' if ok else 'FAIL',name,'' if ok else detail,flush=True)
def until(js,seconds=12):
    end=time.time()+seconds;v=None
    while time.time()<end:
        v=ask(eval=js)
        if v:return v
        time.sleep(.2)
    return v
H1="document.querySelector('.hero h1')?.textContent"
def control():return json.loads((work/'control.json').read_bytes()) if (work/'control.json').exists() else {}
def press(text):
    ask(eval="document.querySelector('.menu').open=true;1")
    return ask(click=text)
try:
    def show(name,title):
        global scene
        scene=name;ok=until(f"{H1}==={json.dumps(title)}");check(name+' headline',ok,ask(eval=H1))
    show('day','正在收集日盤行情')
    check('day history progress shown',until("/%$/.test(document.querySelector('.progress-head strong')?.textContent??'')",20))
    check('day has no alert',ask(eval="!!document.querySelector('.all-clear')&&!document.querySelector('.alerts')"),ask(eval="document.querySelector('.alerts')?.innerText"))
    check('day three lanes received',ask(eval="[...document.querySelectorAll('.track')].filter(t=>t.querySelector('.got')).length")==3)
    check('every collected channel is live',ask(eval="document.querySelectorAll('.channel').length*100+document.querySelectorAll('.channel.ok').length")==303*len(cfg['live_channels']))
    ask(shot='day.png')
    if int(NAME[1:4])>=74:
        check('MTX progress is separate from TMF',until("document.querySelector('.follow')?.innerText.includes('120 / 587 日')") and ask(eval="document.querySelectorAll('.follow:not(.older) .stack i').length")==4,ask(eval="document.querySelector('.follow')?.innerText"))
    if int(NAME[1:4])>=75:
        check('older MTX range has its own bar',until("document.querySelector('.follow.older')?.innerText.includes('已補到 2023-05-05，300 日')") and ask(eval="document.querySelectorAll('.follow.older .stack i').length")==4,ask(eval="document.querySelector('.follow.older')?.innerText"))
    show('night','正在收集夜盤行情')
    check('night crosses midnight',ask(eval="parseFloat(document.querySelector('.track .now').style.left)>60&&document.querySelectorAll('.axis small').length>=5"),ask(eval="document.querySelector('.axis').innerText"))
    check('axis labels do not overlap',ask(eval="(()=>{const r=[...document.querySelectorAll('.axis small')].map(e=>e.getBoundingClientRect()).sort((a,b)=>a.left-b.left);return r.every((b,i)=>!i||b.left>=r[i-1].right)})()"))
    ask(shot='night.png')
    show('closed','休市中，等待下一盤');check('closed raises no alert',ask(eval="!document.querySelector('.alerts')"),ask(eval="document.querySelector('.alerts')?.innerText"));ask(shot='closed.png')
    if int(NAME[1:4])>=68:
        scene='archive';check('archive failure needs attention',until("!!document.querySelector('.alerts')?.innerText.includes('2 份行情檔封存失敗')"),ask(eval="document.querySelector('main').innerText"))
        check('archive card reports the failure',ask(eval="[...document.querySelectorAll('.job')].some(j=>j.innerText.includes('2 份失敗')&&j.innerText.includes('14 GB'))"),ask(eval="[...document.querySelectorAll('.job')].map(j=>j.innerText).join()"))
        ask(shot='archive.png');ask(eval="location.hash='storage';1");check('storage page lists each failure',until("['IMDC_TEST_A：封存逾時','IMDC_TEST_B：停止時留下未合併的暫存檔'].every(x=>document.querySelector('main').innerText.includes(x))"),ask(eval="document.querySelector('main').innerText"))
        ask(eval="location.hash='overview';1");until(H1)
    show('fault','正在收集日盤行情，但有問題')
    text=ask(eval="document.querySelector('.alerts').innerText")
    if int(NAME[1:4])>=74:check('MTX stop is reported','MTX 連續三日下載失敗' in text,text)
    check('fault alerts listed','3 次錯誤' in text and 'MTX' in text,text);ask(shot='fault.png')
    show('offline','券商連線已中斷')
    show('day','正在收集日盤行情')
    check('controls enabled',until("[...document.querySelectorAll('.menu button')].every(b=>!b.disabled)"))
    press('暫停歷史補齊');t=time.time()
    while not control() and time.time()-t<6:time.sleep(.1)
    check('pause request written',control().get('action')=='history-pause' and control().get('history_paused') is True,control())
    check('pause shown',until("[...document.querySelectorAll('.job')].some(j=>j.innerText.includes('已暫停'))"));check('menu closes',ask(eval="!document.querySelector('.menu').open"))
    press('恢復歷史補齊');t=time.time()
    while control().get('action')!='history-resume' and time.time()-t<6:time.sleep(.1)
    check('resume request written',control().get('history_paused') is False,control())
    press('停止收集器…');check('stop opens dialog only',until("!!document.querySelector('[role=dialog]')") and control().get('action')=='history-resume')
    check('stop needs confirmation',ask(eval="document.querySelector('.dialog .danger').disabled"))
    ask(click='取消');check('cancel leaves no request',until("!document.querySelector('[role=dialog]')") and control().get('action')=='history-resume')
    for page,word in dict(live='即時資料收集',history='歷史資料管理',usage='API 額度與成本',storage='儲存與資源',calendar='官方盤曆與更新' if sys.argv[1]<'r072' else '交易日曆與開盤確認',logs='事件與診斷',system='系統明細').items():
        ask(eval=f"location.hash='{page}';1");check('page '+page,until(f"document.querySelector('main').innerText.includes('{word}')&&document.querySelector('nav a.active').hash==='#{page}'"))
    check('system page keeps all old panels',ask(eval="['運行政策與恢復','歷史動態資格','券商流量','查詢次數','長期運行','收集狀態','歷史與容量','"+('即時通道接收' if int(NAME[1:4])>=70 else '六通道接收')+"','會期身分'].filter(t=>![...document.querySelectorAll('.panel h2')].some(h=>h.textContent===t))")==[] if ask(eval="location.hash='system';1") and until("document.querySelectorAll('.panel').length>8") else False)
    ask(eval="location.hash='overview';1");until(H1)
    for w in (1280,850,420):
        ask(width=w);check(f'no horizontal overflow {w}',ask(eval="document.documentElement.scrollWidth<=innerWidth"))
    ask(width=1280);feed.clear();check('stale is unknown',until(H1+"==='畫面沒有更新，狀態未知'",12) and ask(eval="!document.querySelector('.all-clear')"),ask(eval=H1));ask(shot='stale.png')
    feed.set();check('recovers',until(H1+"==='正在收集日盤行情'"))
    # Stop last: it is irreversible for a run.
    until("[...document.querySelectorAll('.menu button')].every(b=>!b.disabled)");press('停止收集器…');until("!!document.querySelector('.confirm input')")
    ask(eval="document.querySelector('.confirm input').click();1");until("!document.querySelector('.dialog .danger').disabled");ask(click='確認正常停止');t=time.time()
    while control().get('action')!='stop' and time.time()-t<6:time.sleep(.1)
    check('confirmed stop written',control().get('stop_requested') is True,control())
    errors=ask(errors=True);check('no page errors',not errors,errors)
finally:
    try:node.stdin.close();node.wait(8)
    except Exception:node.kill()
    stop.set();app.close()
bad=[r for r in results if not r['passed']]
(OUT/'result.json').write_text(json.dumps(dict(at=stamp(),slot=NAME,passed=len(results)-len(bad),failed=len(bad),sdk=0,results=results),ensure_ascii=False,indent=1),encoding='utf8')
print(len(results)-len(bad),'passed',len(bad),'failed');sys.exit(bool(bad))
