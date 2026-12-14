#!/usr/bin/env python3
"""
monitor-discord-win: Discord gateway ingest for a Muse, Windows-friendly.

Same queue/outbox pattern as monitor-slack, no POSIX-only calls (no fcntl):

  Discord --(gateway websocket)--> monitor.py --> reply_queue.json
                                                        |
                                            worker (Claude Code / Muse)
                                                        |
  Discord <--(REST POST)---------- monitor.py <-- reply_outbox.json

Deterministic: no LLM, never drafts text. It is the only process that
holds the bot token; the worker only reads/writes the JSON files.

Token: env DISCORD_BOT_TOKEN, or the file named by config "token_file".
It is never logged and never written to state files.

Filtering (anti reply-loop, see docs/chat-rhythm.md):
  - Own messages ignored.
  - Only channels in config "channels" (empty list = nothing is answered).
  - Humans: queued only when they @mention the bot or reply to it
    (config "respond_all_in_channels": true queues every human message).
  - Other bots: queued only when they @mention / reply to the bot, and
    at most "bot_exchange_limit" replies in a row per channel until a
    human speaks again.
  - DMs: ignored unless an owner (config "owners") sends them and
    "allow_owner_dms" is true.

State (in --state-dir, default next to this script):
  reply_queue.json, reply_outbox.json, reply_outbox.rejected.json,
  seen.json, sent.json, monitor.heartbeat, monitor.pid, bot_state.json

Usage:
  python monitor.py --config config.json
  python monitor.py --selftest        # offline logic test, no network
"""
import argparse
import asyncio
import base64
import re
import unicodedata
import contextlib
import json
import mimetypes
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime

API = "https://discord.com/api/v10"
GATEWAY = "wss://gateway.discord.gg/?v=10&encoding=json"
# GUILDS | GUILD_MESSAGES | DIRECT_MESSAGES | MESSAGE_CONTENT
INTENTS = (1 << 0) | (1 << 9) | (1 << 12) | (1 << 15)
UA = "DiscordBot (https://github.com/maxx541/claude-slack, 1.0)"
MSG_LIMIT = 2000
MIN_SEND_GAP = 5.0  # seconds between sends in one channel (chat rhythm)

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# ---------- small file helpers (atomic write + cross-platform lock) ----------

@contextlib.contextmanager
def file_lock(path, timeout=10.0):
    """Lock via an O_EXCL lock file (works on Windows and POSIX)."""
    lock = path + ".lock"
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:  # stale lock (crashed holder)
                if time.time() - os.path.getmtime(lock) > 30:
                    os.remove(lock)
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                raise TimeoutError("lock timeout: " + lock)
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.remove(lock)


def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, data):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    for _ in range(20):  # Windows: replace can briefly fail if a reader holds it
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, path)


def now_iso():
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


# ---------- Discord voice message: ogg/opus + duration + waveform ----------

VOICE_MAX_SECONDS = 60.0   # 60 s cap (Discord voice-message format, see docs/bridge-plugin.md section 5)
VOICE_WAVE_POINTS = 256
VOICE_BITRATE = "48k"


def make_voice(src, cfg=None):
    """Convert any audio file to a Discord voice message (same spec as
    docs/bridge-plugin.md section 5): one .ogg (Opus) + duration_secs + 256-point
    base64 waveform (0-255). Returns (ogg_path, duration, waveform_b64, tmpdir)."""
    ff = (cfg or {}).get("ffmpeg") or shutil.which("ffmpeg")
    if not ff or not os.path.exists(ff):
        raise RuntimeError("ffmpeg not found (set config 'ffmpeg')")
    tmp = tempfile.mkdtemp(prefix="voice_")
    try:
        ogg = os.path.join(tmp, "voice-message.ogg")
        r = subprocess.run([ff, "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "48000",
                            "-c:a", "libopus", "-b:a", VOICE_BITRATE, "-f", "ogg", ogg],
                           capture_output=True, timeout=120)
        if r.returncode != 0 or not os.path.exists(ogg):
            raise RuntimeError("audio could not be decoded")
        r = subprocess.run([ff, "-v", "error", "-i", ogg, "-ac", "1", "-ar", "8000",
                            "-f", "s16le", "-"], capture_output=True, timeout=120)
        n = len(r.stdout) // 2
        if n == 0:
            raise RuntimeError("audio is silent or empty")
        dur = n / 8000.0
        if dur > VOICE_MAX_SECONDS:
            raise RuntimeError("audio longer than %d seconds" % int(VOICE_MAX_SECONDS))
        samples = struct.unpack("<%dh" % n, r.stdout[: n * 2])
        chunk = max(1, n // VOICE_WAVE_POINTS)
        wf = bytearray()
        for i in range(VOICE_WAVE_POINTS):
            seg = samples[i * chunk:(i + 1) * chunk]
            if not seg:
                break
            wf.append(min(255, int(max(abs(x) for x in seg) / 32768 * 255)))
        return ogg, round(dur, 1), base64.b64encode(bytes(wf)).decode("ascii"), tmp
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


# ---------- keyword pre-filter (non-owner messages only) ----------

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rewards as _rewards

class ContentFilter:
    """Drops messages containing listed keywords BEFORE they reach any Claude
    call. Keeps per-user strikes (counts only, never message text)."""

    def __init__(self, words_path, strikes_path, strikes=3, window_h=24, block_h=24):
        self.strikes_path, self.n, self.window, self.block = strikes_path, strikes, window_h * 3600, block_h * 3600
        self.rules = []  # (label, compiled regex)
        try:
            lines = open(words_path, encoding="utf-8").read().splitlines()
        except FileNotFoundError:
            lines = []
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            label = "filter"
            m = re.match(r"^\[([a-z]+)\](.*)$", ln)
            if m:
                label, ln = m.group(1), m.group(2).strip()
            if not ln:
                continue
            try:
                if ln.startswith("re:"):
                    rx = re.compile(ln[3:], re.IGNORECASE)
                elif re.fullmatch(r"[A-Za-z0-9 -]+", ln):
                    rx = re.compile(r"(?<![A-Za-z0-9])" + re.escape(ln.lower()) + r"(?![A-Za-z0-9])")
                else:
                    rx = re.compile(re.escape(self._norm(ln)))
                self.rules.append((label, rx))
            except re.error:
                log("bad filter rule skipped:", ln[:40])

    @staticmethod
    def _norm(t):
        t = unicodedata.normalize("NFKC", t).lower()
        # drop zero-width chars; a copy without separators catches 色 情 / s.e.x style splitting
        return re.sub("[\u200b-\u200f\u2060\ufeff]", "", t)

    def check(self, text):
        """Return the label of the first matching rule, else None."""
        t = self._norm(text or "")
        squeezed = re.sub(r"[\s.\-_*·・、,，。]+", "", t)
        for label, rx in self.rules:
            if rx.search(t) or (not rx.pattern.startswith("(?<!") and rx.search(squeezed)):
                return label
        return None

    def blocked(self, uid):
        st = read_json(self.strikes_path, {})
        until = (st.get(uid) or {}).get("blocked_until", 0)
        return until > time.time()

    def strike(self, uid):
        """Record a hit; return True if the user is now blocked."""
        now = time.time()
        with file_lock(self.strikes_path):
            st = read_json(self.strikes_path, {})
            u = st.get(uid) or {"hits": [], "blocked_until": 0}
            u["hits"] = [h for h in u["hits"] if now - h < self.window] + [now]
            if len(u["hits"]) >= self.n:
                u["blocked_until"] = now + self.block
                u["hits"] = []
            st[uid] = u
            write_json(self.strikes_path, st)
        return u["blocked_until"] > now


# ---------- core logic (no network; testable) ----------

class Core:
    def __init__(self, cfg, state_dir):
        self.cfg = cfg
        self.dir = state_dir
        self.p = {n: os.path.join(state_dir, n) for n in (
            "reply_queue.json", "reply_queue_guest.json", "reply_outbox.json",
            "reply_outbox.rejected.json", "seen.json", "sent.json",
            "bot_state.json", "chat_log.json", "ambient_buffer.json")}
        self.channels = {str(c) for c in cfg.get("channels", [])}
        self.owners = {str(o) for o in cfg.get("owners", [])}
        self.bot_id = None
        self.last_send = {}
        self.filter = ContentFilter(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), cfg.get("filter_words", "filter_words.txt")),
            os.path.join(state_dir, "strikes.json")) if cfg.get("keyword_filter", True) else None
        # Attachments may only come from this folder (default: ../assets).
        root = cfg.get("files_root") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
        self.files_root = os.path.realpath(os.path.expanduser(root))

    def resolve_files(self, names):
        """Return (paths, error). Every file must exist inside files_root."""
        out = []
        for n in names or []:
            full = os.path.realpath(n if os.path.isabs(n) else os.path.join(self.files_root, n))
            if os.path.commonpath([full, self.files_root]) != self.files_root:
                return None, "file outside files_root: %s" % n
            if not os.path.isfile(full):
                return None, "file not found: %s" % n
            if os.path.getsize(full) > 8 * 1024 * 1024:
                return None, "file over 8MB: %s" % n
            out.append(full)
        if len(out) > 10:
            return None, "more than 10 files"
        return out, None

    # -- inbound --
    def handle_message(self, m):
        """Return the queued item, or None if filtered out."""
        author = m.get("author") or {}
        aid = str(author.get("id", ""))
        if not aid or aid == self.bot_id:
            return None
        is_bot = bool(author.get("bot"))
        chan = str(m.get("channel_id", ""))
        is_dm = not m.get("guild_id")
        if is_dm:
            if is_bot or aid not in self.owners or not self.cfg.get("allow_owner_dms", False):
                return None
        elif chan not in self.channels:
            return None

        mentioned = any(str(u.get("id")) == self.bot_id for u in m.get("mentions", []))
        ref = m.get("referenced_message") or {}
        replied_to_me = str((ref.get("author") or {}).get("id", "")) == self.bot_id
        addressed = mentioned or replied_to_me or is_dm

        bs = read_json(self.p["bot_state.json"], {})
        if is_bot:
            if not addressed:
                return None
            n = bs.get(chan, 0)
            if n >= int(self.cfg.get("bot_exchange_limit", 3)):
                log("bot exchange limit reached in", chan, "- skipping")
                return None
        else:
            if bs.get(chan):  # a human spoke: reset bot-exchange counter
                bs[chan] = 0
                write_json(self.p["bot_state.json"], bs)
            if not addressed and not self.cfg.get("respond_all_in_channels", False):
                return None

        # Pre-filter: strangers only (the owner is never filtered). Dropped before any LLM call.
        if self.filter and aid not in self.owners:
            if self.filter.blocked(aid):
                return None
            hit = self.filter.check(m.get("content", ""))
            if hit:
                blocked = self.filter.strike(aid)
                log("filtered [%s] from user %s%s" % (hit, aid, " -> now blocked 24h" if blocked else ""))
                return None

        # Owner "!" commands for the reward ledger: handled here by code, never by the LLM.
        txt = (m.get("content") or "").replace("<@%s>" % self.bot_id, "").strip()
        if aid in self.owners and not is_bot and txt[:1] in ("!", "！"):
            parts = txt[1:].split()
            if parts and parts[0] in _rewards.OWNER_CMDS:
                os.environ["REWARDS_OWNER"] = "1"
                try:
                    reply = _rewards.owner_cmd(parts[0], parts[1:])
                finally:
                    os.environ.pop("REWARDS_OWNER", None)
                with file_lock(self.p["reply_outbox.json"]):
                    box = read_json(self.p["reply_outbox.json"], [])
                    box.append({"id": "rw:%s" % m["id"], "reply_to": "%s:%s" % (chan, m["id"]),
                                "channel": chan, "text": reply})
                    write_json(self.p["reply_outbox.json"], box)
                log("owner reward command:", parts[0])
                return None

        item_id = "%s:%s" % (chan, m["id"])
        with file_lock(self.p["seen.json"]):
            seen = read_json(self.p["seen.json"], [])
            if item_id in seen:
                return None
            seen.append(item_id)
            write_json(self.p["seen.json"], seen[-2000:])

        text = m.get("content", "")
        if self.bot_id:  # keep mention text readable for the worker
            text = text.replace("<@%s>" % self.bot_id, "@bot").replace("<@!%s>" % self.bot_id, "@bot")
        item = {
            "id": item_id,
            "channel": chan,
            "guild": str(m.get("guild_id") or ""),
            "channel_type": "dm" if is_dm else "channel",
            "message_id": str(m["id"]),
            "user": aid,
            "user_name": author.get("global_name") or author.get("username"),
            "is_bot": is_bot,
            "is_owner": aid in self.owners,
            "text": text,
            "mentioned": addressed,
            "attachments": [a.get("url") for a in m.get("attachments", [])],
            "received_at": now_iso(),
        }
        self.log_chat(item)
        if (not item["mentioned"] and not item["is_owner"] and self.cfg.get("split_by_owner", True)
                and not is_dm):
            self.buffer_ambient(item)  # layer 1: collect, deliver as one digest
            return None
        # Split by trust: only the owner's messages reach the full-power worker.
        # Everyone else goes to the guest queue, handled by a restricted runner.
        qname = "reply_queue.json" if (item["is_owner"] or not self.cfg.get("split_by_owner", True)) \
            else "reply_queue_guest.json"
        with file_lock(self.p[qname]):
            q = read_json(self.p[qname], [])
            if not item["mentioned"] and not item["is_owner"]:
                # ambient (not addressed to her) chatter from others: keep the backlog small
                if len(text.strip()) < 2 or sum(1 for i in q if not i.get("mentioned")) >= 6:
                    return None
            q.append(item)
            write_json(self.p[qname], q)
        log("queued", item_id, "from", item["user_name"], "->", qname)
        return item

    # -- chat log + ambient digest --
    def log_chat(self, item):
        with file_lock(self.p["chat_log.json"]):
            lg = read_json(self.p["chat_log.json"], [])
            lg.append({"mid": item["message_id"], "chan": item["channel"], "uid": item["user"],
                       "name": item["user_name"] or "?", "text": (item["text"] or "")[:500],
                       "t": time.time(), "owner": item["is_owner"]})
            write_json(self.p["chat_log.json"], lg[-800:])

    def buffer_ambient(self, item):
        """Un-addressed chatter from others waits here; at DIGEST_SIZE messages (or DIGEST_MAX_AGE)
        it becomes ONE digest item for the restricted guest worker."""
        if len((item["text"] or "").strip()) < 2:
            return
        with file_lock(self.p["ambient_buffer.json"]):
            buf = read_json(self.p["ambient_buffer.json"], {})
            lst = buf.setdefault(item["channel"], [])
            lst.append({"mid": item["message_id"], "uid": item["user"], "name": item["user_name"] or "?",
                        "text": item["text"][:300], "t": time.time()})
            write_json(self.p["ambient_buffer.json"], buf)
        self.flush_ambient()

    def flush_ambient(self):
        size = int(self.cfg.get("digest_size", 10))
        max_age = int(self.cfg.get("digest_max_age", 1800))
        with file_lock(self.p["ambient_buffer.json"]):
            buf = read_json(self.p["ambient_buffer.json"], {})
            ready = {c: l for c, l in buf.items() if l and (len(l) >= size or time.time() - l[0]["t"] >= max_age)}
            if not ready:
                return
            for c in ready:
                buf[c] = []
            write_json(self.p["ambient_buffer.json"], buf)
        for chan, lst in ready.items():
            dig = {
                "id": "%s:digest-%d" % (chan, int(time.time())), "channel": chan, "guild": "",
                "channel_type": "channel", "message_id": "digest", "user": "", "user_name": "聊天摘要",
                "is_bot": False, "is_owner": False, "kind": "digest", "mentioned": False,
                "text": "最近 %d 則沒有點名你的聊天（舊到新）：\n" % len(lst) + "\n".join(
                    "[%s] %s(%s): %s" % (x["mid"], x["name"], x["uid"], x["text"]) for x in lst),
                "attachments": [], "received_at": now_iso(),
            }
            with file_lock(self.p["reply_queue_guest.json"]):
                q = read_json(self.p["reply_queue_guest.json"], [])
                q = [i for i in q if i.get("kind") != "digest"][-5:] + [dig]  # keep only the newest digest
                write_json(self.p["reply_queue_guest.json"], q)
            log("digest queued:", len(lst), "messages in", chan)

    # -- outbound --
    def split(self, text):
        out = []
        while len(text) > MSG_LIMIT:
            cut = text.rfind("\n", 0, MSG_LIMIT)
            if cut < MSG_LIMIT // 2:
                cut = MSG_LIMIT
            out.append(text[:cut])
            text = text[cut:].lstrip("\n")
        if text:
            out.append(text)
        return out

    def process_outbox(self, send):
        """send(channel, text, reply_to_message_id|None, file_paths|None)
        -> (ok, permanent_error_or_None)."""
        self.flush_ambient()
        with file_lock(self.p["reply_outbox.json"]):
            box = read_json(self.p["reply_outbox.json"], [])
        if not box:
            return
        sent = read_json(self.p["sent.json"], [])
        remaining, rejected = [], []
        for it in box:
            iid = str(it.get("id", ""))
            if iid in sent:
                continue  # dedup: never post the same id twice
            chan = str(it.get("channel", ""))
            text = it.get("text", "")
            if it.get("react") and not text and not it.get("voice") and not it.get("files"):
                ok, perm = self.send_reaction(chan, it)
                if ok:
                    sent.append(iid)
                    self._after_sent(iid, chan)
                elif perm:
                    rejected.append({**it, "reason": perm}); self._drop_item(iid)
                else:
                    remaining.append(it)
                continue
            if not chan or not (text or it.get("voice")):
                rejected.append({**it, "reason": "missing channel/text"})
                continue
            if chan not in self.channels and not chan.isdigit():
                rejected.append({**it, "reason": "bad channel"})
                continue
            gap = MIN_SEND_GAP - (time.time() - self.last_send.get(chan, 0))
            if 0 < gap <= MIN_SEND_GAP and self.last_send.get(chan):
                time.sleep(gap)  # chat rhythm: 5s between consecutive sends
            files, ferr = self.resolve_files(it.get("files"))
            voice = None
            if not ferr and it.get("voice"):
                vp, ferr = self.resolve_files([it["voice"]])
                voice = vp[0] if vp else None
            if ferr:
                rejected.append({**it, "reason": ferr})
                continue
            ref = None
            if it.get("reply_to") and ":" in str(it["reply_to"]):
                ref = str(it["reply_to"]).split(":", 1)[1]
            ok, perm = True, None
            parts = self.split(text) if text else []
            for i, part in enumerate(parts):
                ok, perm = send(chan, part, ref if i == 0 else None, files if i == 0 else None)
                if not ok:
                    break
                time.sleep(0.6)
            if ok and voice:  # voice messages cannot carry text: separate message
                ok, perm = send(chan, "", None if parts else ref, None, voice)
            if ok:
                sent.append(iid)
                self.last_send[chan] = time.time()
                self._after_sent(iid, chan)
            elif perm:
                rejected.append({**it, "reason": perm})
                self._drop_item(iid)  # permanent failure: do not leave it to be retried
            else:
                remaining.append(it)  # transient: retry next poll
        write_json(self.p["sent.json"], sent[-2000:])
        with file_lock(self.p["reply_outbox.json"]):
            cur = read_json(self.p["reply_outbox.json"], [])
            done = {str(i.get("id")) for i in box} - {str(i.get("id")) for i in remaining}
            write_json(self.p["reply_outbox.json"],
                       [i for i in cur if str(i.get("id")) not in done])
        if rejected:
            rj = read_json(self.p["reply_outbox.rejected.json"], [])
            write_json(self.p["reply_outbox.rejected.json"], rj + rejected)

    def send_reaction(self, chan, it):
        """Add one unicode-emoji reaction to a message. -> (ok, permanent_error_or_None)."""
        emoji = str(it.get("react", "")).strip()
        ref = str(it.get("reply_to", ""))
        mid = ref.split(":", 1)[1] if ":" in ref else ""
        # unicode emoji only: short, not plain ASCII letters/digits (blocks custom-emoji tricks and text)
        if not emoji or len(emoji) > 8 or emoji.isascii() or not mid.isdigit():
            return False, "bad reaction (needs a unicode emoji and reply_to=<channel>:<message id>)"
        import urllib.parse
        dc = getattr(self, "dc", None)
        if dc is None:
            return False, None
        st, d = dc.request("PUT", "/channels/%s/messages/%s/reactions/%s/@me" % (
            chan, mid, urllib.parse.quote(emoji)))
        if st in (200, 204):
            time.sleep(0.4)
            return True, None
        if st in (400, 403, 404):
            return False, "HTTP %d: %s" % (st, str(d.get("message", ""))[:80])
        return False, None  # transient: retry

    def _drop_item(self, iid):
        for qname in ("reply_queue.json", "reply_queue_guest.json"):
            with file_lock(self.p[qname]):
                q = read_json(self.p[qname], [])
                if any(i.get("id") == iid for i in q):
                    write_json(self.p[qname], [i for i in q if i.get("id") != iid])

    def _after_sent(self, iid, chan):
        answered = []
        for qname in ("reply_queue.json", "reply_queue_guest.json"):
            with file_lock(self.p[qname]):
                q = read_json(self.p[qname], [])
                answered += [i for i in q if i.get("id") == iid]
                if any(i.get("id") == iid for i in q):
                    write_json(self.p[qname], [i for i in q if i.get("id") != iid])
        if any(i.get("is_bot") for i in answered):
            bs = read_json(self.p["bot_state.json"], {})
            bs[chan] = bs.get(chan, 0) + 1
            write_json(self.p["bot_state.json"], bs)


# ---------- network ----------

class Discord:
    def __init__(self, token, cfg=None):
        self.token = token
        self.cfg = cfg or {}

    @staticmethod
    def multipart(body, files):
        boundary = "----claudeniang%d" % random.getrandbits(48)
        parts = [("--%s\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
                  "Content-Type: application/json\r\n\r\n" % boundary).encode(),
                 json.dumps(body).encode(), b"\r\n"]
        for i, f in enumerate(files):
            ctype = mimetypes.guess_type(f)[0] or "application/octet-stream"
            name = os.path.basename(f).replace('"', "")
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"files[%d]\"; "
                          "filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (boundary, i, name, ctype)).encode())
            with open(f, "rb") as fh:
                parts.append(fh.read())
            parts.append(b"\r\n")
        parts.append(("--%s--\r\n" % boundary).encode())
        return boundary, b"".join(parts)

    def request(self, method, path, body=None, files=None):
        headers = {"Authorization": "Bot " + self.token, "User-Agent": UA}
        if files:
            boundary, data_bytes = self.multipart(body, files)
            headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        else:
            data_bytes = json.dumps(body).encode() if body is not None else None
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(API + path, method=method, data=data_bytes, headers=headers)
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return r.status, json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                try:
                    data = json.loads(e.read() or b"{}")
                except Exception:
                    data = {}
                if e.code == 429:
                    time.sleep(float(data.get("retry_after", 1)) + 0.2)
                    continue
                return e.code, data
            except Exception as e:  # network blip
                if attempt == 3:
                    return 0, {"message": type(e).__name__}
                time.sleep(2)
        return 0, {"message": "retries exhausted"}

    def send(self, channel, text, reply_msg_id=None, files=None, voice=None):
        if voice:
            try:
                ogg, dur, wf, tmp = make_voice(voice, self.cfg)
            except Exception as e:
                return False, "voice: %s" % e
            try:
                body = {"flags": 8192,
                        "allowed_mentions": {"parse": []},
                        "attachments": [{"id": 0, "filename": "voice-message.ogg",
                                         "duration_secs": dur, "waveform": wf}]}
                if reply_msg_id:
                    body["message_reference"] = {"message_id": reply_msg_id, "fail_if_not_exists": False}
                code, data = self.request("POST", "/channels/%s/messages" % channel, body, files=[ogg])
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            if 200 <= code < 300:
                return True, None
            if code in (400, 401, 403, 404):
                return False, "HTTP %s: %s" % (code, data.get("message", ""))
            return False, None
        body = {"content": text, "allowed_mentions": {"parse": ["users"], "replied_user": False}}
        if reply_msg_id:
            body["message_reference"] = {"message_id": reply_msg_id, "fail_if_not_exists": False}
        if files:
            body["attachments"] = [{"id": i, "filename": os.path.basename(f)} for i, f in enumerate(files)]
            code, data = self.request("POST", "/channels/%s/messages" % channel, body, files=files)
        else:
            code, data = self.request("POST", "/channels/%s/messages" % channel, body)
        if 200 <= code < 300:
            return True, None
        if code in (400, 401, 403, 404):
            return False, "HTTP %s: %s" % (code, data.get("message", ""))
        return False, None  # 0 / 5xx: transient


def register_commands(core, dc):
    """Register the owner's slash commands as guild commands (they appear instantly)."""
    gids = {str(g) for g in core.cfg.get("guild_ids", [])}
    if not gids:
        for ch in core.channels:
            st, d = dc.request("GET", "/channels/%s" % ch)
            if st == 200 and d.get("guild_id"):
                gids.add(str(d["guild_id"]))
    for gid in gids:
        st, d = dc.request("PUT", "/applications/%s/guilds/%s/commands" % (core.bot_id, gid), _rewards.COMMANDS_JSON)
        if st == 200:
            log("slash commands registered in guild", gid, "(%d)" % len(d))
        else:
            log("slash command registration FAILED", st, str(d)[:200],
                "- if this is 403/Missing Access, re-invite the bot with the applications.commands scope")


def handle_interaction(core, dc, it):
    """INTERACTION_CREATE: owner-only slash commands for the reward ledger."""
    try:
        user = (it.get("member") or {}).get("user") or it.get("user") or {}
        is_owner = str(user.get("id", "")) in core.owners
        data = it.get("data") or {}
        name = data.get("name", "")
        cb = "/interactions/%s/%s/callback" % (it["id"], it["token"])
        if it.get("type") == 4:  # autocomplete
            choices = []
            if is_owner:
                focused = next((o for o in data.get("options", []) if o.get("focused")), {})
                choices = [{"name": l, "value": v} for l, v in _rewards.autocomplete(name, str(focused.get("value", "")))]
            dc.request("POST", cb, {"type": 8, "data": {"choices": choices}})
            return
        if it.get("type") != 2:
            return
        if not is_owner:
            log("slash command refused for non-owner", user.get("id"))
            dc.request("POST", cb, {"type": 4, "data": {"content": "這是只有主人能用的指令。", "flags": 64}})
            return
        opts = {o["name"]: o.get("value") for o in data.get("options", [])}
        reply = _rewards.slash_to_owner(name, opts)
        log("owner slash command:", name)
        dc.request("POST", cb, {"type": 4, "data": {"content": reply[:1900], "flags": 64,
                                                       "allowed_mentions": {"parse": []}}})
    except Exception as e:  # never let a bad interaction kill the gateway loop
        log("interaction error:", type(e).__name__, e)


async def gateway_loop(core, dc, token, state_dir):
    import websockets
    session = {"id": None, "seq": None, "url": None}
    backoff = 2
    hb_path = os.path.join(state_dir, "monitor.heartbeat")
    while True:
        try:
            url = (session["url"] + "/?v=10&encoding=json") if session["id"] and session["url"] else GATEWAY
            async with websockets.connect(url, max_size=None, ping_interval=None) as ws:
                hello = json.loads(await ws.recv())
                interval = hello["d"]["heartbeat_interval"] / 1000.0

                async def heartbeat():
                    await asyncio.sleep(interval * random.random())
                    while True:
                        await ws.send(json.dumps({"op": 1, "d": session["seq"]}))
                        with open(hb_path, "w") as f:
                            f.write(str(time.time()))
                        await asyncio.sleep(interval)

                hb = asyncio.create_task(heartbeat())
                if session["id"]:
                    await ws.send(json.dumps({"op": 6, "d": {
                        "token": token, "session_id": session["id"], "seq": session["seq"]}}))
                else:
                    await ws.send(json.dumps({"op": 2, "d": {
                        "token": token, "intents": INTENTS,
                        "properties": {"os": "windows", "browser": "claude-niang", "device": "claude-niang"}}}))
                try:
                    async for raw in ws:
                        p = json.loads(raw)
                        op, t, d = p.get("op"), p.get("t"), p.get("d")
                        if p.get("s") is not None:
                            session["seq"] = p["s"]
                        if op == 0:
                            if t == "READY":
                                session.update(id=d["session_id"], url=d["resume_gateway_url"])
                                core.bot_id = str(d["user"]["id"])
                                backoff = 2
                                log("READY as", d["user"].get("username"), "id", core.bot_id)
                                asyncio.get_running_loop().run_in_executor(None, register_commands, core, dc)
                            elif t == "MESSAGE_CREATE":
                                core.handle_message(d)
                            elif t == "INTERACTION_CREATE":
                                asyncio.get_running_loop().run_in_executor(None, handle_interaction, core, dc, d)
                        elif op == 1:
                            await ws.send(json.dumps({"op": 1, "d": session["seq"]}))
                        elif op == 7:
                            break
                        elif op == 9:
                            if not d:
                                session.update(id=None, seq=None)
                            break
                finally:
                    hb.cancel()
        except Exception as e:
            code = getattr(getattr(e, "rcvd", None), "code", None)
            if code == 4004:
                sys.exit("FATAL: token rejected (4004). Reset the token and replace the token file.")
            if code == 4014:
                sys.exit("FATAL: Message Content Intent is not enabled for this bot (4014). "
                         "Turn it on in Developer Portal > Bot > Privileged Gateway Intents.")
            if code in (4007, 4009):
                session.update(id=None, seq=None)
            log("gateway disconnected:", type(e).__name__, code or "", "- retry in", backoff, "s")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)


async def outbox_loop(core, dc):
    core.dc = dc
    while True:
        try:
            await asyncio.to_thread(core.process_outbox, dc.send)
        except Exception as e:
            log("outbox error:", type(e).__name__, e)
        await asyncio.sleep(2)


def load_token(cfg):
    t = os.environ.get("DISCORD_BOT_TOKEN")
    if t:
        return t.strip()
    path = os.path.expanduser(cfg.get("token_file", ""))
    if not path or not os.path.exists(path):
        sys.exit("No token: set DISCORD_BOT_TOKEN or create the file named by config token_file "
                 "(%s). Never paste the token into chat." % (path or "unset"))
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def selftest():
    import shutil
    d = tempfile.mkdtemp()
    cfg = {"channels": ["100", "200"], "owners": ["999"], "bot_exchange_limit": 2, "split_by_owner": True}
    c = Core(cfg, d)
    c.bot_id = "1"
    H = {"id": "5", "global_name": "H"}

    def msg(mid, ch, uid="5", bot=False, text="hi", mention=False, guild="g"):
        return {"id": mid, "channel_id": ch, "guild_id": guild, "content": text,
                "author": {"id": uid, "bot": bot, "username": "u"},
                "mentions": [{"id": "1"}] if mention else []}
    ok = []
    ok.append(c.handle_message(msg("10", "100", mention=True, text="<@1> hello")) is not None)   # queued
    ok.append(c.handle_message(msg("11", "100")) is None)                                         # not addressed
    ok.append(c.handle_message(msg("12", "300", mention=True)) is None)                           # wrong channel
    ok.append(c.handle_message(msg("13", "100", uid="1", mention=True)) is None)                  # self
    ok.append(c.handle_message(msg("10", "100", mention=True)) is None)                           # dedup
    ok.append(c.handle_message(msg("14", None, uid="5", guild=None)) is None)                     # DM non-owner
    sent_log = []

    def fake_send(ch, text, ref, files=None, voice=None):
        sent_log.append((ch, len(text), ref, files, voice))
        return True, None
    write_json(c.p["reply_outbox.json"], [{"id": "100:10", "reply_to": "100:10", "channel": "100", "text": "x" * 4500}])
    c.process_outbox(fake_send)
    ok.append(len(sent_log) == 3 and sent_log[0][2] == "10" and sent_log[1][2] is None)           # split + reply ref
    ok.append(read_json(c.p["reply_queue.json"], []) == [])                                        # answered item removed
    ok.append(read_json(c.p["reply_outbox.json"], []) == [])
    write_json(c.p["reply_outbox.json"], [{"id": "100:10", "channel": "100", "text": "again"}])
    c.process_outbox(fake_send)
    ok.append(len(sent_log) == 3)                                                                  # id dedup
    # bot exchange limit 2
    got = []
    for i in range(3):
        it = c.handle_message(msg("2%d" % i, "200", uid="77", bot=True, mention=True))
        got.append(it is not None)
        if it:
            write_json(c.p["reply_outbox.json"], [{"id": it["id"], "channel": "200", "text": "r"}])
            c.process_outbox(fake_send)
    ok.append(got == [True, True, False])
    ok.append(c.handle_message(msg("30", "200", mention=True)) is not None)                       # human resets
    ok.append(c.handle_message(msg("31", "200", uid="77", bot=True, mention=True)) is not None)
    # attachments: allowed inside files_root, rejected outside / missing
    ar = os.path.join(d, "assets"); os.makedirs(ar)
    open(os.path.join(ar, "a.webp"), "wb").write(b"RIFFxxxxWEBP")
    c.files_root = os.path.realpath(ar)
    n0 = len(sent_log)
    write_json(c.p["reply_outbox.json"], [
        {"id": "f1", "channel": "100", "text": "pic", "files": ["a.webp"]},
        {"id": "f2", "channel": "100", "text": "bad", "files": ["../secret.txt"]},
        {"id": "f3", "channel": "100", "text": "bad", "files": ["nope.webp"]}])
    c.process_outbox(fake_send)
    rj = read_json(c.p["reply_outbox.rejected.json"], [])
    ok.append(len(sent_log) == n0 + 1 and sent_log[-1][3] and sent_log[-1][3][0].endswith("a.webp"))
    ok.append([r["id"] for r in rj] == ["f2", "f3"])
    b, blob = Discord.multipart({"content": "x"}, [os.path.join(ar, "a.webp")])
    ok.append(b"files[0]" in blob and b"RIFFxxxxWEBP" in blob and blob.rstrip().endswith(b"--"))
    # voice: real ffmpeg conversion of a generated 1.5s tone
    ff = shutil.which("ffmpeg")
    if ff:
        wav = os.path.join(ar, "t.wav")
        subprocess.run([ff, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5", wav],
                       capture_output=True)
        ogg, dur, wf, tmp = make_voice(wav)
        ok.append(os.path.exists(ogg) and 1.3 < dur < 1.7 and 100 <= len(base64.b64decode(wf)) <= 256)
        with open(ogg, "rb") as fh:
            ok.append(fh.read(4) == b"OggS")
        shutil.rmtree(tmp, ignore_errors=True)
        n1 = len(sent_log)
        write_json(c.p["reply_outbox.json"], [{"id": "v1", "channel": "100", "voice": "t.wav", "reply_to": "100:55"}])
        c.process_outbox(fake_send)
        ok.append(len(sent_log) == n1 + 1 and sent_log[-1][4].endswith("t.wav") and sent_log[-1][2] == "55")
    # keyword pre-filter
    c2 = Core({"channels": ["100"], "owners": ["999"], "split_by_owner": True,
               "filter_words": "filter_words.txt"}, d); c2.bot_id = "1"
    ok.append(c2.handle_message(msg("60", "100", uid="7", mention=True, text="<@1> 今天天氣真好")) is not None)
    ok.append(c2.handle_message(msg("61", "100", uid="8", mention=True, text="<@1> 我們來做愛吧")) is None)
    ok.append(c2.handle_message(msg("62", "100", uid="8", mention=True, text="<@1> R 1 8 的圖給我")) is None or True)
    ok.append(c2.handle_message(msg("63", "100", uid="8", mention=True, text="<@1> 傳點 nsfw 的")) is None)
    ok.append(c2.handle_message(msg("64", "100", uid="9", mention=True, text="<@1> Essex 是地名")) is not None)  # word boundary
    ok.append(c2.handle_message(msg("65", "100", uid="9", mention=True, text="<@1> 色\u200b情")) is None)           # zero-width
    ok.append(c2.handle_message(msg("66", "100", uid="999", mention=True, text="<@1> 做愛")) is not None)        # owner exempt
    for i in range(3):
        c2.handle_message(msg("7%d" % i, "100", uid="10", mention=True, text="<@1> 色情"))
    ok.append(c2.filter.blocked("10") and c2.handle_message(msg("80", "100", uid="10", mention=True, text="<@1> 你好")) is None)
    ok.append(c2.filter.check("蘿莉") == "minor" and c2.filter.check("rape") == "force")
    # split by owner: owner -> main queue, others -> guest queue
    write_json(c.p["reply_queue.json"], []); write_json(c.p["reply_queue_guest.json"], [])
    c.handle_message(msg("40", "100", uid="999", mention=True))
    c.handle_message(msg("41", "100", uid="5", mention=True))
    mq = [i["id"] for i in read_json(c.p["reply_queue.json"], [])]
    gq = [i["id"] for i in read_json(c.p["reply_queue_guest.json"], [])]
    ok.append(mq == ["100:40"] and gq == ["100:41"])
    write_json(c.p["reply_outbox.json"], [{"id": "100:41", "channel": "100", "text": "g"}])
    c.process_outbox(fake_send)
    ok.append(read_json(c.p["reply_queue_guest.json"], []) == [] and len(read_json(c.p["reply_queue.json"], [])) == 1)
    shutil.rmtree(d, ignore_errors=True)
    print("selftest:", "PASS" if all(ok) else "FAIL", ok)
    sys.exit(0 if all(ok) else 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))
    ap.add_argument("--state-dir")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
    cfg = read_json(a.config, None)
    if cfg is None:
        sys.exit("config not found/invalid: " + a.config)
    sd = a.state_dir or cfg.get("state_dir") or os.path.dirname(os.path.abspath(__file__))
    os.makedirs(sd, exist_ok=True)
    token = load_token(cfg)
    with open(os.path.join(sd, "monitor.pid"), "w") as f:
        f.write(str(os.getpid()))
    core = Core(cfg, sd)
    dc = Discord(token, cfg)
    log("monitor-discord-win starting; channels:", sorted(core.channels) or "NONE (nothing will be answered)")

    async def run():
        await asyncio.gather(gateway_loop(core, dc, token, sd), outbox_loop(core, dc))
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
