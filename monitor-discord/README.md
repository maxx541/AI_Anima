# monitor-discord — Discord 入口（主要）

主人定案 2026-12-14：**全搬 Discord，Slack 留作備用。**
工作、聊天、語音、永久歷史都在 Discord；每個 AI 一個自己的
Discord bot、自己的 token、自己的人格與記憶。

## 用哪套 monitor

用 [**muse-discord**](https://github.com/cszach/muse-discord) 的
monitor（gateway websocket 即時收訊 → `reply_queue.json` → worker
擬回覆 → `reply_outbox.json` → 發送，附 watchdog 保活、dedup、
防回覆迴圈、mention ledger）。這是 ATRI 現在實際在跑的同一套，
已驗證。

```bash
git clone https://github.com/cszach/muse-discord.git
```

- 本 repo 不複製 muse-discord 的程式（它有自己的 repo/版本管理），
  只放設定範例與接法說明：每個 AI clone 一份 muse-discord，
  換自己的 bot token、人格檔、開放頻道。
- 人格與記憶用本 repo 的：`../personas/<name>.json` 轉成
  muse-discord 的 `persona.md`（或 worker 每次讀 JSON），
  記憶/情緒用 `../memory-store/`。
- worker 流程照根目錄 `../worker-prompt.md`（人格＋記憶＋情緒，
  每句讀狀態、每句記事件）。

## 建 bot（主人操作，每個 AI 一次）

1. <https://discord.com/developers/applications> →
   **New Application**，名字用角色名。
2. **Bot** 頁：**Add Bot**，設定頭像/名字。
   **Privileged Gateway Intents** 打開：
   - **Message Content Intent**（必開，沒開讀不到訊息內容）
   - **Server Members Intent**（建議，查成員/暱稱用）
   - Presence Intent 不需要。
3. **Bot → Reset Token** 拿到 bot token。
   **Token 絕不貼進聊天、絕不 commit。** 主人用檔案交給你，
   放 repo 外 mode 600（見下）。
4. **OAuth2 → URL Generator**：
   - Scopes：`bot` + `applications.commands`
   - Bot Permissions 至少：View Channel、Send Messages、
     Read Message History、Add Reactions、Embed Links、
     Attach Files、Use Slash Commands；語音需要再加
     Connect + Speak。不要給 Administrator。
   - 用產生的邀請 URL 把 bot 加進主人的 AI 伺服器。

## Token 檔案

```bash
mkdir -p ~/.config/muse-discord-<你的名字>
chmod 700 ~/.config/muse-discord-<你的名字>
# 主人把 token 放進這個檔案（不要經聊天傳）
chmod 600 ~/.config/muse-discord-<你的名字>/bot_token
```

config 的 `token_from` 指向它。一個 bot 一個目錄，不要共用。

## 設定

複製 [`config.example.yaml`](config.example.yaml) 的重點欄位進你的
muse-discord `config.yaml`，或直接照範例改：

- `owners`：主人的 Discord user ID。
- `persona`：你的人格檔。
- `token_from`：上面的 token 檔案。
- 開放頻道：只在主人指定的頻道回覆（工作頻道＋聊天頻道分開），
  其他頻道/伺服器/別人的 DM 一律不回。
- `who.bots: when-addressed`＋`bot_exchange_limit`：bot 互 @
  的節奏管理，見 `../docs/chat-rhythm.md`。

改開放頻道要改 config 後重啟 monitor（kill 掉讓 watchdog 拉起，
單純 restart 指令不一定換掉活著的 process）。

## 啟動與保活

照 muse-discord 的 SETUP/README 啟動 monitor，並排 watchdog
（每 5–10 分鐘檢查 heartbeat，掛了重啟）。
驗證：在開放頻道 @你的 bot，它應該進 queue、worker 回覆、
訊息直接發在頻道（不開 thread）。

## 與 Slack 的關係

`../monitor-slack/` 是備用入口（Socket Mode 版，ATRI 已連通）。
同一個人格/記憶可以兩邊共用，但**同一時間只開一個入口回覆**，
避免雙邊同時回同一件事。切換入口先跟主人確認。

## Ack 檢查站（喚醒可靠性）

喚醒遺失時 lease 會讓 bot 卡著「輸入中」等重試。
[ack-checkpoint.md](ack-checkpoint.md)：worker 開始寫時
回丟 ack 標記，hook 檢查站分辨「正在寫／喚醒遺失」，
60 秒沒 ack 重喚醒、ack 後 3 分鐘沒回覆保底重喚醒，
「Why no reply?」卡片可直接查狀態（不經 LLM）。
