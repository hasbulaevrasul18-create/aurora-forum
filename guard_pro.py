"""🛡 GUARD PRO — автоматическая защита чата, полностью на инлайн-кнопках.

Что умеет (всё включается/настраивается кнопками, без ввода команд):

• Антифлуд (N сообщений за X секунд), антидубль (одинаковый текст подряд)
• Антиссылки / @упоминания / массовые упоминания
• Антимат + свои стоп-слова, антикапс
• Запреты на стикеры, GIF, медиа, голосовые, пересылки, ботов
• Лестница наказаний: предупреждение → мут → бан (пороги настраиваются)
• Капча для новых участников с инлайн-кнопкой «✅ Я человек» и киком по таймауту
• Рейд-щит: массовые входы → автоблокировка чата с кнопкой «🔓 Снять»
• Ночной режим (в заданное время пишут только админы)
• Медленный режим на стороне бота (удаление слишком частых сообщений)
• Приветствие и правила — шаблонами, редактируются прямо в боте
• Режим «удалять всё, что пишет человек» (purge_rules) — тоже здесь
• Журнал действий, статистика, топ нарушителей

Панель: `/guard` или `.guard` (доступна админам чата и владельцу бота).
Все данные — в таблицах `guard_v2`, `guard_words`, `guard_warns`, `guard_actions`,
`guard_captcha`, `purge_rules`, `chat_slow` (создаются в schema_v18.py).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import defaultdict, deque

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, ChatMemberUpdated, ChatPermissions, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup as Kb, Message)

import chatkit as ck
import config
from db import db
from utils import esc, fmt_dt, mention

log = logging.getLogger("aurelian.guard")
router = Router(name="guard_pro")

GROUPISH = (ChatType.GROUP, ChatType.SUPERGROUP)
MUTE_PERMS = ChatPermissions(
    can_send_messages=False, can_send_audios=False, can_send_documents=False,
    can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
    can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False,
    can_add_web_page_previews=False,
)
FREE_PERMS = ChatPermissions(
    can_send_messages=True, can_send_audios=True, can_send_documents=True,
    can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
    can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
    can_add_web_page_previews=True,
)
LOCKED_PERMS = ChatPermissions(can_send_messages=False)

URL_RE = re.compile(r"(https?://|www\.|t\.me/|telegram\.me/|tg://|@[A-Za-z0-9_]{4,}\b)", re.I)
MENTION_RE = re.compile(r"@[A-Za-z0-9_]{4,}")
MAT_WORDS = (
    "хуй", "хуё", "хуе", "пизд", "бля", "блят", "ебат", "ебал", "ебан", "ебуч", "сука",
    "мудак", "мразь", "долбоеб", "залуп", "манда", "шлюх", "гандон", "уеб", "нахуй", "охуе",
)
PRESETS = {
    "soft": {"antiflood": 1, "flood_limit": 10, "flood_window": 10, "antilink": 0, "antimat": 0,
             "anticaps": 0, "antisticker": 0, "antimedia": 0, "antiforward": 0, "antibot": 1,
             "action": "warn", "warn_limit": 5, "mute_minutes": 15, "captcha": 0},
    "normal": {"antiflood": 1, "flood_limit": 6, "flood_window": 10, "antilink": 1, "antimat": 1,
               "anticaps": 1, "antisticker": 0, "antimedia": 0, "antiforward": 1, "antibot": 1,
               "action": "warn", "warn_limit": 3, "mute_minutes": 60, "captcha": 1},
    "hard": {"antiflood": 1, "flood_limit": 4, "flood_window": 10, "antilink": 1, "antimat": 1,
             "anticaps": 1, "antisticker": 1, "antimedia": 1, "antiforward": 1, "antibot": 1,
             "action": "warn", "warn_limit": 2, "mute_minutes": 240, "captcha": 1, "antimention": 1},
}

DEFAULT_GUARD = {
    "chat_id": 0, "enabled": 0, "preset": "normal", "antiflood": 1, "flood_limit": 6, "flood_window": 10,
    "antilink": 1, "antimention": 0, "mention_limit": 5, "antisticker": 0, "antigif": 0, "antimedia": 0,
    "antivoice": 0, "antiforward": 0, "antibot": 1, "antimat": 0, "anticaps": 0, "caps_percent": 70,
    "antispam_dup": 1, "warn_limit": 3, "mute_minutes": 60, "action": "warn", "captcha": 0,
    "captcha_seconds": 120, "raid_joins": 8, "raid_window": 60, "raid_lockdown": 15, "night_mode": 0,
    "night_from": "23:00", "night_to": "07:00", "slow_seconds": 0, "welcome": "", "rules": "",
    "log_chat_id": 0, "delete_service": 0, "lockdown_until": 0, "updated_by": 0, "updated_at": 0,
}

TOGGLES = [
    ("antiflood", "🌊 Антифлуд"),
    ("antilink", "🔗 Ссылки"),
    ("antimention", "📣 Упоминания"),
    ("antimat", "🤬 Мат"),
    ("anticaps", "🔠 КАПС"),
    ("antisticker", "🖼 Стикеры"),
    ("antigif", "🎞 GIF"),
    ("antimedia", "🎬 Медиа"),
    ("antivoice", "🎤 Голосовые"),
    ("antiforward", "↩️ Пересылки"),
    ("antibot", "🤖 Боты"),
    ("antispam_dup", "♻️ Дубли"),
    ("captcha", "🧩 Капча"),
    ("night_mode", "🌙 Ночной режим"),
]


# ═════════════════════════ доступ к настройкам ═════════════════════════
async def get_guard(chat_id: int, fresh: bool = False) -> dict:
    key = f"guard:{chat_id}"
    if not fresh:
        cached = ck.cache_get(key, 20)
        if cached is not None:
            return cached
    row = await ck.fetchone("SELECT * FROM guard_v2 WHERE chat_id=?", (chat_id,))
    data = dict(DEFAULT_GUARD)
    data["chat_id"] = chat_id
    if row:
        data.update({k: v for k, v in row.items() if v is not None})
    ck.cache_set(key, data, 20)
    return data


async def patch_guard(chat_id: int, actor_id: int = 0, **fields) -> dict:
    allowed = [k for k in DEFAULT_GUARD if k not in ("chat_id",)]
    fields = {k: v for k, v in fields.items() if k in allowed}
    cur = await ck.fetchone("SELECT chat_id FROM guard_v2 WHERE chat_id=?", (chat_id,))
    ts = ck.now()
    if not cur:
        base = dict(DEFAULT_GUARD)
        base.pop("chat_id")
        base.update(fields)
        base["updated_by"] = actor_id
        base["updated_at"] = ts
        cols = ", ".join(["chat_id"] + list(base.keys()))
        marks = ", ".join("?" for _ in range(len(base) + 1))
        await ck.execute(f"INSERT INTO guard_v2 ({cols}) VALUES ({marks})", (chat_id, *base.values()))
    elif fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        await ck.execute(f"UPDATE guard_v2 SET {sets}, updated_by=?, updated_at=? WHERE chat_id=?",
                         (*fields.values(), actor_id, ts, chat_id))
    ck.cache_drop(f"guard:{chat_id}")
    return await get_guard(chat_id, fresh=True)


async def get_words(chat_id: int, kind: str = "stop", fresh: bool = False) -> list[str]:
    key = f"gwords:{chat_id}:{kind}"
    if not fresh:
        cached = ck.cache_get(key, 30)
        if cached is not None:
            return cached
    rows = await ck.fetchall("SELECT word FROM guard_words WHERE chat_id=? AND kind=? ORDER BY id", (chat_id, kind))
    words = [r["word"] for r in rows]
    ck.cache_set(key, words, 30)
    return words


async def log_action(chat_id: int, user_id: int, action: str, reason: str = "", actor_id: int = 0) -> None:
    try:
        await ck.execute(
            "INSERT INTO guard_actions (chat_id, user_id, action, reason, actor_id, ts) VALUES (?,?,?,?,?,?)",
            (chat_id, user_id, action, reason[:200], actor_id, ck.now()),
        )
    except Exception:  # noqa: BLE001
        pass


async def _notify_log(bot: Bot, guard: dict, text: str) -> None:
    target = guard.get("log_chat_id") or config.LOG_CHAT_ID
    if not target:
        return
    await ck.send_safe(bot, target, text)


# ═════════════════════════ предупреждения и наказания ═════════════════════════
async def bump_warns(chat_id: int, user_id: int) -> int:
    row = await ck.fetchone("SELECT warns FROM guard_warns WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    warns = int(row["warns"] if row else 0) + 1
    if row:
        await ck.execute("UPDATE guard_warns SET warns=?, last_at=? WHERE chat_id=? AND user_id=?",
                         (warns, ck.now(), chat_id, user_id))
    else:
        await ck.execute("INSERT INTO guard_warns (chat_id, user_id, warns, last_at) VALUES (?,?,?,?)",
                         (chat_id, user_id, warns, ck.now()))
    return warns


async def reset_warns(chat_id: int, user_id: int) -> None:
    await ck.execute("DELETE FROM guard_warns WHERE chat_id=? AND user_id=?", (chat_id, user_id))


async def get_warns(chat_id: int, user_id: int) -> int:
    row = await ck.fetchone("SELECT warns FROM guard_warns WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    return int(row["warns"]) if row else 0


async def punish(bot: Bot, chat_id: int, user_id: int, guard: dict, reason: str,
                 mention_name: str | None = None) -> str:
    """Лестница: варн → мут на mute_minutes → бан на 24ч. Возвращает текст действия."""
    warns = await bump_warns(chat_id, user_id)
    limit = max(1, int(guard.get("warn_limit") or 3))
    minutes = max(1, int(guard.get("mute_minutes") or 60))
    name = mention(user_id, mention_name or str(user_id))
    if guard.get("action") == "delete":
        await log_action(chat_id, user_id, "delete", reason)
        return f"🗑 {name} — сообщение удалено ({esc(reason)})."
    if warns >= limit * 2:
        try:
            await bot.ban_chat_member(chat_id, user_id)
            await reset_warns(chat_id, user_id)
            await log_action(chat_id, user_id, "ban", reason)
            return (f"🚫 {name} забанен: <b>{esc(reason)}</b>\n"
                    f"<i>Причина: {warns}-е нарушение подряд.</i>")
        except Exception as exc:  # noqa: BLE001
            log.debug("ban %s/%s: %s", chat_id, user_id, exc)
    if warns >= limit:
        try:
            await bot.restrict_chat_member(chat_id, user_id, permissions=MUTE_PERMS,
                                           until_date=ck.now() + minutes * 60)
            await log_action(chat_id, user_id, "mute", reason)
            return (f"🔇 {name} в муте на <b>{ck.human_sec(minutes * 60)}</b>: <b>{esc(reason)}</b>\n"
                    f"<i>Предупреждений: {warns}/{limit * 2}.</i>")
        except Exception as exc:  # noqa: BLE001
            log.debug("mute %s/%s: %s", chat_id, user_id, exc)
    await log_action(chat_id, user_id, "warn", reason)
    return (f"⚠️ {name} — <b>{esc(reason)}</b>\n"
            f"<i>Предупреждение {warns}/{limit}. Дальше — мут на {ck.human_sec(minutes * 60)}.</i>")


# ═════════════════════════ middleware защиты ═════════════════════════
class GuardProMiddleware(BaseMiddleware):
    """Самый первый фильтр: purge, медленный режим, блокировки, антиспам."""

    def __init__(self) -> None:
        self._flood: dict[tuple[int, int], deque] = defaultdict(deque)
        self._dups: dict[tuple[int, int], deque] = defaultdict(deque)
        self._admin_cache: dict[tuple[int, int], tuple[float, bool]] = {}
        self._slow: dict[tuple[int, int], float] = {}
        self._notice: dict[tuple[int, int], float] = {}   # чтобы не спамить уведомлениями

    async def _is_admin(self, bot: Bot, chat_id: int, user_id: int) -> bool:
        if user_id == config.OWNER_ID:
            return True
        key = (chat_id, user_id)
        cached = self._admin_cache.get(key)
        now = time.monotonic()
        if cached and now - cached[0] < 120:
            return cached[1]
        try:
            m = await bot.get_chat_member(chat_id, user_id)
            ok = m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
        except Exception:  # noqa: BLE001
            ok = False
        self._admin_cache[key] = (now, ok)
        return ok

    async def __call__(self, handler, event, data):
        try:
            if not isinstance(event, Message):
                return await handler(event, data)
            chat = event.chat
            if chat.type not in GROUPISH or not event.from_user:
                return await handler(event, data)
            user = event.from_user
            bot: Bot = data.get("bot") or event.bot
            now = ck.now()

            # ── 1. режим «удалять всё, что пишет человек» ──
            purge = await ck.fetchone("SELECT until_ts FROM purge_rules WHERE chat_id=? AND user_id=?",
                                      (chat.id, user.id))
            if purge:
                until = int(purge["until_ts"] or 0)
                if until == 0 or until > now:
                    await ck.safe_delete(event)
                    await log_action(chat.id, user.id, "purge_delete", "режим очистки")
                    return
                await ck.execute("DELETE FROM purge_rules WHERE chat_id=? AND user_id=?", (chat.id, user.id))

            guard = await get_guard(chat.id)
            enabled = bool(guard.get("enabled"))
            is_admin = await self._is_admin(bot, chat.id, user.id)
            if user.id == config.OWNER_ID:
                return await handler(event, data)

            # ── 2. блокировка после рейда ──
            if int(guard.get("lockdown_until") or 0) > now and not is_admin:
                await ck.safe_delete(event)
                return
            if int(guard.get("lockdown_until") or 0) and int(guard["lockdown_until"]) <= now:
                await patch_guard(chat.id, 0, lockdown_until=0)

            if not enabled:
                return await handler(event, data)
            if is_admin or event.sender_chat:
                return await handler(event, data)

            text = (event.text or event.caption or "")
            is_cmd = text.startswith("/") or text.startswith(".")

            # ── 3. медленный режим (на стороне бота) ──
            slow = int(guard.get("slow_seconds") or 0)
            if slow > 0 and text:
                key = (chat.id, user.id)
                last = self._slow.get(key, 0.0)
                if time.monotonic() - last < slow:
                    self._slow[key] = time.monotonic()
                    await ck.safe_delete(event)
                    await log_action(chat.id, user.id, "slowmode", f"<{slow}s")
                    return
                self._slow[key] = time.monotonic()

            # ── 4. ночной режим ──
            if guard.get("night_mode") and _in_night(guard.get("night_from"), guard.get("night_to")):
                await ck.safe_delete(event)
                notice = await ck.send_safe(bot, chat.id,
                                            f"🌙 Ночной режим: писать могут только админы. "
                                            f"{mention(user.id, user.full_name)}",
                                            )
                _schedule_delete(bot, chat.id, notice)
                return

            if is_cmd:
                return await handler(event, data)

            violations: list[str] = []

            # ── 5. антифлуд ──
            if guard.get("antiflood"):
                bucket = self._flood[(chat.id, user.id)]
                window = int(guard.get("flood_window") or 10)
                while bucket and time.monotonic() - bucket[0] > window:
                    bucket.popleft()
                bucket.append(time.monotonic())
                if len(bucket) > int(guard.get("flood_limit") or 6):
                    violations.append("флуд")
                    # ведро НЕ чистим: пока человек не успокоится, сообщения удаляются
                    while len(bucket) > 40:
                        bucket.popleft()

            # ── 6. дубли ──
            if guard.get("antispam_dup") and text:
                h = hashlib.md5(text.lower().strip().encode()).hexdigest()
                bucket = self._dups[(chat.id, user.id)]
                bucket.append((time.monotonic(), h))
                while bucket and time.monotonic() - bucket[0][0] > 60:
                    bucket.popleft()
                if sum(1 for _, x in bucket if x == h) >= 3:
                    violations.append("спам одинаковыми сообщениями")
                    bucket.clear()

            # ── 7. ссылки ──
            if guard.get("antilink") and text and URL_RE.search(text):
                allowed = await get_words(chat.id, "allow")
                if not any(w.lower() in text.lower() for w in allowed):
                    violations.append("ссылки/реклама")

            # ── 8. упоминания ──
            if guard.get("antimention") and text:
                n = len(MENTION_RE.findall(text))
                if n >= int(guard.get("mention_limit") or 5):
                    violations.append(f"массовые упоминания ({n})")

            # ── 9. контент ──
            if guard.get("antisticker") and event.sticker:
                violations.append("стикеры")
            if guard.get("antigif") and event.animation:
                violations.append("GIF")
            if guard.get("antivoice") and (event.voice or event.video_note):
                violations.append("голосовые")
            if guard.get("antimedia") and (event.photo or event.video or event.document or event.audio):
                violations.append("медиа")
            if guard.get("antiforward") and event.forward_origin is not None:
                violations.append("пересылки")
            if guard.get("antibot") and user.is_bot:
                violations.append("боты в чате")

            # ── 10. мат и стоп-слова ──
            if text:
                low = text.lower()
                if guard.get("antimat") and any(w in low for w in MAT_WORDS):
                    violations.append("мат")
                stop = await get_words(chat.id, "stop")
                if stop and any(w.lower() in low for w in stop):
                    violations.append("запрещённое слово")

            # ── 11. капс ──
            if guard.get("anticaps") and text and len(text) >= 12:
                letters = [c for c in text if c.isalpha()]
                if letters and sum(c.isupper() for c in letters) / len(letters) * 100 >= int(guard.get("caps_percent") or 70):
                    violations.append("КАПС")

            if not violations:
                if guard.get("delete_service") and event.new_chat_members:
                    await ck.safe_delete(event)
                return await handler(event, data)

            await ck.safe_delete(event)
            result = await punish(bot, chat.id, user.id, guard, ", ".join(violations), user.full_name)
            # одно уведомление на человека раз в 30 секунд — иначе чат заполнится предупреждениями
            key = (chat.id, user.id)
            last_note = self._notice.get(key, 0.0)
            if time.monotonic() - last_note < 30:
                await _notify_log(bot, guard, f"🛡 <b>{esc(chat.title or chat.id)}</b>\n{result}")
                return
            self._notice[key] = time.monotonic()
            notice = await ck.send_safe(
                bot, chat.id, result,
                kb=Kb(inline_keyboard=[[
                    Btn(text="🔊 Снять мут", callback_data=f"gv2:unmute:{chat.id}:{user.id}"),
                    Btn(text="😐 Сбросить варны", callback_data=f"gv2:reset:{chat.id}:{user.id}"),
                ], [
                    Btn(text="🚫 Забанить", callback_data=f"gv2:ban:{chat.id}:{user.id}"),
                    Btn(text="🛡 Настройки", callback_data=f"gv2:home:{chat.id}"),
                ]]))
            _schedule_delete(bot, chat.id, notice, 45)
            await _notify_log(bot, guard, f"🛡 <b>{esc(chat.title or chat.id)}</b>\n{result}")
            return
        except Exception as exc:  # noqa: BLE001 — защита не должна ломать бота
            log.debug("guard middleware: %s", exc)
            return await handler(event, data)


def _schedule_delete(bot: Bot, chat_id: int, message, after: int = 20) -> None:
    if message is None:
        return
    try:
        from payments import spawn

        async def _job():
            await asyncio.sleep(after)
            await ck.safe_delete_id(bot, chat_id, message.message_id)

        spawn(_job())
    except Exception:  # noqa: BLE001
        pass


def _in_night(frm: str, to: str) -> bool:
    try:
        import datetime as dt
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).time()
        a = dt.datetime.strptime(frm or "23:00", "%H:%M").time()
        b = dt.datetime.strptime(to or "07:00", "%H:%M").time()
    except Exception:  # noqa: BLE001
        return False
    if a <= b:
        return a <= now < b
    return now >= a or now < b


# ═════════════════════════ входы: капча, рейд-щит, приветствие ═════════════════════════
_joins: dict[int, deque] = defaultdict(deque)


@router.chat_member()
async def on_chat_member(ev: ChatMemberUpdated, bot: Bot):
    chat = ev.chat
    if chat.type not in GROUPISH:
        return
    new, old = ev.new_chat_member, ev.old_chat_member
    guard = await get_guard(chat.id)
    user = new.user

    # выход / бан — просто фиксируем
    if new.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
        await log_action(chat.id, user.id, "leave", new.status.value)
        return
    if old.status not in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
        return
    if user.is_bot:
        return

    # ── рейд-щит ──
    window = int(guard.get("raid_window") or 60)
    bucket = _joins[chat.id]
    bucket.append(time.monotonic())
    while bucket and time.monotonic() - bucket[0] > window:
        bucket.popleft()
    if len(bucket) >= int(guard.get("raid_joins") or 8) and int(guard.get("lockdown_until") or 0) < ck.now():
        minutes = max(1, int(guard.get("raid_lockdown") or 15))
        await patch_guard(chat.id, 0, lockdown_until=ck.now() + minutes * 60)
        await log_action(chat.id, 0, "raid_lockdown", f"joins={len(bucket)}")
        try:
            await bot.set_chat_permissions(chat.id, permissions=LOCKED_PERMS)
        except Exception as exc:  # noqa: BLE001
            log.debug("set_chat_permissions locked: %s", exc)
        try:
            await bot.send_message(
                config.OWNER_ID,
                f"🚨 <b>Рейд-щит</b>\n\nВ чате <b>{esc(chat.title or chat.id)}</b> "
                f"<code>{chat.id}</code> за {window} с зашло {len(bucket)} человек.\n"
                f"Чат закрыт на {minutes} мин. Открой доступ кнопкой ниже.",
                reply_markup=Kb(inline_keyboard=[[
                    Btn(text="🔓 Снять блокировку", callback_data=f"gv2:unlock:{chat.id}"),
                    Btn(text="🛡 Настройки", callback_data=f"gv2:home:{chat.id}"),
                ]]),
            )
        except Exception:  # noqa: BLE001
            pass
        asyncio.ensure_future(_auto_unlock(bot, chat.id, minutes * 60))

    # ── капча ──
    if guard.get("captcha"):
        seconds = max(30, int(guard.get("captcha_seconds") or 120))
        try:
            await bot.restrict_chat_member(chat.id, user.id, permissions=MUTE_PERMS,
                                           until_date=ck.now() + seconds)
        except Exception as exc:  # noqa: BLE001
            log.debug("captcha restrict: %s", exc)
            return
        msg = await ck.send_safe(
            bot, chat.id,
            f"🧩 {mention(user.id, user.full_name)}, подтверди, что ты человек — "
            f"иначе я уберу тебя из чата через <b>{ck.human_sec(seconds)}</b>.",
            kb=Kb(inline_keyboard=[[Btn(text="✅ Я человек", callback_data=f"gv2:cap:{chat.id}:{user.id}")]]))
        await ck.execute(
            "INSERT OR REPLACE INTO guard_captcha (chat_id, user_id, until_ts, msg_id, status) VALUES (?,?,?,?, 'pending')",
            (chat.id, user.id, ck.now() + seconds, msg.message_id if msg else 0))
        asyncio.ensure_future(_captcha_timeout(bot, chat.id, user.id, seconds))
        return

    # ── приветствие ──
    welcome = (guard.get("welcome") or "").strip()
    if welcome and guard.get("enabled"):
        text = (welcome.replace("{name}", mention(user.id, user.full_name))
                .replace("{chat}", esc(chat.title or ""))
                .replace("{rules}", guard.get("rules") or "—"))
        kb = Kb(inline_keyboard=[[Btn(text="🛡 Защита чата", callback_data=f"gv2:home:{chat.id}")]]
                ) if guard.get("rules") else None
        msg = await ck.send_safe(bot, chat.id, text, kb)
        _schedule_delete(bot, chat.id, msg, 180)


async def _captcha_timeout(bot: Bot, chat_id: int, user_id: int, seconds: int) -> None:
    await asyncio.sleep(seconds + 2)
    row = await ck.fetchone("SELECT status, msg_id FROM guard_captcha WHERE chat_id=? AND user_id=?",
                            (chat_id, user_id))
    if not row or row["status"] != "pending":
        return
    await ck.execute("UPDATE guard_captcha SET status='kicked' WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    try:
        await bot.ban_chat_member(chat_id, user_id)
        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    except Exception as exc:  # noqa: BLE001
        log.debug("captcha kick: %s", exc)
    if row.get("msg_id"):
        await ck.safe_delete_id(bot, chat_id, int(row["msg_id"]))
    await log_action(chat_id, user_id, "captcha_kick", "не прошёл капчу")
    msg = await ck.send_safe(bot, chat_id, "🧹 Убрал участника, который не прошёл капчу.")
    _schedule_delete(bot, chat_id, msg, 15)


async def _auto_unlock(bot: Bot, chat_id: int, seconds: int) -> None:
    await asyncio.sleep(seconds)
    row = await ck.fetchone("SELECT lockdown_until FROM guard_v2 WHERE chat_id=?", (chat_id,))
    if row and int(row["lockdown_until"] or 0) <= ck.now():
        await unlock_chat(bot, chat_id)


async def unlock_chat(bot: Bot, chat_id: int) -> None:
    await patch_guard(chat_id, 0, lockdown_until=0)
    try:
        await bot.set_chat_permissions(chat_id, permissions=FREE_PERMS)
    except Exception as exc:  # noqa: BLE001
        log.debug("unlock set_chat_permissions: %s", exc)
    await log_action(chat_id, 0, "unlock", "рейд-блокировка снята")
    msg = await ck.send_safe(bot, chat_id, "🔓 Чат снова открыт для сообщений.")
    _schedule_delete(bot, chat_id, msg, 20)


@router.callback_query(F.data.startswith("gv2:cap:"))
async def cb_captcha(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if cq.from_user.id != user_id:
        return await ck.safe_answer(cq, "Это кнопка не для тебя 🙂", True)
    try:
        await bot.restrict_chat_member(chat_id, user_id, permissions=FREE_PERMS)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Не смог снять ограничение: {exc}"[:190], True)
    await ck.execute("UPDATE guard_captcha SET status='passed' WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    await log_action(chat_id, user_id, "captcha_pass", "")
    await ck.safe_answer(cq, "✅ Проверка пройдена, добро пожаловать!")
    try:
        await cq.message.delete()
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data.startswith("gv2:unlock:"))
async def cb_unlock(cq: CallbackQuery, bot: Bot):
    chat_id = int(cq.data.split(":")[2])
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа чата", True)
    await unlock_chat(bot, chat_id)
    await ck.safe_answer(cq, "🔓 Открыто")


# ═════════════════════════ панель управления ═════════════════════════
class GuardFSM(StatesGroup):
    stopword = State()
    allowword = State()
    rules = State()
    welcome = State()
    night = State()
    flood = State()
    mute_minutes = State()
    warn_limit = State()
    log_chat = State()


def _onoff(v) -> str:
    return "✅" if int(v or 0) else "❌"


async def panel(chat_id: int, bot: Bot | None = None) -> tuple[str, Kb]:
    g = await get_guard(chat_id, fresh=True)
    row = await ck.chat_row(chat_id) or {}
    title = ck.short(row.get("title") or str(chat_id), 40)
    lock = "🔒 ЗАБЛОКИРОВАН" if int(g.get("lockdown_until") or 0) > ck.now() else "открыт"
    text = (
        f"🛡 <b>Защита чата</b> — {esc(title)}\n"
        f"<code>{chat_id}</code> • статус: <b>{'включена' if g['enabled'] else 'выключена'}</b> • {lock}\n\n"
        f"🌊 Антифлуд: {_onoff(g['antiflood'])} <b>{g['flood_limit']}</b> сообщ. / <b>{g['flood_window']}</b> с\n"
        f"🔗 Ссылки: {_onoff(g['antilink'])}   📣 Упоминания: {_onoff(g['antimention'])} ≥{g['mention_limit']}\n"
        f"🤬 Мат: {_onoff(g['antimat'])}   🔠 КАПС: {_onoff(g['anticaps'])} ≥{g['caps_percent']}%\n"
        f"🖼 Стикеры: {_onoff(g['antisticker'])}   🎞 GIF: {_onoff(g['antigif'])}   🎬 Медиа: {_onoff(g['antimedia'])}\n"
        f"🎤 Голосовые: {_onoff(g['antivoice'])}   ↩️ Пересылки: {_onoff(g['antiforward'])}   🤖 Боты: {_onoff(g['antibot'])}\n"
        f"♻️ Дубли: {_onoff(g['antispam_dup'])}   🧩 Капча: {_onoff(g['captcha'])} {g['captcha_seconds']} с\n"
        f"🌙 Ночной режим: {_onoff(g['night_mode'])} {g['night_from']}–{g['night_to']}\n"
        f"🚨 Рейд-щит: {g['raid_joins']} входов / {g['raid_window']} с → блок {g['raid_lockdown']} мин\n\n"
        f"⚖️ Наказания: варн → мут <b>{ck.human_sec(int(g['mute_minutes']) * 60)}</b> после "
        f"<b>{g['warn_limit']}</b> варнов → бан после <b>{g['warn_limit'] * 2}</b>\n"
        f"🐢 Медленный режим: {'выкл' if not g['slow_seconds'] else str(g['slow_seconds']) + ' с'}\n"
        f"📝 Стоп-слов: <b>{len(await get_words(chat_id, 'stop'))}</b>   "
        f"✅ Белых: <b>{len(await get_words(chat_id, 'allow'))}</b>\n"
        f"🕓 Обновлено: {fmt_dt(g['updated_at']) if g['updated_at'] else '—'}"
    )
    rows = [
        [Btn(text=("🟢 Защита ВКЛ" if g["enabled"] else "🔴 Защита ВЫКЛ"),
             callback_data=f"gv2:t:{chat_id}:enabled"),
         Btn(text=f"⚙️ Пресет: {g['preset']}", callback_data=f"gv2:p:{chat_id}")],
    ]
    grid = []
    for field, label in TOGGLES:
        grid.append(Btn(text=f"{_onoff(g[field])} {label}", callback_data=f"gv2:t:{chat_id}:{field}"))
    for i in range(0, len(grid), 2):
        rows.append(grid[i:i + 2])
    rows += [
        [Btn(text=f"🌊 Флуд: {g['flood_limit']}/{g['flood_window']}с", callback_data=f"gv2:v:{chat_id}:flood"),
         Btn(text=f"⚖️ Варнов до мута: {g['warn_limit']}", callback_data=f"gv2:v:{chat_id}:warn")],
        [Btn(text=f"🔇 Мут: {ck.human_sec(int(g['mute_minutes']) * 60)}", callback_data=f"gv2:v:{chat_id}:mute"),
         Btn(text=f"🐢 Слоу-мод: {g['slow_seconds'] or 'выкл'}", callback_data=f"gv2:v:{chat_id}:slow")],
        [Btn(text=f"🧩 Капча: {g['captcha_seconds']} с", callback_data=f"gv2:v:{chat_id}:captcha"),
         Btn(text=f"📣 Упоминаний: {g['mention_limit']}", callback_data=f"gv2:v:{chat_id}:mention")],
        [Btn(text="📝 Стоп-слова", callback_data=f"gv2:words:{chat_id}:stop"),
         Btn(text="✅ Белый список", callback_data=f"gv2:words:{chat_id}:allow")],
        [Btn(text="📜 Правила", callback_data=f"gv2:rules:{chat_id}"),
         Btn(text="👋 Приветствие", callback_data=f"gv2:welcome:{chat_id}")],
        [Btn(text="🌙 Время ночи", callback_data=f"gv2:night:{chat_id}"),
         Btn(text="📋 Лог-чат", callback_data=f"gv2:log:{chat_id}")],
        [Btn(text="📊 Статистика", callback_data=f"gv2:stats:{chat_id}"),
         Btn(text="🧰 Мод-панель", callback_data=f"pw:home:{chat_id}")],
    ]
    if int(g.get("lockdown_until") or 0) > ck.now():
        rows.append([Btn(text="🔓 Снять блокировку чата", callback_data=f"gv2:unlock:{chat_id}")])
    return text, Kb(inline_keyboard=rows)


@router.message(Command("shield", "guard2", "защита", "sec"))
@router.message(F.text.regexp(r"^\.guard(?:\s|$)"))
async def cmd_guard(message: Message, bot: Bot):
    if message.chat.type not in GROUPISH:
        return await message.reply("🛡 Защита настраивается в группе. Добавь меня в чат и напиши там /guard.")
    if not await ck.is_chat_admin(bot, message.chat.id, message.from_user.id):
        return await message.reply("⛔ Настраивать защиту могут только админы чата.")
    text, kb = await panel(message.chat.id)
    await message.reply(text, reply_markup=kb)


async def _guard_admin_gate(cq: CallbackQuery, chat_id: int) -> bool:
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        await ck.safe_answer(cq, "⛔ Нужны права админа чата", True)
        return False
    return True


@router.callback_query(F.data.startswith("gv2:home:"))
async def cb_home(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    text, kb = await panel(chat_id)
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("gv2:t:"))
async def cb_toggle(cq: CallbackQuery):
    _, _, chat_s, field = cq.data.split(":")
    chat_id = int(chat_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    g = await get_guard(chat_id, fresh=True)
    if field == "enabled":
        await patch_guard(chat_id, cq.from_user.id, enabled=0 if g["enabled"] else 1)
    elif field in DEFAULT_GUARD:
        await patch_guard(chat_id, cq.from_user.id, **{field: 0 if int(g.get(field) or 0) else 1})
    else:
        return await ck.safe_answer(cq, "Неизвестный параметр")
    await ck.safe_answer(cq, "Готово")
    text, kb = await panel(chat_id)
    await ck.safe_edit(cq.message, text, kb)


CYCLE = {
    "flood": [("flood_limit", [3, 4, 5, 6, 8, 10, 15, 20]), ("flood_window", [5, 10, 15, 20, 30, 60])],
    "warn": [("warn_limit", [1, 2, 3, 4, 5])],
    "mute": [("mute_minutes", [5, 15, 30, 60, 180, 1440])],
    "slow": [("slow_seconds", [0, 3, 5, 10, 20, 30, 60])],
    "captcha": [("captcha_seconds", [30, 60, 120, 300])],
    "mention": [("mention_limit", [3, 5, 8, 10, 20])],
}


@router.callback_query(F.data.startswith("gv2:v:"))
async def cb_value(cq: CallbackQuery):
    _, _, chat_s, kind = cq.data.split(":")
    chat_id = int(chat_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    g = await get_guard(chat_id, fresh=True)
    updates = {}
    if kind == "flood":
        seq = CYCLE["flood"]
        for field, values in seq:
            cur = int(g.get(field) or 0)
            nxt = next((v for v in values if v > cur), values[0])
            updates[field] = nxt
    elif kind in CYCLE:
        field, values = CYCLE[kind][0]
        cur = int(g.get(field) or 0)
        updates[field] = next((v for v in values if v > cur), values[0])
    else:
        return await ck.safe_answer(cq, "Неизвестный параметр")
    await patch_guard(chat_id, cq.from_user.id, **updates)
    await ck.safe_answer(cq, " · ".join(f"{k}={v}" for k, v in updates.items()))
    text, kb = await panel(chat_id)
    await ck.safe_edit(cq.message, text, kb)


@router.callback_query(F.data.startswith("gv2:p:"))
async def cb_preset_menu(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    kb = Kb(inline_keyboard=[
        [Btn(text="🕊 Мягкий", callback_data=f"gv2:set:{chat_id}:soft")],
        [Btn(text="⚖️ Средний", callback_data=f"gv2:set:{chat_id}:normal")],
        [Btn(text="🔒 Строгий", callback_data=f"gv2:set:{chat_id}:hard")],
        [Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")],
    ])
    await ck.safe_edit(cq.message, "⚙️ <b>Пресеты защиты</b>\n\nВыбери готовый набор — все параметры "
                                   "применятся сразу, дальше можно подправить любую кнопку.", kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("gv2:set:"))
async def cb_preset_apply(cq: CallbackQuery):
    _, _, chat_s, name = cq.data.split(":")
    chat_id = int(chat_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    preset = PRESETS.get(name)
    if not preset:
        return await ck.safe_answer(cq, "Нет такого пресета")
    await patch_guard(chat_id, cq.from_user.id, preset=name, enabled=1, **preset)
    await ck.safe_answer(cq, f"✅ Пресет «{name}» применён")
    text, kb = await panel(chat_id)
    await ck.safe_edit(cq.message, text, kb)


# ── стоп-слова ──
@router.callback_query(F.data.startswith("gv2:words:"))
async def cb_words(cq: CallbackQuery):
    _, _, chat_s, kind = cq.data.split(":")
    chat_id = int(chat_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    words = await get_words(chat_id, kind, fresh=True)
    rows = await ck.fetchall("SELECT id, word FROM guard_words WHERE chat_id=? AND kind=? ORDER BY id DESC LIMIT 30",
                             (chat_id, kind))
    kb_rows = [[Btn(text=f"❌ {w['word']}", callback_data=f"gv2:wdel:{chat_id}:{w['id']}:{kind}")] for w in rows]
    kb_rows.append([Btn(text="➕ Добавить", callback_data=f"gv2:wadd:{chat_id}:{kind}"),
                    Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")])
    title = "📝 Стоп-слова" if kind == "stop" else "✅ Белый список (ссылки разрешены)"
    await ck.safe_edit(cq.message, f"{title}\n\nВсего: <b>{len(words)}</b>\n"
                                   + "\n".join(f"• <code>{esc(w)}</code>" for w in words[:30]),
                       Kb(inline_keyboard=kb_rows))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("gv2:wadd:"))
async def cb_word_add(cq: CallbackQuery, state: FSMContext):
    _, _, chat_s, kind = cq.data.split(":")
    chat_id = int(chat_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    await state.set_state(GuardFSM.stopword if kind == "stop" else GuardFSM.allowword)
    await state.update_data(chat_id=chat_id, kind=kind)
    await ck.safe_edit(cq.message, "✍️ Пришли слово или фразу одним сообщением.\n"
                                   "<i>Можно несколько через запятую.</i>",
                       Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data=f"gv2:words:{chat_id}:{kind}")]]))
    await ck.safe_answer(cq)


@router.message(GuardFSM.stopword)
@router.message(GuardFSM.allowword)
async def msg_word(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id, kind = data.get("chat_id"), data.get("kind", "stop")
    await state.clear()
    if not chat_id or not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return
    added = 0
    for raw in re.split(r"[,;\n]+", message.text or ""):
        word = raw.strip().lower()
        if len(word) < 2:
            continue
        try:
            await ck.execute(
                "INSERT OR IGNORE INTO guard_words (chat_id, word, kind, created_at) VALUES (?,?,?,?)",
                (chat_id, word, kind, ck.now()))
            added += 1
        except Exception:  # noqa: BLE001
            pass
    ck.cache_drop(f"gwords:{chat_id}:{kind}")
    await message.reply(f"✅ Добавлено слов: {added}")
    text, kb = await panel(chat_id)
    await ck.send_safe(message.bot, chat_id, text, kb)


@router.callback_query(F.data.startswith("gv2:wdel:"))
async def cb_word_del(cq: CallbackQuery):
    _, _, chat_s, wid, kind = cq.data.split(":")
    chat_id = int(chat_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    await ck.execute("DELETE FROM guard_words WHERE id=? AND chat_id=?", (int(wid), chat_id))
    ck.cache_drop(f"gwords:{chat_id}:{kind}")
    await ck.safe_answer(cq, "Удалено")
    words = await get_words(chat_id, kind, fresh=True)
    rows = await ck.fetchall("SELECT id, word FROM guard_words WHERE chat_id=? AND kind=? ORDER BY id DESC LIMIT 30",
                             (chat_id, kind))
    kb_rows = [[Btn(text=f"❌ {w['word']}", callback_data=f"gv2:wdel:{chat_id}:{w['id']}:{kind}")] for w in rows]
    kb_rows.append([Btn(text="➕ Добавить", callback_data=f"gv2:wadd:{chat_id}:{kind}"),
                    Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")])
    title = "📝 Стоп-слова" if kind == "stop" else "✅ Белый список"
    await ck.safe_edit(cq.message, f"{title}\n\nВсего: <b>{len(words)}</b>", Kb(inline_keyboard=kb_rows))


# ── правила и приветствие ──
@router.callback_query(F.data.startswith("gv2:rules:"))
async def cb_rules(cq: CallbackQuery, state: FSMContext):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    g = await get_guard(chat_id, fresh=True)
    await state.set_state(GuardFSM.rules)
    await state.update_data(chat_id=chat_id)
    await ck.safe_edit(cq.message,
                       f"📜 <b>Правила чата</b>\n\nСейчас:\n{g.get('rules') or '<i>не заданы</i>'}\n\n"
                       "Пришли новый текст правил одним сообщением (HTML разрешён).\n"
                       "Команда <code>/rules</code> покажет их участникам.",
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.message(GuardFSM.rules)
async def msg_rules(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data.get("chat_id")
    await state.clear()
    if not chat_id:
        return
    await patch_guard(chat_id, message.from_user.id, rules=(message.html_text or "")[:3000])
    await message.reply("✅ Правила сохранены")


@router.callback_query(F.data.startswith("gv2:welcome:"))
async def cb_welcome(cq: CallbackQuery, state: FSMContext):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    g = await get_guard(chat_id, fresh=True)
    await state.set_state(GuardFSM.welcome)
    await state.update_data(chat_id=chat_id)
    await ck.safe_edit(cq.message,
                       f"👋 <b>Приветствие нового участника</b>\n\nСейчас:\n{g.get('welcome') or '<i>выключено</i>'}\n\n"
                       "Пришли текст. Подстановки: <code>{name}</code>, <code>{chat}</code>, <code>{rules}</code>.\n"
                       "Пустое сообщение (или «-») выключает приветствие.",
                       Kb(inline_keyboard=[
                           [Btn(text="♻️ Шаблон", callback_data=f"gv2:wTPL:{chat_id}")],
                           [Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("gv2:wTPL:"))
async def cb_welcome_tpl(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    await patch_guard(chat_id, cq.from_user.id,
                      welcome="👋 Добро пожаловать, {name}!\n\nТы в чате <b>{chat}</b>. "
                              "Перед общением прочитай правила — кнопка ниже.")
    await ck.safe_answer(cq, "✅ Шаблон установлен")
    text, kb = await panel(chat_id)
    await ck.safe_edit(cq.message, text, kb)


@router.message(GuardFSM.welcome)
async def msg_welcome(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data.get("chat_id")
    await state.clear()
    if not chat_id:
        return
    text = (message.html_text or "").strip()
    if text in ("-", "—", "нет", "off", "выкл"):
        text = ""
    await patch_guard(chat_id, message.from_user.id, welcome=text[:1500])
    await message.reply("✅ Приветствие сохранено" if text else "✅ Приветствие выключено")


@router.message(Command("rules", "правила"))
async def cmd_rules(message: Message):
    if message.chat.type not in GROUPISH:
        return
    g = await get_guard(message.chat.id)
    if not g.get("rules"):
        return await message.reply("📜 Правила в этом чате пока не заданы.")
    await message.reply(f"📜 <b>Правила чата «{esc(message.chat.title or '')}»</b>\n\n{g['rules']}")


# ── ночной режим, лог-чат ──
@router.callback_query(F.data.startswith("gv2:night:"))
async def cb_night(cq: CallbackQuery, state: FSMContext):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    g = await get_guard(chat_id, fresh=True)
    await state.set_state(GuardFSM.night)
    await state.update_data(chat_id=chat_id)
    await ck.safe_edit(cq.message,
                       f"🌙 <b>Ночной режим</b>\n\nСейчас: {_onoff(g['night_mode'])} "
                       f"{g['night_from']}–{g['night_to']}\n\n"
                       "Пришли интервал в формате <code>23:00-07:00</code> (МСК).",
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.message(GuardFSM.night)
async def msg_night(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data.get("chat_id")
    await state.clear()
    if not chat_id:
        return
    m = re.match(r"\s*(\d{1,2}:\d{2})\s*[-–—]\s*(\d{1,2}:\d{2})", message.text or "")
    if not m:
        return await message.reply("❌ Формат: 23:00-07:00")
    await patch_guard(chat_id, message.from_user.id, night_from=m.group(1), night_to=m.group(2))
    await message.reply(f"✅ Ночной режим: {m.group(1)}–{m.group(2)} (МСК)")


@router.callback_query(F.data.startswith("gv2:log:"))
async def cb_log(cq: CallbackQuery, state: FSMContext):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    await state.set_state(GuardFSM.log_chat)
    await state.update_data(chat_id=chat_id)
    await ck.safe_edit(cq.message,
                       "📋 <b>Лог-чат</b>\n\nПришли <code>ID</code> канала/чата для журнала "
                       "(бот должен быть там админом) или <code>0</code>, чтобы отключить.\n"
                       "Также можно ответить на любое сообщение нужного канала и написать «тут».",
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.message(GuardFSM.log_chat)
async def msg_log_chat(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data.get("chat_id")
    await state.clear()
    if not chat_id:
        return
    raw = (message.text or "").strip()
    if raw.lower() in ("тут", "here") and message.reply_to_message:
        target = message.reply_to_message.sender_chat.id if message.reply_to_message.sender_chat else chat_id
    else:
        try:
            target = int(raw)
        except ValueError:
            return await message.reply("❌ Нужен числовой ID или «0»")
    await patch_guard(chat_id, message.from_user.id, log_chat_id=max(0, target))
    await message.reply(f"✅ Лог-чат: <code>{target or 'выключен'}</code>")


# ── статистика ──
@router.callback_query(F.data.startswith("gv2:stats:"))
async def cb_stats(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    today = ck.now() - 86400
    total = await ck.fetchone("SELECT COUNT(*) AS n FROM guard_actions WHERE chat_id=?", (chat_id,))
    day = await ck.fetchone("SELECT COUNT(*) AS n FROM guard_actions WHERE chat_id=? AND ts>=?",
                            (chat_id, today))
    top = await ck.fetchall(
        "SELECT user_id, COUNT(*) AS n FROM guard_actions WHERE chat_id=? AND user_id>0 "
        "AND action IN ('warn','mute','ban','purge_delete','captcha_kick') "
        "GROUP BY user_id ORDER BY n DESC LIMIT 5", (chat_id,))
    kinds = await ck.fetchall(
        "SELECT action, COUNT(*) AS n FROM guard_actions WHERE chat_id=? GROUP BY action ORDER BY n DESC LIMIT 8",
        (chat_id,))
    lines = ["📊 <b>Статистика защиты</b>\n",
             f"Всего действий: <b>{total['n'] if total else 0}</b>",
             f"За сутки: <b>{day['n'] if day else 0}</b>\n",
             "<b>По типам:</b>"]
    lines += [f"• {esc(k['action'])} — {k['n']}" for k in kinds] or ["• пока пусто"]
    if top:
        lines.append("\n<b>Топ нарушителей:</b>")
        for t in top:
            name = await db.get_user(t["user_id"])
            label = (name or {}).get("full_name") or str(t["user_id"])
            lines.append(f"• {mention(t['user_id'], label)} — {t['n']}")
    kb = Kb(inline_keyboard=[
        [Btn(text="🧹 Сбросить варны у всех", callback_data=f"gv2:resetall:{chat_id}")],
        [Btn(text="◀️ Назад", callback_data=f"gv2:home:{chat_id}")],
    ])
    await ck.safe_edit(cq.message, "\n".join(lines), kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("gv2:resetall:"))
async def cb_reset_all(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[2])
    if not await _guard_admin_gate(cq, chat_id):
        return
    await ck.execute("DELETE FROM guard_warns WHERE chat_id=?", (chat_id,))
    await ck.safe_answer(cq, "✅ Все предупреждения сброшены")


# ── быстрые действия из уведомления ──
@router.callback_query(F.data.startswith("gv2:unmute:"))
async def cb_unmute(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    try:
        await bot.restrict_chat_member(chat_id, user_id, permissions=FREE_PERMS)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await reset_warns(chat_id, user_id)
    await log_action(chat_id, user_id, "unmute", "вручную", cq.from_user.id)
    await ck.safe_answer(cq, "🔊 Мут снят, варны сброшены")


@router.callback_query(F.data.startswith("gv2:reset:"))
async def cb_reset_user(cq: CallbackQuery):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    await reset_warns(chat_id, user_id)
    await ck.safe_answer(cq, "😐 Предупреждения сброшены")


@router.callback_query(F.data.startswith("gv2:ban:"))
async def cb_ban(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await _guard_admin_gate(cq, chat_id):
        return
    try:
        await bot.ban_chat_member(chat_id, user_id)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await log_action(chat_id, user_id, "ban", "вручную", cq.from_user.id)
    await ck.safe_answer(cq, "🚫 Забанен")


# ═════════════════════════ инициализация ═════════════════════════
async def init_guard_pro() -> None:
    """Ставит дефолтные настройки уже известным чатам (без включения защиты)."""
    try:
        await ck.execute(
            "INSERT OR IGNORE INTO guard_v2 (chat_id, enabled, preset, updated_at) "
            "SELECT chat_id, 0, 'normal', ? FROM bot_chats WHERE chat_type IN ('group','supergroup')",
            (ck.now(),))
    except Exception as exc:  # noqa: BLE001
        log.debug("init_guard_pro: %s", exc)
    log.info("Guard Pro готов")
