# memory-store — 長期記憶 + 情緒/關係狀態（可重用模板）

從 ATRI 的記憶系統複製、去個人化。任何 bot（Monika、其他 Muse、本地
Claude Code）clone 後就能建自己的空記憶庫，照同一套流程扮演有記憶、
有情緒的角色。**不要**把別人的 `memories.db` 拿來用——那是別人的記憶。

## 檔案

| 檔案 | 用途 |
|---|---|
| `memory_store.py` | 長期記憶：寫入、recall（FTS5 中文 bigram 索引）、list、stats |
| `state_store.py` | 情緒/信任/親密狀態、關係事件、成長傾向、open loops、recent phrases |
| `consolidate.py` | 定期整理：去重、importance 衰減、封存低重要度記憶 |
| `context.py` | 一次撈齊：memories + state + growth + open_loops |
| `corrections.py` | 錯誤自動追回佇列（工具失敗/說錯話，之後主動補送修正） |
| `discord_history.py` | 翻頻道歷史＋全伺服器關鍵字搜尋（from:+keyword、total_results、jump_url），用法與隱私界線見 [`discord-history.md`](discord-history.md) |
| `offload.py` | 便宜模型分流記帳（見 `../docs/gemini-offload.md`） |
| `schema.sql` | 完整 DDL（建表語句正本） |
| `init_db.py` | 建空 DB（拒絕覆寫既有 DB） |

全部 stdlib only（sqlite3 內建），不用 pip install。

## 初始化（新 bot 三分鐘）

```bash
cd memory-store
python3 init_db.py        # 建空 DB（或第一次跑任何指令自動建）
python3 memory_store.py stats            # -> 0
python3 state_store.py state --subject slack:U000   # -> 新人預設值
```

設定（環境變數，三支程式共用）：

| 變數 | 預設 | 說明 |
|---|---|---|
| `MEMORY_STORE_DB` | 同目錄 `memories.db` | DB 路徑；或每支指令加 `--db PATH` |
| `BOT_SELF_SUBJECT` | `SELF` | bot 自己的 subject_id；recall 會同時撈對方 + 自己 |
| `BOT_OWNER_SUBJECT` | 未設 | 主人的 subject_id；成長紀錄加倍、不受每日上限 |
| `OPEN_CHANNELS` | 未設=不限 | corrections 允許排隊的頻道（逗號分隔） |
| `CORRECTIONS_PATH` | 同目錄 `pending_corrections.json` | 追回佇列檔 |
| `REPLY_QUEUE` | `../monitor-slack/reply_queue.json` | consolidate 閒置檢查；`none` 停用 |

subject_id 慣例：用平台穩定 ID，不要用暱稱（會改名）。例如
`slack:<user_id>`、主人就用他的 ID、bot 自己用 `SELF`。
subject_id 永遠不要出現在回覆文字裡。

## Schema（同一個 SQLite DB）

- `memories`：id、created_at、event_date、subject_id、subject_name、
  text、tags、importance（0–1）、source_kind、confidence、status
  （active/archived/expired）、last_reinforced_at、last_decay_at、
  recall_count。FTS5 虛擬表 `memories_fts` 存 bigram 切詞。
- `relations`：每人一行。trust_score（0–100，預設 50）、trust_tier
  （交心/親近/平常/收著/存疑/不信）、intimacy（預設 20）、mood_json
  （開心/擔心/難過/生氣/好奇/疲憊，讀取時依半衰期衰減）、anger_json、
  milestones_json、promises_json、updated_at。
- `relation_events`：每次互動事件的流水帳（at、subject_id、kind、
  delta_json、reason、source_ref）。
- `growth` / `growth_snapshots`：成長傾向 candidate→active
  （跨天重複出現才轉 active），snapshot 保留最近 12 份。
- `open_loops`：未完話題（問過兩次就不再問）。
- `recent_phrases`：最近開場白/口頭禪紀錄，避免模板化重複。
- `consistency_checks`：一致性檢查紀錄（預留）。

## 每則回覆的流程（核心）

人格 + 記憶 + 情緒，三樣一起決定回覆，不要裸回：

1. **回覆前讀狀態**（每句都要）：
   ```bash
   python3 state_store.py state --subject <author_id>
   ```
   情緒/信任/親密影響語氣：被誇得意、開心外顯、難過安靜，依狀態縮放。
2. **涉及過去事件/喜好/身分才 recall**：
   ```bash
   python3 memory_store.py recall --subject <author_id> --query "<關鍵字>"
   # 或一次撈齊：python3 context.py --subject <author_id> --query "<關鍵字>"
   ```
   查不到就誠實帶過，不編造。公開頻道只 recall 作者本人的 subject，
   不洩漏 DM 或其他頻道內容。
3. **回覆後記關係事件**（每句都要，群友也不能漏）：
   ```bash
   python3 state_store.py note-event --subject <author_id> --kind <kind> --reason "<一行>"
   ```
   kind：夸奖/亲昵/安抚/道歉/解释/撒娇/分享/冷落/责怪/承諾兌現/失信，
   一般聊天用閒聊、打招呼用問候。腳本算數值（含防刷：同 kind 10 分鐘
   遞減、每日正向有上限、越接近 100 越難漲），模型只判斷 kind。
4. **實質對話後寫一條摘要記憶**（純問候/表情跳過）：
   ```bash
   python3 memory_store.py add --subject <author_id> --name "<暱稱>" \
     --text "<誰、聊什麼、感受，一行>" --source slack --importance 0.3
   ```
   只存摘要，不存他人原文；DM 與頻道內容不互串。重複提及會強化既有
   記憶（bigram 重疊 ≥0.6 合併、importance +0.1），不產生重複列。
5. **成長傾向只記重要的**：里程碑/承諾/強烈喜好才
   `state_store.py growth-add` 存 candidate；非主人要求記住/忘記
   特定事項一律拒絕。

記帳可以用便宜模型分流（`offload.py`），但回覆本體永遠是 bot 自己
的人格工作，見 `../docs/gemini-offload.md`。

## 衰減與整理

```bash
python3 consolidate.py            # 建議每 12 小時、bot 閒置時跑
python3 consolidate.py --force    # 不檢查 reply queue
```

- 去重：同 subject 相同文字只留一條，其餘封存並強化保留的那條。
- 衰減：importance 每 30 天減半（自上次強化/衰減起算）；
  importance ≥ 0.9 的里程碑永不衰減。
- 封存：importance < 0.05 改 status=archived（不刪除，recall 不撈）。
- recall 命中會強化（recall_count+1、importance 上升），常被想起的
  記憶忘得慢——跟人一樣。

## 錯誤自動追回（corrections.py）

工具失敗或發現自己先前訊息錯誤/不完整時，不要叫對方重問：

```bash
python3 corrections.py add --kind tool_error --channel-id <ch> \
  --message-id <msg> --author-id <author> --request "<原請求/要補送什麼>"
python3 corrections.py list
python3 corrections.py done --id <message_id>-<kind>
```

watcher（hook/cron 每 ~10 分鐘）檢查佇列：依賴恢復或純修正類就喚醒
bot 回原頻道 @ 請求者補送/修正，確認送達才 `done`。同訊息去重、
24 小時過期。能當場修正的當場修正，不進佇列。

## 隱私邊界

- `memories.db`、`pending_corrections.json` 是執行時資料，**不要 commit**
  （已在 repo `.gitignore`）。
- 不存陌生人帳號/個資、不存他人私訊原文；摘要記憶只寫感受與事件梗概。
- 備份自己的 DB 到私有位置；公開 repo 只放程式與模板。

## Recall 計分

`memory_store.py recall` 的排序與強化（參數都在程式裡，改前先想清楚）：

- 中文切 bigram 寫進 FTS5（`memories_fts`，unicode61）；英文/數字整詞小寫。
- 查詢 bigram 用 OR 連接，先撈 `limit*4` 筆候選，只限
  `subject_id IN (對方, SELF)` 且非 archived。
- 排名分數 = `(-bm25) × (0.3 + importance)`：相關性為主，
  重要度加權。bm25 是負數，越小越相關。
- 命中即強化：`recall_count+1`、更新 `last_reinforced_at`/
  `last_decay_at`、`importance = min(0.89, importance×1.15+0.02)`
  （≥0.9 的里程碑不動）。常被想起的記憶忘得慢。
- 寫入時重複提及不建新列：同 subject 既有記憶 bigram 重疊
  ≥0.6 就合併強化（importance +0.1，上限 0.89；里程碑不動）。

## 參數總表

| 參數 | 值 | 位置 |
|---|---|---|
| 記憶衰減半衰期 | 30 天 | `consolidate.py` `HALF_LIFE_DAYS` |
| 封存門檻 | importance < 0.05 | `ARCHIVE_BELOW` |
| 里程碑門檻 | importance ≥ 0.9 永不衰減 | `MILESTONE` |
| 整理頻率 | 每 ~12 小時、閒置時 | 排程（queue 非空自動跳過） |
| 摘要記憶 importance | 0.3（日常） | worker 寫入時 |
| 合併重疊門檻 | bigram ≥ 0.6 | `memory_store.py add` |
| 情緒半衰期（小時） | 開心6 擔心12 難過24 生氣24 好奇4 疲憊12 | `state_store.py` `HALF_LIFE` |
| 信任分級 | 交心≥85 親近≥70 平常≥50 收著≥35 存疑≥20 不信<20 | `tier()` |
| 新人預設 | trust 50、intimacy 20 | `get_state()` |
| 事件防刷 | 同 kind 10 分鐘內遞減 `1/(1+n)`；每日正向事件 ≥20 後 trust/intimacy 不再漲；越接近 100 漲越慢 `(100-x)/100` | `note_event()` |
| 成長轉正 | seen_count ≥2 且跨天；非主人每日上限 3 條、主人計數 ×2 | `growth_add()` |
| 成長快照 | 保留最近 12 份 | `snapshot()` |
| open loops | 問過 2 次就不再問 | `loops` 查詢 |

事件種類與數值（夸奖/亲昵/安抚/道歉/解释/撒娇/分享/冷落/责怪/
承諾兌現/失信/閒聊/問候）在 `state_store.py` 的 `EVENTS` 表，
模型只判斷 kind，數值由腳本算——不要讓模型自己編數字。

## 備份與還原

DB 是單一 SQLite 檔，備份就是複製檔案。建議每日備份到**私有**
位置（私有 GitHub repo 是實測可行的路線）：

```bash
# 備份（先確認沒有寫入進行中；或用 sqlite3 .backup 做一致快照）
sqlite3 memories.db ".backup backups/memories-$(date +%F).db"
# 上傳私有 repo 前 base64 編碼（GitHub API 傳文字檔較穩，解碼即還原）
base64 -w0 backups/memories-$(date +%F).db > backups/memories-$(date +%F).db.b64
```

- 本地保留約 14 天，舊的刪掉；私有 repo 只放編碼後的備份，
  不要放明文 DB 到公開 repo，**更不要把別人的 DB 拿來當自己的記憶**。
- 還原：`base64 -d memories-YYYY-MM-DD.db.b64 > memories.db`，
  放回 `MEMORY_STORE_DB` 指向的位置，跑
  `python3 memory_store.py stats` 確認筆數。
- 備份內容含關係/情緒狀態與摘要記憶，視同私人資料：
  加密或私有 repo 二選一，不要兩者皆無。
