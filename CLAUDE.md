# Claude Code 接手入口

@AGENTS.md

共用規範見 [AGENTS.md](AGENTS.md)。若未自動載入，先直接讀取原檔。使用繁體中文，與 Codex 共用同一份進度。

## 第一次開啟

在 Claude 桌面版的 Code 選擇本機 `C:\Users\bg012\trading-collector`。需要既有隔離資料及建置工具時，選原工作目錄並關閉 Worktree。單獨 clone 適合閱讀及修改已追蹤的程式，缺少正式資料及部分必要輸入。不要將本機私有目錄加入 Git 或匯入工作樹。可用 `/context all` 核對專案指令是否載入。參考 [Claude Code 專案指令](https://code.claude.com/docs/en/memory) 與 [桌面本機工作區](https://code.claude.com/docs/en/desktop)。

1. 先讀 [交接快照](docs/HANDOFF.md) 和 [工作清單](docs/TASKS.md)，再按任務對照 [架構與操作](docs/ARCHITECTURE.md)、[決策紀錄](docs/DECISIONS.md)。
2. 先做唯讀核對。在專案根執行下列命令，回報分支、完整 HEAD、格式、上游與未提交差異。檢查同一目錄是否有另一位 Agent 尚未完成的工作。

```powershell
git rev-parse --show-toplevel
git rev-parse --show-object-format
git rev-parse HEAD
git status --short --branch -uall
git rev-parse --abbrev-ref '@{upstream}'
```

3. 此機預期為 `sha256`、`main`、`trading-collector/main`，遠端是 [BenSeage/Trading-Collector](https://github.com/BenSeage/Trading-Collector)。對照交接頁的即時遠端核對方法。不要將舊 SHA-1 備份當作開發倉庫。
4. 分開核對安裝版、正在運行的實例與離線候選。先前提案和待辦不授予啟停、登入、下載或部署權限。若使用者只要求接手，先回報證據、差異與可做的下一步。
5. 工作結束按共用規範更新上述文件。不要另建 Claude 專屬進度副本。
