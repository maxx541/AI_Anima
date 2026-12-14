# rendering — 圖片渲染工具

bot 把文字渲染成圖片發到頻道/社群用的小工具。需要 Pillow
（`pip install Pillow`）。

## 字型自備（重要）

**repo 不附任何字型檔案**（授權與體積因素）。自己取得有授權的
CJK 字型後二選一：

- 放 `rendering/fonts/body.ttf`（內文）與 `rendering/fonts/bold.ttf`
  （粗體/名字）；或
- 用環境變數指路徑：`CARD_FONT`、`CARD_FONT_BOLD`。

日記渲染同理，見 [`../diary/README.md`](../diary/README.md)
（`DIARY_FONT` / `DIARY_PUNCT_FONT`，原版用大波浪圓體＋芫荽體，
都要自己取得）。沒字型也能跑，PIL 預設點陣字型，很醜，
僅供驗證流程。emoji 會被濾掉，避免豆腐框。

## message_card.py — Discord 訊息卡

成員頭像（圓形）＋顯示名稱＋時間＋訊息內容，Discord 深色底，
把一則訊息渲染成圖片卡：

```bash
python3 message_card.py --name "<顯示名稱>" --text "<訊息內容>" \
  --avatar <圖片檔或 https URL> --time "今天 22:15" --out card.png
```

- `--avatar` 可省略（藍色圓圈佔位）；給 URL 時會下載該頭像。
- `--width` 預設 1080；文字自動換行，上限 20 行。
- 隱私：卡片內容等同引用原文，公開頻道不要渲染 DM 或
  其他頻道的訊息（見 `../memory-store/discord-history.md` 隱私界線）；
  頭像/名字是公開資訊才用。

## 其他渲染

- 日記筆記本 PNG：[`../diary/render_diary.py`](../diary/render_diary.py)
  （散文分頁、標點字型分離，字型自備）。
