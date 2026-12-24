# r069 → r070 切換工具

工作識別 `switch70_20261225_001`。**2026-12-25 00:32 已核准，當日 09:00 至 14:00 執行，尚未執行。** 沿用 [r069 工具](../switch69_20261224_001/README.md) 的步驟。

## 與 r069 工具的差異

- 允許不同的檔案改為 `common`、`dashboard`、`gap_coverage`、`owner`、`service` 五個模組、版本檔與 Dashboard。
- 設定只允許 `live_channels` 一項新差異，並核對新版確實只收三項 `Tick`。
- `start` 先等舊程序退出，最多 60 秒，避免 12/24 16:11 首次被擋的情況。仍只送出一次啟動。

## 時段

- 預設要求休市。盤中切換須在核准檔另列 `open_market_accepted`。
- 封存進行中會拒絕停止，不會用掉 r063、r066 的重做機會。
- 使用者須在場輸入一次 Windows 密碼。Collector 登入一次。

## 執行順序

1. 使用者同意後，重跑 `make_binding.py`，再建立 `APPROVAL.json`。
2. 使用者在 `bind_tasks.ps1` 視窗輸入一次 Windows 密碼。
3. 依序執行 `check`、`prepare`、`stop`、`install`、`start`。

## 驗證

`run_tests.py` 一次完整執行，12 種情境、148 項檢查全部通過，現役入口、四項工作與 Owner 前後相同。最多兩組同時以低優先權執行。2026-12-25 00:13 臺北對現役唯讀執行 `check`，只剩「未核准」與「非休市」兩項阻擋。真實切換尚未執行。
