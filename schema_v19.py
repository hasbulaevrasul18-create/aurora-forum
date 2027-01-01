"""v19 «Пакет идей» — схема базы (только CREATE TABLE IF NOT EXISTS).

Ничего из существующего не меняет: добавляет новые таблицы для модулей
money_v19 (приоритет рассылки, реклама, закреп, темы), guard_plus_v19
(заявки, антифрод, тихий час, умный антиспам, репутация),
broadcast_plus_v19 (отложка, сегменты, авто-репост, статистика кнопок),
games_v19 (колесо с джекпотом, квесты, дуэли, кейсы),
util_v19 (/status, снимки базы, приветствия, inline, жалобы).
"""

from __future__ import annotations

import logging

from db import db

log = logging.getLogger("aurelian.schema_v19")

TABLES: list[str] = [
    # ───── деньги и рассылка ─────
    """CREATE TABLE IF NOT EXISTS chat_priority (
        chat_id INTEGER PRIMARY KEY,
        until_ts INTEGER DEFAULT 0,
        bought_by INTEGER DEFAULT 0,
        paid INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS chat_ads_off (
        chat_id INTEGER PRIMARY KEY,
        off_until INTEGER DEFAULT 0,
        bought_by INTEGER DEFAULT 0,
        paid INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS ads_campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT NOT NULL,
        url TEXT DEFAULT '',
        price INTEGER DEFAULT 0,
        status TEXT DEFAULT 'on',
        created_by INTEGER DEFAULT 0,
        created_at INTEGER DEFAULT 0,
        sent INTEGER DEFAULT 0,
        clicks INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS pin_bids (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        coins INTEGER DEFAULT 0,
        text TEXT DEFAULT '',
        status TEXT DEFAULT 'active',
        created_at INTEGER DEFAULT 0
    )""",
    # ───── защита ─────
    """CREATE TABLE IF NOT EXISTS gate_settings (
        chat_id INTEGER PRIMARY KEY,
        enabled INTEGER DEFAULT 0,
        mode TEXT DEFAULT 'captcha',
        question TEXT DEFAULT '',
        answer TEXT DEFAULT '',
        timeout INTEGER DEFAULT 300,
        auto_decline INTEGER DEFAULT 1,
        created_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS gate_pending (
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        until_ts INTEGER DEFAULT 0,
        msg_id INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pending',
        PRIMARY KEY (chat_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS invite_stats (
        chat_id INTEGER NOT NULL,
        link TEXT NOT NULL,
        joins INTEGER DEFAULT 0,
        window_start INTEGER DEFAULT 0,
        status TEXT DEFAULT 'ok',
        PRIMARY KEY (chat_id, link)
    )""",
    """CREATE TABLE IF NOT EXISTS join_links (
        chat_id INTEGER PRIMARY KEY,
        limit_per_10m INTEGER DEFAULT 20,
        autokick INTEGER DEFAULT 1,
        enabled INTEGER DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS night_mode (
        chat_id INTEGER PRIMARY KEY,
        enabled INTEGER DEFAULT 0,
        start_hour INTEGER DEFAULT 23,
        end_hour INTEGER DEFAULT 7,
        tz_offset INTEGER DEFAULT 3,
        silence_voice INTEGER DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS smart_spam (
        chat_id INTEGER PRIMARY KEY,
        enabled INTEGER DEFAULT 1,
        emoji_limit INTEGER DEFAULT 25,
        repeat_limit INTEGER DEFAULT 3,
        scam_words TEXT DEFAULT '',
        action TEXT DEFAULT 'delete'
    )""",
    """CREATE TABLE IF NOT EXISTS reputation (
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        points INTEGER DEFAULT 0,
        warns INTEGER DEFAULT 0,
        muted_until INTEGER DEFAULT 0,
        banned INTEGER DEFAULT 0,
        updated_at INTEGER DEFAULT 0,
        PRIMARY KEY (chat_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS rep_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        admin_id INTEGER DEFAULT 0,
        delta INTEGER DEFAULT 0,
        reason TEXT DEFAULT '',
        created_at INTEGER DEFAULT 0
    )""",
    # ───── расширенная рассылка ─────
    """CREATE TABLE IF NOT EXISTS scheduled_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_at INTEGER NOT NULL,
        src_chat INTEGER NOT NULL,
        src_msg INTEGER NOT NULL,
        target TEXT DEFAULT 'chats',
        status TEXT DEFAULT 'pending',
        created_by INTEGER DEFAULT 0,
        created_at INTEGER DEFAULT 0,
        sent INTEGER DEFAULT 0,
        failed INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS auto_repost (
        channel_id INTEGER PRIMARY KEY,
        enabled INTEGER DEFAULT 1,
        target TEXT DEFAULT 'chats',
        delay INTEGER DEFAULT 0,
        created_at INTEGER DEFAULT 0,
        sent INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS click_stats (
        token TEXT PRIMARY KEY,
        label TEXT DEFAULT '',
        url TEXT DEFAULT '',
        clicks INTEGER DEFAULT 0,
        created_at INTEGER DEFAULT 0
    )""",
    # ───── игры ─────
    """CREATE TABLE IF NOT EXISTS jackpot (
        id INTEGER PRIMARY KEY,
        pool INTEGER DEFAULT 0,
        last_winner INTEGER DEFAULT 0,
        last_win INTEGER DEFAULT 0,
        dropped_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS wheel_spins (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        bet INTEGER DEFAULT 0,
        mult REAL DEFAULT 0,
        payout INTEGER DEFAULT 0,
        created_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS quests_progress (
        user_id INTEGER NOT NULL,
        day TEXT NOT NULL,
        task TEXT NOT NULL,
        done INTEGER DEFAULT 0,
        claimed INTEGER DEFAULT 0,
        updated_at INTEGER DEFAULT 0,
        PRIMARY KEY (user_id, day, task)
    )""",
    """CREATE TABLE IF NOT EXISTS battles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        challenger INTEGER NOT NULL,
        opponent INTEGER NOT NULL,
        bet INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pending',
        created_at INTEGER DEFAULT 0,
        finished_at INTEGER DEFAULT 0,
        winner INTEGER DEFAULT 0
    )""",
    # ───── утилиты ─────
    """CREATE TABLE IF NOT EXISTS greetings (
        chat_id INTEGER PRIMARY KEY,
        enabled INTEGER DEFAULT 1,
        text TEXT DEFAULT '',
        buttons TEXT DEFAULT '[]',
        image TEXT DEFAULT '',
        updated_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        target_id INTEGER DEFAULT 0,
        msg_id INTEGER DEFAULT 0,
        reason TEXT DEFAULT '',
        status TEXT DEFAULT 'new',
        created_at INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS snapshot_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tables INTEGER DEFAULT 0,
        rows INTEGER DEFAULT 0,
        size INTEGER DEFAULT 0,
        status TEXT DEFAULT 'ok',
        created_at INTEGER DEFAULT 0
    )""",
]


async def ensure_schema_v19() -> None:
    """Создаёт таблицы v19. Безопасно вызывать при каждом старте."""
    for sql in TABLES:
        try:
            await db.conn.execute(sql)
        except Exception as exc:  # noqa: BLE001 - одна таблица не должна ронять запуск
            log.warning("Таблица v19 не создана: %s (%s)", sql.split("(")[0].strip(), exc)
    await db.conn.commit()
    try:
        await db.conn.execute("INSERT OR IGNORE INTO jackpot (id, pool) VALUES (1, 0)")
        await db.conn.commit()
    except Exception as exc:  # noqa: BLE001
        log.debug("jackpot init: %s", exc)
    log.info("Схема v19 «Пакет идей» готова (%s таблиц)", len(TABLES))
