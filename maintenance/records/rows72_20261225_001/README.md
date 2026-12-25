# r072 收盤時沒有即時收件的夜盤也下載

工作識別 `rows72_20261225_001`。2026-12-25 製作，離線完成，未部署。依據 [D23](../../../docs/DECISIONS.md)。

## 緣由

原 r072 只有在收盤時仍在收件的夜盤才會下載永豐整夜 Tick。Collector 中途停止或整晚沒有運作的夜盤，因此永遠不會補。使用者決定也要下載，並清楚標示總口數未核對。

## 三種標示

`GapRepairPlan.reference` 與 `GapCoverageProof` 都寫 `basis`。

| basis | 情況 | 能證明什麼 |
|---|---|---|
| `SHIOAJI_LIVE_TOTALS_V1` | 收盤時仍在收件 | 整夜口數相符，格式與原 r072 相同 |
| `SHIOAJI_LIVE_ROWS_V1` | 收到部分成交，沒有收到收盤 | 到最後一筆即時成交為止，逐列與累計口數都相符 |
| `SHIOAJI_HISTORY_ONLY_V1` | 整晚沒有即時收件 | 無法核對 |

後兩種一律 `total_verified: false`。`minute_ohlcv_verified` 與 `ordered_groups_verified` 也是 `false`。

- `live_total` 是最後一筆即時成交的累計口數，`live_total + unverified_lots == volume`，收盤尾列計入。
- 切分依累計口數，不用時間。`verified_until` 只供顯示，含毫秒與 `+08:00`，沒有即時收件時為 `null`。
- 沒有成交的整分鐘列在 `minutes_without_trades`，不使用 `empty_minutes`，因為沒有證據。

| 情況 | coverage_verified | reason | 帳本 | SourceCompleteness |
|---|---|---|---|---|
| LIVE_ROWS，沒有尾列 | true | 無 | VALIDATED／COMMITTED | `CLOSED_NIGHT_TOTAL_UNVERIFIED` |
| LIVE_ROWS，有尾列 | false | `night_post_session_verified` | FAILED／COMMITTED，待審 | `UNKNOWN` |
| HISTORY_ONLY | false | `night_total_unverified` | FAILED／COMMITTED，待審 | `UNKNOWN` |

判斷「總口數未核對」一律看 `GapCoverageProof.total_verified is False`。沒有這個欄位，代表是已核對的格式。`coverage_verified: true` 在 LIVE_ROWS 只涵蓋即時收件的部分與其中的缺口。

## 何時下載

- 該夜盤期間的每一次 Collector 執行都讀取完成才會查詢。還有讀不到的執行時標示 `night_live_source_unread`，先不查詢。每個夜盤只查一次，不要用在較弱的核對上。
- 整晚沒有收件時，合約取該盤開始時尚未到期的最近月，依交易日曆的到期日。
- 收盤後 20 分鐘、流量、時段與次數限制都不變。

## 限制

- 最後一筆即時成交之後若永豐資料有缺漏或錯誤，不會被發現。
- 只涵蓋最近三個已結束盤別內的夜盤。電腦連續關機更久時，更早的夜盤不會自動補。
- 2026 年 1 月至 6 月的六個舊夜盤目標沒有即時收件，合約也已到期，這次沒有改變它們的處理。
- 即時資料本身標有順序或時間疑義時，仍不查詢。
- Trading Engine 會拒收 HISTORY_ONLY，以及任何一分鐘沒有成交的夜盤，只略過該晚。

## 部署條件

**必須先安裝並讀回支援新格式的 Trading Engine，再部署 r072，r073 也一樣。** Trading Engine 專案表示，現役 Engine 會讀 `reference.zip_sha256`，三種 basis 都沒有這個欄位，連 `SHIOAJI_LIVE_TOTALS_V1` 也會讓整次績效更新中止。

## 結果

`run_tests.py r072 <樣本目錄>`：41 項通過。唯讀使用現役資料，發布與帳本都寫在隔離的暫存目錄，沒有網路或券商呼叫。

- 真實案例：12/23 夜盤（12/22 15:00 至 12/23 05:00），r061 在 22:11 停止。即時收到 146,430 口，占整夜 268,115 口的 54.6%，與永豐歷史資料逐列相同，其後 121,685 口標為未核對。
- 即時收件部分少一筆、價格不同或回應提早結束，都會被拒收。
- 模擬整晚沒有執行、有一次執行讀不到、到期換月及同一毫秒內切分。
- 無尾列的樣本是把同一夜盤的尾列移除而成，不是券商原始回應。
- 樣本 manifest 在 `samples/`（不入 Git），其中的檔案路徑是已刪除的暫存位置。
