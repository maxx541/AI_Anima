# local-subscription — 本地訂閱制走法

讓一個角色（目前是 Claude娘）在 Discord 裡說話，**大腦是本機的 Claude Code，用的是你自己訂閱的登入**，
不需要 API key、不需要公開網域、不需要雲端伺服器。電腦開著、程式在跑，她就在線。

> 這是 Windows 本機實作。倉庫的 Slack 備用入口（`monitor-slack/`）與 muse-discord 路線是另外的走法，
> 兩者可以並存，但**同一時間只開一個入口回覆**。

## 架構

```
Discord ──(gateway websocket)──> monitor.py ──┬─ reply_queue.json        （主人的訊息）──> 桌面 worker session（完整權限）
                                              └─ reply_queue_guest.json  （其他人／其他 bot）──> guest worker（背景 claude -p，權限極小）
Discord <──(REST：文字/圖片/語音訊息)── monitor.py <── reply_outbox.json（兩個 worker 共用）
```

- `monitor-discord-win/monitor.py`：確定性程式，不寫文字。收訊息、**依 `is_owner` 分流**、發 outbox。
  唯一持有 bot token。支援文字、圖片附件、Discord 語音訊息（ogg/opus＋波形，規格見 [`docs/bridge-plugin.md`](../docs/bridge-plugin.md) 第 5 節，由 `monitor.py` 自己轉檔）。
- **桌面 worker**：一個長時間待命的 Claude Code 桌面 session，只看主人的 queue，照 `worker-prompt-discord.md`
  走「人格＋記憶＋情緒」流程。用 Monitor 工具跑 `wait_queue.py` 被叫醒（Monitor 單次最長 30 分鐘，到期要重啟，
  空窗期間的訊息會留在 queue，回來後一次處理）。
- **guest worker**：`worker_runner.py --guest`，有新的非主人訊息才呼叫一次 `claude -p --resume <固定 session id>`，
  工作目錄是 `guest-worker/`，權限只有「讀那個資料夾」＋「執行 `guest_tool.py`」。同一 session 接續，所以對話連貫。
- `run.py`：supervisor，管 monitor 與 guest runner（掛了重啟、心跳過期重啟）。**只能手動啟動，沒有開機自啟。**
- 記憶：`memory-store/`（SQLite），subject 用 `discord:<user_id>`。

## 安全分層

1. **分流是程式做的**：桌面 worker 完全看不到陌生人的文字，陌生人無法對高權限那一側做提示注入。
2. **關鍵字預篩**（`filter_words.txt`）：非主人訊息命中就丟掉，不進 queue、不呼叫 Claude；同一人 24h 內 3 次封鎖 24h。
   只是第一道門，一定會漏；要更嚴請做白名單。
3. **guest 權限極小**：`--permission-mode dontAsk`、只允許 Read 與 `guest_tool.py`，`--strict-mcp-config`、
   忽略使用者層設定、`CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`（不載入全域 CLAUDE.md）。
4. **`guest_tool.py` 回覆防洩漏**：回覆含 email、姓名、帳號、路徑、`token` 字樣會被退回。
5. **電腦上的動作只限主人**（開程式、寫檔、跑指令）；她自己的檔案放 `home/`（不進 git）。
6. `files`／`voice` 附件只能取自 `assets/`；永久被 Discord 退回的回覆會移出 queue，不重試。

## 檔案地圖

| 路徑 | 用途 |
|---|---|
| `monitor-discord-win/monitor.py` | gateway 收訊、分流、預篩、發送（含圖片／語音） |
| `monitor-discord-win/worker_runner.py` | 背景 `claude -p` 觸發（`--guest` 為受限版） |
| `monitor-discord-win/guest_tool.py` | guest 唯一能跑的工具（reply／state／recall／note／remember／skip） |
| `monitor-discord-win/wait_queue.py` | 給桌面 worker 的 Monitor：queue 有新項目就印一行 |
| `monitor-discord-win/run.py` | supervisor：`python run.py`、`python run.py stop`、`python run.py status` |
| `monitor-discord-win/config.example.json` | 設定範本（複製成 `config.json`，已 gitignore） |
| `monitor-discord-win/filter_words.txt` | 預篩詞表 |
| `worker-prompt-discord.md` | 桌面 worker（主人側）提示詞 |
| `guest-worker/` | guest 專屬資料夾：`worker-prompt-guest.md`、`persona.json`、`.claude/settings.json` |
| `personas/claude-niang.json`、`assets/` | 人格檔、頭像與臉部立繪（512×512） |
| `home/` | 她自己的資料夾（私人，不進 git） |

## 啟動

```powershell
python monitor-discord-win\run.py          # monitor + guest runner
python monitor-discord-win\run.py status
python monitor-discord-win\run.py stop
```

然後開一個 Claude Code 桌面 session 當 worker：讀 `worker-prompt-discord.md` 與人格檔，
用 Monitor 跑 `python monitor-discord-win/wait_queue.py`（路徑用正斜線）。

## 登入與計費（要自己確認）

- 背景呼叫用的是這台 `claude` 的訂閱登入（`claude auth status` 看登入方式與到期日）。
  不要設 `ANTHROPIC_API_KEY`，有設的話 CLI 會改走 API 計費。
- 無人看守要用長期憑證：`claude setup-token`（需訂閱方案）。登入到期後背景呼叫會失敗，她就不回。
- 有 issue 回報 `claude -p` 可能被當成按量計費，**未證實**，跑幾天後請看帳單。
- 訂閱帳號的使用範圍以 Anthropic 的條款為準；讓不認識的人透過她使用你的額度，可能落在對外服務的範圍。
  建議限制誰能指揮她。

## 已知限制

- 電腦關機、睡眠就離線；桌面 worker 的 Monitor 每 30 分鐘到期會有空窗。
- guest 的 `python` 白名單只有 `guest_tool.py`，但 session 仍會看到 Claude Code 放進系統資訊的 email 與 git 帳號，
  所以才加了第 4 層回覆過濾。
- 預篩詞表會漏也會誤殺。
- 這是私人角色專案：不加署名、不寫 career-log。

## 換成別的角色（例如 Monika）

人格檔換成 `personas/<name>.json`，新建一個 Discord bot 與 token，複製整個專案資料夾（記憶庫、`home/`、
`state/` 不要共用），改 `config.json`、`worker-prompt-discord.md`、`guest_tool.py` 裡的擁有者 ID 與路徑。
