"""Offline restore helper. Stop the bot before running this script."""
import argparse
import gzip
import shutil
import sqlite3
import time
from pathlib import Path

p=argparse.ArgumentParser(description="Restore a .db or .db.gz backup after stopping Aurora Bot")
p.add_argument("backup", help="Path to backup .db or .db.gz")
p.add_argument("database", help="Target SQLite database path (DB_PATH)")
a=p.parse_args()
src=Path(a.backup).resolve(); dst=Path(a.database).resolve()
if not src.is_file(): raise SystemExit(f"Backup not found: {src}")
dst.parent.mkdir(parents=True,exist_ok=True)
tmp=dst.with_suffix(dst.suffix+".restore_tmp")
if src.suffix==".gz":
    with gzip.open(src,"rb") as f, open(tmp,"wb") as out: shutil.copyfileobj(f,out)
else:
    shutil.copy2(src,tmp)
con=sqlite3.connect(str(tmp))
try:
    result=con.execute("PRAGMA integrity_check").fetchone()[0]
    if result!="ok": raise SystemExit(f"Backup integrity check failed: {result}")
finally: con.close()
if dst.exists():
    old=dst.with_name(dst.name+f".before_restore_{int(time.time())}")
    old_con=sqlite3.connect(str(old))
    current=sqlite3.connect(str(dst))
    try:
        current.backup(old_con)
        current.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        old_con.close(); current.close()
    print("Current DB preserved as:",old)
    # Keep any sidecar files as separate backups instead of allowing an old WAL
    # to be replayed against the restored database.
    for suffix in ("-wal", "-shm"):
        side=Path(str(dst)+suffix)
        if side.exists():
            side_backup=Path(str(old)+suffix)
            side.replace(side_backup)
tmp.replace(dst)
print("Restored:",dst)
print("Start the bot and verify profiles, balances, payments and latest transactions before removing the preserved DB.")
