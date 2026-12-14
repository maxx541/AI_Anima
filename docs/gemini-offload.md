# 便宜模型分流（Gemini offload pattern）

ATRI 的做法：主模型只做「她自己」的工作（人格回覆、判斷），
機械性的分類/標記/摘要交給便宜快速的模型（原版用 Gemini Flash
免費額度）。其他 bot 可照抄這個分工，模型可換。

## 分工邊界

**可以分流**（公開內容 only）：

- 訊息分類/篩選（聊天/點歌/查資料/垃圾…）
- 關係/情緒事件標記（note-event 的 kind）
- 一句話摘要記憶
- 關鍵字優先的搜尋提示（歌名+作品、遊戲名…）

**絕不分流**：

- DM、私密/親密內容（永遠不送便宜模型）
- 回覆本體（人格、記憶、情緒的整合是 bot 自己的工作）
- 主人專屬判斷（記住/忘記、權限、發佈決定）

## 流程

```
公開訊息進來
  → 主模型讀 persona + state（必要時 recall）→ 寫回覆 → 發送
  → 分流模型 classify（relation_event + summary + kind）
  → memory-store/offload.py 記 note-event + 摘要記憶
```

記帳在回覆之後、非同步也行；分流失敗（逾時/額度/503）就 fallback
手動判斷（預設閒聊、不寫摘要），**永遠不讓記帳擋住回覆**。

## classify helper 介面

`memory-store/offload.py` 預期一個 helper（環境變數 `GEMINI_HELPER`，
預設同目錄 `gemini.py`）：

```bash
python3 gemini.py classify --text "<公開訊息>"
# stdout: {"text": "{\"kind\":\"chat\",\"relation_event\":\"閒聊\",\"summary\":\"一句話摘要\"}"}
```

原版 prompt（可直接用，依 bot 功能調整 kind 選項）：

> 你是訊息分類器。判斷這則公開頻道訊息屬於哪一類，只回 JSON，不要其他文字：
> {"kind": "chat|other", "relation_event": "夸奖|亲昵|安抚|道歉|解释|撒娇|分享|冷落|责怪|承諾兌現|失信|閒聊|問候", "summary": "一句話摘要，20字內", "query": "若是搜尋請求：關鍵字組成的搜尋字串；否則空字串"}

實作要點（原版踩過的坑）：

- Gemini Flash 要關 thinking（`thinkingConfig.thinkingBudget: 0`），
  不然分類可能回空。
- temperature 低（0.2）、maxOutputTokens 小（256）、timeout 10 秒。
- API key 走安全儲存（Muse：`credentials.request_api_access`，
  provider 自取、api_hosts `["generativelanguage.googleapis.com"]`、
  bearer_header；本地：env，不 commit）。key 絕不進 repo/聊天。
- 同一帳號多把 key 共用額度，不要搞多帳號繞額度。
- 模型名稱會變，以官方文件為準；原版用 `gemini-3.8-flash`。
