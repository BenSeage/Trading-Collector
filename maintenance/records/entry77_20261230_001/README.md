# r077：開機工作等待操作鎖，四項 Windows 工作改用固定入口

2026-12-30，Asia/Taipei。已寫入 `maintenance/source`，未安裝。

## 開機未啟動

- 2026-12-30 07:25:06 `IMDC Collector Boot` 以 `Blocked` 結束，收據沒有原因。`IMDC Collector Recovery` 每分鐘執行一次，也使用 `operation.lock`。原程式搶不到鎖就放棄。
- 隔離重現：鎖被占用時，r076 的開機工作立刻放棄，收據的類型與原因欄和當天相同。當天沒有直接紀錄，所以仍屬推論。
- 修正：`operation_lock` 新增 `wait`。只執行一次的三項工作會等待，開機最多 120 秒、手動啟動 20 秒、每日關機 60 秒。人工操作與 Recovery 照舊立即拒絕。收據會寫明是哪項檢查。

## 更版不再改 Windows 工作

- 原本工作內容寫著版本資料夾，每次更版都要重新登錄，Windows 因此要求密碼。
- 新增 `windows/task_entry.py`，安裝時放在 `tools/collector-operations`。它依 `collector-current.json` 執行該版本的程式，並拒絕 `releases/<版本>` 以外的位置。四項工作改用 `boot`、`start`、`recovery`、`close` 四個固定參數。
- **安裝 r077 那一次仍須輸入密碼**，之後不必。日後版本不得更改此檔的位置與參數。
- 退回 r074 需再改一次工作，也需要密碼。

## 測試

`run_tests.py` 20 項通過，`run_tests.py r076` 2 項重現原問題。沒有載入 SDK、連外或寫入 Windows 工作。未驗：真實開機、真實 Windows 工作經固定入口啟動。
