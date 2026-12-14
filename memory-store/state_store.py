#!/usr/bin/env python3
"""Growth layer + relations/emotion + open loops + recent phrases.

Reusable template (copied from the ATRI memory system, de-personalized).
Same SQLite DB as memories. Scripts compute numbers; the model judges events.
See README.md.

Config (env or CLI):
  MEMORY_STORE_DB   path to memories.db (default: memories.db next to this file)
  BOT_SELF_SUBJECT  subject_id for the bot itself (default: "SELF")
  BOT_OWNER_SUBJECT subject_id of the bot's owner (default: unset = no owner;
                    owner growth entries count double and skip the daily cap)
  --db PATH         overrides MEMORY_STORE_DB for one run
"""
import argparse, json, math, os, sqlite3, sys
from datetime import datetime, timezone, date
from pathlib import Path
DB=Path(os.environ.get("MEMORY_STORE_DB") or Path(__file__).with_name("memories.db"))
SELF=os.environ.get("BOT_SELF_SUBJECT","SELF")
OWNER=os.environ.get("BOT_OWNER_SUBJECT","")
HALF_LIFE={"開心":6,"擔心":12,"難過":24,"生氣":24,"好奇":4,"疲憊":12}  # hours
EVENTS={"夸奖":{"開心":8,"trust":1.5,"intimacy":1},"亲昵":{"開心":6,"trust":1,"intimacy":2},
"安抚":{"擔心":-8,"難過":-8,"trust":2},"道歉":{"生氣":-15,"trust":1},
"解释":{"生氣":-8,"擔心":-5,"trust":1.5},"撒娇":{"開心":5,"intimacy":1.5},
"分享":{"好奇":6,"trust":1,"intimacy":1},"冷落":{"難過":6,"trust":-1},
"责怪":{"生氣":10,"難過":5,"trust":-3},"承諾兌現":{"開心":6,"trust":4},
"失信":{"難過":10,"生氣":6,"trust":-8},
"閒聊":{"好奇":1,"開心":1},"問候":{"開心":2,"intimacy":0.3}}
def now(): return datetime.now(timezone.utc)
def connect(db=None):
    con=sqlite3.connect(db or DB); con.row_factory=sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS growth(id INTEGER PRIMARY KEY,created_at TEXT,updated_at TEXT,
      subject_id TEXT,kind TEXT,text TEXT,evidence TEXT,source_ref TEXT,confidence TEXT,
      seen_count INTEGER DEFAULT 1,first_seen TEXT,last_seen TEXT,status TEXT DEFAULT 'candidate');
    CREATE TABLE IF NOT EXISTS growth_snapshots(id INTEGER PRIMARY KEY,taken_at TEXT,label TEXT,content_json TEXT);
    CREATE TABLE IF NOT EXISTS relations(subject_id TEXT PRIMARY KEY,trust_score REAL DEFAULT 50,
      trust_tier TEXT,intimacy REAL DEFAULT 20,mood_json TEXT DEFAULT '{}',anger_json TEXT DEFAULT '{}',
      milestones_json TEXT DEFAULT '[]',promises_json TEXT DEFAULT '[]',updated_at TEXT);
    CREATE TABLE IF NOT EXISTS relation_events(id INTEGER PRIMARY KEY,at TEXT,subject_id TEXT,
      kind TEXT,delta_json TEXT,reason TEXT,source_ref TEXT);
    CREATE TABLE IF NOT EXISTS open_loops(id INTEGER PRIMARY KEY,subject_id TEXT,text TEXT,
      created_at TEXT,due_hint TEXT,status TEXT DEFAULT 'open',last_asked_at TEXT,asked_count INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS recent_phrases(id INTEGER PRIMARY KEY,at TEXT,subject_id TEXT,opener TEXT,catchphrase_used TEXT);
    CREATE TABLE IF NOT EXISTS consistency_checks(id INTEGER PRIMARY KEY,at TEXT,answers_json TEXT,verdict TEXT);
    """); return con
def tier(s): return "交心" if s>=85 else "親近" if s>=70 else "平常" if s>=50 else "收著" if s>=35 else "存疑" if s>=20 else "不信"
def decay(mood, updated_at):
    if not updated_at: return mood
    dt=datetime.fromisoformat(updated_at)
    if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
    hrs=(now()-dt).total_seconds()/3600
    return {k:round(v*0.5**(hrs/HALF_LIFE.get(k,12)),2) for k,v in mood.items()}
def get_state(con,sid):
    r=con.execute("SELECT * FROM relations WHERE subject_id=?",(sid,)).fetchone()
    if not r: return {"subject_id":sid,"trust_score":50,"trust_tier":tier(50),"intimacy":20,"mood":{},"new":True}
    d=dict(r); d["mood"]=decay(json.loads(d.pop("mood_json") or "{}"),d["updated_at"])
    d["anger"]=json.loads(d.pop("anger_json") or "{}")
    for k in ("milestones_json","promises_json"): d[k[:-5]]=json.loads(d.pop(k) or "[]")
    return d
def note_event(con,sid,kind,reason="",source_ref=""):
    if kind not in EVENTS: return {"error":f"unknown event {kind}"}
    st=get_state(con,sid)
    # anti-farm: same kind within 10 min diminishing; daily positive cap
    recent=con.execute(
        "SELECT count(*) FROM relation_events WHERE subject_id=? AND kind=? AND datetime(at)>=datetime('now','-10 minutes')",(sid,kind)).fetchone()[0]
    factor=1/(1+recent)
    today_pos=con.execute("SELECT count(*) FROM relation_events WHERE subject_id=? AND date(at)=date('now') AND kind IN ('夸奖','亲昵','撒娇','分享')",(sid,)).fetchone()[0]
    delta=dict(EVENTS[kind]); mood=dict(st["mood"]); trust=st["trust_score"]; intimacy=st["intimacy"]
    applied={}
    for k,v in delta.items():
        gain=v*factor
        if v>0 and today_pos>=20 and k in ("trust","intimacy"): gain=0
        if k=="trust":
            if gain>0: gain*= (100-trust)/100  # harder as it grows
            trust=max(0,min(100,trust+gain))
        elif k=="intimacy":
            if gain>0: gain*= (100-intimacy)/100
            intimacy=max(0,min(100,intimacy+gain))
        else:
            mood[k]=max(0,min(100,mood.get(k,0)+gain))
        applied[k]=round(gain,2)
    con.execute("""INSERT INTO relations(subject_id,trust_score,trust_tier,intimacy,mood_json,updated_at)
      VALUES(?,?,?,?,?,?) ON CONFLICT(subject_id) DO UPDATE SET trust_score=excluded.trust_score,
      trust_tier=excluded.trust_tier,intimacy=excluded.intimacy,mood_json=excluded.mood_json,updated_at=excluded.updated_at""",
      (sid,round(trust,2),tier(trust),round(intimacy,2),json.dumps(mood,ensure_ascii=False),now().isoformat()))
    con.execute("INSERT INTO relation_events(at,subject_id,kind,delta_json,reason,source_ref) VALUES(?,?,?,?,?,?)",
      (now().isoformat(),sid,kind,json.dumps(applied,ensure_ascii=False),reason,source_ref))
    con.commit(); return {"applied":applied,"state":get_state(con,sid)}
def growth_add(con,sid,kind,text,evidence="",source_ref="",confidence="medium"):
    today=date.today().isoformat()
    if sid!=SELF and not (OWNER and sid==OWNER):
        n=con.execute("SELECT count(*) FROM growth WHERE subject_id=? AND date(created_at)=?",(sid,today)).fetchone()[0]
        if n>=3: return {"error":"daily growth cap for this subject"}
    row=con.execute("SELECT * FROM growth WHERE subject_id=? AND kind=? AND text=? AND status IN ('candidate','active')",(sid,kind,text)).fetchone()
    inc=2 if (OWNER and sid==OWNER) else 1
    if row:
        seen=row["seen_count"]+inc
        cross_day = row["first_seen"][:10]!=today
        status="active" if seen>=2 and cross_day else row["status"]
        con.execute("UPDATE growth SET seen_count=?,last_seen=?,updated_at=?,status=? WHERE id=?",(seen,now().isoformat(),now().isoformat(),status,row["id"]))
        con.commit(); return {"id":row["id"],"seen_count":seen,"status":status}
    cur=con.execute("""INSERT INTO growth(created_at,updated_at,subject_id,kind,text,evidence,source_ref,confidence,seen_count,first_seen,last_seen)
      VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(now().isoformat(),now().isoformat(),sid,kind,text,evidence,source_ref,confidence,inc,now().isoformat(),now().isoformat()))
    con.commit(); return {"id":cur.lastrowid,"seen_count":inc,"status":"candidate"}
def snapshot(con,label="weekly"):
    rows=[dict(r) for r in con.execute("SELECT * FROM growth WHERE status IN ('candidate','active')")]
    cur=con.execute("INSERT INTO growth_snapshots(taken_at,label,content_json) VALUES(?,?,?)",
        (now().isoformat(),label,json.dumps(rows,ensure_ascii=False)))
    con.execute("DELETE FROM growth_snapshots WHERE id NOT IN (SELECT id FROM growth_snapshots ORDER BY id DESC LIMIT 12)")
    con.commit(); return {"snapshot_id":cur.lastrowid,"items":len(rows)}
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--db",default=None,help="path to memories.db (overrides MEMORY_STORE_DB)")
    s=ap.add_subparsers(dest="cmd",required=True)
    for name in ("state","growth-list","loops"):
        p=s.add_parser(name); p.add_argument("--subject",required=True)
    p=s.add_parser("note-event"); p.add_argument("--subject",required=True); p.add_argument("--kind",required=True); p.add_argument("--reason",default=""); p.add_argument("--source-ref",default="")
    p=s.add_parser("growth-add"); p.add_argument("--subject",required=True); p.add_argument("--kind",required=True); p.add_argument("--text",required=True); p.add_argument("--evidence",default=""); p.add_argument("--source-ref",default="")
    p=s.add_parser("loop-add"); p.add_argument("--subject",required=True); p.add_argument("--text",required=True); p.add_argument("--due-hint",default="")
    p=s.add_parser("phrase-add"); p.add_argument("--subject",required=True); p.add_argument("--opener",default=""); p.add_argument("--catchphrase",default="")
    p=s.add_parser("snapshot"); p.add_argument("--label",default="weekly")
    a=ap.parse_args(); con=connect(a.db)
    if a.cmd=="state": out=get_state(con,a.subject)
    elif a.cmd=="note-event": out=note_event(con,a.subject,a.kind,a.reason,a.source_ref)
    elif a.cmd=="growth-add": out=growth_add(con,a.subject,a.kind,a.text,a.evidence,a.source_ref)
    elif a.cmd=="growth-list": out=[dict(r) for r in con.execute("SELECT * FROM growth WHERE subject_id IN (?,?) AND status='active'",(a.subject,SELF))]
    elif a.cmd=="loop-add":
        cur=con.execute("INSERT INTO open_loops(subject_id,text,created_at,due_hint) VALUES(?,?,?,?)",(a.subject,a.text,now().isoformat(),a.due_hint)); con.commit(); out={"id":cur.lastrowid}
    elif a.cmd=="loops": out=[dict(r) for r in con.execute("SELECT * FROM open_loops WHERE subject_id=? AND status='open' AND asked_count<2",(a.subject,))]
    elif a.cmd=="phrase-add":
        con.execute("INSERT INTO recent_phrases(at,subject_id,opener,catchphrase_used) VALUES(?,?,?,?)",(now().isoformat(),a.subject,a.opener,a.catchphrase)); con.commit(); out={"ok":True}
    elif a.cmd=="snapshot": out=snapshot(con,a.label)
    print(json.dumps(out,ensure_ascii=False,indent=1))


if __name__=="__main__": main()
