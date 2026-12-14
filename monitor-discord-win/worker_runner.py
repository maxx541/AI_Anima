#!/usr/bin/env python3
"""
worker_runner: background trigger for the Claude娘 worker.

Watches reply_queue.json; when new items appear it runs ONE headless Claude
Code call that continues the SAME session (`claude -p --resume <id>`), so the
conversation stays continuous between messages. The model does the work
described in worker-prompt-discord.md (reads queue, replies via outbox,
records memory). The monitor posts the outbox; this runner never talks to
Discord and never touches the bot token.

Rules:
  - one call at a time (a session cannot be resumed by two processes at once);
    messages that arrive while a call runs are batched into the next call.
  - session rotates after ROTATE_TURNS calls or ROTATE_HOURS hours; the
    persona and memory-store carry over, the chat history does not.
  - an item that fails twice is dropped from the queue (logged) so one bad
    message cannot block everything behind it.

State (in ./state): worker_session.json, runner.status, worker.log, runner.pid
"""
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monitor import file_lock, read_json, write_json  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, ".."))
STATE = os.path.join(HERE, "state")
GUEST = "--guest" in sys.argv   # guest mode: non-owner queue, tiny permissions, own folder
GUEST_DIR = os.path.join(ROOT, "guest-worker")
TAG = "_guest" if GUEST else ""
QUEUE = os.path.join(STATE, "reply_queue_guest.json" if GUEST else "reply_queue.json")
SESSION = os.path.join(STATE, "worker_session%s.json" % TAG)
STATUS = os.path.join(STATE, "runner%s.status" % TAG)
LOG = os.path.join(STATE, "worker%s.log" % TAG)

CLAUDE = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
OWNER = "668112257099497483"
ROTATE_TURNS = 150
ROTATE_HOURS = 24
CALL_TIMEOUT = 600
DEBOUNCE = 3.0

GUEST_TOOL = "python D:/AI/claude-niang/monitor-discord-win/guest_tool.py"
ALLOWED = ["Read", "Write", "Edit", "Glob", "Grep", "Bash(python:*)", "Bash(python3:*)"]
if GUEST:
    DENIED = ["Write", "Edit", "NotebookEdit", "Glob", "Grep", "WebFetch", "WebSearch", "Agent",
              "Bash(cat:*)", "Bash(type:*)", "Bash(curl:*)", "Bash(powershell:*)", "Bash(rm:*)", "Bash(del:*)"]
    # Own folder only: read it, and run the one guest tool. Nothing else.
    ALLOWED = ["Read", "Bash(%s:*)" % GUEST_TOOL]
DENIED = ["WebFetch", "WebSearch", "Read(**/.config/**)", "Read(**/muse-discord-claude-niang/**)",
          "Bash(cat:*)", "Bash(type:*)", "Bash(curl:*)", "Bash(powershell:*)", "Bash(rm:*)", "Bash(del:*)"]

FIRST = """你是 Claude 娘（Discord bot 的大腦）。這個 session 之後會被反覆接續，請把它當成同一場長對話。
先完整讀 {root}/worker-prompt-discord.md 與 {root}/personas/claude-niang.json，之後一律照它們執行；
你的身分、語氣、流程都以這兩份為準。注意：不要讀 token 檔，不要改 monitor.py、人格檔或 assets，不要主動在頻道打招呼。
現在 queue 有新項目：{ids}
請照 worker-prompt-discord.md 的 Loop 與「每則回覆流程」處理它們（路徑一律用 {root}）。處理完只回一行 DONE。"""
FIRST_G = """你是 Claude 娘，負責回覆「不是主人」的人。這個 session 會被反覆接續，當成同一場長對話。
先讀你資料夾裡的 worker-prompt-guest.md 與 persona.json，之後一律照它們執行。
你只能用的指令是：{tool} <子指令>（子指令見 worker-prompt-guest.md）。
現在有新的 guest 訊息：{ids}
請照流程處理（先跑 `{tool} items`）。處理完只回一行 DONE。"""
NEXT_G = """有新的 guest 訊息：{ids}
請照 worker-prompt-guest.md 的流程處理（先跑 `{tool} items`）。處理完只回一行 DONE。"""
NEXT = """queue 有新項目：{ids}
請照 worker-prompt-discord.md 的 Loop 與「每則回覆流程」處理（你已讀過人格與流程；人格以 personas/claude-niang.json 為準）。處理完只回一行 DONE。"""


def log(*a):
    line = "%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), " ".join(str(x) for x in a))
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def set_status(**kw):
    st = read_json(STATUS, {})
    st.update(kw, updated=datetime.now().isoformat(timespec="seconds"))
    write_json(STATUS, st)


def read_queue():
    q = read_json(QUEUE, [])
    return q if isinstance(q, list) else []


def get_session():
    s = read_json(SESSION, None)
    if s and s.get("id"):
        age_h = (time.time() - s.get("created", 0)) / 3600
        if s.get("turns", 0) < ROTATE_TURNS and age_h < ROTATE_HOURS:
            return s
        log("rotating session (turns=%s age=%.1fh)" % (s.get("turns"), age_h))
    return {"id": str(uuid.uuid4()), "created": time.time(), "turns": 0, "started": False}


def run_claude(ids, sess):
    first = not sess.get("started")
    if GUEST:
        tpl = FIRST_G if first else NEXT_G
        prompt = tpl.format(tool=GUEST_TOOL, ids=", ".join(ids))
    else:
        prompt = (FIRST if first else NEXT).format(root=ROOT.replace("\\", "/"), ids=", ".join(ids))
    cmd = [CLAUDE, "-p", "--output-format", "text",
           "--session-id" if first else "--resume", sess["id"],
           "--permission-mode", "dontAsk",
           "--effort", os.environ.get("CLAUDE_NIANG_EFFORT", "low"),
           "--allowedTools", *ALLOWED, "--disallowedTools", *DENIED]
    if GUEST:
        # no MCP servers; ignore the owner's user-level settings (hooks, permissions)
        cmd += ["--strict-mcp-config", "--setting-sources", "project,local"]
    env = dict(os.environ, BOT_SELF_SUBJECT="SELF", BOT_OWNER_SUBJECT="discord:" + OWNER,
               PYTHONIOENCODING="utf-8")
    if GUEST:  # do not load the owner's global CLAUDE.md (personal rules, name)
        env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    # Long-lived login for unattended runs (`claude setup-token`). Kept in a file
    # outside the repo and given ONLY to this child process, never to the user's
    # own shell. Never logged.
    tok_path = os.path.expanduser("~/.config/muse-discord-claude-niang/claude_oauth_token")
    if os.path.exists(tok_path):
        tok = open(tok_path, encoding="utf-8").read().strip()
        if tok:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = tok
    elif not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        # Not inherited (this process started before the variable was set): read it
        # from the user's persistent environment instead of requiring an app restart.
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                tok = winreg.QueryValueEx(k, "CLAUDE_CODE_OAUTH_TOKEN")[0].strip()
            if tok:
                env["CLAUDE_CODE_OAUTH_TOKEN"] = tok
        except Exception:
            pass
    try:
        r = subprocess.run(cmd, input=prompt.encode("utf-8"), capture_output=True,
                           cwd=GUEST_DIR if GUEST else ROOT, env=env, timeout=CALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        return 124, "timeout after %ss" % CALL_TIMEOUT
    out = (r.stdout.decode("utf-8", "replace") + "\n" + r.stderr.decode("utf-8", "replace")).strip()
    return r.returncode, out


def drop_items(ids, why):
    with file_lock(QUEUE):
        q = read_queue()
        write_json(QUEUE, [i for i in q if i.get("id") not in ids])
    log("dropped from queue:", ", ".join(ids), "-", why)


def main():
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, "runner%s.pid" % ("_guest" if GUEST else "")), "w") as f:
        f.write(str(os.getpid()))
    if GUEST:  # keep the guest folder's persona copy in sync with the real one
        shutil.copyfile(os.path.join(ROOT, "personas", "claude-niang.json"),
                        os.path.join(GUEST_DIR, "persona.json"))
    log("runner starting%s; claude = %s" % (" (GUEST)" if GUEST else "", CLAUDE))
    attempts = {}
    while True:
        try:
            q = read_queue()
            if not q:
                attempts.clear()
                set_status(state="idle")
                time.sleep(1)
                continue
            time.sleep(DEBOUNCE)  # let a burst of messages arrive, batch them
            q = read_queue()
            ids = [str(i.get("id")) for i in q]
            if not ids:
                continue
            sess = get_session()
            set_status(state="working", ids=ids, session=sess["id"], turns=sess["turns"])
            t0 = time.time()
            code, out = run_claude(ids, sess)
            took = round(time.time() - t0, 1)
            log("call exit=%s %ss ids=%s | %s" % (code, took, ids, out[-300:].replace("\n", " ")))
            if code == 0:
                sess.update(started=True, turns=sess.get("turns", 0) + 1)
                write_json(SESSION, sess)
                for i in ids:
                    attempts[i] = attempts.get(i, 0) + 1
            else:
                if "No conversation found" in out or "already in use" in out:
                    log("session unusable; will start a new one")
                    write_json(SESSION, {"id": str(uuid.uuid4()), "created": time.time(), "turns": 0, "started": False})
                for i in ids:
                    attempts[i] = attempts.get(i, 0) + 1
                set_status(state="error", last_error=out[-200:])
            # items still in the queue after a call: model skipped/failed to answer
            still = [str(i.get("id")) for i in read_queue() if str(i.get("id")) in ids]
            time.sleep(2.5)  # give the monitor a moment to post and clear answered items
            still = [str(i.get("id")) for i in read_queue() if str(i.get("id")) in ids]
            bad = [i for i in still if attempts.get(i, 0) >= 2]
            if bad:
                drop_items(bad, "no reply after 2 calls")
            set_status(last_call=datetime.now().isoformat(timespec="seconds"), last_exit=code, last_secs=took)
            time.sleep(1 if code == 0 else 5)
        except Exception as e:  # never die on one bad loop
            log("runner error:", type(e).__name__, e)
            time.sleep(5)


if __name__ == "__main__":
    main()
