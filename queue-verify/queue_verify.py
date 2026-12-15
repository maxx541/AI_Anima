#!/usr/bin/env python3
"""Auto-save Discord history of open channels and verify the reply queue
against it -- no LLM. Design: save history locally,
compare with queue to know whether the bot already replied.

Each run:
1. Fetch latest 15 messages per open channel via discord_history.py.
2. Append new ones to ~/workspace/memory-store/discord_history_log.jsonl
   (dedupe by message_id).
3. For each reply_queue.json item: if the bot posted in that channel after
   the queued message (by timestamp), it was answered -> remove from
   queue. Duplicate message_ids in queue -> keep newest only.
"""
import json, os, subprocess, sys, time
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
QUEUE = f"{HOME}/muse-discord/reply_queue.json"
LOG = f"{HOME}/workspace/memory-store/discord_history_log.jsonl"
HISTORY = f"{HOME}/workspace/memory-store/discord_history.py"
BOT_ID = os.environ.get("BOT_ID", "")  # your bot user id
CHANNELS = os.environ.get("CHANNELS", "").split(",")  # comma-separated channel ids


def fetch(cid):
    try:
        out = subprocess.run([sys.executable, HISTORY, "--channel-id", cid,
                              "--limit", "15"], capture_output=True,
                             text=True, timeout=60)
        return json.loads(out.stdout) if out.returncode == 0 else []
    except Exception:
        return []


def ts(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0


def main():
    seen = set()
    if os.path.exists(LOG):
        for ln in open(LOG, encoding="utf-8"):
            try:
                seen.add(json.loads(ln)["message_id"])
            except Exception:
                pass
    atri_latest = {}  # channel_id -> latest ATRI message timestamp
    new = 0
    with open(LOG, "a", encoding="utf-8") as f:
        for cid in CHANNELS:
            for m in fetch(cid):
                if m.get("author_id") == BOT_ID:
                    atri_latest[cid] = max(atri_latest.get(cid, 0), ts(m["at"]))
                if m["message_id"] not in seen:
                    seen.add(m["message_id"])
                    f.write(json.dumps({**m, "channel_id": cid},
                                       ensure_ascii=False) + "\n")
                    new += 1
    try:
        q = json.load(open(QUEUE, encoding="utf-8"))
    except Exception:
        q = []
    if not isinstance(q, list):
        print("queue_verify: queue format unexpected, untouched")
        return 0
    dedup = {}
    for it in q:
        mid = str(it.get("message_id", ""))
        if mid not in dedup or float(it.get("queued_at", 0)) > float(dedup[mid].get("queued_at", 0)):
            dedup[mid] = it
    kept, answered = [], 0
    for it in dedup.values():
        cid = str(it.get("channel_id", ""))
        if atri_latest.get(cid, 0) > float(it.get("queued_at", 0)):
            answered += 1  # bot already posted after it -> done
        else:
            kept.append(it)
    if answered or len(dedup) != len(q):
        tmp = QUEUE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(kept, f, ensure_ascii=False)
        os.replace(tmp, QUEUE)
    print(f"queue_verify: history +{new}, queue {len(q)} -> {len(kept)} "
          f"(answered {answered}, dupes {len(q) - len(dedup)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
