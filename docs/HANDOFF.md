# Collector 交接快照

**2026-12-23，Asia/Taipei。現役 IMDC-001-r063 持續運行。r064 已封存並通過隔離驗證，尚未核准、未部署。** 本次同步 GitHub、Git SHA-256 與 Claude Code 交接文件。授權僅涵蓋此次文件提交和推送。沒有修改業務程式、發出控制命令、建構 SDK、登入、補抓、重啟或變更排程。

下一位先讀 [共用規範](../AGENTS.md)、[任務與驗收條件](TASKS.md)。查路徑及命令用 [架構](ARCHITECTURE.md)，理解限制用 [決策](DECISIONS.md)。用獨立根目錄 `C:\Users\bg012\trading-collector` 開啟專案。舊 `tmf-analyzer` 已隔離，勿重建。使用者上一次技術工作只要求隔離修正、驗證及單一候選。**未取得新的精確核准前，維持現役和原排程。**

## 1. 現場快照與有效範圍

依 `tools/collector-operations/collector-current.json`、`releases/IMDC-001-r063/DASHBOARD_BUILD.json`、`research_live/independent_market_collector_v3/metadata/` 的 `health.json` 及 `capture_coverage.json` 唯讀核對。這些檔案持續變動。下表保留早先基準，表後為本次讀回。執行操作前必須再取樣。

| 項目 | 讀回 |
|---|---|
| 安裝 Source | `2246cff5d59b5680f8cd4f8d3f280b7c5637216630fc39485f1f877f8adabecc` |
| 安裝 Dashboard Build | `36717ca4ad2a22ca88373bdf932a9b15b1d12ebc9fa71dacbd9473613e7aa1ef` |
| Owner 健康檔，10:28:56 | `RUNNING / CONNECTED`，PID 5180，Run `IMDC_R063_BOOT_20261223T000414Z_ca1cd355`，Boot `16b21d171c9a4bf688636b5de44c2068`。不據此授權停止。 |
| 持久化 | 10:25:25 → 10:28:56，Accepted 與 CommittedEvents 同步從 541,584 增至 553,120。兩次 QueueDepth、WriterInFlight、CaptureErrors 都為 0。`received_channels` 列出 MXFA7、TMFA7、TXFA7 各 Tick、BidAsk。未逐通道重驗整盤連續性。 |
| 歷史工作 | 10:25:25 有 `history_coverage_inflight`、`queue_not_drained_or_unsafe`、`resource_supervision_unqualified` 和 `no_eligible_TMF_date`。10:28:56 僅餘最後一項，`history_paused=false`、`history_processing=false`、`history_pending=null`。可用流量不保證有合格日期。 |
| 用量樣本，10:28:34 | 上限 524,288,000、已用 9,081,582、剩餘 515,206,418、安全保留 52,428,800 bytes。在途、未明、觀測暫扣均為 0，可派送 462,777,618 bytes。不可沿用此次取樣放行未來工作。 |
| Windows | 唯讀查得 `IMDC Collector Boot`、`IMDC Collector Start`、`IMDC Collector Recovery`、`每天 0500 自動關機` 均啟用，動作參數含 r063。最後一項實際為 **05:40**，指向 `scheduled_close_r063_independent.py`。這次沒做 Session 0 資格測試或實際關機。 |

[獨立化工作紀錄](../maintenance/records/detach-20261223_001/WORK_LOG.md)的 STOPPED 與 [根目錄說明](../README.md) 後段搬遷狀態是歷史快照。本輪看到後續運行實例。現役單一 Owner、無在途與可停機資格只能在切換當下重新證明。

**本次 11:57:59 讀回**。同一 Boot 仍為 `RUNNING / CONNECTED`，Accepted 及 CommittedEvents 均為 837,966，QueueDepth、WriterInFlight、CaptureErrors 均為 0。歷史排程僅列 `no_eligible_TMF_date`。11:57:42 用量樣本顯示剩餘 514,430,373 bytes、保留 52,428,800、可派送 462,001,573，三類暫扣均為 0。只讀核對 `check-installed.py` 與 `release.py verify r064` 通過，維護副本仍符合完整 r064 輸入清單。

## 2. GitHub 與目前 Git 狀態

| 欄位 | 2026-12-23 11:56 臺北，編輯本次交接文件前 |
|---|---|
| 倉庫 | [BenSeage/Trading-Collector](https://github.com/BenSeage/Trading-Collector) |
| 本機遠端 | `trading-collector`，fetch 及 push 均指向 `https://github.com/BenSeage/Trading-Collector.git` |
| 分支 | GitHub 預設 `main`，本機 `main` 追蹤 `trading-collector/main` |
| 物件格式 | 本機及遠端均為 `sha256`，完整提交 ID 為 64 個十六進位字元 |
| 同步基線 | 當時 HEAD、上游、GitHub `refs/heads/main` 均為 [`4185f682959457767eb897409285928943da26fc0f3539dfc291ecbfb30d7b96`](https://github.com/BenSeage/Trading-Collector/commit/4185f682959457767eb897409285928943da26fc0f3539dfc291ecbfb30d7b96) |
| 差異 | 本機領先 0、落後 0。已暫存、未暫存及可見未追蹤檔均為 0。112 個追蹤檔。 |

上表固定記錄編輯前的提交，後續文件提交及新工作會使 HEAD 前進。接手時以下列唯讀命令取得當下完整值，勿將表中 ID 當成必須回退的版本。

```powershell
git rev-parse --show-toplevel
git rev-parse --show-object-format
git branch --show-current
git rev-parse HEAD
git rev-parse --abbrev-ref '@{upstream}'
git rev-parse '@{upstream}'
git rev-list --left-right --count 'HEAD...@{upstream}'
git status --short --branch -uall
git diff --stat
git diff --cached --stat
git remote
git ls-remote --symref --exit-code trading-collector HEAD refs/heads/main
```

`rev-list` 左數為本機獨有、右數為上游獨有，使用的是本機記錄的上游。最後一行才讀取 GitHub 當前值，須與本機 HEAD 交叉比對。網路或驗證失敗時標為遠端待確認。首次使用不同名稱的 clone 時換成實際遠端。已有未提交工作或歷史分歧先釐清，不自動覆蓋。

### 遷移留證與 Claude Code 接手範圍

- 初始提交 `Initialize Trading Collector source and handoff baseline` 的舊 SHA-1 ID 為 `1e696adfe0bb255902ea7b2c2da04d4091fa5a21`。轉換後為上表 SHA-256 根提交。原 Git 與 [遷移收據](../maintenance/records/git-migration_20261223_001/pushed.json) 僅存本機 `maintenance/records/git-migration_20261223_001/`，備份名 `original-sha1.git`。不要拿備份推送或回蓋現行 `.git`。
- 以新暫存目錄從 GitHub 取得 `main`，確認 SHA-256、上游、清潔工作樹及 112 檔位元組一致。六份文件齊全，[CLAUDE.md](../CLAUDE.md) 的 `@AGENTS.md` 與四份文件路徑可解析。73 份 Python 檔通過 AST 語法解析。未執行這些模組或重新跑產品回歸。
- 本機確認 Claude 桌面版 19.9903.1.0 已安裝，未找到 PATH 上的獨立 `claude` 命令。直接用桌面 Code 選已備齊資料的本機根目錄。尚未在使用者的 Claude 會話驗證指令實際載入、登入狀態或模型操作。首次核對見 T09。
- `maintenance/source` 追蹤 86 檔，另 412 份建置輸入留在本機。乾淨 clone 只適合追蹤檔開發與靜態核對。[本機才有的輸入](ARCHITECTURE.md) 及收據連結無法從 GitHub 還原。缺件時不要重抓行情或將忽略項加入 Git。
- 本次提交範圍為 `AGENTS.md`、`CLAUDE.md`、`docs/ARCHITECTURE.md`、`docs/DECISIONS.md`、`docs/HANDOFF.md`、`docs/TASKS.md`。下次交接再更新取樣時間、實際 HEAD、遠端值和未提交差異。

### 產品清單與 Git 差異分開判讀

- 下列相對 r063 的 12 項差異屬產品清單比較，不表示 Git 尚有 12 項未提交。
- 本次依 `maintenance/build.py` 的 `inventory` 比較 [source-base.json](../maintenance/source-base.json) 497 檔與 `maintenance/source` 498 檔。實檔等於 [r064 輸入](../maintenance/records/night64/delivery/inputs.json)，相對基線 **11 改、1 新、0 刪**，與 [CHANGES.json](../maintenance/records/night64/delivery/CHANGES.json) 及 [r064.diff](../maintenance/records/night64/delivery/r064.diff) 對應。未發現封存後的維護原始碼漂移。此結論不覆蓋持續寫入的行情、未列入清單的研究或所有本機檔案。
- 新增 `src/independent_collector/night_receipts.py`。修改同目錄 `__init__.py`、`cli.py`、`dashboard.py`、`dashboard_projection.py`、`gap_worker.py`、`history.py`、`night16.py`、`night_proof.py`、`session_quality.py` 及 `dashboard/src/main.tsx`、`dashboard/src/styles.css`。相對路徑皆從 `maintenance/source` 起算。
- 這個倉庫和舊 `tmf-strategy-web`、Trading Engine 各自獨立。舊網站最後一次交接讀回為 `main`、`649d53502588186de5345ce800a9792f5f778e6c`，當時 10 個已追蹤檔未暫存、2,493 個未追蹤檔。這些工作均未移入、清理或改動。`maintenance/records/night64/` 的執行結果、封存以及 `maintenance/slots/r064` 留在原位，不納入 Git。

下次在根目錄比較維護原始碼與最近封存輸入，可用下列唯讀命令。本次執行為 0 個差異。日後改用當時最後確認的版本代號。要比較 r063 基線則改讀 `maintenance/source-base.json`。

```powershell
& C:\Python311\python.exe -I -B -X utf8 -c "import sys,json,pathlib as p; sys.path.insert(0,'maintenance'); from build import inventory; m=p.Path('maintenance'); a=json.loads((m/'toolchain/builds/r064/inputs.json').read_bytes()); b=inventory(m/'source'); d=sorted(k for k in a.keys()|b.keys() if a.get(k)!=b.get(k)); print('changed since r064:',len(d),*d,sep='\n')"
```

## 3. 最近完成的維護工作

目標是讓已取得且獨立對帳通過的夜盤，能讀取包含收盤尾列的事後分鐘。原兩案有 SDK 回應及 `COMMITTED` 發布。原生缺口任務記 `FAILED / gap_coverage_review_required`，個案保留 `PENDING_REVIEW / session_coverage_partial`。r063 的 `history.stage` 在 PARTIAL 時提早擋下，嚴格截止又會排除唯一尾列。防重送正確擋住重抓，頁面卻仍可顯示等待。兩案在本次 r063 索引均為 `waiting_history_eligibility`。

r064 的共用核驗僅增加合格原月的夜盤**事後 OHLCV**。舊兩案固定綁定原證據，後續新案走相同核驗。查詢原生逐筆、五檔、整日或策略當時可見性都不隨之升級。舊資料、派送、分類、裁決及 HCB 上限維持不變。

| 官方夜盤與本機分鐘證據 | 原始 Request | 資料界線 |
|---|---|---|
| [12/16 TMFL6 202612](../maintenance/records/night64/delivery/2026-12-16.json) | `45f78748001b4bec964a056f8a3b4626` | 舊案已核驗一次，不再加量。 |
| [12/23 TMFA7 202701](../maintenance/records/night64/delivery/2026-12-23.json) | `f6c3cc734a8a46949f0ac16aad5568c5` | 整盤已涵蓋即時前段，不得再加。 |

兩盤各 840 根，無 05:00 新棒。驗收末棒及總量請讀表內本機檔案的 `minutes[-1]` 和全部分鐘的 `volume` 加總，逐筆價量不複製到 Git。兩盤 `full_day=NOT_PROVEN`、`source_completeness=UNKNOWN`、`native_gap_repair=false`、`eligible_live=false`。詳見 [原始核驗](../maintenance/records/night64/delivery/verified.json) 與 [索引結果](../maintenance/records/night64/delivery/index.json)。

## 4. 候選、驗證與未完成事項

唯一交付版為 [IMDC-001-r064.zip](../maintenance/records/night64/IMDC-001-r064.zip)。[交付說明](../maintenance/records/night64/delivery/README.md) 與 [切換提案](../maintenance/records/night64/delivery/SWITCH_PROPOSAL.json) 均已封存。`maintenance/slots/CURRENT.json` 為 `r064 / offlineOnly=true`，`night64` 是中間驗證槽。新政策需要另行綁定，`PROPOSED_NOT_AUTHORIZED`，不得繼承 r063 許可。

| 識別 | SHA256 |
|---|---|
| [Source](../maintenance/records/night64/delivery/SOURCE_MANIFEST.json) | `ba01e1f2ecbaed890023778434cf3299611795eab4e250803edef2668c65e6d9` |
| [Dashboard Build](../maintenance/records/night64/delivery/DASHBOARD_BUILD.json) | `85374fc90fe370f0612b45f11e997c5c5436e22def833ef60b00fb5ba5801cdd` |
| [Tool Manifest](../maintenance/records/night64/delivery/TOOL_MANIFEST.json) | `1188143bbbd82d00c116c786fc24db1a88ec9bc0bbbefa342b15dd2d81375369` |
| Switch Proposal | `f4d08ed561b6761251ca6b83f2792a9fe66103ff811e858a3aea1c5cf6700496` |
| [槽收據](../maintenance/records/night64/delivery/receipt.json) | `ab21db0352ad36e5f17668afdda35e5a35fafffd188717ccbbc85266275f1197` |
| ZIP | `87ae37406bb0eee18c255ef2671e8941882051cb851c1359d93161f920573d76` |

Source 與 Build 按各自 `files` 排序、緊湊 JSON、UTF-8、保留非 ASCII 後計算摘要。Source 的目標絕對路徑映射到槽時只替換讀檔位置，不改摘要鍵名。其餘為檔案 SHA256。

**交接基線已驗證**，命令見 [操作速查](ARCHITECTURE.md)。`check-installed.py` 通過 r063 的 91 個來源檔、266 個證據、132 個資料位置及 10% 政策核對，舊目錄存取嘗試 0、SDK 未匯入。`release.py verify r064` 回傳 `VERIFIED r064 538`。另比對現役 3 份 Dashboard 資產及 r064 的 92 份 Source、3 份 Build、65 個工具綁定、6 個維護檔、8 份提案引用及 ZIP 內 [569 項校驗](../maintenance/records/night64/delivery/SHA256SUMS)，均一致。沒有重建或重跑舊實驗。

**沿用隔離結果**，2026-12-23 08:48–08:53 臺北。[19 項邊界與反例](../maintenance/records/night64/delivery/safety.json)使用中間槽，與最終槽 55 份 Python 相同。[24 項整合](../maintenance/records/night64/delivery/tests.json) 與 [背景程序重開](../maintenance/records/night64/delivery/observer.json) 通過，涵蓋冪等、回滾、來源失配、未明、防重送。背景輸入採 r063 保存觀測與抽表副本。[HTTP／SSE](../maintenance/records/night64/delivery/http.json)、[Brave](../maintenance/records/night64/delivery/browser.json) 和[畫面](../maintenance/records/night64/delivery/history.png) 是隔離服務。首次無頭截圖逾時後以實際 DOM 取證。另修正副本 `native_records` 冷查詢掃 publication 的計畫，不宣稱已消除所有 SQLITE_INTERRUPT。

**仍待確認**。r064 未在現役掃描、未觀察自然新案。舊六夜盤的待證狀態會變動，見 [T05](TASKS.md)。切換前以最新實檔核對，既有舊案不重抓。下一步是回覆使用者當次任務，若要部署則先處理 T02。

## 5. 下次更新格式

以新觀測替換本頁現況，保留歷史收據連結。每次補齊「時間與時區｜使用者範圍與核准是否已消耗｜Git 或來源基線和差異｜已改檔案｜本次實跑及沿用結果｜現役與隔離差異｜阻擋、下一步和任務 ID」。缺證寫待確認，若任務狀態改變，同步更新 TASKS。
