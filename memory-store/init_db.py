#!/usr/bin/env python3
"""Create an empty memory-store DB from schema.sql.

Usage: python3 init_db.py [path/to/memories.db]
Default path: $MEMORY_STORE_DB or memories.db next to this file.
Refuses to overwrite a non-empty existing DB.
"""
import os
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent


def main():
    db = Path(sys.argv[1] if len(sys.argv) > 1
              else os.environ.get("MEMORY_STORE_DB") or HERE / "memories.db")
    if db.exists() and db.stat().st_size > 0:
        print(f"refusing to overwrite existing {db}")
        return 1
    con = sqlite3.connect(db)
    con.executescript((HERE / "schema.sql").read_text())
    con.commit()
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table') "
        "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts_%' "
        "ORDER BY name")]
    print(f"created {db} tables={tables}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
