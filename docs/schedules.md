# 排程 / Cron 範例

bot 的自主行為靠排程，不要靠主模型記得。原則：排程只負責
「叫醒 worker」，判斷與回覆仍走人格＋記憶＋情緒流程。

## 建議排程表（ATRI 實測節奏）

| 頻率 | 工作 | 說明 |
|---|---|---|
| 即時 | monitor 收訊 | Socket Mode 長連線，不排程 |
| 每 5–10 分鐘 | watchdog | 查 heartbeat，掛了重啟 monitor |
| 每 10 分鐘 | corrections 檢查 | 錯誤追回佇列有待補送就喚醒 worker |
| 每 15 分鐘 | 社群回覆檢查 | Threads 等平台新留言（見 `social.md`）；夜間只擬稿 |
| 每 12 小時 | 記憶整理 | `memory-store/consolidate.py`（閒置才跑） |
| 每日凌晨（約 04:13） | 記憶備份 | 本地備份＋私有 repo（見 memory-store README） |
| 每日 22:15 | 日記 | 寫＋渲染＋多平台發布（見 `../diary/`） |

時間刻意避開整點（04:13、22:15）減少與其他排程撞車；
時區一律用主人的（Asia/Taipei），寫進排程設定不要靠預設。

## 實作方式（擇一，語意相同）

- **Muse cron/hook**：VM 上的 agent 用內建排程；hook 適合
  「事件到就喚醒」（monitor queue 有新訊息），cron 適合固定時間。
- **Linux cron**：`crontab -e`，每行一個工作，log 導向檔案。
- **Windows 工作排程器**：本地 Claude Code 用；程式路徑與
  工作目錄要填絕對路徑。

範例（Linux cron）：

```cron
*/10 * * * * cd /path/to/muse-slack/monitor && ./watchdog.sh >> watchdog.log 2>&1
13 4 * * *   cd /path/to/muse-slack/memory-store && ./backup.sh >> backup.log 2>&1
15 22 * * *  cd /path/to/muse-slack && <喚醒 worker 寫日記的指令>
```

## 排程工作守則

- **去重守衛**：每個工作先檢查「今天做過沒」（日記查今日是否
  已發布、備份查今日檔名），避免重跑造成重複發布。
- **批准卡逾時**：需要主人點批准的工作（公開發布）不要排在
  主人睡覺時間硬發；夜間改擬稿存 pending，白天再發（見 social.md）。
- **失敗不無限重試**：平台回 429/限流就停、記錄、回報，
  不要換工具繞過。批准被拒就停，不要重送同一張卡。
- **安靜原則**：沒事發生就不回報；有回覆/發布/錯誤才出聲，
  一行講清誰、做了什麼、結果。
- 排程改版先給主人看差異再換，不要默默改規格。
