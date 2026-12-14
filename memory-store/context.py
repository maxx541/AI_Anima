#!/usr/bin/env python3
"""One-call context: memories + state + growth + open_loops.
Reusable template; SELF subject from BOT_SELF_SUBJECT (default "SELF")."""
import argparse, json, os
import memory_store as ms, state_store as ss
ap=argparse.ArgumentParser(); ap.add_argument("--subject",required=True)
ap.add_argument("--query",default=None); ap.add_argument("--db",default=None)
a=ap.parse_args()
con=ss.connect(a.db)
out={"memories": ms.recall(ms.connect(a.db),a.subject,a.query) if a.query else [],
     "state": ss.get_state(con,a.subject),
     "growth": [dict(r) for r in con.execute("SELECT kind,text,seen_count FROM growth WHERE status='active' AND subject_id IN (?,?)",(a.subject,os.environ.get("BOT_SELF_SUBJECT","SELF")))],
     "open_loops": [dict(r) for r in con.execute("SELECT text,due_hint,asked_count FROM open_loops WHERE status='open' AND subject_id=? AND asked_count<2",(a.subject,))]}
print(json.dumps(out,ensure_ascii=False))
