#!/usr/bin/env python3
"""
muse-slack monitor: Slack Socket Mode ingest for multi-AI collaboration.

Modeled on muse-discord/monitor.py (queue/outbox pattern):

  Slack --(Socket Mode websocket)--> monitor.py --> reply_queue.json
                                                          |
                                              AI worker (Muse / Claude Code)
                                                          |
  Slack <--(chat.postMessage)------ monitor.py <-- reply_outbox.json

This process is deterministic (no LLM) and never drafts text itself.
It is the only process that holds the tokens; the worker only reads and
writes the queue/outbox files.

Tokens (never logged, never written to state files):
  - Bot token  (xoxb-...): env SLACK_BOT_TOKEN  or config bot.token_file
  - App token  (xapp-...): env SLACK_APP_TOKEN  or config bot.app_token_file
    The app-level token needs the connections:write scope and is only used
    for apps.connections.open (Socket Mode).

Filtering (anti agent-to-agent reply loops):
  - Own bot messages are always ignored.
  - Other bots are ignored unless they @mention this bot
    (reply_policy.other_bots: mention_only | ignore | always).
  - A human message is queued only if it @mentions this bot, or it is in
    a channel listed in config `channels`. Empty `channels` = mention-only
    everywhere.
  - DMs are ignored unless reply_policy.allow_dms is true.

State files (next to this script, or --state-dir):
  reply_queue.json            work items for the worker
  reply_outbox.json           replies the worker wants sent
  reply_outbox.rejected.json  sends that failed permanently (with reason)
  seen.json                   dedup ledger (channel:ts already queued)
  sent.json                   dedup ledger (outbox ids already posted)
  monitor.heartbeat           touched every 30s while healthy
  monitor.pid                 pid of the running monitor

Stdlib only. PyYAML is used when available; a small fallback parser covers
the subset of YAML used by config.example.yaml.

Proxy: if https_proxy/HTTPS_PROXY is set (and the target host is not in
no_proxy), the websocket connects through an HTTP CONNECT tunnel with
Proxy-Authorization from the proxy URL userinfo. Without proxy env the
connection is direct. The Slack Web API calls go through urllib, which
honors the same proxy env on its own.
"""
import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SLACK_API = "https://slack.com/api"
HEARTBEAT_SECS = 30
OUTBOX_POLL_SECS = 2
MAX_SEEN = 5000
MAX_SENT = 5000
MAX_SEND_ATTEMPTS = 3


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def _mini_yaml(text):
    """Fallback parser for the config subset: nested maps by indentation,
    scalar values, inline [a, b] lists, and '- item' block lists."""
    root = {}
    stack = [(-1, root)]
    lines = []
    for raw in text.splitlines():
        stripped = raw.split("#", 1)[0].rstrip()
        if stripped.strip():
            lines.append((len(stripped) - len(stripped.lstrip()), stripped.strip()))

    def scalar(v):
        v = v.strip().strip('"').strip("'")
        if v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            return [scalar(x) for x in inner.split(",")] if inner else []
        if v.lower() in ("true", "yes"):
            return True
        if v.lower() in ("false", "no"):
            return False
        try:
            return int(v)
        except ValueError:
            return v

    for i, (indent, line) in enumerate(lines):
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if line.startswith("- "):
            if isinstance(parent, list):
                parent.append(scalar(line[2:]))
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if value:
            parent[key] = scalar(value)
        else:
            nxt = lines[i + 1][1] if i + 1 < len(lines) else ""
            child = [] if nxt.startswith("- ") else {}
            parent[key] = child
            stack.append((indent, child))
    return root


def load_config(path):
    if not path or not Path(path).exists():
        return {}
    text = Path(path).read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except ImportError:
        return _mini_yaml(text)


def read_token(env_name, file_path):
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    if file_path:
        p = Path(os.path.expanduser(str(file_path)))
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    return ""


# --------------------------------------------------------------------------
# Slack Web API (bot token)
# --------------------------------------------------------------------------

class SlackAPI:
    def __init__(self, bot_token):
        self._token = bot_token

    def call(self, method, params=None):
        data = urllib.parse.urlencode(params or {}).encode()
        req = urllib.request.Request(
            f"{SLACK_API}/{method}", data=data,
            headers={"Authorization": f"Bearer {self._token}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            return {"ok": False, "error": f"http_{e.code}", "detail": body}
        except Exception as e:  # network etc.
            return {"ok": False, "error": f"network: {e}"}

    def auth_test(self):
        return self.call("auth.test")

    def post_message(self, channel, text, thread_ts=None):
        params = {"channel": channel, "text": text}
        if thread_ts:
            params["thread_ts"] = thread_ts
        return self.call("chat.postMessage", params)


def open_socket_url(app_token):
    """apps.connections.open with the xapp token -> wss URL."""
    req = urllib.request.Request(
        f"{SLACK_API}/apps.connections.open", data=b"",
        headers={"Authorization": f"Bearer {app_token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"apps.connections.open failed: {result.get('error')}")
    return result["url"]


# --------------------------------------------------------------------------
# Minimal stdlib websocket client (RFC 6455, client side, wss only)
# --------------------------------------------------------------------------

def _proxy_url_for(host):
    """Return the https_proxy/HTTPS_PROXY URL, or None for a direct
    connection (no proxy env, or host matches no_proxy/NO_PROXY).
    The URL may carry userinfo; callers must never log it."""
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if not proxy:
        return None
    no_proxy = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    for entry in no_proxy.split(","):
        entry = entry.strip().lower().lstrip(".")
        if entry and (host.lower() == entry
                      or host.lower().endswith("." + entry)):
            return None
    return proxy


def _connect_via_proxy(proxy_url, host, port, timeout):
    """Open a TCP connection to host:port through an HTTP CONNECT tunnel.

    Needed where egress only works through a proxy (e.g. a VM with
    https_proxy set): a direct TLS handshake to the target then fails
    with SSL WRONG_VERSION_NUMBER because the proxy answers in plain
    HTTP. Raises ConnectionError on a non-200 CONNECT response."""
    if "://" not in proxy_url:
        proxy_url = "http://" + proxy_url
    parsed = urllib.parse.urlparse(proxy_url)
    proxy_host = parsed.hostname
    proxy_port = parsed.port or 3128
    if not proxy_host:
        raise ConnectionError("https_proxy set but has no hostname")
    log(f"websocket via proxy {proxy_host}:{proxy_port} "
        f"-> {host}:{port}")
    sock = socket.create_connection((proxy_host, proxy_port),
                                    timeout=timeout)
    try:
        lines = [
            f"CONNECT {host}:{port} HTTP/1.1",
            f"Host: {host}:{port}",
            "Proxy-Connection: keep-alive",
        ]
        if parsed.username:
            user = urllib.parse.unquote(parsed.username)
            password = urllib.parse.unquote(parsed.password or "")
            creds = base64.b64encode(
                f"{user}:{password}".encode()).decode()
            lines.append(f"Proxy-Authorization: Basic {creds}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError(
                    "proxy CONNECT: connection closed by proxy")
            response += chunk
            if len(response) > 65536:
                raise ConnectionError("proxy CONNECT: response too large")
        head, _, rest = response.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode("utf-8", "replace")
        if " 200" not in status:
            raise ConnectionError(f"proxy CONNECT failed: {status}")
        if rest:
            # The target cannot speak first (TLS/websocket are
            # client-first), so unexpected bytes mean a broken proxy.
            raise ConnectionError("proxy CONNECT: unexpected extra bytes")
    except Exception:
        sock.close()
        raise
    return sock


class WebSocket:
    def __init__(self, url, timeout=10):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("wss", "ws"):
            raise ValueError(f"unsupported scheme: {parsed.scheme}")
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        proxy_url = _proxy_url_for(host)
        if proxy_url:
            raw = _connect_via_proxy(proxy_url, host, port, timeout)
        else:
            raw = socket.create_connection((host, port), timeout=timeout)
        if parsed.scheme == "wss":
            ctx = ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw, server_hostname=host)
        else:
            self.sock = raw
        self.sock.settimeout(timeout)
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(handshake.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake: connection closed")
            response += chunk
        head, _, rest = response.partition(b"\r\n\r\n")
        if b" 101" not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(
                f"websocket handshake failed: {head.splitlines()[0]!r}")
        self._buf = rest
        self._frag_opcode = None
        self._frag_data = b""

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed by peer")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        header = bytes([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header += bytes([0x80 | length])
        elif length < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", length)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", length)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_text(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_message(self):
        """Return one complete text message, or None on timeout.
        Answers pings; raises ConnectionError on close."""
        while True:
            try:
                first = self._read_exact(2)
            except socket.timeout:
                return None
            fin = first[0] & 0x80
            opcode = first[0] & 0x0F
            masked = first[1] & 0x80
            length = first[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:      # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:      # pong
                continue
            if opcode == 0x8:      # close
                raise ConnectionError("websocket close frame received")
            if opcode in (0x1, 0x2):   # text / binary, maybe fragmented
                if fin:
                    return payload.decode("utf-8", "replace")
                self._frag_opcode, self._frag_data = opcode, payload
                continue
            if opcode == 0x0:      # continuation
                self._frag_data += payload
                if fin:
                    data, self._frag_data = self._frag_data, b""
                    return data.decode("utf-8", "replace")
                continue
            # unknown opcode: ignore

    def close(self):
        with contextlib.suppress(Exception):
            self._send_frame(0x8)
            self.sock.close()


# --------------------------------------------------------------------------
# JSON state files with flock-protected read-modify-write
# --------------------------------------------------------------------------

class JsonState:
    def __init__(self, path, default):
        self.path = Path(path)
        self.default = default
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def locked(self):
        lock_path = str(self.path) + ".lock"
        with open(lock_path, "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return json.loads(json.dumps(self.default))

    def write(self, value):
        tmp = str(self.path) + ".tmp"
        Path(tmp).write_text(json.dumps(value, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        os.replace(tmp, self.path)

    def update(self, fn):
        with self.locked():
            value = self.read()
            result = fn(value)
            self.write(value)
            return result


# --------------------------------------------------------------------------
# Monitor
# --------------------------------------------------------------------------

class Monitor:
    def __init__(self, config, state_dir, bot_token, app_token):
        self.config = config
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.api = SlackAPI(bot_token)
        self.app_token = app_token
        self.bot_user_id = None
        self.bot_id = None
        bot_cfg = config.get("bot") or {}
        self.bot_name = bot_cfg.get("name", "muse-slack")
        self.channels = {str(c) for c in (config.get("channels") or [])}
        policy = config.get("reply_policy") or {}
        self.other_bots = policy.get("other_bots", "mention_only")
        self.allow_dms = bool(policy.get("allow_dms", False))
        self.max_reply_chars = int(policy.get("max_reply_chars", 4000))
        self.queue = JsonState(self.dir / "reply_queue.json", [])
        self.outbox = JsonState(self.dir / "reply_outbox.json", [])
        self.rejected = JsonState(self.dir / "reply_outbox.rejected.json", [])
        self.seen = JsonState(self.dir / "seen.json", [])
        self.sent = JsonState(self.dir / "sent.json", [])
        self._seen_set = set(self.seen.read())
        self._sent_set = set(self.sent.read())
        self._last_heartbeat = 0.0
        self._last_outbox = 0.0

    # -- identity ----------------------------------------------------------
    def identify(self):
        result = self.api.auth_test()
        if not result.get("ok"):
            if result.get("error") in ("invalid_auth", "account_inactive",
                                       "token_revoked", "not_authed"):
                log(f"TOKEN REJECTED: auth.test {result.get('error')}")
                return False
            log(f"auth.test failed ({result.get('error')}); will retry")
            return None  # transient
        self.bot_user_id = result.get("user_id")
        self.bot_id = result.get("bot_id")
        log(f"Bot user id: {self.bot_user_id} ({result.get('user')}) "
            f"team={result.get('team')}")
        return True

    # -- filtering ---------------------------------------------------------
    def should_queue(self, event):
        """Return (queue_bool, mentioned_bool)."""
        if event.get("type") not in ("message", "app_mention"):
            return False, False
        subtype = event.get("subtype")
        if subtype in ("message_changed", "message_deleted",
                       "channel_join", "channel_leave"):
            return False, False
        user = event.get("user")
        bot_id = event.get("bot_id")
        # Own messages: never queue (loop prevention, hard rule).
        if user and user == self.bot_user_id:
            return False, False
        if bot_id and self.bot_id and bot_id == self.bot_id:
            return False, False
        text = event.get("text") or ""
        mentioned = (
            event.get("type") == "app_mention"
            or (self.bot_user_id and f"<@{self.bot_user_id}>" in text))
        channel = event.get("channel", "")
        channel_type = event.get("channel_type", "")
        if channel_type == "im" and not self.allow_dms:
            return False, mentioned
        is_other_bot = bool(bot_id) or subtype == "bot_message"
        if is_other_bot:
            if self.other_bots == "ignore":
                return False, mentioned
            if self.other_bots == "mention_only" and not mentioned:
                return False, mentioned
        if mentioned:
            return True, True
        if channel in self.channels:
            return True, False
        return False, False

    def enqueue(self, event, mentioned):
        channel = event.get("channel", "")
        ts = event.get("ts", "")
        item_id = f"{channel}:{ts}"
        if item_id in self._seen_set:
            return False
        item = {
            "id": item_id,
            "channel": channel,
            "channel_type": event.get("channel_type", ""),
            "ts": ts,
            "thread_ts": event.get("thread_ts"),
            "user": event.get("user"),
            "bot_id": event.get("bot_id"),
            "text": event.get("text") or "",
            "mentioned": mentioned,
            "event_type": event.get("type"),
            "received_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }

        def add(queue):
            if any(q.get("id") == item_id for q in queue):
                return False
            queue.append(item)
            return True

        if self.queue.update(add):
            self._seen_set.add(item_id)
            seen_list = list(self._seen_set)[-MAX_SEEN:]
            self._seen_set = set(seen_list)
            self.seen.write(seen_list)
            log(f"queued {item_id} from {item['user'] or item['bot_id']}"
                f"{' (mention)' if mentioned else ''}")
            return True
        return False

    # -- outbox ------------------------------------------------------------
    def process_outbox(self):
        # Snapshot under the lock, send without holding it (a send may take
        # up to 30s), then reconcile under the lock against the CURRENT file:
        # drop only the items handled here and keep anything the worker
        # appended meanwhile. Never write the stale snapshot back.
        with self.outbox.locked():
            items = self.outbox.read()
        if not items:
            return
        done = []      # snapshot items to drop (sent, duplicate, rejected)
        retry = []     # (snapshot item, updated item) to keep for another try
        for item in items:
            original = json.loads(json.dumps(item))
            item_id = str(item.get("id") or "")
            channel = item.get("channel", "")
            text = (item.get("text") or "")[: self.max_reply_chars]
            if item_id and item_id in self._sent_set:
                log(f"outbox {item_id}: already sent, dropping duplicate")
                done.append(original)
                continue
            if not channel or not text:
                self._reject(item, "missing channel or text")
                done.append(original)
                continue
            result = self.api.post_message(
                channel, text, thread_ts=item.get("thread_ts"))
            if result.get("ok"):
                log(f"sent {item_id or '(no id)'} -> {channel} "
                    f"ts={result.get('ts')}")
                if item_id:
                    self._sent_set.add(item_id)
                    sent_list = list(self._sent_set)[-MAX_SENT:]
                    self._sent_set = set(sent_list)
                    self.sent.write(sent_list)
                # Also drop the answered work item from the queue.
                queue_id = item.get("reply_to") or item_id
                self.queue.update(
                    lambda q: q.__setitem__(
                        slice(None),
                        [x for x in q if x.get("id") != queue_id]))
                done.append(original)
            else:
                attempts = int(item.get("attempts", 0)) + 1
                item["attempts"] = attempts
                item["last_error"] = result.get("error")
                log(f"send failed {item_id}: {result.get('error')} "
                    f"(attempt {attempts}/{MAX_SEND_ATTEMPTS})")
                if attempts >= MAX_SEND_ATTEMPTS or \
                        result.get("error") in ("channel_not_found",
                                                "not_in_channel",
                                                "invalid_auth"):
                    self._reject(item, str(result.get("error")))
                    done.append(original)
                else:
                    retry.append((original, item))
        self._reconcile_outbox(done, retry)

    def _reconcile_outbox(self, done, retry):
        def key(x):
            return json.dumps(x, sort_keys=True, ensure_ascii=False)
        drop = {}
        for x in done:
            drop[key(x)] = drop.get(key(x), 0) + 1
        updates = {}
        for old, new in retry:
            updates.setdefault(key(old), []).append(new)

        def merge(current):
            kept = []
            for x in current:
                k = key(x)
                if drop.get(k):
                    drop[k] -= 1
                elif updates.get(k):
                    kept.append(updates[k].pop(0))
                else:
                    kept.append(x)  # appended by the worker meanwhile
            current[:] = kept

        self.outbox.update(merge)

    def _reject(self, item, reason):
        item = dict(item, rejected_reason=reason,
                    rejected_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        self.rejected.update(lambda r: r.append(item) or r.__setitem__(
            slice(None), r[-100:]))

    # -- heartbeat / pid ---------------------------------------------------
    def heartbeat(self, force=False):
        now = time.time()
        if force or now - self._last_heartbeat >= HEARTBEAT_SECS:
            (self.dir / "monitor.heartbeat").write_text(
                str(int(now)), encoding="utf-8")
            self._last_heartbeat = now

    # -- main loop ---------------------------------------------------------
    def handle_envelope(self, ws, raw):
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError:
            return
        envelope_id = envelope.get("envelope_id")
        if envelope_id:
            # Ack first, fast: Slack retries unacked envelopes.
            ws.send_text(json.dumps({"envelope_id": envelope_id}))
        env_type = envelope.get("type")
        if env_type == "hello":
            log("socket mode connected (hello)")
            return
        if env_type == "disconnect":
            reason = (envelope.get("reason") or "unknown")
            raise ConnectionError(f"slack disconnect envelope: {reason}")
        if env_type != "events_api":
            return
        event = (envelope.get("payload") or {}).get("event") or {}
        queue_it, mentioned = self.should_queue(event)
        if queue_it:
            self.enqueue(event, mentioned)

    def run(self):
        (self.dir / "monitor.pid").write_text(str(os.getpid()),
                                             encoding="utf-8")
        backoff = 2
        while True:
            identified = self.identify()
            if identified is False:
                return 2  # token rejected: watchdog/operator must fix
            if identified is None:
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            try:
                url = open_socket_url(self.app_token)
                ws = WebSocket(url, timeout=5)
            except Exception as e:
                log(f"connect failed: {e}; retry in {backoff}s")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            backoff = 2
            self.heartbeat(force=True)
            try:
                while True:
                    self.heartbeat()
                    now = time.time()
                    if now - self._last_outbox >= OUTBOX_POLL_SECS:
                        self._last_outbox = now
                        self.process_outbox()
                    raw = ws.recv_message()
                    if raw is not None:
                        self.handle_envelope(ws, raw)
            except (ConnectionError, OSError) as e:
                log(f"socket dropped: {e}; reconnecting")
                ws.close()
                time.sleep(2)
            except KeyboardInterrupt:
                ws.close()
                log("stopped by operator")
                return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="muse-slack Socket Mode monitor (queue/outbox)")
    parser.add_argument("--config", default=str(
        Path(__file__).with_name("config.yaml")),
        help="config YAML path (default: config.yaml next to monitor.py)")
    parser.add_argument("--state-dir", default=str(Path(__file__).parent),
                        help="directory for queue/outbox/state files")
    parser.add_argument("--bot-token-file", default=None,
                        help="file containing the xoxb- bot token")
    parser.add_argument("--app-token-file", default=None,
                        help="file containing the xapp- app-level token")
    parser.add_argument("--dry-run", action="store_true",
                        help="parse config/tokens, print summary, exit "
                             "(no network)")
    parser.add_argument("--check", action="store_true",
                        help="auth.test the bot token and exit")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    bot_cfg = config.get("bot") or {}
    bot_token = read_token(
        "SLACK_BOT_TOKEN", args.bot_token_file or bot_cfg.get("token_file"))
    app_token = read_token(
        "SLACK_APP_TOKEN",
        args.app_token_file or bot_cfg.get("app_token_file"))

    if args.dry_run:
        policy = config.get("reply_policy") or {}
        print(json.dumps({
            "config": args.config,
            "config_loaded": bool(config),
            "bot_name": bot_cfg.get("name", "muse-slack"),
            "channels": config.get("channels") or [],
            "reply_policy": policy,
            "bot_token_present": bool(bot_token),
            "bot_token_prefix_ok": bot_token.startswith("xoxb-"),
            "app_token_present": bool(app_token),
            "app_token_prefix_ok": app_token.startswith("xapp-"),
            "state_dir": args.state_dir,
        }, ensure_ascii=False, indent=1))
        return 0

    if not bot_token or not app_token:
        missing = [n for n, v in (("SLACK_BOT_TOKEN", bot_token),
                                  ("SLACK_APP_TOKEN", app_token)) if not v]
        log(f"TOKEN REJECTED: missing {', '.join(missing)} "
            "(set env vars or token files in config)")
        return 2

    monitor = Monitor(config, args.state_dir, bot_token, app_token)
    if args.check:
        ok = monitor.identify()
        return 0 if ok else 2
    return monitor.run()


if __name__ == "__main__":
    sys.exit(main())
