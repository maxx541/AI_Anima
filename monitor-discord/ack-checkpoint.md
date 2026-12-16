# Ack 檢查站 — 分辨「正在寫」和「喚醒遺失」

2026-12-16 ATRI 實測後加入。改的是原本流程，不另建一套。

## 問題

muse-discord 的喚醒是 hook 每 5 秒輪詢 `reply_queue.json`，
喚醒時給訊息上 lease（原廠 600 秒），lease 內不重複喚醒。
但 lease 分不出兩種情況：

- worker 正在寫（正常，思考中位數約 20 秒）
- 喚醒遺失、worker 根本沒跑（實測發生過：喚醒發出、運行
  沒產出，卡滿 lease 才重試，表面上一直「輸入中」）

lease 縮太短會重複喚醒正常回覆（浪費 token），太長卡住
等太久。解法是 worker 主動回報「我開始寫了」。

## 設計

1. **標籤用現成的**：每則佇列訊息已有 `message_id`。
2. **worker ack**：被喚醒後第一批工具呼叫（跟查關係/情緒
   狀態同一批，零額外往返）寫 ack 檔：
   `~/muse-discord/acks/<message_id>.json`，內容 `{"ts": <epoch>}`。
   重喚醒時覆寫。
3. **檢查站 = hook 腳本**（零 token，每 5 秒）判斷：
   - 喚醒後 60 秒沒 ack → 喚醒遺失，重新喚醒
   - 有 ack、還沒 outbox → 正在寫，不打擾
   - ack 後 180 秒還沒 outbox → worker 寫到一半死了，
     保底重新喚醒
   - 訊息離開佇列 → 清掉 ack 檔
   - lease 同時由 600 改 180 秒（正常最慢約 103 秒，留餘裕）
4. **狀態可查、不經 LLM**：「Why no reply?」右鍵卡片的
   queued 分支多一行檢查站狀態，純讀 ack 檔回報
   （正在寫 X 秒／還沒 ack／保底接手）。

重喚醒不會迴圈：喚醒時 lease 重新計時，舊 ack 的時間戳
早於新 lease，要等 60 秒 worker 沒覆寫 ack 才會再判遺失。

## 改動位置（三處）

### 1. worker-prompt.md（步驟 1 之後）

```
ACK CHECKPOINT: in your FIRST tool batch of the run, alongside
the state lookup, write an ack file for every item you were
handed, so the wake checker knows you are actually writing
(no ack within 60s = wake lost, re-woken; ack but no outbox
within 3 min = re-woken as fallback):
mkdir -p ~/muse-discord/acks && for id in <message_id>...; do
  printf '{"ts":%s}' "$(date +%s)" > ~/muse-discord/acks/$id.json
done
Overwrite the ack even if one exists (a re-wake refreshes it).
```

### 2. hooks/scripts/muse-discord-mention-watch.sh

`LEASE_SECS=180`，due 判斷改為（ack 檔先讀成 map）：

```bash
due=$(printf '%s' "$open" | jq -c --argjson w "$woken" \
  --argjson now "$now" --argjson lease "$LEASE_SECS" \
  --argjson acks "$acks" \
  '[.[] | ($w[.message_id] // 0) as $lw
        | ($acks[.message_id] // 0) as $ack
    | select(
        ($lw + $lease) <= $now
        or ($lw > 0 and ($now - $lw) >= 60 and $ack <= $lw)
        or ($ack > 0 and ($now - $ack) >= 180
            and ($now - $lw) >= 60)
      )]')
```

ack map 的讀法與清理見 ATRI 的 hook 腳本（`acks/*.json`
逐檔讀 `ts`；不在佇列的 ack 檔刪掉）。

### 3. settings_ui.py（why_card 的 queued 分支）

純讀檔的 `ack_status(message_id)` 回傳一行狀態字串，
接在「I'm still working on it」後面。改完要重啟 monitor
（settings_ui 只 import 一次）。

## 注意

- 這是改 muse-discord 原廠檔案（hook 腳本、settings_ui），
  原廠更新時要手動合併這三處。
- ack 靠 worker 自律；忘了寫會被判遺失重喚醒，outbox
  nonce 擋重複送出，代價只是一次運行。
- 不要把標記藏進 Discord 訊息文字（隱藏字元）：訊息是
  寫完才送的，確認不了「正在寫」，還可能漏出去。
