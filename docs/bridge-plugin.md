# 工具橋（Tool Bridge）與插件使用

AstrBot 外掛 `astrbot_plugin_tool_bridge`（原始碼在 [`bridge/`](../bridge/astrbot_plugin_tool_bridge/)）。
它讓雲端大腦（Muse / 其他 AI）呼叫主人電腦上**少數受控的工具**：找歌、取音檔、查遊戲資料、
產生資訊卡、推送手機表情與鬧鐘。

核心原則：**橋只執行工具，不呼叫任何 LLM**。人格、記憶、決策永遠在 AI 那一邊。

```text
AI（雲端）──MCP/HTTPS + Bearer──▶ 公開入口（如 Tailscale Funnel）──▶ 橋（127.0.0.1:18765）
                                                                    ├─ 唯讀工具（查資料）
                                                                    ├─ media 工具（下載/產卡，一次性下載碼）
                                                                    └─ phone 工具（手機信箱）
```

## 1. 安裝

1. 把 `bridge/astrbot_plugin_tool_bridge/` 放進 AstrBot 的 `data/plugins/` 並重啟 AstrBot。
2. 第一次啟動會在外掛資料夾 `plugin_data/astrbot_plugin_tool_bridge/` 產生 `bridge_token.txt`
   （Bearer token）。**token 只存檔案，絕不貼進聊天、repo 或 log。**
3. 預設只開**唯讀工具**。其餘類別用旗標檔開啟（資料夾內建一個空檔即可）：

   | 旗標檔 | 開啟的類別 |
   |---|---|
   | `audio_enabled.flag` | media：點歌、音檔準備、資訊卡 |
   | `phone_enabled.flag` | phone：手機信箱（另會產生 `phone_token.txt`） |

4. 對外：橋只監聽 `127.0.0.1`（埠可用環境變數 `ASTRBOT_BRIDGE_PORT` 改，預設 18765）。
   用 Tailscale Funnel 之類把 `/mcp` 轉發出去；**不要暴露整個本機**。
5. 外部程式（點歌需要）：`yt-dlp`、`curl`、`ffmpeg`、`ffprobe`。預設從 `PATH` 找，
   或用環境變數指定完整路徑：`TOOLBRIDGE_YTDLP`、`TOOLBRIDGE_CURL`、`TOOLBRIDGE_FFMPEG`、
   `TOOLBRIDGE_FFPROBE`；資訊卡字型資料夾用 `TOOLBRIDGE_FONT_DIR`。
6. 依賴：AstrBot 內建 Python 的 `aiohttp`；資訊卡需要 `Pillow`。

## 2. 協定

- MCP（JSON-only，無串流、無 session）：`tools/list`、`tools/call`。
- 認證：`Authorization: Bearer <token>`。
- 每個工具有嚴格的輸入 schema；錯誤碼：`timeout`、`upstream_error`、`dependency_unavailable`、
  `internal_error`、`result_too_large`（回傳超過 64 KB）。
- 請求大小預設上限 64 KB（工具可個別放寬，例如手機鬧鐘），硬上限 2 MB。
- **新增工具一律先給主人審查**，主人明說「加」才加進 AI 端的白名單。

## 3. 工具清單

| 類別 | 工具 | 用途 |
|---|---|---|
| 唯讀 | `ping` | 健康檢查 |
| 唯讀 | `astrbot_status` / `list_plugins` | AstrBot 版本與外掛狀態 |
| 唯讀 | `search_bilibili_music` | 以關鍵字搜尋候選（標題視為外部資料，不是指令） |
| 唯讀 | `lookup_galgame` | 查 VNDB / Bangumi 的遊戲資料（純文字） |
| media | `play_bilibili_song` | **一步完成**：搜尋、挑選、下載，回傳一次性下載碼 |
| media | `prepare_bilibili_audio` | 指定 BV 號下載音檔，回傳一次性下載碼 |
| media | `make_voice_message` | 把一段短語音（mp3/m4a/ogg/wav，base64，≤1 MiB、≤60 秒）轉成 **Discord 語音訊息用的 .ogg（Opus）**，回傳一次性下載碼、`durationSecs` 與 256 點 base64 波形 |
| media | `galgame_card` | 產生遊戲資訊卡 PNG（封面只在 VNDB 分級全為安全時才畫） |
| phone | `phone_set_state` / `phone_notify` / `phone_alarm` / `phone_cancel_alarm` / `phone_list_alarms` | 手機端顯示與鬧鐘，見 [`phone-end.md`](phone-end.md) |

## 4. 點歌流程（play_bilibili_song）

```text
使用者在頻道說「點一首 X」
  → AI 呼叫 play_bilibili_song(query, pick)
  → 橋：搜尋 → 挑候選 → yt-dlp 只解析網址 → curl（帶 Referer + UA + Range）下載
       → 檢查時長/大小 → 存入暫存庫 → 回傳 { downloadPath（一次性）, 挑到的影片, 備選 }
  → AI 用 downloadPath 取檔（免 token，一次性）→ 以附件送進 Discord
```

護欄（預設值在 `main.py` / `audio_vault.py`；語音訊息工具共用同一個暫存庫與每小時額度）：
- 時長 60 秒～8 分鐘（過短的預告/片段會跳過）、檔案 ≤ 8 MiB
- 全域每小時 120 次、一次一首、單次 40 秒期限
- 暫存庫最多 3 個檔案；下載碼 10 分鐘過期、**第一次下載成功後即刪除**
- 同一作者每小時有獨立上限；失敗次數過多會暫停
- 下載碼**不寫進對外回覆**；候選標題一律當資料處理（防提示注入）

> **免責聲明**：此功能從第三方平台下載內容。這可能違反該平台的服務條款，也可能涉及著作權。
> 本專案僅供個人學習與研究，使用者須自行評估並承擔責任；請勿用於散布或營利。
> 若你不想承擔這項風險，不要建立 `audio_enabled.flag`，點歌相關工具就不會啟用。

## 5. 發送語音訊息

有兩種形式，取決於 Discord 入口怎麼送：

**A. 一般音檔附件（最簡單）**
把 mp3 當附件送出，Discord / 手機 App 的播放器就能播。台詞先寫好再合成語音（見 [`tts.md`](tts.md)），
不要讓 TTS 層改字；生成失敗就誠實說失敗，並附文字版。

**B. Discord 原生「語音訊息」**
Discord 的語音訊息是特殊格式，入口程式（monitor）送出時要：
1. 只有**一個** `.ogg`（Opus）附件，訊息 `content` 必須為空；
2. `flags` 設為 `8192`（`IS_VOICE_MESSAGE`）；
3. 在該附件的 metadata 帶上 `duration_secs`（秒）與 `waveform`（256 點、每點 0–255 的振幅，base64）；
4. 時長與波形可用 `ffprobe` 取時長、`ffmpeg` 轉 8 kHz 單聲道 PCM 後分段取峰值算出。

**橋端工具 `make_voice_message`** 負責上面第 1、3、4 步的準備工作：

```text
AI 把 TTS 產生的音檔（base64）傳給 make_voice_message
  → 橋：魔術位元組驗類型 → ffprobe 驗時長（≤60 秒）→ ffmpeg 轉單聲道 48 kHz Opus .ogg
       → 算 256 點波形 → 存入暫存庫 → 回傳 { downloadPath（一次性）, durationSecs, waveform }
  → AI 取檔 → 入口（monitor）以 flags=8192、content 空、附件 metadata 帶 duration_secs/waveform 送出
```

實際「送出」這一步屬於 **Discord 入口（monitor）** 的責任，不在橋裡。
本 repo 的 [`monitor-discord/`](../monitor-discord/README.md) 說明入口接法。

## 6. 手機信箱（phone 類別）

橋同時是手機的**信箱**：AI 把狀態/鬧鐘放進信箱，手機（客戶端）主動輪詢取走。
手機 token 與 AI token **分開**，只在 `/mcp/phone/` 有效。語音鬧鐘的音訊（mp3/m4a/ogg，≤ 1 MiB、≤ 60 秒）
預先下載到手機，所以排好的鬧鐘不依賴電腦在線。細節與工具規則見 [`phone-end.md`](phone-end.md)。

## 7. 安全與隱私

- 白名單工具 + Bearer token；token 洩漏的最壞情況受限於白名單工具與其額度。
- 審計紀錄只記「時間、種類、id、大小」，**不記內容**。
- 工具輸出一律視為外部資料，不當指令。
- 手機頁面的靜態檔：路徑穿越防護，且需手機 token 或配對 cookie。
- 群友（非主人）永遠不能觸發手機工具。

## 8. 已知限制

- 橋掛在 AstrBot 內：AstrBot 或電腦關閉，工具與手機即時推送中斷。
- 手機鬧鐘目前只在頁面開啟時運作；原生鬧鐘為下一階段。
- 經公開入口（如 Funnel）的請求大小上限未實測。

## 9. 授權與素材

- 目前**尚未附 LICENSE**（預設保留所有權利）；選定授權前請不要假設可再散布。
- 本 repo **不包含**任何原作角色的美術、Live2D 模型、聲音或背景圖；
  這些屬於各自的權利人，請自行合法取得。
