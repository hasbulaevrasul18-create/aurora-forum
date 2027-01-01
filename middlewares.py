import datetime
import re
import time
from collections import defaultdict, deque

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message

import config
import levels
from db import db
from utils import esc, fmt_dt, mention

_seen: dict[int, tuple] = {}  # кеш (username, full_name), чтобы не дёргать БД на каждое сообщение

_guard_activity = defaultdict(deque)  # (chat_id, user_id) -> timestamps
_LINK_RE = re.compile(r"(https?://|www\\.|t\\.me/|telegram\\.me/)", re.IGNORECASE)


def today_str() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).strftime("%Y-%m-%d")


async def _touch(user):
    if user is None or user.is_bot:
        return
    key = (user.username, user.full_name)
    if _seen.get(user.id) != key:
        await db.get_or_create_user(user.id, user.username, user.full_name)
        _seen[user.id] = key


def _mute_text(mute: dict, short: bool = False) -> str:
    until = "навсегда" if not mute["until_ts"] else f"до {fmt_dt(mute['until_ts'])} (МСК)"
    reason = f"\nПричина: {mute['reason']}" if mute.get("reason") else ""
    if short:
        return f"🔇 Ты в муте {until}.{reason}"[:200]
    return f"🔇 <b>Ты в муте</b> {until}.{esc(reason)}\n\nПока мут действует, бот тебе не отвечает."


class Tracker(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message):
            uid = event.from_user.id if event.from_user else None
            if uid and uid != config.OWNER_ID and await db.bl_check(uid):
                try:
                    await event.answer("🚫 Ты в ЧС бота. Ничего не можешь делать.")
                except Exception:
                    pass
                return
            if uid and uid != config.OWNER_ID:
                mute = await db.bot_mute_get(uid)
                if mute:
                    if event.chat.type == ChatType.PRIVATE:
                        try:
                            await event.answer(_mute_text(mute))
                        except Exception:
                            pass
                    return
            await _touch(event.from_user)
            if event.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
                # Дополнительная защита чата включается администратором командой /guard on.
                if uid and event.from_user and not event.from_user.is_bot and not event.sender_chat:
                    try:
                        guard = await db.chat_guard_get(event.chat.id)
                        if guard.get("enabled"):
                            member = await event.bot.get_chat_member(event.chat.id, uid)
                            is_admin = member.status in {"administrator", "creator"}
                            if not is_admin:
                                text_body = event.text or event.caption or ""
                                if guard.get("links") and _LINK_RE.search(text_body):
                                    await event.delete()
                                    await db.suspicious_add(uid, "chat_link", f"chat={event.chat.id}", 2)
                                    return
                                key = (event.chat.id, uid)
                                now = time.monotonic()
                                bucket = _guard_activity[key]
                                while bucket and now - bucket[0] > int(guard.get("flood_window", 10)):
                                    bucket.popleft()
                                bucket.append(now)
                                if len(bucket) > int(guard.get("flood_limit", 6)):
                                    await event.delete()
                                    await db.suspicious_add(uid, "chat_flood", f"chat={event.chat.id}; count={len(bucket)}", 3)
                                    return
                    except Exception:
                        # Сбой защитного фильтра не должен ломать обработку остальных функций бота.
                        pass
                # мут в чате работает и в обычных группах (без супергруппы): бот удаляет сообщения замученного
                if uid and uid != config.OWNER_ID and not event.sender_chat:
                    try:
                        if await db.chat_mute_active(event.chat.id, uid):
                            try:
                                await event.delete()
                            except Exception:
                                pass
                            return
                    except Exception:
                        pass
                try:
                    await db.add_known_chat(event.chat.id, event.chat.title or "", event.chat.type.value)
                    if event.from_user and not event.from_user.is_bot and not (event.text or "").startswith("/"):
                        await db.track_message(event.chat.id, event.from_user.id, today_str())
                        up = await levels.on_message_xp(event.from_user.id)      # ⭐ XP за активность в чате
                        if up:
                            try:
                                await event.reply(f"{mention(event.from_user.id, event.from_user.full_name)}\n{levels.lvlup_text(up)}")
                            except Exception:
                                pass
                except Exception:
                    pass
        elif isinstance(event, CallbackQuery):
            if event.from_user.id != config.OWNER_ID and await db.bl_check(event.from_user.id):
                try:
                    await event.answer("🚫 Ты в ЧС бота", show_alert=True)
                except Exception:
                    pass
                return
            if event.from_user.id != config.OWNER_ID:
                mute = await db.bot_mute_get(event.from_user.id)
                if mute:
                    try:
                        await event.answer(_mute_text(mute, short=True), show_alert=True)
                    except Exception:
                        pass
                    return
            await _touch(event.from_user)
        return await handler(event, data)
