"""🧰 POWER TOOLS — модерация и «фишки» чата на инлайн-кнопках и точках.

Команды (работают в группах, нужны права админа чата или владельца бота):

  .mod / /mod           — мод-панель (ответом на сообщение — панель по этому человеку)
  .mute [10m] [причина] — мут + режим «удалять всё, что он пишет»
  .unmute               — снять мут и режим очистки
  .wipe                 — включить/выключить режим «удалять всё, что пишет человек»
  .purge [N]            — удалить последние N сообщений (по умолчанию 20)
  .del                  — удалить сообщение, на которое ответили
  .ban [время] / .unban / .kick
  .warn [причина] / .warns / .resetwarns
  .ro / .rw             — read-only чат (закрыть/открыть сообщения)
  .slow [сек]           — медленный режим на стороне бота (0 — выключить)
  .pin / .unpin
  .spam [N] [текст]     — N сообщений от бота (по умолчанию 5, максимум 30)
  .spamstop             — остановить спам
  .tag [N]              — позвать до N случайных участников
  .say <текст>          — сказать от имени бота
  .anon <текст>         — сказать от имени бота анонимно (без автора)
  .hide                 — удалить сообщение автора и опубликовать его анонимно
  .id / .info           — ID чата, автора, карточка участника
  .stats                — активность чата за сегодня
  .roll 2d6 / .8ball / .choose a|b / .coin — развлечения
  .help / /modhelp      — список возможностей с кнопками

Все действия дублируются кнопками: после .mute бот присылает панель с
длительностями, снятием, очисткой сообщений и баном — мышкой, без ввода.
"""
from __future__ import annotations

import asyncio
import html
import random
import re
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.types import CallbackQuery, ChatPermissions, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
from aiogram.types import Message

import chatkit as ck
import config
from db import db
from utils import esc, mention

router = Router(name="chat_power")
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

MAX_SPAM = 30
_spam_lock: dict[tuple[int, int], float] = {}
_dot = lambda cmd: re.compile(rf"^\.{cmd}(?:\s|$)", re.I | re.U)  # noqa: E731   # только точка!


def _reply_target(message: Message) -> tuple[int | None, str]:
    """(user_id, name) из ответа на сообщение."""
    rt = message.reply_to_message
    if not rt:
        return None, ""
    if rt.sender_chat:
        return None, rt.sender_chat.title or ""
    if rt.from_user:
        return rt.from_user.id, rt.from_user.full_name
    return None, ""


async def _gate(message: Message, bot: Bot, silent: bool = False) -> bool:
    if message.chat.type not in GROUPISH:
        if not silent:
            await message.reply("🧰 Команда работает в группах.")
        return False
    if not await ck.is_chat_admin(bot, message.chat.id, message.from_user.id):
        if not silent:
            await message.reply("⛔ Нужны права администратора чата.")
        return False
    return True


# ═════════════════════════ мут + «удалять всё» ═════════════════════════
async def apply_mute(bot: Bot, chat_id: int, user_id: int, seconds: int, reason: str = "",
                     purge_mode: bool = True) -> bool:
    until = 0 if seconds < 0 else ck.now() + max(30, seconds)
    ok = True
    try:
        await bot.restrict_chat_member(chat_id, user_id, permissions=MUTE_PERMS, until_date=until or None)
    except Exception as exc:  # noqa: BLE001
        ok = False
        await guard_log(chat_id, user_id, "mute_fail", str(exc)[:150])
    if purge_mode:
        await ck.execute(
            "INSERT OR REPLACE INTO purge_rules (chat_id, user_id, until_ts, silent, created_by, created_at) "
            "VALUES (?,?,?,?,?,?)", (chat_id, user_id, until, 1, 0, ck.now()))
    await guard_log(chat_id, user_id, "mute", reason or ck.fmt_until(until))
    # копим предупреждения в общей таблице защиты (если модуль guard установлен)
    try:
        import guard_pro
        await guard_pro.log_action(chat_id, user_id, "mute", reason)
    except Exception:  # noqa: BLE001
        pass
    return ok


async def guard_log(chat_id: int, user_id: int, action: str, reason: str = "", actor_id: int = 0) -> None:
    try:
        await ck.execute(
            "INSERT INTO guard_actions (chat_id, user_id, action, reason, actor_id, ts) VALUES (?,?,?,?,?,?)",
            (chat_id, user_id, action, reason[:200], actor_id, ck.now()))
    except Exception:  # noqa: BLE001
        pass


async def remove_mute(bot: Bot, chat_id: int, user_id: int) -> None:
    try:
        await bot.restrict_chat_member(chat_id, user_id, permissions=FREE_PERMS)
    except Exception as exc:  # noqa: BLE001
        await guard_log(chat_id, user_id, "unmute_fail", str(exc)[:150])
    await ck.execute("DELETE FROM purge_rules WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    await guard_log(chat_id, user_id, "unmute")


def mute_kb(chat_id: int, user_id: int, purge: bool = True) -> Kb:
    return Kb(inline_keyboard=[
        [Btn(text="5 мин", callback_data=f"pw:m:{chat_id}:{user_id}:300"),
         Btn(text="15 мин", callback_data=f"pw:m:{chat_id}:{user_id}:900"),
         Btn(text="1 час", callback_data=f"pw:m:{chat_id}:{user_id}:3600")],
        [Btn(text="6 часов", callback_data=f"pw:m:{chat_id}:{user_id}:21600"),
         Btn(text="1 день", callback_data=f"pw:m:{chat_id}:{user_id}:86400")],
        [Btn(text="🔇 Навсегда", callback_data=f"pw:m:{chat_id}:{user_id}:-1"),
         Btn(text="🔊 Снять мут", callback_data=f"pw:um:{chat_id}:{user_id}")],
        [Btn(text=("🧹 Удалять его сообщения: ВКЛ" if purge else "🧹 Удалять его сообщения: ВЫКЛ"),
             callback_data=f"pw:wp:{chat_id}:{user_id}")],
        [Btn(text="🚫 Забанить", callback_data=f"pw:ban:{chat_id}:{user_id}"),
         Btn(text="⚠️ Варн", callback_data=f"pw:warn:{chat_id}:{user_id}")],
    ])


@router.message(StateFilter(None), F.text.regexp(_dot("mute")))
async def cmd_mute(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    arg = (message.text or "").split(maxsplit=1)
    rest = arg[1] if len(arg) > 1 else ""
    if not uid:
        parts = rest.split(maxsplit=1)
        if parts and (parts[0].startswith("@") or parts[0].isdigit()):
            target = parts[0].lstrip("@")
            u = await db.find_user(target)
            if u:
                uid, name = u["user_id"], u.get("full_name") or target
            rest = parts[1] if len(parts) > 1 else ""
    if not uid:
        return await message.reply("🔇 Ответь на сообщение человека (или укажи @username) и напиши <code>.mute 1h причина</code>",
                                   reply_markup=Kb(inline_keyboard=[[Btn(text="❓ Кого замутить?", callback_data="pw:hint")]]))
    if uid == bot.id or uid == config.OWNER_ID:
        return await message.reply("😅 Этого пользователя мутить нельзя.")
    secs = ck.parse_duration(rest.split(maxsplit=1)[0]) if rest else 3600
    reason = ""
    if rest:
        bits = rest.split(maxsplit=1)
        reason = bits[1] if len(bits) > 1 else ""
    secs = 3600 if secs == 0 else secs
    await apply_mute(bot, message.chat.id, uid, secs, reason)
    await ck.safe_delete(message)
    text = (f"🔇 {mention(uid, name)} — мут {ck.fmt_until(0 if secs < 0 else ck.now() + secs)}\n"
            f"{('Причина: ' + esc(reason)) if reason else ''}\n"
            "<i>Все его новые сообщения будут удаляться автоматически.</i>")
    await message.answer(text, reply_markup=mute_kb(message.chat.id, uid))


@router.message(StateFilter(None), F.text.regexp(_dot("unmute")))
async def cmd_unmute(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    if not uid:
        arg = (message.text or "").split(maxsplit=1)
        if len(arg) > 1:
            u = await db.find_user(arg[1].split()[0].lstrip("@"))
            uid = u["user_id"] if u else None
            name = (u or {}).get("full_name", "")
    if not uid:
        return await message.reply("🔊 Ответь на сообщение того, с кого снять мут.")
    await remove_mute(bot, message.chat.id, uid)
    await ck.safe_delete(message)
    await message.answer(f"🔊 {mention(uid, name)} — мут снят, сообщения снова сохраняются.")


@router.message(StateFilter(None), Command("wipe"))
@router.message(StateFilter(None), F.text.regexp(_dot("wipe")))
async def cmd_wipe(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    if not uid:
        return await message.reply("🧹 Ответь на сообщение человека, чьи сообщения нужно удалять.")
    row = await ck.fetchone("SELECT until_ts FROM purge_rules WHERE chat_id=? AND user_id=?",
                            (message.chat.id, uid))
    if row:
        await ck.execute("DELETE FROM purge_rules WHERE chat_id=? AND user_id=?", (message.chat.id, uid))
        await message.reply(f"🧹 Режим очистки для {mention(uid, name)} <b>выключен</b>.")
    else:
        await apply_mute(bot, message.chat.id, uid, -1, "режим очистки", purge_mode=True)
        await ck.execute("UPDATE purge_rules SET until_ts=0 WHERE chat_id=? AND user_id=?", (message.chat.id, uid))
        await message.reply(f"🧹 Всё, что пишет {mention(uid, name)}, теперь <b>удаляется</b>.\n"
                            "Для большинства случаев достаточно мута — они работают вместе.")


# ═════════════════════════ очистка сообщений ═════════════════════════
async def purge_range(bot: Bot, chat_id: int, from_id: int, to_id: int) -> int:
    """Удаляет сообщения по id (батчами по 100). Возвращает сколько удалось."""
    deleted = 0
    ids = list(range(max(1, from_id), to_id + 1))
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            await bot.delete_messages(chat_id, chunk)
            deleted += len(chunk)
            continue
        except Exception:  # noqa: BLE001 — батч не прошёл, пробуем по одному
            pass
        for mid in chunk:
            if await ck.safe_delete_id(bot, chat_id, mid):
                deleted += 1
        await asyncio.sleep(0.05)
    return deleted


@router.message(StateFilter(None), Command("purge"))
@router.message(StateFilter(None), F.text.regexp(_dot("purge")))
async def cmd_purge(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    arg = (message.text or "").split(maxsplit=1)
    try:
        n = int(arg[1]) if len(arg) > 1 else 20
    except ValueError:
        n = 20
    n = max(1, min(n, 200))
    start = max(1, message.message_id - n)
    own = message.message_id
    await ck.safe_delete(message)
    deleted = await purge_range(bot, message.chat.id, start, own - 1)
    note = await ck.send_safe(bot, message.chat.id, f"🧹 Удалено сообщений: <b>{deleted}</b>")
    if note:
        asyncio.ensure_future(_later_delete(bot, message.chat.id, note.message_id, 10))
    await guard_log(message.chat.id, 0, "purge", f"n={deleted}", message.from_user.id)


async def _later_delete(bot: Bot, chat_id: int, message_id: int, after: int) -> None:
    await asyncio.sleep(after)
    await ck.safe_delete_id(bot, chat_id, message_id)


@router.message(StateFilter(None), F.text.regexp(_dot("del")))
async def cmd_del(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    rt = message.reply_to_message
    if not rt:
        return await message.reply("🗑 Ответь на сообщение, которое нужно удалить.")
    await ck.safe_delete_id(bot, message.chat.id, rt.message_id)
    await ck.safe_delete(message)


# ═════════════════════════ баны / кики / варны ═════════════════════════
@router.message(StateFilter(None), F.text.regexp(_dot("ban")))
async def cmd_ban(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    arg = (message.text or "").split(maxsplit=1)
    rest = arg[1] if len(arg) > 1 else ""
    if uid is None and rest and (rest.split()[0].startswith("@") or rest.split()[0].isdigit()):
        u = await db.find_user(rest.split()[0].lstrip("@"))
        if u:
            uid, name = u["user_id"], u.get("full_name", "")
            rest = " ".join(rest.split()[1:])
    if not uid:
        return await message.reply("🚫 Ответь на сообщение нарушителя.")
    secs = ck.parse_duration(rest.split()[0]) if rest else -1
    until = 0 if secs < 0 else ck.now() + max(30, secs)
    try:
        await bot.ban_chat_member(message.chat.id, uid, until_date=until or None)
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ Не смог забанить: {esc(str(exc))[:200]}")
    await ck.execute("DELETE FROM purge_rules WHERE chat_id=? AND user_id=?", (message.chat.id, uid))
    await ck.safe_delete(message)
    await guard_log(message.chat.id, uid, "ban", ck.fmt_until(until), message.from_user.id)
    await message.answer(f"🚫 {mention(uid, name)} забанен ({ck.fmt_until(until)}).",
                         reply_markup=Kb(inline_keyboard=[[
                             Btn(text="♻️ Разбанить", callback_data=f"pw:unban:{message.chat.id}:{uid}")]]))


@router.message(StateFilter(None), F.text.regexp(_dot("unban")))
async def cmd_unban(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    arg = (message.text or "").split(maxsplit=1)
    if uid is None and len(arg) > 1:
        u = await db.find_user(arg[1].split()[0].lstrip("@"))
        if u:
            uid, name = u["user_id"], u.get("full_name", "")
    if not uid:
        return await message.reply("♻️ Ответь на сообщение человека или укажи @username.")
    try:
        await bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ {esc(str(exc))[:200]}")
    await ck.safe_delete(message)
    await message.answer(f"♻️ {mention(uid, name)} разбанен.")
    await guard_log(message.chat.id, uid, "unban", "", message.from_user.id)


@router.message(StateFilter(None), F.text.regexp(_dot("kick")))
async def cmd_kick(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    if not uid:
        return await message.reply("👋 Ответь на сообщение того, кого выгнать.")
    try:
        await bot.ban_chat_member(message.chat.id, uid)
        await bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ {esc(str(exc))[:200]}")
    await ck.safe_delete(message)
    await message.answer(f"👋 {mention(uid, name)} удалён из чата (может вернуться по ссылке).")
    await guard_log(message.chat.id, uid, "kick", "", message.from_user.id)


@router.message(StateFilter(None), F.text.regexp(_dot("warn")))
async def cmd_warn(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    if not uid:
        return await message.reply("⚠️ Ответь на сообщение нарушителя.")
    import guard_pro
    g = await guard_pro.get_guard(message.chat.id)
    result = await guard_pro.punish(bot, message.chat.id, uid, g, "вручную от админа", name)
    await ck.safe_delete(message)
    await message.answer(result)


@router.message(StateFilter(None), F.text.regexp(_dot("warns")))
async def cmd_warns(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    if not uid:
        return await message.reply("⚠️ Ответь на сообщение человека.")
    import guard_pro
    warns = await guard_pro.get_warns(message.chat.id, uid)
    g = await guard_pro.get_guard(message.chat.id)
    await message.reply(f"⚠️ {mention(uid, name)}: <b>{warns}</b> предупреждений "
                        f"(мут после {g['warn_limit']}, бан после {g['warn_limit'] * 2}).",
                        reply_markup=Kb(inline_keyboard=[[
                            Btn(text="😐 Сбросить", callback_data=f"gv2:reset:{message.chat.id}:{uid}")]]))


# ═════════════════════════ read-only / слоу-мод / пины ═════════════════════════
@router.message(StateFilter(None), Command("ro", "readonly"))
@router.message(StateFilter(None), F.text.regexp(_dot("ro")))
async def cmd_ro(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    try:
        await bot.set_chat_permissions(message.chat.id, permissions=ChatPermissions(can_send_messages=False))
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ {esc(str(exc))[:200]}")
    await guard_log(message.chat.id, 0, "readonly", "чат закрыт", message.from_user.id)
    await ck.safe_delete(message)
    await message.answer("🔒 Чат переведён в режим «только чтение».",
                         reply_markup=Kb(inline_keyboard=[[
                             Btn(text="🔓 Открыть чат", callback_data=f"pw:rw:{message.chat.id}")]]))


@router.message(StateFilter(None), Command("rw", "unreadonly"))
@router.message(StateFilter(None), F.text.regexp(_dot("rw")))
async def cmd_rw(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    try:
        await bot.set_chat_permissions(message.chat.id, permissions=FREE_PERMS)
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ {esc(str(exc))[:200]}")
    await ck.safe_delete(message)
    await message.answer("🔓 Чат снова открыт для сообщений.")


@router.message(StateFilter(None), Command("slow"))
@router.message(StateFilter(None), F.text.regexp(_dot("slow")))
async def cmd_slow(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    arg = (message.text or "").split(maxsplit=1)
    try:
        secs = int(arg[1]) if len(arg) > 1 else 10
    except ValueError:
        secs = 10
    secs = max(0, min(secs, 3600))
    await ck.execute(
        "INSERT OR REPLACE INTO chat_slow (chat_id, seconds, enabled, updated_at) VALUES (?,?,?,?)",
        (message.chat.id, secs, int(secs > 0), ck.now()))
    import guard_pro
    await guard_pro.patch_guard(message.chat.id, message.from_user.id, slow_seconds=secs)
    await ck.safe_delete(message)
    await message.answer(f"🐢 Медленный режим: {'выключен' if not secs else str(secs) + ' секунд между сообщениями'}")


@router.message(StateFilter(None), F.text.regexp(_dot("pin")))
async def cmd_pin(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    rt = message.reply_to_message
    if not rt:
        return await message.reply("📌 Ответь на сообщение, которое нужно закрепить.")
    try:
        await bot.pin_chat_message(message.chat.id, rt.message_id, disable_notification=True)
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ {esc(str(exc))[:200]}")
    await ck.safe_delete(message)
    await message.answer("📌 Закреплено.", reply_markup=Kb(inline_keyboard=[[
        Btn(text="📎 Открепить", callback_data=f"pw:unpin:{message.chat.id}")]]))


@router.message(StateFilter(None), F.text.regexp(_dot("unpin")))
async def cmd_unpin(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    try:
        await bot.unpin_chat_message(message.chat.id)
    except Exception as exc:  # noqa: BLE001
        return await message.reply(f"❌ {esc(str(exc))[:200]}")
    await ck.safe_delete(message)
    await message.answer("📎 Откреплено.")


# ═════════════════════════ .spam ═════════════════════════
async def _spam_worker(bot: Bot, job_id: int, chat_id: int, text: str, total: int,
                       delay: float, ttl: int) -> None:
    sent = 0
    for i in range(total):
        row = await ck.fetchone("SELECT status, sent FROM spam_jobs WHERE id=?", (job_id,))
        if not row or row["status"] != "running":
            break
        msg = await ck.send_safe(bot, chat_id, text, disable_notification=True)
        if msg:
            sent += 1
            if ttl > 0:
                asyncio.ensure_future(_later_delete(bot, chat_id, msg.message_id, ttl))
        await ck.execute("UPDATE spam_jobs SET sent=? WHERE id=?", (sent, job_id))
        await asyncio.sleep(delay)
    await ck.execute("UPDATE spam_jobs SET status='done' WHERE id=? AND status='running'", (job_id,))


@router.message(StateFilter(None), Command("spam"))
@router.message(StateFilter(None), F.text.regexp(_dot("spam")))
async def cmd_spam(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    key = (message.chat.id, message.from_user.id)
    last = _spam_lock.get(key, 0)
    if time.time() - last < 20:
        return await message.reply(f"⏳ Подожди {int(20 - (time.time() - last))} с перед новым спамом.")
    _spam_lock[key] = time.time()

    arg = (message.text or "").split(maxsplit=2)
    total, text = 5, ""
    if len(arg) > 1:
        if arg[1].isdigit():
            total = int(arg[1])
            text = arg[2] if len(arg) > 2 else ""
        else:
            text = " ".join(arg[1:])
    total = max(1, min(total, MAX_SPAM))
    if not text and message.reply_to_message:
        text = message.reply_to_message.text or message.reply_to_message.caption or ""
    if not text:
        text = random.choice(["📣", "🎉", "🚀", "💥", "🔥", "⚡️", "🎯", "🌀"])
    text = html.escape(text)[:200]

    job_id = await ck.insert("spam_jobs", chat_id=message.chat.id, actor_id=message.from_user.id, text=text,
                             total=total, sent=0, delay=0.6, ttl=90, status="running", created_at=ck.now())
    await ck.safe_delete(message)
    panel = await message.answer(
        f"📣 <b>Спам-задача</b> #{job_id}\n\nСообщений: <b>{total}</b>\nТекст: {esc(text)[:80]}\n"
        f"<i>Автоудаление через 90 секунд. Максимум {MAX_SPAM} сообщений, 20 секунд между запусками.</i>",
        reply_markup=Kb(inline_keyboard=[[
            Btn(text="🔁 Ещё раз", callback_data=f"spm:again:{message.chat.id}:{job_id}"),
            Btn(text="⛔ Стоп", callback_data=f"spm:stop:{message.chat.id}:{job_id}")]]))
    asyncio.ensure_future(_spam_worker(bot, job_id, message.chat.id, text, total, 0.6, 90))
    asyncio.ensure_future(_spam_progress(bot, job_id, message.chat.id, panel.message_id if panel else 0))


async def _spam_progress(bot: Bot, job_id: int, chat_id: int, panel_id: int) -> None:
    """Обновляет панель задачи, пока она выполняется."""
    while True:
        await asyncio.sleep(1.5)
        row = await ck.fetchone("SELECT status, sent, total, text FROM spam_jobs WHERE id=?", (job_id,))
        if not row:
            return
        if row["status"] != "running":
            if panel_id:
                try:
                    await bot.edit_message_text(
                        f"✅ <b>Спам-задача #{job_id} завершена</b>\nОтправлено: {row['sent']}/{row['total']}",
                        chat_id, panel_id)
                except Exception:  # noqa: BLE001
                    pass
            return
        if panel_id:
            try:
                await bot.edit_message_text(
                    f"📣 <b>Спам-задача #{job_id}</b>\n{ck.bar(row['sent'], row['total'])} "
                    f"{row['sent']}/{row['total']}",
                    chat_id, panel_id,
                    reply_markup=Kb(inline_keyboard=[[Btn(text="⛔ Стоп", callback_data=f"spm:stop:{chat_id}:{job_id}")]]))
            except Exception:  # noqa: BLE001
                pass


@router.message(StateFilter(None), F.text.regexp(_dot("spamstop")))
async def cmd_spamstop(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    await ck.execute("UPDATE spam_jobs SET status='stopped' WHERE chat_id=? AND status='running'", (message.chat.id,))
    await ck.safe_delete(message)
    m = await message.answer("⛔ Все спам-задачи в этом чате остановлены.")
    asyncio.ensure_future(_later_delete(bot, message.chat.id, m.message_id, 10))


@router.callback_query(F.data.startswith("spm:stop:"))
async def cb_spam_stop(cq: CallbackQuery):
    _, _, chat_s, job_s = cq.data.split(":")
    chat_id, job_id = int(chat_s), int(job_s)
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    await ck.execute("UPDATE spam_jobs SET status='stopped' WHERE id=?", (job_id,))
    await ck.safe_answer(cq, "⛔ Остановлено", True)


@router.callback_query(F.data.startswith("spm:again:"))
async def cb_spam_again(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, job_s = cq.data.split(":")
    chat_id, job_id = int(chat_s), int(job_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    row = await ck.fetchone("SELECT text, total FROM spam_jobs WHERE id=?", (job_id,))
    if not row:
        return await ck.safe_answer(cq, "Задача потерялась", True)
    new_id = await ck.insert("spam_jobs", chat_id=chat_id, actor_id=cq.from_user.id, text=row["text"],
                             total=row["total"], sent=0, delay=0.6, ttl=90, status="running", created_at=ck.now())
    asyncio.ensure_future(_spam_worker(bot, new_id, chat_id, row["text"], int(row["total"]), 0.6, 90))
    await ck.safe_answer(cq, "🔁 Запущено ещё раз", True)


# ═════════════════════════ сказать / анонимно ═════════════════════════
@router.message(StateFilter(None), Command("say"))
@router.message(StateFilter(None), F.text.regexp(_dot("say")))
async def cmd_say(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    text = (message.text or "").split(maxsplit=1)
    body = text[1] if len(text) > 1 else ""
    if not body and message.reply_to_message:
        body = message.reply_to_message.html_text or message.reply_to_message.text or ""
    if not body:
        return await message.reply("✍️ .say <текст> — или ответь на сообщение.")
    await ck.safe_delete(message)
    await message.answer(body)


@router.message(StateFilter(None), Command("anon"))
@router.message(StateFilter(None), F.text.regexp(_dot("anon")))
async def cmd_anon(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    parts = (message.text or "").split(maxsplit=1)
    body = parts[1] if len(parts) > 1 else ""
    if not body and message.reply_to_message:
        body = message.reply_to_message.html_text or message.reply_to_message.text or ""
    if not body:
        return await message.reply("🕶 .anon <текст> — отправить сообщение без автора.")
    await ck.safe_delete(message)
    await message.answer(f"🕶 <b>Анонимно</b>\n\n{body}")


@router.message(StateFilter(None), Command("hide"))
@router.message(StateFilter(None), F.text.regexp(_dot("hide")))
async def cmd_hide(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    rt = message.reply_to_message
    if not rt:
        return await message.reply("🕶 Ответь на сообщение, которое нужно опубликовать анонимно.")
    body = rt.html_text or rt.text or rt.caption or ""
    if not body:
        return await message.reply("🕶 Могу скрыть только текст (фото — через пересылку в канал).")
    await ck.safe_delete_id(bot, message.chat.id, rt.message_id)
    await ck.safe_delete(message)
    await message.answer(f"🕶 <b>Аноним</b>\n\n{body}")


# ═════════════════════════ .tag / .stats / .id ═════════════════════════
@router.message(StateFilter(None), Command("tag"))
@router.message(StateFilter(None), F.text.regexp(_dot("tag")))
async def cmd_tag(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    arg = (message.text or "").split(maxsplit=1)
    try:
        n = int(arg[1]) if len(arg) > 1 else 5
    except ValueError:
        n = 5
    n = max(1, min(n, 20))
    members = []
    try:
        admins = await bot.get_chat_administrators(message.chat.id)
        members = [m.user for m in admins if not m.user.is_bot][:n]
    except Exception:  # noqa: BLE001
        pass
    if not members:
        return await message.reply("👥 Не смог получить участников (нужны права админа).")
    await ck.safe_delete(message)
    await message.answer("📣 " + ", ".join(mention(u.id, u.full_name) for u in members))


@router.message(StateFilter(None), Command("chatstats"))
@router.message(StateFilter(None), F.text.regexp(_dot("stats")))
async def cmd_stats(message: Message, bot: Bot):
    if message.chat.type not in GROUPISH:
        return
    rows = await ck.fetchall(
        "SELECT user_id, day_msgs FROM chat_stats WHERE chat_id=? ORDER BY day_msgs DESC LIMIT 10",
        (message.chat.id,))
    acts = await ck.fetchone("SELECT COUNT(*) AS n FROM guard_actions WHERE chat_id=? AND ts>?",
                             (message.chat.id, ck.now() - 86400))
    lines = [f"📊 <b>Активность чата</b> — {esc(message.chat.title or '')}\n"]
    if rows:
        lines.append("<b>Топ по сообщениям сегодня:</b>")
        for i, r in enumerate(rows, 1):
            u = await db.get_user(r["user_id"]) or {}
            name = u.get("full_name") or str(r["user_id"])
            lines.append(f"{i}. {mention(r['user_id'], name)} — {r['day_msgs']}")
    else:
        lines.append("Пока нет статистики сообщений.")
    lines.append(f"\n🛡 Действий защиты за сутки: <b>{acts['n'] if acts else 0}</b>")
    kb = Kb(inline_keyboard=[
        [Btn(text="🛡 Защита", callback_data=f"gv2:home:{message.chat.id}"),
         Btn(text="🧰 Мод-панель", callback_data=f"pw:home:{message.chat.id}")]])
    await message.reply("\n".join(lines), reply_markup=kb)


@router.message(StateFilter(None), F.text.regexp(_dot("id")))
@router.message(StateFilter(None), Command("id", "infobot"))
async def cmd_id(message: Message, bot: Bot):
    uid, name = _reply_target(message)
    lines = [f"🆔 Чат: <code>{message.chat.id}</code>", f"👤 Ты: <code>{message.from_user.id}</code>"]
    if uid:
        lines.append(f"🎯 На кого ответили: {mention(uid, name)} — <code>{uid}</code>")
    kb_rows = []
    if uid:
        kb_rows.append([Btn(text="🔇 Мут", callback_data=f"pw:card:{message.chat.id}:{uid}"),
                        Btn(text="⚠️ Варн", callback_data=f"pw:warn:{message.chat.id}:{uid}")])
    await message.reply("\n".join(lines), reply_markup=Kb(inline_keyboard=kb_rows) if kb_rows else None)


# ═════════════════════════ развлечения ═════════════════════════
@router.message(StateFilter(None), F.text.regexp(_dot("roll")))
async def cmd_roll(message: Message):
    arg = (message.text or "").split(maxsplit=1)
    spec = (arg[1] if len(arg) > 1 else "1d6").split()[0].lower()
    m = re.fullmatch(r"(\d{1,2})?[dдк](\d{1,3})", spec)
    if not m:
        return await message.reply("🎲 Формат: .roll 2d6")
    count = min(int(m.group(1) or 1), 10)
    faces = min(max(int(m.group(2)), 2), 1000)
    rolls = [random.randint(1, faces) for _ in range(count)]
    await message.reply(f"🎲 {spec}: {', '.join(map(str, rolls))} = <b>{sum(rolls)}</b>")


@router.message(StateFilter(None), F.text.regexp(_dot("8ball")))
async def cmd_8ball(message: Message):
    answers = ["Определённо да", "Безусловно", "Скорее да", "Не могу сказать", "Скорее нет",
               "Точно нет", "Спроси позже", "Даже не думай", "Звёзды за", "Всё в твоих руках"]
    q = (message.text or "").split(maxsplit=1)
    question = q[1] if len(q) > 1 else "…"
    await message.reply(f"🎱 <b>Вопрос:</b> {esc(question)[:200]}\n<b>Ответ:</b> {random.choice(answers)}")


@router.message(StateFilter(None), F.text.regexp(_dot("choose")))
async def cmd_choose(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        return await message.reply("🤔 .choose пицца | суши | бургер")
    options = [o.strip() for o in re.split(r"[|,]", parts[1]) if o.strip()]
    if len(options) < 2:
        return await message.reply("🤔 Нужно минимум два варианта через |")
    await message.reply(f"🤔 Я выбираю: <b>{esc(random.choice(options))[:100]}</b>")


@router.message(StateFilter(None), F.text.regexp(_dot("coin")))
async def cmd_coin(message: Message):
    await message.reply(random.choice(["🪙 Орёл", "🪙 Решка"]))


# ═════════════════════════ мод-панель ═════════════════════════
def panel_kb(chat_id: int, target: int | None = None) -> Kb:
    if target:
        return Kb(inline_keyboard=[
            [Btn(text="🔇 15 мин", callback_data=f"pw:m:{chat_id}:{target}:900"),
             Btn(text="🔇 1 час", callback_data=f"pw:m:{chat_id}:{target}:3600")],
            [Btn(text="🔇 1 день", callback_data=f"pw:m:{chat_id}:{target}:86400"),
             Btn(text="🔇 Навсегда", callback_data=f"pw:m:{chat_id}:{target}:-1")],
            [Btn(text="🔊 Снять мут", callback_data=f"pw:um:{chat_id}:{target}"),
             Btn(text="🚫 Бан", callback_data=f"pw:ban:{chat_id}:{target}")],
            [Btn(text="⚠️ Варн", callback_data=f"pw:warn:{chat_id}:{target}"),
             Btn(text="👋 Кик", callback_data=f"pw:kick:{chat_id}:{target}")],
            [Btn(text="🧹 Удалить его сообщения (20)", callback_data=f"pw:purgeu:{chat_id}:{target}")],
            [Btn(text="🛡 Защита чата", callback_data=f"gv2:home:{chat_id}")],
        ])
    return Kb(inline_keyboard=[
        [Btn(text="🧹 Пурж 20", callback_data=f"pw:purge:{chat_id}:20"),
         Btn(text="🧹 Пурж 50", callback_data=f"pw:purge:{chat_id}:50")],
        [Btn(text="🔒 Только чтение", callback_data=f"pw:ro:{chat_id}"),
         Btn(text="🔓 Открыть", callback_data=f"pw:rw:{chat_id}")],
        [Btn(text="🐢 Слоу-мод 10с", callback_data=f"pw:slow:{chat_id}:10"),
         Btn(text="🐢 Выключить", callback_data=f"pw:slow:{chat_id}:0")],
        [Btn(text="📌 Закрепить (ответом)", callback_data="pw:hint_pin"),
         Btn(text="📎 Открепить", callback_data=f"pw:unpin:{chat_id}")],
        [Btn(text="📊 Статистика", callback_data=f"gv2:stats:{chat_id}"),
         Btn(text="🛡 Защита", callback_data=f"gv2:home:{chat_id}")],
        [Btn(text="📣 Спам-панель", callback_data=f"pw:spamhelp:{chat_id}")],
    ])


@router.message(StateFilter(None), Command("mod", "power", "tools"))
@router.message(StateFilter(None), F.text.regexp(_dot("mod")))
async def cmd_mod(message: Message, bot: Bot):
    if not await _gate(message, bot):
        return
    uid, name = _reply_target(message)
    if uid:
        warns = await ck.fetchone("SELECT warns FROM guard_warns WHERE chat_id=? AND user_id=?",
                                  (message.chat.id, uid))
        purge = await ck.fetchone("SELECT until_ts FROM purge_rules WHERE chat_id=? AND user_id=?",
                                  (message.chat.id, uid))
        text = (f"🧰 <b>Мод-панель</b> — {esc(message.chat.title or '')}\n\n"
                f"👤 {mention(uid, name)} • <code>{uid}</code>\n"
                f"⚠️ Варнов: <b>{(warns or {}).get('warns', 0)}</b>\n"
                f"🧹 Режим очистки: {'✅ включён' if purge else '❌ выключен'}")
        await message.reply(text, reply_markup=panel_kb(message.chat.id, uid))
    else:
        text = (f"🧰 <b>Мод-панель</b> — {esc(message.chat.title or '')}\n\n"
                "Кнопки действуют на весь чат. Чтобы работать с конкретным человеком — "
                "ответь на его сообщение и снова напиши <code>.mod</code>.")
        await message.reply(text, reply_markup=panel_kb(message.chat.id))


@router.callback_query(F.data.startswith("pw:home:"))
async def cb_home(cq: CallbackQuery, bot: Bot):
    chat_id = int(cq.data.split(":")[2])
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа чата", True)
    await ck.safe_edit(cq.message, "🧰 <b>Мод-панель</b>\n\nКнопки действуют на весь чат.", panel_kb(chat_id))
    await ck.safe_answer(cq)


@router.callback_query(F.data == "pw:hint")
async def cb_hint(cq: CallbackQuery):
    await ck.safe_answer(cq)
    await ck.send_safe(cq.from_user.id,
                       "🔇 <b>Как мутить</b>\n\n"
                       "1. Ответь на сообщение нарушителя.\n"
                       "2. Напиши <code>.mute 1h спам</code> (или просто <code>.mute</code>).\n"
                       "3. Дальше всё кнопками: 5 мин / 15 мин / 1 час / 6 часов / 1 день / навсегда.\n\n"
                       "Пока мут активен, <b>все</b> сообщения человека удаляются автоматически. "
                       "Отдельный режим «удалять всё без мута» — <code>.wipe</code> (ответом).")


@router.callback_query(F.data == "pw:hint_pin")
async def cb_hint_pin(cq: CallbackQuery):
    await ck.safe_answer(cq, "Ответь на сообщение и напиши .pin", True)


@router.callback_query(F.data.startswith("pw:m:"))
async def cb_mute(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s, sec_s = cq.data.split(":")
    chat_id, user_id, secs = int(chat_s), int(user_s), int(sec_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    ok = await apply_mute(bot, chat_id, user_id, secs, f"от {cq.from_user.full_name}")
    left = "навсегда" if secs < 0 else ck.human_sec(secs)
    await ck.safe_answer(cq, f"🔇 Мут на {left}" if ok else "⚠️ Не смог ограничить, но чищу сообщения", not ok)


@router.callback_query(F.data.startswith("pw:um:"))
async def cb_unmute(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    await remove_mute(bot, chat_id, user_id)
    await ck.safe_answer(cq, "🔊 Мут снят")


@router.callback_query(F.data.startswith("pw:wp:"))
async def cb_wipe_toggle(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    row = await ck.fetchone("SELECT until_ts FROM purge_rules WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    if row:
        await ck.execute("DELETE FROM purge_rules WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        await ck.safe_answer(cq, "🧹 Очистка выключена")
    else:
        await ck.execute(
            "INSERT OR REPLACE INTO purge_rules (chat_id, user_id, until_ts, silent, created_by, created_at) "
            "VALUES (?,?,?,1,?,?)", (chat_id, user_id, 0, cq.from_user.id, ck.now()))
        await ck.safe_answer(cq, "🧹 Очистка включена")


@router.callback_query(F.data.startswith("pw:ban:"))
async def cb_ban(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    try:
        await bot.ban_chat_member(chat_id, user_id)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await guard_log(chat_id, user_id, "ban", "кнопкой", cq.from_user.id)
    await ck.safe_answer(cq, "🚫 Забанен", True)


@router.callback_query(F.data.startswith("pw:kick:"))
async def cb_kick(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    try:
        await bot.ban_chat_member(chat_id, user_id)
        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await ck.safe_answer(cq, "👋 Кикнут", True)


@router.callback_query(F.data.startswith("pw:warn:"))
async def cb_warn(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    import guard_pro
    g = await guard_pro.get_guard(chat_id)
    result = await guard_pro.punish(bot, chat_id, user_id, g, "вручную от админа")
    await ck.send_safe(bot, chat_id, result)
    await ck.safe_answer(cq, "⚠️ Варн выдан")


@router.callback_query(F.data.startswith("pw:card:"))
async def cb_card(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    await ck.safe_edit(cq.message, f"🧰 Панель для <code>{user_id}</code>", panel_kb(chat_id, user_id))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("pw:purge:"))
async def cb_purge(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, n_s = cq.data.split(":")
    chat_id, n = int(chat_s), int(n_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    await ck.safe_answer(cq, "🧹 Чищу…")
    top = cq.message.message_id
    deleted = await purge_range(bot, chat_id, max(1, top - n - 1), top - 1)
    note = await ck.send_safe(bot, chat_id, f"🧹 Удалено: <b>{deleted}</b>")
    if note:
        asyncio.ensure_future(_later_delete(bot, chat_id, note.message_id, 10))


@router.callback_query(F.data.startswith("pw:purgeu:"))
async def cb_purge_user(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    await apply_mute(bot, chat_id, user_id, 300, "очистка сообщений")
    await ck.safe_answer(cq, "🧹 Мут 5 мин + все новые сообщения удаляются", True)


@router.callback_query(F.data.startswith("pw:ro:"))
async def cb_ro(cq: CallbackQuery, bot: Bot):
    chat_id = int(cq.data.split(":")[2])
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    try:
        await bot.set_chat_permissions(chat_id, permissions=ChatPermissions(can_send_messages=False))
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await ck.safe_answer(cq, "🔒 Только чтение", True)


@router.callback_query(F.data.startswith("pw:rw:"))
async def cb_rw(cq: CallbackQuery, bot: Bot):
    chat_id = int(cq.data.split(":")[2])
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    try:
        await bot.set_chat_permissions(chat_id, permissions=FREE_PERMS)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await ck.safe_answer(cq, "🔓 Открыто", True)


@router.callback_query(F.data.startswith("pw:slow:"))
async def cb_slow(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, sec_s = cq.data.split(":")
    chat_id, secs = int(chat_s), int(sec_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    await ck.execute("INSERT OR REPLACE INTO chat_slow (chat_id, seconds, enabled, updated_at) VALUES (?,?,?,?)",
                     (chat_id, secs, int(secs > 0), ck.now()))
    import guard_pro
    await guard_pro.patch_guard(chat_id, cq.from_user.id, slow_seconds=secs)
    await ck.safe_answer(cq, f"🐢 {'Выключено' if not secs else str(secs) + ' с'}")


@router.callback_query(F.data.startswith("pw:unpin:"))
async def cb_unpin(cq: CallbackQuery, bot: Bot):
    chat_id = int(cq.data.split(":")[2])
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    try:
        await bot.unpin_chat_message(chat_id)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await ck.safe_answer(cq, "📎 Откреплено")


@router.callback_query(F.data.startswith("pw:unban:"))
async def cb_unban(cq: CallbackQuery, bot: Bot):
    _, _, chat_s, user_s = cq.data.split(":")
    chat_id, user_id = int(chat_s), int(user_s)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Нужны права админа", True)
    try:
        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    except Exception as exc:  # noqa: BLE001
        return await ck.safe_answer(cq, f"Ошибка: {exc}"[:190], True)
    await ck.safe_answer(cq, "♻️ Разбанен")


@router.callback_query(F.data.startswith("pw:spamhelp:"))
async def cb_spamhelp(cq: CallbackQuery):
    await ck.safe_answer(cq)
    await ck.send_safe(cq.from_user.id,
                       "📣 <b>Спам-панель</b>\n\n"
                       "<code>.spam 5 Привет</code> — 5 сообщений с текстом.\n"
                       "<code>.spam 10</code> (ответом на сообщение) — повторить его 10 раз.\n"
                       "<code>.spamstop</code> — остановить.\n\n"
                       f"Ограничения: максимум <b>{MAX_SPAM}</b> сообщений, автоудаление через 90 с, "
                       "запуск не чаще раза в 20 секунд, только админы чата.")


# ═════════════════════════ справка ═════════════════════════
HELP_TEXT = (
    "🧰 <b>Возможности чата</b>\n\n"
    "<b>Модерация</b>\n"
    "• <code>.mod</code> — панель (ответом — по человеку)\n"
    "• <code>.mute 1h причина</code> — мут + удаление всех его сообщений\n"
    "• <code>.wipe</code> — удалять всё, что он пишет (без мута)\n"
    "• <code>.purge 30</code> · <code>.del</code> · <code>.ban</code> · <code>.kick</code> · <code>.warn</code>\n"
    "• <code>.ro</code> / <code>.rw</code> — только чтение / открыть\n"
    "• <code>.slow 10</code> — медленный режим · <code>.pin</code> / <code>.unpin</code>\n\n"
    "<b>Фишки</b>\n"
    "• <code>.spam 5 текст</code> — бот напишет 5 сообщений\n"
    "• <code>.sense</code> — без звука · <code>.tag 5</code> — позвать участников\n"
    "• <code>.say текст</code> · <code>.anon текст</code> · <code>.hide</code> — анонимно\n"
    "• <code>.roll 2d6</code> · <code>.8ball</code> · <code>.choose a|b</code> · <code>.coin</code>\n\n"
    "<b>Защита</b>\n"
    "• <code>/guard</code> — автоматическая защита на кнопках\n"
    "• <code>.here</code> — карточка чата: права бота, защита, ID"
)


@router.message(StateFilter(None), Command("modhelp", "chathelp"))
@router.message(StateFilter(None), F.text.regexp(_dot("help")))
async def cmd_help(message: Message):
    if message.chat.type not in GROUPISH:
        return await message.reply("🧰 Команды работают в группах. Добавь бота в чат.")
    kb = Kb(inline_keyboard=[
        [Btn(text="🛡 Защита", callback_data=f"gv2:home:{message.chat.id}"),
         Btn(text="🧰 Панель", callback_data=f"pw:home:{message.chat.id}")],
        [Btn(text="🛰 Инфо о чате", callback_data=f"gv2:stats:{message.chat.id}")],
    ])
    await message.reply(HELP_TEXT, reply_markup=kb)


async def init_chat_power() -> None:
    log_msg = "Power tools готов"
    import logging
    logging.getLogger("aurelian.chat_power").info(log_msg)
