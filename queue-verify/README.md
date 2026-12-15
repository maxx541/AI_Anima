# queue-verify — 用歷史訊息驗證回覆佇列（不用 LLM）

問題：bot 的回覆佇列會積殘留——已經回過的項目沒被清掉，越積越多，
靠 LLM 自己記帳確認有沒有發，既慢又不可靠。

方法：Discord bot 權杖本來就能讀頻道歷史。用程式定期：

1. 拉每個開放頻道最近 15 則訊息，存到本地 log（message_id 去重）。
2. 跟回覆佇列比對：bot 在該頻道、該則訊息之後有發過訊息，
   就判定已回，自動從佇列移除。
3. 佇列裡重複的 message_id 自動排除，只留最新一筆。

全程純程式，不經過 LLM。運作正常時佇列幾分鐘內就清掉，
不需要翻很舊的歷史，近期 15 則就夠。

## 用法

- 設定環境變數 `BOT_ID`（bot 的 user id）和 `CHANNELS`
  （逗號分隔的頻道 id）。
- 需要一個能拉頻道歷史的工具 `discord_history.py`
  （`--channel-id <id> --limit 15`，輸出 JSON 陣列，
  含 message_id / author_id / at 欄位），路徑在腳本開頭調整。
- 佇列檔格式：JSON 陣列，每筆含 `message_id`、`channel_id`、`queued_at`
  （unix 秒）。
- 掛在 watchdog / cron 上每分鐘跑一次即可：
  `python3 queue_verify.py`
