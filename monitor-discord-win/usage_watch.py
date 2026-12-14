#!/usr/bin/env python3
"""Claude 娘 token usage watcher (read-only, includes past usage).

Reads Claude Code's own transcript files and adds up the token usage that belongs to her:
  desk  = the desktop worker session (owner side)
  guest = the background `claude -p` runner (everyone-else side)

  python usage_watch.py                 summary: last 5h / today / 7 days / all time
  python usage_watch.py --days 14       per-day history
  python usage_watch.py --hours 24      per-hour history
  python usage_watch.py --watch [sec]   reprint the summary every N seconds (default 60)
  python usage_watch.py --session <id>  desktop worker session id (default: auto)

Each API response is counted once (transcripts repeat it per content block).
fresh = input + output + cache-creation tokens (what costs capacity); cache reads are
listed separately. This is NOT your plan percentage: plan limits are account-wide.
"""
import glob, json, os, sys, time
from datetime import datetime, timedelta, timezone

PROJECTS = os.path.join(os.path.expanduser("~"), ".claude", "projects")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DEFAULT_SESSION = "838f9735-2497-479b-9339-8078941b3770"


def proj_dir(path):
    return os.path.join(PROJECTS, "".join(c if c.isalnum() else "-" for c in os.path.abspath(path)))


def read_usage(path, seen):
    try:
        f = open(path, encoding="utf8", errors="replace")
    except OSError:
        return
    with f:
        for line in f:
            if '"usage"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = d.get("message")
            if not isinstance(m, dict) or not isinstance(m.get("usage"), dict):
                continue
            mid = m.get("id") or d.get("requestId") or d.get("uuid")
            if mid in seen:
                continue
            seen.add(mid)
            try:
                ts = datetime.fromisoformat(d.get("timestamp", "").replace("Z", "+00:00"))
            except ValueError:
                continue
            u = m["usage"]
            fresh = u.get("input_tokens", 0) + u.get("output_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            yield ts, fresh, u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0)


def collect(sid):
    rows, seen = {"desk": [], "guest": []}, set()
    rows["desk"] += list(read_usage(os.path.join(proj_dir(REPO), sid + ".jsonl"), seen))
    for p in glob.glob(os.path.join(proj_dir(os.path.join(REPO, "guest-worker")), "*.jsonl")):
        rows["guest"] += list(read_usage(p, seen))
    return rows


def fmt(n):
    return "{:,}".format(n)


def line(label, src, sel):
    return "%-9s %-7s %11s %10s %13s %7d" % (label, src, fmt(sum(r[1] for r in sel)),
            fmt(sum(r[3] for r in sel)), fmt(sum(r[2] for r in sel)), len(sel))


def summarize(rows):
    now = datetime.now(timezone.utc)
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    spans = [("last 5h", now - timedelta(hours=5)), ("today", midnight),
             ("7 days", now - timedelta(days=7)), ("all time", datetime.min.replace(tzinfo=timezone.utc))]
    print("Claude 娘 token usage   (%s)" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("%-9s %-7s %11s %10s %13s %7s" % ("window", "source", "fresh", "output", "cache-read", "calls"))
    for label, since in spans:
        both = []
        for src in ("desk", "guest"):
            sel = [r for r in rows[src] if r[0] >= since]
            both += sel
            print(line(label, src, sel))
        print(line("", "TOTAL", both))
    print("(Plan % is account-wide; this is only her share of tokens.)")


def bucketed(rows, key, since, head):
    b = {}
    for src in ("desk", "guest"):
        for r in rows[src]:
            if r[0] < since:
                continue
            e = b.setdefault(r[0].astimezone().strftime(key), {"desk": 0, "guest": 0, "n": 0})
            e[src] += r[1]
            e["n"] += 1
    print("%-12s %11s %11s %7s" % (head, "desk", "guest", "calls"))
    for k in sorted(b):
        print("%-12s %11s %11s %7d" % (k, fmt(b[k]["desk"]), fmt(b[k]["guest"]), b[k]["n"]))


def main():
    a = sys.argv[1:]
    arg = lambda k: a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else None
    sid = arg("--session") or DEFAULT_SESSION
    now = datetime.now(timezone.utc)
    if "--days" in a:
        bucketed(collect(sid), "%Y-%m-%d", now - timedelta(days=int(arg("--days") or 14)), "day")
    elif "--hours" in a:
        bucketed(collect(sid), "%m-%d %H:00", now - timedelta(hours=int(arg("--hours") or 24)), "hour")
    elif "--watch" in a:
        sec = int(arg("--watch") or 60) if (arg("--watch") or "60").isdigit() else 60
        try:
            while True:
                os.system("cls" if os.name == "nt" else "clear")
                summarize(collect(sid))
                time.sleep(sec)
        except KeyboardInterrupt:
            pass
    else:
        summarize(collect(sid))


if __name__ == "__main__":
    main()
