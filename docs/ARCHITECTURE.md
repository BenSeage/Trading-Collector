# Trading Collector 架構與操作

[交接快照](HANDOFF.md)記錄此刻運行哪一版。[決策紀錄](DECISIONS.md)解釋為何保留各守門。以下檔名以獨立專案根目錄為準。後端短檔名相對 [maintenance/source/src/independent_collector/](../maintenance/source/src/independent_collector/)。這是維護副本，新能力標明版本。要追現役行為，先從固定入口解析實際 `collector_root`，再看該版同名檔案。

## 四個位置與兩個版本指標

| 位置 | 誰讀、何時改 |
|---|---|
| [tools/collector-operations](../tools/collector-operations/README.md) | 日常 BAT、Windows 操作與 `collector-current.json`。其 `version`、`collector_root`、`config`、`source_sha256` 是安裝入口，須與正在運行的 Owner 交叉比對。 |
| [releases](../releases/) | 正式版本的 `collector.py`、`src`、`dashboard/dist`、`windows`、政策、來源清單及 Build 清單。不得就地改檔。來源摘要包含目標實體路徑。 |
| [maintenance/source](../maintenance/source/) | 隔離開發。`collector.py` 引導 CLI，`dashboard/src/main.tsx` 是 Dashboard 畫面。程式以 `__init__.py` 的 VERSION 識別。 |
| [maintenance/slots](../maintenance/slots/) | `CURRENT.json` 指向離線工作槽。`<代號>/payload/product` 是安裝載荷，外層 `receipt.json` 綁定產品及工具。切換離線槽不會切換現役。 |

[系統匣](../tools/collector-tray/README.md) 在互動桌面執行，與 Session 0 的行情程序分開。[月份核驗工具](../tools/collector-months/README.md)有獨立使用範圍。Collector Dashboard 為本機 `http://127.0.0.1:5191/`。舊操作文件後半的 5190、舊工作區及早期共用連線描述已過時。5175 屬於另一個產品。

## 即時資料、停機與復原

`Windows 入口 → collector.py → cli.main → service.run → Owner → Gate／Ingress → FIFO → CaptureStore → capture.sqlite3`

1. [service.py](../maintenance/source/src/independent_collector/service.py) 的 `source_files`、`authority`、`Singleton` 結合 `operation_policy.py`、`session_recovery.py` 核對來源、授權、程序和有效租約。舊租約須連同有效失效處置判讀。Run、Boot、OS 開機身分、PID／建立時間及 Capture 用途不同。
2. `owner.py` 的 `Owner.subscribe_all`、`Gate.wrap`、`Owner.receive` 與 `capture/ingress.py` 的 `Envelope`、`Ingress` 接收實際合約的推播，按序交付有界 FIFO。`capture/runtime.py` 與 `capture/storage.py` 的 `CaptureStore.append_batch` 負責寫入、交易與確認。`capture/schema.py` 定義實際表。時間、接收順序與提交序號不可互換。
3. `writer_stages.py` 記錄批次階段。`resource_supervision.py` 的 `_progress_at_deadline`、`_live_evidence` 分開判斷積壓、真實提交和容量。有積壓時，以最舊待寫與最後提交確認中較晚者計齡。現行檢查間隔 5 秒加探測逾時 4 秒，九秒觸發後重讀同一 FIFO，初次復查有 4 秒、20 次、0.2 秒節奏及更早截止條件。只有程式列出的追上證據才進入額外 6 秒分支。勿將 9 秒解讀為從最後成交到必停的固定時間。
4. `capture_lifecycle.py` 與 `service.py` 執行收尾。關閉收件、排空已接受事件、核對序列與未決尾端、登出、關租約，再由外部確認退出與鎖釋放。`windows/recovery_watchdog.py` 的 `verify_shutdown`、`writer_closure`、`attempt_guard` 檢查復原資格。不要靠一次 RUNNING 推定可重設預算。
5. 首先檢查同一快照的 `Accepted = CommittedEvents + QueueDepth + WriterInFlight` 與保存狀態，再對照前後取樣、最舊待寫年齡、各通道最後提交。另列關閘後未接受回呼與停機期間的覆蓋缺口。

## 歷史補齊與對外讀取

| 階段 | 主要程式及判斷 |
|---|---|
| 定義時段 | `calendar_manager.py`、`calendar_review.py`、`historical_calendar.py`、`calendar_windows.py`。官方交易日、來源日期、實體到期月分開。r072（未部署）起日曆只當預測，由永豐成交確認是否開盤，見 [D22](DECISIONS.md)。臨時公告按全文及附件裁決。 |
| 候選與資源 | `gap_coverage.py`、`night_plan.closed_nights`、`schedule.plan`、`Service.minute_jobs / refresh_schedule / history_step`。`history_resources.dispatch_resources` 核對即時負擔與互斥。`history_budget.dynamic_eligibility / cycle_budget` 判斷流量、成本及額度。r074 起，TMF 無待補工作時由 `schedule.mtx_plan` 接續 MTX，進度見狀態檔的 `historical_scheduler.mtx_history`，見 [D25](DECISIONS.md)。r075（未部署）由 `older_days.py` 接著處理 2024-07-29 之前的 MTX，進度在同一處的 `older`，見 [D26](DECISIONS.md)。 |
| 交易式派送帳本 | [state.py](../maintenance/source/src/independent_collector/state.py) 的 `reserve → fence_history → observe_history_sdk`。分開記錄資格預留、持久 Fence、SDK 進入與回應。未派送走 `not_dispatched`，結果未明保留責任。 |
| 資料發布 | `history_schema.validate_ticks`、`history.stage / verify_roundtrip / publish`、`State.staged / commit_publication`。分查 `requests`、`history_dispatch`、`publication`、`history_item_reviews`。發布完成、驗證狀態、用途資格可以不同。`release_observed` 另記預算解除。 |
| 讀取資格 | `item_reviews.py`、`review_index.py`、`session_quality.py`、`reference_minutes.py`、`chart_use.py`。原始發現、追加裁決與分盤用途各自保留。跨來源以 Request、Manifest、列界及月份驗證，不能靠日期相同合併。 |
| 背景索引 | `gap_worker.GapObserver.poll / _publish` 重核範圍，寫 `capture_coverage_index` 與 `capture_coverage.json`。兩份結果都要讀回，不假定跨檔案是同一 SQLite 交易。`archive_maintenance.py`、`archive.py`、`sqlite_archive.py` 管理封存和留存。 |
| Dashboard | `dashboard.Dashboard.update`、`dashboard_projection.py`、`dashboard_cold.py`、`dashboard_revision.py` 組裝快照。Metadata 約每 10 秒檢查，分組讀取有 50 ms 預算。SSE 連線、資料成功時間、檢查時間、錯誤、過期分開。明細按需讀取。一般刷新不掃逐筆。r067 起主畫面在 `dashboard/src/overview.tsx`，原總覽欄位在 `#system`。 |

### r064 新增的夜盤事後用途

[新案驗證](../maintenance/source/src/independent_collector/night_proof.py)由 `history.stage` 呼叫。舊兩案的實際證據由 `night_receipts.REPLAY` 綁定。[night16.py](../maintenance/source/src/independent_collector/night16.py) 的 `read_ledger / verified_source / project` 將通過的 `night_ohlcv_review` 加入指定索引，等待值可轉為 `night_post_session_verified`。`read_minutes` 按需重核原發布。投影不改原缺口、逐筆完整性或既有 K 線。

- CLI 從該版 `collector.py history-status --config <對應設定> --json` 查看 `session_quality.post_session_nights`。`history-minutes --session night --trading-date 2026-12-23 --night-close --config <對應設定>` 只接受合格且唯一的夜盤。將日期換為 2026-12-16 可查另一案。候選須配隔離設定和副本，不能直接指向現役。
- 本機讀回依次核對 `/api/history/status`、`/api/history/coverage?year=2026`、`/api/history/minutes/2026-12-23?session=night&view=night-close`、`/api/events` 及 `/#history`。r063 不具備這組新介面。瀏覽器核對要看實際資料列和審查卡，不只看 HTTP 200。

## 資料在哪裡

- C 槽工作根 `research_live/independent_market_collector_v3/`。`live/<Run>/capture.sqlite3` 保存即時資料，`metadata/jobs.sqlite3` 保存工作、證據與責任。`metadata/health.json`、`capture_coverage.json`、`calendar/` 用於讀回。不同 Boot 的健康與關閉收據可能同時存在。
- D 槽 `D:/market-data-independent/historical_hist_v2` 保存歷史檔，`D:/market-data-independent/archive_imdc_v2` 保存封存。路徑以當版有效設定確認。`relocation.py` 和 `capture/storage.py` 的資料庫綁定處理舊身分。保留舊證據內的原始路徑。
- 活動 SQLite 只作有界唯讀及受支援的一致性備份。不能單複製活動主檔忽略 WAL。實驗用抽表副本不能充當含 evidence 的停機備份。

## Git 可還原的範圍

[GitHub](https://github.com/BenSeage/Trading-Collector) 與本機同為 Git SHA-256 格式。Git 提交、產品 Source、Dashboard Build、封存包和提案的摘要分別計算，不可互換。現有完整工作區直接開啟，不要在其內再次 clone。

新機只取程式時，在另一個空白工作位置執行下列命令。這組指令指定與此機相同的遠端別名。用一般 GitHub 預設 clone 時別名可能是 `origin`。先取實際值再操作。

```powershell
git clone --origin trading-collector --branch main --single-branch https://github.com/BenSeage/Trading-Collector.git trading-collector
Set-Location -LiteralPath .\trading-collector
git rev-parse --show-object-format
git status --short --branch
```

交接時使用 Git for Windows 2.53.0.windows.3 成功取得 `sha256` 工作副本。應從遠端直接 clone，勿先以預設 SHA-1 初始化後再接遠端。若用戶端無法辨認格式，先檢查工具版本，勿刪除本機 Git 或改寫遠端歷史。

[.gitignore](../.gitignore) 只收開發用原始碼、Dashboard 原始資產與依賴鎖、Windows 模板原始碼、建置／檢查腳本、指定離線測試、唯讀月份工具與文件。`maintenance/toolchain.json` 只存工具指紋。`tools` 下的正式啟停、關機及 Tray 執行檔案不由 Git 覆蓋。舊證據連結在完整本機工作區可讀，單獨 clone 不含這些檔案。

**僅有 Git 副本不能直接建置或啟動。** 本機另保留 `maintenance/baseline.json`、`baseline.zip`、`source-base.json`、鎖定工具鏈及 runtime。完整開發輸入還包括本機政策、盤曆、用途資料、設定綁定、Tray 執行檔，以及兩個純資料模組 `chart_use.py`、`night_receipts.py`。這兩檔內含真實價量，只有本機封存保留。按原版本的完整 `inputs.json` 及核准來源核對後，才可在隔離副本執行對應建置或測試。缺件時回報缺失，勿補假檔、重抓行情或移植舊授權。

Git 變更用 `git diff` 和 `git diff --cached` 檢查。被忽略的本機完整性另用 [交接的清單比對指令](HANDOFF.md) 檢查。正式部署仍比對來源、Build、工具、提案及核准範圍。

## 操作速查

在專案根目錄執行 PowerShell。先做只讀核對，下列兩個命令均不啟動 SDK。第二個命令專供已存在的 r064 槽。

```powershell
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\check-installed.py
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py verify r064
```

建立**新隔離版本**才使用下例。按 [維護流程](../maintenance/README.md) 先確認工作副本與基線，設定尚未使用的產品 VERSION，換用全新短代號。逐條執行，失敗即停。`build.py` 使用鎖定的本機 Node 24、tsc 和 Vite。`update` 產生新槽及待核准的綁定。

```powershell
$id = 'next01'
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\build.py $id
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py update $id
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py verify $id
```

針對此夜盤功能，可在保有對應 fixture 的隔離環境依次使用 `& C:\Python311\python.exe -I -B -X utf8 .\maintenance\records\night64\accept.py $id`，再以相同參數執行 `safety.py`、`poll.py`、`verify_browser.py`。先讀各腳本的輸入、固定比較槽與輸出位置。它們會寫入 `verify-<代號>`，部分依賴 night64 和 r064 兩個既有槽及本機 Brave。新版本須先確認這些比較對象適用。已封存結果直接讀 [交付收據](../maintenance/records/night64/delivery/README.md)，不要為交接覆寫原測試目錄。

正式操作使用 `tools/collector-operations` 的 `Collector Status.bat`、`Start Collector.bat`、`Stop Collector.bat` 及 `Open Dashboard.url`。啟動涉及真實連線，停止會中斷收件。切換依該版提案及[任務驗收順序](TASKS.md)，不把舊的一次性搬遷器當通用安裝器。`release.py restore <新代號>` 從基線封存解出離線槽，也會更新離線選擇。現役回復必須另依已核准方案核對新責任、程式、政策、入口與 Windows 任務。
