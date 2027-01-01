"""🍀 Управление удачей в играх на монеты — только владелец бота (OWNER_ID).

Команды:
  /luck                    — статус и подсказка
  /luck all 30             — удача +30% для ВСЕХ игроков
  /luck @user 50           — удача +50% одному игроку (@username, Telegram ID, #ID в боте или игровой ник)
  /luck @user 0            — вернуть игроку обычную игру
  /luck all 0              — вернуть обычную игру всем
  /luck list               — у кого сейчас особая удача
  /luck reset              — всё в обычный режим
То же самое — кнопкой «🍀 Удача» в Админ-панели. Игроки об изменениях ничего не узнают.

Что значит «удача N%»: шанс, что конкретная игра / ход пройдёт «счастливо» (проверка идёт каждый раз заново).
Если игроку «повезло», игра незаметно подправляет исход в его пользу:
  • 🎡 колесо — сектор не меньше x1          • 🎟 скретч — минимум две одинаковые
  • 🚀 ракета — взрыв не раньше x1.9         • 💣 сапёр / 🗼 башня — на мину попасть нельзя (мина переезжает)
  • 🃏 блэкджек — карта без перебора         • 🃏 хай-лоу — выпадает верная карта
  • 🎰 рулетка и 🪙 монетка — ставка выигрывает
Выплаты (множители) остаются теми же — меняется только шанс выигрыша. 0 = обычная игра, 100 = «везёт всегда».
Игры на родных кубиках/анимациях Telegram (🎯 🏀 ⚽ 🎳 🎰 слоты, 🎲 два кубика) не затрагиваются: их результат выбирает сам Telegram.
Удача действует только на игровые монеты 🪙 и никак не связана с балансом ₽ и донатом.
"""
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

import config
import luck
from db import db
from utils import esc, safe_edit

router = Router()

PRESETS = (0, 10, 25, 50, 75, 100)


class LuckFSM(StatesGroup):
    user = State()
    pct = State()


def is_owner(uid: int) -> bool:
    return uid == config.OWNER_ID


def _pct_txt(p: int) -> str:
    return "обычная" if p == 0 else f"+{p}%"


async def _name(uid: int) -> str:
    u = await db.get_user(uid)
    if not u:
        return f"ID {uid}"
    tag = f"@{u['username']}" if u.get("username") else (u.get("full_name") or "—")
    return f"{esc(tag)} (<code>{uid}</code>)"


async def status_text() -> str:
    lines = ["🍀 <b>Удача в играх</b>", "",
             f"🌍 Для всех: <b>{_pct_txt(luck.get_global())}</b>"]
    pers = luck.personal_all()
    if pers:
        lines.append(f"\n👤 Лично ({len(pers)}):")
        for uid, p in sorted(pers.items(), key=lambda x: -x[1])[:15]:
            lines.append(f"• {await _name(uid)} — <b>+{p}%</b>")
        if len(pers) > 15:
            lines.append(f"…и ещё {len(pers) - 15}")
    else:
        lines.append("\n👤 Лично: ни у кого нет особой удачи")
    lines += ["", "<i>Итог для игрока — большее из «личной» и «для всех». "
                  "N% — шанс, что игра пройдёт счастливо; 0 — обычная, 100 — везёт всегда.</i>"]
    return "\n".join(lines)


def menu_kb() -> InlineKeyboardMarkup:
    g = luck.get_global()
    row = [Btn(text=("✅ " if p == g else "") + ("0 (обычная)" if p == 0 else f"{p}%"), callback_data=f"luck:g:{p}") for p in PRESETS]
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="🌍 Для ВСЕХ игроков:", callback_data="luck:noop")],
        row[:3], row[3:],
        [Btn(text="👤 Одному игроку", callback_data="luck:user")],
        [Btn(text="🧹 Всё в обычный режим", callback_data="luck:reset")],
        [Btn(text="◀️ Админ-панель", callback_data="admin:panel")],
    ])


def _pct_kb(uid: int) -> InlineKeyboardMarkup:
    cur = luck.get_personal(uid)
    row = [Btn(text=("✅ " if p == cur else "") + ("0 (обычная)" if p == 0 else f"{p}%"), callback_data=f"luck:u:{uid}:{p}") for p in PRESETS]
    return InlineKeyboardMarkup(inline_keyboard=[row[:3], row[3:], [Btn(text="◀️ Назад", callback_data="luck:menu")]])


# ───────────── команда ─────────────
@router.message(Command("luck", "удача"))
async def cmd_luck(m: Message, command: CommandObject, state: FSMContext):
    if not is_owner(m.from_user.id):
        return
    await state.clear()
    args = (command.args or "").split()
    if not args:
        return await m.answer(await status_text() + "\n\n<b>Команды:</b>\n<code>/luck all 30</code> — всем\n"
                              "<code>/luck @user 50</code> — одному\n<code>/luck @user 0</code> — обычная\n"
                              "<code>/luck list</code> • <code>/luck reset</code>", reply_markup=menu_kb())
    word = args[0].lower()
    if word == "list":
        return await m.answer(await status_text(), reply_markup=menu_kb())
    if word == "reset":
        await luck.reset_all()
        await db.log(m.from_user.id, "luck_reset", "")
        return await m.answer("🧹 Всё в обычном режиме.", reply_markup=menu_kb())
    if len(args) < 2 or not args[-1].lstrip("+").isdigit():
        return await m.answer("❌ Формат: <code>/luck all 30</code> или <code>/luck @user 50</code> (число 0–100)")
    pct = luck.clamp(int(args[-1].lstrip("+")))
    if word in ("all", "все", "всем"):
        pct = await luck.set_global(pct)
        await db.log(m.from_user.id, "luck_global", f"pct={pct}")
        return await m.answer(f"🌍 Удача для всех: <b>{_pct_txt(pct)}</b>", reply_markup=menu_kb())
    target = await db.find_user(" ".join(args[:-1]))
    if not target:
        return await m.answer("❌ Игрок не найден (он должен хоть раз написать боту). Попробуй @username, Telegram ID или #ID.")
    pct = await luck.set_personal(target["user_id"], pct)
    await db.log(m.from_user.id, "luck_user", f"user={target['user_id']} pct={pct}")
    await m.answer(f"👤 {await _name(target['user_id'])}: удача <b>{_pct_txt(pct)}</b>", reply_markup=menu_kb())


# ───────────── кнопки ─────────────
@router.callback_query(F.data == "luck:noop")
async def cb_noop(cq: CallbackQuery):
    await cq.answer()


@router.callback_query(F.data == "luck:menu")
async def cb_menu(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return await cq.answer()
    await state.clear()
    await safe_edit(cq.message, await status_text(), menu_kb())
    await cq.answer()


@router.callback_query(F.data.startswith("luck:g:"))
async def cb_global(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return await cq.answer()
    pct = await luck.set_global(int(cq.data.split(":")[2]))
    await db.log(cq.from_user.id, "luck_global", f"pct={pct}")
    await safe_edit(cq.message, await status_text(), menu_kb())
    await cq.answer(f"Для всех: {_pct_txt(pct)}")


@router.callback_query(F.data == "luck:reset")
async def cb_reset(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return await cq.answer()
    await luck.reset_all()
    await db.log(cq.from_user.id, "luck_reset", "")
    await safe_edit(cq.message, await status_text(), menu_kb())
    await cq.answer("Всё в обычном режиме")


@router.callback_query(F.data == "luck:user")
async def cb_user(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return await cq.answer()
    await state.set_state(LuckFSM.user)
    await safe_edit(cq.message, "👤 Пришли <b>@username</b>, Telegram ID, <b>#ID</b> в боте или игровой ник игрока.",
                    InlineKeyboardMarkup(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="luck:menu")]]))
    await cq.answer()


@router.message(LuckFSM.user)
async def msg_user(m: Message, state: FSMContext):
    if not is_owner(m.from_user.id):
        return
    target = await db.find_user((m.text or "").strip())
    if not target:
        return await m.answer("❌ Не найден (он должен хоть раз написать боту). Попробуй ещё раз или @username / ID.")
    await state.set_state(LuckFSM.pct)
    await state.update_data(target=target["user_id"])
    await m.answer(f"👤 {await _name(target['user_id'])}\nСейчас: <b>{_pct_txt(luck.get_personal(target['user_id']))}</b>\n\n"
                   "Выбери удачу кнопкой или пришли число 0–100:", reply_markup=_pct_kb(target["user_id"]))


@router.message(LuckFSM.pct)
async def msg_pct(m: Message, state: FSMContext):
    if not is_owner(m.from_user.id):
        return
    txt = (m.text or "").strip().lstrip("+").rstrip("%")
    if not txt.isdigit():
        return await m.answer("❌ Пришли число от 0 до 100")
    uid = (await state.get_data()).get("target")
    if not uid:
        await state.clear()
        return
    pct = await luck.set_personal(uid, int(txt))
    await db.log(m.from_user.id, "luck_user", f"user={uid} pct={pct}")
    await state.clear()
    await m.answer(f"👤 {await _name(uid)}: удача <b>{_pct_txt(pct)}</b>", reply_markup=menu_kb())


@router.callback_query(F.data.startswith("luck:u:"))
async def cb_user_pct(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return await cq.answer()
    _, _, uid, pct = cq.data.split(":")
    pct = await luck.set_personal(int(uid), int(pct))
    await db.log(cq.from_user.id, "luck_user", f"user={uid} pct={pct}")
    await state.clear()
    await safe_edit(cq.message, f"👤 {await _name(int(uid))}: удача <b>{_pct_txt(pct)}</b>", menu_kb())
    await cq.answer(_pct_txt(pct))
