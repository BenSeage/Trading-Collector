"""Apply the overview redesign to a copy of dashboard/src/main.tsx. Every replacement must match exactly once."""
from pathlib import Path
import sys
p=Path(sys.argv[1]);t=p.read_bytes().decode('utf8')
def sub(a,b):
    global t
    assert t.count(a)==1,(t.count(a),a[:70])
    t=t.replace(a,b)
sub("import './styles.css';\n","import './styles.css';\nimport './overview.css';\nimport { Now } from './overview';\n")
a=t.index('const pages = [[');b=t.index('\n',a)
t=t[:a]+"""const pages = [['overview', '現在', '目前狀態', '◉'], ['live', '即時', '即時收集', '≋'], ['history', '歷史', '歷史資料', '▤'], ['usage', 'API 額度', '請求與流量', '◴'], ['storage', '儲存空間', '磁碟容量與封存', '▱'], ['calendar', '交易日曆', '官方來源與更新', '▦'], ['logs', '事件紀錄', '事件與診斷', '≡'], ['system', '系統明細', '政策、排程與會期', '⚙']];
const mainPages = pages.slice(0, 3), detailPages = pages.slice(3);"""+t[b:]
sub('function Overview({ s }: {','function SystemDetail({ s }: {')
sub('<span className="eyebrow">收集狀態</span><h1>資料收集總覽</h1><p>即時保存、歷史資料與資源狀態，一處掌握。</p>','<span className="eyebrow">完整欄位</span><h1>系統明細</h1><p>政策、排程資格、會期身分與計數。平常不需要看這一頁。</p>')
sub('return <><LongTermStatus s={s}/><HistorySchedule s={s}/>\n','return <>\n')
sub(" <Panel title=\"長期運行\">"," <LongTermStatus s={s}/><HistorySchedule s={s}/>\n <Panel title=\"長期運行\">")
# History: progress and calendar first, evidence folded underneath.
sub('return <><HistorySchedule s={s}/><ReviewList history={s.history}/><CaptureGaps s={s}/>\n <div className="page-title">','return <div className="history-page"><div className="page-title">')
a=t.index(' {qc && <Panel title="盤別與逐筆核對');b=t.index(' <Panel title="官方交易日覆蓋"');c=t.index(' {batch && <p className="notice review-batch">')
evidence=t[a:b];cal=t[b:c]
e=t.index('\n </>;',c)
assert '目前選取' not in evidence
detail='\n {day && summary.repair?.dates.includes(day) && <DateDetail key={s.history.observed_at} day={day} select={setDay}/>}'
assert evidence.count(detail)==1
evidence=evidence.replace(detail,'')
cal=cal.replace(' {day && !summary.repair?.dates.includes(day) && <DateDetail',' {day && <DateDetail')
tail=t[c:e]
t=t[:a]+cal+""" <details className="fold"><summary>行情缺口與回補</summary><CaptureGaps s={s}/></details>
 <details className="fold"><summary>資料審查紀錄</summary><ReviewList history={s.history}/></details>
 <details className="fold"><summary>盤別核對與修補</summary>
"""+evidence+""" </details>
 <details className="fold"><summary>排程、流量與統計明細</summary><HistorySchedule s={s}/>
"""+tail+"\n </details></div>;"+t[e+len('\n </>;'):]
# Navigation and header.
a=t.index('<div className="nav-caption">');b=t.index('<div className="sidebar-bottom">')
t=t[:a]+"""<nav aria-label="主要頁面">{mainPages.map(navLink)}</nav><div className="nav-caption">詳細資料</div><nav className="nav-detail" aria-label="詳細資料">{detailPages.map(navLink)}</nav>"""+t[b:]
sub('const current = pages.find(p => p[0] === page) ?? pages[0]; return ',"""const current = pages.find(p => p[0] === page) ?? pages[0];
const navLink = ([id, zh, description, icon]: string[]) => <a key={id} title={description} href={'#' + id} aria-current={current[0] === id ? 'page' : undefined} className={current[0] === id ? 'active' : ''}><span className="nav-icon" aria-hidden="true">{icon}</span><div>{zh}</div></a>;
return """)
a=t.index('<div className="sidebar-bottom">');b=t.index('<button className="theme-toggle"')
t=t[:a]+'<div className="sidebar-bottom">'+t[b:]
sub('<span>切換外觀</span>','')
a=t.index('<div className="breadcrumb">');b=t.index('<Badge value={!connected ?')
t=t[:a]+'<div className="breadcrumb"><b>{current[1]}</b></div><div className="header-status">'+t[b:]
a=t.index('</div></header><div className="commandbar">');b=t.index('<main>')
t=t[:a]+"""<details className="menu"><summary>控制</summary><div>
<button disabled={!controls || pending} onClick={() => control('history/pause')}>暫停歷史補齊</button><button disabled={!controls || pending} onClick={() => control('history/resume')}>恢復歷史補齊</button><button className="danger-outline" disabled={!controls || pending} onClick={() => setStop(true)}>停止收集器…</button></div></details></div></header>"""+t[b:]
sub("page === 'logs' ? <Logs s={s} /> : <Overview s={s}/>}","page === 'logs' ? <Logs s={s} /> : page === 'system' ? <SystemDetail s={s}/> : <Now s={s} now={tick} live={connected && !stale} usageIssue={usageIssue(s)}/>}")
sub("const fn = () => setPage(location.hash.slice(1) || 'overview');","const fn = () => { setPage(location.hash.slice(1) || 'overview'); scrollTo(0, 0); document.querySelector('.menu')?.removeAttribute('open'); };")
p.write_bytes(t.encode('utf8'))
