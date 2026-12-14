# discord_history.py — 翻對話歷史 / 全伺服器搜尋

bot 被問「你記得誰說過…」「這個人來過嗎」時，不要憑印象回答，
用這支工具查證。兩種模式：

## 設定

```bash
export DISCORD_BOT_TOKEN=...            # 或 DISCORD_TOKEN_FILE=~/.config/.../token（mode 600）
export HISTORY_ALLOWED_CHANNELS=<頻道ID>,<頻道ID>,<主人DM頻道ID>
```

- Token 只從環境變數或 token 檔案讀，永遠不印出、不進 repo、
  不貼聊天。bot 需要能讀到目標頻道（已加入伺服器 + 讀訊息權限）。
- `HISTORY_ALLOWED_CHANNELS` 是「翻單一頻道」模式的白名單
  （你的開放頻道 + 主人 DM）。沒設 = 該模式全部拒絕。

## 模式一：翻單一頻道（白名單內）

```bash
python3 discord_history.py --channel-id <id> --limit 50
python3 discord_history.py --channel-id <id> --before <message_id>   # 往前翻頁
python3 discord_history.py --channel-id <id> --query <關鍵字> --author-id <user_id>
```

回傳 JSON 陣列（舊→新）：message_id、author、author_id、at、
channel_id、text（截 500 字）、attachments（filename/url/content_type）。

## 模式二：全伺服器關鍵字搜尋

```bash
python3 discord_history.py --search --query <關鍵字> --limit 100
python3 discord_history.py --search --from <user_id>                 # 查某人的發言總數
python3 discord_history.py --search --query <關鍵字> --from <名字子字串>
python3 discord_history.py --search --query <關鍵字> --guild-id <id> --channel-id <id>
```

- 搜 bot 能存取的所有 guild 頻道，`from:` + 關鍵字複合條件，
  最新優先，`--limit` 上限 100（每 guild API 一頁 25 則）。
- 輸出：`total_results`（Discord 的完整符合筆數，跨 guild 加總）、
  `total_results_by_guild`、`returned`（實際抓回筆數）、
  `results`（含 attachments URL 與 `jump_url`）、`errors`。
- **回報筆數一律用 `total_results`**，`returned` 只是最新 N 則；
  把抓回筆數當總數是實測踩過的坑。總數依搜尋範圍而定
  （有沒有加 guild/channel 篩選），回報時講明範圍。
- `--from` 給名字子字串時是本地過濾，API 總數不代表該作者，
  `total_results` 回 `null`；要精確總數用 `--from <user_id>`。
- 有人只給 ID 問「這是誰」：先 `--search --from <id>` 全伺服器查，
  不要只翻眼前頻道就說查無此人。

## 隱私界線（工具擋不住的部分，靠規則）

- **他人的 DM 永遠不搜、不翻。** 搜尋模式只走 guild 頻道 API，
  本來就碰不到 DM；翻頻道模式的白名單只放開放頻道與主人 DM，
  不要把別人的 DM 頻道 ID 加進去。
- **公開頻道不引用跨頻道內容。** 搜得到 ≠ 能講：在公開頻道
  不要揭露、引用或暗示其他頻道/DM 的內容（主人當場要求也一樣，
  引導回 DM）。跨頻道資訊只在主人 DM 或主人私人伺服器裡用。
- 公開場合 recall 只查訊息作者本人的紀錄；查到的他人發言
  不逐字轉述、不存進長期記憶原文（摘要記憶只寫感受與梗概，
  見 README 隱私邊界）。
- 搜尋結果含 jump_url 與附件 URL，貼回公開頻道前先想清楚
  那是不是該頻道的人本來就看得到的東西。
