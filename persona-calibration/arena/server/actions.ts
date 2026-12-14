// Actions for the Persona-calibration Arena space（固定框架）。
//
// get_current_round：頁面載入時讀目前輪次的對戰資料來渲染；DB 尚無輪次時
//   先把種子輪次（範例輪，見 seed-round.ts）寫入 DB 再回傳。
// set_round：agent 設定新一輪（標籤、階段 stage、版本名、pairs），呼叫後頁面
//   就換新題目，並依階段換配色與標註（standard 標準學習=琥珀、stage1 第一階段
//   =海藍、stage2 第二階段=紫、stage3 第三階段最後考核=玫紅）；
//   舊 submissions 保留並標明輪次與階段。之後換輪/換階段只呼叫這個，不改頁面。
// submit_submission：送出整份結果，server 蓋上目前輪次標籤與版本名後存 DB。
// list_submissions：讀已保存 submissions（含輪次、每場 choice 與 note 備註）。
// 第二/三階段對話格式：pair 可帶 dialogue（逐行 speaker/text，blank=true 為
//   角色被挖掉的空格長框；第二階段挖一句、第三階段全挖可多個 blank，
//   scene 則是對話前的情境）。update_current_round_dialogue 可就地替目前
//   輪次補上 dialogue（依 q 對應），不換輪次 id、不清打標進度。

import { defineAction, z, type ActionsModule, type Ctx } from "@hatch/space-sdk";
import { desc, eq } from "drizzle-orm";
import * as schema from "./schema";
import { SEED_ROUND } from "./seed-round";

const answerSchema = z.object({
  ver: z.string().min(1).max(20),
  run: z.number().int().min(1).max(99),
  text: z.string().min(1).max(2000),
});

// 對話逐行：speaker 如「對方」「角色」「配角」「旁白」；
// blank=true 是 角色台詞被挖掉的空格（頁面畫成長框），text 留空。
const dialogueLineSchema = z.object({
  speaker: z.string().min(1).max(20),
  text: z.string().max(2000).default(""),
  blank: z.boolean().default(false),
});

const pairSchema = z.object({
  q: z.number().int().min(1).max(999),
  emo: z.string().min(1).max(20),
  scene: z.string().min(1).max(2000),
  orig: z.string().min(1).max(2000),
  group: z.number().int().min(0).max(99).default(1),
  // 第二/三階段的完整對話（挖空行 blank=true）；第三階段 scene 為對話前情境。
  dialogue: z.array(dialogueLineSchema).max(30).optional(),
  left: answerSchema,
  right: answerSchema,
});

type Pair = z.infer<typeof pairSchema>;

// request 進來的 dialogue 行可能省略 text/blank（有 default），存 DB/回傳前補齊。
function normalizePair(pair: z.input<typeof pairSchema>): Pair {
  return {
    ...pair,
    group: pair.group ?? 1,
    dialogue: pair.dialogue?.map((line) => ({
      speaker: line.speaker,
      text: line.text ?? "",
      blank: line.blank ?? false,
    })),
  };
}

// 階段決定頁面配色與標註：換階段時 set_round 帶 stage，頁面整體換色並顯示標註。
const stageSchema = z.enum(["standard", "stage1", "stage2", "stage3"]);
type Stage = z.infer<typeof stageSchema>;

const STAGE_LABELS: Record<Stage, string> = {
  standard: "標準學習",
  stage1: "第一階段",
  stage2: "第二階段",
  stage3: "第三階段・最後考核",
};

const STAGE_NOTES: Record<Stage, string> = {
  standard: "評審訓練：每場請在備註寫一句為什麼選這邊，理由會歸納進評審判準。",
  stage1: "單句對照：看場景與原台詞，選反應和語氣比較像角色的那句。",
  stage2: "完整對話裡 角色一句被挖成空格長框，原台詞淡色顯示在長框裡供對照，選填進去比較像的那句。",
  stage3: "先看情境，再看完整對話：角色台詞全挖成空格長框，原台詞淡色顯示在長框裡供對照，選整組填得比較像的那邊。",
};

// 舊輪次/舊紀錄沒有 stage 時由標籤推斷，讓既有「標準學習」等輪次也正確換色標註。
function inferStage(label: string, stored: string | null): Stage {
  const parsed = stageSchema.safeParse(stored);
  if (parsed.success) return parsed.data;
  if (label.includes("標準學習")) return "standard";
  if (label.includes("第二階段")) return "stage2";
  if (label.includes("第三階段") || label.includes("最後考核")) return "stage3";
  return "stage1";
}

const roundSchema = z.object({
  id: z.number(),
  label: z.string(),
  stage: stageSchema,
  stageLabel: z.string(),
  stageNote: z.string(),
  versions: z.array(z.string()),
  pairs: z.array(pairSchema),
});

type Round = z.infer<typeof roundSchema>;

const pickSchema = z.object({
  q: z.number().int().min(1).max(999),
  emo: z.string().min(1).max(20),
  group: z.number().int().min(0).max(99).default(0),
  leftVer: z.string().min(1).max(20),
  leftRun: z.number().int().min(1).max(99),
  rightVer: z.string().min(1).max(20),
  rightRun: z.number().int().min(1).max(99),
  // discard = 廢棄：題目本身有問題（推斷不出來、上下文不足），該場不計分。
  choice: z.enum(["left", "right", "tie", "bad", "both_ok", "discard"]),
  note: z.string().max(500).default(""),
});

type Pick = z.infer<typeof pickSchema>;

const statsSchema = z.object({
  wins: z.record(z.string(), z.number()),
  bothOks: z.number(),
  bads: z.number(),
  ties: z.number(),
  // 舊紀錄的 stats_json 沒有 discards，補 0。
  discards: z.number().default(0),
});

type Stats = z.infer<typeof statsSchema>;

const submissionSchema = z.object({
  id: z.number(),
  nickname: z.string(),
  round: z.number(),
  roundLabel: z.string(),
  stage: stageSchema,
  stageLabel: z.string(),
  versions: z.array(z.string()),
  stats: statsSchema,
  createdAt: z.string(),
  picks: z.array(pickSchema),
});

function tally(picks: Pick[]): Stats {
  const wins: Record<string, number> = {};
  let bothOks = 0;
  let bads = 0;
  let ties = 0;
  let discards = 0;
  for (const p of picks) {
    if (p.choice === "tie") ties++;
    else if (p.choice === "both_ok") bothOks++;
    else if (p.choice === "bad") bads++;
    else if (p.choice === "discard") discards++;
    else {
      const winner = p.choice === "left" ? p.leftVer : p.rightVer;
      wins[winner] = (wins[winner] ?? 0) + 1;
    }
  }
  return { wins, bothOks, bads, ties, discards };
}

function parseJsonArray<T>(json: string, item: z.ZodType<T>): T[] {
  try {
    const parsed = z.array(item).safeParse(JSON.parse(json));
    return parsed.success ? parsed.data : [];
  } catch {
    return [];
  }
}

async function loadCurrentRound(ctx: Ctx): Promise<Round> {
  const db = ctx.db<typeof schema>();
  const [current] = await db
    .select()
    .from(schema.rounds)
    .where(eq(schema.rounds.isCurrent, 1))
    .orderBy(desc(schema.rounds.id))
    .limit(1);
  if (current) {
    const stage = inferStage(current.label, current.stage);
    return {
      id: current.id,
      label: current.label,
      stage,
      stageLabel: STAGE_LABELS[stage],
      stageNote: current.stageNote.trim() || STAGE_NOTES[stage],
      versions: parseJsonArray(current.versionsJson, z.string()),
      pairs: parseJsonArray(current.pairsJson, pairSchema),
    };
  }
  // DB 尚無輪次：寫入種子輪次（範例輪）作為目前輪次，確保打開就能打。
  const [seeded] = await db
    .insert(schema.rounds)
    .values({
      label: SEED_ROUND.label,
      stage: "stage1",
      versionsJson: JSON.stringify(SEED_ROUND.versions),
      pairsJson: JSON.stringify(SEED_ROUND.pairs),
      isCurrent: 1,
    })
    .returning();
  if (!seeded) throw new Error("輪次載入失敗，請重新整理");
  return {
    id: seeded.id,
    label: seeded.label,
    stage: "stage1" as Stage,
    stageLabel: STAGE_LABELS.stage1,
    stageNote: STAGE_NOTES.stage1,
    versions: [...SEED_ROUND.versions],
    pairs: SEED_ROUND.pairs as Pair[],
  };
}

export const Actions = {
  get_current_round: defineAction({
    description:
      "Returns the current Arena round stored in the backend (round label, stage with its label/note for page color and annotation, version names, and all match pairs with scene, original line, group, and left/right answers) for the page to render; seeds the placeholder round on first use.",
    request: z.object({}),
    response: roundSchema,
    async handler(ctx) {
      return loadCurrentRound(ctx);
    },
  }),

  set_round: defineAction({
    description:
      "Sets a new Arena round in the backend: give a round label (e.g. 第二階段-1), the stage (standard=標準學習 amber, stage1=第一階段 teal, stage2=第二階段 purple, stage3=第三階段最後考核 rose; the page recolors and shows the stage annotation, optional stageNote overrides the default note), the two version names (e.g. [vA, vB]), and the pairs array (each with q, emo, scene, orig, group, left/right {ver, run, text}); for stage2/stage3 also give each pair a dialogue array of lines {speaker (對方/角色/旁白…), text, blank} rendering as a script — stage2 digs out one character line as a blank long box between the surrounding lines, stage3 digs out every character line (multiple blank lines, candidates fill them in order) with scene as the situation shown before the dialogue; the dug-out original line(s) in orig render faintly inside the blank long box(es) for comparison — for stage3 separate each dug-out line in orig with a newline so each blank shows its own; the page then shows the new matches in that stage color and old submissions stay labeled with their round and stage.",
    request: z.object({
      label: z.string().trim().min(1).max(40),
      stage: stageSchema.optional(),
      stageNote: z.string().trim().max(200).optional(),
      versions: z.array(z.string().trim().min(1).max(20)).length(2),
      pairs: z.array(pairSchema).min(1).max(200),
    }),
    response: roundSchema,
    async handler(ctx, args) {
      const stage = args.stage ?? inferStage(args.label, null);
      const stageNote = args.stageNote?.trim() ?? "";
      const pairs = args.pairs.map(normalizePair);
      const db = ctx.db<typeof schema>();
      await db.update(schema.rounds).set({ isCurrent: 0 });
      const [inserted] = await db
        .insert(schema.rounds)
        .values({
          label: args.label,
          stage,
          stageNote,
          versionsJson: JSON.stringify(args.versions),
          pairsJson: JSON.stringify(pairs),
          isCurrent: 1,
        })
        .returning();
      if (!inserted) throw new Error("設定新輪次失敗，請再試一次");
      ctx.invalidateQueries();
      return {
        id: inserted.id,
        label: inserted.label,
        stage,
        stageLabel: STAGE_LABELS[stage],
        stageNote: stageNote || STAGE_NOTES[stage],
        versions: args.versions,
        pairs,
      };
    },
  }),

  update_current_round_dialogue: defineAction({
    description:
      "Attaches dialogue script lines to the current round's pairs in place, matched by question number q (each entry: q plus dialogue lines {speaker, text, blank} with blank=true for dug-out character lines), keeping the same round id, answers, and labeling progress; returns the updated current round.",
    request: z.object({
      dialogues: z
        .array(
          z.object({
            q: z.number().int().min(1).max(999),
            dialogue: z.array(dialogueLineSchema).min(1).max(30),
          }),
        )
        .min(1)
        .max(200),
    }),
    response: roundSchema,
    async handler(ctx, args) {
      const round = await loadCurrentRound(ctx);
      const byQ = new Map(
        args.dialogues.map((d) => [
          d.q,
          d.dialogue.map((line) => ({
            speaker: line.speaker,
            text: line.text ?? "",
            blank: line.blank ?? false,
          })),
        ]),
      );
      const pairs = round.pairs.map((pair) => {
        const dialogue = byQ.get(pair.q);
        return dialogue ? { ...pair, dialogue } : pair;
      });
      const db = ctx.db<typeof schema>();
      await db
        .update(schema.rounds)
        .set({ pairsJson: JSON.stringify(pairs) })
        .where(eq(schema.rounds.id, round.id));
      ctx.invalidateQueries();
      return { ...round, pairs };
    },
  }),

  submit_submission: defineAction({
    description:
      "Saves one completed Arena labeling result for the current round (nickname plus per-match group, left/right versions, choice including both_ok/bad/discard where discard=廢棄 marks a flawed question that scores for neither side, and optional note) stamped with the round label and version names, returning server-computed per-version win, both-ok, both-bad, and discard counts.",
    request: z.object({
      nickname: z.string().max(40).default(""),
      picks: z.array(pickSchema).min(1).max(200),
    }),
    response: submissionSchema,
    async handler(ctx, args) {
      const round = await loadCurrentRound(ctx);
      if (args.picks.length !== round.pairs.length) {
        throw new Error(
          `場次不符：目前輪次共 ${round.pairs.length} 場，收到 ${args.picks.length} 場，請重新整理後再送出`,
        );
      }
      const nickname = args.nickname.trim() || "評審";
      const picks = args.picks.map((p) => ({ ...p, note: p.note.trim() }));
      const stats = tally(picks);
      const db = ctx.db<typeof schema>();
      const [inserted] = await db
        .insert(schema.submissions)
        .values({
          nickname,
          round: round.id,
          roundLabel: round.label,
          stage: round.stage,
          versionsJson: JSON.stringify(round.versions),
          statsJson: JSON.stringify(stats),
          picksJson: JSON.stringify(picks),
        })
        .returning();
      if (!inserted) throw new Error("送出失敗，請再試一次");
      ctx.invalidateQueries();
      return {
        id: inserted.id,
        nickname: inserted.nickname,
        round: inserted.round,
        roundLabel: inserted.roundLabel,
        stage: round.stage,
        stageLabel: round.stageLabel,
        versions: round.versions,
        stats,
        createdAt: inserted.createdAt.toISOString(),
        picks,
      };
    },
  }),

  list_submissions: defineAction({
    description:
      "Lists saved Arena labeling submissions newest first, each with its round label, version names, per-version win/both-ok/both-bad/discard stats (discard=廢棄, flawed question excluded from scoring), nickname, timestamp, and full per-match pick details (question, emotion, group, left/right version and run, choice, note) for calibration review.",
    request: z.object({
      limit: z.number().int().positive().max(200).default(50),
    }),
    response: z.object({
      submissions: z.array(submissionSchema),
    }),
    async handler(ctx, args) {
      const db = ctx.db<typeof schema>();
      const rows = await db
        .select()
        .from(schema.submissions)
        .orderBy(desc(schema.submissions.id))
        .limit(args.limit);
      return {
        submissions: rows.map((row) => {
          const picks = parseJsonArray(row.picksJson, pickSchema);
          const versions = parseJsonArray(row.versionsJson, z.string());
          let stats: Stats;
          try {
            const parsed = statsSchema.safeParse(JSON.parse(row.statsJson));
            stats = parsed.success ? parsed.data : tally(picks);
          } catch {
            stats = tally(picks);
          }
          const stage = inferStage(row.roundLabel, row.stage);
          return {
            id: row.id,
            nickname: row.nickname,
            round: row.round,
            roundLabel: row.roundLabel,
            stage,
            stageLabel: STAGE_LABELS[stage],
            versions,
            stats,
            createdAt: row.createdAt.toISOString(),
            picks,
          };
        }),
      };
    },
  }),
} satisfies ActionsModule;
