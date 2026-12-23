# Trading Collector

[獨立建置、更新與回復](maintenance/README.md)

**r063 已完成獨立路徑修正。** 日常操作請使用 [固定入口](tools/collector-operations)。[獨立運行核對及回復](migration/20261222_independent_01/README.md) 記載現行來源、05:40 關機交接與隔離測試。

2026-12-22 23:58 已移除 tmf-analyzer 下的 71 個舊目錄連接點。請直接使用本目錄的 [啟停工具](tools/collector-operations/README.md)、[系統匣](tools/collector-tray/README.md)、[分盤核驗](tools/collector-months/README.md) 和[研究資料](research)。既有收據中的舊路徑只供身分核對，請保留共用實例鎖。

## 原搬遷紀錄

以下為搬遷時點的歷史說明，原關機綁定與連接使用情況以後續修正為準。


2026-12-22 完成 IMDC-001-r063 安裝與實體搬遷。交付時為 STOPPED_CLEAN，這份文件是搬遷時點的說明。

## 日常操作

- [操作目錄](tools/collector-operations) 內有 [狀態](tools/collector-operations/Collector%20Status.bat)、[啟動](tools/collector-operations/Start%20Collector.bat)、[停止](tools/collector-operations/Stop%20Collector.bat) 及 [Dashboard](tools/collector-operations/Open%20Dashboard.url)。重新登入桌面時，系統匣捷徑指向 tools/collector-tray。
- 服務啟動後，Dashboard 位於 http://127.0.0.1:5191/ 。停機時以狀態入口的生命週期為準，最後一筆健康取樣仍可能顯示前一 Run 的數值。
- Boot、Start、Recovery 和 05:40 關機任務已指向新目錄。舊的 05:11、05:12 單次工作停用。本次沒有啟動服務。下次 Windows 開機仍保留原自動啟動設定。
- **05:40 關機已修正**　搬遷當晚的跨版本關機限制已解除。r061 正常停止且 r063 尚未啟動時，僅本次已綁定的完整關閉證據可通過。Windows 任務、現場鎖及關機前檢查已核對，實際關機仍須符合 Windows 原有條件。詳見 [關機入口修正](migration/20261222_close_01/README.md)。

## 目錄及相容性

- releases/IMDC-001-r063 保存安裝程式，runtime/deps 保存本機依賴。一般操作使用 tools/collector-operations 的現行設定。系統 Python 仍為 C:/Python311/python.exe。
- research 保存版本、安裝與驗證證據。research_live 保存原即時資料、Metadata、租約、排程及恢復帳本。D:/market-data-independent 的行情與封存保留原處。
- tmf-analyzer 的 71 個原位置為相容目錄連接。舊收據、跨專案讀取元件和原始路徑仍會經過這些連接。保留原連接及共用實例鎖，不可遞迴清理舊路徑。請勿將本機憑證、帳本及備份提交至版本庫或對外分享。
- 七策略的 Engine 留在原專案，只同步共用的離線讀取元件。11/30 的舊 005 研究亦保留原處。

## 交付核對

- [搬遷總收據](migration/FINAL.json) 記錄版本、備份、D 槽原址、停機、任務、預留政策與正式離線資料讀回。[逐目錄清單](migration/TRANSFER.json) 和 [檔案核對](migration/FILES_VERIFIED.json) 供追溯。
- [四項排程綁定](migration/TASKS_BOUND.json) 與 [Windows 獨立核對](migration/WINDOWS_CHECKED.json) 的 XML 摘要一致。第一次讀回 WINDOWS_FINAL.json 把關機任務未設定的工作目錄與空字串比較，補充讀回已區分原值並核對 XML。任務設定核對不代表已關機。
- [讀取元件](migration/READER_APPLIED.json) 已套用。六個夜盤仍待建立索引，十個夜盤共 28 個空白分鐘仍待原月獨立證據。停機期間無實際派送、行情收件或線上 Dashboard 驗證。
- 回復須在受控停機且沒有在途責任時辦理。保留最新資料，先備份並核對現行帳本。參照 migration/previous-location、migration/reader-backup 及原切換收據，核對來源絕對路徑、工作目錄、版本政策與排程後再回復。不可用安裝前的舊資料庫覆蓋後續資料，也不可直接執行已消耗的單次換版工具。
