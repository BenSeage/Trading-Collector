# Collector 固定入口

現行 IMDC-001-r063 使用 C:/Users/bg012/trading-collector/tools/collector-operations。使用 Collector Status.bat 查詢狀態，服務啟動後的 Dashboard 為 http://127.0.0.1:5191/ 。[獨立路徑核對](../../migration/20261222_independent_01/README.md) 列出現行依賴及驗證範圍。

以下舊說明僅供追溯，不適用於現行路徑、連接政策或埠號。

# Collector 日常操作：正式 r008

固定目錄：`C:\Users\bg012\tmf-analyzer\tools\collector-operations`。直接雙擊即可。

|入口|行為|
|---|---|
|Start Collector.bat|已運行只開Dashboard；未運行時依已核准長期政策，短確認當前Session／owner及共享配額，再建立新Run與獨立收據；一次登入，不自動重登。|
|Open Dashboard.url|開啟 http://127.0.0.1:5190/ ，不登入。|
|Collector Status.bat|唯讀核對同Run／Boot、Writer、Queue、資源及歷史原因。|
|Stop Collector.bat|透過原CLI請求正常停止，等待在途工作、排空、持久化及logout；不強殺、不清UNKNOWN。|

目前來源：IMDC-001-r008，SHA `534f3625156c97a606872ca643e74db068b928d168a85e24c6e27609b26da7fb`；Python `C:\Python311\python.exe`。

集中版本綁定為`collector-current.json`。長期設定Template與政策在r008；每次啟動的實際Config／Authorization由原Metadata的`active_start.json`指向`starts/<new-run>/`，Status及Stop自動共用該指標。不要逐一修改BAT或重用舊一次性收據。

長期政策有效至撤銷、來源或重要政策改變，已取代新r008的固定12/10期限；舊r007授權及收據保持不變。當前容量不是永久0：每次從互動入口核對，不輸入密鑰或帳號。其他應用改變Session或共享歷史使用前先協調；目前程式仍精確比對expected_connections，合規增減也可能觸發原安全停止，沒有自動放寬。

共享歷史上界不明可輸入`?`，允許安全Live，歷史保持blocked。恢復歷史按鈕不能解除共享配額、UNKNOWN、資料review或盤曆review。沒有合格證據時不要修改舊批准／lease／hold來解鎖。

C工作高24／低16GiB、C最低50GiB、D最低100GiB，每5秒內建監督。封存及C重複副本留存政策已於2026-12-06明確核准：僅r008自有且乾淨關閉至少24小時、D完整SQLite逐位還原及Metadata登錄通過、保留最近1庫後才可依水位釋放。不得刪D唯一副本、舊來源、legacy或研究保留段；水位非硬上限。

STOP_BLOCKED時保留程序並人工接管；不要用工作管理員強殺，不連續點擊以重試登入。關閉Start或Status視窗不會停止背景Collector。啟動log在本目錄`logs/<時間-ID>/`。

本次正式啟動證據與必要觀察見 [r008操作收據](../../research/independent_market_collector_20261206_008/operations/long-term-activation-20261206_001/OPERATION_REPORT.md)。原r007操作說明已保留於本目錄`binding_backups/20261206T130819.859430Z/README.before-r008.md`。不修改Trading Engine或其Acceptance。

## r009正式版本

目前集中collector-current.json指向IMDC-001-r009。Windows開機任務已由使用者在本機安全介面完成PASSWORD註冊，Enabled／READY；下次正常開機才驗證實際行為，不要用Task強制停止Collector。Start／Stop／Status與Auto Start Status沿用固定入口；共享歷史配額不明時Live可運行，歷史保持blocked。
