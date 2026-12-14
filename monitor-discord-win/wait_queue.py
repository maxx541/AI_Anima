#!/usr/bin/env python3
"""Block-and-report helper for the worker session.

Prints one line each time NEW items appear in reply_queue.json (items
already announced are not repeated), so a persistent Monitor on this
script wakes the worker the moment someone @mentions the bot.

  python monitor-discord-win/wait_queue.py
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
Q = os.path.join(HERE, "state", "reply_queue.json")
announced = set()
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
print("watching", Q, flush=True)
while True:
    try:
        with open(Q, "r", encoding="utf-8") as f:
            q = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        q = []
    ids = {i.get("id") for i in q}
    announced &= ids  # forget items that were answered/removed
    new = [i for i in q if i.get("id") not in announced]
    if new:
        for i in new:
            announced.add(i.get("id"))
        print("QUEUE: %d new item(s): %s" % (len(new), ", ".join(str(i.get("id")) for i in new)), flush=True)
    time.sleep(2)
