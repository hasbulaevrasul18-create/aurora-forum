"""chatkit — общие помощники для новых систем v18 (реестр чатов, рассылка, защита, каналы).

Здесь только то, что нужно сразу нескольким модулям: работа с реестром чатов,
безопасные отправка/удаление, проверка прав, пагинация инлайн-клавиатур,
разбор длительности, кеш настроек.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Any, Iterable

from aiogram import Bot
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton as Btn
from aiogram.types import InlineKeyboardMarkup as Kb  # noqa: F401  (реэкспорт)

import config
from db import db
from utils import esc, fmt_dt, mention  # noqa: F401  (реэкспорт для удобства)

log = logging.getLogger("aurelian.chatkit")

GROUP_TYPES = (ChatType.GROUP, ChatType.SUPERGROUP)
CHANNEL_TYPES = (ChatType.CHANNEL,)

_GONE_MARKERS = (
    "chat not found", "user not found", "kicked", "bot was kicked", "not a member",
    "member not found", "chat_id is empty", "peer_id_invalid", "group chat was deactivated",
    "channel_invalid", "chat was deleted", "left the chat", "bot is not a member",
)
_RIGHTS_MARKERS = (
    "not enough rights", "have no rights", "no rights", "chat_write_forbidden",
    "not enough rights to send", "chat_send_", "need administrator rights",
    "can't write", "cannot write", "topic_closed", "message can't be deleted",
    "message delete forbidden", "chat_admin_required", "not an administrator",
)


def cmd(name: str):
    """Фильтр команды: /name, /name@bot, но НЕ /nameXXX (чтобы /rep не съедал /report)."""
    from aiogram import F

    return F.text.regexp(rf"^/{name}(@\w+)?(\s|$)")


def type_str(chat_type) -> str:
    """'supergroup' из ChatType.SUPERGROUP и просто из строки (устойчиво к обоим)."""
    return getattr(chat_type, "value", None) or str(chat_type or "group")


def now() -> int:
    return int(time.time())


def short(text: str, limit: int = 60) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def classify_error(exc: Exception) -> str:
    """'gone' | 'norights' | 'flood' | 'fail' — для отчётов рассылки."""
    if isinstance(exc, TelegramRetryAfter):
        return "flood"
    text = f"{exc}".lower()
    if any(k in text for k in _GONE_MARKERS):
        return "gone"
    if any(k in text for k in _RIGHTS_MARKERS):
        return "norights"
    if isinstance(exc, (TelegramForbiddenError,)):
        return "gone"
    return "fail"


# ═════════════════════════ реестр чатов ═════════════════════════
async def chat_row(chat_id: int) -> dict | None:
    async with db.conn.execute("SELECT * FROM bot_chats WHERE chat_id=?", (chat_id,)) as cur:
        row = await cur.fetchone()
    return dict(row) if row else None


async def register_chat(chat_id: int, title: str = "", chat_type: str = "group",
                        username: str = "", source: str = "update", is_member: int = 1) -> None:
    """Идемпотентная регистрация: не перетирает флаги, только освежает название/тип."""
    ts = now()
    await db.conn.execute(
        "INSERT INTO bot_chats (chat_id, title, username, chat_type, is_member, joined_at, last_seen, source) "
        "VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET "
        "  title=excluded.title, username=excluded.username, chat_type=excluded.chat_type, "
        "  is_member=excluded.is_member, last_seen=excluded.last_seen",
        (chat_id, title or "", username or "", chat_type or "group", is_member, ts, ts, source),
    )
    await db.conn.commit()


async def set_chat_flags(chat_id: int, **flags: Any) -> None:
    allowed = {
        "title", "username", "chat_type", "is_member", "is_admin", "can_send", "can_delete",
        "can_pin", "can_invite", "can_restrict", "can_post", "last_seen", "last_verified",
        "migrated_to", "broadcast_ok", "protect_ok", "anon_ok", "note", "source", "joined_at",
    }
    pairs = {k: v for k, v in flags.items() if k in allowed}
    if not pairs:
        return
    sets = ", ".join(f"{k}=?" for k in pairs)
    await db.conn.execute(f"UPDATE bot_chats SET {sets} WHERE chat_id=?", (*pairs.values(), chat_id))
    await db.conn.commit()


async def list_chats(kind: str = "groups", only_alive: bool = True, limit: int = 500,
                     offset: int = 0, search: str = "") -> list[dict]:
    """kind: groups | channels | all."""
    where, args = [], []
    if kind == "groups":
        where.append("chat_type IN ('group','supergroup')")
    elif kind == "channels":
        where.append("chat_type='channel'")
    if only_alive:
        where.append("is_member=1")
    if search:
        where.append("(title LIKE ? OR username LIKE ? OR CAST(chat_id AS TEXT) LIKE ?)")
        like = f"%{search}%"
        args += [like, like, like]
    sql = "SELECT * FROM bot_chats"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY title COLLATE NOCASE LIMIT ? OFFSET ?"
    args += [limit, offset]
    async with db.conn.execute(sql, tuple(args)) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def chat_counts() -> dict:
    out = {"groups": 0, "channels": 0, "alive": 0, "users": 0}
    try:
        async with db.conn.execute(
            "SELECT "
            " SUM(CASE WHEN chat_type IN ('group','supergroup') THEN 1 ELSE 0 END) AS g, "
            " SUM(CASE WHEN chat_type='channel' THEN 1 ELSE 0 END) AS c, "
            " SUM(CASE WHEN is_member=1 THEN 1 ELSE 0 END) AS a "
            "FROM bot_chats"
        ) as cur:
            row = await cur.fetchone()
        if row:
            out["groups"] = int(row["g"] or 0)
            out["channels"] = int(row["c"] or 0)
            out["alive"] = int(row["a"] or 0)
    except Exception:  # noqa: BLE001
        pass
    try:
        out["users"] = int(await db.count_users())
    except Exception:  # noqa: BLE001
        pass
    return out


async def log_chat_event(chat_id: int, kind: str, user_id: int = 0, details: str = "") -> None:
    try:
        await db.conn.execute(
            "INSERT INTO chat_events (chat_id, kind, user_id, details, ts) VALUES (?,?,?,?,?)",
            (chat_id, kind, user_id, details[:400], now()),
        )
        await db.conn.commit()
    except Exception:  # noqa: BLE001
        pass


async def migrate_chat_ids(old_id: int, new_id: int) -> None:
    """Группа стала супергруппой: переносим запись реестра и связанные настройки."""
    ts = now()
    for sql in (
        "UPDATE bot_chats SET migrated_to=?, is_member=0 WHERE chat_id=?",
        "INSERT OR IGNORE INTO bot_chats (chat_id, title, username, chat_type, is_member, joined_at, last_seen, source) "
        "SELECT ?, title, username, 'supergroup', 1, joined_at, ?, 'migrated' FROM bot_chats WHERE chat_id=?",
        "UPDATE guard_v2 SET chat_id=? WHERE chat_id=?",
        "UPDATE purge_rules SET chat_id=? WHERE chat_id=?",
        "UPDATE guard_words SET chat_id=? WHERE chat_id=?",
    ):
        try:
            if "guard_v2" in sql or "guard_words" in sql:
                await db.conn.execute(sql, (new_id, old_id))
            elif "INSERT OR IGNORE INTO bot_chats" in sql:
                await db.conn.execute(sql, (new_id, ts, old_id))
            elif "purge_rules" in sql:
                await db.conn.execute(sql, (new_id, old_id))
            else:
                await db.conn.execute(sql, (new_id, old_id))
        except Exception:  # noqa: BLE001
            continue
    try:
        await db.migrate_chat(old_id, new_id)   # старая логика проекта (known_chats и пр.)
    except Exception:  # noqa: BLE001
        pass
    await db.conn.commit()
    await log_chat_event(new_id, "migrated", 0, f"from={old_id}")


# ═════════════════════════ права и отправка ═════════════════════════
def _rights_flags(member) -> dict:
    """Из ChatMember в Telegram флаги «что бот реально может»."""
    status = getattr(member, "status", None)
    is_admin = status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    return {
        "is_admin": int(is_admin),
        "can_send": int(bool(getattr(member, "can_send_messages", True)) or is_admin),
        "can_delete": int(bool(getattr(member, "can_delete_messages", False)) or is_admin),
        "can_pin": int(bool(getattr(member, "can_pin_messages", False)) or is_admin),
        "can_invite": int(bool(getattr(member, "can_invite_users", False)) or is_admin),
        "can_restrict": int(bool(getattr(member, "can_restrict_members", False)) or is_admin),
        "can_post": int(is_admin and bool(getattr(member, "can_post_messages", True))),
    }


async def refresh_bot_rights(bot: Bot, chat_id: int) -> dict | None:
    """Проверяет реальные права бота в чате через API и сохраняет их в реестр."""
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
    except Exception as exc:  # noqa: BLE001
        kind = classify_error(exc)
        if kind in ("gone", "norights"):
            await set_chat_flags(chat_id, is_member=0, can_send=0, can_delete=0, can_pin=0,
                                 can_restrict=0, can_post=0, last_verified=now())
            await log_chat_event(chat_id, "bot_left", 0, str(exc)[:200])
            return None
        log.debug("refresh_bot_rights(%s): %s", chat_id, exc)
        return None
    flags = _rights_flags(member)
    title, username, ctype = "", "", ""
    try:
        chat = await bot.get_chat(chat_id)
        title, username = chat.title or "", chat.username or ""
        ctype = chat.type.value if hasattr(chat.type, "value") else str(chat.type)
    except Exception:  # noqa: BLE001
        pass
    await set_chat_flags(chat_id, is_member=1, last_verified=now(), **flags,
                         **({"title": title, "username": username, "chat_type": ctype} if ctype else {}))
    return {"flags": flags, "title": title, "username": username, "type": ctype}


async def is_chat_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    if user_id == config.OWNER_ID:
        return True
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    except Exception:  # noqa: BLE001
        return False


async def can_delete(bot: Bot, chat_id: int) -> bool:
    row = await chat_row(chat_id)
    if row is not None and row.get("can_delete") is not None:
        return bool(row["can_delete"]) or bool(row["is_admin"])
    try:
        me = await bot.get_me()
        m = await bot.get_chat_member(chat_id, me.id)
        return bool(getattr(m, "can_delete_messages", False)) or m.status in (
            ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    except Exception:  # noqa: BLE001
        return False


async def safe_delete(message) -> bool:
    try:
        await message.delete()
        return True
    except Exception:  # noqa: BLE001
        return False


async def safe_delete_id(bot: Bot, chat_id: int, message_id: int) -> bool:
    try:
        await bot.delete_message(chat_id, message_id)
        return True
    except Exception:  # noqa: BLE001
        return False


async def safe_answer(cq, text: str = "", alert: bool = False) -> None:
    try:
        await cq.answer(text[:190], show_alert=alert)
    except Exception:  # noqa: BLE001
        pass


async def safe_edit(message, text: str, kb=None) -> None:
    from utils import safe_edit as _safe_edit
    await _safe_edit(message, text, kb)


async def send_safe(bot: Bot, chat_id: int, text: str, kb=None, **kwargs) -> Any | None:
    try:
        return await bot.send_message(chat_id, text, reply_markup=kb, **kwargs)
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after + 1)
        try:
            return await bot.send_message(chat_id, text, reply_markup=kb, **kwargs)
        except Exception:  # noqa: BLE001
            return None
    except (TelegramForbiddenError, TelegramBadRequest, TelegramAPIError) as exc:
        log.debug("send_safe(%s): %s", chat_id, exc)
        return None
    except Exception as exc:  # noqa: BLE001
        log.debug("send_safe(%s): %s", chat_id, exc)
        return None


# ═════════════════════════ клавиатуры и текст ═════════════════════════
def paginate(items: list, page: int = 0, per_page: int = 8) -> tuple[list, int, int]:
    total = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total - 1))
    return items[page * per_page:(page + 1) * per_page], page, total


def pager_row(prefix: str, page: int, total: int, extra: list | None = None) -> list:
    row = []
    if page > 0:
        row.append(Btn(text="◀️", callback_data=f"{prefix}:{page - 1}"))
    row.append(Btn(text=f"{page + 1}/{total}", callback_data=f"{prefix}:noop"))
    if page + 1 < total:
        row.append(Btn(text="▶️", callback_data=f"{prefix}:{page + 1}"))
    return (extra or []) + row if extra else row


def toggle_btn(label: str, value: bool, cb: str) -> Btn:
    return Btn(text=f"{'✅' if value else '❌'} {label}", callback_data=cb)


def bar(done: int, total: int, width: int = 12) -> str:
    total = max(1, total)
    filled = round(width * min(done, total) / total)
    return "█" * filled + "░" * (width - filled)


def human_sec(sec: int | None) -> str:
    if sec in (None, 0):
        return "0"
    sec = int(sec)
    if sec < 60:
        return f"{sec} с"
    if sec < 3600:
        return f"{sec // 60} мин"
    if sec < 86400:
        return f"{sec // 3600} ч"
    return f"{sec // 86400} д"


def parse_duration(text: str, default_unit: int = 60) -> int:
    """'10m' → 600, '2ч' → 7200, '1d' → 86400. 'навсегда'/'forever'/'-1' → -1."""
    from handlers_mod import parse_duration as _pd
    return _pd(text or "") if text else -1


def fmt_until(ts: int) -> str:
    return "навсегда" if not ts else f"до {fmt_dt(ts)} (МСК)"


def pre(text: str) -> str:
    return f"<code>{html.escape(str(text))}</code>"


# ═════════════════════════ кеш настроек защиты ═════════════════════════
_cache: dict[str, tuple[float, Any]] = {}


def cache_get(key: str, ttl: float = 30.0):
    item = _cache.get(key)
    if not item:
        return None
    ts, value = item
    if time.monotonic() - ts > ttl:
        _cache.pop(key, None)
        return None
    return value


def cache_set(key: str, value, ttl: float = 30.0) -> None:
    _cache[key] = (time.monotonic(), value)


def cache_drop(key: str) -> None:
    _cache.pop(key, None)


def cache_drop_prefix(prefix: str) -> None:
    for k in [k for k in _cache if k.startswith(prefix)]:
        _cache.pop(k, None)


# ═════════════════════════ прочее ═════════════════════════
async def insert(table: str, **values) -> int:
    """INSERT с возвратом id (работает и на SQLite, и на Turso)."""
    cols = ", ".join(values.keys())
    marks = ", ".join("?" for _ in values)
    cur = await db.conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))
    await db.conn.commit()
    return int(getattr(cur, "lastrowid", 0) or 0)


async def fetchall(sql: str, params: Iterable = ()) -> list[dict]:
    async with db.conn.execute(sql, tuple(params)) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def fetchone(sql: str, params: Iterable = ()) -> dict | None:
    async with db.conn.execute(sql, tuple(params)) as cur:
        row = await cur.fetchone()
    return dict(row) if row else None


async def execute(sql: str, params: Iterable = (), commit: bool = True):
    cur = await db.conn.execute(sql, tuple(params))
    if commit:
        await db.conn.commit()
    return cur
