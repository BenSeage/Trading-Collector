import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';
import './overview.css';
import { Now } from './overview';
import { coverageText, errorText, eventText, labelText, marketText, readResponse, reasonList, reasonText, sessionCountLabel, sourceText, stageText, stateText, unknown } from './presentation';
type Data = Record<string, any>;
const pages = [['overview', '現在', '目前狀態', '◉'], ['live', '即時', '即時收集', '≋'], ['history', '歷史', '歷史資料', '▤'], ['usage', 'API 額度', '請求與流量', '◴'], ['storage', '儲存空間', '磁碟容量與封存', '▱'], ['calendar', '交易日曆', '官方來源與更新', '▦'], ['logs', '事件紀錄', '事件與診斷', '≡'], ['system', '系統明細', '政策、排程與會期', '⚙']];
const mainPages = pages.slice(0, 3), detailPages = pages.slice(3);
const num = (v: any) => typeof v === 'number' && Number.isFinite(v) ? new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 2 }).format(v) : unknown;
const bytes = (v: any) => typeof v !== 'number' ? unknown : v >= 1073741824 ? `${(v / 1073741824).toFixed(2)} GiB` : v >= 1048576 ? `${(v / 1048576).toFixed(2)} MiB` : `${num(v)} 位元組`;
const time = (v: any) => { const date = v ? new Date(typeof v === 'number' && v > 1e15 ? v / 1e6 : v) : null; return date && Number.isFinite(date.getTime()) ? date.toLocaleString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false }) : unknown; };
const truth = (v: any) => v === true ? '已確認' : v === false ? '未確認' : unknown;
function MetadataNotice({ s }: { s: Data }) {
    if (!s.metadata_error && !s.metadata_stale) return null;
    return <div className="notice" role="status">
        歷史中繼資料更新失敗（{time(s.metadata_attempted_at)}）。
        {s.history?.observed_at ? `目前顯示上次成功快照（${time(s.history.observed_at)}），資料已過期。` : '尚無可用快照，無法確認筆數及審查狀態。'}
        {s.metadata_error && reasonText(s.metadata_error)}
    </div>;
}
function Badge({ value, type = 'state' }: { value: any; type?: 'state' | 'reason' | 'coverage' }) {
    const code = String(value ?? 'UNKNOWN').toUpperCase();
    const tone = /^(RUNNING|CONNECTED|HEALTHY|VALIDATED|LISTENING|STOPPED_CLEAN|已確認)$/.test(code) ? 'ok'
        : /FAULT|ERROR|STOP_BLOCKED|FAILED|STOP_REQUIRED|DEGRADED/.test(code) ? 'bad'
        : /UNKNOWN|UNAVAILABLE|STALE|待|PARTIAL|START|STOP|DISCONNECTED|未/.test(code) ? 'warn' : 'neutral';
    const render = { state: stateText, reason: reasonText, coverage: coverageText }[type];
    return <span className={'badge ' + tone}><i />{render(value)}</span>;
}
function Panel({ title, extra, children, className = '' }: {
    title: string;
    extra?: React.ReactNode;
    children: React.ReactNode;
    className?: string;
}) { return <section className={'panel ' + className}><div className="panel-head"><h2>{title}</h2>{extra}</div>{children}</section>; }
function Metric({ label, value, detail }: {
    label: string;
    value: any;
    detail?: string;
}) { return <div className="metric"><span>{label}</span><strong>{value ?? unknown}</strong>{detail && <small>{detail}</small>}</div>; }
function Fields({ rows }: {
    rows: [
        string,
        any
    ][];
}) { return <dl className="fields">{rows.map(([k, v]) => <React.Fragment key={k}><dt>{k}</dt><dd>{v ?? unknown}</dd></React.Fragment>)}</dl>; }
function Trend({ values, label, unit = '' }: {
    values: (number | null)[];
    label: string;
    unit?: string;
}) { const data = values.filter((n): n is number => typeof n === 'number'); const max = Math.max(...data, 1); const points = values.map((v, i) => v == null ? null : `${i / Math.max(1, values.length - 1) * 600},${88 - v / max * 72}`).filter(Boolean).join(' '); return <div className="trend"><div className="trend-title"><span>{label}</span><strong>{data.length ? num(data.at(-1)) + unit : unknown}</strong></div><svg viewBox="0 0 600 100" role="img" aria-label={label}><path d="M0 18H600M0 54H600M0 90H600" className="chart-grid"/>{data.length > 1 && <polyline points={points} className="chart-line"/>}</svg><div className="trend-foot"><span>最近 {values.length} 個狀態快照</span><span>上界 {num(max)}{unit}</span></div></div>; }
async function get(path: string, signal?: AbortSignal) {
    return readResponse(await fetch(path, { signal, cache: 'no-store' }));
}
function Channels({ rows = [] }: {
    rows: Data[];
}) { return <div className="table-scroll"><table><thead><tr>{['商品／通道', '實際合約', '訂閱呼叫返回', '券商確認', '接收／非試撮', '速率', '已持久化', '最近事件（臺北）', '資料缺口'].map(x => <th key={x}>{x}</th>)}</tr></thead><tbody>{rows.map(r => <tr key={r.product + r.kind}><td><b>{r.product}</b><span className="sub">{labelText(r.kind)}</span></td><td><code>{r.actual_code ?? unknown}</code><span className="sub">{r.month ?? '原月未確認'}</span></td><td>{truth(r.subscription_call_returned)}</td><td>{truth(r.broker_confirmed)}</td><td>{num(r.events_this_run)}<span className="sub">非試撮 {num(r.non_simulated_events)} · 試撮 {num(r.simulated_events)}</span></td><td>{num(r.rate)} /s</td><td>{num(r.persisted)}</td><td>{time(r.last_callback_wall_ns)}<span className="sub">非試撮 {time(r.last_non_simulated_wall_ns)}</span></td><td>未獨立驗證</td></tr>)}</tbody></table></div>; }
function requestText(r: Data) {
 if (r.state === 'UNKNOWN') return r.response_at ? '收到回應，後續責任未明' : '派送結果未明，禁止重送';
 if (r.response_at || r.publication_state === 'COMMITTED') return '請求已完成';
 return stateText(r.state);
}
function qualificationText(r: Data, hold?: Data) {
 if (hold && hold.reference === r.id) return '全域待審 · ' + reasonText(hold.reason);
 if (r.current) {
    const c = r.current;
    if (c.post_session?.total_verified === false) return '已下載整夜逐筆 · ' + num(c.post_session.volume) + ' 口 · 總口數未核對';
    if (c.post_session) return '原月夜盤事後核驗通過 · ' + num(c.post_session.minutes) + ' 分鐘 · ' + num(c.post_session.volume) + ' 口 · 逐筆缺口待證';
    const scopes = c.scopes.map((v: Data) => [labelText(v.session), monthLabel(v), nativeReference(v),
        v.native_tick ? 'Native Tick 補洞合格' : 'Native Tick 補洞未達准入',
        v.chart_use ? '已核驗尾列僅供事後完整成交圖' : ''].join(' '));
    return [c.label, c.readable, c.remaining, ...scopes, ...c.issues.map((i: Data) => i.reason)].filter(Boolean).join(' · ');
 }
 if (!r.validation_status) return '尚無資料判定';
 const labels = [r.validation_status === 'VALIDATED' ? '已通過範圍內驗證' : stateText(r.validation_status)];
 if (r.review_reason) labels.push(reasonText(r.review_reason));
 if (r.contract_verified === false || r.contract_verified === 0) labels.push('原月未證');
 if (r.source_completeness === 'UNKNOWN') labels.push('來源完整性未知');
 return labels.join(' · ');
}
function storedDates(s: Data) {
 const h = s.history;
 if (h?.earliest && h.latest) return `${h.earliest} – ${h.latest}`;
 return h?.initialized && !s.metadata_stale ? '尚無歷史資料' : unknown;
}
function budgetAmount(value: number | null | undefined) {
 if (value == null) return unknown;
 const mib = value / 1048576;
 return <span title={`${num(value)} 位元組`}>{mib > 0 && mib < 0.01 ? '< 0.01' : mib.toFixed(2)} MiB</span>;
}
function usageIssue(s: Data) {
 const q = s.historical_scheduler;
 return q?.traffic?.usage_reason ?? q?.blocking_reasons?.find((r: string) => r.startsWith('usage_') || r === 'quota_cycle_unverified' || r === 'history_usage_unqualified')
    ?? (s.usage_stale ? 'usage_stale' : !s.usage && !q?.traffic ? 'usage_unknown' : null);
}
function monthLabel(v: Data) {
 if (!v.contract_month) return '原月未證';
 return v.month_verified ? '已核對原月 ' + v.contract_month : '候選原月 ' + v.contract_month + ' 待證';
}
function nativeReference(v: Data) {
 if (v.native_context_match == null) return '原月逐列比對待證';
 if (!v.native_context_match) return '原月參考序列不符';
 return (v.native_context_qualified ? '全盤' : '片段') + '與原月參考逐列毫秒價量一致';
}
function ReviewNotes({ item }: { item: Data }) {
 const original = item.original, note = original && item.diagnostic;
 const sessions = (v?: string[]) => v ? v.map(labelText).join('、') || '無' : unknown;
 return <div className="review-notes">
  <div>原判定 <code>{item.status}</code> · {reasonText(item.boundary_reason ?? item.reason)} · 原隔離時間 {time(item.recorded_at)}</div>
  <div>請求識別碼 <code>{item.request_id}</code></div>
  <div>Manifest SHA256 <code>{item.manifest_sha256}</code></div>
  <div>來源 SHA256 <code>{item.source_sha256}</code></div>
  <div>Raw SHA256 <code>{item.raw_sha256}</code></div>
  {original && <>
   <div>原判定預期 {sessions(original.expected)} · 已觀測 {sessions(original.observed)}</div>
   <div>臺北首末筆 {original.times.join(' – ') || unknown}</div>
   <div title={original.calendar_sha256}>原盤曆 {original.calendar_version ?? unknown}</div>
   <div>已回應並發布 · {qualificationText(original)}</div>
  </>}
  {note ? <>
   {note.unassigned_count > 0 && <>
    <div>收盤例外 {num(note.unassigned_count)} 筆、{num(note.unassigned_volume)} 口未歸盤 · 每盤上限 {num(note.row_limit)} 筆 · 超量 {num(note.excess_count)} 筆</div>
    <div>最大偏移 {note.max_offset_ns == null ? unknown : '+' + note.max_offset_ns / 1e6 + ' ms'} · 超過 {note.time_limit_ns / 1e6} ms 共 {num(note.time_exceeded_count)} 筆</div>
    {note.time_exceeded_count > 0 && <div>超量與超時可能重疊，請勿相加。</div>}
    <details className="review-tails">
     <summary>查看未歸盤原始列（依來源順序，從 0 起）</summary>
     {note.unassigned_ticks.map((v: Data) => <div key={v.source_row} title={`原始時間戳 ${v.ts} ns`}>
       第 {num(v.source_row)} 列 · {v.local} · 成交價 {num(v.close)} · {num(v.volume)} 口 · +{v.offset_ns / 1e6} ms
     </div>)}
    </details>
   </>}
   {note.session_ranges.map((v: Data) => {
      const c = item.coverage.find((r: Data) => r.session === v.session);
      return <div key={v.session}>{labelText(v.session)} {num(v.rows)} 筆、{num(c.volume)} 口 · 原始列 {num(c.first_row)}–{num(c.last_row)}（從 0 起）<br/>{v.start} – {v.end}</div>;
   })}
   <div>核對後交易日 {note.mapped_day} · {note.paired_request_id ? '兩份合看' : '盤內觀測'} {sessions(note.mapped_sessions)}</div>
   {note.volume_difference && <div className="volume-note">當日成交量差異待證 · 夜盤 {num(note.volume_difference.night)} 口、日盤 {num(note.volume_difference.day)} 口<div>{note.volume_basis}</div></div>}
   {note.paired_request_id && <div>配對請求 {note.paired_request_id}</div>}
   <div>依據 {note.basis}</div>
  </> : item.boundary_reason && <div>補充診斷尚未取得，原判定待核對。</div>}
 </div>;
}
const reviewUses:Record<string,string> = {
 POST_SESSION_OBSERVED_EIGHT:'事後八欄，限已核對範圍',
 TRADE_OBSERVATION_WITHOUT_QUOTES:'只讀成交，買賣四欄全零',
 R1_CLOSE_REFERENCE:'R1 同來源末棒參考', MONTH_MATCHED_CLOSE:'同月期交所末棒核對',
 TMFL6_NIGHT_OHLCV:'TMFL6 夜盤分鐘', LOCAL_MINUTES_ONLY:'本機分鐘',
 LEGACY_FOUR_FIELDS_AND_MINUTES:'四欄與分鐘', KBARS_AND_NONCONFLICTING_FRAGMENTS:'分鐘及無衝突片段'
};
function ReviewItem({ item }: { item: Data }) {
 const c = item.current, note = item.diagnostic;
 const match = (value: boolean | null) => value == null ? '待證' : value ? '一致' : '不一致';
 return <article className="review-entry" data-request={item.request_id}>
  <div className="review-line">
   <div>
    <small>原查詢日 {item.day}</small>
    <strong>交易日 {c.mapped_day ?? unknown}</strong>
    <small>{item.contract} · {item.range.query} · {item.source}</small>
    {c.checked_at ? <small>最近核對 {time(c.checked_at)}</small> : c.decided_at && <small>最近裁決 {time(c.decided_at)}</small>}
   </div>
   <div>
    <strong className={'review-verdict ' + c.status}>{c.label}</strong>
    {note?.unassigned_count === 0 && <span>未歸盤 {num(note.unassigned_count)} 列、{num(note.unassigned_volume)} 口</span>}
    {c.issues.map((i: Data) => <div className="volume-note" key={i.id}>{i.reason}</div>)}
    {c.status === 'UNREVIEWED' && <span>{reasonText(item.boundary_reason ?? item.reason)}</span>}
   </div>
   <div>
    {c.post_session && <NightProof proof={c.post_session}/>}
    {c.scopes.map((v: Data) => <div className="review-brief" key={v.session}>
      <b>{labelText(v.session)} · {num(v.rows)} 列、{num(v.volume)} 口</b>
      <div>{v.readable}</div>
      {v.chart_use && <div data-chart-use={v.chart_use.purpose}>
       <strong>事後完整成交圖 · 已核驗 {v.chart_use.rows.length} 列 {num(v.chart_use.lots)} 口</strong>
       <div>末棒收 {num(v.chart_use.bar[3])}，量 {num(v.chart_use.bar[4])} 口。盤量 {num(v.chart_use.session_volume)} 口。</div>
       <small>僅供事後末棒，原始尾列仍隔離。不可用於即時訊號或原生補洞。</small>
      </div>}
      <small>{monthLabel(v)} · {nativeReference(v)} · {v.native_tick ? 'Native Tick 補洞合格' : 'Native Tick 補洞未達准入'}</small>
    </div>)}
    {c.readable && <div className="review-brief">
      <b>事後參考 · {c.readable}</b>
      {c.approved_uses?.map((v:Data) => <div className="limited-use" key={v.session}>
        已裁決 · {labelText(v.session)} · {reviewUses[v.use]}{v.month ? ' · '+v.month : ''}
      </div>)}
      {c.status==='WAITING_SOURCE' && <div>待補證據，未追加裁決</div>}
      {c.status==='AWAITING_APPLICATION' && <div>尚未套用裁決</div>}
      <div>{c.remaining}</div>
      <small>保留原判定，不推定全盤完整或原生補洞資格。</small>
    </div>}
    {!c.scopes.length && !c.readable && <span>可讀範圍待核對</span>}
   </div>
  </div>
  <details className="review-file">
   <summary>核對範圍、待補證據與原始紀錄</summary>
   {c.decided_at && <div>裁決時間 {time(c.decided_at)}（臺北）</div>}
   {c.issues.map((i: Data) => <div className="review-next" key={i.id}>
      <b>{i.reason}</b><div>待補證據 · {i.next}</div><small>問題識別碼 {i.id}</small>
   </div>)}
   <div className="review-scopes">{c.scopes.map((v: Data) => <section key={v.session}>
    <b>{v.mapped_day} {labelText(v.session)} · {v.trade_type}</b>
    <div>查詢日 {v.query_day} · 來源列 {num(v.first_row)}–{num(v.last_row)}（從 0 起）</div>
    <div>{v.start} – {v.end}</div>
    <div>觀測到成交 {num(v.observed_minutes)} 分鐘 · {num(v.rows)} 列、{num(v.volume)} 口</div>
    <div>Raw／Parquet 逐欄回讀{truth(v.raw_parquet_verified)}</div>
    <div>{monthLabel(v)} · {v.month_basis}</div>
    <div>整盤參考 {num(v.volume_reference_lots)} 口 · 總量{match(v.volume_match)} · {v.volume_basis}</div>
    <div>盤內與官方單式比對 · 同秒同價連續成交量{match(v.ordered_second_price_runs_match)} · 保留重數的價量序列{match(v.sequence_match)}</div>
    <div>{v.verification}</div>
    {v.chart_use && <div data-chart-contract={v.chart_use.contract}>
     <b>{v.chart_use.contract} · {v.chart_use.chart_version}</b>
     <div>來源列 {v.chart_use.rows.join('、')} · {v.chart_use.aggregation_version}</div>
     <div>事後末棒開高低收量 {v.chart_use.bar.join(' / ')}</div>
     <div>證據 {v.chart_use.study} · {v.chart_use.evidence_sha256}</div>
    </div>}
    <div>{nativeReference(v)} · {v.native_basis}</div>
    <div>來源完整性{v.source_completeness === 'UNKNOWN' ? '未知' : ' ' + v.source_completeness} · 全日完整性{v.full_day === 'NOT_PROVEN' ? '未證' : ' ' + v.full_day}</div>
    <div>{v.native_tick ? 'Native Tick 補洞合格' : 'Native Tick 補洞未達准入 · ' + v.native_missing.join('、')}</div>
   </section>)}</div>
   {c.decision_id && <div>限定用途裁決 <code>{c.decision_id}</code></div>}
   {c.approved_uses?.map((v:Data) => <p key={v.session}>{labelText(v.session)} · {v.start && v.end ? v.start+' 至 '+v.end+' · ':''}{num(v.minutes)} 分鐘
    {v.conflict_minutes > 0 && ' · 衝突 '+v.conflict_minutes+' 分鐘保留隔離'}
    {v.qualification_limit && ' · '+v.qualification_limit}
    <br/>範圍證據 <code>{v.evidence_sha256}</code></p>)}
   <b>原始紀錄與盤別依據</b>
   <ReviewNotes item={item}/>
  </details>
 </article>;
}
function ReviewList({ history }: { history: Data }) {
 const counts = history.summary.review_counts, hold = history.review_hold;
 return <Panel className="review-list" title="歷史資料審查" extra={<span className="muted">全庫 {num(counts.total)} 筆請求</span>}>
  <div className="metrics">
   <Metric label="尚未審查" value={num(counts.unreviewed)} detail={'個別 ' + num(counts.unreviewed_items) + ' 筆 · 全域 ' + num(counts.global_pending) + ' 筆'}/>
   <Metric label="已核對可讀範圍" value={num(counts.scope_checked)} detail={'待套用 '+num(counts.awaiting_application)+' 筆'}/>
   <Metric label="夜盤事後核驗" value={num(counts.night_post_session)} detail="本頁有序價量核對通過，與原裁決可重疊"/>
   <Metric label="限定用途已裁決" value={num(counts.limited_decisions)} detail={num(counts.approved_sessions)+' 個分盤用途，限事後參考'}/>
   <Metric label="未裁決待補證據" value={num(counts.awaiting_evidence)} detail="保留原始問題與隔離"/>
   <Metric label="綁定待核對" value={num(counts.binding_mismatch)}/>
   <Metric label="已修正" value={num(counts.corrected)}/>
   <Metric label="已裁決並維持隔離" value={num(counts.isolated)}/>
   <Metric label="原裁決待補證據" value={num(counts.waiting)}/>
  </div>
  <p className="footnote">已核對可讀範圍包括限定用途裁決、待套用及待補證據三類。其餘限制逐筆保留。全庫統計包含個別審查及全域未審，另有 {num(history.summary.reviewed_exception_days)} 日非阻擋例外。待證問題可與已裁決項目重疊，配對請求的共同問題只計一次。<br/>已核對的盤別中，原月未證 {num(counts.month_unverified_scopes)} 盤，Native Tick 補洞未達准入 {num(counts.native_unqualified_scopes)} 盤。</p>
  {counts.global_pending > 0 && <div className="notice review-hold">
   <b>全域待審 · {counts.global_day ?? unknown}</b>　{reasonText(hold.reason)}　{time(hold.at)}
   <div>參照請求 <code>{hold.reference}</code></div>
  </div>}
  <p className="footnote"><b>個別審查</b>　最近 32 筆、已核對範圍及原裁決。盤內觀測不代表全日完整，契約月份及用途資格僅適用所列範圍。</p>
  {history.item_reviews.map((item: Data) => <ReviewItem item={item} key={item.request_id}/>)}
 </Panel>;
}
function HistorySchedule({ s }: { s: Data }) {
 const q = s.historical_scheduler;
 if (!q?.policy) return <Panel title="歷史動態資格"><p>等待服務發布流量及排程判定。</p></Panel>;
 const traffic = q.traffic ?? {}, counts = q.query_counts ?? {}, issue = usageIssue(s);
 const last = q.last_request ?? {};
 const current = s.history?.item_reviews?.find((v: Data) => v.request_id === last.id)?.current;
 const describeWork = (w?: Data) => w ? [w.product, w.contract, w.date, w.session === 'day' ? '日盤' : w.session === 'night' ? '夜盤' : '整日', w.method].join(' · ') : unknown;
 return <><Panel title="歷史動態資格"><Fields rows={[
 ["執行狀態", reasonText(q.execution_state)],
 ["市場狀態", marketText(q.market_status)],
 ["缺口索引",q.incremental?.screen ? "索引 "+num(q.incremental.screen.indexed)+" · 已派送或未明 "+num(q.incremental.screen.attempted)+" · 日盤佐證不足 "+num(q.incremental.screen.unproven) : "待核對"],
 ["增量補齊",q.incremental ? "逐筆候選 "+num(q.incremental.qualified_scopes)+" · 分鐘候選 "+num(q.incremental.minute_plans)+" · 防重送及冷卻後 "+num(q.incremental.after_defence)+"（仍須核對預算及運行條件）" : "待核對"],
 ["歷史排程整體阻擋", reasonList(q.blocking_reasons?.filter((code: string) =>
    code !== 'queue_not_drained_or_unsafe' || !q.dispatch_resources?.writer_healthy ||
    q.dispatch_resources.queue_depth !== 0 || q.dispatch_resources.writer_inflight !== 0 ||
    !q.blocking_reasons.some((v: string) => ['history_archive_inflight','history_coverage_inflight','history_owner_busy'].includes(v))), '無已觀測阻擋')],
 ["目前本機資源資格", q.dispatch_resources ? reasonList(q.dispatch_resources.reasons, '本機資源核對通過') : unknown],
 ["資源取樣時間", time(q.dispatch_resources?.sampled_at)],
 ["最近請求", last.id ? last.day + ' · ' + last.id : unknown],
 ["請求狀態", last.state === 'INFLIGHT' ? stateText(q.last_request_phase) : requestText(last)],
 ["發布狀態", last.publication_state ? stateText(last.publication_state) : '無發布收據'],
 ["資料資格", qualificationText({ ...last, current }, s.history?.review_hold)],
 ["請求異常", current?.post_session ? '保留原逐筆待審，事後分鐘已核驗' : q.last_request_reason ? reasonText(q.last_request_reason) : '無記錄'],
 ["派送前最後守門", q.last_dispatch_resources ? reasonList(q.last_dispatch_resources.reasons, '本機資源核對通過') : '無當次取樣收據'],
 ["派送前取樣時間", time(q.last_dispatch_resources?.sampled_at)],
 ["派送前 Writer 實測", q.last_dispatch_resources ? `佇列 ${num(q.last_dispatch_resources.queue_depth)} · 寫入中 ${num(q.last_dispatch_resources.writer_inflight)} · 最舊等待 ${num(q.last_dispatch_resources.oldest_pending_ms)} ms` : unknown],
 ["正在處理", describeWork(q.current_work)],
 ["下一筆工作", describeWork(q.next_candidate)],
 ["待處理工作", num(q.queued_jobs)],
 ["MTX 歷史", q.mtx_history ? `已下載 ${num(q.mtx_history.saved_days)} / ${num(q.mtx_history.target_days)} 日 · 待核對 ${num(q.mtx_history.partial_days)} 日 · 沒有取得 ${num(q.mtx_history.failed_days)} 日` : "未啟用"],
 ["MTX 更早的歷史", q.mtx_history?.older ? `已下載 ${num(q.mtx_history.older.saved_days)} 日 · 待核對 ${num(q.mtx_history.older.partial_days)} 日 · 沒有取得 ${num(q.mtx_history.older.failed_days)} 日 · 沒有成交視為休市 ${num(q.mtx_history.older.closed_days)} 日 · ${q.mtx_history.older.finished ? "已到永豐最早的日期" : "下一日 " + q.mtx_history.older.next_day}` : "未啟用"],
 ["最近發布", time(q.last_successful_request_at)],
 ["最近發布的資料資格", q.last_publication_status ? stateText(q.last_publication_status) : unknown],
 ["最近驗證合格資料的下載時間", time(q.last_validated_download_at)],
 ["已保存歷史日期", storedDates(s)],
 ["缺口掃描", q.scan_pending ? '掃描中或等待背景資源' : q.scan_error ? reasonText(q.scan_error) : '依覆蓋索引'],
 ["判定時間", time(q.observed_at)]
 ]}/></Panel>
 <div className="two-col"><Panel title="券商流量"><Fields rows={[
 ["排程採用的觀測時間", time(traffic.observed_at)],
 ["流量觀測狀態", issue ? reasonText(issue) : q.traffic ? '有效' : unknown],
 ["當日流量上限", budgetAmount(traffic.limit_bytes)],
 ["已用流量", budgetAmount(traffic.used_bytes)],
 ["券商實測剩餘", budgetAmount(traffic.remaining_bytes)],
 ["本週期流量使用率", typeof traffic.percent_used === 'number' ? `${traffic.percent_used.toFixed(2)}%` : unknown],
 ["安全保留（上限 10%）", budgetAmount(traffic.reserve_bytes)],
 ["扣除安全保留後", budgetAmount(traffic.available_bytes)],
 ["在途預留", budgetAmount(traffic.inflight_bytes)],
 ["派送結果未明暫扣", budgetAmount(traffic.unknown_bytes)],
 ["等待用量觀測暫扣", budgetAmount(traffic.observing_bytes)],
 ["目前可派送預算", issue ? '暫停派送，等待有效用量' : <strong>{budgetAmount(traffic.dispatchable_bytes)}</strong>],
 ["下一筆預估成本", budgetAmount(q.next_estimated_cost_bytes)],
 ["本週期已解除暫扣", <>{budgetAmount(traffic.released_bytes)}{traffic.released_requests != null && ` · ${num(traffic.released_requests)} 筆`}</>],
 ["最近請求前後的帳戶流量差", bytes(q.last_usage_delta_bytes)]
 ]}/><p className="fine">依用量政策解除的估值僅供查閱，不再占用預算。帳戶用量可能延後反映或包含其他程式的消耗，無法據此證實逐筆結算。</p></Panel>
 <Panel title="查詢次數"><Fields rows={[
 ["本週期本機準備", num(counts.local_preparations)],
 ["本週期確認未派送", num(counts.not_dispatched)],
 ["本週期已觀測進入 SDK", num(counts.sdk_entries_observed)],
 ["已保留派送、SDK 進入未證", num(counts.fences_without_entry_proof)],
 ["本週期歷史請求（保守計數）", num(counts.history_requests)],
 ["近 10 秒行情類請求", `${num(counts.quote_requests_10s)} / ${num(counts.quote_limit_10s)}`],
 ["盤中 ticks 已用／上限", `${num(counts.market_requests?.ticks)} / ${num(counts.market_limits?.ticks)}`],
 ["盤中 kbars 已用／上限", `${num(counts.market_requests?.kbars)} / ${num(counts.market_limits?.kbars)}`],
 ["預期額度重置", time(q.next_expected_quota_reset)]
 ]}/><p className="fine">同一官方交易日的日夜盤保守合計。顯示 Collector 自身的派送紀錄。</p></Panel></div></>;
}
function LongTermStatus({ s }: { s: Data }) {
 const p = s.operation_policy ?? {}, r = s.session_recovery ?? {};
 return <Panel title="運行政策與恢復"><Fields rows={[
 ["模式", p.mode === 'long_term' ? '長期運行：有效至撤銷或重要政策變更' : '有限會期'],
 ["政策狀態", <Badge value={p.state}/>], ["授權版本", p.PolicyId ? `${p.PolicyId} / v${p.PolicyVersion}` : '有限會期授權'],
 ["需要人工介入", p.state === 'REQUIRES_OPERATOR' ? reasonText(p.reason) : s.state === 'STOP_BLOCKED' ? '停止受阻：保留原連線，請勿強制結束' : '依即時健康狀態核對'],
 ["本次連線恢復", stateText(r.state)], ["失效審核筆數", num(r.decisions_this_start)],
 ["使用者主動重啟", truth(p.user_initiated_restart)], ["自動重新登入", '禁止']
 ]}/></Panel>;
}
function CalendarPage({ s }: { s: Data }) {
 const c = s.calendar_manager ?? {};
 return <><div className="page-title"><div><span className="eyebrow">交易日曆</span><h1>交易日曆與開盤確認</h1><p>已保存的日曆只當作預測。當天是否開盤，以永豐的即時成交和整日歷史資料確認，不再連線期交所。</p></div><Badge value={c.state}/></div>
 <Panel title="目前有效盤曆"><Fields rows={[
 ["版本", c.version], ["盤曆 SHA-256", c.calendar_sha256], ["覆蓋起訖", `${time(c.coverage_start)} – ${time(c.coverage_end)}`],
 ["目前具備盤曆資格", truth(c.currently_covered)], ["七日內即將到期", truth(c.expires_within_7days)],
 ["最後切換", time(c.last_update)],
 ["更新錯誤", c.error ? reasonText(c.error) : '無已觀測錯誤'], ["最近的日盤", (c.days ?? []).map((d: Data) => `${d.day} ${({OPEN: '有開盤', CLOSED: '休市', UNKNOWN: '尚未確認'} as Data)[d.verdict]}`).join('、') || '尚未確認'],
 ["解析版本", c.parser_version ?? unknown], ["未解析公告", c.unresolved_notices?.map((n: Data) => n.title).join(' / ') || '無已觀測未解析公告']
 ]}/><p className="footnote">即時與歷史都沒有成交才判定休市；斷線或查詢失敗時維持尚未確認。安全切換不重登入。歷史請求保存實際盤曆 SHA-256；原始事件盤曆版本亦與其雜湊綁定。公告需人工處理時不自動清除保守阻擋。</p></Panel><Panel title="實際官方來源與檔案雜湊"><div className="table-scroll"><table><thead><tr><th>來源</th><th>取得時間</th><th>SHA256</th></tr></thead><tbody>{(c.sources??[]).map((x:Data)=><tr key={x.sha256+x.name}><td><a href={x.url} target="_blank" rel="noreferrer">{sourceText(x.name)}</a></td><td>{time(x.fetched_at)}</td><td><code>{x.sha256}</code></td></tr>)}</tbody></table></div></Panel></>;
}
function LongTermStorage({ s }: { s: Data }) {
 const st=s.storage??{}, x=st.latest??{}, cap=st.long_term_capacity??{}, a=s.archive_status??{}, r=a.retention??{};
 if(st.capacity_mode!=='long_term') return null;
 return <Panel title="長期工作容量與完整資料庫封存"><Fields rows={[
 ["Ｃ槽工作容量", bytes(x.C_work_bytes)], ["Ｃ槽活動資料庫與預寫日誌", bytes(s.health?.capture?.DatabaseAndWalBytes)],
 ["活動庫容量證據新鮮", truth(st.C_work_tracking?.active_capacity_evidence_fresh)],
 ["活動庫容量取樣距今", num(st.C_work_tracking?.active_capacity_sample_age_ms) + ' ms'],
 ["活動庫容量安全", truth(st.C_work_tracking?.active_capacity_safe)],
 ["安全停止原因", st.stop_required ? reasonText(st.reason) : '未觸發容量監督停止'],
 ["Ｃ槽待封存容量", bytes(a.pending_source_bytes)], ["Ｄ槽即時行情封存", bytes(x.D_archive_bytes)], ["Ｄ槽歷史資料", bytes(x.D_history_bytes)],
 ["全部累計保留", bytes(x.total_bytes)], ["Ｃ槽工作高／低水位", `${bytes(cap.C_work_high_bytes)} / ${bytes(cap.C_work_low_bytes)}`],
 ["Ｃ／Ｄ槽保留空間", `${bytes(cap.C_minimum_free_bytes)} / ${bytes(cap.D_minimum_free_bytes)}`],
 ["封存狀態", stateText(a.state)], ["封存進度", a.progress ? `${stateText(a.progress.phase)} · ${bytes(a.progress.bytes)} / ${bytes(a.progress.source_bytes)}` : '目前無工作'],
 ["封存失敗", a.failed?.length ? a.failed.map((f: Data) => `${f.run_id}：${reasonText(f.reason)}（${bytes(f.source_bytes)}）`).join('\n') : a.failed ? '沒有' : '尚未取得'],
 ["最近完整性驗證", time(a.last_verification?.VerifiedAt)], ["完整資料庫逐位元還原", truth(a.last_verification?.ExactSQLiteBytesRestored)],
 ["留存政策已核准", truth(r.policy_approved)], ["自動封存啟用", truth(r.archive_enabled)], ["Ｃ槽副本釋放已核准", truth(r.C_release_approved)],
 ["已核對來源", num(r.scan?.checked)], ["最新副本保留", num(r.scan?.protected)], ["釋放授權範圍外", num(r.scan?.out_of_scope)],
 ["目前有合格釋放來源", truth(r.eligible)], ["留存／工作狀態", stateText(r.state)], ["釋放阻擋", r.reason ? reasonText(r.reason) : '仍須核對水位、年齡、最近庫保留及完整驗證。']
 ]}/><p className="footnote">Ｄ槽研究資料預設永久保留；累計24／32GiB不是長期資料停止門檻。水位與剩餘量均非絕對硬限制。events.jsonl.gz不作為完整資料庫備份。</p></Panel>;
}
function SystemDetail({ s }: {
    s: Data;
}) {
    const c = s.counters ?? {}, h = s.health ?? {}, cap = h.capture ?? {}, last = s.storage?.latest;
    return <>
 <div className="page-title"><div><span className="eyebrow">完整欄位</span><h1>系統明細</h1><p>政策、排程資格、會期身分與計數。平常不需要看這一頁。</p></div><span className="timezone">臺北時間 · UTC+8</span></div>
 <LongTermStatus s={s}/><HistorySchedule s={s}/>
 <Panel title="長期運行"><Fields rows={[["即時收集", <Badge value={s.state}/>], ["背景工作", h.background_work_paused ? '背景工作暫停' : '依排程資格執行'], ["自動恢復", <Badge value={h.recovery_watchdog?.state}/>], ["恢復原因", h.recovery_watchdog?.reason ? reasonText(h.recovery_watchdog.reason) : unknown], ["停止原因", h.stop_reason ? reasonText(h.stop_reason) : unknown]]}/></Panel>
 <div className="metrics"><Metric label="已接收" value={num(c.received)} detail="包含包含所有收集事件"/><Metric label="已接受" value={num(c.accepted)} detail="進入持久化處理範圍"/><Metric label="已持久化" value={num(c.persisted)} detail="已提交至資料庫"/><Metric label="待處理佇列深度" value={num(cap.QueueDepth)} detail={`丟棄 ${num(cap.DroppedEvents)} · 溢位 ${num(cap.QueueOverflow)}`}/></div>
 <div className="two-col"><Panel title="收集狀態" extra={<Badge value={s.state}/>}><Fields rows={[["券商連線", <Badge value={h.session_state}/>], ["實際連線數 / 上限", `${num(s.usage?.connections)} / 5`], ["目前官方時段", h.current_official_session ? `${h.current_official_session.trading_date} · ${labelText(h.current_official_session.kind)}` : '目前無已知盤中時段；不推定故障'], ["資料寫入", <Badge value={cap.WriterAlive === true ? 'HEALTHY' : cap.WriterAlive === false ? 'FAILED' : null}/>], ["行情保存錯誤", num(cap.CaptureErrors)], ["資料守恆", cap.AcceptedConservationValid === true && cap.ReceivedConservationValid === true ? '本機計數守恆；不代表來源完整' : '尚未驗證'], ["行情保存完整資格", truth(cap.DataQualificationValid)]]}/></Panel>
 <Panel title="歷史與容量" extra={<Badge type="reason" value={h.history_reason ?? 'WAITING'}/>}><Fields rows={[["下一候選日", s.history?.plan?.jobs?.[0]?.day], ["最早預估請求", s.historical_scheduler?.earliest_estimated_request_time ? `${time(s.historical_scheduler.earliest_estimated_request_time)}（有條件）` : '未知：見動態資格'], ["API 剩餘", bytes(s.usage?.remaining_bytes)], ["C 槽剩餘", bytes(last?.C_free_bytes)], ["D 槽剩餘", bytes(last?.D_free_bytes)], ["受監督累計", bytes(last?.total_bytes)], ["內建監督", <Badge value={s.storage?.status}/>]]}/></Panel></div>
 <Panel title="即時通道接收" extra={<span className="muted">訂閱、接收與保存分別判定</span>}><Channels rows={s.live}/></Panel>
 <div className="two-col"><Panel title="每秒事件量"><Trend values={(s.series ?? []).map((x: Data) => x.rate)} label="接收速率" unit=" 筆／秒"/></Panel><Panel title="待處理佇列趨勢"><Trend values={(s.series ?? []).map((x: Data) => x.queue)} label="待處理事件"/></Panel></div>
 <Panel title="會期身分"><Fields rows={[["收集器版本", s.version], ["會期識別碼", <code>{s.run_id}</code>], ["啟動識別碼", <code>{s.boot_id}</code>], ["程序識別碼", num(s.pid)], ["啟動時間", time(s.started_at)], ["累計運行時間", s.started_at ? `${num(Math.floor((Date.now() - new Date(s.started_at).getTime()) / 1000))} 秒` : unknown], ["授權至", s.operation_policy?.mode === 'long_term' ? '使用者撤銷或重要政策變更' : time(s.valid_until)], ["來源 SHA-256", <code className="sha">{s.source_sha256 ?? unknown}</code>]]}/></Panel>
 </>;
}
function Live({ s }: {
    s: Data;
}) { const cap = s.health?.capture ?? {}; return <><div className="page-title"><div><span className="eyebrow">即時通道</span><h1>即時資料收集</h1><p>保留每筆成交，不收集五檔。此頁不提供交易訊號。</p></div><Badge value={s.health?.session_state}/></div><div className="notice">訂閱呼叫返回 ≠ 券商確認 ≠ 實際非試撮接收 ≠ 完整持久化。休市期間零行情不視為故障。</div><Panel title="TMF · TX · MTX"><Channels rows={s.live}/></Panel><div className="three-col"><Panel title="每秒接收"><Trend values={(s.series ?? []).map((x: Data) => x.rate)} label="事件 / 秒"/></Panel><Panel title="待處理佇列深度"><Trend values={(s.series ?? []).map((x: Data) => x.queue)} label="等待事件"/></Panel><Panel title="已接受與已保存的差額"><Trend values={(s.series ?? []).map((x: Data) => x.difference)} label="尚待提交"/></Panel></div><Panel title="商品事件分布"><div className="distribution">{['TMF', 'TX', 'MTX'].map(p => { const rows = (s.live ?? []).filter((x: Data) => x.product === p); const known = rows.every((r: Data) => typeof r.events_this_run === 'number'); return <Metric key={p} label={p} value={known ? num(rows.reduce((n: number, r: Data) => n + r.events_this_run, 0)) : unknown}/>; })}</div></Panel><Panel title="資料寫入與完整性"><Fields rows={[["寫入中的事件", num(cap.WriterInFlight)], ["待處理佇列上限", num(cap.QueueCapacity)], ["接收守恆", truth(cap.ReceivedConservationValid)], ["接受守恆", truth(cap.AcceptedConservationValid)], ["恢復涵蓋範圍未知", truth(cap.RecoveryCoverageUnknown)], ["最近錯誤", cap.LastErrorType ? reasonText(cap.LastErrorType) : "無已觀測錯誤"], ["各通道保存與缺口", '尚未取得：原系統只有全域提交計數；未讀取原始行情推算']]}/></Panel></>; }
const methodNames: Record<string,string> = {
    TAIFEX_MATCH:'期交所同月價量核對', TAIFEX_VERIFIED_B:'期交所同月核對 · B 末棒',
    KBARS_ONLY:'永豐原生 Kbars', KBARS_LEGACY4:'永豐 Kbars 與舊四欄核對',
    R1_MATCHED_EDGE_REFERENCE:'R1 原生 Kbars 尾量核對', R1_OBSERVED:'R1 盤內觀測',
    SHIOAJI_KBARS:'永豐 Kbars 分鐘', LOCAL_R1_SQL:'既存 R1 分鐘', NIGHT16_REVIEW:'夜盤分鐘參考',
    EXACT_MONTH_NIGHT_MATCH:'同月夜盤核對', TMFL6_KBARS_SHORT:'TMFL6 到期短盤分鐘'
};
function RepairDetail({item}: {item:Data}) {
    const [part, setPart] = useState(''), [result, setResult] = useState<Data|null>(null), [error,setError] = useState('');
    useEffect(()=>{
        if (!part) return;
        const a=new AbortController();
        get('/api/history/minutes/'+item.day+'?session='+part,a.signal).then(x=>{
            if(a.signal.aborted)return;
            const binding=item.sessions[part];
            if(x.request_id!==binding.request_id || x.scope?.session!==part || x.scope?.digest!==binding.manifest_sha256)
                throw Error('scope_changed');
            setResult({...x,rows:x.rows.map((r:any)=>Array.isArray(r)?r:[r.start,r.open,r.high,r.low,r.close,r.volume])});
        }).catch(e=>{if(!a.signal.aborted)setError(errorText(e));});
        return ()=>a.abort();
    },[part,item]);
    return <div className="repair53">
      <strong>{item.day} · TMFR1 事後分鐘</strong>
      <p>{item.post_release?'以下為原有參考資料，請勿與修復版重複計量。':item.status==='FAILED'?'八欄回應時間倒退，逐筆未發布。分鐘使用獨立原生 Kbars。':'各盤可用範圍依下列核對結果。'}
        僅供事後查閱，不作即時、因果回放、原生逐筆替補或五檔。原始請求與下列參考資料不可相加。</p>
      <div className="repair-parts">{['night','day'].map(k=>{
        const v=item.sessions[k]; if(!v)return null;
        return <div key={k} className="repair-part">
            <b>{k==='day'?'日盤':'夜盤'} · {num(v.minutes)} 根 · {num(v.lots)} 口</b>　{methodNames[v.method]}
            <div>{v.start.substring(0,16).replace('T',' ')} 至 {v.end.substring(0,16).replace('T',' ')}（臺北） · {v.month?'核對月份 '+v.month:'原月未證'}{v.short_candidate?' · 候選短盤':''}</div>
            <div>原查詢 {v.query_day} · {v.observation_mode==='NO_TICKS'?'僅分鐘，無逐筆':v.observation==='legacy4'?'四欄片段':'逐筆限觀測範圍'} · {v.valid_both>0?'雙側報價觀測 '+num(v.valid_both)+' 筆':'無有效雙側報價'} · 待證 {num(v.needs)} 段</div>
            {v.limit==='hold_13:30:00.003_1lot' && <div>13:30:00.003 的 1 口保留隔離。</div>}
            {v.limit==='edge_unproven' && <div>尾列待證，未視為完整成交。</div>}
            {v.limit.startsWith('lots_unexplained_') && <div>同月成交量差 {v.limit.split('_').pop()} 口待證。</div>}
            {v.edge_rows>0 && <div>末棒已含尾列 {num(v.edge_rows)} 筆、{num(v.edge_lots)} 口。原列仍隔離。</div>}
            {v.missing>0 && <div>無觀測標籤 {num(v.missing)} 個，未補造零量棒。</div>}
            {v.observation==='legacy4' && <div>舊四欄成交 {num(v.observed_rows)} 筆，來源日 {v.source_day}，無報價。</div>}
            {v.observation==='nonconflicting8' && <div>無衝突八欄 {num(v.observed_rows)} 筆，隔離 {num(v.conflicts)} 個衝突分鐘。報價僅限保留片段。</div>}
            {v.order_reference && <div>
              <div>原請求時間倒退 {num(v.order_reference.reversals)} 次。此盤無衝突 {num(v.order_reference.observed_8)} 分鐘。</div>
              <div>事後價量參考另含兩段一致 {num(v.order_reference.agreed_trades)} 分鐘、僅一段符合分鐘線 {num(v.order_reference.one_bar_match)} 分鐘，共 {num(v.order_reference.extra_reference_rows)} 列，不提供衝突報價。</div>
              <div>僅有分鐘線 {num(v.order_reference.minute_only)} 分鐘 · 無觀測 {num(v.order_reference.no_observations)} 分鐘。<a href={`/api/history/observations/${item.day}?session=${k}&view=trade-reference&limit=100`} target="_blank" rel="noreferrer">查看合併價量參考（前 100 列）</a></div>
            </div>}
            {v.independent_delta!=null && <div>202610 單式成交比 R1 多 {num(v.independent_delta)} 口，獨立列示，差異待證。</div>}
            <div className="tools"><button aria-pressed={part===k} onClick={()=>{setResult(null);setError('');setPart(part===k?'':k)}}>{part===k?'收起':'查看'}{k==='day'?'日盤':'夜盤'}末棒</button>
            <a href={'/api/history/minutes/'+item.day+'?session='+k} target="_blank" rel="noreferrer">分鐘與來源</a>
            {v.observation && <a href={'/api/history/observations/'+item.day+'?session='+k} target="_blank" rel="noreferrer">逐筆片段（分頁）</a>}</div>
        </div>
      })}</div>
      {part && !result && <p role="status">{error || '讀取分鐘中…'}</p>}
      {result && <div className="table-wrap"><table><caption>{part==='day'?'日盤':'夜盤'} · 最後 5 根有觀測的分鐘（起始標籤）</caption><thead><tr>{['臺北時間','開','高','低','收','量'].map(t=><th key={t}>{t}</th>)}</tr></thead>
          <tbody>{result.rows.slice(-5).map((r:any[])=><tr key={r[0]}><td>{r[0].slice(0,16).replace('T',' ')}</td>{r.slice(1).map((n:number,i:number)=><td key={i}>{num(n)}</td>)}</tr>)}</tbody>
      </table></div>}
      <details><summary>請求與來源版本</summary>{item.sources.map((s:Data)=><div key={s.request_id}>{s.query_day} · {s.status} · 原未歸盤 {num(s.unassigned)} 筆、{num(s.unassigned_lots)} 口<br/><code>{s.request_id}<br/>{s.manifest_sha256}</code></div>)}<code>{item.version}</code></details>
    </div>;
}
function RepairSummary({info,select}:{info:Data,select:(day:string)=>void}) {
    const [kind,setKind]=useState('all');
    const dates:string[]=kind==='all'?info.dates:info[kind];
    return <Panel title="事後分鐘修補" extra={<span>{num(info.dates.length)} 日 · {num(info.sessions)} 盤</span>}>
        <p>共 {num(info.minutes)} 根，其中修補 {num(info.added_minutes)} 根（含既有成果）。原請求 {num(info.requests)} 筆，時間倒退 {num(info.reversals.length)} 日。</p>
        <p>有雙側報價觀測 {num(info.two_sided_sessions)} 盤。待證 {num(info.proof_ranges)} 段，須經獨立缺口核對才可排程。末棒另核對 {num(info.edge_rows)} 筆、{num(info.edge_lots)} 口。保留 {num(info.conflict_minutes)} 個逐筆衝突分鐘與 {num(info.missing)} 個無觀測標籤。</p>
        <div className="tools"><select aria-label="修補資料" value={kind} onChange={e=>setKind(e.target.value)}>
         <option value="all">全部修補日期</option><option value="legacy_nights">舊四欄夜盤</option><option value="minute_only">夜盤僅分鐘</option><option value="proof_dates">仍需證據</option><option value="reversals">時間倒退</option>
        </select><select aria-label="查看修補日期" value="" onChange={e=>{if(e.target.value)select(e.target.value)}}>
         <option value="">選擇交易日（{dates.length} 日）</option>{dates.map(d=><option key={d}>{d}</option>)}</select></div>
        <p className="footnote">修補只供事後查閱。逐筆、報價及全日完整性另行判定，原派送狀態不變。</p>
    </Panel>
}
function LocalEvidence({ item }: { item: Data }) {
    if (item.native_tick === 'ORDER_CONFLICT') return <div className="notice">
      <b>舊四欄有時間倒退，尚無符合本次來源的修補</b>
      <p>第 {item.previous_row} 列 {item.previous} → 第 {item.row} 列 {item.current}</p>
      {Object.entries(item.overlap).map(([k, v]: [string, any]) => <p key={k}>{k==='night'?'夜盤':'日盤'}重疊 {num(v.minutes)} 分鐘，其中 {num(v.different_tick_sequences)} 分鐘的逐筆序列不同。</p>)}
      <p>不合併重疊成交或推算分鐘。原生逐筆順序待證，舊檔沒有報價欄。</p>
    </div>;
    return <div className="notice"><b>夜盤 1 分 K · TMFR1 本機事後參考</b>
      <p>{num(item.minutes)} 根，含 {num(item.zero)} 根原檔零量，共 {num(item.volume)} 口。
        <a href={'/api/history/minutes/'+item.day} target="_blank" rel="noreferrer">讀取分鐘與來源行號（JSON）</a></p>
      <p>整盤來源為{item.origin==='SHIOAJI_KBARS'?'本機永豐 Kbars（結束標籤轉為起始時間）':'本機 R1 分鐘檔（原生 Kbars 缺標籤或同標籤衝突）'}。</p>
      <p>兩來源價量一致 {num(item.comparison.ohlcv_match)} 根，僅量差 {num(item.comparison.volume_only_diff)} 根，價格有差 {num(item.comparison.price_diff)} 根，原生標籤衝突 {num(item.comparison.conflicting)} 根、缺少 {num(item.comparison.no_label)} 根。</p>
      <p>夜盤原生逐筆及報價均未觀測，實體月份未證。分鐘不計入逐筆或整盤完整性。</p>
      <p>日盤報價{item.day_quote==='TWO_SIDED_OBSERVED'?'曾觀測雙邊':item.day_quote==='ONE_SIDED_ONLY'?'只見單邊':'欄位全零'}。</p>
    </div>;
}

const nightWait: Record<string,string> = {
    PENDING_INDEX:'等待缺口索引', night_plan_unverified:'查詢條件未通過核對', night_live_totals_missing:'沒有即時收件可核對', night_live_source_unread:'有即時收件檔尚未讀完，暫不查詢', night_history_total_unverified:'原月夜盤已發布，總口數未核對', night_total_unverified:'已下載整夜逐筆，總口數未核對', night_history_settling:'收盤後等 20 分鐘再查',
    night_source_binding_changed:'原發布綁定已變更', night_already_attempted:'已有派送紀錄，禁止重送',
    night_calendar_mismatch:'盤曆不符', waiting_history_eligibility:'待時段、預算及合約資格',
    night_post_session_verified:'限事後分鐘與秒級價量', verified_closed_night_history:'原月夜盤已發布', gap_coverage_review_required:'補查結果待核對'
};

function SessionQuality({ row }: {row:Data}) {
    return <div className="scope-grid">{['night','day'].map(kind=>{
        const q=row.session_quality?.[kind];
        if(!q) return null;
        return <section key={kind}>
            <strong>{kind==='night'?'夜盤':'日盤'} {q.month??''}</strong>
            {q.coverage==='BINDING_CHANGED'?<p>來源或盤曆異動，資格待核</p>:<>
            <p>R1 {num(q.rows)} 列 · 成交分鐘 {num(q.observed)} / {num(q.slots)}</p>
            <p>{q.coverage==='TAIFEX_OUTRIGHT_SECONDS'?'期交所秒級成交可讀 · ':''}原月逐筆{q.native==='VERIFIED_CLOSED_NIGHT'?'已核驗（限該夜盤）':'完整性未證'}</p>
            {!!q.confirmed?.length && <p>原月單式零成交已核驗 {q.confirmed.length} 分鐘（不補棒）</p>}
            {!!q.unproven?.length && <p>尚待獨立證據 · {q.unproven.join('、')}</p>}
            {q.repair && <p>{q.contract} · {nightWait[q.repair]??q.repair} {q.attempt?.reason ? reasonText(q.attempt.reason) : ''}</p>}
            <small>R1 來源 {q.source_date} · {q.request}</small>
            </>}
        </section>;
    })}</div>;
}

function DateDetail({ day, select }: {
    day: string;
    select: (day: string) => void;
}) {
    const [value, setValue] = useState<Data | null>(null), [error, setError] = useState('');
    useEffect(() => { const a = new AbortController(); setValue(null); setError(''); get('/api/history/dates/' + day, a.signal).then(setValue).catch(e => { if (e.name !== 'AbortError')
        setError(errorText(e)); }); return () => a.abort(); }, [day]);
    const row = value?.row;
    return <Panel title={`${day} · 日期詳細資料`} extra={<Badge type="coverage" value={row?.state}/>}>
 {row?.post_session_nights?.map((v:Data)=><section key={v.request_id}><strong>{v.scope.contract} · {v.scope.month}</strong><NightProof proof={v}/></section>)}
 {row?.session_quality && <SessionQuality row={row}/>}
 {row?.raw_eight && <p className="notice acquisition">{row.processed_eight?'已取得八欄 · 已發布並完成處理':row.raw_only?'已取得八欄 · 僅原始檔，逐筆未發布':row.pending_eight?'已取得八欄 · 已發布，仍待核對':'已取得八欄 · 依各來源資格使用'}{row.resolved_partial?'。原判已處理，原始紀錄保留於稽核。':''}</p>}
 {row?.mapped_to && <div className="notice review-redirect">
   此日休市。原查詢的夜盤僅計入 {row.mapped_to}。
   <button onClick={() => select(row.mapped_to)}>查看 {row.mapped_to} 交易日</button>
 </div>}
 {row?.joined_night && <div className="repair53" data-joined={row.joined_night.request_id}>
   <strong>夜盤由整夜查詢補齊</strong>
   <div>當日查詢的回應不含夜盤。夜盤另以 {row.joined_night.contract} 整夜查詢取得，{num(row.joined_night.rows)} 列 · {num(row.joined_night.lots)} 口 · {num(row.joined_night.minutes)} 分鐘{row.joined_night.total_verified === false ? '，總口數未核對' : ''}。</div>
   <small>兩次查詢分開保存。收盤後未歸盤的成交維持隔離。</small>
 </div>}
 {row?.processed_release && <div className="repair53" data-release={row.processed_release.version}>
   <strong>{row.processed_release.label}</strong>
   <div>{row.processed_release.remaining}</div>
   {['night','day'].map(k=>{
     const p=row.processed_release.sessions[k];
     return <p key={k}>{labelText(k)} · {num(p.rows)} 列 · {num(p.lots)} 口 · {num(p.minutes)} 分鐘
       {p.excluded_or_absent.length>0 && ' · 隔離或無觀測 '+p.excluded_or_absent.join('、')}
       {' '}<a href={'/api/history/observations/'+day+'?view=processed-eight&session='+k} target="_blank" rel="noreferrer">讀取事後八欄（分頁）</a></p>
   })}
   <small>原始判定 {row.processed_release.original} 仍保留。禁與原始檔或其他版本相加，不證明全日完整、原月、報價有效或原生補洞資格。</small>
 </div>}
 {row?.repair && <RepairDetail key={day} item={row.repair}/>}
 {row?.local_evidence && !row.repair && <LocalEvidence item={row.local_evidence}/>}
 {row?.review_status && <div className="notice review-summary">
    <b>{row.review_status}</b>
    {['night','day'].map(k => <span key={k}>{labelText(k)} {num(row.sessions[k].declared_rows)} 筆、{num(row.sessions[k].volume)} 口</span>)}
    <span>僅計盤內觀測，未證實全日完整。</span>
 </div>}
 {error ? <p className="error">{error}</p> : !value ? <p className="empty">載入中繼資料…</p> : !row ? <p className="empty">盤曆／來源中繼資料無此日期。未讀取原始檔或 Parquet。</p> : <>{row.review && <div className="notice">收盤例外已審核。保留原時間戳及用途限制，其他歷史工作可繼續。</div>}{!row.mapped_to && row.sources.length === 0 && <p className="empty">{row.state==='not_due'?'交易日尚未結束，不列為缺少成交觀測。':'已知官方交易日，尚無成交資料觀測。'}</p>}{row.sources.map((x: Data, i: number) => { const m = x.manifest, q = m.QuoteQuality?.Metrics ?? m.QuoteQuality ?? {}; const manifest = <><h3>{x.status==='FAILED'?'原始回應（未發布）':'原始紀錄'} · {x.generation==='hist_v2'?'新版格式':coverageText(x.generation)} <Badge value={x.status}/></h3><Fields rows={[[x.item_review ? "原查詢日期" : "官方交易日", x.item_review?.day ?? day], ["欄位規格版本", m.SchemaVersion], ["逐筆成交列數（可能重疊）", num(m.RowCount)], [x.item_review?.diagnostic ? "原始清單盤別（校正前）" : "日／夜盤列數", m.SessionRows ? Object.entries(m.SessionRows).map(([k, v]) => `${sessionCountLabel(k)} · ${num(v)}`).join(' · ') : unknown], ["最早 / 最晚", x.item_review?.original?.times?.join(" – ") || `${m.FirstTimestamp ?? unknown} / ${m.LastTimestamp ?? unknown}`], ["來源", m.SourceType || m.source ? labelText(m.SourceType ?? m.source) : '來源清單／覆蓋索引'], ["原始八欄已取得", truth(x.generation==='hist_v2' && (row.restricted_order || m.FullEightFieldsAcquired))], ["八欄已發布", truth(m.FullEightFieldsAcquired)], ["有效雙側報價", `${num(q.ValidTwoSidedQuoteRows)} / ${num(q.TotalRows)}`], ["有效雙側比例", q.TotalRows > 0 ? `${(q.ValidTwoSidedQuoteRows / q.TotalRows * 100).toFixed(4)}%` : unknown], ["零買價／賣價", `${num(q.ZeroBidPriceRows)} / ${num(q.ZeroAskPriceRows)}`], ["零買量／賣量", `${num(q.ZeroBidVolumeRows)} / ${num(q.ZeroAskVolumeRows)}`], ["單邊／全零", `${num(q.OneSidedQuoteRows)} / ${num(q.AllZeroQuoteRows)}`], ["鎖定／交叉報價", `${num(q.LockedQuoteRows)} / ${num(q.CrossedQuoteRows)}`], ["空值／負值／非有限值", `${num(q.MissingQuoteRows)} / ${num(q.NegativeValueRows)} / ${num(q.NonFiniteRows)}`], ["原始檔／Parquet 回讀", truth(m.RoundTripVerification?.Verified)], ["檔案／欄位／時間完整性", `${stateText(m.FileIntegrity)} / ${stateText(m.SchemaIntegrity)} / ${stateText(m.TemporalIntegrity)}`], ["來源完整性", stateText(m.SourceCompleteness)], ["合約已驗證", truth(m.ContractVerified)], ["報價相對成交時間", stateText(m.QuoteRelativeTradeTime ?? 'NOT_VERIFIED')], ["請求識別碼", <code>{m.request_id ?? unknown}</code>], ["原始檔／Parquet", `${bytes(m.files?.['raw.json.zst']?.bytes)} / ${bytes(m.files?.['ticks.parquet']?.bytes)}`], ["資料位置", <code className="sha">{m.final ?? m.path ?? unknown}</code>], ["已核准收盤例外", (x.review?.Classification?.BoundaryExceptions ?? []).length]]}/></>; return <div className="date-source" key={x.item_review?.request_id ?? i}>{x.item_review ? <><ReviewItem item={x.item_review}/><details className="review-manifest"><summary>原始發布清單及報價欄位</summary>{manifest}</details></> : x.generation==='hist_v2'?<details className="review-manifest"><summary>稽核 · 原始回應及報價欄位</summary>{manifest}</details>:manifest}</div>; })}</>}
 </Panel>;
}

function NightProof({ proof }: { proof: Data }) {
    const open = proof.total_verified === false;
    return <div className="night-proof">
        <strong>{open ? '已下載整夜逐筆，總口數未核對' : '原月夜盤事後核驗通過'}</strong>
        {open && <div>{proof.live_total ? `即時收件核對到 ${String(proof.verified_until).slice(5, 19).replace('T', ' ')}，共 ${num(proof.live_total)} 口。其後 ${num(proof.unverified_rows)} 筆 ${num(proof.unverified_lots)} 口沒有即時收件可核對。`
            : '整晚沒有即時收件，全部資料都未核對。'}</div>}
        <div>{num(proof.minutes)} 分鐘 · {num(proof.volume)} 口 · {num(proof.groups)} 組有序秒級價量</div>
        {proof.tail_rows > 0 && <div>尾列 #{proof.tail_row}{proof.tail_rows > 1 ? `（共 ${num(proof.tail_rows)} 筆 ${num(proof.tail_total_lots)} 口，以下為最後一筆）` : ''} · +{proof.tail_offset_ns / 1e6} ms · {num(proof.tail_price)} × {num(proof.tail_lots)} 口</div>}
        {proof.last_ohlcv && <div>末棒開高低收量 {proof.last_ohlcv.map((n: number) => num(n)).join(' / ')}</div>}
        <small>原列仍未歸盤。限事後分鐘與秒級價量，逐筆完整性、即時收件與五檔未補證。</small>
        {proof.scope && <a href={'/api/history/minutes/'+proof.scope.day+'?session=night&view=night-close'} target="_blank" rel="noreferrer">讀取事後分鐘</a>}
        <details><summary>核驗依據</summary><div>{proof.request_id}</div><div>{proof.decision_sha256}</div></details>
    </div>;
}

function CaptureGaps({ s }: { s: Data }) {
    const index = s.history?.capture_gaps;
    const timing = s.history?.scheduler;
    const wall = (v: any) => typeof v === 'number' ? time(v / 1e6 - 8 * 3600000) : unknown;
    const blocker = reasonList(timing?.blocking_reasons ?? [], '');
    const ranges = (pieces: Data[], field: (p: Data) => React.ReactNode) =>
        pieces?.length ? pieces.map((p, i) => <div key={i}>{field(p)}</div>) : '—';
    return <Panel title="行情缺口與回補" extra={index?.observed_at && <small>核對 {time(index.observed_at)}</small>}>
        {!index?.rows?.length ? <p className="empty">尚無合格的覆蓋盤點。</p> :
            <div className="table-scroll"><table><thead><tr>
                <th>官方日／盤別</th><th>商品／實際原月</th><th>已核對覆蓋／觀測</th><th>已知缺口</th>
                <th>本機來源</th><th>優先級／等待原因</th><th>回補結果</th>
            </tr></thead><tbody>{index.rows.map((row: Data) => {
                const x = row.scope;
                return <tr key={[x.day,x.session,x.contract,x.channel].join('/')}>
                    <td>{x.day}<div>{x.session === 'night' ? '夜盤' : '日盤'}</div></td>
                    <td>{x.product} · {x.contract}／{x.month}<div>{x.channel === 'Tick' ? '逐筆成交' : '五檔買賣'}</div></td>
                    <td>{x.channel === 'Tick' ? ranges(row.coverage, p => <>{wall(p.first)} 至 {wall(p.last)}</>) :
                        ranges(row.observed, p => <>{time(p.first)} 至 {time(p.last)}</>)}
                        <small>{row.post_session ? '原即時收件完整性未證' : row.quality === 'unknown' ? '證據不足' : '已觀測區段，整盤完整性未證'}</small></td>
                    <td>{ranges(row.gaps, p => <>{wall(p.left)} 至 {wall(p.right)} · {num(p.missing_volume)} 口</>)}
                        {ranges(row.interruptions, p => <>{time(p.from)} 至 {time(p.to)} · {reasonText(p.reason)}</>)}</td>
                    <td>{row.post_session ? (row.post_session.total_verified === false && !row.post_session.live_total ? '永豐原月歷史，沒有即時收件' : row.post_session.basis ? '永豐即時收件與原月歷史' : '期交所單式成交與原月歷史') : row.observed?.length ? '已提交行情資料' : '尚未找到合格來源'}
                        {ranges(row.sources, p => <>{p.exact_month_verified ? '已核對原月歷史' : '歷史來源原月未證'}</>)}</td>
                    <td>{num(row.priority)} · {row.post_session ? (row.post_session.total_verified === false ? '已下載，總口數未核對' : '已核對，保留防重送') : (nightWait[row.wait_reason] ?? reasonText(row.wait_reason))}
                        {row.wait_reason === 'waiting_off_market_or_quota' && blocker && <div>{blocker}</div>}</td>
                    <td>{row.post_session && <NightProof proof={row.post_session}/>}
                        {ranges(row.repaired, p => <>已核對 {num(p.missing_volume)} 口</>)}
                        {row.gaps?.some((p: Data) => p.attempt) && ranges(row.gaps.filter((p: Data) => p.attempt),
                            p => <>{stateText(p.attempt.state)} {p.attempt.reason && reasonText(p.attempt.reason)}</>)}</td>
                </tr>;
            })}</tbody></table></div>}
        <p className="footnote">歷史成交回補保留獨立來源。五檔事件與原即時接收時間的完整性維持原資格。</p>
    </Panel>;
}
function History({ s }: {
    s: Data;
}) {
    const [year, setYear] = useState(2026), [filter, setFilter] = useState('all'), [session, setSession] = useState('all'), [coverage, setCoverage] = useState<Data | null>(null), [day, setDay] = useState<string | null>(null), [error, setError] = useState('');
    // The first SSE snapshot already triggers this effect. Avoid a speculative request on mount.
    const coverageAt = s.history?.initialized === false ? undefined : s.history?.observed_at;
    useEffect(() => {
        if (!coverageAt) return;
        const a = new AbortController(); get(`/api/history/coverage?year=${year}`, a.signal).then(v => { setCoverage(v); setError(''); }).catch(e => { if (e.name !== 'AbortError')
        setError(errorText(e)); }); return () => a.abort(); }, [year, coverageAt]);
    const rows: Data = Object.fromEntries((coverage?.rows ?? []).map((x: Data) => [x.date, x]));
    if (!s.history?.observed_at || s.history.initialized === false)
        return <><HistorySchedule s={s}/><p className="empty">歷史中繼資料尚未取得。</p></>;
    const summary = s.history.summary ?? {}, batch = summary.review_batch, qc=summary.session_quality;
    const checks: Data[] = Object.values(rows).filter((r:any)=>r.session_quality?.night?.repair || r.session_quality?.night?.unproven?.length);
    const matches = (v: string,r:Data={}) => filter === 'all' || filter === 'missing' && v === 'missing' || filter === 'raw8' && r.raw_eight===true || filter === 'restricted' && r.restricted_order===true || filter === 'hist_v2' && r.eight_fields===true || filter === 'legacy' && r.legacy_only===true || filter === 'abnormal' && ['partial', 'failed', 'unknown', 'calendar_unknown'].includes(v) || filter === 'review' && r.review_required===true || filter === 'processed' && r.processed_eight===true;
    return <div className="history-page"><div className="page-title"><div><span className="eyebrow">微型臺指期貨優先</span><h1>歷史資料管理</h1><p>成交觀測、八欄資料與整盤來源完整性，分開管理。</p></div><Badge type="reason" value={s.health?.history_reason ?? 'WAITING'}/></div>
 <div className="metrics">
  <Metric label="已結束交易日" value={num(summary.completed_days)} detail={`已知 ${num(summary.known_official_days)} 日 · 未結束 ${num(summary.not_due_days)} 日 · 收盤待證 ${num(summary.unknown_close_days)} 日`}/>
  <Metric label="已有成交觀測" value={num(summary.trade_observed_days)} detail={`只有舊四欄 ${num(summary.legacy_days)} 日 · 舊版已有八欄發布 ${num(summary.legacy_overlap_days)} 日`}/>
  <Metric label="已取得八欄" value={num(summary.raw_eight_days)} detail={`含修復發布 ${num(summary.eight_field_days)} 日 · 僅原始檔 ${num(summary.raw_only_days)} 日`}/>
  <Metric label="已收盤仍缺成交觀測" value={num(summary.missing_days)} detail={`尚待裁決 ${num(summary.review_days)} 日 · 非阻擋例外 ${num(summary.reviewed_exception_days)} 日`}/>
 </div>
 <Panel title="官方交易日覆蓋" extra={<div className="tools"><select aria-label="年份" value={year} onChange={e => setYear(+e.target.value)}>{[2024, 2025, 2026, 2027].map(y => <option key={y}>{y}</option>)}</select><select aria-label="盤別" value={session} onChange={e => setSession(e.target.value)}><option value="all">日夜盤合併</option><option value="day">日盤觀測</option><option value="night">夜盤觀測</option></select><select aria-label="資料篩選" value={filter} onChange={e => setFilter(e.target.value)}>{[['all', '全部'], ['missing', '缺少日期'], ['raw8', '已取得八欄原始回應'], ['hist_v2', '八欄已發布'], ['processed', '八欄已處理'], ['restricted', '時間倒退限定用途'], ['legacy', '只有舊四欄'], ['abnormal', '異常日期'], ['review', '未裁決或待證日期']].map(([v, t]) => <option value={v} key={v}>{t}</option>)}</select></div>}>
 <div className="legend">{['not_due', 'missing', 'legacy_v1', 'hist_v2', 'eight_review', 'raw_only', 'review', 'holiday', 'unknown'].map(v => <span key={v}><i className={'cell ' + v}/>{coverageText(v)}</span>)}</div>
 {error && <p className="error">{error}</p>}{!coverage && !error && <p className="empty" role="status">載入交易日覆蓋資料…</p>}<div className="calendar">{Array.from({ length: 12 }, (_, month) => <div className="month" key={month}><h3>{month + 1} 月</h3><div className="week-labels">{'一二三四五六日'.split('').map(x => <span key={x}>{x}</span>)}</div><div className="days">{Array.from({ length: (new Date(Date.UTC(year, month, 1)).getUTCDay() + 6) % 7 }, (_, i) => <span key={'blank' + i}/>)}{Array.from({ length: new Date(Date.UTC(year, month + 1, 0)).getUTCDate() }, (_, i) => { const d = `${year}-${String(month + 1).padStart(2, '0')}-${String(i + 1).padStart(2, '0')}`, baseState = rows[d]?.state ?? (coverage?.official_holidays?.includes(d) ? 'holiday' : 'unknown'), ss = rows[d]?.sessions?.[session], state = session === 'all' || baseState === 'missing' || baseState === 'not_due' || baseState === 'holiday' ? baseState : ss?.expected === false ? 'unknown' : ss?.observed === true ? baseState : 'unknown'; return <button className={`cell ${state} ${matches(state,rows[d]) ? '' : 'dim'} ${day === d ? 'selected' : ''}`} key={d} title={`${d} · ${coverageText(state)} · ${session === 'all' ? '日夜盤合併' : labelText(session) + ' · ' + num(ss?.declared_rows) + ' 列（來源可能重疊）'}`} aria-label={`${d} ${coverageText(state)}`} onClick={() => setDay(d)}>{i + 1}</button>; })}</div></div>)}</div>
 <p className="footnote">星期僅用於版面排列，不推算交易日。盤曆缺失 ≠ 官方休市。資料更新 {time(coverage?.observed_at)}。</p></Panel>
 {day && <DateDetail key={s.history.observed_at} day={day} select={setDay}/>}
 <details className="fold"><summary>行情缺口與回補</summary><CaptureGaps s={s}/></details>
 <details className="fold"><summary>資料審查紀錄</summary><ReviewList history={s.history}/></details>
 <details className="fold"><summary>盤別核對與修補</summary>
 {qc && <Panel title="盤別與逐筆核對 · 2026/01/02–12/22">
    <div className="metrics">
     <Metric label="R1 有成交的盤段" value={num(qc.r1_observed)} detail={`共 ${num(qc.sessions)} 盤 · 無 R1 ${num(qc.r1_missing)} 盤 · 綁定待核 ${num(qc.unbound)} 盤`}/>
     <Metric label="原月夜盤逐筆已核驗" value={num(qc.verified_native)} detail={`限本批原月補查發布 · 另有期交所秒級參考 ${num(qc.other_sales)} 盤`}/>
     <Metric label="原月單式零成交已核驗" value={num(qc.empty_confirmed)} detail="分鐘 · 日夜合計，不補造 K 棒"/>
     <Metric label="空白分鐘待證" value={num(qc.empty_pending)} detail="不含整盤缺失，K 線缺棒不作零成交證據"/>
    </div>
    <p>八欄只表示原始欄位取得。原月補查列管 {num(qc.repair_targets)} 盤，合格後才派送。選擇日期查看原因。</p>
    <div className="tools" style={{flexWrap:'wrap'}}>{checks.map(r=><button key={r.date} onClick={()=>{setYear(2026);setDay(r.date);}}>{r.date.slice(5)} · {r.session_quality.night.repair?nightWait[r.session_quality.night.repair]??r.session_quality.night.repair:`待證 ${r.session_quality.night.unproven.length} 分鐘`}</button>)}</div>
 </Panel>}
 {summary.restricted_dates?.length>0 && <Panel title="時間倒退 · 八欄已收，逐筆未發布">
  <p>無衝突片段可讀八欄。重疊區僅提供事後價量參考，不能與原始資料相加。原生逐筆、整盤完整性及五檔均未升級。</p>
  <div className="tools" style={{flexWrap:'wrap'}}>{summary.restricted_dates.map((d:string)=><button key={d} onClick={()=>{setYear(Number(d.slice(0,4)));setDay(d);}}>{d}</button>)}</div>
 </Panel>}
 {summary.repair && <RepairSummary info={summary.repair} select={(d)=>{setYear(Number(d.slice(0,4)));setDay(d);}}/>}
 {summary.local_nights && <Panel title="分項資料資格">
    <p>原有獨立夜盤 1 分 K · {num(summary.local_nights.length)} 盤，共 {num(summary.local_minutes)} 根。僅供事後參考。</p>
    <div className="tools" style={{flexWrap:'wrap'}}>{[...summary.local_nights].sort().map((d:string)=><button key={d} onClick={()=>setDay(d)}>{d}</button>)}</div>
    {summary.order_conflicts.length>0 && <p>原四欄時間倒退 · {num(summary.order_conflicts.length)} 日，八欄結果見日期明細</p>}
    <div className="tools" style={{flexWrap:'wrap'}}>{[...summary.order_conflicts].sort().map((d:string)=><button key={d} onClick={()=>setDay(d)}>{d}</button>)}</div>
 </Panel>}
 <div className="status-strip">
  <span>八欄已處理 <b>{num(summary.processed_eight_days)}</b> 日</span>
  <span>其中原 PARTIAL 已處理 <b>{num(summary.resolved_partial_days)}</b> 日</span>
  <span>其中原 FAILED 修復發布 <b>{num(summary.repaired_order_days)}</b> 日</span>
  <span>八欄已發布待核對 <b>{num(summary.pending_eight_days)}</b> 日</span>
  <span>僅原始八欄未發布 <b>{num(summary.raw_only_days)}</b> 日</span>
 </div>
 <p className="footnote">以官方交易日合併計數。修復發布只供事後查閱。處理完成仍可能有隔離分鐘、未歸盤成交或無效報價，請見日期詳情。</p>
 <details className="review-manifest"><summary>稽核 · 原始工作判定（按請求計）</summary>
 <div className="status-strip">{Object.entries(s.history?.statuses ?? {}).map(([k, v]) => <span key={k}>{stateText(k)} <b>{num(v)}</b></span>)}</div>
 <p>原判部分資料合併為 {num(summary.source_partial_days)} 個交易日，其中 {num(summary.resolved_partial_days)} 日已轉入八欄，{num(summary.partial_days)} 日尚待核對。</p></details>
 </details>
 <details className="fold"><summary>排程、流量與統計明細</summary><HistorySchedule s={s}/>
 {batch && <p className="notice review-batch">本批盤曆已校正 {num(batch.corrected_requests)} 筆請求。本批盤內共 {num(batch.session_rows)} 列、{num(batch.session_volume)} 口。另有 {num(batch.unassigned_rows)} 列、{num(batch.unassigned_volume)} 口未歸盤，未納入盤內統計。</p>}
 <div className="two-col"><Panel title="排程與資格"><Fields rows={[["收集起始目標", s.history?.target_start], ["下一候選日", s.history?.plan?.jobs?.[0]?.day], ["優先順序", s.history?.plan?.jobs?.slice(0, 3).map((j: Data) => `${j.day} · P${j.priority}`).join(' / ')], ["最早預估請求", s.historical_scheduler?.earliest_estimated_request_time ? `${time(s.historical_scheduler.earliest_estimated_request_time)}（有條件）` : '未知：見動態資格'], ["現在階段", s.health?.history_pending ? '下載中（券商未提供百分比）' : s.health?.history_processing ? '正在保存原始檔、轉檔及回讀驗證（未提供個別進度）' : reasonText(s.health?.history_reason ?? 'WAITING')], ["歷史暫停", truth(s.health?.history_paused)], ["全域審查阻擋", s.history?.review_hold?.reason ? reasonText(s.history.review_hold.reason) : s.metadata_stale ? unknown : '無全域審查阻擋，個別資料資格另列'], ["盤曆資格", reasonText(s.history?.calendar_qualification)]]}/></Panel><Panel title="已觀測資料摘要"><Fields rows={[["最早／最新日期", storedDates(s)], ["累計宣告 逐筆成交列數", num(summary.declared_rows)], ["列數資格", '跨來源可能重疊，並非唯一成交數'], ["有效雙側報價日期", num(summary.two_sided_quote_days)], ["原始檔／Parquet 容量", `${bytes(summary.raw_bytes)} / ${bytes(summary.parquet_bytes)}`], ["整盤完整分母", s.history?.calendar_denominator_qualified === true ? '盤曆分母已核對；來源完整仍獨立判定' : '未核定，不計算完整覆蓋百分比'], ["中繼資料錯誤", s.metadata_error ? reasonText(s.metadata_error) : '無最新讀取錯誤']]}/></Panel></div>
 </details></div>;
}
function Usage({ s }: {
    s: Data;
}) { const [rows, setRows] = useState<Data[]>([]), [offset, setOffset] = useState(0), [error, setError] = useState(''), [loading, setLoading] = useState(true); useEffect(() => { const a = new AbortController(); setLoading(true); setError(''); get(`/api/history/requests?offset=${offset}&limit=20`, a.signal).then(v => { setRows(v.rows); setError(''); }).catch(e => { if (e.name !== 'AbortError')
    setError(errorText(e)); }).finally(() => { if (!a.signal.aborted) setLoading(false); }); return () => a.abort(); }, [offset, s.history?.observed_at]); const u = s.usage ?? {}, q = s.quota ?? {}, pol = s.policies ?? {}; const parse = (s: any) => { try {
    return JSON.parse(s ?? '{}');
}
catch {
    return {};
} }; const issue = usageIssue(s); return <><div className="page-title"><div><span className="eyebrow">券商用量</span><h1>API 額度與成本</h1><p>顯示服務已取得的券商用量。使用此頁不會向券商發出查詢。</p></div>{issue ? <Badge type="reason" value={issue}/> : <Badge value="已確認"/>}</div><div className="metrics"><Metric label="實際連線數" value={num(u.connections)} detail="券商實測；僅監控，同一使用者的總連線額度由使用者管理"/><Metric label="已用流量" value={bytes(u.bytes)} detail={typeof u.bytes === 'number' && u.limit_bytes > 0 ? `${(u.bytes / u.limit_bytes * 100).toFixed(2)}% 已使用` : unknown}/><Metric label="剩餘流量" value={bytes(u.remaining_bytes)} detail={`快照 ${time(s.usage_at ? s.usage_at * 1000 : null)}`}/><Metric label="流量上限" value={bytes(u.limit_bytes)} detail={`${num(u.limit_bytes)} 位元組`}/></div><Panel title="連線監控"><Fields rows={[["最後觀測", time(s.usage_at ? s.usage_at * 1000 : null)], ["資料狀態", issue ? reasonText(issue) : "當前觀測"], ["警告", reasonList(s.usage_monitor?.warnings, '無已觀測警告')], ["控制政策", "實測連線數僅供監控"]]}/></Panel><HistorySchedule s={s}/><Panel title="已觀測歷史成本趨勢">{rows.length ? <Trend label="同帳戶總流量差額" unit=" MiB" values={rows.slice().reverse().map(r => { const b = parse(r.usage_before), a = parse(r.usage_after); return typeof b.bytes === 'number' && typeof a.bytes === 'number' ? (a.bytes - b.bytes) / 1048576 : null; })}/> : <p className="empty">{loading || error || !s.history?.initialized || s.metadata_stale ? "歷史成本資料待核對。" : "本頁沒有歷史請求，無成本趨勢。"}</p>}<p className="footnote">按本頁請求順序顯示帳戶流量差，可能包含其他程式的用量，無法作為單次請求的流量上限。</p></Panel><Panel title="歷次歷史請求成本" extra={<div className="tools"><button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 20))}>上一頁</button><button disabled={rows.length < 20} onClick={() => setOffset(offset + 20)}>下一頁</button></div>}><p className="footnote">原估值保留供核對，實際暫扣請見上方券商流量。帳戶用量差額可能包含其他程式的消耗。最多讀取最近 512 筆請求。</p>{error && <p className="error">{error}</p>}<div className="table-scroll"><table><thead><tr>{['交易日／查詢日', '請求', '原估值', '發布', '資料資格', '同帳戶總流量差額', '券商查詢耗時', '原始檔／Parquet／回讀', '逐筆成交列數', '原始檔／Parquet', '雙側報價'].map(t => <th key={t}>{t}</th>)}</tr></thead><tbody>{rows.map(r => { const m = s.history?.costs?.[r.id] ?? {}, before = parse(r.usage_before), after = parse(r.usage_after); return <tr key={r.id}><td>{r.current?.mapped_day ?? r.day}{r.current && <span className="sub">原查詢日 {r.day}</span>}<span className="sub">{r.dispatch_method ?? 'ticks'} · {time(r.at * 1000)}</span></td><td>{requestText(r)}<span className="sub">{r.id}</span>{r.reason && <span className="sub">{reasonText(r.reason)}</span>}</td><td>{budgetAmount(r.reserved_bytes)}</td><td>{r.publication_state ? stateText(r.publication_state) : "無發布收據"}</td><td className={r.current ? "scope-summary" : undefined}>{qualificationText(r,s.history?.review_hold)}</td><td>{typeof before.bytes === 'number' && typeof after.bytes === 'number' ? bytes(after.bytes - before.bytes) : unknown}</td><td>{num(m.SDKQueryMs)} ms</td><td>{num(m.Timings?.RawSaveMs)} / {num(m.Timings?.ParquetWriteMs)} / {num(m.Timings?.FullRoundTripMs)} ms</td><td>{num(m.RowCount)}</td><td>{bytes(m.raw_bytes)} / {bytes(m.parquet_bytes)}</td><td>{m.quote_ratio == null ? unknown : (m.quote_ratio * 100).toFixed(4) + '%'}</td></tr>; })}</tbody></table>{loading ? <p className="empty" role="status">載入請求紀錄…</p> : !error && rows.length === 0 && <p className="empty">{s.history?.observed_at && s.history.initialized !== false && !s.metadata_stale ? "此頁尚無請求紀錄。" : "請求紀錄尚待核對。"}</p>}</div></Panel></>; }
function Storage({ s }: {
    s: Data;
}) { const r = s.storage ?? {}, last = r.latest ?? {}, v = last.volumes ?? {}, cap = s.health?.capture ?? {}, series = s.series ?? []; const points = series.filter((x: Data) => typeof x.total_bytes === 'number'); const span = points.length > 1 ? (new Date(points.at(-1).at).getTime() - new Date(points[0].at).getTime()) / 1000 : 0; const growth = span >= 60 ? (points.at(-1).total_bytes - points[0].total_bytes) / span : null; return <><LongTermStorage s={s}/><div className="page-title"><div><span className="eyebrow">內建資源監督</span><h1>儲存與資源</h1><p>顯示既有的容量快查及定期盤點結果。</p></div><Badge value={r.status}/></div><div className="metrics"><Metric label="累計保留容量" value={bytes(last.total_bytes)} detail="跨版本、會期及輪替累計"/><Metric label="C 槽剩餘" value={bytes(last.C_free_bytes)} detail={r.capacity_mode === 'long_term' ? '至少保留 50GiB' : '至少保留 5GiB'}/><Metric label="D 槽剩餘" value={bytes(last.D_free_bytes)} detail={r.capacity_mode === 'long_term' ? '至少保留 100GiB' : '至少保留 10GiB'}/><Metric label="最近容量檢查耗時" value={`${num(last.stat_duration_ms)} ms`} detail={`成功 ${time(r.last_successful_check_at)}`}/></div><div className="notice">{r.capacity_mode === 'long_term' ? 'Ｃ槽工作容量24GiB高水位／16GiB低水位；Ｄ槽長期資料不套用24／32GiB累計停止門檻。封存及Ｃ槽副本釋放各依核准政策，水位非硬上限。' : '24GiB 提前正常停止 · 32GiB 監督預算，非硬上限。停止與在途回覆仍可能增加容量。封存依本次設定。'}</div><div className="two-col"><Panel title="容量趨勢"><Trend values={series.map((x: Data) => typeof x.total_bytes === 'number' ? x.total_bytes / 1048576 : null)} label="受監督容量" unit=" MiB"/><p className="footnote">{growth !== null && growth > 0 ? `估算 ${(growth * 86400 / 1073741824).toFixed(3)} GiB / 日；短期趨勢不保證未來成長。` : '估算 尚未取得：尚無至少 60 秒的有效成長樣本。'}</p></Panel><Panel title="安全界線與程序資源"><Fields rows={[["C 總量／已用", `${bytes(v.C?.total_bytes)} / ${bytes(v.C?.used_bytes)}`], ["D 總量／已用", `${bytes(v.D?.total_bytes)} / ${bytes(v.D?.used_bytes)}`], ["軟輪替／單庫保護", `${bytes(s.policies?.live_rotate_after_bytes)} / ${num(s.policies?.live_max_database_bytes)} 位元組（50GB）`], ["檢查／逾時", `${num(r.interval_seconds)}s / ${num(r.timeout_seconds)}s`], ["最後成功距今", `${num(r.last_success_age_ms)} ms`], ["監督停止原因", r.reason ? reasonText(r.reason) : "無已觀測停止原因"], ["記憶體／處理器累計時間", `${bytes(s.health?.resources?.parent_rss_bytes)} / ${num(s.health?.resources?.parent_CPU_seconds)}s`], ["目前資料庫識別碼", s.health?.DatabaseId], ["活動行情資料庫容量", bytes(cap.DatabaseAndWalBytes)]]}/></Panel></div><Panel title="指定資料根"><div className="table-scroll"><table><thead><tr><th>資料根</th><th>觀測容量</th><th>檔案數</th><th>存在</th></tr></thead><tbody>{(last.roots ?? []).map((x: Data) => <tr key={x.root}><td><code>{x.root}</code></td><td>{bytes(x.bytes)}</td><td>{num(x.files)}</td><td>{truth(x.exists)}</td></tr>)}</tbody></table></div></Panel><Panel title="已關閉的行情資料庫登錄"><div className="table-scroll"><table><thead><tr><th>會期識別碼</th><th>原庫位置</th><th>狀態</th><th>關閉收據位置</th></tr></thead><tbody>{(s.history?.archives??[]).map((a:Data)=><tr key={a.run_id}><td>{a.run_id}</td><td><code>{a.db_path}</code></td><td><Badge value={a.status}/></td><td><code>{a.closure}</code></td></tr>)}</tbody></table>{!s.history?.archives?.length&&<p className="empty">{s.history?.observed_at && s.history.initialized !== false && !s.metadata_stale ? "中繼資料尚無封閉輪替庫登錄；未掃描磁碟推定其他資料庫。" : "封閉輪替庫登錄尚待核對。"}</p>}</div></Panel><Panel title="檔案分類"><div className="distribution">{Object.entries(last.categories ?? {}).map(([k, v]) => <Metric key={k} label={labelText(k)} value={bytes(v)}/>)}</div><p className="footnote">觀測容量按檔案長度計算，不是實體磁區使用量。中繼資料容量見指定根。封閉庫細分摘要未提供細分摘要時顯示尚未取得。</p></Panel></>; }
function Logs({s}:{s:Data}) { const [rows, setRows] = useState<Data[]>([]), [severity, setSeverity] = useState(''), [kind, setKind] = useState(''), [day, setDay] = useState(''), [cursor, setCursor] = useState<string | null>(null), [before, setBefore] = useState(''), [error, setError] = useState(''), [loading, setLoading] = useState(true); useEffect(() => { const a = new AbortController(); setLoading(true); setError(''); get(`/api/logs?limit=30&severity=${severity}&kind=${encodeURIComponent(kind)}&day=${day}&before=${before || '9223372036854775807'}`, a.signal).then(v => { setRows(v.rows); setCursor(v.next_cursor ? String(v.next_cursor) : null); setError(''); }).catch(e => { if (e.name !== 'AbortError')
    setError(errorText(e)); }).finally(() => { if (!a.signal.aborted) setLoading(false); }); return () => a.abort(); }, [severity, kind, day, before]); return <><div className="page-title"><div><span className="eyebrow">稽核與診斷</span><h1>事件與診斷</h1><p>既有中繼資料的有界唯讀分頁；不開放任意檔案或資料庫瀏覽。</p></div></div><Panel title="券商連線與訂閱觀測"><div className="table-scroll"><table><thead><tr><th>時間（臺北）</th><th>事件</th><th>合約／種類</th><th>事件代碼</th><th>券商確認</th></tr></thead><tbody>{(s.health?.recent_owner_events??[]).slice(-12).reverse().map((x:Data,i:number)=><tr key={i}><td>{time(x.at_wall_ns)}</td><td>{eventText(x.kind)}</td><td>{x.actual_code??'—'} / {x.quote_kind ? labelText(x.quote_kind) : '—'}</td><td>{num(x.event_code)}</td><td>{truth(x.broker_confirmed)}</td></tr>)}</tbody></table></div><p className="footnote">最近最多128筆低頻連線事件的記憶體摘要；原始事件仍由原有行情保存機制完整保存。此處不讀取原始行情內容。</p></Panel><Panel title="事件紀錄" extra={<div className="tools"><input type="date" aria-label="事件日期" value={day} onChange={e => { setDay(e.target.value); setBefore(''); }}/><select aria-label="嚴重程度" value={severity} onChange={e => { setSeverity(e.target.value); setBefore(''); }}><option value="">全部層級</option><option value="info">資訊</option><option value="warning">警告</option><option value="error">錯誤</option></select><select aria-label="事件類型" value={kind} onChange={e => { setKind(e.target.value); setBefore(''); }}>{[['', '所有事件'], ['failure', '錯誤與清理'], ['history', '歷史資料與審核'], ['resource', '資源監督'], ['capture', '行情保存'], ['usage', '券商用量'], ['session', '連線恢復'], ['calendar', '官方盤曆'], ['archive', '完整封存'], ['retention', '資料留存'], ['policy', '運行政策']].map(([v, t]) => <option key={v} value={v}>{t}</option>)}</select></div>}>{error && <p className="error">{error}</p>}<div className="logs">{rows.map(x => <article className="log-row" key={x.id}><div><Badge value={x.severity}/><time>{time(x.at)}</time><span>{eventText(x.kind)}</span></div><p>{x.resource_reason ? reasonText(x.resource_reason) : x.exception_type ? reasonText(x.exception_type) : x.stage ? stageText(x.stage) : x.message ? eventText(x.message) : '已記錄事件'}</p>{x.stage && <small>失敗階段 · {stageText(x.stage)}</small>}{(x.message || x.traceback || x.stage || x.resource_reason || x.kind || x.exception_type) && <details><summary>查看原始診斷</summary><pre>{[x.kind, x.exception_type, x.message, x.resource_reason, x.stage, x.traceback].filter(Boolean).join('\n')}</pre></details>}</article>)}{loading ? <p className="empty" role="status">載入事件紀錄…</p> : !error && !rows.length && <p className="empty">此頁沒有符合的事件。</p>}</div><div className="pagination"><button onClick={() => setBefore('')}>最新紀錄</button><span>每次最多檢查 100 筆、顯示 30 筆</span><button disabled={!cursor} onClick={() => setBefore(cursor ?? '')}>更早紀錄 →</button></div></Panel></>; }
function App() { const [page, setPage] = useState(location.hash.slice(1) || 'overview'), [s, setS] = useState<Data>({}), [connected, setConnected] = useState(false), [tick, setTick] = useState(Date.now()), [theme, setTheme] = useState(localStorage.getItem('imdc-theme') ?? 'dark'), [notice, setNotice] = useState(''), [stop, setStop] = useState(false), [confirmed, setConfirmed] = useState(false), [pending, setPending] = useState(false); const boot = useRef<Data | null>(null); useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('imdc-theme', theme); }, [theme]); useEffect(() => { const fn = () => { setPage(location.hash.slice(1) || 'overview'); scrollTo(0, 0); document.querySelector('.menu')?.removeAttribute('open'); }; addEventListener('hashchange', fn); return () => removeEventListener('hashchange', fn); }, []); useEffect(() => { let alive = true; get('/api/bootstrap').then(v => { if (alive)
    boot.current = v; }).catch(() => setNotice('控制授權尚未取得；唯讀資料不受影響。')); const es = new EventSource('/api/events'); es.addEventListener('snapshot', e => { try {
    const v = JSON.parse((e as MessageEvent).data);
    setS(v);
    setConnected(true);
}
catch {
    setNotice('狀態快照無法解析，保留最後成功更新。');
} }); es.onerror = () => setConnected(false); const timer = setInterval(() => setTick(Date.now()), 1000); return () => { alive = false; es.close(); clearInterval(timer); }; }, []); const age = s.observed_at ? (tick - new Date(s.observed_at).getTime()) / 1000 : null; const stale = age == null || !Number.isFinite(age) || age > 5; const controls = connected && !stale && !!boot.current && boot.current.boot_id === s.boot_id && boot.current.run_id === s.run_id; async function control(action: string) { const b = boot.current; if (!b)
    return; setPending(true); try {
    const id = crypto.randomUUID();
    const r = await fetch('/api/control/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Collector-Control': b.controlToken }, body: JSON.stringify({ run_id: b.run_id, boot_id: b.boot_id, requestId: id, confirmed: action === 'stop' && confirmed }) });
    await readResponse(r);
    setNotice(action === 'stop' ? '正常停止要求已接受；等待在途工作、排空、登出及關閉收據。' : '歷史控制要求已接受；待審、未明請求、額度及資源限制仍有效。');
    setStop(false);
    setConfirmed(false);
}
catch (e) {
    setNotice(`未確認控制結果：${errorText(e)}。請唯讀核對，不以此畫面推定已停止。`);
}
finally {
    setPending(false);
} } const current = pages.find(p => p[0] === page) ?? pages[0];
const navLink = ([id, zh, description, icon]: string[]) => <a key={id} title={description} href={'#' + id} aria-current={current[0] === id ? 'page' : undefined} className={current[0] === id ? 'active' : ''}><span className="nav-icon" aria-hidden="true">{icon}</span><div>{zh}</div></a>;
return <div className="shell"><aside className="sidebar"><a href="#overview" className="brand"><span className="brand-mark">I<span /></span><div>IMDC<small>獨立行情收集</small></div></a><nav aria-label="主要頁面">{mainPages.map(navLink)}</nav><div className="nav-caption">詳細資料</div><nav className="nav-detail" aria-label="詳細資料">{detailPages.map(navLink)}</nav><div className="sidebar-bottom"><button className="theme-toggle" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? '☀ 淺色模式' : '◐ 深色模式'}</button></div></aside><div className="workspace"><header><div className="breadcrumb"><b>{current[1]}</b></div><div className="header-status"><Badge value={!connected ? (s.observed_at ? 'DISCONNECTED' : 'LOADING') : stale ? 'STALE' : s.state}/><span className="header-time">更新 {s.observed_at ? time(s.observed_at) : unknown}</span><details className="menu" onClick={e => { if ((e.target as HTMLElement).tagName === 'BUTTON') e.currentTarget.open = false; }}><summary>控制</summary><div>
<button disabled={!controls || pending} onClick={() => control('history/pause')}>暫停歷史補齊</button><button disabled={!controls || pending} onClick={() => control('history/resume')}>恢復歷史補齊</button><button className="danger-outline" disabled={!controls || pending} onClick={() => setStop(true)}>停止收集器…</button></div></details></div></header><main>{s.synthetic && <div className="synthetic">合成測試資料 · 隔離畫面驗證 · 未連線券商</div>}{(!connected || stale) && <div className="notice">{!connected ? (s.observed_at ? '事件串流已中斷，將自動重新連線。' : '正在等待第一份狀態快照。') : '狀態已過期，保留最後已知快照。'} 最後成功狀態：{time(s.observed_at)}。不以舊資料判定健康。</div>}
<MetadataNotice s={s}/>
{notice && <div className="notice" role="status">{notice}<button aria-label="關閉提示" className="dismiss" onClick={() => setNotice('')}>×</button></div>}{page === 'live' ? <Live s={s}/> : page === 'history' ? <History s={s}/> : page === 'usage' ? <Usage s={s}/> : page === 'storage' ? <Storage s={s}/> : page === 'calendar' ? <CalendarPage s={s} /> : page === 'logs' ? <Logs s={s} /> : page === 'system' ? <SystemDetail s={s}/> : <Now s={s} now={tick} live={connected && !stale} usageIssue={usageIssue(s)}/>}<footer><span>IMDC · 獨立行情收集</span><span>原始資料與研究資格保持獨立 · 狀態快照 #{s.sequence ?? '—'}</span></footer></main></div>{stop && <div className="modal-backdrop" role="presentation"><section className="dialog" role="dialog" aria-modal="true" aria-labelledby="stop-title"><span className="eyebrow">正常停止</span><h2 id="stop-title">要正常停止行情收集嗎？</h2><p>先禁止新歷史工作，等待在途回覆，再取消訂閱、排空待寫入資料、完成持久化及登出。這可能需要時間。</p><Fields rows={[["會期識別碼", s.run_id], ["啟動識別碼", s.boot_id], ["在途歷史", s.health?.history_pending ? '有' : '未觀測在途'], ["歷史資料處理", s.health?.history_processing ? '處理中' : '未觀測處理中']]}/><label className="confirm"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)}/>我確認正常停止這次會期，保留所有未明責任。</label><div className="dialog-actions"><button disabled={pending} onClick={() => setStop(false)}>取消</button><button className="danger" disabled={!confirmed || pending} onClick={() => control('stop')}>{pending ? '正在提交要求…' : '確認正常停止'}</button></div></section></div>}</div>; }
createRoot(document.getElementById('root')!).render(<App />);

