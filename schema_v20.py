"""v20 «ИИ-собеседник» — схема базы (только CREATE TABLE IF NOT EXISTS).

Таблицы:
  ai_settings — режим ответов и персона по каждому чату;
  ai_memory   — контекст диалога (последние сообщения), чистится по TTL;
  ai_usage    — расход запросов: кто, сколько, когда (для лимитов и статистики);
  ai_log      — журнал ответов (для владельца: что спрашивали);
  ai_quota    — дневные квоты ИИ: на чат и общая, плюс докупленные запросы;
  ai_config   — живые настройки ИИ: выключатели, права чатов, лимиты и цена пакета.
"""

from __future__ import annotations

import logging

from db import db

log = logging.getLogger("aurelian.schema_v20")

TABLES: list[str] = [
    """CREATE TABLE IF NOT EXISTS ai_settings (
        chat_id INTEGER PRIMARY KEY,
        mode TEXT DEFAULT 'mention',
        persona TEXT DEFAULT '',
        lang TEXT DEFAULT 'ru',
        max_len INTEGER DEFAULT 900,
        cooldown INTEGER DEFAULT 6,
        updated_at INTEGER DEFAULT 0,
        updated_by INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS ai_memory (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        user_id INTEGER DEFAULT 0,
        role TEXT NOT NULL,
        text TEXT NOT NULL,
        ts INTEGER DEFAULT 0
    )""",
    """CREATE INDEX IF NOT EXISTS idx_ai_memory_chat ON ai_memory (chat_id, ts)""",
    # v25: настройки ИИ (ключ-значение): выключатели, права чатов, цены
    """CREATE TABLE IF NOT EXISTS ai_config (
        key TEXT PRIMARY KEY,
        value TEXT DEFAULT '',
        updated_at INTEGER DEFAULT 0
    )""",
    # v24: дневные квоты ИИ и докупленные запросы
    """CREATE TABLE IF NOT EXISTS ai_quota (
        key TEXT PRIMARY KEY,
        daily INTEGER DEFAULT -1,
        extra INTEGER DEFAULT 0,
        used INTEGER DEFAULT 0,
        day TEXT DEFAULT '',
        offered TEXT DEFAULT '',
        updated_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS ai_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER DEFAULT 0,
        user_id INTEGER NOT NULL,
        tokens INTEGER DEFAULT 0,
        ok INTEGER DEFAULT 1,
        created_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS ai_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER DEFAULT 0,
        user_id INTEGER DEFAULT 0,
        question TEXT DEFAULT '',
        answer TEXT DEFAULT '',
        model TEXT DEFAULT '',
        ms INTEGER DEFAULT 0,
        created_at INTEGER DEFAULT 0
    )""",
]


# Мягкие миграции: добавляем колонки, которых могло не быть в старых базах.
# Ошибка «duplicate column» игнорируется — это нормально.
MIGRATIONS: list[str] = [
    "ALTER TABLE ai_settings ADD COLUMN mood TEXT DEFAULT ''",
    "ALTER TABLE ai_settings ADD COLUMN ai_on INTEGER DEFAULT 1",  # 0 = только локальный движок
]


async def ensure_schema_v20() -> None:
    for sql in TABLES:
        try:
            await db.conn.execute(sql)
        except Exception as exc:  # noqa: BLE001 - одна таблица не должна ронять старт
            log.warning("Таблица v20 не создана: %s", exc)
    for sql in MIGRATIONS:
        try:
            await db.conn.execute(sql)
        except Exception:  # noqa: BLE001 - колонка уже есть
            pass
    await db.conn.commit()
    log.info("Схема v20 «ИИ-собеседник» готова")
