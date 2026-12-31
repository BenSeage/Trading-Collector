# Collector 交接快照

**2026-12-31 14:35，Asia/Taipei。r078 已離線封存，未安裝。現役仍為 IMDC-001-r077，14:29:31 讀回運行中且已連線，120,752 筆全部寫入，錯誤與漏失 0。** 協調者判斷離線製作可復原而先行，使用者尚未答覆。

- **內容**：寫入卡住時最多等 60 秒，佇列過半提早停止。見 [紀錄](../maintenance/records/stall78_20261231_001/README.md) 與 [D31](DECISIONS.md)。
- **封存**：槽 `r078a`，Source `8d3178f31d9e6d600f8af975bce56a94e763a0332e74edcb99b88032cc8b5de4`，SOURCE_MANIFEST `849103853f0b1c715de51d22dbd85f6a7e65def1d94bfc63a7e272d96935c16b`，receipt `c29df94f0c0fd468e7c92e1f9d50828ce8804ad3a5ae730cae76abbb560d72c4`，594 檔驗證通過，`slots/CURRENT.json` 指向它，offlineOnly。**槽 r078 作廢，不得安裝。**
- **測試**：新測試 51 項通過，舊測試結果與兩組因帳本變動而失敗的測試見紀錄。
- **切換工具**：[switch78](../maintenance/records/switch78_20261231_001/README.md) 14:37 演練 11 種情境 123 項通過，未執行。
- **安裝前還缺**：Trading Engine 支援版（須先裝好，否則 r078 下載的夜盤會被拒絕）、使用者核准（停止、啟動、登入各一次，C 槽釋放清單加入 r078 來源）。更版不需要 Windows 密碼。
- **下一個安全動作**：等使用者答覆與 Engine 支援版，在 1/1 05:00 至 1/4 08:15 的休市時段安裝。編輯前 HEAD 與上游為 `95e86c0`。

**2026-12-31 14:20，Asia/Taipei。現役仍為 IMDC-001-r077，運行中且已連線。日盤 10:00 因寫入停滯停止一次，已自動恢復，TMF 與 MTX 缺口已補齊，TX 無法補。** 本次只做唯讀核對，沒有啟停、登入或安裝。

- **日盤中斷**：10:00:16.4 起一次 commit 停住約 15.5 秒，10:00:32 以 `writer_commit_progress_unavailable`（`no_commit_progress`）停止，97,133 筆全部寫入，佇列最高 333，錯誤與漏失 0。自動恢復 10:03:33 登入一次，10:03:36 起重新收件。現役 Run `IMDC_R077_20261231T020333Z_54f3d8c6`，PID 55576。14:05:22 讀回 120,752 筆全部寫入，錯誤與漏失 0。
- **今日缺口**：TMF 1,992 口、MTX 1,026 口，歷史檔區間內口數相同，已補齊。TX 338 口無法補。TMF 整盤 426,782 口、MTX 201,295 口，都等於即時累計。
- **昨晚夜盤**：MTX 兩段缺口需 532 與 119 口，歷史檔內相同，已補齊。
- **TMF 整盤檔 `d1eaf0eb…`**：有 2 筆 13:45:00.030 的收盤邊界成交，狀態為 PARTIAL，已由 HCB-002 裁決允許後續歷史工作。Trading Engine 是否接受未驗。
- **停滯線索（T42）**：Windows Update 09:59:54 安裝 Microsoft Store 應用程式更新並建立系統還原點，10:00:14 掛載 C 槽陰影複製，10:00:31 開始處理它，與停滯時間吻合。因果未證實。01:45 與 02:48 沒有這類紀錄，起因仍不明。09:17:36 另有約 5.3 秒完全沒有收到行情，之後補到，口數連續，屬不同表現。趨勢科技防毒累計讀取量很大，只是線索。
- **MTX 更早的歷史**：已開始。14:05 已查 33 個平日，存檔 30 日，最早到 2024-06-12。2024-07-15 為 `history_validation_or_publication_failed`，原因未查。
- **未驗**：05:20 真實關機與開機經固定入口（T41）、登入到期後的真實自動重新登入。
- **下一個安全動作**：由使用者決定 T42 的處理方式。編輯前 HEAD 與上游為 `a333966`。

**2026-12-31 07:30，Asia/Taipei。現役為 IMDC-001-r077，運行中且已連線。** 使用者 07:20 核准「Engine 支援版 08:00 前裝好就裝 r077，否則啟動 r074」，登入一次，07:25 由本人在 Windows 視窗輸入密碼。核准已用畢。

- **前提**：Trading Engine `p008-r077-20261231_001` 07:23 安裝。本機唯讀核對其現役 `context-sync-night/verify_tail.py`，r077 的 Source 與 SOURCE_MANIFEST 雜湊和封存相符，檔案雜湊與它的 `binding.json` 相符。
- **安裝**：r074 已於 05:20 自行停止，因此沒有再停止。07:26:36 確認停止完整，07:27:05 安裝，07:27:06 四項 Windows 工作改為固定入口。以後更版不需要 Windows 密碼，但**退回 r074 仍需要**。收據在 `maintenance/records/switch77_20261230_001/run/`。
- **啟動**：Run `IMDC_R077_20261230T232716Z_67da0d74`，PID 60028，Source `08e249c3…`，登入一次。07:27:20 讀回 12 筆全部寫入，錯誤與漏失 0。自動恢復已接上（STANDBY）。
- **新行為**：登入到期或誤停後會自動重新登入，每小時最多 1 次、每天最多 3 次。C 槽釋放清單加入 r077 來源。
- **待確認**：12/31 夜盤整夜下載（兩段缺口）、08:45 開盤收件、真實關機與開機經固定入口、真實自動重新登入。
- **下一個安全動作**：唯讀確認上列項目。編輯前 HEAD 與上游為 `1f4401d`。

**2026-12-31 07:15，Asia/Taipei。r074 目前沒有執行，08:45 開盤前須經使用者同意啟動。r077 未安裝，等待 Trading Engine 支援版與使用者答覆。** 只做唯讀核對，未啟停、登入或安裝。

- **停止**：Run `IMDC_R074_20261230T185007Z_24603625` 於 05:20:03 依排程正常停止並登出，21,707 筆全部寫入。自動恢復狀態為 `recovery_fault_requires_operator`，不會自行啟動。
- **電腦沒有關機**：關機工作結果 1，收據 `tools/collector-operations/logs/scheduled-close/163f0732….failure.json`，階段 `drain`、代碼 `Blocked`。因此沒有開機觸發。07:13 以相同條件重測，關閉核對已通過，啟動檢查沒有在途工作，推測當時舊程序仍在退出（T41）。
- **夜盤中斷兩次**：01:45:45 `no_commit_progress`、02:48:46 `oldest_pending_limit`（最舊待寫 16.9 秒），均為 `writer_commit_progress_unavailable`，寫入錯誤與漏失 0。自動恢復於 01:47:39、02:50:07 各登入一次。缺口約 01:45:45 至 01:47:41、02:48:45 至 02:50:10，尚未用歷史補齊，TX 無法補（T42）。
- **r077 安裝前核對**：綁定重做後內容未變。檢查剩四項未過：一項是尚未核准，三項是 Collector 未運行，後者由核准檔的 `already_stopped` 處理。
- **下一個安全動作**：Engine 支援 r077 並讀回、使用者同意後，最晚 08:00 開始安裝，08:15 前完成。趕不上時，經使用者同意啟動 r074 一次。編輯前 HEAD 與上游為 `1ef8bb0`。

**2026-12-30 14:05，Asia/Taipei。r077 已離線封存並通過測試，未安裝。現役仍為 IMDC-001-r074，14:02:42 讀回運行中、已連線，233,640 筆全部寫入，錯誤與漏失為 0。**
- **日盤**：08:45 至 13:45 收件無中斷，TMF、MTX、TX 最後即時累計 197,615、100,898、43,085 口。當日歷史 TMF `d51a5f04…`（13:55:10）、MTX `3e39df00…`（13:56:18）均 VALIDATED，日夜盤都有資料。日盤與夜盤口數都和即時累計相同（夜盤 TMF 198,707、MTX 85,960）。TX 不下載歷史。
- **12/29 夜盤缺口**：MTX 18:10:12.219 至 19:10:06.642 需補 3,907 口，歷史檔區間內正好 3,907 口，已補齊。TX 962 口仍未補，因為 TX 不下載歷史。
- **r077 封存**：槽 `r077b`，Source `08e249c3cbe742947e2a635e7838760334681480fe5e88fc2bf67402177b44a2`，SOURCE_MANIFEST `d8a4e864064970495a9736771113f06036435e5286a40dc1b3e74c88c334b965`，receipt `3214b692c42f56fcfbc10e15654e8868c81a5e3f6c2138416e109b5c05c5afc3`，594 檔驗證通過，`slots/CURRENT.json` 指向它，offlineOnly。**槽 r077 與 r077a 作廢，不得安裝。**
- **內容**：T38 等鎖誤判（含主迴圈的第二條停止路徑，見 [lock77](../maintenance/records/lock77_20261229_001/README.md)）、T39 開機撞鎖、T40 固定工作入口（見 [entry77](../maintenance/records/entry77_20261230_001/README.md)），以及 r076 的全部內容。
- **對 r077b 的測試，13:56 至 14:02 全部通過**：lock77 19、entry77 20、stop76 52、mtx74 50、hist73 47、mtxreview 41、older75 37、archive68 31、night66 30、fix65 29、day72 25、gap69 16、tick70 13，cal71、rows72、tail72，UI 43，[切換演練](../maintenance/records/switch77_20261230_001/README.md) 13 種情境 167 項。
- **未驗**：真實等鎖停頓、真實自動恢復與重新登入、真實開機、真實 Windows 工作經固定入口啟動。
- **下一個安全動作**：維持 r074。Trading Engine 2026-12-30 14:05 回覆（協調者轉述）須改版才支援 r077，先裝 r077 可能使夜盤資料在收盤核對時被拒絕，時程未定。等它安裝支援上列 Source 的版本並讀回，重做 `make_binding.py`，再向使用者約休市時段並取得核准。須說明：停止、啟動、登入各一次，之後會自動重新登入，C 槽釋放清單加入 r077 來源，最後一次輸入 Windows 密碼。r077 安裝前，每次開機後要核對 Collector 已啟動。編輯前 HEAD 與上游為 `3fbb06d`。

**2026-12-30 08:02，Asia/Taipei。開機自動啟動失敗，07:59 經使用者同意以 r074 啟動一次、登入一次，現在運行中且已連線。r076 未安裝。** Run `IMDC_R074_20261229T235914Z_1aec632d`，PID 19516。07:59:22 讀回 12 筆全部寫入，錯誤與漏失為 0。該次核准已用畢。未驗：08:45 開盤收件。
- **關機**：昨晚的 Run 於 05:20:05 因 `scheduled_shutdown` 正常停止，已登出，資料完整。07:23:51 開機。
- **開機啟動失敗**：`IMDC Collector Boot` 07:25:06 結束碼 2，收據 `20261229T232506-cbe655c2.failure.json` 只有類型 `Blocked`，未記錄是哪項檢查。未建立啟動收據，也沒有登入。07:28:15 `start --check-only` 通過。推論為與每分鐘 02 至 03 秒執行的 `IMDC Collector Recovery` 爭用 `operation.lock`，開機工作搶不到鎖即放棄，未證實。r076 的 `boot_collector.py` 相同。見 T39。
- **看門狗**：`recovery_fault_requires_operator` 是因為上次為排程正常停止，並非故障，也不需清除任何紀錄。
- **整夜 TMF**：請求 `0b552ece62144e51bdc012d162d44bd6` 於 08:01:14 開始、08:01:24 完成，VALIDATED／COMMITTED，131,540 筆、198,707 口，與即時累計總量相同，840 分鐘。昨晚 18:10 至 19:10 的缺口已包含在內。整夜資料須收盤滿 20 分鐘（05:20）才允許下載，與 05:20 自動關機同時，因此通常在次日開機後才下載。
- **r076 未安裝**：使用者 07:58 指示直接裝 r076，並要求不要再詢問 Windows 密碼。更新四項 Windows 工作必須輸入密碼，安裝工具沒有免密碼方式，因此依所選選項改用 r074。要再安裝須先解決這項，見 T40。
- **下一個安全動作**：08:45 後唯讀核對收件。13:45 收盤後離線製作 r077（T38、T39、T40），並核對 MTX 當日歷史。編輯前 HEAD 與上游為 `ffb7399`。

**2026-12-29 19:13，Asia/Taipei。夜盤已恢復收件，TMF 缺口已補齊。現役仍為 IMDC-001-r074。** 使用者 19:09 同意後，以固定入口啟動一次、登入一次，19:10:07 起重新收件。該次核准已用畢。Run `IMDC_R074_20261229T111003Z_666dc7fb`，PID 56720。19:12:40 讀回 864 筆全部寫入，錯誤與漏失為 0。
- **缺口**（以前後累計成交量計算）：TMF 9,228 口，18:10:12 至 19:10:07，請求 `a4c57391d9ae4f24a8f27cb4d610297d` 於 19:12 補回，VALIDATED／COMMITTED，區間內 5,999 筆、9,228 口，完全接上。MTX 3,907 口，12/30 13:56 由當日歷史補齊。TX 962 口，不補。
- **會再發生**：停止的原因見下一則與 T38，尚未修正，r076 也沒有修正。再發生時自動恢復同樣不會接手，須由使用者同意後重新啟動。
- **r076 時段**：先前提議的 12/30 14:00 至 14:30 未獲確認。改為建議先把 T38 併入再一次安裝。
- **T38 修正**：同日晚間 完成離線修正，候選 15 項通過，並在 r076 重現今晚的停止，見 [紀錄](../maintenance/records/lock77_20261229_001/README.md)。未併入 `maintenance/source`，未封存。
- **下一個安全動作**：12/30 13:45 收盤後，併入為 r077、跑完既有測試並封存，再取得 Engine 支援與使用者核准。開盤時段不做大量磁碟讀寫。編輯前 HEAD 與上游為 `92e3d35`。

**2026-12-29 18:42，Asia/Taipei。夜盤收件中斷，Collector 18:10:12 自行停止，現在沒有在收件。已請使用者同意重新啟動一次、登入一次，尚未答覆，未做任何操作。** 停止的是 IMDC-001-r074，Run `IMDC_R074_BOOT_20261228T230551Z_bad3938a`，PID 24568 已結束。
- **狀態**：停止原因 `writer_commit_progress_unavailable`，正常登出，318,387 筆全部寫入，錯誤與漏失為 0。最後收到 TMF 18:10:12.750、MTX 18:10:12.241、TX 18:10:10.257。
- **直接原因**：`last_progress_check` 為 `fifo_status_lock_timeout`。`service.py` 讀取佇列狀態時，最多只等內部鎖 10 毫秒，一次等不到就回報錯誤，`resource_supervision.py` 隨即停止收件，沒有重查。停止當時佇列為 0，已收到的資料全部寫入，屬誤判。鎖當時為何被占用未查明。停止前幾秒有數筆寫入約 0.1 秒，未證實相關。
- **自動恢復未接手**：看門狗每分鐘回報 `recovery_writer_closure_unqualified`，它只接受 `no_commit_progress` 逾時或 `oldest_pending_limit`。r076 的 `service.py` 與看門狗判斷相同，裝了 r076 也會發生。
- **缺口**：三商品自 18:10:12 起缺即時 Tick。TMF 啟動後可自動補回，MTX 待當日歷史，TX 不補。
- **下一個安全動作**：取得同意後，以固定入口啟動一次。之後離線修正，見 T38。編輯前 HEAD 與上游為 `79a357c`。

**2026-12-29 14:22，Asia/Taipei。r076 今日未安裝，現役仍為 IMDC-001-r074，未啟停、未登入。** 使用者 13:02 確認今日 14:00 至 14:30 的時段。13:10 協調者轉告，使用者選擇先裝 Trading Engine，因此暫緩。Engine 安裝於 13:57 中止（該專案自述），之後再問使用者是否仍要今天安裝，到最晚開始時間 14:20 未收到答覆。
- **已備妥**：14:00 `check` 沒有任何阻擋，`prepare` 完成，`releases/IMDC-001-r076` 已複製到現役旁邊，固定入口仍指向 r074，政策仍為未核准。`APPROVAL.json` 只到今日 14:30，過後工具會拒絕執行。
- **改期前**：須使用者確認新時段，再更新 `APPROVAL.json` 的時段與引用，重跑 `make_binding.py` 比對。密碼視窗最多保留到今日 18:03，改期後須重新輸入。
- **日盤**：Run `IMDC_R074_BOOT_20261228T230551Z_bad3938a` 收到 13:45:00，263,754 筆全部寫入，錯誤與漏失為 0。當日歷史 TMF `05c4b9cb80ed40358ee077bf1b7b3ae1`、MTX `1c96c89557674307bba2b975c520c95c` 均為 VALIDATED，含日夜盤。逐筆口數未與即時收件比對。
- **下一個安全動作**：與使用者確認 12/30 的時段。編輯前 HEAD 與上游為 `009a7ea`。

**2026-12-29 08:47，Asia/Taipei。昨夜關機、今早開機與開盤收件均正常。現役仍為 IMDC-001-r074。r076 的 Engine 前提據該專案自述已滿足，待使用者確認安裝時段。** 只做唯讀核對，未啟停、登入或改動。
- **關機與開機**：「每天 0500 自動關機」05:20:02 執行，結果 0，05:20:47 系統關閉，下次 12/30 05:20。07:04:34 開機，`IMDC Collector Boot` 07:05:49 啟動。Run `IMDC_R074_BOOT_20261228T230551Z_bad3938a`，PID 24568。
- **收件**：08:46:15 為 RUNNING／CONNECTED，5,173 筆全部寫入，錯誤、漏失、佇列溢位均為 0，TMF、TX、MTX 都持續收到 Tick。
- **夜盤**：04:41:34 與 04:41:40 各有一筆 Connection 事件，內容未判讀。TMF 04:41:13 至 04:41:56 的區段由請求 `bfdc55045acf4c84ab1a87c08da30cf5` 取得 32 筆。整個夜盤由請求 `b37adcf1d3044aeb9fac4a7ed11a1c18` 取得，VALIDATED，159,382 筆、240,463 口。TX、MTX 該時段未核對。
- **Engine**：該專案自述（未在此查證）於 08:38 裝好支援 r076 的版本，r074 與 r076 都能讀。限制是只通過隔離測試，斷線收據由 r076 程式改寫而來，沒有用真實的 r076 收據驗證。該專案請求盤中避免中斷收件。
- **時段**：今日 14:00 至 14:30 可行，須在使用者確認後執行，且本人在場輸入 Windows 密碼。昨日收盤後的歷史下載約 13:57 完成。08:46 唯讀 `check` 的阻擋只有 `final_approval_missing` 與 `market_not_closed_through_window`。`BINDING.json` 重做後相同。
- **下一個安全動作**：使用者確認時段後建立 `APPROVAL.json`，收盤後再次 `check`，通過才換版。編輯前 HEAD 與上游為 `9327e0a`。

**2026-12-28 14:50，Asia/Taipei。r076 已離線封存，未部署，15:19 取得有條件核准。現役仍為 IMDC-001-r074，Run 未動。** r076 以 r075 為基礎，併入停止後恢復、恢復次數計算及 MTX 待核對三項修正。Source `341f2795b48d655dfcd32bf162e0dd1e80c819ae9f7291fef4aa967dcef0d513`，SOURCE_MANIFEST `5b6251e4179e25e5adebcb09711c26e5097f5f40c921fd773bf294d82aa65543`，槽收據 `77c213edf6e1f535851e9e230e2f5382c06177999aaa3c8870c131726bff26b1`。`slots/CURRENT.json` 為 `r076 / offlineOnly=true`，`maintenance/source` 現為 r076。
- **測試**：新舊測試全部通過，見 [紀錄](../maintenance/records/stop76_20261228_001/README.md)。[切換工具](../maintenance/records/switch76_20261228_001/README.md) 演練 13 種情境 167 項通過，第一次有 1 種情境失敗，原因推測為程序編號重用，未證實。14:49 對現役唯讀 `check`，阻擋為 `final_approval_missing`，以及距夜盤開盤不足 30 分鐘。
- **核准**：使用者 2026-12-28 15:19 同意安裝 r076，條件是 Trading Engine 先支援並讀回，且在休市時段執行。範圍為停止並啟動一次、登入一次、更新四項 Windows 工作，並允許之後在斷線或憑證到期時自動重新登入。尚未執行。時段待 Engine 讀回後與使用者確認，最早 12/30 早上（08:15 前完成，07:45 前開機）或當日 14:00 至 14:30。`APPROVAL.json` 屆時才建立。
- **安裝前提**：Trading Engine 先支援並安裝認得 r076 的版本。該專案 14:52 回覆（自述）：雜湊相符，Engine 本體不必改版，只有背景的夜盤尾盤核對工作要加入 r076，預計 12/29 休市時測試，再請使用者核准。在它裝好並讀回前先換 r076，需要尾盤複核的 TMF 夜盤會被拒收，因此維持 r074。核准時須說明自動重新登入與次數計算的取捨，見 [D28](DECISIONS.md)。
- **未驗**：真實斷線、真實憑證到期、夜盤查詢與更早日期的真實回應。
- **下一個安全動作**：等 Engine 支援版讀回，與使用者確認時段，再於休市換版。12/29 開盤後唯讀核對 05:20 關機、開機啟動與收件。編輯前 HEAD 與上游為 `b0dcc34`。

**2026-12-28 14:36，Asia/Taipei。MTX 待核對與失敗日期的離線修正完成，交由 r076 合併。現役仍為 IMDC-001-r074，未啟停、登入或改動。** 14:21 至 14:29 以低優先權單一程序唯讀重放 147 日，全部可判定，不必重新下載。帳本副本讀回：588 日已存，待核對 17、失敗 0，這 17 日各缺一個假日前的夜盤。
- **測試**：候選 122 項、帳本副本 2 項、`real_ledger` 6 項通過。版本字樣仍是 r075，須在 r076 槽重跑。
- **不單獨安裝 r075**：它會讓更早的日期遇到同樣問題。使用者 12/25 19:16 的核准只及於 r075，r076 需要新的核准。
- **未驗**：夜盤查詢與更早日期的真實回應、MTX 分鐘線比對。見 [紀錄](../maintenance/records/mtxreview_20261228_001/README.md)、[T37](TASKS.md)、[D27](DECISIONS.md)。
- **下一個安全動作**：併入 r076、對其槽重跑測試並封存。編輯前 HEAD 與上游為 `b99b2f71c50b6d65465906b0d33dd2f5a5004bf169b4a9cccb90f3263349544f`。

**2026-12-28 14:03，Asia/Taipei。現役仍為 IMDC-001-r074，日盤收完，TMF 歷史 588／588 日，缺 0 日。只做唯讀核對，未啟停、登入或改動。** Run `IMDC_R074_20261228T022433Z_9eefb940`，PID 4344。10:24:35 後持續收到 13:45:00，沒有新中斷，142,671 筆全部寫入，錯誤、漏失、佇列溢位均為 0。
- **TMF 當日歷史**：請求 `cd55ed7fd6d947bda4cb79953cf26637`，13:55:14 完成，VALIDATED／COMMITTED，189,730 筆、275,961 口，與即時收盤累計量相同，含上午中斷段。13:45:00.015 的 1 筆 1 口依 HCB 隔離。
- **夜盤**：該檔只含日盤，屬假日後的既有情形。12/24 夜盤由請求 `ea7bb835105c42a3b73de6445a977121` 接上，840 分鐘、164,265 口。
- **MTX 當日歷史**：請求 `1fe75324f33e4cf2add3671fb10c0378`，13:56:49 完成，149,339 口，與即時收盤累計量相同。已存 582／588 日，失敗 6 日未變。TX 缺 832 口，未補。
- **缺口索引**：已更新，TMF 日盤缺口為 0，10:18 至 10:24 列為已補 5,635 口。
- **下一個安全動作**：使用者 12/29 08:30 前開機，開盤後唯讀核對 05:20 關機、開機啟動與收件。離線部分等 MTX 待核對的修正定案後併入 r076。編輯前 HEAD 與上游為 `ddaf31a`。

**2026-12-28 10:31，Asia/Taipei。現役仍為 IMDC-001-r074。日盤中斷 6 分 18 秒後已恢復，TMF 缺口已補齊。** 10:18:17 收到最後一筆，隨後以 `writer_commit_progress_unavailable` 自行停止，196,634 筆全部寫入，正常登出，程序結束。使用者 10:24 同意後，以固定入口啟動一次並登入一次，10:24:35 起三商品重新收件。該次核准已用畢。Run `IMDC_R074_20261228T022433Z_9eefb940`，PID 4344。10:29:58 讀回 7,684 筆全部寫入，錯誤、漏失、佇列溢位均為 0。
- **原因**：C 槽寫入變慢，10:17:54 至 10:18:20 單次最長約 9.8 秒，平常約 4 毫秒。與 Trading Engine 專案 10:16:19 及 10:17:50 開始的兩組完整測試重疊，屬時間吻合的推論。該專案表示 13:45 前不再跑完整測試。該專案 14:06 補充（自述，未在此查證）：其測試的資料庫寫回主檔從約 10:18:05.7 停頓到 10:18:19.4，當時兩組測試各最多 8 個工作同時寫入 C 槽。14:00 至 14:03 改以最多 3 個工作重跑，期間 Collector 正常。真正起因仍未證實。
- **缺口**：TMF 缺 5,635 口，10:26:35 自動補回，請求 `75b8df5ad7a340039537d9d4de4aedcb`，與前後累計成交量完全接上。TX 缺 832 口、MTX 缺 2,965 口，未補。缺口索引因上一個收件檔讀取逾時，暫列 TMF 自 08:45 起缺 161,642 口，並非資料遺失。
- **自動恢復未接手**：重開機後只以開機時間計算舊紀錄的年齡，12 月中旬的恢復仍占每日 3 次額度，回報 `recovery_budget_exhausted`。見 [T36](TASKS.md)。
- **憑證**：依上次約 24 小時到期推算，本次約在 12/29 10:24 到期，落在日盤中。須在夜盤收盤後到 08:45 前重新登入，例如關機再開機。
- **每日關機已恢復**：使用者 10:31 同意，12:50 由本人以管理員身分啟用「每天 0500 自動關機」。12:50:47 讀回為 Ready，下次 12/29 05:20，動作與觸發時間未變，`IMDC Collector Boot` 仍為啟用。使用者須在 12/29 08:30 前開機。未驗：12/29 實際關機與開機。
- **下一個安全動作**：14:02 唯讀核對整日 TMF 下載與進度。13:45 至 14:20 不重啟或換版，Trading Engine 專案要用當日資料。編輯前 HEAD 與上游為 `39b2aee`。

**2026-12-28 09:02，Asia/Taipei。現役為 IMDC-001-r074，開盤收件正常。只做唯讀核對，未啟停、登入或改動。** Run `IMDC_R074_BOOT_20261227T230715Z_1663e82f`，PID 2080，07:07 隨開機啟動。TMF、TX、MTX 第一筆均為 08:45:00.070，09:01:17 讀回仍持續收件，已接收 32,641 筆全部寫入，錯誤、漏失、佇列溢位均為 0。
- **MTX 歷史**：595 筆查詢於 08:21 全部送完，587 日中已存 581 日，其中 138 日待核對。6 日失敗，原因均為 `source_time_order_decreased`：2024-08-14、08-15、08-29、08-30、11-22、2025-09-09，與 TMF 已另行處理的順序異常日相同。不自動重查，沒有未明請求。r074 已無 MTX 待辦，往前延伸須等 r075。
- **TMF 優先**：由程式條件與隔離測試確認，尚未觀測到自然競爭。
- **休市期間自行停止兩次，未影響任何交易時段，原因已查明**：12/25 22:02 是網路中斷超過 60 秒，12/27 07:22:51 是登入滿 24 小時後憑證到期。連線失效後無法登出，程序因此不結束，自動恢復也不接手，直到使用者關機。現役 r074 仍有此問題。「每天 0500 自動關機」工作當時為**停用**，最後變更於 12/27 01:22，12/28 12:50 已由使用者啟用。修正以 r075 為基礎製作中，預定 r076，未安裝。見 [T35](TASKS.md)、[紀錄](../maintenance/records/stop76_20261228_001/README.md)。
- **未驗**：12/28 收盤後 TMF 當日歷史。編輯前 HEAD 與上游均為 `2e608d9363f216cf3db6e0394019f09f0ab830537154a6e39576f73c8439c65c`。**下一個安全動作**：14:30 後唯讀核對 TMF 進度。

**2026-12-25 18:58，Asia/Taipei。r075 已離線封存，未部署。現役仍為 IMDC-001-r074，Run 未動。** r075 在 587 日的 MTX 完成後，繼續往 2024-07-29 之前下載到永豐能提供的最早日期，不用期交所資料，見 [D26](DECISIONS.md)、[T34](TASKS.md) 與 [紀錄](../maintenance/records/older75_20261225_001/README.md)。Source `997ce83614f2870e843ed08a6ceeeb6e2d6780901f0bdeb8756072e80120d277`，SOURCE_MANIFEST `196cc41c11e9749bcc1a304583f83eb4cb3826550446e5ba49486b5960aba9b6`，槽收據 `d18478ddb97cca6b47eaa55e3181532304f97667e6a99530e26836242829a149`。`slots/CURRENT.json` 為 `r075 / offlineOnly=true`。新測試 37 項與全部舊測試通過，[切換工具](../maintenance/records/switch75_20261225_001/README.md) 演練 13 種情境 164 項通過，現役前後相同。18:51 對現役唯讀 `check`，唯一阻擋是 `final_approval_missing`。現役 MTX 已存 29 日到 2026-11-16，沒有失敗，本週期流量用到上限後等待 12/28 08:00 重置。未驗：早年真實回應、MXFR1 實際最早日期、12/28 開盤收件。沒有啟停、登入或改動排程。編輯前 HEAD 與上游為 `34ce2a293f1150b1b1b9a210ec93a0614d12954de8f825d20f05c9131254b831`。使用者 2026-12-25 19:16 同意換版，條件是認得 r075 的 Trading Engine 先安裝並讀回，且在休市時執行。範圍為停止並啟動一次、登入一次、更新四項 Windows 工作。尚未執行，`APPROVAL.json` 未建立。**下一個安全動作**：等認得 r075 的 Trading Engine 安裝並讀回，再於休市時換版，需使用者在場輸入一次 Windows 密碼。587 日完成前換版即可，晚裝不損失資料。

**2026-12-25 18:14，Asia/Taipei。10 份舊收件檔已依使用者 17:52 的核准刪除，C 槽釋放 39.46 GB。** 只含成交的副本 0.64 GB 存於 `D:\market-data-independent\trades_only_v1`，逐份還原核對後才刪原檔，核准已用畢。現役 r074 未啟停，18:13 讀回運行中且已連線，漏失與錯誤為 0，歷史下載進行中。狀態中的 r044 封存失敗項目待清單更新後消失，尚未觀測。見 [紀錄](../maintenance/records/trades24_20261225_001/README.md)。編輯前 HEAD 與上游為 `6623949dec6de3c315d3c717712232ec7742a521e2b6c816734d05b6cbac31af`。

**2026-12-25 18:10，Asia/Taipei。現役為 IMDC-001-r074，運行中且已連線，正在下載 MTX 歷史逐筆。** 依使用者 16:28 的核准執行。前提已在本機唯讀核對：現役 Trading Engine 為 `p008-flat-20261225_001`，安裝檢查通過，實際的 `verify_tail.py` 已釘選 r074 的 Source 與 SOURCE_MANIFEST，內容與其安裝計畫相符。17:53 使用者輸入 Windows 密碼，之後正常停止 r073（行情保存完整），17:54:16 安裝，四項 Windows 工作改指 r074，17:54:21 啟動並登入一次，17:54:25 核對通過並解除維護抑制。Run `IMDC_R074_20261225T095420Z_a78579fe`，PID 16396，Source `d3da37ccd24d5ced3819eaef6b9e6f381073530f1acd9084abc13cce28d76dc2`。核准已用畢，備份與收據在 `maintenance/records/switch74_20261225_001/run`。**MTX 實證**：17:56 第一筆真實回應通過核對並發布，18:09 已存 6 日（2026-12-17 至 12-24），失敗 0，其中 12/21、12/22 因收盤後各有 2 筆、1 筆成交而標為「待核對」，資料已保留。TMF 維持 587／587 日，待補 0。**進度估計**：每日約用 7.3 MB 流量，扣除 10% 保留與 TMF 的 128 MiB 後，每個流量週期約 46 日，全部約需 13 個週期，約三週（以前 6 日推算，較早日期成交量可能不同）。部署前估計的 10 至 11 小時沒有正確計入流量上限，已更正。啟動後曾顯示「歷史儲存需要審核恢復」約 1 分鐘，之後因封存核對暫緩約 8 分鐘，均自行解除。**未驗**：12/28 開盤後三商品收件、TMF 新工作優先於 MTX 的現役情況、Trading Engine 讀取 r074 的新夜盤。編輯前 HEAD 與上游均為 `0f7df29069eb7745d7b0a26bbf0889d19df61063c714d48e23cf1fa3b689065a`。**下一個安全動作**：12/28 08:45 開盤後唯讀核對收件與 MTX 進度。退回 r073 須另行核准，且先在 Dashboard 暫停歷史補齊。

**2026-12-25 16:25，Asia/Taipei。r074 已離線封存，未部署。現役仍為 IMDC-001-r073，Run 未動。** r074 在 TMF 歷史補完後接續下載 MTX 歷史逐筆，範圍 2024-07-29 起 587 個交易日，見 [D25](DECISIONS.md) 與 [紀錄](../maintenance/records/mtx74_20261225_001/README.md)。Source `d3da37ccd24d5ced3819eaef6b9e6f381073530f1acd9084abc13cce28d76dc2`，SOURCE_MANIFEST `481fc09bc693a1434a21fdaa8c01c1bc1047608b7ea38cd19ab9038383bb874e`，槽收據 `fc4bfb79c40f1a8dc4b41a4eabe26c510eeacdf5a27e6b43077879f017c805a3`。TMF 資料格式不變。以 r074 槽執行新測試 50 項與全部舊測試，均通過。[切換工具](../maintenance/records/switch74_20261225_001/README.md) 演練 13 種情境 164 項通過，現役前後相同。16:24 對現役執行唯讀 `check`，阻擋為 `final_approval_missing` 與 `archive_worker_busy`（壓縮封存進行中，完成後自行解除）。沒有登入、下載、啟停或現役寫入。**未驗**：真實 MTX 回應、MXFR1 最早日期。編輯前 HEAD 與上游均為 `3feca9516fd20ecdffed117d5e130d3df38d71686d084e2f82b3d1edfe963904`。**部署前提**：現役 Trading Engine 不認得 r074，收盤有尾列的夜盤會被拒收，須先安裝支援 r074 的 Engine 並讀回，見切換工具說明。此段為部署前快照，部署結果見上方 18:10。

**2026-12-25 16:33，Asia/Taipei。舊有五檔的刪除清單已備妥，尚未刪除任何正式資料。** 現役 r073 未啟停或改動。C 槽 10 份沒有 D 槽封存的收件檔共 39.46 GB，已另做只含成交的副本 0.64 GB（本機 `maintenance/records/trades24_20261225_001/out`，不入 Git），11 份製作與核對通過，Engine 讀取測試通過，刪除工具只在暫存目錄演練。見 [紀錄](../maintenance/records/trades24_20261225_001/README.md) 與 [T24](TASKS.md)。編輯前 HEAD 與上游為 `4d58d355658dd3157aa15226133c4f95f24aefa95bbb4768c83d5bea88a918c2`。**下一個安全動作**：等使用者確認清單。沒有確認前不建立 `APPROVAL.json`，不執行 `remove.py apply`。

**2026-12-25 15:49，Asia/Taipei。現役為 IMDC-001-r073，運行中且已連線，歷史進度 587／587 日。** 使用者 15:40 核准直接由 r071 換到 r073，15:41 核對 Windows 密碼，15:41:53 確認 r071 正常停止且行情保存完整，15:42:14 安裝，15:42:16 四項 Windows 工作改指 r073，15:42:19 啟動並登入一次，15:42:22 核對通過並解除維護抑制。Run `IMDC_R073_20261225T074218Z_959fa57c`，PID 42652，Source `c68ec40fb2365c4de9b9ab4726d0178a6ac321f7461252b1e4bef3d43dd1234a`。核准已用畢，備份與收據在 `maintenance/records/switch73_20261225_001/run`。15:47 讀回：狀態頁顯示 100%，待核對、只有原始檔、缺資料均為 0 日，無待審抑制。工作、請求與發布三張表與切換前備份相同。15:47:22 完成啟動後盤點，外部變動 0，之後進行 r071 收件檔的封存。啟動後約 5 分鐘內曾顯示「歷史儲存需要審核恢復」，是盤點未完成，已自行解除。**未驗**：12/28 開盤後三商品收件、當日歷史下載、Trading Engine 讀取 r073 的新夜盤。**退回限制**：退回 r071 可能暫停全部歷史下載，須另行核准，見 [切換工具](../maintenance/records/switch73_20261225_001/README.md)。編輯前 HEAD 與上游均為 `7a2f9d0e230b7e1f72805a0e8078886a0fde29297dfd3e4c243862980656b84d`。**下一個安全動作**：12/28 08:45 開盤後唯讀核對收件，收盤後核對當日歷史進度。

**2026-12-25 12:40，Asia/Taipei。r072 已改版並離線重建，未部署。現役仍為 r071。** 依 [D23](DECISIONS.md)，收盤時沒有即時收件的夜盤也下載，標示總口數未核對。Source `d399738b917e1b3c543631539515323196c810aed7c5f88dca53ea60050d61cc`，SOURCE_MANIFEST `9d4877a1523c72333e80af44049770c1bd9442790da79b296c4ea99540bff9ff`，Dashboard Build `6be430c8acc0fa62b0a2960826b9f0d04ca22153be895fcc2686c30dce9b7278`，Retention Policy `24f87a5cd558e6ef6efea070610533e7062755a478c57e1d353b5386323e0a43`，槽收據 `60f7aa79232332862e393f3b8157fdb412bd964c8d794e3127e400c04cc410d4`。以 r072 槽重跑：rows72 41、tail72 40、day72 25、cal71 4、tick70 13、gap69 16、fix65 29、night66 30、archive68 31、UI 40 項通過，real_days 通過，切換演練 12 種情境 148 項通過，現役前後相同。舊版 Source `fe139bd5…` 作廢，槽改名為 `slots/r072a` 與 `slots/pre72a` 保留。沒有啟停、登入、下載或改排程，沒有核准部署。r073 須改以此版為基礎。編輯前 HEAD 與上游為 `416dea68d85944aeddf2925b538def3879ba2aa915f593d41c3eed2885b8d912`。**下一個安全動作**：等協調者通知新版 Trading Engine 已安裝並讀回，再請使用者核准部署 r072。

**2026-12-25 08:50，Asia/Taipei。現役為 IMDC-001-r071，運行中且已連線。r072 已離線建置，未部署。** 使用者 07:49 核准直接更換，07:50 核對 Windows 密碼，07:51 停止 r070、安裝、四項 Windows 工作改指 r071 並啟動，登入一次。Run `IMDC_R071_20261224T235104Z_6654d6c2`，PID 39652，Source `b292a9e3911dc91a06e1cc768aa828a3bd9922a44cedbd6fb7d1d1a9516ea09c`，核准已用畢，備份與收據在 `maintenance/records/switch71_20261225_001/run`。盤曆讀回 `ACTIVE_REVIEWED`。舊檔封存已恢復，r063、r066、r067、r068、r069、r070 均完成，只剩不在重做名單的 r044。

**12/24 夜盤**：AllDay request `ea7bb835105c42a3b73de6445a977121` 已取回並保存，帳本狀態維持 `FAILED` 與待審，不重查、不改寫。Trading Engine 於 08:16 自行修正，08:17 發布該盤（由另一討論串唯讀確認）。

**休市唯讀核對**（2026-12-25 12:16 至 12:25）：r063、r066 封存重做均成功，r063 的 C 槽原始檔已於 11:19 依政策自動釋放，D 槽封存檔仍在。TMF 12/24 夜盤兩段缺口已補回，MTX、TX 未補。r068、r069、r070 停止後均無殘留 WAL。T18 至 T20 完成。封存一度顯示暫停，是隔離測試造成，13:01 已自行恢復，見 [T32](TASKS.md)。未啟停、登入、改排程或重做。編輯前 HEAD 與上游均為 `d044049e26299fd06ad501d1b98b6733b44b3340d686e8d1fa7e6bab2bdf84de`。

**r073**（2026-12-25 13:05 的封存紀錄，已於 15:42 部署，現況見頁首）：以定案的 r072 為基礎，修正歷史進度停在 97%，副本驗證 587／587 日。Source `c68ec40fb2365c4de9b9ab4726d0178a6ac321f7461252b1e4bef3d43dd1234a`，`SOURCE_MANIFEST.json` `7710e184c79f5b1ea2a4d895ab50f8cd9e1986beb71e1e9ae03702d89817177a`。給 Trading Engine 的格式與 r072 相同。2026-12-25 15:33 Trading Engine 專案回報新版 `p008-ticks-20261225_002` 已安裝並讀回，支援 r072 與 r073（本專案未自行核對）。15:37 對現役重跑唯讀 `check`，唯一阻擋仍是 `final_approval_missing`。使用者 15:40 核准。`maintenance/source` 與 `slots/CURRENT.json` 為 r073，`slots/r072` 未動。見 [紀錄](../maintenance/records/hist73_20261225_001/README.md)、[T31](TASKS.md)。r071 直接換到 r073 的 [切換與退回工具](../maintenance/records/switch73_20261225_001/README.md) 於 13:30 完成，13 種情境 161 項通過。限制：退回 r071 後，歷史下載可能暫停，即時收件不受影響。r072 保留為備案。編輯前 HEAD 與上游均為 `306af99b49a2469f6f64171d81fadd91e863a923328888a8236339be060b9638`。

**r072**：夜盤逐筆與交易日曆都改以永豐為準，不再連線期交所，見 [D21](DECISIONS.md)、[D22](DECISIONS.md)、[T27](TASKS.md)。08:25 記錄的 Source `1ee5c408…` 已由此版取代。Source `fe139bd5a13e05ff6b9b29f72c905a953e38ca2186cce3ac7f093bf56747df08`，Dashboard Build `90646c65af364e28572c22922d4cbf41d4b8d589114b561066355c674e10a669`，Retention Policy `ec1051cf8f41f7a3dcf5c256209c7fbf358f7994e989b3a99ab25ca01609528d`，槽收據 `30219bcf944e73990e1047bae97dc6a2667c61cdd4e193a58a7e329e97bbfc0a`。隔離測試 tail72 40、day72 25、cal71 4、tick70 13、gap69 16、fix65 29、night66 30、archive68 31、UI 40 項通過，切換演練 148 項通過。真實資料核對見 [day72 紀錄](../maintenance/records/day72_20261225_001/README.md)。編輯前 HEAD 與上游為 `d378b54a1c618068e528e2f8ac3e6601f18f316761e9db5983ee61ebadad0af4`。下一個安全動作：等 Trading Engine 支援新格式後請示 r072 部署，並於 12/28 08:45 確認三商品 Tick 實收。

**2026-12-25 07:46，Asia/Taipei。現役仍為 r070，運行中且已連線。r071 已離線建置並通過隔離驗證，未部署。** r071 處理 T25、T26 及 12/24 夜盤的整夜補查，Source `b292a9e3911dc91a06e1cc768aa828a3bd9922a44cedbd6fb7d1d1a9516ea09c`，Dashboard Build `aecfaa05e36611cd52aa90097fb50ed57715804d8e6c485d8515d70fc8db3647`，Retention Policy `e5087114723844d9ceb1b9ac05aecc30070aadc24278a551eccbb94103012491`，槽收據 `e3982eb838d7a58d6adc978a120b103dbd08054740f036f98156661a9794e5c4`。隔離測試 cal71 36、tick70 13、gap69 16、fix65 29、night66 30、archive68 31、UI 40 項通過，切換演練 148 項通過。對現役唯讀 `check` 只剩未核准。**期限**：Trading Engine 需要 12/28 夜盤（12/24 15:00 至 12/25 05:00）的整夜逐筆，宜在 12/28 08:45 前完成。除部署 r071 外，還需使用者以瀏覽器下載 `Daily_2026_12_28.zip`，是否已公布尚未確認。補抓結果由「簡化並視覺化 Collector 介面」討論串核對。T22 未併入。編輯前 HEAD 與上游為 `ae85c6a5a580be5161f54be1cc6ad899eac42bacca225365570a151707e8348d`。下一個安全動作是取得部署核准。見 [r071 紀錄](../maintenance/records/cal71_20261225_001/README.md)、[切換工具](../maintenance/records/switch71_20261225_001/README.md)。

**2026-12-25 07:20，Asia/Taipei。現役為 IMDC-001-r070，運行中且已連線，只訂閱三商品 Tick。** 使用者 07:12 到場，07:14 核對 Windows 密碼。r069 已於 05:20 由每日關機正常關閉，因此沿用原核准範圍，把 `APPROVAL.json` 的起始時間提前至 07:12 並標明 `already_stopped`，未再送出停止。07:14 安裝，07:14:56 四項 Windows 工作改指 r070 並讀回，07:15 啟動並登入一次。Run `IMDC_R070_20261224T231457Z_7eefd3d8`，PID 28236，Source `34ee894eee25223f7581cd278b4577d182bafdd5a292527395c5107e6ef32337`。07:16 讀回訂閱事件只有三筆，錯誤、漏失與佇列為 0。該次核准已用畢。備份與收據在 `maintenance/records/switch70_20261225_001/run`。**未觀測**：開盤後的 Tick 實收，須等 12/28 08:45。

**待處理一**：期交所網站 07:15 起對程式回應 HTTP 403，並要求 Cloudflare 人機驗證，盤曆更新失敗。Collector 沿用原盤曆，但市場狀態視為未知，歷史補抓、缺口修補、舊檔重做與 C 槽釋放全部暫停。依 `calendar_manager.py`，即時事件沿用最後核對的標記並註明待審，不停止收件。下次自動檢查為 12/26 07:15。不得繞過人機驗證，不手改 `update_hold.json`。見 [T25](TASKS.md)。**待處理二**：07:03 開機工作以 `windows_boot_evidence_unavailable` 結束，r069 未自動啟動。推定為開機初期 Windows 查詢超過 8 秒上限，07:13 重查正常。r070 的同一段程式未改，可能再發生。見 [T26](TASKS.md)。編輯前 HEAD 與上游為 `db0c01188936abbee058e101120d3d1f5aa63a6f4c3f7c41dea5f6eb446bb24c`。下一個安全動作是離線處理 T25、T26，並於 12/28 開盤前確認已啟動。

**2026-12-25 00:33，Asia/Taipei。使用者 00:32 同意 r069 切換為 r070，尚未執行。** 範圍為 12/25 09:00 至 14:00，使用者 09:00 輸入一次 Windows 密碼後可離開，由 Agent 完成切換。包含停止並啟動一次、登入一次、更新四項 Windows 工作。不包含刪除舊有五檔的原檔。已重建 `BINDING.json`（內容不變）並建立 `APPROVAL.json`。00:33 唯讀 `check` 只剩「未到核准時段」與「非休市」兩項。現役仍為 r069，未啟停。編輯前 HEAD 與上游為 `7eac485e7c242d4c94dac1530d426aa97b7733905725a1fd412e09ab0cb69cae`。**下一步**：使用者表示「到了」後開啟 `bind_tasks.ps1`，密碼核對後等 r063、r066 重做結束、封存工作閒置，再依序執行 `check`、`prepare`、`stop`、`install`、`start`。見 [切換工具](../maintenance/records/switch70_20261225_001/README.md)。

**2026-12-25 00:27，Asia/Taipei。現役仍為 r069，收件正常。舊有五檔已唯讀盤點，未刪除任何資料。** 使用者 00:19 表示舊有五檔不用保存，見 [D19](DECISIONS.md) 與 [T24](TASKS.md)。00:20 另回覆 12/25 約 09:00 會在電腦前。r070 切換的確切範圍尚待同意，`APPROVAL.json` 未建立。預計流程：使用者 09:00 開機並輸入一次 Windows 密碼，視窗最多等待 5 小時，待 r063、r066 重做結束後切換。封存或釋放進行中時切換工具會拒絕停止。編輯前 HEAD 與上游均為 `d544a81222209b12f73831473899d414e106ccc2e0f99798ee64fa9ba85106ca`，工作樹乾淨。沒有啟停、登入或改動排程。下一則「既有五檔保留」已被取代。

**2026-12-25 00:20，Asia/Taipei。現役仍為 r069，r070 已離線建置並通過隔離驗證，未部署。** 使用者 00:05 要求不再收集 BidAsk。r070 只收三商品的 Tick，既有五檔保留。Source `34ee894eee25223f7581cd278b4577d182bafdd5a292527395c5107e6ef32337`，Dashboard Build `96c5fdd7bc2631b9a60e93cde6840f4a83446f92112a4f4f16f04479b5e61172`，Retention Policy `30dc620fb858f87cd0b1e8c448660756f177811f6188fec84212d01286753ec0`，槽收據 `51297d6cd0ae63775f59eb649f0bd808c79213cb929f0ddc0adcf4916f4e4163`。`CURRENT.json` 為 `r070 / offlineOnly=true`。唯讀核對 Trading Engine 安裝版，其五檔由自己的連線取得，不受影響。製作期間 r069 維持 `RUNNING / CONNECTED`，00:14 錯誤、漏失與佇列為 0。沒有啟停、登入、下載或改動排程。**切換前仍持續收集五檔。** 編輯前 HEAD 與上游為 `9aa32717c0da0aa685af4475617f3b99ef5edc3eeb3d8b095dfe8afee3126faf`，工作樹乾淨。下一個安全動作是由使用者決定切換時段，建議 12/25 白天開機且封存重做結束後。見 [r070 紀錄](../maintenance/records/tick70_20261225_001/README.md)、[切換工具](../maintenance/records/switch70_20261225_001/README.md)、[T23](TASKS.md)。

**2026-12-24 16:21，Asia/Taipei。今天的 TMF 夜盤缺口已全部補回，現役 r069 運行中且已連線。** 使用者 16:15 同意補登 r067。16:16:03 在 `jobs.sqlite3` 的 `archives` 新增一筆，寫入前另存該表 61 列，其他列未變，該次核准已用畢。16:19 自動查詢一次，Request `7ea27eaa003341699645ecbe86b42805` 為 VALIDATED。16:20:20 的索引中，15:16:52.354 至 15:43:32.778 的 3,453 口與重啟的 121 口均為 `repaired`，TMF 沒有剩餘缺口。查詢上限 4 次，共用 2 次。以 Trading Engine 的 `repaired_bars` 唯讀讀取正式資料，取得 15:17 至 15:42 共 26 根完整分鐘，沒有拒絕項目。缺口邊界的 15:16、15:43、16:11、16:12 不由補抓提供完整分鐘。**未補**：MTX 1,423 與 48 口、TX 327 與 12 口，以及所有五檔。**待查**：16:19:33 的掃描未納入 r068，兩段合成 8,350 口的缺口，查詢仍通過證明，下一次掃描恢復正常，見 [T22](TASKS.md)。

**2026-12-24 16:15，Asia/Taipei。現役為 IMDC-001-r069，運行中且已連線。** 依使用者 16:08 的核准，16:11:13 正常停止 r068，16:11:28 安裝完成，四項 Windows 工作已更新，16:12:00 啟動並登入一次。Run `IMDC_R069_20261224T081200Z_33d39e7c`，PID 69916，Source `d32857d029297e347321718c604fdf6982627136b2138070c9665cd4b8a12bee`。16:14:40 讀回錯誤與漏失為 0。首次 `start` 因舊程序尚未退出而被擋，沒有送出啟動要求，確認後重跑。**夜盤補抓已實證**：重啟造成的 TMF 缺口以查詢日 2026-12-25 取回，Request `1bde4a2ed29e4f43a659e8b3fb311205` 為 VALIDATED，121 口，索引已列為 `repaired`。**主要缺口 15:16:52 至 15:43:32 尚未補回**：`GapObserver._sources` 先取 12 筆封存清單再取 Owner，名額用盡，未登記封存的 r067 不會被讀到。等待使用者同意在 `jobs.sqlite3` 補登 r067 一筆，未同意前不得寫入。查詢上限 4 次，已用 1 次。

**2026-12-24 16:11，Asia/Taipei。現役仍為 r068，r069 已離線建置並通過隔離驗證，未部署。** 使用者 15:50 要求優先補回今日缺口，不等休市。r069 讓 TMF 夜盤缺口可在盤中以時段查詢補回，Source `d32857d029297e347321718c604fdf6982627136b2138070c9665cd4b8a12bee`，Dashboard Build 不變。16:03 讀回 r068 為 `RUNNING`，已收 23,256 筆，錯誤與漏失為 0。實際缺口為 TMF 15:16:52.354 至 15:43:32.778，3,453 口。使用者 16:08 同意併回 735 筆、今晚盤中切換 r069（登入一次）、查詢 TMF 缺口最多 4 次。16:08:46 已備份並併回，r067 共 26,775 筆，關閉紀錄註明不是正常關閉。編輯前 HEAD 為 `fac128d1685f697c29498c38cad3ed86360cfde29e52b208f0c764980a0470fd`。**進行中**：等待使用者輸入 Windows 密碼後切換。見 [r069 紀錄](../maintenance/records/gap69_20261224_001/README.md)、[切換工具](../maintenance/records/switch69_20261224_001/README.md)、[T21](TASKS.md)。

**2026-12-24 15:47，Asia/Taipei。現役為 IMDC-001-r068，運行中且已連線。** 使用者 15:37 核准直接部署 r068。15:43:15 安裝完成，15:43:30 啟動並登入一次，核對通過並解除維護抑制。Run `IMDC_R068_20261224T074329Z_d7835273`，PID 57732，Source `1949c66762ecbcf1f376ebe438902f31ab642f687ac35e2db086245502dd2fd5`，Dashboard Build `ec43c69d5dc770a8d9bbfbc7aabc41855afcf3cc1eb64716b157bc475ff0223a`，Retention Policy `32db08f9a4d4811b2d8c66780ccda84f89b9bad7a6a44a70173ee588fdeb03d7`，槽收據 `b9f07a28ff53b5918db65422c1d2600f0098ff68481975d4d8f6a1033694efc0`。15:45:49 讀回六通道均有非模擬收件，錯誤、漏失與佇列為 0。該次核准已用畢。內容見 [r068 紀錄](../maintenance/records/archive68_20261224_001/README.md)，步驟見 [切換工具](../maintenance/records/switch68_20261224_001/README.md)。**缺口**：實際漏收約 15:16:52 至 15:43:31。r067 關閉不完整，覆蓋索引未採用其收件，目前自 15:00 起整段視為缺口。r067 已提交的 26,040 筆與 735 筆緊急檔均保留，未併回，見 [T20](TASKS.md)。緊急檔的檔案 SHA256 為 `d8deabe1d0029470c61bc1ac3753d9169ef442bf510f13f188c6ae4de1f24c32`，下一則的 `1431b6de…` 是檔內記載的內容雜湊。**重做**：r063 與 r066 尚未重做。05:10 至 05:40 不開始封存，05:20 的關機工作已啟用並會於 12/25 執行，因此通常要等下次開機。**未觀測**：重做、TMF 補抓、換盤及 r068 的正常停止。編輯前 HEAD 為 `43faa78`。下一個安全動作是休市後唯讀核對重做與補抓，見 [T19](TASKS.md)。

**2026-12-24 15:20，Asia/Taipei。現役 r067 已停止，夜盤沒有收集，等待使用者同意啟動。** 15:17:08 因 `writer_commit_progress_unavailable` 自動安全停止並登出，PID 19732 已結束。**原因是 Claude Code 在盤中對 11 GB 的 r063 副本執行 r068 封存實測，佔滿 C 槽讀寫。** 測試已停止，兩份原始檔未改動。Run `IMDC_R067_20261224T054652Z_7eac9686` 收到 26,775 筆，26,040 筆已提交，735 筆存於該 Run 目錄的 `uncommitted_batch_*.json`，SHA256 `1431b6de49dd8c0c3d7f6760ea1097deb14d8f104fbc9e519823c67e666c5cd5`，尚未併回。自動恢復判定 `recovery_missing_clean_shutdown`，不會自動登入。唯讀核對：無 Owner、租約 `CLOSED`、無在途或未明查詢，`start --check-only` 通過。15:17 起的缺口須由後續 Run 辨識。r068 已離線建置，尚未完成交付，`CURRENT.json` 為 `r068 / offlineOnly=true`。下一個安全動作是取得使用者同意後啟動一次。見 [T20](TASKS.md)。

**2026-12-24 15:05，Asia/Taipei。r067 夜盤收件正常，另有兩個 Run 封存失敗。** 唯讀核對，沒有啟停、登入或改動資料。同一 Run 仍為 `RUNNING / CONNECTED`，TMF、TX、MTX 的 Tick 與 BidAsk 六通道均自 15:00:00 起有非模擬收件，15:04 已接受 11,610 筆並全部提交，錯誤、漏失與佇列為 0。這只證明開盤後數分鐘，不代表整個夜盤完整。新主畫面盤中狀態、時間軸、六通道與進度顯示正常。12/24 當日成交於 13:55 補抓並 VALIDATED。**封存**：r063 主檔 11.1 GB 於 14:02:44 開始、14:39:54 以 `interrupted` 失敗，推定為 1800 秒上限，見 [T19](TASKS.md)。r066 於 14:40:50 因 WAL 被拒，見 [T18](TASKS.md)。兩份原始檔都在 C 槽，程式不會自動重試。**C 槽釋放**：14:40 至 14:42 依 D12 釋放 R013 兩份與 R014 一份，D 槽封存與 `COMPLETED` 紀錄均在。編輯前 HEAD 為 `0bc3922`。下一個安全動作是取得使用者對 T18、T19 處理方式的同意。

**2026-12-24 14:28，Asia/Taipei。六個跨休市夜盤已下載，另發現 r066 關閉檔案留有未併回的 WAL。** 由 Trading Engine 專案的 Claude Code 唯讀核對，沒有啟停、登入或下載。13:56 至 14:01 由 r067 各派送一次，六個 Request 均為 VALIDATED，每筆的正式交易日與夜盤標記正確。查詢日 2026-01-01 為 839 分鐘，其餘五日均為 840 分鐘，`ContractVerified=False` 不變。12/24 整日亦已補抓。r066 的 `capture.sqlite3-wal` 為 11,882,112 位元組，資料已提交，關閉收據完整，但 `sqlite_archive.py` 會拒絕封存，Engine 也無法核對 12/24 日盤，見 [T18](TASKS.md)。編輯前 HEAD 為 `4a87404`。

**2026-12-24 13:50，Asia/Taipei。現役為 IMDC-001-r067，運行中且已連線。** 依使用者 10:41 與 10:50 的核准，13:46:19 正常停止 r066 一次，行情保存及尾端核對通過，13:46:41 安裝完成，13:46:44 四項 Windows 工作改指 r067，13:46:52 新 Owner 啟動並登入一次，13:46:57 核對通過並解除維護抑制。Run `IMDC_R067_20261224T054652Z_7eac9686`，PID 19732，Source `91401044a4c75d5eb935803506c533791d57935bb419f3be7a5a36ded829f556`。13:47 至 13:50 讀回 `RUNNING / CONNECTED`，Writer 正常，錯誤、漏失與佇列均為 0，六項訂閱已要求，新主畫面可開啟且無前端錯誤。啟動後短暫出現的 `history_storage_recovery_required` 於 13:48 自行解除，屬延後核對，不是故障。該次核准已用畢，沒有失敗、重送或回復。**尚未觀測**：開盤後六通道的實際收件、當日成交補抓、封存、換盤與真實缺口畫面。編輯前 HEAD 為 `894c156`，工作樹乾淨。下一個安全動作是 15:00 夜盤開盤後唯讀核對收件，見 [T17](TASKS.md)。下列以 r066 為現役的敘述是較早快照。

**2026-12-24 10:50，Asia/Taipei。使用者 10:41 核准今天將 r066 切換為 r067，10:50 同意提前到 13:46 開始，最晚 14:30，尚未執行。** Windows 密碼已於 10:50:53 核對，密碼視窗須保持開啟。 切換工具將開盤前餘裕由 1 小時改為 30 分鐘，並新增封存進行中不停止的檢查，另允許提前最多 5 小時輸入 Windows 密碼，重測 10 種情境、127 項通過。已知等待與最晚時間見 [切換工具](../maintenance/records/switch67_20261224_001/README.md)。下一則的 12/25 時段已被取代。

**2026-12-24 10:38，Asia/Taipei。r066 → r067 切換工具已製作並通過隔離測試，未核准、未執行。** 現役仍為 r066，PID 44972，10:36 讀回 `RUNNING / CONNECTED`，錯誤、漏失與佇列均為 0。10 種情境、124 項檢查通過，現役入口、四項工作與 Owner 前後相同。對現役唯讀執行 `check` 只剩「未核准」與「非休市」。沒有啟停、登入、下載或改動排程，沒有建立 `releases/IMDC-001-r067`。編輯前 HEAD 與遠端均為 `ea4445de9afae555bfe03004a13007742da376d29f7ea7700cdf36680bbbf57d`。步驟與限制見 [切換工具](../maintenance/records/switch67_20261224_001/README.md)。下一個安全動作是由使用者決定時段，目標為 12/25 白天休市。

**r066 切換來源補記**。08:33 至 08:34 的 r066 切換由 Trading Engine 專案的 Claude Code 工作階段執行，依據為該處 08:29 的使用者同意。Collector 專案的協調紀錄因此未同步。r066 已含 r065 的全部修正與 C 槽釋放範圍，r067 原樣沿用。10:36 唯讀查帳，r066 上線後尚無 C 槽釋放紀錄，唯一一筆釋放為 2026-12-12。

**2026-12-24 10:35，Asia/Taipei。r067 視覺化主畫面已離線建置並通過隔離驗證，未部署。** 使用者 10:25 同意預覽方向。`maintenance/source` 由 r066 前進至 r067，只改 Dashboard、版本號與留存來源清單。`CURRENT.json` 為 `r067 / offlineOnly=true`。編輯前 HEAD 與遠端均為 `b3e452ab57e18db38d51865ff16fe55581c0d459dd5197db2d91192eae954a69`。識別、測試與限制見 [r067 紀錄](../maintenance/records/ui67_20261224_001/README.md)。現役仍為 r066，沒有啟停、登入或下載。當時尚無 r066 至 r067 的切換工具，後續見 [T17](TASKS.md)。

**2026-12-24 08:34，Asia/Taipei。現役為 IMDC-001-r066，運行中且已連線。** 使用者 08:29 同意略過休市檢查並立即安裝。08:33:37 依 05:20 的關閉收據接手，08:33:58 安裝完成，08:34:04 新 Owner 啟動，登入一次。Run `IMDC_R066_20261224T003400Z_8d1cbacd`，PID 44972。讀回時 Writer 正常，錯誤、漏失與佇列均為 0，四項 Windows 工作均指向 r066，自動恢復已啟用。見 [切換紀錄](../maintenance/records/switch66_20261224_001/README.md)。日盤行情存檔與六夜下載在此時尚未觀測。下文 r063 為現役的敘述是較早快照。

**2026-12-24 00:45，Asia/Taipei。現役 IMDC-001-r063 持續運行。r064 已封存並通過隔離驗證，切換工具已備妥並通過隔離測試。使用者決定延後切換，尚未核准、未部署。** 本次由 Claude Code 唯讀接手，再依使用者同意更新本頁與 TASKS、提交並推送 `main`。該核准已用於提交 `3c7578263b775a3cdb25d960c8233af1db4be0e027cd0ab474e004ae7253bdc9`。隨後唯讀完成 T10 查因並補寫本頁、TASKS，依使用者第二次同意提交為 `a951eee845fc997c7519fc4241f961a8671d4bfff73b8230915191760535156c` 並推送，該核准亦已用畢。同一次同意內的 [r064 切換工具](../maintenance/records/switch64_20261224_001/README.md) 已製作並測試。沒有修改業務程式、發出控制命令、建構 SDK、登入、補抓、重啟或變更排程。

**2026-12-24 更新**。使用者核准 [D12、D13](DECISIONS.md)。`maintenance/source` 已由 r064 前進至 **r065**，離線建置並通過隔離驗證，未部署。範圍、測試與限制見 [r065 紀錄](../maintenance/records/fix65_20261224_001/README.md)，後續見 [T14](TASKS.md)。r064 槽與交付包未改動。下文第 2 至 4 節的 r064 內容為先前快照。

| r065 識別 | SHA256 |
|---|---|
| Source | `26ddb2b29048928e29b3b160bfcc097ce88f1ff196f11821ee63ebc1e78e2c1e` |
| Dashboard Build | `f2b7ce4b9b1469ba8e5549efe7ad19e7602177c5f5bb842069f358392422b4d4` |
| Retention Policy | `8bd1c5470cccd956309570c0e5e44d8cacf7fa34594854f2eba086c1d5715adc` |
| 槽收據 | `9e464052506301f4a72b3f5f63aa41b606b40d41997106dce69ee714d1baa31b` |

`maintenance/slots/CURRENT.json` 現為 `r065 / offlineOnly=true`。現役仍為 r063。

[r063 → r065 切換工具](../maintenance/records/switch65_20261224_001/README.md)已在隔離環境通過 10 種情境、115 項檢查。01:19 臺北對現役唯讀執行 `check`，只剩「未核准」與「非休市」兩項阻擋。未核准、未執行，沒有建立 `releases/IMDC-001-r065`。r064 工具及封存未改動。

**現場變動**。「每天 0500 自動關機」於 01:12 臺北由 05:40 變為 05:20，下次為 12/24 05:20。並非本工具或測試所改，來源待使用者確認，見 [T15](TASKS.md)。第 1 節表內的 05:40 是先前取樣。

**2026-12-24 08:21 更新**。使用者同意補抓六個跨休市夜盤。`maintenance/source` 前進至 **r066**，加入六個假日日期的查詢，離線建置並通過隔離驗證，隨後於 08:34 安裝，當時未送出查詢。見 [r066 紀錄](../maintenance/records/night66_20261224_001/README.md) 與 [T05](TASKS.md)。r065 槽與切換工具未改動，該工具只適用 r065。`CURRENT.json` 現為 `r066 / offlineOnly=true`，取代上文的 r065。r066 相對 r065 的 Dashboard Build 相同。

| r066 識別 | SHA256 |
|---|---|
| Source | `4ba8084789355417eb8bd86669a2d980958c1228e1ae972365783288ed246378` |
| Retention Policy | `fff0c4a548e32b774320845fef28aee538ae8ae45e5d2547c1271e3ca8733604` |
| 槽收據 | `e5d09127fb80b6faa6062f0b4084fd2c315e71173252b9aecb06f270fdecdaf2` |

**安裝前狀態**。r063 於 12/24 05:20:03 由「每天 0500 自動關機」正常停止，電腦沒有關機。08:33 安裝前未再啟動。12/24 夜盤的即時資料另有 `wall_clock_step_detected` 誤判，見 [T16](TASKS.md)。

下一位先讀 [共用規範](../AGENTS.md)、[任務與驗收條件](TASKS.md)。查路徑及命令用 [架構](ARCHITECTURE.md)，理解限制用 [決策](DECISIONS.md)。用獨立根目錄 `C:\Users\bg012\trading-collector` 開啟專案。舊 `tmf-analyzer` 已隔離，勿重建。使用者上一次技術工作只要求隔離修正、驗證及單一候選。**未取得新的精確核准前，維持現役和原排程。**

## 1. 現場快照與有效範圍

依 `tools/collector-operations/collector-current.json`、`research_live/independent_market_collector_v3/metadata/` 的 `owner.json`、`health.json` 及 `capture_coverage.json` 唯讀核對。這些檔案持續變動，執行操作前必須再取樣。下表時間均為 2026-12-24 臺北時間，另註者除外。

| 項目 | 讀回 |
|---|---|
| 安裝 Source | `2246cff5d59b5680f8cd4f8d3f280b7c5637216630fc39485f1f877f8adabecc`，`check-installed.py` 本次通過 |
| 安裝 Dashboard Build | `36717ca4ad2a22ca88373bdf932a9b15b1d12ebc9fa71dacbd9473613e7aa1ef`，沿用 12/23 比對，本次未重核 |
| Owner 健康檔，00:14:03 | `RUNNING / CONNECTED`，PID 5180，Run `IMDC_R063_BOOT_20261223T000414Z_ca1cd355`，Boot `16b21d171c9a4bf688636b5de44c2068`。與前次交接為同一 Boot。不據此授權停止。 |
| 持久化 | 00:11:21 Accepted 與 CommittedEvents 均為 2,208,051，QueueDepth、WriterInFlight 為 0。00:14:03 為 2,214,144／2,214,139，差額 5 筆即 WriterInFlight。CaptureErrors 均為 0。00:11 時 MXFA7、TMFA7、TXFA7 的 Tick、BidAsk 都有當下時戳。未驗整盤連續性。 |
| 缺口掃描 | 12/24 00:01:11 與 00:11:12 兩次 `capture_coverage.json` 均為 `PARTIAL`，各耗時約 55 秒。`source_review` 對現役 Run 列出 `capture_read_deadline`、`capture_partition_budget` 及 `coverage_worker_deadline`，後一次另有 `interrupted`。00:10:48 健康檔曾列 `history_writer_backlog`，00:14:03 已清除。查因結果見 [T10](TASKS.md)，修正登記為 T12。 |
| 歷史工作 | 00:14:03 為 `history_owner_busy`、`queue_not_drained_or_unsafe`、`no_eligible_TMF_date`。`history_paused`、`history_processing` 於 00:10 均為 false。最近一筆 Request `cb6326d746574a1893f0d137c5090c60`，日期 12/23，12/23 13:56 回應，`COMMITTED`，驗證為 `PARTIAL`，屬 r063 產生。盤別及未完整原因待確認。 |
| 用量樣本，00:13:54 | 上限 524,288,000、已用 32,547,944、剩餘 491,740,056、安全保留 52,428,800、可派送 439,311,256 bytes。在途、未明、觀測暫扣均為 0。不可沿用此次取樣放行未來工作。 |
| 健康檔寫入 | `HealthPublishFailures=1`，首次錯誤 `PermissionError`，發生時間未記錄於所讀欄位。之後健康檔持續更新。 |
| Windows | `IMDC Collector Boot`、`IMDC Collector Start`、`IMDC Collector Recovery`、`每天 0500 自動關機` 均啟用，參數含 r063。最後一項實際為 **05:40**，12/23 執行結果 0，下次為 12/24 05:40。另有已停用的一次性工作 `IMDC Collector Maintenance 20261223-AM1 r063`，未曾執行，動作仍指向舊 `tmf-analyzer` 路徑。本次未變更，處置見 [T11](TASKS.md)。未做 Session 0 資格測試或實際關機。 |

[獨立化工作紀錄](../maintenance/records/detach-20261223_001/WORK_LOG.md)的 STOPPED 與 [根目錄說明](../README.md) 後段搬遷狀態是歷史快照。本輪看到後續運行實例。現役單一 Owner、無在途與可停機資格只能在切換當下重新證明。

**本次實跑**。`check-installed.py` 回傳 `Collector IMDC-001-r063 91 266 132 10`，`release.py verify r064` 回傳 `VERIFIED r064 538`，維護原始碼相對 r064 輸入為 0 個差異。ZIP、切換提案、Tool Manifest、槽收據的 SHA256 與第 4 節一致。`releases/IMDC-001-r064` 不存在，符合未部署狀態。

## 2. GitHub 與目前 Git 狀態

| 欄位 | 2026-12-24 00:14 臺北，編輯本次交接文件前 |
|---|---|
| 倉庫 | [BenSeage/Trading-Collector](https://github.com/BenSeage/Trading-Collector) |
| 本機遠端 | `trading-collector`，fetch 及 push 均指向 `https://github.com/BenSeage/Trading-Collector.git` |
| 分支 | GitHub 預設 `main`，本機 `main` 追蹤 `trading-collector/main` |
| 物件格式 | 本機及遠端均為 `sha256`，完整提交 ID 為 64 個十六進位字元 |
| 同步基線 | 當時 HEAD、上游、GitHub `refs/heads/main` 均為 [`4603769c81538f5af2c136e379ccd11141cc6bcd88f93d88fdb8eb74605ea00b`](https://github.com/BenSeage/Trading-Collector/commit/4603769c81538f5af2c136e379ccd11141cc6bcd88f93d88fdb8eb74605ea00b) |
| 差異 | 本機領先 0、落後 0。已暫存、未暫存及可見未追蹤檔均為 0。112 個追蹤檔。 |

上表固定記錄編輯前的提交，後續文件提交及新工作會使 HEAD 前進。接手時以下列唯讀命令取得當下完整值，勿將表中 ID 當成必須回退的版本。

```powershell
git rev-parse --show-toplevel
git rev-parse --show-object-format
git branch --show-current
git rev-parse HEAD
git rev-parse --abbrev-ref '@{upstream}'
git rev-parse '@{upstream}'
git rev-list --left-right --count 'HEAD...@{upstream}'
git status --short --branch -uall
git diff --stat
git diff --cached --stat
git remote
git ls-remote --symref --exit-code trading-collector HEAD refs/heads/main
```

`rev-list` 左數為本機獨有、右數為上游獨有，使用的是本機記錄的上游。最後一行才讀取 GitHub 當前值，須與本機 HEAD 交叉比對。網路或驗證失敗時標為遠端待確認。首次使用不同名稱的 clone 時換成實際遠端。已有未提交工作或歷史分歧先釐清，不自動覆蓋。

### 遷移留證與 Claude Code 接手範圍

- 初始提交 `Initialize Trading Collector source and handoff baseline` 的舊 SHA-1 ID 為 `1e696adfe0bb255902ea7b2c2da04d4091fa5a21`。轉換後的 SHA-256 根提交為 `4185f682959457767eb897409285928943da26fc0f3539dfc291ecbfb30d7b96`。原 Git 與 [遷移收據](../maintenance/records/git-migration_20261223_001/pushed.json) 僅存本機 `maintenance/records/git-migration_20261223_001/`，備份名 `original-sha1.git`。不要拿備份推送或回蓋現行 `.git`。
- 以新暫存目錄從 GitHub 取得 `main`，確認 SHA-256、上游、清潔工作樹及 112 檔位元組一致。六份文件齊全，[CLAUDE.md](../CLAUDE.md) 的 `@AGENTS.md` 與四份文件路徑可解析。73 份 Python 檔通過 AST 語法解析。未執行這些模組或重新跑產品回歸。
- 本機確認 Claude 桌面版 19.9903.1.0 已安裝，未找到 PATH 上的獨立 `claude` 命令。直接用桌面 Code 選已備齊資料的本機根目錄。2026-12-24 首次 Claude Code 會話已確認 `CLAUDE.md` 與 `AGENTS.md` 載入，並完成本機 Git、遠端與版本核對，見 T09。
- `maintenance/source` 追蹤 86 檔，另 412 份建置輸入留在本機。乾淨 clone 只適合追蹤檔開發與靜態核對。[本機才有的輸入](ARCHITECTURE.md) 及收據連結無法從 GitHub 還原。缺件時不要重抓行情或將忽略項加入 Git。
- 前兩次提交範圍均為 `docs/HANDOFF.md`、`docs/TASKS.md`。下次交接再更新取樣時間、實際 HEAD、遠端值和未提交差異。

### 產品清單與 Git 差異分開判讀

- 下列相對 r063 的 12 項差異屬產品清單比較，不表示 Git 尚有 12 項未提交。
- 本次依 `maintenance/build.py` 的 `inventory` 比較 [source-base.json](../maintenance/source-base.json) 497 檔與 `maintenance/source` 498 檔。實檔等於 [r064 輸入](../maintenance/records/night64/delivery/inputs.json)，相對基線 **11 改、1 新、0 刪**，與 [CHANGES.json](../maintenance/records/night64/delivery/CHANGES.json) 及 [r064.diff](../maintenance/records/night64/delivery/r064.diff) 對應。未發現封存後的維護原始碼漂移。此結論不覆蓋持續寫入的行情、未列入清單的研究或所有本機檔案。
- 新增 `src/independent_collector/night_receipts.py`。修改同目錄 `__init__.py`、`cli.py`、`dashboard.py`、`dashboard_projection.py`、`gap_worker.py`、`history.py`、`night16.py`、`night_proof.py`、`session_quality.py` 及 `dashboard/src/main.tsx`、`dashboard/src/styles.css`。相對路徑皆從 `maintenance/source` 起算。
- 這個倉庫和舊 `tmf-strategy-web`、Trading Engine 各自獨立。舊網站最後一次交接讀回為 `main`、`649d53502588186de5345ce800a9792f5f778e6c`，當時 10 個已追蹤檔未暫存、2,493 個未追蹤檔。這些工作均未移入、清理或改動。`maintenance/records/night64/` 的執行結果、封存以及 `maintenance/slots/r064` 留在原位，不納入 Git。

下次在根目錄比較維護原始碼與最近封存輸入，可用下列唯讀命令。本次執行為 0 個差異。日後改用當時最後確認的版本代號。要比較 r063 基線則改讀 `maintenance/source-base.json`。

```powershell
& C:\Python311\python.exe -I -B -X utf8 -c "import sys,json,pathlib as p; sys.path.insert(0,'maintenance'); from build import inventory; m=p.Path('maintenance'); a=json.loads((m/'toolchain/builds/r065/inputs.json').read_bytes()); b=inventory(m/'source'); d=sorted(k for k in a.keys()|b.keys() if a.get(k)!=b.get(k)); print('changed since r065:',len(d),*d,sep='\n')"
```

## 3. 最近完成的維護工作

目標是讓已取得且獨立對帳通過的夜盤，能讀取包含收盤尾列的事後分鐘。原兩案有 SDK 回應及 `COMMITTED` 發布。原生缺口任務記 `FAILED / gap_coverage_review_required`，個案保留 `PENDING_REVIEW / session_coverage_partial`。r063 的 `history.stage` 在 PARTIAL 時提早擋下，嚴格截止又會排除唯一尾列。防重送正確擋住重抓，頁面卻仍可顯示等待。兩案在本次 r063 索引均為 `waiting_history_eligibility`。

r064 的共用核驗僅增加合格原月的夜盤**事後 OHLCV**。舊兩案固定綁定原證據，後續新案走相同核驗。查詢原生逐筆、五檔、整日或策略當時可見性都不隨之升級。舊資料、派送、分類、裁決及 HCB 上限維持不變。

| 官方夜盤與本機分鐘證據 | 原始 Request | 資料界線 |
|---|---|---|
| [12/16 TMFL6 202612](../maintenance/records/night64/delivery/2026-12-16.json) | `45f78748001b4bec964a056f8a3b4626` | 舊案已核驗一次，不再加量。 |
| [12/23 TMFA7 202701](../maintenance/records/night64/delivery/2026-12-23.json) | `f6c3cc734a8a46949f0ac16aad5568c5` | 整盤已涵蓋即時前段，不得再加。 |

兩盤各 840 根，無 05:00 新棒。驗收末棒及總量請讀表內本機檔案的 `minutes[-1]` 和全部分鐘的 `volume` 加總，逐筆價量不複製到 Git。兩盤 `full_day=NOT_PROVEN`、`source_completeness=UNKNOWN`、`native_gap_repair=false`、`eligible_live=false`。詳見 [原始核驗](../maintenance/records/night64/delivery/verified.json) 與 [索引結果](../maintenance/records/night64/delivery/index.json)。

## 4. 候選、驗證與未完成事項

唯一交付版為 [IMDC-001-r064.zip](../maintenance/records/night64/IMDC-001-r064.zip)。[交付說明](../maintenance/records/night64/delivery/README.md) 與 [切換提案](../maintenance/records/night64/delivery/SWITCH_PROPOSAL.json) 均已封存。`maintenance/slots/CURRENT.json` 為 `r064 / offlineOnly=true`，`night64` 是中間驗證槽。新政策需要另行綁定，`PROPOSED_NOT_AUTHORIZED`，不得繼承 r063 許可。

| 識別 | SHA256 |
|---|---|
| [Source](../maintenance/records/night64/delivery/SOURCE_MANIFEST.json) | `ba01e1f2ecbaed890023778434cf3299611795eab4e250803edef2668c65e6d9` |
| [Dashboard Build](../maintenance/records/night64/delivery/DASHBOARD_BUILD.json) | `85374fc90fe370f0612b45f11e997c5c5436e22def833ef60b00fb5ba5801cdd` |
| [Tool Manifest](../maintenance/records/night64/delivery/TOOL_MANIFEST.json) | `1188143bbbd82d00c116c786fc24db1a88ec9bc0bbbefa342b15dd2d81375369` |
| Switch Proposal | `f4d08ed561b6761251ca6b83f2792a9fe66103ff811e858a3aea1c5cf6700496` |
| [槽收據](../maintenance/records/night64/delivery/receipt.json) | `ab21db0352ad36e5f17668afdda35e5a35fafffd188717ccbbc85266275f1197` |
| ZIP | `87ae37406bb0eee18c255ef2671e8941882051cb851c1359d93161f920573d76` |

Source 與 Build 按各自 `files` 排序、緊湊 JSON、UTF-8、保留非 ASCII 後計算摘要。Source 的目標絕對路徑映射到槽時只替換讀檔位置，不改摘要鍵名。其餘為檔案 SHA256。

**交接基線已驗證**，命令見 [操作速查](ARCHITECTURE.md)。`check-installed.py` 通過 r063 的 91 個來源檔、266 個證據、132 個資料位置及 10% 政策核對，舊目錄存取嘗試 0、SDK 未匯入。`release.py verify r064` 回傳 `VERIFIED r064 538`。另比對現役 3 份 Dashboard 資產及 r064 的 92 份 Source、3 份 Build、65 個工具綁定、6 個維護檔、8 份提案引用及 ZIP 內 [569 項校驗](../maintenance/records/night64/delivery/SHA256SUMS)，均一致。沒有重建或重跑舊實驗。

**沿用隔離結果**，2026-12-23 08:48–08:53 臺北。[19 項邊界與反例](../maintenance/records/night64/delivery/safety.json)使用中間槽，與最終槽 55 份 Python 相同。[24 項整合](../maintenance/records/night64/delivery/tests.json) 與 [背景程序重開](../maintenance/records/night64/delivery/observer.json) 通過，涵蓋冪等、回滾、來源失配、未明、防重送。背景輸入採 r063 保存觀測與抽表副本。[HTTP／SSE](../maintenance/records/night64/delivery/http.json)、[Brave](../maintenance/records/night64/delivery/browser.json) 和[畫面](../maintenance/records/night64/delivery/history.png) 是隔離服務。首次無頭截圖逾時後以實際 DOM 取證。另修正副本 `native_records` 冷查詢掃 publication 的計畫，不宣稱已消除所有 SQLITE_INTERRUPT。

**仍待確認**。r064 未在現役掃描、未觀察自然新案。舊六夜盤的待證狀態會變動，見 [T05](TASKS.md)。切換前以最新實檔核對，既有舊案不重抓。T10 查因已完成，不構成 T02 的阻擋。切換工具的測試收據為 [tests.json](../maintenance/records/switch64_20261224_001/tests.json)，測試前後現役入口、四項工作、Owner 與控制檔雜湊相同。現役自動恢復目前停用，見 [T13](TASKS.md)。使用者已將 [T02](TASKS.md) 延後，未核准任何時段，不要安排 12/25 的切換。使用者另要求檢查現有程式的邏輯漏洞與可優化處，由另一個討論串唯讀進行。

**提交範圍**。使用者已同意推送，並給予[長期推送授權](../AGENTS.md)。本次提交含 `.gitignore`、`AGENTS.md`、三份文件及切換工具的 8 個檔案，追蹤檔由 112 增為 120。實際 HEAD 依第 2 節命令讀取。`BINDING.json`、`tests.json` 與執行收據不納入 Git。

## 5. 下次更新格式

以新觀測替換本頁現況，保留歷史收據連結。每次補齊「時間與時區｜使用者範圍與核准是否已消耗｜Git 或來源基線和差異｜已改檔案｜本次實跑及沿用結果｜現役與隔離差異｜阻擋、下一步和任務 ID」。缺證寫待確認，若任務狀態改變，同步更新 TASKS。
