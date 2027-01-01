"""Проверка подключения к базе (Turso / SQLite) — без запуска бота.

    python tools/turso_check_v18.py

Читает .env (BOT_TOKEN не нужен), нормализует TURSO_DATABASE_URL, делает SELECT 1,
показывает версию SQLite и число таблиц. Код выхода 0 — база доступна.
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: F401  (загружает .env)
import turso_connect


async def main() -> int:
    turso_connect.sanitize_env()
    print("Цель подключения:", turso_connect.describe_target())
    url = turso_connect.normalize_url(os.getenv("TURSO_DATABASE_URL", ""))
    print("Нормализованный URL:", url or "—")
    if (os.getenv("DATABASE_BACKEND", "sqlite").strip().lower() == "turso") and not url:
        print("❌ DATABASE_BACKEND=turso, но TURSO_DATABASE_URL пуст")
        return 2
    if not url:
        print("ℹ️  Бэкенд SQLite — проверяю локальный файл", os.getenv("DB_PATH", "aurora.db"))
        import aiosqlite

        conn = await aiosqlite.connect(os.getenv("DB_PATH", "aurora.db"))
        try:
            cur = await conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'")
            (n,) = await cur.fetchone()
            print(f"✅ SQLite доступен, таблиц: {n}")
            return 0
        finally:
            await conn.close()
    res = await turso_connect.run_healthcheck()
    print("Результат:", res)
    if res.get("ok"):
        print(f"✅ Turso доступен · SQLite {res.get('sqlite_version')} · таблиц: {res.get('tables')}")
        return 0
    print("❌ Не удалось подключиться:", res.get("error"))
    print("Проверь TURSO_DATABASE_URL (формат libsql://…), TURSO_AUTH_TOKEN и доступ в сеть.")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
