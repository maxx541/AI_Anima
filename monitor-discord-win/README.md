# monitor-discord-win

Windows 可直接跑的 Discord 入口（不需要 WSL / jq / fcntl）。
queue/outbox 協議同 `monitor-slack`，worker 流程照 `../worker-prompt.md`。

啟動：`python monitor.py`（設定見 `config.example.json`，複製成 `config.json`）。
Token 放 repo 外的檔案（`token_file`），絕不進 repo/聊天。
離線自測：`python monitor.py --selftest`。

## outbox 項目格式

```json
{"id": "<queue id>", "channel": "<channel id>", "reply_to": "<queue id>",
 "text": "文字（可省略，若有 voice）",
 "files": ["sprites/04_害羞.webp"],
 "voice": "voice/line01.mp3"}
```

- `files`：圖片/檔案附件（最多 10 個、各 8MB 內），只能取自 `files_root`
  （預設 `../assets`），超出範圍會被拒絕並記到 `reply_outbox.rejected.json`。
- `voice`：任何 ffmpeg 讀得動的音檔，monitor 轉成 Discord 語音訊息
  （ogg/opus 48k + 長度 + 256 點波形，flags 8192，規格見 `../docs/bridge-plugin.md` 第 5 節，由 `monitor.py` 自己轉檔，上限 60 秒）。語音訊息不能附文字，
  所以 `text` 會先發一則，語音另發一則。需要 ffmpeg 在 PATH
  或 config 的 `ffmpeg` 指定路徑。
- 不負責語音合成：音檔由別處產生。
