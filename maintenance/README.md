# Trading Collector 獨立維護

正式基線為 `IMDC-001-r063`，使用 [原有操作入口](../tools/collector-operations/)。[source](source/) 是獨立程式副本。保留原 C:\Python311、產品 runtime、toolchain 下的 Node 24、鎖定套件及 Windows 原生編譯依賴。此目錄不需另一套產品的 node_modules、全域 Vite 或舊研究工作區。不要把本機資料與設定外送。

## 讀回與離線建置

從產品根目錄執行。使用新的短代號，前一步成功才執行下一步。

```powershell
Set-Location -LiteralPath 'C:\Users\bg012\trading-collector'
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\check-installed.py
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\build.py next01
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py update next01
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py verify next01
```

- 編譯先執行 tsc 再執行 Vite。輸入、產物及記錄在 `toolchain/builds/<代號>`，已核實的程式包和收據在 `slots/<代號>`。CURRENT.json 僅選取離線副本，失敗不會切換。
- 當程式有變更，先在 `source/src/independent_collector/__init__.py` 指定新且尚未安裝的 VERSION。位址以本產品 releases 下的目標版次計算。更新程式產生來源、Dashboard、操作入口、長期政策、自動啟動及恢復政策的綁定。新政策待核准。相同基線重建會驗證能否精確復現。
- 既有版本的單次搬遷腳本含特定前版條件，不要用於通用更新。正式切換保留原核准、正常停止收據、Owner 退出、鎖、埠、備份及資料品質檢查。對應 `payload/product` 至新的 releases 版本，核對設定、監督、排程與操作入口後才可切換。不得自行核准政策、重設流量或覆蓋 Metadata、在途責任、憑證與行情。維護命令不啟動服務。

## 基線回復

```powershell
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py restore back01
& C:\Python311\python.exe -I -B -X utf8 .\maintenance\release.py verify back01
```

從 [baseline.json](baseline.json) 綁定的本機封存解出全新副本，重核所有程式及三組工具。正式回復仍須確認目前資料格式相容、政策及授權適用，不回退行情、資料庫或執行狀態。保留稽核收據中舊位址的映射。

[本次驗證紀錄](records/detach-20261223_001/WORK_LOG.md)
