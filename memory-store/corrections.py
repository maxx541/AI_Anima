#!/usr/bin/env python3
"""Pending error-correction queue.

Reusable template (copied from the ATRI setup, de-personalized).
When a request fails (tool/bridge down, API error) or the bot discovers
its own earlier message was wrong/incomplete, the worker records a
pending correction here instead of telling the requester to ask again.
A watcher (hook/cron, e.g. every 10 min) polls this file; when the
failing dependency is back (or immediately for plain corrections) an
agent wakes, posts the correction/delivery in the original channel
mentioning the requester, then marks it done. Fix it on the spot when
you can; only queue what you cannot finish now.

Entries expire after 24h. Dedupe by (message_id, kind).
Config (env):
  CORRECTIONS_PATH  queue file (default: pending_corrections.json here)
  OPEN_CHANNELS     comma-separated channel ids allowed to queue
                    (default: unset = any channel)
  BOT_OWNER_SUBJECT owner subject id; owner may queue from any channel
"""
import argparse, json, os, sys, tempfile, time

PATH = os.environ.get("CORRECTIONS_PATH") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "pending_corrections.json")
OPEN_CHANNELS = {c.strip() for c in os.environ.get("OPEN_CHANNELS", "").split(",") if c.strip()}
OWNER_ID = os.environ.get("BOT_OWNER_SUBJECT", "")
EXPIRE_SECS = 24 * 3600

def load():
    try:
        with open(PATH) as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []

def save(items):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(PATH), suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PATH)

def prune(items, now):
    return [i for i in items if now - i.get("created_at", now) < EXPIRE_SECS]

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--kind", required=True,
                   help="e.g. tool_error / redeliver / correction (free-form)")
    a.add_argument("--channel-id", required=True)
    a.add_argument("--message-id", required=True)
    a.add_argument("--author-id", required=True)
    a.add_argument("--author", default="")
    a.add_argument("--request", required=True, help="original request / what to deliver or correct")
    a.add_argument("--query", default="", help="enriched retry query if any")
    sub.add_parser("list")
    d = sub.add_parser("done")
    d.add_argument("--id", required=True)
    args = ap.parse_args()
    now = time.time()
    items = prune(load(), now)
    if args.cmd == "add":
        if OPEN_CHANNELS and args.channel_id not in OPEN_CHANNELS and args.author_id != OWNER_ID:
            print(json.dumps({"error": "channel_not_open"})); return 1
        for i in items:
            if i["message_id"] == args.message_id and i["kind"] == args.kind and i["status"] == "pending":
                print(json.dumps({"id": i["id"], "deduped": True})); return 0
        entry = {
            "id": f"{args.message_id}-{args.kind}",
            "kind": args.kind, "channel_id": args.channel_id,
            "message_id": args.message_id, "author_id": args.author_id,
            "author": args.author, "request": args.request[:500],
            "query": args.query[:200], "created_at": now,
            "status": "pending", "attempts": 0,
        }
        items.append(entry); save(items)
        print(json.dumps({"id": entry["id"], "pending": len([i for i in items if i['status']=='pending'])}))
    elif args.cmd == "list":
        save(items)
        print(json.dumps([i for i in items if i["status"] == "pending"], ensure_ascii=False))
    elif args.cmd == "done":
        hit = False
        for i in items:
            if i["id"] == args.id:
                i["status"] = "done"; i["done_at"] = now; hit = True
        save(items)
        print(json.dumps({"done": hit}))
    return 0

if __name__ == "__main__":
    sys.exit(main())
