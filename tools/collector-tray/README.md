# Collector Windows 系統匣

獨立的 Windows 原生 WinForms NotifyIcon 工具。系統匣只讀取既有狀態頁的本機 API；頁面無法連線時，由固定的 `Collector Status.bat` 核對是否有已確認正常停止的收據。按下啟動或停止才呼叫固定操作目錄的對應 BAT，沿用原本的准入和正常停止流程。停止確認的預設按鈕為取消。

## 使用

- 雙擊 [啟動系統匣](<Start Collector Tray.bat>)。同一個 Windows 會期只保留一個圖示。Windows 若收合新圖示，可從右下角的「顯示隱藏圖示」查看。
- 雙擊圖示可開啟狀態頁面。右鍵可開啟狀態頁面、查看狀態、啟動收集器、正常停止收集器或結束系統匣。
- 綠色代表已確認正在正常運行。黃色代表啟停中、降級、未知或快照已過期。紅色代表已確認的核心故障或停止受阻。灰色需要已確認的正常停止，API 沒回應時先顯示黃色。
- [啟用登入自動啟動](<Enable Tray Login Startup.bat>)、[停用登入自動啟動](<Disable Tray Login Startup.bat>)及[查看設定](<Tray Login Startup Status.bat>)只處理目前帳戶的系統匣捷徑。此帳戶已完成設定。原 `IMDC Collector Boot` 工作排程維持原定義。

結束系統匣或 Windows 登出時，系統匣不會要求 Collector 停止。2026/12/08 所核對的現役 Collector 位於 Windows 互動會期，實際登出仍可能結束該會期內的程序。此次沒有登出或變更現役 Collector 的啟動方式，也沒有實際觸發登入自動啟動。

## 驗證與維護

- 使用凍結的 [zh-TW 共用翻譯表](../../research/independent_market_collector_zh_tw_20261208_001/dashboard/src/zh-TW.json) 解讀狀態與原因。系統匣新增的按鈕與提示文字放在 [本地翻譯檔](tray.zh-TW.json)。
- 離線契約涵蓋狀態顏色、快照過期、時鐘倒退、啟停假 BAT、跨程序單一實例、既有狀態 BAT 輸出及背景操作時的 UI 訊息迴圈。
- 在實際 Explorer 只移除測試圖示，再送出系統匣重建通知，核對 WinForms 重新登錄。正式圖示已在目前 Windows 互動式桌面向 Explorer 登錄。未重啟 Explorer，未呼叫現役 Collector 的啟停入口。

重建使用 Windows 內建 .NET Framework 編譯器。重建前先從選單結束系統匣。

```powershell
powershell.exe -NoProfile -File '.\tools\collector-tray\Build Tray.ps1'
powershell.exe -NoProfile -File '.\tools\collector-tray\tests\Verify Tray.ps1' -Native
```

含 `-Native` 的驗證需要在登入 Windows 桌面後執行，測試會短暫顯示一個獨立圖示。

