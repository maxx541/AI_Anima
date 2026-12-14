// Drizzle schema for the persona-calibration Arena (Muse space backend).
//
// Fixed frame: match data lives in the `rounds` table; the page renders
// the current round (is_current = 1). Rotating questions = one set_round
// call with new data, no page-code change.
// One submission = one labeler's completed round: round label + stage +
// version names stamped server-side, picks_json holds per-match detail
// (question, emotion tag, group, left/right version+run, choice, note),
// stats_json holds server-recomputed wins / both_ok / bad / discard.
// No version-specific columns: stats_json is keyed by version name, so
// any pair of persona versions works without a migration.

import { integer, sqliteTable, text } from "drizzle-orm/sqlite-core";

export const rounds = sqliteTable("rounds", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  label: text("label").notNull(),
  // standard | stage1 | stage2 | stage3 — drives page color + annotation;
  // null on legacy rows, inferred from label (see actions.ts inferStage).
  stage: text("stage"),
  stageNote: text("stage_note").notNull().default(""),
  versionsJson: text("versions_json").notNull(), // e.g. '["vA","vB"]'
  pairsJson: text("pairs_json").notNull(), // Pair[] — see actions.ts pairSchema
  isCurrent: integer("is_current").notNull().default(0),
  createdAt: integer("created_at", { mode: "timestamp_ms" })
    .notNull()
    .$defaultFn(() => new Date()),
});

export const submissions = sqliteTable("submissions", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  nickname: text("nickname").notNull(),
  round: integer("round").notNull().default(1), // rounds.id at submit time
  roundLabel: text("round_label").notNull().default(""),
  stage: text("stage"),
  versionsJson: text("versions_json").notNull().default("[]"),
  statsJson: text("stats_json").notNull().default("{}"),
  picksJson: text("picks_json").notNull(), // Pick[] — see actions.ts pickSchema
  createdAt: integer("created_at", { mode: "timestamp_ms" })
    .notNull()
    .$defaultFn(() => new Date()),
});
