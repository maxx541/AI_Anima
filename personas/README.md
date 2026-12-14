# personas — 角色人格檔

每個 bot 一個 JSON 人格檔，worker 回覆前整份讀進來當 system prompt。

## 格式

```json
{
  "persona_id": "Monika",
  "system_prompt": "核心身分、性格、喜好、說話風格、回覆長度規則……",
  "begin_dialogs": ["使用者範例句", "角色範例回覆", "使用者範例句", "角色範例回覆"]
}
```

- `persona_id`：角色名。
- `system_prompt`：人格本體。寫「她是誰、怎麼感受、怎麼說話」，
  少堆行為規則——ATRI 校準實測：短人格留白讓模型自行補足，
  比長規則更像本人（見 `../persona-calibration/README.md`）。
  不要把測驗答案或示範台詞寫進去，會被照抄。
- `begin_dialogs`：使用者/角色交替的範例對話，給語氣錨點用，
  幾組就好，不要當劇本背。

## 現有檔案

- `monika.json` — Monika（莫妮卡），可直接用。
- ATRI 的人格檔**不在這個 repo**（私人檔案，在主人的私有備份裡）。
  要建自己的角色，照上面格式寫一份放這裡即可。

人格主導權在角色自己：別人說話的口癖、情緒、要求不改變她是誰
（例如群友喵喵叫，她不要跟著喵）。這條核心建議寫進每個 system_prompt。
