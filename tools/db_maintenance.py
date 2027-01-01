#!/usr/bin/env python3
"""Безопасное обслуживание локальной SQLite Aurora Bot.

Использование:
  python tools/db_maintenance.py check [путь-к-БД]
  python tools/db_maintenance.py backup [путь-к-БД] [папка-бэкапов]

Скрипт не удаляет и не изменяет исходную БД. Бэкап создаётся SQLite backup API.
"""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
import sys
from pathlib import Path


def check(path: Path) -> int:
    if not path.is_file():
        print(f"ОШИБКА: файл базы не найден: {path}")
        return 2
    try:
        with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as conn:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            tables = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
            users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] if _has_table(conn, "users") else 0
            profiles = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] if _has_table(conn, "profiles") else 0
        print(f"Integrity: {result}")
        print(f"Tables: {tables}; users: {users}; profiles: {profiles}")
        print(f"Size: {path.stat().st_size} bytes")
        return 0 if result == "ok" else 1
    except sqlite3.Error as exc:
        print(f"ОШИБКА SQLite: {exc}")
        return 1


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def backup(source: Path, folder: Path) -> int:
    if not source.is_file():
        print(f"ОШИБКА: файл базы не найден: {source}")
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = folder / f"aurora-{stamp}.sqlite3"
    temp = destination.with_suffix(".sqlite3.tmp")
    try:
        with sqlite3.connect(source) as src, sqlite3.connect(temp) as dst:
            src.backup(dst)
            integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise sqlite3.DatabaseError(f"Backup integrity check failed: {integrity}")
        os.replace(temp, destination)
        print(f"Бэкап создан: {destination} ({destination.stat().st_size} bytes)")
        return 0
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "check"
    db_path = Path(argv[2] if len(argv) > 2 else os.getenv("DB_PATH", "aurora.db"))
    if action == "check":
        return check(db_path)
    if action == "backup":
        folder = Path(argv[3] if len(argv) > 3 else "backups")
        return backup(db_path, folder)
    print("Команды: check [DB_PATH] | backup [DB_PATH] [BACKUP_DIR]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
