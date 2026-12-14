#!/usr/bin/env python3
"""discord_history.py -- flip/search Discord history with a bot token.

Two modes:
  1. Flip one allowlisted channel (recent messages, paging, local filter):
       discord_history.py --channel-id <id> [--limit 50] [--before <id>]
                          [--query <keyword>] [--author-id <id>]
  2. Keyword search across ALL guild channels the bot can access
     (composite from:+keyword, latest first):
       discord_history.py --search --query <keyword> [--from <name_or_id>]
                          [--guild-id <id>] [--channel-id <id>] [--limit 100]

Search output includes total_results (Discord's full match count),
total_results_by_guild, returned (how many were actually fetched),
attachment URLs and jump_url per message. Report total_results when
answering "how many", never the returned page size.

Config (environment):
  DISCORD_BOT_TOKEN        bot token (or DISCORD_TOKEN_FILE / --token-file
                           pointing at a mode-600 file). Never printed.
  HISTORY_ALLOWED_CHANNELS comma-separated channel IDs allowed for mode 1
                           (your open channels + owner DM). Unset = mode 1
                           refuses everything. Mode 2 (guild search) does
                           not use this list; see privacy notes in
                           discord-history.md.

Stdlib only.
"""
import argparse, json, os, sys, urllib.request, urllib.error, urllib.parse


def load_token(token_file=None):
    tok = os.environ.get("DISCORD_BOT_TOKEN")
    if tok:
        return tok.strip()
    path = token_file or os.environ.get("DISCORD_TOKEN_FILE")
    if path:
        try:
            return open(os.path.expanduser(path)).read().strip()
        except OSError:
            return None
    return None


def allowed_channels():
    raw = os.environ.get("HISTORY_ALLOWED_CHANNELS", "")
    return {c.strip() for c in raw.split(",") if c.strip()}


def api(token, path):
    req = urllib.request.Request(
        "https://discord.com/api/v10" + path,
        headers={"Authorization": f"Bot {token}",
                 "User-Agent": "discord-history"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fmt(m, guild=None, channel=None, guild_id=None):
    a = m.get("author") or {}
    atts = [{"filename": x.get("filename"), "url": x.get("url"),
             "content_type": x.get("content_type")}
            for x in (m.get("attachments") or [])]
    cid = m.get("channel_id") or channel
    jump = (f"https://discord.com/channels/{guild_id}/{cid}/{m.get('id')}"
            if guild_id and cid else None)
    return {"message_id": m.get("id"), "author": a.get("username"),
            "author_id": a.get("id"), "at": m.get("timestamp"),
            "guild": guild, "channel_id": cid,
            "text": (m.get("content") or "")[:500],
            "attachments": atts, "jump_url": jump}


def search(token, a):
    limit = max(1, min(a.limit, 100))
    guilds = api(token, "/users/@me/guilds")
    if a.guild_id:
        guilds = [g for g in guilds if str(g["id"]) == a.guild_id]
    out, errors = [], []
    total_results = 0
    total_results_by_guild = {}
    for g in guilds:
        params = {"content": a.query, "limit": "25",
                  "sort_by": "timestamp", "sort_order": "desc"}
        if a.from_ and a.from_.isdigit():
            params["author_id"] = a.from_
        if a.channel_id:
            params["channel_id"] = a.channel_id
        path = (f"/guilds/{g['id']}/messages/search?"
                + urllib.parse.urlencode(params))
        try:
            res = api(token, path)
        except urllib.error.HTTPError as e:
            errors.append({"guild": g.get("name"), "http": e.code})
            continue
        # Discord's total_results is the full match count for this guild;
        # "messages" below is only the latest page (limit=25 per guild).
        guild_total = res.get("total_results")
        if isinstance(guild_total, int):
            total_results += guild_total
            total_results_by_guild[g.get("name")] = guild_total
        for group in res.get("messages", []):
            for m in group:
                if not m.get("hit"):
                    continue
                item = fmt(m, guild=g.get("name"), guild_id=g["id"])
                if a.from_ and not a.from_.isdigit():
                    if a.from_.lower() not in (item["author"] or "").lower():
                        continue
                out.append(item)
    out.sort(key=lambda x: x["at"] or "", reverse=True)
    returned = out[:limit]
    payload = {"total_results": total_results,
               "total_results_by_guild": total_results_by_guild,
               "count": len(returned), "returned": len(returned),
               "results": returned, "errors": errors}
    if a.from_ and not a.from_.isdigit():
        # Username filtering happens locally after the API call, so the
        # API total does not describe this author's matches. Don't let
        # callers report it as the author's total; use --from <user_id>
        # for an exact total.
        payload["total_results"] = None
        payload["total_results_by_guild"] = {}
        payload["total_results_note"] = (
            "unavailable for username-substring --from (filtered locally); "
            "use --from <user_id> for exact total_results")
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--search", action="store_true")
    ap.add_argument("--channel-id", default=None)
    ap.add_argument("--guild-id", default=None)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--before", default=None)
    ap.add_argument("--query", default=None)
    ap.add_argument("--author-id", default=None)
    ap.add_argument("--from", dest="from_", default=None,
                    help="from: filter, username substring or user id")
    ap.add_argument("--token-file", default=None,
                    help="path to a file containing the bot token")
    a = ap.parse_args()
    token = load_token(a.token_file)
    if not token:
        print(json.dumps({"error": "no_token"}, ensure_ascii=False))
        return 1
    if a.search:
        if not a.query and not a.from_:
            print(json.dumps({"error": "need_query_or_from"},
                             ensure_ascii=False))
            return 2
        if not a.query:
            a.query = ""
        return search(token, a)
    if not a.channel_id or a.channel_id not in allowed_channels():
        print(json.dumps({"error": "channel_not_allowed"},
                         ensure_ascii=False))
        return 2
    limit = max(1, min(a.limit, 100))
    url = f"/channels/{a.channel_id}/messages?limit={limit}"
    if a.before:
        url += f"&before={a.before}"
    try:
        msgs = api(token, url)
    except urllib.error.HTTPError as e:
        print(json.dumps({"error": f"http_{e.code}"}, ensure_ascii=False))
        return 1
    out = []
    for m in reversed(msgs):
        item = fmt(m, channel=a.channel_id)
        if a.author_id and str(item["author_id"]) != a.author_id:
            continue
        if a.query and a.query.lower() not in item["text"].lower():
            continue
        out.append(item)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
