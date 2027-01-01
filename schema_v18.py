"""Схема v18 «Центр чатов» — ТОЛЬКО создание новых таблиц.

⚠️ Этот файл ничего не удаляет и не меняет: каждая таблица создаётся через
`CREATE TABLE IF NOT EXISTS`, поэтому существующая база (SQLite или Turso)
остаётся нетронутой, а новые системы просто получают своё место.

Таблицы:
  • bot_chats / chat_events        — реестр чатов: бот знает, ГДЕ он находится;
  • broadcasts / broadcast_targets — надёжная рассылка с очередью и докаткой;
  • guard_v2 / guard_words / guard_warns / guard_actions / guard_captcha
                                   — автоматическая защита на инлайн-кнопках;
  • purge_rules / chat_slow        — «удалять всё, что пишет человек» и медленный режим;
  • spam_jobs                      — .spam с ограничениями и автоудалением;
  • channels_v2 / channel_posts    — каналы, посты от имени бота и анонимно;
  • anon_alias                     — анонимные псевдонимы в чатах.
"""
from __future__ import annotations

import logging

from db import db

log = logging.getLogger("aurelian.schema_v18")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_chats (
    chat_id INTEGER PRIMARY KEY,
    title TEXT DEFAULT '',
    username TEXT DEFAULT '',
    chat_type TEXT DEFAULT 'group',
    is_member INTEGER DEFAULT 1,
    is_admin INTEGER DEFAULT 0,
    can_send INTEGER DEFAULT 1,
    can_delete INTEGER DEFAULT 0,
    can_pin INTEGER DEFAULT 0,
    can_invite INTEGER DEFAULT 0,
    can_restrict INTEGER DEFAULT 0,
    can_post INTEGER DEFAULT 1,
    joined_at INTEGER DEFAULT 0,
    last_seen INTEGER DEFAULT 0,
    last_verified INTEGER DEFAULT 0,
    source TEXT DEFAULT '',
    migrated_to INTEGER DEFAULT 0,
    broadcast_ok INTEGER DEFAULT 1,
    protect_ok INTEGER DEFAULT 1,
    anon_ok INTEGER DEFAULT 1,
    note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS chat_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    user_id INTEGER DEFAULT 0,
    details TEXT DEFAULT '',
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_events_chat ON chat_events(chat_id, ts);

CREATE TABLE IF NOT EXISTS broadcasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id INTEGER NOT NULL,
    kind TEXT DEFAULT 'chats',
    src_chat INTEGER DEFAULT 0,
    src_msg INTEGER DEFAULT 0,
    payload TEXT DEFAULT '',
    settings TEXT DEFAULT '',
    status TEXT DEFAULT 'draft',
    total INTEGER DEFAULT 0,
    sent INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    progress_chat INTEGER DEFAULT 0,
    progress_msg INTEGER DEFAULT 0,
    created_at INTEGER DEFAULT 0,
    started_at INTEGER DEFAULT 0,
    finished_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS broadcast_targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bid INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    kind TEXT DEFAULT 'chat',
    status TEXT DEFAULT 'pending',
    error TEXT DEFAULT '',
    ts INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_bc_targets_bid ON broadcast_targets(bid, status);

CREATE TABLE IF NOT EXISTS guard_v2 (
    chat_id INTEGER PRIMARY KEY,
    enabled INTEGER DEFAULT 0,
    preset TEXT DEFAULT 'normal',
    antiflood INTEGER DEFAULT 1,
    flood_limit INTEGER DEFAULT 6,
    flood_window INTEGER DEFAULT 10,
    antilink INTEGER DEFAULT 1,
    antimention INTEGER DEFAULT 0,
    mention_limit INTEGER DEFAULT 5,
    antisticker INTEGER DEFAULT 0,
    antigif INTEGER DEFAULT 0,
    antimedia INTEGER DEFAULT 0,
    antivoice INTEGER DEFAULT 0,
    antiforward INTEGER DEFAULT 0,
    antibot INTEGER DEFAULT 1,
    antimat INTEGER DEFAULT 0,
    anticaps INTEGER DEFAULT 0,
    caps_percent INTEGER DEFAULT 70,
    antispam_dup INTEGER DEFAULT 1,
    warn_limit INTEGER DEFAULT 3,
    mute_minutes INTEGER DEFAULT 60,
    action TEXT DEFAULT 'warn',
    captcha INTEGER DEFAULT 0,
    captcha_seconds INTEGER DEFAULT 120,
    raid_joins INTEGER DEFAULT 8,
    raid_window INTEGER DEFAULT 60,
    raid_lockdown INTEGER DEFAULT 15,
    night_mode INTEGER DEFAULT 0,
    night_from TEXT DEFAULT '23:00',
    night_to TEXT DEFAULT '07:00',
    slow_seconds INTEGER DEFAULT 0,
    welcome TEXT DEFAULT '',
    rules TEXT DEFAULT '',
    log_chat_id INTEGER DEFAULT 0,
    delete_service INTEGER DEFAULT 0,
    lockdown_until INTEGER DEFAULT 0,
    updated_by INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS guard_words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    word TEXT NOT NULL,
    kind TEXT DEFAULT 'stop',
    created_at INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_guard_words_unique ON guard_words(chat_id, word, kind);

CREATE TABLE IF NOT EXISTS guard_warns (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    warns INTEGER DEFAULT 0,
    last_at INTEGER DEFAULT 0,
    muted_until INTEGER DEFAULT 0,
    banned_until INTEGER DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS guard_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    user_id INTEGER DEFAULT 0,
    action TEXT NOT NULL,
    reason TEXT DEFAULT '',
    actor_id INTEGER DEFAULT 0,
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_guard_actions_chat ON guard_actions(chat_id, ts);

CREATE TABLE IF NOT EXISTS guard_captcha (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    until_ts INTEGER DEFAULT 0,
    msg_id INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending',
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS purge_rules (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    until_ts INTEGER DEFAULT 0,
    silent INTEGER DEFAULT 1,
    created_by INTEGER DEFAULT 0,
    created_at INTEGER DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS chat_slow (
    chat_id INTEGER PRIMARY KEY,
    seconds INTEGER DEFAULT 0,
    enabled INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS spam_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    actor_id INTEGER NOT NULL,
    text TEXT DEFAULT '',
    total INTEGER DEFAULT 0,
    sent INTEGER DEFAULT 0,
    delay REAL DEFAULT 0.6,
    ttl INTEGER DEFAULT 90,
    status TEXT DEFAULT 'running',
    created_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS channels_v2 (
    chat_id INTEGER PRIMARY KEY,
    title TEXT DEFAULT '',
    username TEXT DEFAULT '',
    mode TEXT DEFAULT 'bot',
    sign TEXT DEFAULT '',
    buttons TEXT DEFAULT '',
    can_post INTEGER DEFAULT 0,
    added_by INTEGER DEFAULT 0,
    added_at INTEGER DEFAULT 0,
    last_check INTEGER DEFAULT 0,
    last_error TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channel_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER NOT NULL,
    actor_id INTEGER DEFAULT 0,
    src_chat INTEGER DEFAULT 0,
    src_msg INTEGER DEFAULT 0,
    mode TEXT DEFAULT 'bot',
    sign TEXT DEFAULT '',
    tg_msg_id INTEGER DEFAULT 0,
    status TEXT DEFAULT 'sent',
    error TEXT DEFAULT '',
    scheduled_at INTEGER DEFAULT 0,
    created_at INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_channel_posts_ch ON channel_posts(channel_id, id);

CREATE TABLE IF NOT EXISTS anon_alias (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    alias TEXT DEFAULT 'Аноним',
    created_at INTEGER DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);
"""


async def ensure_schema_v18() -> None:
    """Создаёт таблицы v18. Безопасно вызывать сколько угодно раз."""
    if db.conn is None:            # база ещё не открыта — не наша вина, но и не молчим
        raise RuntimeError("schema_v18: db.conn is None (сначала await db.init())")
    await db.conn.executescript(SCHEMA)
    try:
        await db.conn.commit()
    except Exception:  # noqa: BLE001 — у Turso-адаптера commit вне транзакции ничего не делает
        pass
    log.info("Схема v18 «Центр чатов» готова")


async def seed_registry_from_known_chats() -> int:
    """Подтягивает старую таблицу known_chats в новый реестр bot_chats.

    Ничего не удаляем: known_chats остаётся как была, мы только копируем записи.
    """
    moved = 0
    try:
        async with db.conn.execute("SELECT chat_id, title, type FROM known_chats") as cur:
            rows = await cur.fetchall()
    except Exception:  # noqa: BLE001
        return 0
    for r in rows:
        try:
            await db.conn.execute(
                "INSERT OR IGNORE INTO bot_chats (chat_id, title, chat_type, is_member, last_seen, source) "
                "VALUES (?,?,?,1,?, 'known_chats')",
                (r["chat_id"], r["title"] or "", r["type"] or "group", 0),
            )
            moved += 1
        except Exception:  # noqa: BLE001
            continue
    try:
        await db.conn.commit()
    except Exception:  # noqa: BLE001
        pass
    if moved:
        log.info("В реестр чатов перенесено из known_chats: %s", moved)
    return moved


async def table_counts() -> dict:
    """Диагностика: сколько записей в новых таблицах."""
    out = {}
    for t in ("bot_chats", "broadcasts", "broadcast_targets", "guard_v2", "guard_actions",
              "purge_rules", "spam_jobs", "channels_v2", "channel_posts"):
        try:
            async with db.conn.execute(f"SELECT COUNT(*) AS n FROM {t}") as cur:
                row = await cur.fetchone()
            out[t] = int(row["n"])
        except Exception as exc:  # noqa: BLE001
            out[t] = f"err: {exc}"
    return out
