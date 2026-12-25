import React, { useState } from 'react';
import { labelText, reasonText, stageText, stateText, unknown } from './presentation';

type Data = Record<string, any>;
type Tone = 'ok' | 'wait' | 'warn' | 'bad';
type Span = { from: number; to: number };
export type Alert = { tone: 'warn' | 'bad'; text: string; page: string };

const TAIPEI = 8 * 3600000;
const PRODUCTS = [['TMF', '微型臺指'], ['TX', '臺指期'], ['MTX', '小型臺指']];
const count = (v: any) => typeof v === 'number' && Number.isFinite(v) ? new Intl.NumberFormat('zh-TW').format(v) : unknown;
const gb = (v: any) => typeof v === 'number' ? new Intl.NumberFormat('zh-TW', { maximumFractionDigits: v < 10737418240 ? 1 : 0 }).format(v / 1073741824) + ' GB' : unknown;
const mb = (v: any) => typeof v === 'number' ? new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 0 }).format(v / 1048576) + ' MB' : unknown;
const clock = (v: number | string, seconds = false) => new Date(v).toLocaleTimeString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false, hour: '2-digit', minute: '2-digit', ...(seconds ? { second: '2-digit' } : {}) });
const dayOf = (v: number | string) => new Date(new Date(v).getTime() + TAIPEI).toISOString().slice(0, 10);
const duration = (ms: number) => {
    const minutes = Math.max(0, Math.ceil(ms / 60000));
    return minutes >= 60 ? `${Math.floor(minutes / 60)} 小時 ${minutes % 60} 分` : `${minutes} 分鐘`;
};
const ago = (ms: number) => ms < 2000 ? '剛剛' : ms < 60000 ? `${Math.floor(ms / 1000)} 秒前` : `${duration(ms)}前`;
const lastSeen = (row?: Data) => row?.last_callback_wall_ns ? row.last_callback_wall_ns / 1e6 : null;

/** Problems a person should know about. The full evidence stays on the detail pages. */
export function findAlerts(s: Data, now: number, usageIssue: string | null): Alert[] {
    const out: Alert[] = [], h = s.health ?? {}, cap = h.capture ?? {}, session = h.current_official_session;
    const add = (when: any, tone: Alert['tone'], text: string, page: string) => { if (when) out.push({ tone, text, page }); };
    add(s.operation_policy?.state === 'REQUIRES_OPERATOR', 'bad', '需要人工處理：' + reasonText(s.operation_policy?.reason), 'system');
    add(cap.WriterAlive === false, 'bad', '資料寫入已停止', 'live');
    add(cap.CaptureErrors > 0, 'bad', `行情保存發生 ${count(cap.CaptureErrors)} 次錯誤`, 'live');
    add(cap.DroppedEvents > 0 || cap.QueueOverflow > 0, 'bad', '有行情沒有存到', 'live');
    add(cap.AcceptedConservationValid === false || cap.ReceivedConservationValid === false, 'bad', '收到與存檔的筆數對不上', 'live');
    add(s.storage?.stop_required, 'bad', '儲存空間觸發安全停止：' + reasonText(s.storage?.reason), 'storage');
    if (session && now - Date.parse(session.start) > 60000 && now < Date.parse(session.end)) for (const row of s.live ?? []) {
        const seen = lastSeen(row);
        add(seen == null || now - seen > 60000, 'warn', `${row.product} ${labelText(row.kind)}${seen == null ? '尚未收到資料' : ` ${duration(now - seen)}沒有新資料`}`, 'live');
    }
    const broken = (s.history?.capture_gaps?.rows ?? []).filter((r: Data) => session && r.scope.day === session.trading_date && r.scope.session === session.kind && (r.gaps?.length || r.interruptions?.length));
    add(broken.length, 'warn', `${[...new Set(broken.map((r: Data) => r.scope.product))].join('、')} 本盤有缺口`, 'history');
    add(h.recovery_watchdog?.state && !/^(STANDBY|RECOVERING)$/.test(h.recovery_watchdog.state), 'warn', '自動恢復：' + stateText(h.recovery_watchdog?.state), 'system');
    add(h.history_paused, 'warn', '歷史補齊已暫停', 'history');
    add(s.history?.review_hold?.reason, 'warn', '歷史補齊停下待審：' + reasonText(s.history?.review_hold?.reason), 'history');
    add(s.historical_scheduler?.mtx_history?.stopped, 'warn', reasonText('mtx_repeated_failure'), 'history');
    const failed = s.archive_status?.failed ?? [];
    add(failed.length, 'warn', `${failed.length} 份行情檔封存失敗，原始檔已保留在 C 槽`, 'storage');
    add(usageIssue, 'warn', reasonText(usageIssue), 'usage');
    add(s.metadata_error || s.metadata_stale, 'warn', '歷史進度更新失敗，顯示的是舊資料', 'history');
    add(h.calendar_covered === false, 'warn', '目前日期不在交易日曆範圍內', 'calendar');
    return out;
}

function headline(s: Data, live: boolean): { tone: Tone; title: string } {
    const h = s.health ?? {}, session = h.current_official_session;
    if (!s.state) return { tone: 'wait', title: '正在讀取狀態' };
    if (!live) return { tone: 'warn', title: '畫面沒有更新，狀態未知' };
    if (s.state !== 'RUNNING') return { tone: /FAULT|ERROR|FAILED|BLOCKED/.test(s.state) ? 'bad' : 'warn', title: '收集器' + stateText(s.state) };
    if (h.session_state !== 'CONNECTED') return { tone: 'bad', title: '券商連線' + stateText(h.session_state) };
    if (session) return { tone: 'ok', title: `正在收集${labelText(session.kind)}行情` };
    if (s.historical_scheduler?.market_status === 'CLOSED') return { tone: 'wait', title: '休市中，等待下一盤' };
    return { tone: 'warn', title: '已連線，目前盤別未知' };
}

function SessionTimeline({ s, now }: { s: Data; now: number }) {
    const session = s.health.current_official_session;
    const start = Date.parse(session.start), end = Date.parse(session.end), length = end - start;
    const at = (v: number) => Math.min(100, Math.max(0, (v - start) / length * 100));
    const hours: number[] = [];
    for (let t = Math.ceil(start / 3600000) * 3600000; t < end; t += length > 8 * 3600000 ? 7200000 : 3600000) if (t - start > length * .08 && end - t > length * .08) hours.push(t);
    const lanes = PRODUCTS.map(([product, name]) => {
        const row = (s.live ?? []).find((r: Data) => r.product === product && r.kind === 'Tick');
        const known = (s.history?.capture_gaps?.rows ?? []).find((r: Data) => r.scope.product === product && r.scope.channel === 'Tick' && r.scope.day === session.trading_date && r.scope.session === session.kind);
        const received: Span[] = (known?.observed ?? []).map((p: Data) => ({ from: Date.parse(p.first), to: Date.parse(p.last) }));
        const real = row?.accepted_real;
        if (real?.first?.trading_date === session.trading_date && real.first.session === session.kind) received.push({ from: Date.parse(real.first.exchange), to: Date.parse(real.last.exchange) });
        const missing: Span[] = [
            // Gap bounds are Taipei wall time stored as if it were UTC, in nanoseconds.
            ...(known?.gaps ?? []).map((p: Data) => ({ from: p.left / 1e6 - TAIPEI, to: p.right / 1e6 - TAIPEI })),
            ...(known?.interruptions ?? []).map((p: Data) => ({ from: Date.parse(p.from), to: Date.parse(p.to) })),
        ].filter(p => Number.isFinite(p.from) && Number.isFinite(p.to));
        return { product, name, received, missing };
    });
    const block = (p: Span, kind: string, label: string, key: string) => <i key={key} className={kind} title={`${label} ${clock(p.from)}–${clock(p.to)}`} style={{ left: at(p.from) + '%', width: `max(3px, ${at(p.to) - at(p.from)}%)` }}/>;
    return <div className="timeline" role="img" aria-label={`${labelText(session.kind)} ${clock(start)} 到 ${clock(end)} 的收件時間軸`}>
        {lanes.map(lane => <div className="lane" key={lane.product}>
            <span><b>{lane.product}</b>{lane.name}</span>
            <div className="track">
                {lane.received.map((p, i) => block(p, 'got', '已收到', 'r' + i))}
                {lane.missing.map((p, i) => block(p, 'lost', '缺口', 'm' + i))}
                {now < end && <i className="now" style={{ left: at(now) + '%' }}/>}
            </div>
        </div>)}
        <div className="lane axis"><span/><div>
            <small style={{ left: 0 }}>{clock(start)}</small>
            {hours.map(t => <small key={t} className="tick" style={{ left: at(t) + '%' }}>{clock(t)}</small>)}
            <small style={{ right: 0 }}>{clock(end)}</small>
        </div></div>
    </div>;
}

function RateChart({ series }: { series: Data[] }) {
    const [hover, setHover] = useState<number | null>(null);
    const points = series.filter(p => typeof p.rate === 'number');
    if (points.length < 2) return <p className="quiet">等待足夠的速率資料</p>;
    const peak = Math.max(...points.map(p => p.rate)), max = Math.max(peak, 1);
    const x = (i: number) => i / (points.length - 1) * 100, y = (v: number) => 38 - v / max * 34;
    const line = points.map((p, i) => `${x(i).toFixed(2)},${y(p.rate).toFixed(2)}`).join(' ');
    const chosen = hover == null ? null : points[Math.min(hover, points.length - 1)];
    return <div className="rate">
        <div className="rate-plot" onPointerLeave={() => setHover(null)} onPointerMove={e => {
            const box = e.currentTarget.getBoundingClientRect();
            setHover(Math.round(Math.min(1, Math.max(0, (e.clientX - box.left) / box.width)) * (points.length - 1)));
        }}>
            <svg viewBox="0 0 100 40" preserveAspectRatio="none" role="img" aria-label={`最近接收速率，最高每秒 ${count(Math.round(peak))} 筆`}>
                <polygon points={`0,38 ${line} 100,38`}/><polyline points={line}/>
            </svg>
            {chosen && <><i style={{ left: x(Math.min(hover!, points.length - 1)) + '%' }}/><em>{clock(chosen.at, true)}　每秒 {count(Math.round(chosen.rate))} 筆</em></>}
        </div>
        <div className="rate-foot"><span>{clock(points[0].at)}</span><span>最高每秒 {count(Math.round(peak))} 筆</span><span>現在</span></div>
    </div>;
}

function historyActivity(s: Data, now: number): { tone: Tone; state: string; detail: string } {
    const q = s.historical_scheduler ?? {}, h = s.health ?? {}, left = q.queued_jobs, window = s.history?.next_window;
    const mtx = q.mtx_history, rest = mtx && !mtx.stopped ? mtx.queued_days : 0, next = mtx && !mtx.stopped ? mtx.older?.next_day : null;
    if (h.history_pending && q.current_work?.product === 'MTX') return { tone: 'ok', state: '下載中', detail: rest || !next ? `MTX，還有 ${count(rest)} 日` : `MTX，往前補到 ${q.current_work.date}` };
    if (h.history_pending) return { tone: 'ok', state: '下載中', detail: typeof left === 'number' ? `待補 ${count(left)} 筆` : '等待券商回覆' };
    if (h.history_processing) return { tone: 'ok', state: '核對中', detail: '已下載，正在存檔並核對' };
    if (h.history_paused) return { tone: 'warn', state: '已暫停', detail: '可從右上角「控制」恢復' };
    if (left === 0 && !rest && !next) return { tone: 'wait', state: '沒有待補', detail: '有新的缺口會自動排入' };
    if (typeof left !== 'number') return { tone: 'wait', state: unknown, detail: '等待排程判定' };
    const start = window ? Date.parse(window.start) : NaN;
    const when = start > now ? `最快 ${dayOf(start) === dayOf(now) ? '今天' : dayOf(start).slice(5).replace('-', '/')} ${clock(start)} 開始` : reasonText(q.execution_state);
    return { tone: 'wait', state: '等待中', detail: left === 0 ? `${rest ? `MTX 還有 ${count(rest)} 日` : `MTX 接著補 ${next}`}，${when}` : `待補 ${count(left)} 筆，${when}` };
}

function archiveActivity(s: Data): { tone: Tone; state: string; detail: string } {
    const a = s.archive_status ?? {}, p = a.progress;
    if (a.inflight) return { tone: 'ok', state: '進行中', detail: p ? stateText(p.phase) : stageText(a.state) };
    if (a.failed?.length) return { tone: 'warn', state: `${a.failed.length} 份失敗`, detail: a.failed.some((f: Data) => f.redo_planned) ? '休市時會重做一次' : `不會自動重試，佔用 ${gb(a.failed.reduce((n: number, f: Data) => n + f.source_bytes, 0))}` };
    if (a.pending_source_bytes > 0) return { tone: 'wait', state: '等待中', detail: `待封存 ${gb(a.pending_source_bytes)}${a.deferred ? '，等較長的休市時段' : ''}` };
    return { tone: 'wait', state: a.pending_source_bytes === 0 ? '沒有待封存' : unknown, detail: '即時資料會定期壓縮到 D 槽' };
}

function Meter({ label, value, used, total, line, note, href }: { label: string; value: string; used?: number; total?: number; line?: number; note: string; href: string }) {
    const ready = typeof used === 'number' && typeof total === 'number' && total > 0;
    return <a className="meter" href={href}>
        <span>{label}</span><b>{value}</b>
        {ready && <div className="meter-track"><i className={line != null && used! >= line ? 'over' : ''} style={{ width: Math.min(100, used! / total! * 100) + '%' }}/>{line != null && <u style={{ left: line / total! * 100 + '%' }}/>}</div>}
        <small>{note}</small>
    </a>;
}

export function Now({ s, now, live, usageIssue }: { s: Data; now: number; live: boolean; usageIssue: string | null }) {
    const h = s.health ?? {}, cap = h.capture ?? {}, c = s.counters ?? {}, session = h.current_official_session;
    const head = headline(s, live), alerts = s.state && live ? findAlerts(s, now, usageIssue) : [];
    const tone: Tone = alerts.some(a => a.tone === 'bad') ? 'bad' : alerts.length && head.tone !== 'bad' ? 'warn' : head.tone;
    const waiting = typeof c.accepted === 'number' && typeof c.persisted === 'number' ? c.accepted - c.persisted : null;
    const trouble = alerts.some(a => a.tone === 'bad' && a.page === 'live');
    const history = historyActivity(s, now), archive = archiveActivity(s);
    const summary = s.history?.summary, total = summary?.completed_days;
    const parts = summary ? [
        ['done', '已處理', summary.processed_eight_days], ['check', '已下載，待核對', summary.pending_eight_days],
        ['raw', '只有原始檔', summary.raw_only_days], ['none', '還沒有資料', summary.missing_days],
    ] as [string, string, number][] : [];
    const percent = total > 0 && typeof summary.processed_eight_days === 'number' ? Math.floor(summary.processed_eight_days / total * 100) : null;
    const mtx = s.historical_scheduler?.mtx_history;
    const mtxParts = mtx ? [
        ['done', '已下載', mtx.saved_days - mtx.partial_days], ['check', '已下載，待核對', mtx.partial_days],
        ['raw', '沒有取得', mtx.failed_days], ['none', '還沒下載', Math.max(0, mtx.target_days - mtx.saved_days - mtx.failed_days)],
    ] as [string, string, number][] : [];
    const older = mtx?.older, olderLeft = older && !older.finished ? Math.max(0, older.expected_weekdays - older.checked_weekdays) : 0;
    const olderParts = older ? [
        ['done', '已下載', older.saved_days - older.partial_days], ['check', '已下載，待核對', older.partial_days],
        ['raw', '沒有取得', older.failed_days], ['none', '還沒查', olderLeft],
    ] as [string, string, number][] : [];
    const traffic = s.historical_scheduler?.traffic ?? {}, disk = s.storage?.latest ?? {}, volume = disk.volumes?.C, floor = s.storage?.long_term_capacity ?? {};
    const rate = s.series?.at(-1)?.rate;
    return <div className={'now-page' + (s.state && !live ? ' stale' : '')}>
        <section className={'hero ' + tone}>
            <div className="hero-head">
                <span className="pulse" aria-hidden="true"/>
                <div><h1>{head.title}{head.tone === 'ok' && tone === 'bad' && '，但有問題'}</h1>
                    <p>{!live ? `最後更新 ${s.observed_at ? clock(s.observed_at, true) : unknown}` : session ? `${session.trading_date.slice(5).replace('-', '/')} ${labelText(session.kind)}　距離收盤 ${duration(Date.parse(session.end) - now)}` : '休市期間沒有新行情是正常的'}</p></div>
                {session && live && <div className="hero-rate"><strong>{typeof rate === 'number' ? count(Math.round(rate)) : unknown}</strong><span>筆／秒</span></div>}
            </div>
            {session && <SessionTimeline s={s} now={now}/>}
            {session && <div className="keys"><span><i className="got"/>收到成交的範圍</span><span><i className="lost"/>已知缺口</span><span><i className="now"/>現在</span></div>}
        </section>

        {alerts.length > 0 ? <section className="alerts" role="status"><h2>需要留意</h2>{alerts.slice(0, 5).map(a => <a key={a.text} className={a.tone} href={'#' + a.page}><b>{a.tone === 'bad' ? '！' : '△'}</b><span>{a.text}</span><em>查看</em></a>)}{alerts.length > 5 && <small>另有 {alerts.length - 5} 項</small>}</section>
            : s.state && live && <p className="all-clear"><b>✓</b>目前沒有需要你處理的事</p>}

        <section className="trio" aria-label="目前工作">
            {[{ name: '即時收集', href: '#live', tone: trouble ? 'bad' as Tone : head.tone, state: trouble ? '請查看' : session && head.tone === 'ok' ? '進行中' : head.tone === 'wait' ? '等待開盤' : '請查看', detail: waiting == null ? unknown : waiting <= 0 ? `${count(c.persisted)} 筆全部存好` : `已存 ${count(c.persisted)} 筆，${count(waiting)} 筆寫入中` },
              { name: '歷史補齊', href: '#history', ...history }, { name: '壓縮封存', href: '#storage', ...archive }].map(job =>
                <a className={'job ' + job.tone} key={job.name} href={job.href}><span>{job.name}</span><strong><i/>{job.state}</strong><small>{job.detail}</small></a>)}
        </section>

        <div className="now-grid">
            <section className="card"><h2>歷史資料進度</h2>
                {percent == null ? <p className="quiet">歷史進度尚未取得</p> : <>
                    <div className="progress-head"><strong>{percent}%</strong><span>{count(total)} 個交易日中，{count(summary.processed_eight_days)} 日已處理<small>{s.history.target_start} 至 {s.history.latest}</small></span></div>
                    <div className="stack" role="img" aria-label={parts.map(([, n, v]) => `${n} ${count(v)} 日`).join('，')}>{parts.filter(p => p[2] > 0).map(([k, n, v]) => <i key={k} className={k} title={`${n} ${count(v)} 日`} style={{ flexGrow: v }}/>)}</div>
                    <ul>{parts.map(([k, n, v]) => <li key={k}><i className={k}/>{n}<b>{count(v)}</b></li>)}</ul>
                </>}
                {mtx && <div className="follow"><p><b>MTX</b><span>TMF 補完後接著下載，{count(mtx.saved_days)} / {count(mtx.target_days)} 日</span></p>
                    <div className="stack" role="img" aria-label={'MTX ' + mtxParts.map(([, n, v]) => `${n} ${count(v)} 日`).join('，')}>{mtxParts.filter(p => p[2] > 0).map(([k, n, v]) => <i key={k} className={k} title={`MTX ${n} ${count(v)} 日`} style={{ flexGrow: v }}/>)}</div></div>}
                {older && <div className="follow older"><p><b>MTX 更早</b><span>{older.finished ? older.oldest_saved ? `已補到最早的 ${older.oldest_saved}，共 ${count(older.saved_days)} 日` : '永豐沒有更早的資料' : older.checked_weekdays ? `已補到 ${older.oldest_saved ?? older.next_day}，${count(older.saved_days)} 日` : '上面完成後，繼續往前補到最早的日期'}</span></p>
                    <div className="stack" role="img" aria-label={'MTX 更早 ' + olderParts.map(([, n, v]) => `${n} ${count(v)} 日`).join('，')}>{olderParts.filter(p => p[2] > 0).map(([k, n, v]) => <i key={k} className={k} title={`MTX 更早 ${n} ${count(v)} 日`} style={{ flexGrow: v }}/>)}</div></div>}
                <a className="more" href="#history">看每一天</a></section>
            <section className="card"><h2>三項商品</h2>
                <div className="products">{PRODUCTS.map(([product, name]) => <div key={product}><span><b>{product}</b>{name}</span>{[...new Set<string>((s.live ?? []).map((r: Data) => r.kind))].map(kind => {
                    const row = (s.live ?? []).find((r: Data) => r.product === product && r.kind === kind), seen = lastSeen(row);
                    const state = !session || !live ? 'idle' : seen != null && now - seen <= 60000 ? 'ok' : 'warn';
                    return <span key={kind} className={'channel ' + state}><i/><em>{kind === 'Tick' ? '成交' : '五檔'}</em><b>{count(row?.events_this_run)}</b><small>{seen == null ? '尚未收到' : ago(Math.max(0, now - seen))}</small></span>;
                })}</div>)}</div>
                <a className="more" href="#live">看即時細節</a></section>
            <section className="card"><h2>最近 5 分鐘的收件速度</h2><RateChart series={s.series ?? []}/></section>
            <section className="card"><h2>剩餘資源</h2><div className="meters">
                <Meter label="本週期下載流量" value={typeof traffic.percent_used === 'number' ? `已用 ${traffic.percent_used.toFixed(1)}%` : unknown} used={traffic.used_bytes} total={traffic.limit_bytes} line={typeof traffic.limit_bytes === 'number' ? traffic.limit_bytes - (traffic.reserve_bytes ?? 0) : undefined} note={`還可用 ${mb(traffic.available_bytes)}`} href="#usage"/>
                <Meter label="C 槽" value={`剩 ${gb(disk.C_free_bytes)}`} used={volume?.used_bytes} total={volume?.total_bytes} line={volume && floor.C_minimum_free_bytes ? volume.total_bytes - floor.C_minimum_free_bytes : undefined} note={`低於 ${gb(floor.C_minimum_free_bytes)} 會安全停止收集`} href="#storage"/>
                <Meter label="D 槽" value={`剩 ${gb(disk.D_free_bytes)}`} note={`至少保留 ${gb(floor.D_minimum_free_bytes)}`} href="#storage"/>
            </div></section>
        </div>
    </div>;
}
