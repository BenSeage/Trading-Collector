# Claude Code 接手入口

@AGENTS.md

共用規範以 [AGENTS.md](AGENTS.md) 為準。若工具未載入上述引用，請先直接讀取該檔。

1. 讀 [交接快照](docs/HANDOFF.md) 和 [工作清單](docs/TASKS.md)，確認目前任務、已完成範圍及阻擋。
2. 讀 [架構與操作](docs/ARCHITECTURE.md) 和 [決策紀錄](docs/DECISIONS.md)，依任務回查原始碼與收據。
3. 開始時核對 `trading-collector` 自己的 Git 根、分支、HEAD、未提交差異與現役版本。被忽略的資料及部署檔另查原始收據。先前對話、封存提案和待辦清單都不授予新的現役操作權限。
4. 結束時按共用規範更新同一份交接與工作清單，讓下一個 Agent 能從檔案接續。請勿另建 Claude 專屬進度副本。
