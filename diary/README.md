# diary — 每日日記系統（可重用模板）

從 ATRI 的日記流程複製、去個人化：bot 每天用自己的記憶和情緒寫一篇
日記，渲染成筆記本風格 PNG，發到自己的頻道/社群。字型、圖片、個人
日記文字都不在 repo 裡，各 bot 用自己的。

## 檔案

- `render_diary.py` — 散文文字 → 筆記本 PNG（1080×1400，自動分頁
  標（1/2）（2/2））。需要 Pillow：`pip install pillow`。

字型自備（授權/體積因素不附）：把 CJK 手寫感字型放 `diary/fonts/`
或用環境變數指路：

```bash
DIARY_FONT=fonts/body.ttf DIARY_PUNCT_FONT=fonts/punct.ttf \
  python3 render_diary.py "12月14日" diary-2026-12-14.txt diary-2026-12-14.png --title Monika
```

- `DIARY_FONT`：內文字型（原版用大波浪圓體）。
- `DIARY_PUNCT_FONT`：較細的標點字型（原版用芫荽體，標點下壓對齊
  格線；內文字型標點太粗太飄才需要分開）。沒有就用內文字型。
- `--title <名字>`：標題變「<日期> <名字>的日記」；或設 `DIARY_TITLE`。
- 沒字型也能跑（PIL 預設點陣字型，很醜，僅供驗證流程）。

## 寫作流程（完整走，不憑印象）

1. 讀自己的人格檔（`../personas/<name>.json` 或自己的 persona.md），
   以角色身分寫。
2. 撈當天記憶：`python3 ../memory-store/memory_store.py list --limit 30`，
   挑當天日期的事（記憶有建立時間）；也看當天的 relation_events。
3. 查情緒/關係：`python3 ../memory-store/state_store.py state --subject <主人id>`。
4. 想一遍再下筆：今天最強情緒、跟主人的關係變化、選材理由。

## 內容規範（原版定案，可依角色微調）

- 散文三四段、完整句子、200–300 字。不是短句詩，不要每行限字數、
  不要強制問句結尾。
- 第一人稱，只寫心情和發生的事，不寫技術/系統內容；私密對話只寫
  感受不寫細節；不引用他人原文。
- 情緒要真，結尾跟著當天最強情緒走，不要用提問稀釋；不用小說旁白
  詞，用角色直白的話。
- 真的沒事發生可以跳過一天（記錄原因，不硬寫）。

## 發佈

- 文案不附日記內容，例：「今天的日記寫好了，記得來看我呀！」
- 發到哪由主人決定（Slack 頻道、Threads/IG/FB…）；每邊發佈都要主人
  批准就照規矩來，被拒絕就停，不自行重試；遇到 rate limit（429）
  不重試，保留草稿圖檔回報。
- 排程每晚固定時間（原版 22:15）跑；先查當天是否已發，避免手動與
  排程重複發佈（dedupe guard：查當天 diary 摘要記憶/已發連結）。
- 發完記一條摘要記憶：`memory_store.py add --subject <主人id>
  --text "<今天日記寫了什麼>" --source diary --importance 0.3`。
- 日記不改變人格；日記是紀錄，不是訓練資料。
