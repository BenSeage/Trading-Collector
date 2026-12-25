# r071 → r072 切換工具

工作識別 `switch72_20261225_001`。**未核准、未執行。** 沿用 [r071 工具](../switch71_20261225_001/README.md) 的步驟，只更換版本與允許不同的檔案。

- 允許不同的模組為 `calendar_manager`、`service`、`dashboard_projection`、`gap_coverage`、`gap_worker`、`history`、`night16`、`night_plan`、`night_proof`、`night_receipts`、版本檔與 Dashboard。設定內容不變。
- 封存工作進行中時，`check` 會回報 `archive_processing` 並拒絕停止，須等封存空檔。
- Collector 停止並啟動一次，登入一次，更新四項 Windows 工作。須在休市時段執行。
- 最終版演練 12 種情境、148 項通過，現役前後相同。先前一次因替換版本號誤改測試的合約月份而失敗，已修正。另一次有一個情境在啟動時遇到 `PermissionError`，重跑未再發生，見 T28。
- **部署前提**：必須先安裝並讀回支援新格式的 Trading Engine。現役 Engine 讀不到 `zip_sha256` 會中止整次績效更新，三種 basis 都一樣，見 [rows72](../rows72_20261225_001/README.md)。
