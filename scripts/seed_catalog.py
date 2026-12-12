#!/usr/bin/env python3
"""Seed public catalogue tables on ephemeral hosts. No user data."""
import gzip
import pathlib
import sqlite3
import sys

root = pathlib.Path(__file__).resolve().parent.parent
seed_gz = root / "data_seed" / "catalog_seed.db.gz"
db_path = root / "data" / "fantasy.db"
if not seed_gz.exists():
    sys.exit(0)
db_path.parent.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(root))
from app import db as dbmod

conn = dbmod.connect(db_path)
try:
    count = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
except sqlite3.Error:
    count = 0
if count:
    print(f"catalogue already seeded: {count} assets")
    raise SystemExit(0)
seed_path = root / "data_seed" / "catalog_seed.db"
with gzip.open(seed_gz, "rb") as src, open(seed_path, "wb") as dst:
    dst.write(src.read())
conn.execute("ATTACH DATABASE ? AS seed", (str(seed_path),))
for table in ("assets", "catalog_prices"):
    cols = [r[1] for r in conn.execute(f"PRAGMA seed.table_info({table})")]
    conn.execute(
        f"INSERT OR IGNORE INTO {table} ({','.join(cols)}) "
        f"SELECT {','.join(cols)} FROM seed.{table}"
    )
conn.commit()
print("catalogue seeded:", conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0], "assets")
conn.close()
seed_path.unlink(missing_ok=True)
