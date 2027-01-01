import datetime
import re
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.filters import Command
from aiogram.types import ChatMemberUpdated, ChatPermissions, Message

import config
from db import db
from utils import esc, mention

router = Router()
GROUPS = (ChatType.GROUP, ChatType.SUPERGROUP)

_UNITS = {
    "s": 1, "с": 1, "сек": 1,
    "m": 60, "м": 60, "мин": 60,
    "h": 3600, "ч": 3600, "час": 3600,
    "d": 86400, "д": 86400, "дн": 86400,
    "w": 604800, "н": 604800, "нед": 604800,
}
_FOREVER = {"forever", "навсегда", "perm", "permanent", "0", "inf"}


def parse_duration(s):
    """Берёт ПЕРВОЕ слово: '10m', '2ч', '1d'. Без единицы — минуты. -1 = навсегда/не указано."""
    if not s:
        return -1
    first = s.lower().strip().split()[0] if s.strip() else ""
    if first in _FOREVER:
        return -1
    m = re.fullmatch(r"(\d+)\s*([a-zа-я]*)", first)
    if not m:
        return -1
    unit = m.group(2) or "m"
    mult = _UNITS.get(unit)
    if mult is None:
        return -1
    return int(m.group(1)) * mult


def reason_part(s):
    """Причина = всё, кроме первого слова, если оно было временем."""
    if not s:
        return ""
    parts = s.split(maxsplit=1)
    if parse_duration(parts[0]) != -1 or parts[0].lower() in _FOREVER:
        return parts[1] if len(parts) > 1 else ""
    return s


def fmt_duration(sec):
    if sec < 0:
        return "навсегда"
    if sec < 60:
        return f"{sec} сек"
    if sec < 3600:
        return f"{sec // 60} мин"
    if sec < 86400:
        return f"{sec // 3600} ч"
    return f"{sec // 86400} д"


async def can_moderate(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Владелец бота или владелец (создатель) чата."""
    if user_id == config.OWNER_ID:
        return True
    try:
        return (await bot.get_chat_member(chat_id, user_id)).status == ChatMemberStatus.CREATOR
    except Exception:
        return False


def _extract_target(message: Message):
    parts = (message.text or "").split(maxsplit=2)
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user.id, (" ".join(parts[1:]) if len(parts) > 1 else "")
    if len(parts) < 2:
        return None, ""
    t = parts[1].lstrip("@")
    return (int(t) if t.isdigit() else t), (parts[2] if len(parts) > 2 else "")


async def _resolve(target):
    if isinstance(target, int):
        return target
    u = await db.get_user_by_username(target)
    return u["user_id"] if u else None


async def _guard(message: Message, bot: Bot, need_target=True):
    """Общая проверка: группа, права, цель. Возвращает (uid, rest) или None."""
    if message.chat.type not in GROUPS or not await can_moderate(bot, message.chat.id, message.from_user.id):
        return None
    if not need_target:
        return 0, ""
    target, rem = _extract_target(message)
    if not target:
        await message.reply("❌ Укажи @user или ответь на сообщение")
        return None
    uid = await _resolve(target)
    if not uid:
        await message.reply("❌ Не найден (пользователь должен был писать в чат при мне)")
        return None
    return uid, rem


@router.message(Command("ban", "бан"))
async def cmd_ban(message: Message, bot: Bot):
    g = await _guard(message, bot)
    if not g:
        return
    uid, rem = g
    sec = parse_duration(rem)
    until = int(time.time()) + sec if sec > 0 else 0
    try:
        await bot.ban_chat_member(message.chat.id, uid, until_date=until or None)
    except Exception as e:
        return await message.reply(f"❌ {esc(e)}")
    await db.add_ban(message.chat.id, uid, until, reason_part(rem))
    await db.log(message.from_user.id, "ban", f"chat={message.chat.id} user={uid}")
    await message.reply(f"🔨 Забанен <code>{uid}</code> на {fmt_duration(sec if sec > 0 else -1)}")


@router.message(Command("unban", "разбан"))
async def cmd_unban(message: Message, bot: Bot):
    g = await _guard(message, bot)
    if not g:
        return
    uid, _ = g
    try:
        await bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
    except Exception as e:
        return await message.reply(f"❌ {esc(e)}")
    await db.remove_ban(message.chat.id, uid)
    await message.reply(f"✅ Разбанен <code>{uid}</code>")


@router.message(Command("kick", "кик"))
async def cmd_kick(message: Message, bot: Bot):
    g = await _guard(message, bot)
    if not g:
        return
    uid, _ = g
    try:
        await bot.ban_chat_member(message.chat.id, uid)
        await bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
    except Exception as e:
        return await message.reply(f"❌ {esc(e)}")
    await db.log(message.from_user.id, "kick", f"chat={message.chat.id} user={uid}")
    await message.reply(f"👢 Кикнут <code>{uid}</code>")


def _is_supergroup_only(e: Exception) -> bool:
    t = str(e).lower()
    return "supergroup" in t or "only for supergroups" in t or "method is available" in t


async def _bot_can_delete(bot: Bot, chat_id: int) -> bool:
    try:
        me = await bot.get_chat_member(chat_id, bot.id)
        return me.status == ChatMemberStatus.CREATOR or (
            me.status == ChatMemberStatus.ADMINISTRATOR and bool(getattr(me, "can_delete_messages", False)))
    except Exception:
        return False


@router.message(Command("mute", "мут"))
async def cmd_mute(message: Message, bot: Bot):
    """Мут работает и в обычной группе: если Telegram не даёт ограничить (только супергруппы),
    бот сам удаляет сообщения замученного (нужны права админа с удалением сообщений)."""
    g = await _guard(message, bot)
    if not g:
        return
    uid, rem = g
    sec = parse_duration(rem)
    until = int(time.time()) + sec if sec > 0 else 0
    soft = False
    try:
        await bot.restrict_chat_member(message.chat.id, uid, permissions=ChatPermissions(can_send_messages=False), until_date=until or None)
    except Exception as e:
        if not _is_supergroup_only(e):
            return await message.reply(f"❌ {esc(e)}")
        soft = True
    await db.add_mute(message.chat.id, uid, until, reason_part(rem))
    await db.log(message.from_user.id, "mute", f"chat={message.chat.id} user={uid} soft={int(soft)}")
    text = f"🔇 Замучен <code>{uid}</code> на {fmt_duration(sec if sec > 0 else -1)}"
    if soft:
        text += "\n<i>Обычная группа: бот будет удалять его сообщения.</i>"
        if not await _bot_can_delete(bot, message.chat.id):
            text += "\n⚠️ Сделай бота админом с правом «Удаление сообщений», иначе мут не сработает."
    await message.reply(text)


@router.message(Command("unmute", "размут"))
async def cmd_unmute(message: Message, bot: Bot):
    g = await _guard(message, bot)
    if not g:
        return
    uid, _ = g
    err = None
    try:
        await bot.restrict_chat_member(
            message.chat.id, uid,
            permissions=ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True, can_send_photos=True,
                can_send_videos=True, can_send_video_notes=True, can_send_voice_notes=True, can_send_polls=True,
                can_send_other_messages=True, can_add_web_page_previews=True,
            ),
        )
    except Exception as e:
        if not _is_supergroup_only(e):
            err = e
    await db.remove_mute(message.chat.id, uid)   # снимаем мут бота в любом случае
    await message.reply(f"✅ Размучен <code>{uid}</code>" + (f"\n⚠️ Telegram: {esc(err)}" if err else ""))


def _until(ts):
    return "навсегда" if ts == 0 else datetime.datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")


@router.message(Command("bans", "баны"))
async def cmd_bans(message: Message):
    if message.chat.type not in GROUPS:
        return
    items = await db.get_bans(message.chat.id)
    if not items:
        return await message.reply("Банов нет")
    await message.reply("\n".join(f"🔨 <code>{b['user_id']}</code> до {_until(b['until_ts'])}" for b in items))


@router.message(Command("mutes", "муты"))
async def cmd_mutes(message: Message):
    if message.chat.type not in GROUPS:
        return
    items = await db.get_mutes(message.chat.id)
    if not items:
        return await message.reply("Мутов нет")
    await message.reply("\n".join(f"🔇 <code>{m['user_id']}</code> до {_until(m['until_ts'])}" for m in items))


# ═══════════════════════ РОЛИ В ЧАТЕ ═══════════════════════
# Роли — просто подписи (ничего не дают). Выдавать/снимать может только владелец чата
# (создатель группы) и владелец бота. Смотреть могут все.
ROLE_DENIED = "⛔ Выдавать и снимать роли может только владелец чата."


def _who(r: dict) -> str:
    name = r.get("full_name") or (f"@{r['username']}" if r.get("username") else str(r["user_id"]))
    return mention(r["user_id"], name)


@router.message(Command("роль", "role"))
async def cmd_role(message: Message, bot: Bot):
    """/роль @user Название — выдать (владелец). /роль [@user] — посмотреть роль."""
    if message.chat.type not in GROUPS:
        return
    target, rem = _extract_target(message)
    rem = rem.strip()
    if rem:  # выдача
        if not await can_moderate(bot, message.chat.id, message.from_user.id):
            return await message.reply(ROLE_DENIED)
        if not target:
            return await message.reply("❌ Укажи @user или ответь на сообщение: <code>/роль @user Название</code>")
        uid = await _resolve(target)
        if not uid:
            return await message.reply("❌ Не найден (пользователь должен был писать в чат при мне)")
        role = rem[:40]
        await db.set_role(message.chat.id, uid, role)
        await db.log(message.from_user.id, "role_set", f"chat={message.chat.id} user={uid} role={role}")
        u = await db.get_user(uid)
        return await message.reply(f"✅ {mention(uid, (u or {}).get('full_name') or str(uid))} теперь: <b>{esc(role)}</b>")
    # просмотр
    uid = message.from_user.id
    if target:
        uid = await _resolve(target)
        if not uid:
            return await message.reply("❌ Не найден")
    role = await db.get_role(message.chat.id, uid)
    u = await db.get_user(uid)
    name = mention(uid, (u or {}).get("full_name") or str(uid))
    await message.reply(f"🎭 Роль {name}: <b>{esc(role)}</b>" if role else f"🎭 У {name} нет роли")


@router.message(Command("roles", "роли"))
async def cmd_roles(message: Message):
    if message.chat.type not in GROUPS:
        return
    items = await db.get_roles_named(message.chat.id)
    if not items:
        return await message.reply("🎭 Ролей в чате пока нет.\nВладелец чата выдаёт их так: <code>/роль @user Название</code>")
    groups: dict[str, list[str]] = {}
    for r in items:
        groups.setdefault(r["role"], []).append(_who(r))
    lines = [f"🎭 <b>Роли чата</b> ({len(items)})\n"]
    for role, people in groups.items():
        lines.append(f"<b>{esc(role)}</b> — {', '.join(people)}")
    await message.reply("\n".join(lines))


@router.message(Command("unrole", "снятьроль"))
async def cmd_unrole(message: Message, bot: Bot):
    if message.chat.type not in GROUPS:
        return
    if not await can_moderate(bot, message.chat.id, message.from_user.id):
        return await message.reply(ROLE_DENIED)
    target, _ = _extract_target(message)
    if not target:
        return await message.reply("❌ Укажи @user или ответь на сообщение")
    uid = await _resolve(target)
    if not uid:
        return await message.reply("❌ Не найден")
    if not await db.get_role(message.chat.id, uid):
        return await message.reply("ℹ️ У него и так нет роли")
    await db.remove_role(message.chat.id, uid)
    await db.log(message.from_user.id, "role_remove", f"chat={message.chat.id} user={uid}")
    await message.reply(f"✅ Роль снята с <code>{uid}</code>")


# ═══════════════════ БОТА ДОБАВИЛИ / УДАЛИЛИ ИЗ ЧАТА ═══════════════════
@router.my_chat_member()
async def on_bot_membership(event: ChatMemberUpdated):
    """Держим актуальный список чатов для рассылки."""
    if event.chat.type not in GROUPS:
        return
    status = event.new_chat_member.status
    if status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.RESTRICTED):
        await db.add_known_chat(event.chat.id, event.chat.title or "", event.chat.type.value)
    elif status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
        await db.remove_known_chat(event.chat.id)


# ═══════════ ГРУППА СТАЛА СУПЕРГРУППОЙ (новый chat_id) ═══════════
@router.message(F.migrate_to_chat_id | F.migrate_from_chat_id)
async def on_chat_migrated(message: Message):
    """Чтобы рассылка, муты, роли и статистика не потерялись при смене id чата."""
    old = message.migrate_from_chat_id or message.chat.id
    new = message.migrate_to_chat_id or message.chat.id
    await db.migrate_chat(old, new)
