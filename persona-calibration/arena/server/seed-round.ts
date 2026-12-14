// Seed round, written to the DB by get_current_round only when no round
// exists yet, so a fresh arena is playable immediately. After that,
// rotate with set_round — never edit this file to change questions.
//
// PLACEHOLDER DATA: the lines below are invented examples, not any real
// character's lines. Replace with your own first round, or just call
// set_round once after building and ignore the seed.

export const SEED_ROUND = {
  label: "範例輪",
  versions: ["vA", "vB"],
  pairs: [
    {
      q: 1,
      emo: "得意",
      scene: "（範例場景）對方差點跌倒，角色扶住了他。",
      orig: "（範例原台詞）怎麼樣，我很可靠吧？",
      group: 1,
      left: { ver: "vA", run: 1, text: "小心一點，有我在不會讓你跌倒的。" },
      right: { ver: "vB", run: 1, text: "沒事吧？哼，我可是很可靠的。" },
    },
    {
      q: 2,
      emo: "抗議",
      scene: "（範例場景）對方叫了角色不喜歡的綽號。",
      orig: "（範例原台詞）不准這樣叫我。",
      group: 1,
      left: { ver: "vB", run: 1, text: "……請不要這樣稱呼我。" },
      right: { ver: "vA", run: 1, text: "不准！再叫一次試試看。" },
    },
  ],
};
