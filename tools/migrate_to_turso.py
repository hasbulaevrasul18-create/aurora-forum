"""Verified, non-destructive SQLite -> Turso migration.

IMPORTANT: target must be a NEW/EMPTY Turso database. This script refuses to
merge into a populated target. It makes a consistent local SQLite backup,
copies schema objects and rows, then verifies every table by count + SHA-256
fingerprint before reporting success. It never switches the bot backend.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config  # loads .env using the project's existing configuration loader
from turso_backend import connect


def qident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def normalize(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"blob_hex": bytes(value).hex()}
    if isinstance(value, float):
        return {"float": repr(value)}
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return {"type": type(value).__name__, "value": str(value)}


def digest_local(conn: sqlite3.Connection, table: str, columns: list[str]):
    names = ",".join(qident(c) for c in columns)
    order = " ORDER BY " + names if columns else ""
    cur = conn.execute(f"SELECT {names} FROM {qident(table)}{order}")
    h = hashlib.sha256()
    count = 0
    for row in cur:
        h.update(json.dumps([normalize(v) for v in row], ensure_ascii=False,
                            separators=(",", ":"), sort_keys=True).encode("utf-8"))
        h.update(b"\\n")
        count += 1
    return count, h.hexdigest()


async def digest_remote(client, table: str, columns: list[str]):
    names = ",".join(qident(c) for c in columns)
    order = " ORDER BY " + names if columns else ""
    h = hashlib.sha256()
    count = 0
    while True:
        cur = await client.execute(
            f"SELECT {names} FROM {qident(table)}{order} LIMIT 500 OFFSET {count}"
        )
        batch = await cur.fetchall()
        if not batch:
            break
        for row in batch:
            values = [row[c] for c in columns]
            h.update(json.dumps([normalize(v) for v in values], ensure_ascii=False,
                                separators=(",", ":"), sort_keys=True).encode("utf-8"))
            h.update(b"\\n")
            count += 1
        if len(batch) < 500:
            break
    return count, h.hexdigest()


async def main():
    src = Path(os.getenv("DB_PATH", config.DB_PATH)).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"SQLite DB not found: {src}")

    backup = src.with_suffix(src.suffix + f".pre_turso_{int(time.time())}.backup")
    source = sqlite3.connect(str(src))
    backup_conn = sqlite3.connect(str(backup))
    source.backup(backup_conn)
    backup_conn.close()
    source.close()

    source = sqlite3.connect(str(backup))
    source.row_factory = sqlite3.Row
    client = await connect()
    report = {
        "source": str(src),
        "backup": str(backup),
        "started_at": int(time.time()),
        "target_policy": "must_be_empty",
        "destructive_remote_ops": False,
        "tables": [],
        "schema_objects": [],
        "all_counts_match": False,
        "all_hashes_match": False,
        "success": False,
    }
    try:
        existing = await client.execute(
            "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
            "AND type IN ('table','view','index','trigger')"
        )
        existing_objects = await existing.fetchall()
        if existing_objects:
            names = [f"{r['type']}:{r['name']}" for r in existing_objects]
            raise RuntimeError(
                "Целевая Turso БД не пустая. Миграция остановлена без изменений. "
                "Создайте отдельную пустую staging-базу. Найдено: " + ", ".join(names[:20])
            )

        objects = source.execute(
            "SELECT type,name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' "
            "AND type IN ('table','index','view','trigger') "
            "AND sql IS NOT NULL "
            "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'view' THEN 1 "
            "WHEN 'index' THEN 2 ELSE 3 END, name"
        ).fetchall()

        tables = [r for r in objects if r["type"] == "table"]
        other_objects = [r for r in objects if r["type"] != "table"]

        # Preserve original CREATE TABLE statements, including constraints,
        # defaults, UNIQUE clauses, AUTOINCREMENT and foreign keys.
        for obj in tables:
            await client.execute(obj["sql"])
            report["schema_objects"].append({"type": obj["type"], "name": obj["name"]})

        # Copy rows in bounded batches to avoid loading large tables in memory.
        for obj in tables:
            table = obj["name"]
            info = source.execute(f"PRAGMA table_info({qident(table)})").fetchall()
            columns = [r["name"] for r in info]
            if not columns:
                raise RuntimeError(f"У таблицы {table!r} не найдены столбцы")
            col_sql = ",".join(qident(c) for c in columns)
            marks = ",".join("?" for _ in columns)
            insert_sql = f"INSERT INTO {qident(table)} ({col_sql}) VALUES ({marks})"
            cursor = source.execute(f"SELECT {col_sql} FROM {qident(table)}")
            while True:
                batch = cursor.fetchmany(250)
                if not batch:
                    break
                await client.execute("BEGIN")
                try:
                    await client.executemany(insert_sql, [tuple(row[c] for c in columns) for row in batch])
                    await client.execute("COMMIT")
                except Exception:
                    await client.execute("ROLLBACK")
                    raise

        # Restore secondary schema objects after data copy.
        for obj in other_objects:
            await client.execute(obj["sql"])
            report["schema_objects"].append({"type": obj["type"], "name": obj["name"]})

        all_counts = True
        all_hashes = True
        for obj in tables:
            table = obj["name"]
            info = source.execute(f"PRAGMA table_info({qident(table)})").fetchall()
            columns = [r["name"] for r in info]
            local_count, local_hash = digest_local(source, table, columns)
            remote_count, remote_hash = await digest_remote(client, table, columns)
            counts_match = local_count == remote_count
            hashes_match = local_hash == remote_hash
            all_counts &= counts_match
            all_hashes &= hashes_match
            item = {
                "table": table,
                "source_rows": local_count,
                "remote_rows": remote_count,
                "count_matches": counts_match,
                "source_sha256": local_hash,
                "remote_sha256": remote_hash,
                "content_matches": hashes_match,
            }
            report["tables"].append(item)
            print(f"{table}: rows {local_count}/{remote_count}; content {'OK' if hashes_match else 'MISMATCH'}")

        report["all_counts_match"] = bool(all_counts)
        report["all_hashes_match"] = bool(all_hashes)
        report["success"] = bool(all_counts and all_hashes)
        report["finished_at"] = int(time.time())
        out = src.parent / "turso_migration_report.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\\nОтчёт: {out}")
        print(f"Резервная копия SQLite: {backup}")
        if not report["success"]:
            raise RuntimeError("Проверка количества или SHA-256 содержимого таблиц не прошла")
        print("Миграция и проверка данных завершены. Бот НЕ переключён на Turso.")
        print("Перед переключением нужны smoke-тесты приложения на отдельном окружении.")
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["finished_at"] = int(time.time())
        out = src.parent / "turso_migration_report.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    finally:
        await client.close()
        source.close()


if __name__ == "__main__":
    asyncio.run(main())
