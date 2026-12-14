#!/usr/bin/env python3
"""Cheap-model offload for public-channel bookkeeping.

Reusable template (copied from the ATRI setup, de-personalized).
One call after a public-channel reply: a cheap/fast model (Gemini Flash
in the original) classifies the message (relation event kind + one-line
summary), then this script records note-event and the summary memory.
Falls back to 閒聊/no-summary when the model is unavailable, so
bookkeeping never blocks on it. The reply text itself is always the
bot's own persona work — only triage/tagging/summary is offloaded.
See ../docs/gemini-offload.md for the pattern and privacy boundary.

PRIVACY: public channels only. Never call this for DMs.

Usage:
  offload.py --subject <author_id> --name <nickname> --text "<message>"
             [--source slack] [--skip-summary]
Config (env): GEMINI_HELPER path to a classify helper printing
  {"text": "<json with relation_event/summary/kind>"} (see docs).
"""
import argparse, json, os, subprocess, sys

_HERE = os.path.dirname(os.path.abspath(__file__))
GEMINI = os.environ.get("GEMINI_HELPER", os.path.join(_HERE, "gemini.py"))
STATE = os.path.join(_HERE, "state_store.py")
MEMORY = os.path.join(_HERE, "memory_store.py")
KINDS = {"夸奖", "亲昵", "安抚", "道歉", "解释", "撒娇", "分享",
         "冷落", "责怪", "承諾兌現", "失信", "閒聊", "問候"}


def classify(text):
    try:
        out = subprocess.check_output(
            ["python3", GEMINI, "classify", "--text", text],
            timeout=60).decode()
        inner = json.loads(out).get("text", "")
        inner = inner.strip().strip("`")
        if inner.startswith("json"):
            inner = inner[4:].strip()
        data = json.loads(inner)
        kind = data.get("relation_event", "閒聊")
        if kind not in KINDS:
            kind = "閒聊"
        return kind, data.get("summary", "").strip(), data.get("kind", "chat")
    except Exception as e:
        print(f"offload classify fallback: {type(e).__name__}: {e}",
              file=sys.stderr)
        return "閒聊", "", "chat"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--subject", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--text", required=True)
    ap.add_argument("--source", default="slack")
    ap.add_argument("--skip-summary", action="store_true")
    a = ap.parse_args()

    kind, summary, msg_kind = classify(a.text)
    reason = summary or a.text[:40]
    subprocess.check_call(
        ["python3", STATE, "note-event", "--subject", a.subject,
         "--kind", kind, "--reason", reason],
        stdout=subprocess.DEVNULL)
    memory_id = None
    if summary and not a.skip_summary:
        out = subprocess.check_output(
            ["python3", MEMORY, "add", "--subject", a.subject,
             "--name", a.name, "--text",
             f"{a.name or a.subject}：{summary}",
             "--source", a.source, "--importance", "0.3"]).decode()
        memory_id = json.loads(out).get("id")
    print(json.dumps({"kind": kind, "msg_kind": msg_kind,
                      "summary": summary, "memory_id": memory_id},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
