# r076 停止後能結束並恢復

2026-12-28，Asia/Taipei。以 r075 為基礎。**已離線封存，未安裝，現役未變更。** 已併入 [MTX 待核對的修正](../mtxreview_20261228_001/README.md)，也包含 r075 的[更早日期](../older75_20261225_001/README.md)。換版見 [切換工具](../switch76_20261228_001/README.md)。

- Source `341f2795b48d655dfcd32bf162e0dd1e80c819ae9f7291fef4aa967dcef0d513`
- `SOURCE_MANIFEST.json` `5b6251e4179e25e5adebcb09711c26e5097f5f40c921fd773bf294d82aa65543`
- Dashboard Build `531fd3accf603d0699906edafc9147cbe4d444a1b2a2b977e48c3f6b1ab6c181`（與 r075 相同）
- Retention Policy `6ab30dea2f6669e2aec73cd969d4d554f05b8f0c9e9f7b4d8ce2be6d76e4091d`（只多列入本版自己的來源）
- 槽收據 `77c213edf6e1f535851e9e230e2f5382c06177999aaa3c8870c131726bff26b1`
- Source 不含 `policies/mtx_review`，該目錄由程式內的雜湊與槽收據保護。

## 查明的原因

| 停止 | 起因 | 依據 |
|---|---|---|
| 12/25 22:02 | 網路中斷超過 60 秒 | `stop_reason=SDK_reconnect_deadline`，同時段 Windows 有 DNS 逾時與 Wi-Fi 重設紀錄 |
| 12/27 07:22:51 | 登入滿 24 小時，憑證到期 | `TokenError: Token is expired`，`own_SDK_session_failure` |

兩次的行情檔都已完整關閉。連線失效後 `logout()` 必定失敗，`owner.stop` 因此沒有產生停止收據，程序停在 `STOP_BLOCKED` 等人處理。程序還在，自動恢復就判為 `recovery_existing_owner_or_start`。

## 修正

- `owner.py`：只有在連線已中斷、憑證失效或登入未完成，而且行情檔完整關閉時，才接受無法登出並結束。收據寫明 `logout_called: false` 與 `session_lost`，不宣稱已登出。其他登出失敗仍保留現場。
- `service.py`：該次連線責任記為 `SESSION_LOST`，不記為 `CLOSED`。下次啟動仍須先由既有流程確認舊程序已結束。
- `recovery_watchdog.py`：接受上述收據，並把憑證到期列為可恢復。這兩種連線問題可以重複恢復，仍受每小時 1 次、每日 3 次及冷卻時間限制。Windows 沒有網際網路時先等待，不消耗次數。
- `recovery_watchdog.py` 的次數計算：跨重開機時改以實際經過時間計算舊紀錄的年齡。每小時 1 次、每日 3 次不變，同一次開機內仍用不受校時影響的時鐘。
- `collector_operations.py`：自動恢復後若遇停電，下次啟動不再被舊的恢復紀錄擋住。手動停止時說明無法確認登出。
- `scheduled_close.py`：每日關機接受同一種收據，並如實記錄沒有登出。

**行為改變**：憑證到期後會自動重新登入一次，這在 r075 以前需要人工處理。安裝前須向使用者說明並取得核准。

**取代的舊設計**：r035 至 r075 只計入開機後的時間，用來防止時鐘被往前調，r042 的研究測試也如此要求。這台電腦每晚關機，2026-12-28 日盤中斷時，12/11 至 12/21 的恢復因此仍占滿每日額度，自動恢復沒有接手。改用實際時間後，若重開機且系統時鐘同時被往前調，次數可能提早釋放。這個取捨須在安裝核准時說明。

**限制**：`network_ready` 只看 Windows 的連線狀態，不能證明券商可登入。券商端停擺時仍可能用掉恢復次數。每小時 1 次的限制不變，因此同一小時內第二次中斷要等到限制解除。

## 測試

`run_tests.py work` 執行真正的服務迴圈，只替換券商介面、授權與 Windows 身分。沒有載入 SDK、沒有連外、沒有讀取正式資料。

- 2026-12-28 約 10:30，`work` 52 項通過。09:13 時 `r075` 4 項通過，後者重現「停止收件但不結束」。
- 手動停止的說明文字沒有專屬測試。
- 14:37 至 14:42 對封存槽 r076：本修正 52、mtxreview 41、older75 37、mtx74 50、hist73 47、fix65 29、night66 30、archive68 31、gap69 16、tick70 13、day72 25、cal71 4 項通過，rows72 與 tail72 通過，UI 43 項通過。
- hist73 的測試讀取現役帳本，因多了 12/28 而失敗，r075 同樣失敗。已改為只取 12/25 12:00 以前的紀錄，產品未改。
- 未驗：真實網路中斷、真實憑證到期、Windows 工作實際觸發。
