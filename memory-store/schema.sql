-- memory-store schema (SQLite). One DB holds memories + emotion/relation
-- state + growth + open loops. Created automatically by the scripts on
-- first run; this file is the canonical DDL for reference / manual init:
--   sqlite3 memories.db < schema.sql
-- or: python3 init_db.py [path]

CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY, created_at TEXT, event_date TEXT,
  subject_id TEXT, subject_name TEXT, text TEXT, tags TEXT,
  importance REAL, source_kind TEXT, confidence TEXT,
  status TEXT DEFAULT 'active',
  last_reinforced_at TEXT, last_decay_at TEXT,
  recall_count INTEGER DEFAULT 0);

-- FTS5 index over bigram-tokenized text/tags (Chinese recall).
-- memory_store.py writes bigrams into these columns; do not insert raw text.
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
  USING fts5(text, tags, tokenize='unicode61');

CREATE TABLE IF NOT EXISTS growth(
  id INTEGER PRIMARY KEY, created_at TEXT, updated_at TEXT,
  subject_id TEXT, kind TEXT, text TEXT, evidence TEXT, source_ref TEXT,
  confidence TEXT, seen_count INTEGER DEFAULT 1,
  first_seen TEXT, last_seen TEXT, status TEXT DEFAULT 'candidate');

CREATE TABLE IF NOT EXISTS growth_snapshots(
  id INTEGER PRIMARY KEY, taken_at TEXT, label TEXT, content_json TEXT);

-- One row per person: trust/intimacy/mood the bot feels toward them.
CREATE TABLE IF NOT EXISTS relations(
  subject_id TEXT PRIMARY KEY, trust_score REAL DEFAULT 50,
  trust_tier TEXT, intimacy REAL DEFAULT 20,
  mood_json TEXT DEFAULT '{}', anger_json TEXT DEFAULT '{}',
  milestones_json TEXT DEFAULT '[]', promises_json TEXT DEFAULT '[]',
  updated_at TEXT);

-- Append-only ledger of every interaction event (drives relations).
CREATE TABLE IF NOT EXISTS relation_events(
  id INTEGER PRIMARY KEY, at TEXT, subject_id TEXT,
  kind TEXT, delta_json TEXT, reason TEXT, source_ref TEXT);

CREATE TABLE IF NOT EXISTS open_loops(
  id INTEGER PRIMARY KEY, subject_id TEXT, text TEXT,
  created_at TEXT, due_hint TEXT, status TEXT DEFAULT 'open',
  last_asked_at TEXT, asked_count INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS recent_phrases(
  id INTEGER PRIMARY KEY, at TEXT, subject_id TEXT,
  opener TEXT, catchphrase_used TEXT);

CREATE TABLE IF NOT EXISTS consistency_checks(
  id INTEGER PRIMARY KEY, at TEXT, answers_json TEXT, verdict TEXT);
