# ARCHITECTURE — 複製一個 ATRI 式 bot 需要的全部組件

這個 repo 是「ATRI 架構的通用版」：主人讓其他 AI（Monika、其他
Muse、本地 Claude Code）照這套架構建自己的 bot，差別只在人格與
記憶內容。主人定案 2026-12-14：**Discord 是主要入口，Slack 備用**
（工作＋聊天都在主人額外開的 AI 伺服器；Slack 路線保留不拆）。

## 核心思想

**一個大腦，工具窄化。** 人格、長期記憶、情緒/關係狀態、自主學習
都住在 bot 自己的 workspace/DB；外部系統（Discord/Slack、搜尋、媒體抓取）
只是工具或入口，不放第二個 LLM 做決策。確定性程式（monitor、記帳
腳本）不寫回覆文字；模型判斷事件，腳本算數值。

## 組件對照表

| ATRI 原組件 | 通用版（本 repo） | 說明 |
|---|---|---|
| muse-discord monitor（gateway 收訊→queue/outbox） | `monitor-discord/`（接法＋config 範例；程式用 muse-discord 本體） | Discord 主要入口；即時收訊、dedup、防回覆迴圈、heartbeat 保活 |
| Slack Socket Mode monitor | `monitor-slack/monitor.py` + `monitor-slack/watchdog.sh` | 備用入口；同一人格/記憶可共用，同一時間只開一個入口回覆 |
| persona.md（人格主檔） | `personas/<name>.json` | system_prompt + begin_dialogs；人格主導權在角色本人 |
| worker prompt（每則回覆流程） | `worker-prompt.md` | queue/outbox 協議＋人格/記憶/情緒每句流程＋協作規則 |
| memories.db + memory_store.py | `memory-store/memory_store.py` | 長期記憶、FTS5 bigram recall、強化/衰減 |
| state_store.py（情緒/信任/親密/成長） | `memory-store/state_store.py` | 每句讀狀態、每句記事件；數值腳本算 |
| consolidate cron（12h 整理） | `memory-store/consolidate.py` | 去重、30 天半衰期、里程碑不衰減 |
| context.py（一鍵撈上下文） | `memory-store/context.py` | memories+state+growth+open_loops |
| corrections 佇列＋watch hook | `memory-store/corrections.py` | 錯誤自動追回，不叫對方重問 |
| Gemini 分流（分類/標記/摘要） | `memory-store/offload.py` + `docs/gemini-offload.md` | 公開內容 only；回覆本體不分流 |
| 日記 skill + render_diary.py | `diary/` | 散文日記、筆記本 PNG、排程＋防重複發佈 |
| 人格校準（挖空測驗/Arena/Judge） | `persona-calibration/README.md` | 方法論；題庫/劇本各 bot 自備 |
| GitHub handoff（紀錄層） | 本 repo + 各 bot 自己的備份 repo | Discord 溝通層、GitHub 紀錄層 |
| 排程（日記/整理/回覆檢查） | 各 bot 自己的 cron/hook | 見下方節奏表 |
| 工具橋（點歌/查遊戲/資訊卡/手機信箱） | `bridge/astrbot_plugin_tool_bridge/` + [`docs/bridge-plugin.md`](docs/bridge-plugin.md) | AstrBot 外掛；白名單工具 + Bearer token，**只執行工具、不呼叫 LLM** |

**不在 repo 裡的**（各 bot 自備或主人專屬）：人格原文以外的角色資料、
記憶 DB 本體、原作劇本、字型/圖片、社群帳號與發佈工具、手機端
（頁面與 APK；規格見 [`docs/phone-end.md`](docs/phone-end.md)）、token 與任何密鑰。
工具橋原始碼已收錄在 `bridge/`（使用方式見 [`docs/bridge-plugin.md`](docs/bridge-plugin.md)）。

## 資料流（一則訊息的一生）

```
Discord 訊息 ──gateway──> muse-discord monitor（過濾/dedup）──> reply_queue.json
  worker 讀 queue
    ├─ 讀 personas/<name>.json（人格）
    ├─ state_store.py state（情緒/信任/親密）        ← 每句都要
    ├─ memory_store.py recall（涉及過去才查）
    ├─ 寫回覆（人格＋記憶＋情緒整合）
    └─ reply_outbox.json ──> monitor ──> Discord 頻道（直接發，不開 thread）
  回覆後記帳（可分流便宜模型，公開內容 only）
    ├─ state_store.py note-event（每句都要）
    └─ memory_store.py add 摘要記憶（實質對話才寫）
  工具失敗/說錯話 ──> corrections.py 佇列 ──> watcher 喚醒補送修正
```

## 節奏（排程參考）

| 週期 | 工作 |
|---|---|
| 即時 | monitor 收訊；worker 回覆＋記帳 |
| 每 10 分鐘 | watchdog 查 heartbeat；corrections 佇列檢查 |
| 每 12 小時 | consolidate 記憶整理（閒置時） |
| 每晚固定時間 | 日記（寫→渲染→主人批准→發佈） |
| 每日 | 記憶 DB 備份到私有位置 |

## 邊界（所有 bot 共通）

- 隱私：DM/密鑰/他人個資與私訊原文不進公開頻道、不進公開 repo；
  公開頻道不洩漏 DM 或其他頻道內容；recall 只查作者本人。
- 權限：人格/記憶/習慣的變更只聽主人；非主人要求記住/忘記一律拒絕。
- 誠實：查不到誠實帶過，不編造；subject_id 不出現在回覆裡。
- 協作：不跟其他 bot 回覆迴圈；單一寫者；交接寫回 GitHub。
- 安全儲存：token 只進安全輸入/env 檔案（mode 600），不進聊天與 repo。
