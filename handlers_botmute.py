"""🔇 Мут в боте (только владелец).

Админ-панель → «🔇 Муты» → ➕ Выдать мут: человек (@username / ID / #ID / ник) → срок кнопкой или своим (30m, 2h, 1d) → причина.
Пока мут действует, бот не отвечает человеку и не выполняет его кнопки — он видит, до какого времени мут и за что.
Снять мут: «🔇 Муты» → нажать на человека → «🔊 Снять мут». Истёкшие муты снимаются сами.
"""
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
from db import db
from handlers_mod import _FOREVER, fmt_duration, parse_duration
from utils import esc, fmt_dt, mention, safe_edit

router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE

DURATIONS = [(600, "10 мин"), (3600, "1 час"), (21600, "6 часов"), (86400, "1 день"),
             (604800, "7 дней"), (2592000, "30 дней"), (0, "Навсегда")]


class MuteFSM(StatesGroup):
    user = State()
    custom = State()
    reason = State()


def _owner(uid: int) -> bool:
    return uid == config.OWNER_ID


def _name(r: dict) -> str:
    return r.get("game_nick") or r.get("full_name") or (f"@{r['username']}" if r.get("username") else str(r["user_id"]))


def _until_txt(ts: int) -> str:
    return "навсегда" if not ts else f"до {fmt_dt(ts)} (МСК)"


# ═══════════════════════ МЕНЮ ═══════════════════════
@router.callback_query(F.data == "mute:menu")
async def cb_menu(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return await cq.answer("⛔ Только владелец", show_alert=True)
    await state.clear()
    items = await db.bot_mute_list(20)
    rows = [[Btn(text=f"🔇 {_name(m)[:22]} • {_until_txt(m['until_ts'])}"[:60], callback_data=f"mute:v:{m['user_id']}")] for m in items]
    rows.append([Btn(text="➕ Выдать мут", callback_data="mute:new")])
    rows.append([Btn(text="◀️ Назад", callback_data="admin:panel")])
    await safe_edit(cq.message, f"🔇 <b>Муты в боте</b>: {len(items)}\n\nЗамученный человек не может пользоваться ботом. Нажми на мут, чтобы снять его.",
                    Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^mute:v:\d+$"))
async def cb_view(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    uid = int(cq.data.split(":")[2])
    m = await db.bot_mute_get(uid)
    if not m:
        return await cq.answer("Мута уже нет", show_alert=True)
    u = await db.get_user(uid) or {}
    text = (f"🔇 <b>Мут</b>\n\n👤 {mention(uid, _name({**u, 'user_id': uid}))} • <code>{uid}</code>\n"
            f"⏳ {_until_txt(m['until_ts'])}\n💬 Причина: {esc(m['reason']) or '—'}\n📅 Выдан: {fmt_dt(m['created_at'])}")
    await safe_edit(cq.message, text, Kb(inline_keyboard=[
        [Btn(text="🔊 Снять мут", callback_data=f"mute:un:{uid}")],
        [Btn(text="◀️ Назад", callback_data="mute:menu")]]))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^mute:un:\d+$"))
async def cb_unmute(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    uid = int(cq.data.split(":")[2])
    await db.bot_mute_remove(uid)
    await db.log(cq.from_user.id, "bot_unmute", f"user={uid}")
    try:
        await bot.send_message(uid, "🔊 С тебя снят мут. Бот снова доступен.")
    except Exception:
        pass
    await cq.answer("Мут снят")
    items = await db.bot_mute_list(20)
    rows = [[Btn(text=f"🔇 {_name(m)[:22]} • {_until_txt(m['until_ts'])}"[:60], callback_data=f"mute:v:{m['user_id']}")] for m in items]
    rows.append([Btn(text="➕ Выдать мут", callback_data="mute:new")])
    rows.append([Btn(text="◀️ Назад", callback_data="admin:panel")])
    await safe_edit(cq.message, f"✅ Мут снят.\n\n🔇 <b>Муты в боте</b>: {len(items)}", Kb(inline_keyboard=rows))


# ═══════════════════════ ВЫДАЧА ═══════════════════════
@router.callback_query(F.data == "mute:new")
async def cb_new(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    await state.set_state(MuteFSM.user)
    await safe_edit(cq.message, "🔇 <b>Выдать мут</b>\n\nПришли <b>@username</b>, <b>Telegram ID</b>, <b>#ID в боте</b> или <b>игровой ник</b> человека.",
                    Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="mute:menu")]]))
    await cq.answer()


@router.message(MuteFSM.user, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_user(message: Message, state: FSMContext):
    if not _owner(message.from_user.id):
        return
    u = await db.find_user((message.text or "").strip())
    if not u:
        return await message.answer("❌ Не нашёл такого человека (он должен хотя бы раз запустить бота). Пришли ещё раз.")
    if u["user_id"] == config.OWNER_ID:
        return await message.answer("😅 Владельца замутить нельзя.")
    await state.update_data(uid=u["user_id"], uname=_name(u))
    await state.set_state(None)
    rows, row = [], []
    for secs, label in DURATIONS:
        row.append(Btn(text=label, callback_data=f"mute:d:{secs}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([Btn(text="✍️ Свой срок", callback_data="mute:d:custom")])
    rows.append([Btn(text="◀️ Отмена", callback_data="mute:menu")])
    await message.answer(f"🔇 Мут для <b>{esc(_name(u))}</b>\n\nНа сколько?", reply_markup=Kb(inline_keyboard=rows))


async def _ask_reason(msg: Message, state: FSMContext, secs: int):
    await state.update_data(secs=secs)
    await state.set_state(MuteFSM.reason)
    await msg.answer(f"⏳ Срок: <b>{fmt_duration(secs if secs > 0 else -1)}</b>\n\nНапиши <b>причину</b> (её увидит игрок) или нажми кнопку.",
                     reply_markup=Kb(inline_keyboard=[[Btn(text="➡️ Без причины", callback_data="mute:noreason")],
                                                      [Btn(text="◀️ Отмена", callback_data="mute:menu")]]))


@router.callback_query(F.data.regexp(r"^mute:d:\d+$"))
async def cb_duration(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    if not (await state.get_data()).get("uid"):
        return await cq.answer("Сессия устарела, начни заново", show_alert=True)
    await _ask_reason(cq.message, state, int(cq.data.split(":")[2]))
    await cq.answer()


@router.callback_query(F.data == "mute:d:custom")
async def cb_custom(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    if not (await state.get_data()).get("uid"):
        return await cq.answer("Сессия устарела, начни заново", show_alert=True)
    await state.set_state(MuteFSM.custom)
    await safe_edit(cq.message, "✍️ Пришли срок: <code>30m</code>, <code>2h</code>, <code>1d</code>, <code>1w</code> "
                    "(м/ч/д/н тоже подходят) или <code>навсегда</code>.",
                    Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="mute:menu")]]))
    await cq.answer()


@router.message(MuteFSM.custom, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_custom(message: Message, state: FSMContext):
    if not _owner(message.from_user.id):
        return
    t = (message.text or "").strip().lower()
    secs = parse_duration(t)
    if secs == -1 and t.split()[:1] and t.split()[0] not in _FOREVER:
        return await message.answer("❌ Не понял срок. Примеры: <code>30m</code>, <code>2h</code>, <code>1d</code>, <code>навсегда</code>.")
    await _ask_reason(message, state, max(secs, 0))


async def _apply(bot: Bot, by: int, data: dict, reason: str) -> str:
    uid, secs = data["uid"], data.get("secs", 0)
    until = int(time.time()) + secs if secs > 0 else 0
    await db.bot_mute_add(uid, until, reason, by)
    await db.log(by, "bot_mute", f"user={uid} {fmt_duration(secs if secs > 0 else -1)} {reason}")
    note = ""
    try:
        await bot.send_message(uid, f"🔇 <b>Ты получил мут в боте</b> — {_until_txt(until)}\n💬 Причина: {esc(reason) or '—'}")
    except Exception:
        note = "\n⚠️ Игроку не удалось отправить уведомление."
    return f"✅ Замучен: <b>{esc(data.get('uname', uid))}</b> — {_until_txt(until)}{note}"


@router.callback_query(F.data == "mute:noreason", StateFilter(MuteFSM.reason))
async def cb_noreason(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    data = await state.get_data()
    await state.clear()
    res = await _apply(bot, cq.from_user.id, data, "")
    await safe_edit(cq.message, res, Kb(inline_keyboard=[[Btn(text="🔇 К мутам", callback_data="mute:menu")]]))
    await cq.answer("Готово")


@router.message(MuteFSM.reason, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_reason(message: Message, state: FSMContext, bot: Bot):
    if not _owner(message.from_user.id):
        return
    data = await state.get_data()
    await state.clear()
    res = await _apply(bot, message.from_user.id, data, (message.text or "").strip()[:300])
    await message.answer(res, reply_markup=Kb(inline_keyboard=[[Btn(text="🔇 К мутам", callback_data="mute:menu")]]))
