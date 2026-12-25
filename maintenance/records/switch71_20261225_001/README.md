# r070 → r071 切換工具

工作識別 `switch71_20261225_001`。**已於 2026-12-25 07:51 執行完成，核准用畢。** 使用者 07:49 核准直接更換。沿用 [r070 工具](../switch70_20261225_001/README.md) 的步驟，只更換版本與允許不同的檔案。

- 允許不同的模組為 `boot_start`、`calendar_manager`、`night_plan`、版本檔與 Dashboard。設定內容不變，只有版本路徑不同。
- 執行順序：核准後重跑 `make_binding.py` 並建立 `APPROVAL.json`，使用者在 `bind_tasks.ps1` 輸入一次 Windows 密碼，再依序執行 `check`、`prepare`、`stop`、`install`、`start`。
- `run_tests.py` 對最終版完整執行一次，12 種情境、148 項檢查通過，現役前後相同。先前在休市日執行時有三個情境失敗，原因是測試直接用真實盤曆代表盤中。現已改為自建盤中時段，判定條件未放寬。
- Collector 停止並啟動一次，登入一次。須在休市時段執行。
