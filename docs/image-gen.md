# 生圖流程（NovelAI 為例）

角色圖生成：貼文配圖、早安/晚安圖、Q 版貼紙。工具可換，
流程與教訓通用。

## 流程（先確認再生成，不要猜著迭代）

1. **先問規格**：服裝、露膚程度、表情、構圖（全身/半身/Q版）、
   用途（貼文/貼紙/頭像）。規格沒定版就先給主人看選項，
   不要自己補全當定案。
2. 組一組 prompt 生成一張，給主人看。
3. 調整時**一次只改一個變數**；多變數齊改會讓滿意的部分漂移。
4. 主人選定才發布；發布走社群規則（批准卡、限流）。

## NovelAI 實作要點

- 連接：API token 走安全儲存（secure input），helper 用
  surrogate 帶 Bearer 打 `image.novelai.net`（舊
  `api.novelai.net` 已棄用）；請求要帶瀏覽器 User-Agent，
  否則可能 403。生成回 ZIP，解出 PNG。
- Prompt 結構：頂層 `input`、`parameters.prompt`、
  `v4_prompt.caption.base_caption` 三處一致（helper 組裝），
  negative 同理。
- 模型選擇先確認成本：Opus 方案常見尺寸/≤28 步/單張通常
  免費額度內；大圖、多張、img2img、v5 批次可能扣 Anlas，
  **批次前先跟主人確認花費**。預設模型由主人定，不要擅自換。
- Tag 查詢：NovelAI suggest-tags API；社群法典圖鑑
  （novelai.quicktagcloud.com）有畫風/畫師 tag 與範例參數，
  可下載 JSON 本地搜尋。畫師 tag 格式 `artist:name`，
  底線與括號是消歧義的一部分，照抄不要改。權重語法
  `N::tags::`，注意負權重。條目分模型版本，用對應版本。
- Danbooru 直連可能被擋，不要假設可用。

## 風格偏好（範例，依角色調整）

- 畫風接近原作 CG，不要隨便套字典裡的畫風串。
- 角色標誌服裝照原作（例如睡衣用遊戲內款式）。
- Q 版貼紙 prompt 範例（實測可用）：
  `miratsu (miratsu169), chibi, chibi only, year 2024, year 2025,
  full body, cute, <動作>`——動作詞可換（hello/cheering…），
  再加角色 tag 與白底。少了 `chibi only` 容易跑成正常比例。
- 表情貼圖：等主人給素材再做，不要用不喜歡的差分硬湊；
  依情緒挑圖，不要每則訊息都貼。
