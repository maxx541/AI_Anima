# bridge/ — 工具橋（AstrBot 外掛）

`astrbot_plugin_tool_bridge/`：讓 AI 呼叫主人電腦上少數受控工具的 AstrBot 外掛
（點歌、查遊戲資料、遊戲資訊卡、手機信箱）。**只執行工具，不呼叫 LLM。**

- 使用方式、工具清單、點歌與語音訊息流程、限額與安全：[`docs/bridge-plugin.md`](../docs/bridge-plugin.md)
- 手機端規格：[`docs/phone-end.md`](../docs/phone-end.md)
- 本資料夾**不含**：token、手機頁面、Live2D 模型、背景圖、任何原作素材。
- 點歌功能會從第三方平台下載內容，請先讀文件中的免責聲明；不建立 `audio_enabled.flag` 就不會啟用。
- 目前**尚未附 LICENSE**（保留所有權利）。
