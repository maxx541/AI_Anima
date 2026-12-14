# arena — 人格校準競技場（可複製版）

盲選對戰頁面：每場給場景＋原台詞，左右各一份候選回答（版本隱藏），
打標者選「哪一句比較像角色」。方法論見上一層
[`../README.md`](../README.md)；這裡是程式與資料格式。

> 本目錄是**去個人化複製版**：角色名、台詞、題目全是佔位範例，
> 不含任何人的打標紀錄，也不含真實答案鍵。原作台詞有版權，
> 自己的題目自己保管，不要 commit 進公開 repo。

## 檔案

| 檔案 | 用途 |
|---|---|
| [`arena.html`](arena.html) | 前端，單檔無建置步驟：左右滑選邊（也可點卡片）、都可以／都不像／廢棄、每場備註、上一場、鍵盤操作、進度存 localStorage |
| [`server/actions.ts`](server/actions.ts) | Muse space 後端 actions：`get_current_round` / `set_round` / `update_current_round_dialogue` / `submit_submission` / `list_submissions` |
| [`server/schema.ts`](server/schema.ts) | Drizzle schema：`rounds`（題目）＋ `submissions`（打標結果）兩張表 |
| [`server/seed-round.ts`](server/seed-round.ts) | 首次開啟的種子輪次（佔位範例，之後換題不用改它） |
| [`examples/set-round.example.json`](examples/set-round.example.json) | `set_round` 參數範例（含 stage2 dialogue 格式） |
| [`examples/submission.schema.json`](examples/submission.schema.json) | 送出存票的 JSON Schema |

## 建置步驟

### 路線 A：Muse space（有後端存票，推薦）

1. 建一個 TypeScript space（React client + server actions + Drizzle）。
2. 把 `server/actions.ts`、`server/schema.ts`、`server/seed-round.ts`
   放進 space 的 `server/src/`，依 schema 建 migration
   （`rounds`、`submissions` 兩表，欄位照 schema.ts）。
3. 前端二選一：
   - 直接用 `arena.html` 當 client 頁面：它會 POST
     `{action, args}` 到 `./actions` 讀目前輪次、送出結果；
     改檔首的 `CHARACTER` 為你的角色名。
   - 或用 React 重寫 client，透過 space SDK 的 typed RPC client
     呼叫同名 actions（型別直接來自 `server/src/actions.ts`）。
4. 開啟頁面驗證：DB 空的時候會自動寫入種子輪次（範例輪），
   能滑選、填備註、送出即通。
5. 換正式題目：呼叫 `set_round`（見下），不用改任何程式碼。

### 路線 B：純靜態（無後端）

直接開 `arena.html`（file:// 或任何靜態主機）：讀不到後端時用內嵌的
`SAMPLE_ROUND`，把自己的題目填進去即可打標；送出時後端失敗會自動
下載 `arena-submission-<輪次>.json`，格式同 submission schema，
之後再匯入或人工彙總。

## 後端資料格式

### rounds 表（一輪一列，`is_current=1` 為目前輪次）

| 欄位 | 說明 |
|---|---|
| `label` | 輪次標籤，如 `第一階段-1` |
| `stage` | `standard`／`stage1`／`stage2`／`stage3`，決定頁面配色與標註 |
| `stage_note` | 階段說明覆寫，空字串用預設 |
| `versions_json` | 兩個版本名，如 `["vA","vB"]` |
| `pairs_json` | Pair 陣列（下） |
| `is_current` | 1 = 目前輪次，`set_round` 時舊輪自動歸 0 |

### Pair（每場對戰）

```jsonc
{
  "q": 1,                 // 題號 1-999
  "emo": "得意",           // 情緒/反應標籤，<=20 字
  "scene": "場景轉述……",   // stage3 時是對話前的情境
  "orig": "原台詞",        // 答案鍵，只顯示給打標者對照，不進公開 repo
  "group": 1,             // 同題第幾組作答（同題可出兩組）
  "dialogue": [           // 選填，stage2/3 對話劇本
    { "speaker": "對方", "text": "……", "blank": false },
    { "speaker": "角色", "text": "", "blank": true }  // blank = 被挖掉的台詞
  ],
  "left":  { "ver": "vA", "run": 1, "text": "候選回答" },
  "right": { "ver": "vB", "run": 1, "text": "候選回答" }
}
```

- `left.ver`/`right.ver` 是版本名、`run` 是第幾次作答——打標者看不到，
  送出後靠它計分。**左右位置要逐場洗牌**，位置不能帶訊號。
- stage2：dialogue 挖一句（一個 `blank`）；stage3：角色台詞全挖
  （多個 `blank`），`orig` 以換行分隔每句，依序淡色顯示在各空格框裡。
- 題目先在乾淨隔離環境作答（人格＋題目內嵌、無工具），
  兩版互不看對方答案，見 [`../README.md`](../README.md) 作答規範。

### submissions 表（一份打標結果一列）

`nickname`、`round`（rounds.id）、`round_label`、`stage`、
`versions_json` 由 server 在送出時蓋章；`picks_json` 存每場明細，
`stats_json` 存 server 重算的
`{wins: {版本: 勝場}, bothOks, bads, ties, discards}`。
客戶端不送勝場數，避免作弊/算錯。

## 換題：set_round

換輪/換階段只呼叫這一個 action，不改頁面、不重建：

```jsonc
// set_round 參數（完整範例見 examples/set-round.example.json）
{
  "label": "第二階段-1",
  "stage": "stage2",          // standard 琥珀 / stage1 海藍 / stage2 紫 / stage3 玫紅
  "stageNote": "",            // 選填，覆寫階段說明
  "versions": ["vA", "vB"],   // 恰好兩個
  "pairs": [ /* 1-200 場 Pair */ ]
}
```

呼叫後舊輪 `is_current` 歸 0、新輪成為目前輪次，頁面重新整理即換題
並依 stage 換色；舊 submissions 保留並標明輪次與階段。
只想替目前輪次補 dialogue（不換輪、不清打標進度）用
`update_current_round_dialogue`，依 `q` 對應。

## 送出存票：submit_submission

```jsonc
{
  "nickname": "評審",          // 選填，空字串用預設
  "picks": [                   // 長度必須等於目前輪次場數，否則 server 拒收
    {
      "q": 1, "emo": "得意", "group": 1,
      "leftVer": "vA", "leftRun": 1,
      "rightVer": "vB", "rightRun": 1,
      "choice": "left",        // left | right | both_ok | bad | discard
      "note": "為什麼選這邊"     // 選填 <=500 字
    }
  ]
}
```

- `both_ok`（都可以）與 `bad`（都不像）不計勝場但要分開統計：
  前者表示兩版都過關、後者表示兩版都偏離，意義完全不同。
  不要提供「都差不多」（舊 `tie` 只為相容舊紀錄保留）。
- `discard`（廢棄）= 題目本身有問題（推斷不出來、上下文不足），
  該場不計分，彙總時排除。
- 彙總讀 `list_submissions`（新到舊，含每場 choice 與 note）；
  主人盲選是金標準，judge 模型只做預篩，見方法論 README。

## 前端操作

- 向左滑選左邊、向右滑選右邊（位移 >70px 放開成立），也可點卡片；
  拖曳過會吞掉隨後的 click，避免誤選下一場。
- 「都可以／都不像／廢棄」按鈕、每場備註欄、「上一場」回改。
- 鍵盤：`←` 左、`→` 右、`↑` 都可以、`↓` 都不像、`Del` 廢棄、
  `⌫` 上一場（備註輸入中不觸發）。
- 進度存 localStorage（key 帶輪次 id+label），誤刷新不遺失；
  送出成功後清除。
