# guest-worker

非主人（陌生人、其他 bot）訊息的專用工作資料夾。`monitor-discord-win/worker_runner.py --guest`
在這裡跑 `claude -p`，工作目錄就是這個資料夾，權限只有：

- 讀這個資料夾（`persona.json`、`worker-prompt-guest.md`）
- 執行 `monitor-discord-win/guest_tool.py`（回覆、讀狀態、記事件、寫摘要）

沒有寫檔、網路、其他指令。`persona.json` 是 `personas/claude-niang.json` 的副本，runner 啟動時會重新複製。
