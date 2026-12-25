# r073 → r074 切換與退回工具

工作識別 `switch74_20261225_001`。**未執行，核准檔尚未建立。** 使用者 2026-12-25 16:28 已同意部署 r074，條件是支援 r074 的 Trading Engine 先安裝並讀回，且在休市時段執行。範圍：停止並重新啟動一次、登入一次、更新四項 Windows 工作、開始下載 MTX。核准尚未使用。 沿用 [r073 工具](../switch73_20261225_001/README.md) 的步驟，停止、啟動、登入各一次，並更新四項 Windows 工作。內容見 [r074 紀錄](../mtx74_20261225_001/README.md)。

- 設定只多開啟 `historical_mtx_enabled`，`historical_products_enabled` 加入 MTX。
- **部署前提**：認得 r074 的 Trading Engine 已安裝並讀回。現役 Engine `p008-ticks-20261225_002` 只釘選到 r073（`context-sync-night/verify_tail.py` 的 `PRODUCERS`、`SELF_CHECKED`、`SEVERAL`）。讀碼確認，尚未實測：r074 取得的夜盤若因收盤尾列待審，會以 `tail_unaudited_producer` 拒收，該夜盤不發布，績效更新把該盤標為來源衝突但繼續處理其他盤。沒有尾列的夜盤與日盤不受此檢查影響。
- 須在休市時段執行，結束時間距下次開盤至少 30 分鐘。
- `make_binding.py` 只讀取現役指標與 Windows 工作，產生 `BINDING.json`。部署前若現役有變，須重做。

## 退回

- 退回 r073 後停止下載 MTX，已下載的檔案與紀錄保留，r073 不讀取它們。TMF 不受影響。
- r073 不能發布或結清 MTX 下載。因此有 MTX 請求在途、結果未明或尚未發布時，`rollback` 會在停止前拒絕。先在 Dashboard 暫停歷史補齊，等該筆完成再執行。

## 驗證

- `run_tests.py`：13 種情境、164 項通過，現役前後相同，160 秒。含已有 MTX 紀錄時退回 r073：TMF 下載佇列與日期畫面和沒有 MTX 時相同。
- 第一次演練有兩個情境失敗，原因是測試仍以 r073 的異動清單與畫面欄位比對。修正測試後完整重跑通過，工具未改。
- 現役唯讀 `check` 的阻擋項目見 [交接快照](../../../docs/HANDOFF.md)。壓縮封存進行中時會拒絕停止，須等該份完成。
