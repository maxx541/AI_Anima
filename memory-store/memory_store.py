#!/usr/bin/env python3
"""Long-term memory store: SQLite + FTS5 Chinese bigram index.

Reusable template (copied from the ATRI memory system, de-personalized).
Recall filters by subject_id plus the bot's own SELF subject, so a bot
remembers both the person it is talking to and itself. See README.md.

Config (env or CLI):
  MEMORY_STORE_DB   path to memories.db (default: memories.db next to this file)
  BOT_SELF_SUBJECT  subject_id for the bot itself (default: "SELF")
  --db PATH         overrides MEMORY_STORE_DB for one run
"""
import argparse, json, os, re, sqlite3, sys
from datetime import date, datetime, timezone
from pathlib import Path

DB = Path(os.environ.get("MEMORY_STORE_DB") or Path(__file__).with_name("memories.db"))
SELF = os.environ.get("BOT_SELF_SUBJECT", "SELF")

def bigrams(text):
    toks=[]
    for run in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9]+", text or ""):
        if re.fullmatch(r"[A-Za-z0-9]+", run): toks.append(run.lower())
        elif len(run)==1: toks.append(run)
        else: toks.extend(run[i:i+2] for i in range(len(run)-1))
    return " ".join(toks)

# Negation markers: two texts that differ in these are never merged
# ("不喜歡貓" must not reinforce "喜歡貓").
NEGATIONS=set("不沒没別别非無无未莫勿")
def negations(text): return {c for c in text or "" if c in NEGATIONS}

def connect(db=None):
    con=sqlite3.connect(db or DB); con.row_factory=sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS memories(
      id INTEGER PRIMARY KEY, created_at TEXT, event_date TEXT,
      subject_id TEXT, subject_name TEXT, text TEXT, tags TEXT,
      importance REAL, source_kind TEXT, confidence TEXT, status TEXT DEFAULT 'active');
    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, tags, tokenize='unicode61');
    """)
    return con

def add(con, m):
    # repeated mention = reinforcement, not a duplicate row (owner rule 2026-12-13)
    cols={r[1] for r in con.execute("PRAGMA table_info(memories)")}
    for col,ddl in [("last_reinforced_at","TEXT"),("last_decay_at","TEXT"),("recall_count","INTEGER DEFAULT 0")]:
        if col not in cols: con.execute(f"ALTER TABLE memories ADD COLUMN {col} {ddl}")
    new_toks=set(bigrams(m["text"]).split())
    new_neg=negations(m["text"])
    best=None
    for r in con.execute("SELECT id,text,importance FROM memories WHERE subject_id=? AND COALESCE(status,'active')='active'",(m["subject_id"],)):
        toks=set(bigrams(r["text"]).split())
        if not toks or not new_toks: continue
        if negations(r["text"])!=new_neg: continue
        # Jaccard: dividing by the shorter side let any text that is mostly
        # contained in another one (short or negated sentences) merge into it.
        overlap=len(new_toks & toks)/len(new_toks | toks)
        if overlap>=0.6 and (best is None or overlap>best[0]): best=(overlap,r)
    now=datetime.now(timezone.utc).isoformat()
    if best:
        r=best[1]
        con.execute("UPDATE memories SET recall_count=COALESCE(recall_count,0)+1,last_reinforced_at=?,last_decay_at=?,"
                    "importance=CASE WHEN COALESCE(importance,0.5)>=0.9 THEN importance ELSE MIN(0.89,COALESCE(importance,0.5)+0.1) END WHERE id=?",
                    (now,now,r["id"]))
        con.commit(); return r["id"]
    cur=con.execute("INSERT INTO memories(created_at,event_date,subject_id,subject_name,text,tags,importance,source_kind,confidence,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
      (datetime.now(timezone.utc).isoformat(), m.get("event_date"), m["subject_id"], m.get("subject_name"),
       m["text"], m.get("tags",""), m.get("importance",0.5), m.get("source_kind","owner_import"),
       m.get("confidence","high"), m.get("status","active")))
    con.execute("INSERT INTO memories_fts(rowid,text,tags) VALUES(?,?,?)",
      (cur.lastrowid, bigrams(m["text"]), bigrams(m.get("tags",""))))
    con.commit(); return cur.lastrowid

def recall(con, subject_id, query, limit=5):
    toks=bigrams(query).split()
    if not toks: return []
    # schema for decay/reinforcement (owner-approved 2026-12-13)
    cols={r[1] for r in con.execute("PRAGMA table_info(memories)")}
    for col,ddl in [("last_reinforced_at","TEXT"),("last_decay_at","TEXT"),("recall_count","INTEGER DEFAULT 0")]:
        if col not in cols: con.execute(f"ALTER TABLE memories ADD COLUMN {col} {ddl}")
    match=" OR ".join(f'"{t}"' for t in toks)
    rows=con.execute("""SELECT m.*, bm25(memories_fts) AS score FROM memories_fts
      JOIN memories m ON m.id=memories_fts.rowid
      WHERE memories_fts MATCH ? AND m.subject_id IN (?, ?)
        AND COALESCE(m.status,'active') != 'archived'
      ORDER BY score LIMIT ?""",(match,subject_id,SELF,limit*4)).fetchall()
    today=date.today().isoformat(); cand=[]
    for r in rows:
        hay=r["text"]+" "+(r["tags"] or "")
        if not any(t in hay or t in hay.lower() for t in toks): continue
        d=dict(r); bm=d.pop("score",0) or 0
        imp=d.get("importance") if d.get("importance") is not None else 0.5
        # bm25 is negative (lower=better); rank by relevance x importance
        d["_rank"]=(-bm)*(0.3+imp)
        d["expired"]= bool(r["event_date"] and r["event_date"]<today and r["status"]=="expired") or r["status"]=="expired"
        cand.append(d)
    cand.sort(key=lambda d:-d["_rank"])
    out=cand[:limit]
    now=datetime.now(timezone.utc).isoformat()
    for d in out:
        d.pop("_rank",None)
        # reinforcement: being recalled slows forgetting
        con.execute("UPDATE memories SET recall_count=COALESCE(recall_count,0)+1, "
                    "last_reinforced_at=?, last_decay_at=?, "
                    "importance=MIN(0.89, COALESCE(importance,0.5)*1.15+0.02) "
                    "WHERE id=? AND COALESCE(importance,0.5)<0.9",
                    (now,now,d["id"]))
    con.commit()
    return out

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--db",default=None,help="path to memories.db (overrides MEMORY_STORE_DB)")
    sub=ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("import-json")
    r=sub.add_parser("recall"); r.add_argument("--subject",required=True); r.add_argument("--query",required=True); r.add_argument("--limit",type=int,default=5)
    sub.add_parser("stats")
    li=sub.add_parser("list"); li.add_argument("--subject",default=None); li.add_argument("--limit",type=int,default=50)
    ad=sub.add_parser("add"); ad.add_argument("--subject",required=True); ad.add_argument("--name",default="")
    ad.add_argument("--text",required=True); ad.add_argument("--tags",default=""); ad.add_argument("--importance",type=float,default=0.5)
    ad.add_argument("--event-date",default=None); ad.add_argument("--source",default="worker")
    a=ap.parse_args(); con=connect(a.db)
    if a.cmd=="import-json":
        items=json.load(sys.stdin); ids=[add(con,m) for m in items]; print(json.dumps({"imported":len(ids),"ids":ids},ensure_ascii=False))
    elif a.cmd=="recall":
        res=recall(con,a.subject,a.query,a.limit)
        print(json.dumps(res,ensure_ascii=False,indent=1) if res else "查不到")
    elif a.cmd=="add":
        mid=add(con,{"subject_id":a.subject,"subject_name":a.name,"text":a.text,"tags":a.tags,
          "importance":a.importance,"event_date":a.event_date,"source_kind":a.source})
        print(json.dumps({"id":mid},ensure_ascii=False))
    elif a.cmd=="list":
        if a.subject:
            rows=con.execute("SELECT id,subject_id,subject_name,text,importance,source_kind,created_at FROM memories WHERE status='active' AND subject_id=? ORDER BY importance DESC, id DESC LIMIT ?",(a.subject,a.limit)).fetchall()
        else:
            rows=con.execute("SELECT id,subject_id,subject_name,text,importance,source_kind,created_at FROM memories WHERE status='active' ORDER BY importance DESC, id DESC LIMIT ?",(a.limit,)).fetchall()
        for r in rows:
            print(f"#{r['id']} [{r['subject_name'] or r['subject_id']}] {r['text']} (重要度{r['importance']:.2f})")
        if not rows: print("沒有記憶")
    else:
        print(con.execute("SELECT count(*) FROM memories").fetchone()[0])

if __name__=="__main__": main()
