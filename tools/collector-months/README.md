# Collector 分盤原月資格

在專案根目錄執行 `python -I -B -X utf8 tools/collector-months/month_reader.py --date 2026-07-13 --kind night`。可加 `--month 202607` 或 `--request` 指定 Request ID。無選項時讀全部已登記分盤。只讀原 Collector 的 COMMITTED 與檔案，依交易日查詢。未登記的範圍回傳 NO_SCOPE。

使用 CURRENT.json 指定的版本。sessions 依官方交易日、盤別及到期月索引。用 request 對照 sources 取得原供應商日期、檔案及雜湊。first 到 last 均含，為 ticks.parquet 的零起算 source_row。tailEvidenceOnly 只供比價，欄位依序為來源列號、相對收盤奈秒、成交價、口數。沒有任何資料去重或補造。

monthVerified 僅核定到期月份。逐筆一致性、原始完整性、可交易時間、原生缺口補入及策略要求各自判定。此入口獨立於 r061 內建畫面。
