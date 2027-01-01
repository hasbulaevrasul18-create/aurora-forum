"""Люди: список всех зарегистрированных, поиск, карточка игрока и личные сообщения админ ↔ игрок.

👥 Пользователи (Админ-панель): сколько людей, список «#ID в боте • @ник • Telegram ID • имя» постранично,
   🔍 поиск по @username / Telegram ID / #ID в боте, 📥 CSV. Ник берётся из базы «вживую»: если человек сменил
   @username в Telegram — как только он что-то нажмёт/напишет боту, в списке сразу новый (старые ники — в карточке).
   Любую строку списка можно открыть командой /u_<Telegram ID> — карточка игрока с быстрыми действиями.

✉️ Написать человеку (владелец и админы поддержки): по @username, Telegram ID или #ID в боте → пишешь текст/фото/файл →
   игрок получает сообщение «от администрации» с кнопкой «↩️ Ответить»; его ответ приходит тебе с кнопкой «✉️ Ответить».
"""
import csv
import datetime
import io
import logging
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
from db import db
from handlers_admin import AdminFSM, _coin_amount_kb, _coin_target_text
from handlers_support import fmt_ts, is_staff, who_line
from keyboards import amount_kb
from utils import esc, fmt_num, safe_edit

log = logging.getLogger("aurora.people")
router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE
USERS_PAGE = 15
_MSK = datetime.timezone(datetime.timedelta(hours=3))


class PeopleFSM(StatesGroup):
    find = State()


class DMFSM(StatesGroup):
    target = State()   # админ вводит, кому писать
    text = State()     # админ пишет сообщение
    reply = State()    # игрок отвечает администрации


def not_cmd(m: Message) -> bool:
    return not (m.text or "").startswith("/")


def _is_owner(uid: int) -> bool:
    return uid == config.OWNER_ID


def _panel(uid: int) -> str:
    return "admin:panel" if _is_owner(uid) else "staff:panel"


def _tag(u: dict) -> str:
    return f"@{esc(u['username'])}" if u.get("username") else "—"


# ═══════════════════════ СПИСОК ПОЛЬЗОВАТЕЛЕЙ ═══════════════════════
@router.callback_query(F.data == "admin:users")
async def cb_users(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    await state.clear()
    now = int(time.time())
    total, starters = await db.count_users(), await db.count_starters()
    day, week = await db.count_starters(now - 86400), await db.count_starters(now - 7 * 86400)
    text = (f"👥 <b>Пользователи</b>\n\n"
            f"📝 Зарегистрировано в боте: <b>{total}</b>\n"
            f"▶️ Нажали /start: <b>{starters}</b>\n"
            f"🆕 Новых /start: за 24 ч — <b>{day}</b>, за 7 дн. — <b>{week}</b>\n\n"
            f"ID в боте выдаётся по порядку регистрации: 0, 1, 2, 3…")
    kb = Kb(inline_keyboard=[
        [Btn(text="📋 Список всех зарегистрированных", callback_data="admin:ulist:0")],
        [Btn(text="🔍 Найти человека", callback_data="usr:find")],
        [Btn(text="📥 Скачать CSV", callback_data="admin:ucsv")],
        [Btn(text="◀️ Назад", callback_data="admin:panel")],
    ])
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("admin:ulist:"))
async def cb_ulist(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return
    total = await db.count_users()
    pages = max(1, -(-total // USERS_PAGE))
    page = min(max(int(cq.data.split(":")[2]), 0), pages - 1)
    rows = await db.list_users(USERS_PAGE, page * USERS_PAGE)
    lines = [f"📋 <b>Зарегистрированные</b> — {total} чел.\n<i>#ID в боте • @ник • Telegram ID • имя</i>\n"]
    for u in rows:
        lines.append(f"<b>#{u['seq_id']}</b> • {_tag(u)} • <code>{u['user_id']}</code> • {esc((u.get('full_name') or '')[:24])}\n    ↳ /u_{u['user_id']}")
    if not rows:
        lines.append("Пока никого нет.")
    lines.append("\nНажми на <b>/u_…</b> под человеком, чтобы открыть его карточку.")
    nav = []
    if page > 0:
        nav.append(Btn(text="◀️", callback_data=f"admin:ulist:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="admin:noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶️", callback_data=f"admin:ulist:{page + 1}"))
    kb = Kb(inline_keyboard=[nav, [Btn(text="🔍 Найти", callback_data="usr:find"), Btn(text="◀️ Назад", callback_data="admin:users")]])
    await safe_edit(cq.message, "\n".join(lines), kb)
    await cq.answer()


@router.callback_query(F.data == "admin:ucsv")
async def cb_ucsv(cq: CallbackQuery, bot: Bot):
    if not _is_owner(cq.from_user.id):
        return
    rows = await db.list_users(10 ** 9, 0)
    if not rows:
        return await cq.answer("Список пуст", show_alert=True)
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf, delimiter=";")
    w.writerow(["ID в боте", "Telegram ID", "Username", "Имя", "Баланс ₽", "Регистрация"])
    for u in rows:
        ts = datetime.datetime.fromtimestamp(u["created_at"], _MSK).strftime("%Y-%m-%d %H:%M") if u.get("created_at") else ""
        w.writerow([u["seq_id"], u["user_id"], f"@{u['username']}" if u.get("username") else "", u.get("full_name") or "", u["balance"], ts])
    file = BufferedInputFile(buf.getvalue().encode("utf-8"), filename=f"users_{int(time.time())}.csv")
    await bot.send_document(cq.from_user.id, file, caption=f"📥 Пользователи: {len(rows)}")
    await cq.answer("Отправлено в лс")


# ═══════════════════════ ПОИСК И КАРТОЧКА ═══════════════════════
@router.callback_query(F.data == "usr:find")
async def cb_find(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    await state.set_state(PeopleFSM.find)
    await safe_edit(cq.message, "🔍 Пришли <b>@username</b>, <b>Telegram ID</b> или <b>#ID в боте</b> (например <code>#12</code>):",
                    Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="admin:users")]]))
    await cq.answer()


@router.message(PeopleFSM.find, PRIVATE, not_cmd)
async def find_msg(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    u = await db.find_user(message.text or "")
    if not u:
        return await message.answer("❌ Не найден. Человек должен хоть раз написать боту. Попробуй ещё раз или нажми «Назад» выше.")
    await state.clear()
    text, kb = await _card(u)
    await message.answer(text, reply_markup=kb)


@router.message(PRIVATE, F.text.regexp(r"^/u_\d+(@\w+)?$"))
async def cmd_card(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    await state.clear()
    uid = int(message.text.split("@")[0][3:])
    u = await db.get_user(uid)
    if not u:
        return await message.answer("❌ Такого пользователя нет в базе.")
    text, kb = await _card(u)
    await message.answer(text, reply_markup=kb)


async def _card(u: dict):
    uid = u["user_id"]
    prof = await db.get_profile(uid)
    apps = await db.user_apps(uid, 50)
    acc = sum(1 for a in apps if a["status"] == "accepted")
    pend = sum(1 for a in apps if a["status"] == "pending")
    refs = await db.count_referrals(uid)
    hist = await db.username_history(uid, 3)
    bl = await db.bl_check(uid)
    reg = datetime.datetime.fromtimestamp(u["created_at"], _MSK).strftime("%d.%m.%Y %H:%M") if u.get("created_at") else "—"
    lines = [
        f"👤 <b>Карточка игрока</b>\n",
        f"🆔 ID в боте: <b>{u['seq_id']}</b>",
        f"🔢 Telegram ID: <code>{uid}</code>",
        f"🔗 Username: {_tag(u)}",
        f"📛 Имя: {esc(u.get('full_name') or '—')}",
        f"📅 Регистрация: {reg}",
        f"💰 Баланс: <b>{fmt_num(u['balance'])}₽</b> • 🪙 <b>{fmt_num(prof['coins'])}</b> • ⭐ {prof['rep']}",
        f"👥 Пригласил друзей: {refs}" + (f" • пришёл от ID {u['referrer']}" if u.get("referrer") else ""),
        f"📝 Заявки: всего {len(apps)}, принято {acc}, ждут {pend}",
    ]
    if bl:
        lines.append("🚫 <b>В чёрном списке бота</b>")
    if hist:
        lines.append("\n📛 Смена ников:")
        for h in hist:
            when = datetime.datetime.fromtimestamp(h["ts"], _MSK).strftime("%d.%m.%y")
            lines.append(f"• {when}: {'@' + esc(h['old_username']) if h['old_username'] else '—'} → {'@' + esc(h['new_username']) if h['new_username'] else '—'}")
    kb = Kb(inline_keyboard=[
        [Btn(text="✉️ Написать", callback_data=f"dm:to:{uid}"), Btn(text="📝 Заявки", callback_data=f"usr:apps:{uid}")],
        [Btn(text="💰 Баланс ₽", callback_data=f"usr:bal:{uid}"), Btn(text="🪙 Монеты", callback_data=f"usr:coin:{uid}")],
        [Btn(text="✅ Убрать из ЧС" if bl else "🚫 В ЧС", callback_data=f"usr:bl:{uid}")],
        [Btn(text="◀️ К пользователям", callback_data="admin:users")],
    ])
    return "\n".join(lines), kb


@router.callback_query(F.data.regexp(r"^usr:apps:\d+$"))
async def cb_user_apps(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return
    uid = int(cq.data.split(":")[2])
    apps = await db.user_apps(uid, 10)
    if not apps:
        return await cq.answer("Заявок нет", show_alert=True)
    icon = {"pending": "⏳", "accepted": "✅", "rejected": "❌"}
    rows = [[Btn(text=f"{icon.get(a['status'], '•')} #{a['id']} • {a['position_title'][:30]}", callback_data=f"apps:v:{a['id']}")] for a in apps]
    rows.append([Btn(text="◀️ Назад", callback_data="admin:users")])
    await safe_edit(cq.message, "📝 <b>Заявки игрока</b>", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^usr:bal:\d+$"))
async def cb_user_bal(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    u = await db.get_user(int(cq.data.split(":")[2]))
    if not u:
        return await cq.answer("Не найден", show_alert=True)
    await state.set_state(AdminFSM.give_amount)
    await state.update_data(target=u["user_id"])
    await cq.message.answer(f"👤 <b>{esc(u['full_name'])}</b>\nБаланс: <b>{u['balance']}₽</b>\nВыбери сумму (или напиши число; минус — списать):",
                            reply_markup=amount_kb("give_amt"))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^usr:coin:\d+$"))
async def cb_user_coin(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    u = await db.get_user(int(cq.data.split(":")[2]))
    if not u:
        return await cq.answer("Не найден", show_alert=True)
    await state.set_state(AdminFSM.coin_amount)
    await state.update_data(target=u["user_id"])
    await cq.message.answer(await _coin_target_text(u), reply_markup=_coin_amount_kb())
    await cq.answer()


@router.callback_query(F.data.regexp(r"^usr:bl:\d+$"))
async def cb_user_bl(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return
    uid = int(cq.data.split(":")[2])
    if uid == config.OWNER_ID:
        return await cq.answer("Себя в ЧС нельзя 😅", show_alert=True)
    if await db.bl_check(uid):
        await db.bl_remove(uid)
        await db.log(cq.from_user.id, "bl_remove", f"user={uid}")
        await cq.answer("Убран из ЧС")
    else:
        await db.bl_add(uid)
        await db.log(cq.from_user.id, "bl_add", f"user={uid}")
        await cq.answer("Добавлен в ЧС")
    u = await db.get_user(uid)
    text, kb = await _card(u)
    await safe_edit(cq.message, text, kb)


# ═══════════════════════ ЛИЧНЫЕ СООБЩЕНИЯ ═══════════════════════
async def _ask_target(target, state: FSMContext, edit: bool):
    await state.set_state(DMFSM.target)
    text = ("✉️ <b>Написать человеку</b>\n\nПришли <b>@username</b>, <b>Telegram ID</b> или <b>#ID в боте</b> (например <code>#12</code>).\n"
            "Написать можно только тому, кто уже запускал бота.")
    kb = Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="dm:cancel")]])
    if edit:
        await safe_edit(target, text, kb)
    else:
        await target.answer(text, reply_markup=kb)


@router.callback_query(F.data == "dm:new")
async def cb_dm_new(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await _ask_target(cq.message, state, True)
    await cq.answer()


@router.message(Command("write", "написать", "dm"), PRIVATE)
async def cmd_dm(message: Message, state: FSMContext):
    if not is_staff(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        u = await db.find_user(parts[1])
        if u:
            await state.set_state(DMFSM.text)
            await state.update_data(target=u["user_id"])
            return await message.answer(_compose_prompt(u), reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="dm:cancel")]]))
        await message.answer("❌ Не нашёл такого человека.")
    await _ask_target(message, state, False)


@router.callback_query(F.data == "dm:cancel")
async def cb_dm_cancel(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    if is_staff(cq.from_user.id):
        await safe_edit(cq.message, "✖️ Отменено.", Kb(inline_keyboard=[[Btn(text="◀️ В панель", callback_data=_panel(cq.from_user.id))]]))
    else:
        await safe_edit(cq.message, "✖️ Отменено.", Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]))
    await cq.answer()


def _compose_prompt(u: dict) -> str:
    return (f"✉️ Кому: <b>{esc(u.get('full_name') or '')}</b> {_tag(u)} • ID в боте <b>{u['seq_id']}</b> • <code>{u['user_id']}</code>\n\n"
            f"Пришли сообщение — текст, фото, видео или файл. Игрок получит его «от администрации» и сможет ответить.")


@router.message(DMFSM.target, PRIVATE, not_cmd)
async def dm_target_msg(message: Message, state: FSMContext):
    if not is_staff(message.from_user.id):
        return
    u = await db.find_user(message.text or "")
    if not u:
        return await message.answer("❌ Не нашёл. Человек должен хоть раз написать боту. Попробуй другой @username / ID или нажми «Отмена» выше.")
    await state.set_state(DMFSM.text)
    await state.update_data(target=u["user_id"])
    await message.answer(_compose_prompt(u), reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="dm:cancel")]]))


@router.callback_query(F.data.regexp(r"^dm:to:\d+$"))
async def cb_dm_to(cq: CallbackQuery, state: FSMContext):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    u = await db.get_user(int(cq.data.split(":")[2]))
    if not u:
        return await cq.answer("Игрок не найден", show_alert=True)
    await state.set_state(DMFSM.text)
    await state.update_data(target=u["user_id"])
    await cq.message.answer(_compose_prompt(u), reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="dm:cancel")]]))
    await cq.answer()


@router.message(DMFSM.text, PRIVATE, not_cmd)
async def dm_send(message: Message, state: FSMContext, bot: Bot):
    if not is_staff(message.from_user.id):
        return
    uid = (await state.get_data()).get("target")
    u = await db.get_user(uid) if uid else None
    if not u:
        await state.clear()
        return await message.answer("⚠️ Получатель потерялся, начни заново.")
    reply_kb = Kb(inline_keyboard=[[Btn(text="↩️ Ответить администрации", callback_data=f"dm:r:{message.from_user.id}")]])
    header = "✉️ <b>Сообщение от администрации</b>"
    try:
        if message.text:
            await bot.send_message(uid, f"{header}\n\n{message.html_text}", reply_markup=reply_kb)
        else:
            await bot.send_message(uid, header)
            await bot.copy_message(uid, message.chat.id, message.message_id, reply_markup=reply_kb)
    except TelegramForbiddenError:
        await state.clear()
        return await message.answer("⚠️ Не доставлено: игрок заблокировал бота.",
                                    reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ В панель", callback_data=_panel(message.from_user.id))]]))
    except Exception as e:
        await state.clear()
        return await message.answer(f"⚠️ Не удалось отправить: {esc(e)}")
    await state.clear()
    preview = (message.text or message.caption or f"[{message.content_type}]")[:200]
    await db.log(message.from_user.id, "dm_send", f"to={uid} {preview}")
    await message.answer(f"✅ Отправлено: <b>{esc(u.get('full_name') or '')}</b> {_tag(u)}",
                         reply_markup=Kb(inline_keyboard=[
                             [Btn(text="✉️ Написать ещё раз", callback_data=f"dm:to:{uid}")],
                             [Btn(text="◀️ В панель", callback_data=_panel(message.from_user.id))]]))


# ── ответ игрока администрации ──
@router.callback_query(F.data.regexp(r"^dm:r:\d+$"))
async def cb_dm_reply(cq: CallbackQuery, state: FSMContext):
    admin_id = int(cq.data.split(":")[2])
    if not is_staff(admin_id):
        return await cq.answer("Этот админ больше недоступен", show_alert=True)
    await state.set_state(DMFSM.reply)
    await state.update_data(admin=admin_id)
    await cq.message.answer("↩️ Напиши ответ администрации одним сообщением (текст, фото или файл):",
                            reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="dm:cancel")]]))
    await cq.answer()


@router.message(DMFSM.reply, PRIVATE, not_cmd)
async def dm_user_reply(message: Message, state: FSMContext, bot: Bot):
    left = await db.get_fcd(message.from_user.id, "dmreply")
    if left > 0:
        return await message.answer(f"⏳ Не так быстро — подожди {left} сек.")
    admin_id = (await state.get_data()).get("admin", config.OWNER_ID)
    await state.clear()
    await db.set_fcd(message.from_user.id, "dmreply", 5)
    u = await db.get_or_create_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    head = f"💬 <b>Ответ игрока</b>\n{who_line(u['user_id'], u['full_name'], u['username'])} • ID в боте <b>{u['seq_id']}</b>"
    kb = Kb(inline_keyboard=[[Btn(text="✉️ Ответить", callback_data=f"dm:to:{u['user_id']}")]])
    delivered = False
    for rid in dict.fromkeys([admin_id, config.OWNER_ID]):
        try:
            await bot.send_message(rid, head)
            await bot.copy_message(rid, message.chat.id, message.message_id, reply_markup=kb)
            delivered = True
            break
        except Exception:
            continue
    await message.answer("✅ Ответ отправлен администрации." if delivered else "⚠️ Не удалось доставить ответ, попробуй позже или напиши в /support.")
