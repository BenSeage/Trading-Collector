# r068 → r069 切換工具

工作識別 `switch69_20261224_001`。使用者 2026-12-24 16:08 核准一次。 沿用 [r068 工具](../switch68_20261224_001/README.md) 的步驟。

## 與 r068 工具的差異

- 允許不同的檔案改為九個歷史補抓相關模組（含版本檔）。
- 移除只適用於 15:17 那次停止的例外。舊版必須正常停止並通過關閉核對。
- `open_market_accepted` 在 Collector 運行中也有效，但只限核准檔明列的這一次。沒有此項仍要求休市。

## 執行順序

1. 使用者同意後，`make_binding.py` 重寫 `BINDING.json`，再建立 `APPROVAL.json`。
2. 使用者在 `bind_tasks.ps1` 視窗輸入一次 Windows 密碼。
3. 先執行 [`adopt_tail.py apply`](../gap69_20261224_001/README.md)，再依序執行 `check`、`prepare`、`stop`、`install`、`start`。

## 驗證

`run_tests.py` 的 11 種情境一次只跑一組，避免影響現役磁碟。10 種首次通過。「停止前阻擋」情境首次失敗，因測試改動的 `schedule.py` 已列入允許差異，改用 `state.py` 後該組重跑通過（23 項）。因此沒有整套一次全過的 `tests.json`。
