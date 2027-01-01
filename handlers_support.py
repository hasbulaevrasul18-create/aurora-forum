"""Поддержка: тикеты и живой чат пользователей с владельцем / админами поддержки.

ТИКЕТ  — одно обращение «написал и ждёшь ответа» (кнопка «Написать в поддержку»), раз в минуту.
ЧАТ    — живая переписка: пользователь жмёт «Чат с админом» и просто пишет боту обычными сообщениями.
         Админу приходит ОДНО уведомление (дальше оно само обновляется счётчиком новых сообщений).
         Он жмёт «👁 Посмотреть» → видит всю переписку и может писать в ответ прямо в боте,
         а потом закрыть чат. Чат без сообщений 30 минут закрывается сам.

Ответить на уведомление можно и обычным reply (работает и для тикетов, и для чатов).
"""
import asyncio
import datetime
import logging
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message, ReactionTypeEmoji

import config
from db import db
from utils import esc, fmt_wait, mention, safe_edit

log = logging.getLogger("aurora.support")
router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE

_MSK = datetime.timezone(datetime.timedelta(hours=3))
STATUS = {"open": "⏳ ждёт ответа", "answered": "✅ отвечен", "closed": "🔒 закрыт"}
STATUS_ICON = {"open": "⏳", "answered": "✅", "closed": "🔒"}
KIND_ICON = {"ticket": "🎫", "chat": "💬"}
PAGE = 8
MAX_LEN = 3000
PART_LIMIT = 3700          # длина одного сообщения с перепиской (лимит Telegram — 4096)
ATTACH_TTL = 1800          # сколько админ «в диалоге», если молчит

_last_chat_msg: dict[int, float] = {}
_attached: dict[int, tuple[int, float]] = {}   # staff_id -> (ticket_id, ts): кто сейчас «в диалоге» с чатом


class SupportFSM(StatesGroup):
    writing = State()      # пользователь пишет обращение (тикет)


class StaffFSM(StatesGroup):
    replying = State()     # админ пишет один ответ по кнопке
    chatting = State()     # админ «в диалоге»: всё, что пишет, уходит пользователю


# ───────────────────────── helpers ─────────────────────────
def is_staff(uid: int) -> bool:
    return uid == config.OWNER_ID or uid in db.staff_ids


def staff_recipients() -> list[int]:
    return [config.OWNER_ID, *sorted(db.staff_ids - {config.OWNER_ID})]


def fmt_ts(ts) -> str:
    return datetime.datetime.fromtimestamp(ts, _MSK).strftime("%d.%m %H:%M") if ts else "—"


def ctype(m: Message) -> str:
    return str(getattr(m.content_type, "value", m.content_type))


def msg_text(m: Message) -> str:
    t = (m.text or m.caption or "").strip()
    return t[:MAX_LEN] if t else f"[{ctype(m)}]"


def not_command(m: Message) -> bool:
    return not (m.text or "").startswith("/")


def display_name(row: dict) -> str:
    name = row.get("full_name") or ""
    return name or (f"@{row['username']}" if row.get("username") else str(row.get("user_id", "?")))


def _back_target(uid: int) -> str:
    return "admin:panel" if uid == config.OWNER_ID else "staff:panel"


def who_line(user_id: int, full_name, username) -> str:
    s = mention(user_id, full_name or str(user_id))
    if username:
        s += f" (@{esc(username)})"
    return f"{s} • <code>{user_id}</code>"


async def ack(m: Message, text: str):
    """Тихое подтверждение реакцией 👍; если реакции недоступны — коротким сообщением."""
    try:
        await m.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:
        await m.reply(text)


# ── «админ в диалоге» ──
def _attach(staff_id: int, tid: int):
    _attached[staff_id] = (tid, time.time())


def _attached_staff(tid: int) -> list[int]:
    now = time.time()
    return [sid for sid, (t, ts) in _attached.items() if t == tid and now - ts < ATTACH_TTL]


def _detach_ticket(tid: int):
    for sid in [s for s, (t, _) in _attached.items() if t == tid]:
        _attached.pop(sid, None)


# ───────────────────────── клавиатуры ─────────────────────────
def support_menu_kb():
    return Kb(inline_keyboard=[
        [Btn(text="💬 Чат с админом", callback_data="chat:start")],
        [Btn(text="✍️ Написать обращение (тикет)", callback_data="support:write")],
        [Btn(text="📋 Мои обращения", callback_data="support:mine")],
        [Btn(text="◀️ Назад", callback_data="menu:back")],
    ])


def user_reply_kb():
    return Kb(inline_keyboard=[[Btn(text="✍️ Ответить", callback_data="support:write")]])


def chat_end_kb():
    return Kb(inline_keyboard=[[Btn(text="🔚 Завершить чат", callback_data="chat:end")]])


def notif_kb(tid: int):
    return Kb(inline_keyboard=[
        [Btn(text="✉️ Ответить", callback_data=f"tk:r:{tid}"), Btn(text="✅ Закрыть", callback_data=f"tk:c:{tid}")],
        [Btn(text="📜 История", callback_data=f"tk:h:{tid}")],
    ])


def chat_notif_kb(tid: int):
    return Kb(inline_keyboard=[
        [Btn(text="👁 Посмотреть", callback_data=f"tk:h:{tid}")],
        [Btn(text="✉️ Ответить", callback_data=f"tk:r:{tid}"), Btn(text="🔚 Закрыть чат", callback_data=f"tk:c:{tid}")],
    ])


def answered_kb(tid: int, who: str):
    return Kb(inline_keyboard=[
        [Btn(text=f"✅ Отвечено: {who[:30]}", callback_data=f"tk:h:{tid}")],
        [Btn(text="✉️ Ещё ответ", callback_data=f"tk:r:{tid}"), Btn(text="✅ Закрыть", callback_data=f"tk:c:{tid}")],
    ])


def rating_kb(tid: int):
    return Kb(inline_keyboard=[[Btn(text=f"{n}⭐", callback_data=f"rt:{tid}:{n}") for n in range(1, 6)]])


async def _rating_prompt(t: dict) -> str:
    """Текст-просьба оценить админа, который отвечал в тикете/чате. Пусто — оценка не нужна."""
    sid = t.get("answered_by")
    if not config.RATING_ENABLED or not sid or sid == t["user_id"]:
        return ""
    st = await db.get_user(sid)
    name = (st.get("game_nick") or st.get("full_name")) if st else None
    return f"\n\n⭐ <b>Оцени работу администратора{' ' + esc(name) if name else ''}</b> — от 1 до 5. Это помогает нам делать поддержку лучше."


def closed_kb(tid: int):
    return Kb(inline_keyboard=[[Btn(text="🔒 Закрыт • 📜 История", callback_data=f"tk:h:{tid}")]])


SUPPORT_INTRO = (
    "🆘 <b>Поддержка</b>\n\n"
    "💬 <b>Чат с админом</b> — живая переписка: просто пиши боту обычными сообщениями, админ увидит и ответит прямо здесь.\n\n"
    "✍️ <b>Обращение (тикет)</b> — одно сообщение с вопросом, ответ придёт, когда админ освободится."
)


# ═══════════════════════ СТОРОНА ПОЛЬЗОВАТЕЛЯ ═══════════════════════
@router.message(Command("support", "поддержка"), PRIVATE)
async def cmd_support(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(SUPPORT_INTRO, reply_markup=support_menu_kb())


@router.callback_query(F.data == "support:menu")
async def cb_support_menu(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(cq.message, SUPPORT_INTRO, support_menu_kb())
    await cq.answer()


@router.callback_query(F.data == "support:mine")
async def cb_support_mine(cq: CallbackQuery):
    items = await db.user_tickets(cq.from_user.id, 5)
    back = Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="support:menu")]])
    if not items:
        await safe_edit(cq.message, "📋 <b>Мои обращения</b>\n\nПока ничего нет.", back)
    else:
        lines = ["📋 <b>Мои обращения</b>\n"]
        lines += [f"{KIND_ICON.get(t.get('kind'), '🎫')} <b>#{t['id']}</b> — {STATUS.get(t['status'], t['status'])} • {fmt_ts(t['updated_at'])}" for t in items]
        await safe_edit(cq.message, "\n".join(lines), back)
    await cq.answer()


# ───────────── тикет (одно обращение) ─────────────
@router.callback_query(F.data == "support:write")
async def cb_support_write(cq: CallbackQuery, state: FSMContext):
    cd = await db.get_fcd(cq.from_user.id, "ticket")
    if cd > 0:
        return await cq.answer(f"⏳ Следующее обращение можно отправить через {fmt_wait(cd)}.", show_alert=True)
    await state.set_state(SupportFSM.writing)
    text = ("✍️ <b>Напиши своё сообщение</b>\n\nМожно текст, фото или файл — одним сообщением. "
            "Администратор ответит тебе прямо здесь.")
    kb = Kb(inline_keyboard=[[Btn(text="❌ Отмена", callback_data="support:menu")]])
    if cq.message.text:
        await safe_edit(cq.message, text, kb)
    else:  # нажали «Ответить» под сообщением с медиа — шлём новым сообщением
        await cq.message.answer(text, reply_markup=kb)
    await cq.answer()


async def notify_staff(bot: Bot, m: Message, tid: int, user: dict, is_new: bool) -> int:
    """Уведомление о тикете владельцу и админам. Возвращает, сколько получили."""
    title = "новое обращение" if is_new else "новое сообщение"
    head = f"🎫 <b>Тикет #{tid}</b> — {title}\n👤 {who_line(m.from_user.id, user['full_name'], user.get('username'))}\n"
    head += f"\n{esc(m.text or m.caption)}\n" if (m.text or m.caption) else f"\n📎 Вложение: {ctype(m)}\n"
    head += "\n<i>↩️ Ответь reply на это сообщение или нажми «Ответить»</i>"

    delivered = 0
    for chat_id in staff_recipients():
        try:
            sent = await bot.send_message(chat_id, head, reply_markup=notif_kb(tid))
            await db.add_notif(chat_id, sent.message_id, tid, "head")
            if not m.text:
                await _copy_media(bot, chat_id, m, sent.message_id, tid)
            delivered += 1
        except Exception:
            log.warning("ticket notify to %s failed", chat_id)
    return delivered


async def _copy_media(bot: Bot, chat_id: int, m: Message, reply_to: int, tid: int):
    try:
        cp = await bot.copy_message(chat_id, m.chat.id, m.message_id, reply_to_message_id=reply_to)
        await db.add_notif(chat_id, cp.message_id, tid, "media")
    except Exception:
        log.warning("copy media to %s failed", chat_id)


@router.message(SupportFSM.writing, PRIVATE, not_command)
async def user_ticket_message(message: Message, state: FSMContext, bot: Bot):
    uid = message.from_user.id
    cd = await db.get_fcd(uid, "ticket")
    if cd > 0:
        return await message.answer(f"⏳ Следующее обращение можно отправить через <b>{fmt_wait(cd)}</b>.")

    user = await db.get_or_create_user(uid, message.from_user.username, message.from_user.full_name)
    ticket = await db.get_active_ticket(uid)
    is_new = ticket is None
    if is_new:
        tid = await db.create_ticket(uid)
    else:
        tid = ticket["id"]
        await db.reopen_ticket(tid)  # пользователь дописал — снова «ждёт ответа»
    await db.add_ticket_message(tid, "user", uid, msg_text(message))
    await db.set_fcd(uid, "ticket", config.TICKET_COOLDOWN)
    await db.log(uid, "ticket_msg", f"#{tid}{' new' if is_new else ''}")
    await state.clear()

    await notify_staff(bot, message, tid, user, is_new)
    await message.answer(
        f"✅ <b>Отправлено</b> (тикет #{tid})\nОтвет придёт сюда. Следующее обращение — через {fmt_wait(config.TICKET_COOLDOWN)}.",
        reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]),
    )


# ───────────── живой чат ─────────────
CHAT_OPENED = (
    "💬 <b>Чат с админом открыт</b>\n\n"
    "Просто пиши сюда обычные сообщения (можно фото и файлы) — они сразу попадут админу, ответ появится здесь же.\n"
    "Когда всё решили — нажми «🔚 Завершить чат». Если молчать 30 минут, чат закроется сам."
)


@router.callback_query(F.data == "chat:start")
async def cb_chat_start(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    uid = cq.from_user.id
    if await db.get_active_chat(uid):
        await safe_edit(cq.message, "💬 <b>Чат уже открыт</b> — просто пиши сюда.", chat_end_kb())
        return await cq.answer()
    cd = await db.get_fcd(uid, "chat")
    if cd > 0:
        return await cq.answer(f"⏳ Новый чат можно открыть через {fmt_wait(cd)}.", show_alert=True)
    tid = await db.create_chat(uid)
    await db.set_fcd(uid, "chat", config.CHAT_COOLDOWN)
    await db.log(uid, "chat_open", f"#{tid}")
    await safe_edit(cq.message, CHAT_OPENED, chat_end_kb())
    await cq.answer()


@router.message(Command("chat", "чат"), PRIVATE)
async def cmd_chat(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if await db.get_active_chat(uid):
        return await message.answer("💬 <b>Чат уже открыт</b> — просто пиши сюда.", reply_markup=chat_end_kb())
    cd = await db.get_fcd(uid, "chat")
    if cd > 0:
        return await message.answer(f"⏳ Новый чат можно открыть через <b>{fmt_wait(cd)}</b>.")
    tid = await db.create_chat(uid)
    await db.set_fcd(uid, "chat", config.CHAT_COOLDOWN)
    await db.log(uid, "chat_open", f"#{tid}")
    await message.answer(CHAT_OPENED, reply_markup=chat_end_kb())


@router.callback_query(F.data == "chat:end")
async def cb_chat_end(cq: CallbackQuery, bot: Bot):
    chat = await db.get_active_chat(cq.from_user.id)
    if not chat:
        await safe_edit(cq.message, "🔒 Чат уже закрыт.")
        return await cq.answer()
    await _close(bot, chat["id"], cq.from_user.id, reason="user")
    await safe_edit(cq.message, "🔒 <b>Чат завершён.</b> Если понадобится помощь — /support",
                    Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]))
    await cq.answer()


def chat_head(tid: int, user: dict, unread: int, last: str) -> str:
    return (f"💬 <b>Чат #{tid}</b>\n👤 {who_line(user['user_id'], user.get('full_name'), user.get('username'))}\n"
            f"📨 Новых сообщений: <b>{unread}</b>\n\n"
            f"<b>Последнее:</b> {esc(last[:500])}\n\n"
            f"<i>Нажми «👁 Посмотреть» — откроется вся переписка, и ты сможешь отвечать. Или ответь reply.</i>")


async def _live_forward(bot: Bot, staff_id: int, m: Message, user: dict):
    """Сообщение клиента — тому, кто сейчас «в диалоге», сразу в чат."""
    name = esc(user.get("full_name") or user["user_id"])
    if m.text:
        await bot.send_message(staff_id, f"👤 <b>{name}:</b>\n{esc(m.text)}")
    else:
        await bot.send_message(staff_id, f"👤 <b>{name}:</b> 📎 {ctype(m)}")
        await bot.copy_message(staff_id, m.chat.id, m.message_id)


async def notify_chat(bot: Bot, m: Message, t: dict, user: dict, text: str, unread_before: int):
    tid = t["id"]
    attached = _attached_staff(tid)
    for sid in attached:
        try:
            await _live_forward(bot, sid, m, user)
        except Exception:
            log.warning("live forward to %s failed", sid)

    head = chat_head(tid, user, unread_before + 1, text)
    existing = {n["chat_id"]: n["message_id"] for n in await db.head_notifs(tid)}  # последнее уведомление на админа
    for chat_id in staff_recipients():
        if chat_id in attached:
            continue
        anchor = None
        need_new = unread_before == 0 or chat_id not in existing
        if not need_new:   # админ ещё не смотрел — тихо обновляем счётчик в том же уведомлении
            try:
                await bot.edit_message_text(head, chat_id=chat_id, message_id=existing[chat_id], reply_markup=chat_notif_kb(tid))
                anchor = existing[chat_id]
            except TelegramBadRequest as e:
                if "not modified" in str(e).lower():
                    anchor = existing[chat_id]
                else:           # уведомление удалили — шлём заново
                    need_new = True
            except Exception:
                anchor = existing[chat_id]
        if need_new:
            try:
                sent = await bot.send_message(chat_id, head, reply_markup=chat_notif_kb(tid))
                await db.add_notif(chat_id, sent.message_id, tid, "head")
                anchor = sent.message_id
            except Exception:
                log.warning("chat notify to %s failed", chat_id)
                continue
        if not m.text and anchor:
            await _copy_media(bot, chat_id, m, anchor, tid)
    if attached:  # админ видел сообщение вживую — непрочитанных нет
        await db.clear_unread(tid)


async def _active_chat_filter(m: Message):
    """Обычное сообщение от человека с открытым чатом = сообщение в чат."""
    if m.chat.type != ChatType.PRIVATE or not m.from_user or (m.text or "").startswith("/"):
        return False
    chat = await db.get_active_chat(m.from_user.id)
    return {"chat": chat} if chat else False


@router.message(StateFilter(None), _active_chat_filter)
async def chat_user_message(message: Message, bot: Bot, chat: dict):
    uid = message.from_user.id
    now = time.time()
    if now - _last_chat_msg.get(uid, 0) < config.CHAT_MSG_DELAY:
        return await message.reply("⏳ Не так быстро.")
    _last_chat_msg[uid] = now

    user = await db.get_or_create_user(uid, message.from_user.username, message.from_user.full_name)
    text = msg_text(message)
    first = chat["status"] == "draft"
    await db.add_ticket_message(chat["id"], "user", uid, text)
    await db.bump_chat_user_msg(chat["id"])
    await notify_chat(bot, message, chat, user, text, chat["unread"] or 0)
    if first:
        await db.log(uid, "chat_first_msg", f"#{chat['id']}")
        await message.answer("✅ Сообщение у админа. Пиши дальше — всё дойдёт, ответ появится здесь.", reply_markup=chat_end_kb())
    else:
        await ack(message, "✅")


# ═══════════════════════ СТОРОНА ПЕРСОНАЛА ═══════════════════════
async def deliver_reply(m: Message, bot: Bot, tid: int):
    """Отправляет сообщение m пользователю тикета/чата tid."""
    t = await db.get_ticket(tid)
    if not t:
        return await m.reply("❌ Не найдено")
    is_chat = t.get("kind") == "chat"
    if is_chat and t["status"] == "closed":
        return await m.reply("🔒 Этот чат уже закрыт.")
    uid = t["user_id"]
    head = "💬 <b>Админ:</b>" if is_chat else f"💬 <b>Ответ поддержки</b> (тикет #{tid})"
    kb = chat_end_kb() if is_chat else user_reply_kb()
    try:
        if m.text:
            await bot.send_message(uid, f"{head}\n{esc(m.text)}" if is_chat else f"{head}\n\n{esc(m.text)}", reply_markup=kb)
        else:
            await bot.send_message(uid, head)
            await bot.copy_message(uid, m.chat.id, m.message_id, reply_markup=kb)
    except TelegramForbiddenError:
        return await m.reply("⚠️ Не доставлено: пользователь заблокировал бота.")
    except Exception as e:
        return await m.reply(f"⚠️ Не удалось отправить: {esc(e)}")

    staff_id = m.from_user.id
    await db.add_ticket_message(tid, "staff", staff_id, msg_text(m))
    await db.mark_answered(tid, staff_id)
    await db.log(staff_id, "chat_reply" if is_chat else "ticket_reply", f"#{tid} user={uid}")
    await ack(m, f"✅ Ответ отправлен (#{tid})")

    who = m.from_user.full_name or str(staff_id)
    for n in await db.head_notifs(tid):
        try:
            await bot.edit_message_reply_markup(chat_id=n["chat_id"], message_id=n["message_id"], reply_markup=answered_kb(tid, who))
        except Exception:
            pass


async def _ticket_reply_filter(m: Message):
    """Срабатывает, если сотрудник сделал reply на уведомление о тикете/чате."""
    if m.chat.type != ChatType.PRIVATE or not m.from_user or not m.reply_to_message:
        return False
    if not is_staff(m.from_user.id):
        return False
    tid = await db.notif_ticket(m.chat.id, m.reply_to_message.message_id)
    return {"ticket_id": tid} if tid else False


@router.message(_ticket_reply_filter)
async def staff_reply_by_reply(message: Message, bot: Bot, state: FSMContext, ticket_id: int):
    if await state.get_state() == StaffFSM.replying.state:
        await state.clear()
    await deliver_reply(message, bot, ticket_id)


@router.callback_query(F.data.startswith("tk:r:"))
async def cb_reply_btn(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    tid = int(cq.data.split(":")[2])
    if not await db.get_ticket(tid):
        return await cq.answer("Не найдено", show_alert=True)
    await state.set_state(StaffFSM.replying)
    await state.update_data(ticket_id=tid)
    await cq.message.answer(
        f"✍️ Напиши ответ для <b>#{tid}</b> — следующее сообщение (текст/фото/файл) уйдёт пользователю.",
        reply_markup=Kb(inline_keyboard=[[Btn(text="❌ Отмена", callback_data="tk:cancel")]]),
    )
    await cq.answer()


@router.message(StaffFSM.replying, PRIVATE, not_command)
async def staff_state_reply(message: Message, state: FSMContext, bot: Bot):
    if not is_staff(message.from_user.id):
        return
    tid = (await state.get_data()).get("ticket_id")
    await state.clear()
    if tid:
        await deliver_reply(message, bot, tid)


@router.message(StaffFSM.chatting, PRIVATE, not_command)
async def staff_chatting_message(message: Message, state: FSMContext, bot: Bot):
    """Админ «в диалоге»: каждое его сообщение уходит пользователю."""
    if not is_staff(message.from_user.id):
        return
    tid = (await state.get_data()).get("ticket_id")
    t = await db.get_ticket(tid) if tid else None
    if not t or t["status"] == "closed":
        await state.clear()
        return await message.answer("🔒 Этот чат уже закрыт.")
    _attach(message.from_user.id, tid)
    await deliver_reply(message, bot, tid)


@router.callback_query(F.data == "tk:cancel")
async def cb_cancel(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(cq.message, "❌ Отменено")
    await cq.answer()


@router.callback_query(F.data == "tk:leave")
async def cb_leave(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    _attached.pop(cq.from_user.id, None)
    await state.clear()
    try:
        await cq.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await cq.message.answer("🚪 Ты вышел из диалога. Новые сообщения снова будут приходить уведомлением.")
    await cq.answer()


# ───────────── панель ─────────────
STAFF_PANEL_TEXT = "🛠 <b>Панель поддержки</b>\n\nЗдесь ты отвечаешь на обращения и чаты пользователей."


def staff_panel_kb():
    rows = [[Btn(text="🎫 Тикеты и чаты", callback_data="tk:menu")],
            [Btn(text="✉️ Написать человеку", callback_data="dm:new")],
            [Btn(text="⭐ Мой рейтинг", callback_data="rt:me")]]
    if config.APP_STAFF_CAN_REVIEW:
        rows.insert(1, [Btn(text="📝 Заявки", callback_data="apps:panel")])
    rows.append([Btn(text="◀️ В меню", callback_data="menu:back")])
    return Kb(inline_keyboard=rows)


@router.message(Command("admin"), PRIVATE, lambda m: bool(m.from_user) and m.from_user.id != config.OWNER_ID and m.from_user.id in db.staff_ids)
async def cmd_staff_panel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(STAFF_PANEL_TEXT, reply_markup=staff_panel_kb())


@router.callback_query(F.data == "staff:panel")
async def cb_staff_panel(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    await safe_edit(cq.message, STAFF_PANEL_TEXT, staff_panel_kb())
    await cq.answer()


@router.callback_query(F.data == "tk:menu")
async def cb_tk_menu(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    _attached.pop(cq.from_user.id, None)
    c = await db.ticket_counts()
    o, a, cl = c.get("open", 0), c.get("answered", 0), c.get("closed", 0)
    text = (f"🎫 <b>Тикеты и чаты</b>\n\n⏳ Ждут ответа: <b>{o}</b>\n✅ Отвечены: <b>{a}</b>\n🔒 Закрыты: <b>{cl}</b>\n\n"
            f"🎫 — обращение, 💬 — живой чат")
    kb = Kb(inline_keyboard=[
        [Btn(text=f"⏳ Ждут ответа ({o})", callback_data="tk:l:open:0")],
        [Btn(text=f"✅ Отвечены ({a})", callback_data="tk:l:answered:0")],
        [Btn(text=f"🔒 Закрытые ({cl})", callback_data="tk:l:closed:0")],
        [Btn(text="◀️ Назад", callback_data=_back_target(cq.from_user.id))],
    ])
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("tk:l:"))
async def cb_tk_list(cq: CallbackQuery):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    _, _, status, page_s = cq.data.split(":")
    if status not in STATUS:
        return await cq.answer()
    page = int(page_s)
    total = (await db.ticket_counts()).get(status, 0)
    items = await db.tickets_by_status(status, PAGE, page * PAGE)
    if not items:
        return await cq.answer("Здесь пока пусто", show_alert=True)
    rows = []
    for t in items:
        unread = f" 🔔{t['unread']}" if t.get("unread") and status != "closed" else ""
        label = f"{KIND_ICON.get(t.get('kind'), '🎫')} #{t['id']} • {display_name(t)[:16]} • {fmt_ts(t['updated_at'])}{unread}"
        rows.append([Btn(text=label, callback_data=f"tk:v:{t['id']}")])
    nav = []
    if page > 0:
        nav.append(Btn(text="⬅️", callback_data=f"tk:l:{status}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(Btn(text="➡️", callback_data=f"tk:l:{status}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([Btn(text="◀️ Назад", callback_data="tk:menu")])
    pages = max(1, -(-total // PAGE))
    await safe_edit(cq.message, f"🎫 <b>{STATUS[status].capitalize()}</b> — {total} шт. (стр. {page + 1}/{pages})", Kb(inline_keyboard=rows))
    await cq.answer()


async def render_parts(tid: int, panel: bool, live: bool):
    """Возвращает (части_текста, клавиатура, тикет). Переписка показывается ЦЕЛИКОМ (до 200 сообщений),
    при необходимости разбивается на несколько сообщений; клавиатура — на последнем."""
    t = await db.get_ticket(tid)
    if not t:
        return None, None, None
    is_chat = t.get("kind") == "chat"
    head = [f"{KIND_ICON.get(t.get('kind'), '🎫')} <b>{'Чат' if is_chat else 'Тикет'} #{tid}</b> — {STATUS.get(t['status'], t['status'])}",
            f"👤 {who_line(t['user_id'], t.get('full_name'), t.get('username'))}",
            f"🕒 Создан: {fmt_ts(t['created_at'])} • обновлён: {fmt_ts(t['updated_at'])}"]
    if t.get("answered_by"):
        au = await db.get_user(t["answered_by"])
        head.append(f"🛠 Ответил: {esc(au['full_name']) if au else t['answered_by']} ({fmt_ts(t['answered_at'])})")

    msgs = await db.ticket_messages(tid, 200)
    blocks = [f"{'👤' if m['sender'] == 'user' else '🛠'} <i>{fmt_ts(m['created_at'])}</i>\n{esc((m['text'] or '')[:500])}" for m in msgs]

    parts, cur = [], "\n".join(head)
    for b in blocks:
        if len(cur) + len(b) + 2 > PART_LIMIT:
            parts.append(cur)
            cur = b
        else:
            cur += "\n\n" + b
    if live:
        cur += "\n\n💬 <i>Ты в диалоге: всё, что напишешь сюда, уйдёт пользователю. Новые сообщения клиента придут сюда сразу.</i>"
    parts.append(cur)

    rows = []
    if t["status"] != "closed":
        if is_chat:
            rows.append([Btn(text="🚪 Выйти из диалога", callback_data="tk:leave"), Btn(text="🔚 Закрыть чат", callback_data=f"tk:cv:{tid}")])
        else:
            rows.append([Btn(text="✉️ Ответить", callback_data=f"tk:r:{tid}"), Btn(text="✅ Закрыть", callback_data=f"tk:cv:{tid}")])
    else:
        rows.append([Btn(text="✉️ Ответить", callback_data=f"tk:r:{tid}")])
    if panel:
        rows.append([Btn(text="◀️ К списку", callback_data=f"tk:l:{t['status']}:0")])
    return parts, Kb(inline_keyboard=rows), t


async def _show_ticket(cq: CallbackQuery, state: FSMContext, tid: int, panel: bool, edit: bool):
    parts, kb, t = await render_parts(tid, panel, live=False)
    if not parts:
        return await cq.answer("Не найдено", show_alert=True)
    live = t.get("kind") == "chat" and t["status"] != "closed"
    if live:  # смотрим открытый чат — входим в диалог
        parts, kb, t = await render_parts(tid, panel, live=True)
        _attach(cq.from_user.id, tid)
        await state.set_state(StaffFSM.chatting)
        await state.update_data(ticket_id=tid)
    await db.clear_unread(tid)
    if edit and len(parts) == 1:
        await safe_edit(cq.message, parts[0], kb)
    else:
        for p in parts[:-1]:
            await cq.message.answer(p)
        await cq.message.answer(parts[-1], reply_markup=kb)
    await cq.answer()


@router.callback_query(F.data.startswith("tk:v:"))
async def cb_tk_view(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await _show_ticket(cq, state, int(cq.data.split(":")[2]), panel=True, edit=True)


@router.callback_query(F.data.startswith("tk:h:"))
async def cb_tk_history(cq: CallbackQuery, state: FSMContext):
    """«Посмотреть» / «История» из уведомления — отдельными сообщениями, уведомление не затираем."""
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await _show_ticket(cq, state, int(cq.data.split(":")[2]), panel=False, edit=False)


async def _close(bot: Bot, tid: int, by: int, reason: str = "staff") -> bool:
    """reason: staff — закрыл админ, user — закрыл сам пользователь, idle — по таймауту."""
    t = await db.get_ticket(tid)
    if not t or not await db.close_ticket(tid):
        return False
    attached = _attached_staff(tid)
    _detach_ticket(tid)
    await db.log(by, "chat_close" if t.get("kind") == "chat" else "ticket_close", f"#{tid} {reason}")
    is_chat = t.get("kind") == "chat"

    rate = await _rating_prompt(t)   # ⭐ после закрытия игрок оценивает админа (1–5)
    if reason != "user":  # пользователю сообщаем, если закрыл не он сам
        if is_chat:
            txt = (f"🔒 Чат #{tid} завершён из-за неактивности. Если нужна помощь — /support" if reason == "idle"
                   else f"🔒 Чат #{tid} завершён админом. Если остались вопросы — /support")
        else:
            txt = f"🔒 Тикет <b>#{tid}</b> закрыт. Если остались вопросы — /support"
        try:
            await bot.send_message(t["user_id"], txt + rate, reply_markup=rating_kb(tid) if rate else None)
        except Exception:
            pass
    else:
        if rate:   # закрыл сам игрок: его сообщение «чат завершён» правит вызывающий код, оценку шлём отдельным сообщением
            try:
                await bot.send_message(t["user_id"], rate.strip(), reply_markup=rating_kb(tid))
            except Exception:
                pass
        for sid in attached:
            try:
                await bot.send_message(sid, f"🔒 Пользователь завершил чат #{tid}.")
            except Exception:
                pass

    for n in await db.head_notifs(tid):
        try:
            await bot.edit_message_reply_markup(chat_id=n["chat_id"], message_id=n["message_id"], reply_markup=closed_kb(tid))
        except Exception:
            pass
    return True


@router.callback_query(F.data.startswith("tk:cv:"))
async def cb_close_from_view(cq: CallbackQuery, bot: Bot, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    tid = int(cq.data.split(":")[2])
    if not await _close(bot, tid, cq.from_user.id):
        return await cq.answer("Уже закрыт", show_alert=True)
    await state.clear()
    parts, kb, _ = await render_parts(tid, panel=True, live=False)
    if parts:
        await safe_edit(cq.message, parts[-1], kb)
    await cq.answer("Закрыто")


@router.callback_query(F.data.startswith("tk:c:"))
async def cb_close_from_notif(cq: CallbackQuery, bot: Bot):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    tid = int(cq.data.split(":")[2])
    if not await _close(bot, tid, cq.from_user.id):
        return await cq.answer("Уже закрыт", show_alert=True)
    await cq.answer("Закрыто")


# ───────────── автозакрытие неактивных чатов ─────────────
async def chat_janitor(bot: Bot):
    """Раз в минуту закрывает чаты, в которых давно никто не писал (чтобы чат не «залипал» у пользователя)."""
    while True:
        await asyncio.sleep(60)
        try:
            for t in await db.stale_chats(int(time.time()) - config.CHAT_IDLE_TIMEOUT):
                await _close(bot, t["id"], 0, reason="idle")
        except Exception:
            log.exception("chat janitor failed")
