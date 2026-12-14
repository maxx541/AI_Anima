#!/usr/bin/env python3
"""Memory consolidation.

Reusable template (copied from the ATRI memory system, de-personalized).
Run every ~12h when the bot is idle (reply queue empty, if one is configured):
- dedupe: identical text for the same subject -> archive the copies
- decay: importance halves every 30 days since last decay/reinforcement;
  memories with importance >= 0.9 (milestones) never decay
- archive: importance < 0.05 -> status='archived' (kept, not deleted,
  excluded from recall)
Recall hits reinforce importance (see memory_store.recall).
"""
import argparse, json, os, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path

DB = Path(os.environ.get("MEMORY_STORE_DB") or Path(__file__).with_name("memories.db"))
# Optional idle guard: skip while a reply queue file is non-empty.
# Default: ../monitor-slack/reply_queue.json (the muse-slack monitor queue); set REPLY_QUEUE
# to another path, or REPLY_QUEUE=none to disable the guard.
_q = os.environ.get("REPLY_QUEUE")
QUEUE = None if _q == "none" else Path(_q or Path(__file__).parent.parent / "monitor-slack" / "reply_queue.json")
HALF_LIFE_DAYS = 30.0
ARCHIVE_BELOW = 0.05
MILESTONE = 0.9


def ensure_schema(con):
    con.execute("""CREATE TABLE IF NOT EXISTS memories(
      id INTEGER PRIMARY KEY, created_at TEXT, event_date TEXT,
      subject_id TEXT, subject_name TEXT, text TEXT, tags TEXT,
      importance REAL, source_kind TEXT, confidence TEXT, status TEXT DEFAULT 'active')""")
    cols = {r[1] for r in con.execute("PRAGMA table_info(memories)")}
    if "last_reinforced_at" not in cols:
        con.execute("ALTER TABLE memories ADD COLUMN last_reinforced_at TEXT")
    if "last_decay_at" not in cols:
        con.execute("ALTER TABLE memories ADD COLUMN last_decay_at TEXT")
    if "recall_count" not in cols:
        con.execute("ALTER TABLE memories ADD COLUMN recall_count INTEGER DEFAULT 0")
    con.commit()


def parse(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="path to memories.db (overrides MEMORY_STORE_DB)")
    ap.add_argument("--queue", default=None,
                    help="reply queue JSON to check for idleness ('none' disables)")
    ap.add_argument("--force", action="store_true", help="run even if the queue is non-empty")
    a = ap.parse_args()
    queue = QUEUE if a.queue is None else (None if a.queue == "none" else Path(a.queue))
    if not a.force and queue and not queue.exists():
        print(f"warning: reply queue {queue} not found; idle guard disabled "
              "(set REPLY_QUEUE or --queue, or 'none' to silence)", file=sys.stderr)
    if not a.force and queue and queue.exists():
        try:
            q = json.loads(queue.read_text() or "[]")
            items = q if isinstance(q, list) else q.get("items", [])
            if items:
                print(json.dumps({"skipped": "reply queue not empty", "queued": len(items)}))
                return 0
        except Exception:
            pass
    con = sqlite3.connect(a.db or DB)
    con.row_factory = sqlite3.Row
    ensure_schema(con)
    now = datetime.now(timezone.utc)
    deduped = decayed = archived = 0
    seen = {}
    for r in con.execute(
        "SELECT id, subject_id, text FROM memories WHERE status='active' ORDER BY id"
    ).fetchall():
        key = (r["subject_id"], (r["text"] or "").strip())
        if key in seen:
            con.execute("UPDATE memories SET status='archived' WHERE id=?", (r["id"],))
            # duplicate mention reinforces the kept memory's weight
            con.execute(
                "UPDATE memories SET recall_count=COALESCE(recall_count,0)+1, "
                "importance=CASE WHEN COALESCE(importance,0.5)>=0.9 THEN importance "
                "ELSE MIN(0.89, COALESCE(importance,0.5)+0.1) END WHERE id=?",
                (seen[key],))
            deduped += 1
        else:
            seen[key] = r["id"]
    for r in con.execute(
        "SELECT id, importance, created_at, last_reinforced_at, last_decay_at "
        "FROM memories WHERE status='active'"
    ).fetchall():
        imp = r["importance"] if r["importance"] is not None else 0.5
        if imp >= MILESTONE:
            continue
        anchor = parse(r["last_decay_at"]) or parse(r["last_reinforced_at"]) or parse(r["created_at"]) or now
        days = max(0.0, (now - anchor).total_seconds() / 86400.0)
        if days < 0.25:
            continue
        new_imp = imp * (0.5 ** (days / HALF_LIFE_DAYS))
        if new_imp < ARCHIVE_BELOW:
            con.execute(
                "UPDATE memories SET importance=?, status='archived', last_decay_at=? WHERE id=?",
                (round(new_imp, 4), now.isoformat(), r["id"]),
            )
            archived += 1
        else:
            con.execute(
                "UPDATE memories SET importance=?, last_decay_at=? WHERE id=?",
                (round(new_imp, 4), now.isoformat(), r["id"]),
            )
            decayed += 1
    con.commit()
    active = con.execute("SELECT count(*) FROM memories WHERE status='active'").fetchone()[0]
    total = con.execute("SELECT count(*) FROM memories").fetchone()[0]
    print(json.dumps({"deduped_archived": deduped, "decayed": decayed,
                      "archived_low_importance": archived,
                      "active": active, "total": total}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
