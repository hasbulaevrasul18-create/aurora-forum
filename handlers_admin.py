import asyncio
import csv
import datetime
import io
import math
import time

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
import levels
from db import db
from keyboards import admin_panel_kb, amount_kb, back_kb
from payments import approve_payment, reject_payment
from utils import esc, fmt_num, mention, safe_edit

router = Router()


class AdminFSM(StatesGroup):
    give_username = State()
    give_amount = State()
    selfgive_amount = State()
    broadcast_text = State()
    channel_input = State()
    bl_user = State()
    staff_add = State()
    bc_content = State()
    coin_user = State()
    coin_amount = State()
    reward_user = State()
    reward_amount = State()
    reward_level = State()
    case_luck_user = State()
    case_luck_value = State()
    econ_user = State()


def is_owner(uid: int) -> bool:
    return uid == config.OWNER_ID


# ═══════════════════════ ОПЛАТЫ ═══════════════════════
@router.callback_query(F.data.startswith("pay:approve:"))
async def cb_approve(cq: CallbackQuery, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    ok, msg = await approve_payment(int(cq.data.split(":")[2]), bot)
    if not ok:
        return await cq.answer(msg, show_alert=True)
    warn = msg.partition("⚠️")[2].strip()   # например, «MySQL не настроен — код в игре НЕ создан»
    try:
        await cq.message.edit_caption(caption=(cq.message.caption or "") + "\n\n✅ <b>ОДОБРЕНО</b>" + (f"\n⚠️ {esc(warn)}" if warn else ""), reply_markup=None)
    except Exception:
        pass
    await cq.answer(f"⚠️ {warn}" if warn else "Ок", show_alert=bool(warn))


@router.callback_query(F.data.startswith("pay:reject:"))
async def cb_reject(cq: CallbackQuery, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    await reject_payment(int(cq.data.split(":")[2]), bot)
    try:
        await cq.message.edit_caption(caption=(cq.message.caption or "") + "\n\n❌ <b>ОТКЛОНЕНО</b>", reply_markup=None)
    except Exception:
        pass
    await cq.answer("Ок")


# ═══════════════════════ XP / НАКРУТКА КЕЙСОВ ═══════════════════════
@router.message(Command("givexp"), F.chat.type == "private")
async def cmd_givexp(message: Message, bot: Bot):
    if not is_owner(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        return await message.answer("Использование: <code>/givexp @user 1000</code> или <code>/givexp 123456 1000</code>")
    user = await db.find_user(parts[1])
    if not user:
        return await message.answer("❌ Пользователь не найден. Он должен написать боту /start.")
    try:
        amount = int(parts[2])
    except ValueError:
        return await message.answer("❌ XP должно быть целым числом.")
    if amount <= 0:
        return await message.answer("❌ XP должно быть больше 0.")
    before, after = await db.level_add_xp(user["user_id"], amount)
    old, new = levels.level_of(before), levels.level_of(after)
    if new != old:
        await db.level_set_level(user["user_id"], new)
    await db.log(message.from_user.id, "admin_givexp", f"user={user['user_id']} +{amount} {old}->{new}")
    try:
        await bot.send_message(user["user_id"], f"⭐ Администратор выдал тебе <b>+{fmt_num(amount)} XP</b>.\nУровень: <b>{new}</b>")
    except Exception:
        pass
    await message.answer(f"✅ {esc(user['full_name'])}: +{fmt_num(amount)} XP\nУровень: <b>{new}</b> (было {old})")


@router.message(Command("setlevel"), F.chat.type == "private")
async def cmd_setlevel(message: Message):
    if not is_owner(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        return await message.answer("Использование: <code>/setlevel @user 10</code>")
    user = await db.find_user(parts[1])
    if not user:
        return await message.answer("❌ Пользователь не найден.")
    try:
        level = max(1, min(config.LEVEL_MAX, int(parts[2])))
    except ValueError:
        return await message.answer("❌ Уровень должен быть числом.")
    xp = levels.xp_for_level(level)
    row = await db.level_get(user["user_id"])
    delta = xp - row["xp"]
    if delta >= 0:
        await db.level_add_xp(user["user_id"], delta)
    else:
        await db.conn.execute("UPDATE levels SET xp=?, level=? WHERE user_id=?", (xp, level, user["user_id"]))
        await db.conn.commit()
    await db.level_set_level(user["user_id"], level)
    await db.log(message.from_user.id, "admin_setlevel", f"user={user['user_id']} level={level} xp={xp}")
    await message.answer(f"✅ {esc(user['full_name'])}: установлен <b>{level}</b> уровень ({fmt_num(xp)} XP).")


@router.message(Command("casechance"), F.chat.type == "private")
async def cmd_casechance(message: Message):
    if not is_owner(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) == 2:
        target, raw = "all", parts[1]
    elif len(parts) >= 3:
        target, raw = parts[1], parts[2]
    else:
        return await message.answer("Использование: <code>/casechance 50</code> — всем; <code>/casechance @user 50</code> — человеку. Диапазон 0–100.")
    try:
        value = int(raw)
    except ValueError:
        return await message.answer("❌ Значение должно быть 0–100.")
    if not 0 <= value <= 100:
        return await message.answer("❌ Значение должно быть от 0 до 100.")
    if target.lower() in ("all", "всем", "global"):
        await db.kv_set("case_luck:all", value)
        await db.log(message.from_user.id, "case_luck_all", f"{value}%")
        return await message.answer(f"🎰 Накрутка кейсов для всех: <b>{value}%</b>.\n0% = обычные шансы.")
    user = await db.find_user(target)
    if not user:
        return await message.answer("❌ Пользователь не найден.")
    await db.kv_set(f"case_luck:{user['user_id']}", value)
    await db.log(message.from_user.id, "case_luck_user", f"user={user['user_id']} {value}%")
    await message.answer(f"🎰 Для {esc(user['full_name'])}: накрутка кейсов <b>{value}%</b>.")


# ═══════════════════════ 🎁 ВЫДАЧА / НАСТРОЙКИ (ВСЁ ЧЕРЕЗ КНОПКИ) ═══════════════════════
def _admin_rewards_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⭐ Выдать XP", callback_data="admin:reward:xp"),
         InlineKeyboardButton(text="🎚 Установить уровень", callback_data="admin:reward:level")],
        [InlineKeyboardButton(text="🎰 Шанс кейсов", callback_data="admin:reward:luck")],
        [InlineKeyboardButton(text="🏢 Выдать бизнес", callback_data="admin:reward:business"),
         InlineKeyboardButton(text="🏠 Выдать дом", callback_data="admin:reward:house")],
        [InlineKeyboardButton(text="🚗 Выдать машину", callback_data="admin:reward:car")],
        [InlineKeyboardButton(text="◀️ В админ-панель", callback_data="admin:panel")],
    ])


@router.callback_query(F.data == "admin:rewards")
async def cb_rewards(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.clear()
    await safe_edit(cq.message, "🎁 <b>Выдача и игровые настройки</b>\n\nВыбери действие:", _admin_rewards_kb())
    await cq.answer()


async def _reward_find_prompt(cq: CallbackQuery, state: FSMContext, action: str, title: str):
    await state.set_state(AdminFSM.reward_user)
    await state.update_data(reward_action=action)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🙋 Себе", callback_data=f"admin:reward:self:{action}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:rewards")],
    ])
    await safe_edit(cq.message, f"{title}\n\nПришли <b>@username</b>, Telegram ID или <b>#ID в боте</b>.", kb)


@router.callback_query(F.data.startswith("admin:reward:") & ~F.data.startswith("admin:reward:self:"))
async def cb_reward_select(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    action = cq.data.split(":")[2]
    if action not in ("xp", "level", "luck", "business", "house", "car"):
        return
    titles = {
        "xp": "⭐ <b>Выдать XP</b>",
        "level": "🎚 <b>Установить уровень</b>",
        "luck": "🎰 <b>Настроить шанс кейсов</b>",
        "business": "🏢 <b>Выдать бизнес</b>",
        "house": "🏠 <b>Выдать дом</b>",
        "car": "🚗 <b>Выдать машину</b>",
    }
    await _reward_find_prompt(cq, state, action, titles[action])
    await cq.answer()


@router.callback_query(F.data.startswith("admin:reward:self:"))
async def cb_reward_self(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    action = cq.data.split(":")[3]
    await state.clear()
    await _reward_target_selected(cq, state, cq.from_user.id, action)


async def _reward_target_selected(cq: CallbackQuery, state: FSMContext, uid: int, action: str):
    if action == "xp":
        await state.set_state(AdminFSM.reward_amount)
        await state.update_data(reward_user_id=uid)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="+100", callback_data="admin:reward:xpval:100"),
             InlineKeyboardButton(text="+500", callback_data="admin:reward:xpval:500"),
             InlineKeyboardButton(text="+1000", callback_data="admin:reward:xpval:1000")],
            [InlineKeyboardButton(text="+5000", callback_data="admin:reward:xpval:5000"),
             InlineKeyboardButton(text="+10000", callback_data="admin:reward:xpval:10000")],
            [InlineKeyboardButton(text="✍️ Своя сумма", callback_data="admin:reward:xpval:custom")],
            [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:rewards")],
        ])
        await safe_edit(cq.message, "⭐ <b>Сколько XP выдать?</b>", kb)
    elif action == "level":
        await state.set_state(AdminFSM.reward_level)
        await state.update_data(reward_user_id=uid)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=str(x), callback_data=f"admin:reward:levelval:{x}") for x in range(1, 6)],
            [InlineKeyboardButton(text=str(x), callback_data=f"admin:reward:levelval:{x}") for x in range(6, 11)],
            [InlineKeyboardButton(text="✍️ Свой уровень", callback_data="admin:reward:levelval:custom")],
            [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:rewards")],
        ])
        await safe_edit(cq.message, "🎚 <b>Выбери уровень</b>", kb)
    elif action == "luck":
        await state.set_state(AdminFSM.case_luck_user)
        await state.update_data(reward_user_id=uid)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="0% — обычные", callback_data="admin:reward:luckval:0"),
             InlineKeyboardButton(text="25%", callback_data="admin:reward:luckval:25"),
             InlineKeyboardButton(text="50%", callback_data="admin:reward:luckval:50")],
            [InlineKeyboardButton(text="75%", callback_data="admin:reward:luckval:75"),
             InlineKeyboardButton(text="100%", callback_data="admin:reward:luckval:100")],
            [InlineKeyboardButton(text="✍️ Своё 0–100%", callback_data="admin:reward:luckval:custom")],
            [InlineKeyboardButton(text="🌍 Для всех", callback_data="admin:reward:luckall")],
            [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:rewards")],
        ])
        await safe_edit(cq.message, "🎰 <b>Шанс кейсов для пользователя</b>", kb)
    else:
        await _reward_econ_menu(cq, state, uid, action)


@router.message(AdminFSM.reward_user, F.chat.type == "private")
async def reward_user_msg(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    action = (await state.get_data()).get("reward_action")
    user = await db.find_user((message.text or "").strip())
    if not user:
        return await message.answer("❌ Пользователь не найден. Он должен хотя бы раз запустить/написать боту.")
    await state.clear()
    class Dummy:
        from_user = message.from_user
        message = message
    # переиспользуем тот же экран без callback-зависимости
    await _reward_target_selected(Dummy, state, user["user_id"], action)


@router.callback_query(F.data.startswith("admin:reward:xpval:"))
async def cb_reward_xp(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id): return
    val=cq.data.split(":")[3]
    if val=="custom":
        await state.set_state(AdminFSM.reward_amount)
        await cq.answer()
        return await safe_edit(cq.message, "✍️ Введи количество XP целым числом:", InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад",callback_data="admin:rewards")]]))
    uid=(await state.get_data()).get("reward_user_id")
    before, after = await db.level_add_xp(uid, int(val))
    old, new = levels.level_of(before), levels.level_of(after)
    if new != old: await db.level_set_level(uid,new)
    await db.log(cq.from_user.id,"admin_givexp",f"user={uid} +{val} {old}->{new}")
    await state.clear()
    await safe_edit(cq.message,f"✅ Выдано <b>+{fmt_num(int(val))} XP</b>\nУровень: <b>{new}</b>",_admin_rewards_kb())
    await cq.answer("Готово")


@router.message(AdminFSM.reward_amount, F.chat.type == "private")
async def reward_amount_msg(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id): return
    d=await state.get_data(); uid=d.get("reward_user_id")
    try: val=int((message.text or "").strip())
    except: return await message.answer("❌ Введи целое число.")
    if val<=0: return await message.answer("❌ XP должно быть больше 0.")
    before, after=await db.level_add_xp(uid,val); old,new=levels.level_of(before),levels.level_of(after)
    if new!=old: await db.level_set_level(uid,new)
    await db.log(message.from_user.id,"admin_givexp",f"user={uid} +{val} {old}->{new}")
    await state.clear()
    await message.answer(f"✅ Выдано <b>+{fmt_num(val)} XP</b>\nУровень: <b>{new}</b>",reply_markup=_admin_rewards_kb())


@router.callback_query(F.data.startswith("admin:reward:levelval:"))
async def cb_reward_level(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id): return
    val=cq.data.split(":")[3]
    if val=="custom":
        await state.set_state(AdminFSM.reward_level)
        return await safe_edit(cq.message,"✍️ Введи уровень числом:",InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад",callback_data="admin:rewards")]]))
    uid=(await state.get_data()).get("reward_user_id"); level=max(1,min(config.LEVEL_MAX,int(val))); xp=levels.xp_for_level(level)
    row=await db.level_get(uid)
    if xp>=row["xp"]: await db.level_add_xp(uid,xp-row["xp"])
    else:
        await db.conn.execute("UPDATE levels SET xp=?, level=? WHERE user_id=?",(xp,level,uid)); await db.conn.commit()
    await db.level_set_level(uid,level); await db.log(cq.from_user.id,"admin_setlevel",f"user={uid} level={level} xp={xp}")
    await state.clear(); await safe_edit(cq.message,f"✅ Установлен <b>{level}</b> уровень ({fmt_num(xp)} XP).",_admin_rewards_kb()); await cq.answer("Готово")


@router.message(AdminFSM.reward_level, F.chat.type == "private")
async def reward_level_msg(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id): return
    try: level=max(1,min(config.LEVEL_MAX,int((message.text or "").strip())))
    except: return await message.answer("❌ Уровень должен быть числом.")
    d=await state.get_data(); uid=d.get("reward_user_id"); xp=levels.xp_for_level(level); row=await db.level_get(uid)
    if xp>=row["xp"]: await db.level_add_xp(uid,xp-row["xp"])
    else:
        await db.conn.execute("UPDATE levels SET xp=?, level=? WHERE user_id=?",(xp,level,uid)); await db.conn.commit()
    await db.level_set_level(uid,level); await state.clear()
    await message.answer(f"✅ Установлен <b>{level}</b> уровень ({fmt_num(xp)} XP).",reply_markup=_admin_rewards_kb())


@router.callback_query(F.data == "admin:reward:luckall")
async def cb_luck_all(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id): return
    await state.clear()
    kb=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="0%",callback_data="admin:reward:luckglobal:0"),
         InlineKeyboardButton(text="25%",callback_data="admin:reward:luckglobal:25"),
         InlineKeyboardButton(text="50%",callback_data="admin:reward:luckglobal:50")],
        [InlineKeyboardButton(text="75%",callback_data="admin:reward:luckglobal:75"),
         InlineKeyboardButton(text="100%",callback_data="admin:reward:luckglobal:100")],
        [InlineKeyboardButton(text="✍️ Своё 0–100%",callback_data="admin:reward:luckglobal:custom")],
        [InlineKeyboardButton(text="◀️ Назад",callback_data="admin:rewards")],
    ])
    await safe_edit(cq.message,"🌍 <b>Шанс кейсов для всех</b>",kb); await cq.answer()


@router.callback_query(F.data.startswith("admin:reward:luckval:"))
async def cb_luck_user(cq: CallbackQuery,state:FSMContext):
    if not is_owner(cq.from_user.id): return
    val=cq.data.split(":")[3]; d=await state.get_data(); uid=d.get("reward_user_id")
    if val=="custom":
        await state.set_state(AdminFSM.case_luck_value); return await safe_edit(cq.message,"✍️ Введи значение от <b>0 до 100</b>:",InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад",callback_data="admin:rewards")]]))
    await db.kv_set(f"case_luck:{uid}",int(val)); await db.log(cq.from_user.id,"case_luck_user",f"user={uid} {val}%"); await state.clear()
    await safe_edit(cq.message,f"🎰 Для пользователя установлено: <b>{val}%</b>.",_admin_rewards_kb()); await cq.answer("Готово")


@router.callback_query(F.data.startswith("admin:reward:luckglobal:"))
async def cb_luck_global(cq: CallbackQuery,state:FSMContext):
    if not is_owner(cq.from_user.id): return
    val=cq.data.split(":")[3]
    if val=="custom":
        await state.set_state(AdminFSM.case_luck_value); await state.update_data(reward_user_id=0)
        return await safe_edit(cq.message,"✍️ Введи значение от <b>0 до 100</b>:",InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад",callback_data="admin:rewards")]]))
    await db.kv_set("case_luck:all",int(val)); await state.clear(); await db.log(cq.from_user.id,"case_luck_all",f"{val}%")
    await safe_edit(cq.message,f"🌍 Для всех установлено: <b>{val}%</b>.",_admin_rewards_kb()); await cq.answer("Готово")


@router.message(AdminFSM.case_luck_value, F.chat.type == "private")
async def luck_value_msg(message: Message,state:FSMContext):
    if not is_owner(message.from_user.id): return
    try: val=int((message.text or "").strip())
    except: return await message.answer("❌ Значение должно быть числом 0–100.")
    if not 0<=val<=100: return await message.answer("❌ Только 0–100.")
    d=await state.get_data(); uid=d.get("reward_user_id",0)
    key="case_luck:all" if not uid else f"case_luck:{uid}"
    await db.kv_set(key,val); await db.log(message.from_user.id,"case_luck_all" if not uid else "case_luck_user",f"{val}%")
    await state.clear(); await message.answer(f"✅ Установлено: <b>{val}%</b>.",reply_markup=_admin_rewards_kb())


async def _reward_econ_menu(cq: CallbackQuery, state: FSMContext, uid: int, action: str):
    try:
        from handlers_economy import BUSINESSES, HOUSES, CARS
        items = BUSINESSES if action=="business" else HOUSES if action=="house" else CARS
        prefix = "business" if action=="business" else "house" if action=="house" else "car"
        title = "🏢 Выдать бизнес" if action=="business" else "🏠 Выдать дом" if action=="house" else "🚗 Выдать машину"
        rows=[[InlineKeyboardButton(text=v["name"],callback_data=f"admin:reward:econ:{prefix}:{k}") for k,v in items.items()]]
        rows=[ [b] for b in rows[0] ] if rows else []
        rows.append([InlineKeyboardButton(text="◀️ Назад",callback_data="admin:rewards")])
        await state.update_data(reward_user_id=uid)
        await safe_edit(cq.message,title,InlineKeyboardMarkup(inline_keyboard=rows))
    except Exception as e:
        await cq.answer("Модуль экономики недоступен",show_alert=True)


@router.callback_query(F.data.startswith("admin:reward:econ:"))
async def cb_reward_econ(cq: CallbackQuery,state:FSMContext):
    if not is_owner(cq.from_user.id): return
    parts=cq.data.split(":"); typ,key=parts[3],parts[4]; d=await state.get_data(); uid=d.get("reward_user_id")
    now=int(time.time())
    if typ=="business":
        await db.conn.execute("INSERT OR IGNORE INTO businesses(user_id,business_key,level,bought_at,last_claim) VALUES(?,?,?,?,?)",(uid,key,1,now,now))
    elif typ=="house":
        await db.conn.execute("INSERT OR IGNORE INTO owned_houses(user_id,house_key,bought_at) VALUES(?,?,?)",(uid,key,now))
    elif typ=="car":
        await db.conn.execute("INSERT OR IGNORE INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)",(uid,key,now))
    await db.conn.commit(); await db.log(cq.from_user.id,"admin_reward",f"{typ}={key} user={uid}")
    await state.clear(); await safe_edit(cq.message,"✅ <b>Выдано</b>.",_admin_rewards_kb()); await cq.answer("Готово")

# ═══════════════════════ ПАНЕЛЬ ═══════════════════════
@router.message(Command("admin"), F.chat.type == "private")
async def cmd_admin(message: Message):
    if is_owner(message.from_user.id):
        n = (await db.ticket_counts()).get("open", 0)
        await message.answer("🛠 <b>Админ-панель</b>", reply_markup=admin_panel_kb(n, (await db.app_counts()).get("pending", 0), (await db.complaint_counts()).get("pending", 0)))


@router.callback_query(F.data == "admin:panel")
async def cb_admin_panel(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.clear()
    n = (await db.ticket_counts()).get("open", 0)
    await safe_edit(cq.message, "🛠 <b>Админ-панель</b>", admin_panel_kb(n, (await db.app_counts()).get("pending", 0), (await db.complaint_counts()).get("pending", 0)))
    await cq.answer()


# ═══════════════════════ MYSQL / БОНУС-КОДЫ ═══════════════════════
async def _mysql_report() -> str:
    from mysql_db import check_setup   # ленивый импорт: aiomysql нужен только когда проверяем MySQL
    lines = ["🔌 <b>MySQL и бонус-коды</b>\n"]
    lines += [f"{'✅' if ok else '❌'} {esc(t)}" for ok, t in await check_setup()]
    st = await db.promo_stats()
    lines.append(f"\n🎫 Выдано кодов: <b>{st['total']}</b> • введено в игре: <b>{st['used']}</b> • ждут ввода: <b>{st['waiting']}</b>")
    if st["not_in_mysql"]:
        lines.append(f"⚠️ Выдано без записи в MySQL (он не был настроен): <b>{st['not_in_mysql']}</b>")
    lines.append(f"\n💎 Курс: 1₽ = <b>{config.DONATE_PER_RUB}</b> доната. Бот проверяет, ввели ли код в игре, каждые {config.PROMO_WATCH_INTERVAL} сек: "
                 f"введённый код удаляется из <code>{config.PROMO_TABLE}</code>, покупателю приходит ник игрока.")
    lines.append("Данные подключения — в папке <code>mysql_data/settings.env</code>.")
    return "\n".join(lines)


_MYSQL_KB = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="🔄 Проверить ещё раз", callback_data="admin:mysql")],
    [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")],
])


@router.message(Command("mysql"), F.chat.type == "private")
async def cmd_mysql(message: Message):
    if not is_owner(message.from_user.id):
        return
    wait = await message.answer("🔌 Проверяю MySQL…")
    await wait.edit_text(await _mysql_report(), reply_markup=_MYSQL_KB)


@router.callback_query(F.data == "admin:mysql")
async def cb_mysql(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    await cq.answer("Проверяю…")
    await safe_edit(cq.message, await _mysql_report(), _MYSQL_KB)


@router.callback_query(F.data == "admin:stats")
async def cb_admin_stats(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    stats = await db.payment_stats()
    users = await db.count_users()
    z = {"count": 0, "sum": 0}
    a, r, p = stats.get("approved", z), stats.get("rejected", z), stats.get("pending", z)
    await safe_edit(cq.message, f"📊 <b>Статистика</b>\n\n👥 Пользователей: {users}\n✅ {a['count']} ({a['sum']}₽)\n❌ {r['count']}\n⏳ {p['count']}", back_kb("admin:panel"))
    await cq.answer()


@router.callback_query(F.data == "admin:byday")
async def cb_byday(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    lines = ["📅 <b>Доход по периодам</b> (одобренные)\n"]
    for title, days in (("Сегодня", 1), ("7 дней", 7), ("30 дней", 30), ("Всё время", 36500)):
        st = (await db.stats_by_period(days)).get("approved", {"count": 0, "sum": 0})
        lines.append(f"• {title}: <b>{st['sum']}₽</b> ({st['count']} шт.)")
    await safe_edit(cq.message, "\n".join(lines), back_kb("admin:panel"))
    await cq.answer()


async def _list(cq: CallbackQuery, status: str, title: str, fmt):
    if not is_owner(cq.from_user.id):
        return
    items = await db.payments_list(status, 20)
    if not items:
        return await cq.answer("Пусто", show_alert=True)
    await safe_edit(cq.message, title + "\n" + "\n".join(fmt(p) for p in items), back_kb("admin:panel"))
    await cq.answer()


@router.callback_query(F.data == "admin:pending")
async def cb_pending(cq: CallbackQuery):
    await _list(cq, "pending", "⏳ <b>Ожидают:</b>", lambda p: f"#{p['id']} — {'➕ пополнение ' if p.get('kind') == 'topup' else ''}{p['price_rub']}₽ от <code>{p['user_id']}</code>")


@router.callback_query(F.data == "admin:approved")
async def cb_approved(cq: CallbackQuery):
    await _list(cq, "approved", "✅ <b>Одобренные:</b>", lambda p: f"#{p['id']} — {p['price_rub']}₽ / <code>{esc(p['bonus_code'])}</code>")


@router.callback_query(F.data == "admin:rejected")
async def cb_rejected(cq: CallbackQuery):
    await _list(cq, "rejected", "❌ <b>Отклонённые:</b>", lambda p: f"#{p['id']} — {p['price_rub']}₽")


# ═══════════════════════ ВЫДАЧА БАЛАНСА ═══════════════════════
@router.callback_query(F.data == "admin:give")
async def cb_give(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.set_state(AdminFSM.give_username)
    await safe_edit(cq.message, "💰 Пришли <b>username</b> или <b>ID</b> пользователя:", back_kb("admin:panel"))
    await cq.answer()


@router.message(AdminFSM.give_username)
async def give_username(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    val = (message.text or "").strip().lstrip("@")
    user = await db.get_user(int(val)) if val.isdigit() else await db.get_user_by_username(val)
    if not user:
        return await message.answer("❌ Не найден (он должен хоть раз написать боту).")
    await state.update_data(target=user["user_id"])
    await state.set_state(AdminFSM.give_amount)
    await message.answer(f"👤 <b>{esc(user['full_name'])}</b>\nБаланс: <b>{user['balance']}₽</b>\nВыбери сумму:", reply_markup=amount_kb("give_amt"))


@router.callback_query(F.data.startswith("give_amt:"))
async def give_amount_btn(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    val = cq.data.split(":")[1]
    target = (await state.get_data()).get("target")
    if not target:
        return await cq.answer("Сначала выбери юзера", show_alert=True)
    if val == "custom":
        await safe_edit(cq.message, "✍️ Введи сумму числом:")
        return await cq.answer()
    amount = int(val)
    await db.add_balance(target, amount)
    user = await db.get_user(target)
    await state.clear()
    await safe_edit(cq.message, f"✅ {amount}₽\nБаланс: <b>{user['balance']}₽</b>", back_kb("admin:panel"))
    await db.log(cq.from_user.id, "balance_give", f"user={target} amount={amount:+d}")
    try:
        await bot.send_message(target, f"💰 Баланс изменён на {amount:+d}₽")
    except Exception:
        pass
    await cq.answer("Готово")


@router.message(AdminFSM.give_amount)
async def give_amount_msg(message: Message, state: FSMContext, bot: Bot):
    if not is_owner(message.from_user.id):
        return
    try:
        amount = int((message.text or "").strip())
    except ValueError:
        return await message.answer("❌ Нужно число")
    target = (await state.get_data()).get("target")
    await state.clear()
    if not target:
        return await message.answer("❌ Сначала выбери юзера")
    await db.add_balance(target, amount)
    user = await db.get_user(target)
    await message.answer(f"✅ Баланс <code>{target}</code>: <b>{user['balance']}₽</b>")
    await db.log(message.from_user.id, "balance_give", f"user={target} amount={amount:+d}")
    try:
        await bot.send_message(target, f"💰 Баланс изменён на {amount:+d}₽")
    except Exception:
        pass


@router.callback_query(F.data == "admin:selfgive")
async def cb_selfgive(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    user = await db.get_or_create_user(cq.from_user.id, cq.from_user.username, cq.from_user.full_name)
    await safe_edit(cq.message, f"💰 <b>Твой баланс:</b> {user['balance']}₽", amount_kb("self_amt"))
    await cq.answer()


@router.callback_query(F.data.startswith("self_amt:"))
async def self_amount_btn(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    val = cq.data.split(":")[1]
    if val == "custom":
        await state.set_state(AdminFSM.selfgive_amount)
        await safe_edit(cq.message, "✍️ Сумма числом:")
        return await cq.answer()
    amount = int(val)
    await db.add_balance(config.OWNER_ID, amount)
    user = await db.get_user(config.OWNER_ID)
    await db.log(config.OWNER_ID, "selfgive", f"amount={amount:+d}")
    await safe_edit(cq.message, f"✅ {amount}₽\nБаланс: <b>{user['balance']}₽</b>", back_kb("admin:panel"))
    await cq.answer("Ок")


@router.message(AdminFSM.selfgive_amount)
async def self_amount_msg(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    try:
        amount = int((message.text or "").strip())
    except ValueError:
        return await message.answer("❌ Нужно число")
    await state.clear()
    await db.add_balance(config.OWNER_ID, amount)
    user = await db.get_user(config.OWNER_ID)
    await db.log(config.OWNER_ID, "selfgive", f"amount={amount:+d}")
    await message.answer(f"✅ Баланс: <b>{user['balance']}₽</b>")


# ═══════════════════════ 🪙 МОНЕТЫ ДЛЯ ИГР ═══════════════════════
COIN_STEPS = (100, 500, 1000, 5000, 10000, 100000)
COIN_LIMIT = 10 ** 12


def _coin_amount_kb() -> InlineKeyboardMarkup:
    b = lambda a: InlineKeyboardButton(text=f"+{fmt_num(a)}", callback_data=f"coin_amt:{a}")
    return InlineKeyboardMarkup(inline_keyboard=[
        [b(a) for a in COIN_STEPS[:3]],
        [b(a) for a in COIN_STEPS[3:]],
        [InlineKeyboardButton(text="✍️ Своя сумма (минус — забрать)", callback_data="coin_amt:custom")],
        [InlineKeyboardButton(text="◀️ Отмена", callback_data="admin:panel")],
    ])


def _coin_done_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🪙 Выдать ещё", callback_data="admin:coins")],
        [InlineKeyboardButton(text="◀️ В админ-панель", callback_data="admin:panel")],
    ])


async def _coin_target_text(user: dict) -> str:
    prof = await db.get_profile(user["user_id"])
    tag = f" @{user['username']}" if user.get("username") else ""
    return (f"🪙 Выдача монет: <b>{esc(user['full_name'])}</b>{esc(tag)}\n"
            f"ID: <code>{user['user_id']}</code>\nСейчас монет: <b>{fmt_num(prof['coins'])}</b>\n\nСколько выдать?")


@router.callback_query(F.data == "admin:coins")
async def cb_coins(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.clear()
    await state.set_state(AdminFSM.coin_user)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🙋 Себе", callback_data="admin:coins:me")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")],
    ])
    await safe_edit(cq.message, "🪙 <b>Выдача монет для игр</b>\n\nПришли <b>@username</b> или <b>ID</b> пользователя "
                                "(он должен хоть раз написать боту).\nМонеты идут в игровой баланс 🪙, не в донат-баланс ₽.", kb)
    await cq.answer()


@router.callback_query(F.data == "admin:coins:me")
async def cb_coins_me(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    user = await db.get_or_create_user(cq.from_user.id, cq.from_user.username, cq.from_user.full_name)
    await state.set_state(AdminFSM.coin_amount)
    await state.update_data(target=user["user_id"])
    await safe_edit(cq.message, await _coin_target_text(user), _coin_amount_kb())
    await cq.answer()


@router.message(AdminFSM.coin_user)
async def coin_user_msg(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    val = (message.text or "").strip().lstrip("@")
    if not val:
        return await message.answer("❌ Пришли @username или ID")
    user = await db.get_user(int(val)) if val.isdigit() else await db.get_user_by_username(val)
    if not user:
        return await message.answer("❌ Не найден (он должен хоть раз написать боту). Попробуй числовой ID.")
    await state.set_state(AdminFSM.coin_amount)
    await state.update_data(target=user["user_id"])
    await message.answer(await _coin_target_text(user), reply_markup=_coin_amount_kb())


async def _apply_coins(bot: Bot, admin_id: int, target: int, amount: int):
    """Начисляет (amount>0) или забирает (amount<0, не глубже нуля). Возвращает (применено, баланс)."""
    await db.get_profile(target)
    applied = 0
    if amount > 0:
        await db.add_coins(target, amount)
        applied = amount
    elif amount < 0:
        have = (await db.get_profile(target))["coins"]
        take = min(have, -amount)
        if take > 0 and await db.take_coins(target, take):
            applied = -take
    balance = (await db.get_profile(target))["coins"]
    await db.log(admin_id, "coins_give", f"user={target} amount={applied:+d}")
    if applied:
        try:
            await bot.send_message(target, f"🪙 Админ {'начислил тебе' if applied > 0 else 'списал у тебя'} "
                                           f"<b>{fmt_num(abs(applied))}</b> монет. Баланс: <b>{fmt_num(balance)}</b> 🪙")
        except Exception:
            pass
    return applied, balance


@router.callback_query(F.data.startswith("coin_amt:"))
async def coin_amount_btn(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    target = (await state.get_data()).get("target")
    if not target:
        return await cq.answer("Сначала выбери пользователя", show_alert=True)
    val = cq.data.split(":")[1]
    if val == "custom":
        await state.set_state(AdminFSM.coin_amount)
        await safe_edit(cq.message, "✍️ Введи сумму числом. Например <code>2500</code> — выдать, <code>-300</code> — забрать:")
        return await cq.answer()
    await state.clear()
    applied, balance = await _apply_coins(bot, cq.from_user.id, target, int(val))
    await safe_edit(cq.message, f"✅ Выдано <b>{fmt_num(applied)}</b> 🪙 пользователю <code>{target}</code>\n"
                                f"Баланс: <b>{fmt_num(balance)}</b> 🪙", _coin_done_kb())
    await cq.answer("Готово")


@router.message(AdminFSM.coin_amount)
async def coin_amount_msg(message: Message, state: FSMContext, bot: Bot):
    if not is_owner(message.from_user.id):
        return
    raw = (message.text or "").strip().replace(" ", "").replace("_", "")
    try:
        amount = int(raw)
    except ValueError:
        return await message.answer("❌ Нужно целое число, например <code>1000</code> или <code>-300</code>")
    if amount == 0 or abs(amount) > COIN_LIMIT:
        return await message.answer(f"❌ Сумма должна быть не нулевой и не больше {fmt_num(COIN_LIMIT)}")
    target = (await state.get_data()).get("target")
    await state.clear()
    if not target:
        return await message.answer("❌ Сначала выбери пользователя")
    applied, balance = await _apply_coins(bot, message.from_user.id, target, amount)
    verb = "Выдано" if applied > 0 else "Списано" if applied < 0 else "Ничего не изменилось (у него 0 монет)"
    await message.answer(f"✅ {verb}: <b>{fmt_num(abs(applied))}</b> 🪙 • <code>{target}</code>\n"
                         f"Баланс: <b>{fmt_num(balance)}</b> 🪙", reply_markup=_coin_done_kb())


@router.callback_query(F.data == "admin:noop")
async def cb_admin_noop(cq: CallbackQuery):
    await cq.answer()


# 👥 Пользователи (список, поиск, карточка, CSV) живут в handlers_people.py


# ═══════════════════════ ЧС ═══════════════════════
@router.callback_query(F.data == "admin:bl")
async def cb_bl(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    items = await db.bl_list()
    rows = [[InlineKeyboardButton(text=f"🗑 {u['user_id']}", callback_data=f"admin:bl:rm:{u['user_id']}")] for u in items]
    rows.append([InlineKeyboardButton(text="➕ Добавить", callback_data="admin:bl:add")])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")])
    await safe_edit(cq.message, f"🚫 <b>ЧС:</b> {len(items)}", InlineKeyboardMarkup(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data == "admin:bl:add")
async def cb_bl_add(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.set_state(AdminFSM.bl_user)
    await safe_edit(cq.message, "Пришли ID или @username:", back_kb("admin:bl"))
    await cq.answer()


@router.message(AdminFSM.bl_user)
async def bl_add_msg(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    parts = (message.text or "").split()
    if not parts:
        return await message.answer("❌ Пришли ID или @username")
    val = parts[0].lstrip("@")
    if val.isdigit():
        uid = int(val)
    else:
        u = await db.get_user_by_username(val)
        uid = u["user_id"] if u else None
    if not uid:
        return await message.answer("❌ Не найден. Пришли числовой ID.")
    if uid == config.OWNER_ID:
        return await message.answer("😅 Себя в ЧС нельзя")
    await db.bl_add(uid)
    await db.log(config.OWNER_ID, "bl_add", f"user={uid}")
    await state.clear()
    await message.answer(f"✅ <code>{uid}</code> в ЧС")


@router.callback_query(F.data.startswith("admin:bl:rm:"))
async def cb_bl_rm(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    await db.bl_remove(int(cq.data.split(":")[3]))
    await cq.answer("Удалён")
    await cb_bl(cq)


# ═══════════════════════ ЛОГИ ═══════════════════════
def _fmt_log(l):
    t = datetime.datetime.fromtimestamp(l["ts"]).strftime("%d.%m %H:%M")
    return f"<code>{t}</code> {esc(l['action'])} {esc(l['details'])}"


@router.callback_query(F.data == "admin:logs")
async def cb_logs(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    items = await db.get_logs(30)
    if not items:
        return await cq.answer("Пусто", show_alert=True)
    await safe_edit(cq.message, "\n".join(["📜 <b>Логи:</b>"] + [_fmt_log(l) for l in items]), back_kb("admin:panel"))
    await cq.answer()


@router.callback_query(F.data == "admin:mylogs")
async def cb_mylogs(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    items = await db.get_logs_by_actor(config.OWNER_ID, 15)
    if not items:
        return await cq.answer("Пусто", show_alert=True)
    await safe_edit(cq.message, "\n".join(["👤 <b>Мои действия:</b>"] + [_fmt_log(l) for l in items]), back_kb("admin:panel"))
    await cq.answer()


@router.callback_query(F.data == "admin:csv")
async def cb_csv(cq: CallbackQuery, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    rows = await db.all_payments_export()
    if not rows:
        return await cq.answer("Нет платежей", show_alert=True)
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, delimiter=";")
    w.writerow(["ID", "UserID", "Донат", "Оплата(₽)", "Метод", "Статус", "Бонус-код", "Создан", "Решён"])
    f = lambda ts: datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""
    for p in rows:
        w.writerow([p["id"], p["user_id"], p["package_bonus"], p["price_rub"], p["method"], p["status"], p["bonus_code"] or "", f(p["created_at"]), f(p["decided_at"])])
    file = BufferedInputFile(buf.getvalue().encode("utf-8"), filename=f"payments_{int(time.time())}.csv")
    await bot.send_document(cq.from_user.id, file, caption="📥 Экспорт")
    await cq.answer("Отправлено в лс")


# ═══════════════════════ КАНАЛЫ ═══════════════════════
@router.callback_query(F.data == "admin:channels")
async def cb_channels(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    chans = await db.get_channels()
    rows = [[InlineKeyboardButton(text=f"🗑 {ch['title']}", callback_data=f"admin:ch:rm:{ch['chat_id']}")] for ch in chans]
    rows.append([InlineKeyboardButton(text="➕ Добавить", callback_data="admin:ch:add")])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")])
    text = "📺 <b>Каналы обязательной подписки:</b>\n" + ("\n".join(f"• {esc(c['title'])}" for c in chans) or "пока нет")
    await safe_edit(cq.message, text, InlineKeyboardMarkup(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data == "admin:ch:add")
async def cb_ch_add(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.set_state(AdminFSM.channel_input)
    await safe_edit(cq.message, "📺 Пришли @username или ID канала (бот должен быть там админом):", back_kb("admin:channels"))
    await cq.answer()


@router.message(AdminFSM.channel_input)
async def add_channel_msg(message: Message, state: FSMContext, bot: Bot):
    if not is_owner(message.from_user.id):
        return
    try:
        raw = (message.text or "").strip()
        chat = await bot.get_chat(int(raw) if raw.lstrip("-").isdigit() else raw)
        invite = f"https://t.me/{chat.username}" if chat.username else (chat.invite_link or await bot.export_chat_invite_link(chat.id))
        await db.add_channel(chat.id, chat.title or str(chat.id), invite or "")
        await state.clear()
        await message.answer(f"✅ <b>{esc(chat.title)}</b> добавлен")
    except Exception as e:
        await message.answer(f"❌ {esc(e)}")


@router.callback_query(F.data.startswith("admin:ch:rm:"))
async def cb_ch_rm(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    await db.remove_channel(int(cq.data.split(":")[3]))
    await cq.answer("Удалён")
    await cb_channels(cq)


# ═══════════════════════ АДМИНЫ ПОДДЕРЖКИ ═══════════════════════
# Админ поддержки видит только раздел «🎫 Тикеты»: отвечает и закрывает обращения.
# Платежи, баланс, ЧС, рассылка, логи и управление админами — только у владельца.
def _staff_label(u: dict) -> str:
    name = u.get("full_name") or ""
    tag = f" @{u['username']}" if u.get("username") else ""
    return (name + tag).strip() or str(u["user_id"])


async def _staff_screen():
    items = await db.list_staff()
    rows = [[InlineKeyboardButton(text=f"🗑 {_staff_label(u)[:40]}", callback_data=f"admin:staff:rm:{u['user_id']}")] for u in items]
    rows.append([InlineKeyboardButton(text="➕ Добавить админа", callback_data="admin:staff:add")])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")])
    text = ("👮 <b>Админы поддержки</b>\n\n"
            "Они получают тикеты пользователей, могут отвечать и закрывать их. Больше ничего им не доступно.\n\n"
            + ("\n".join(f"• {esc(_staff_label(u))} — <code>{u['user_id']}</code>" for u in items) or "Пока никого нет.")
            + "\n\nНажми 🗑, чтобы убрать админа.")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:staff")
async def cb_staff(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.clear()
    text, kb = await _staff_screen()
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data == "admin:staff:add")
async def cb_staff_add(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.set_state(AdminFSM.staff_add)
    await safe_edit(cq.message, "👮 Пришли <b>@username</b> или <b>ID</b> нового админа.\n\n"
                    "По @username находится только тот, кто уже писал боту; по ID можно добавить любого.", back_kb("admin:staff"))
    await cq.answer()


@router.message(AdminFSM.staff_add)
async def staff_add_msg(message: Message, state: FSMContext, bot: Bot):
    if not is_owner(message.from_user.id):
        return
    parts = (message.text or "").split()
    if not parts:
        return await message.answer("❌ Пришли @username или числовой ID")
    val = parts[0].lstrip("@")
    if val.isdigit():
        uid = int(val)
    else:
        u = await db.get_user_by_username(val)
        uid = u["user_id"] if u else None
    if not uid:
        return await message.answer("❌ Не нашёл такого @username. Пусть человек напишет боту /start или пришли его числовой ID.")
    if uid == config.OWNER_ID:
        return await message.answer("😅 Ты и так владелец")
    if not await db.add_staff(uid, message.from_user.id):
        await state.clear()
        return await message.answer("ℹ️ Он уже админ", reply_markup=back_kb("admin:staff"))
    await state.clear()
    await db.log(config.OWNER_ID, "staff_add", f"user={uid}")
    note = ""
    try:
        await bot.send_message(uid, "👮 Тебя назначили <b>админом поддержки</b>.\nОткрой /admin — там раздел «🎫 Тикеты».")
    except Exception:
        note = "\n⚠️ Ему не удалось отправить уведомление (он ещё не запускал бота) — пусть нажмёт /start."
    await message.answer(f"✅ Админ добавлен: <code>{uid}</code>{note}", reply_markup=back_kb("admin:staff"))


@router.callback_query(F.data.startswith("admin:staff:rm:"))
async def cb_staff_rm(cq: CallbackQuery, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    uid = int(cq.data.split(":")[3])
    await db.remove_staff(uid)
    await db.log(config.OWNER_ID, "staff_remove", f"user={uid}")
    try:
        await bot.send_message(uid, "ℹ️ Ты больше не админ поддержки.")
    except Exception:
        pass
    await cq.answer("Удалён")
    text, kb = await _staff_screen()
    await safe_edit(cq.message, text, kb)


# ═══════════════════════ РАССЫЛКА ═══════════════════════
AUDIENCES = {
    "all": "👥 всем: пользователям бота + всем чатам",
    "chats": "💬 только в чаты, где есть бот",
    "users": "👤 только пользователям бота (в лс)",
}


async def _targets(aud: str) -> tuple[list[int], list[int]]:
    """(пользователи, чаты) для выбранной аудитории. Чёрный список исключается."""
    users, chats = [], []
    if aud in ("all", "users"):
        bl = {b["user_id"] for b in await db.bl_list()}
        users = [u for u in await db.all_user_ids() if u not in bl]
    if aud in ("all", "chats"):
        chats = await db.group_chat_ids()
    return users, chats


@router.callback_query(F.data == "admin:broadcast")
async def cb_broadcast(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.clear()
    users, chats = await _targets("all")
    rows = [
        [InlineKeyboardButton(text="👥 Всем (бот + чаты)", callback_data="bc:aud:all")],
        [InlineKeyboardButton(text="💬 Только чаты", callback_data="bc:aud:chats"),
         InlineKeyboardButton(text="👤 Только в боте", callback_data="bc:aud:users")],
        [InlineKeyboardButton(text="📋 Список чатов", callback_data="bc:chats")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")],
    ]
    await safe_edit(cq.message, f"📢 <b>Рассылка</b>\n\n👤 Пользователей бота: <b>{len(users)}</b>\n💬 Чатов с ботом: <b>{len(chats)}</b>\n\nКому отправляем?",
                    InlineKeyboardMarkup(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data == "bc:chats")
async def cb_bc_chats(cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        return
    groups = await db.known_groups()
    lines = [f"💬 <b>Чаты, где есть бот:</b> {len(groups)}\n"]
    lines += [f"• {esc(g['title'] or g['chat_id'])} <code>{g['chat_id']}</code>" for g in groups[:60]]
    if len(groups) > 60:
        lines.append(f"… и ещё {len(groups) - 60}")
    if not groups:
        lines.append("Пока нет. Чат появляется в списке, когда бота добавили или в нём что-то написали.")
    await safe_edit(cq.message, "\n".join(lines), back_kb("admin:broadcast"))
    await cq.answer()


@router.callback_query(F.data.startswith("bc:aud:"))
async def cb_bc_audience(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    aud = cq.data.split(":")[2]
    if aud not in AUDIENCES:
        return await cq.answer()
    await state.set_state(AdminFSM.bc_content)
    await state.update_data(aud=aud)
    await safe_edit(cq.message, f"📢 Отправляю {AUDIENCES[aud]}\n\nПришли сообщение для рассылки — текст, фото, видео или файл. Уйдёт в точности как ты его напишешь (с форматированием).",
                    back_kb("admin:broadcast"))
    await cq.answer()


@router.message(AdminFSM.bc_content)
async def bc_preview(message: Message, state: FSMContext, bot: Bot):
    if not is_owner(message.from_user.id):
        return
    if (message.text or "").startswith("/"):
        return await message.answer("Это похоже на команду. Пришли текст рассылки или нажми «Назад» в меню выше.")
    aud = (await state.get_data()).get("aud", "all")
    users, chats = await _targets(aud)
    total = len(users) + len(chats)
    if not total:
        await state.clear()
        return await message.answer("❌ Некому отправлять", reply_markup=back_kb("admin:broadcast"))
    await state.update_data(src_chat=message.chat.id, src_msg=message.message_id)
    await message.answer("👀 <b>Предпросмотр</b> — так увидят получатели:")
    await bot.copy_message(message.chat.id, message.chat.id, message.message_id)
    await message.answer(
        f"Отправить {AUDIENCES[aud]}?\n\n👤 В лс: <b>{len(users)}</b>\n💬 В чаты: <b>{len(chats)}</b>\nИтого: <b>{total}</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Отправить", callback_data="bc:go"),
             InlineKeyboardButton(text="❌ Отмена", callback_data="bc:cancel")],
        ]),
    )


@router.callback_query(F.data == "bc:cancel")
async def cb_bc_cancel(cq: CallbackQuery, state: FSMContext):
    if not is_owner(cq.from_user.id):
        return
    await state.clear()
    await safe_edit(cq.message, "❌ Рассылка отменена", back_kb("admin:panel"))
    await cq.answer()


_GONE = ("kicked", "not a member", "chat not found", "deactivated", "was blocked", "group is deactivated", "user not found")
_NORIGHTS = ("not enough rights", "no rights", "write_forbidden", "need administrator", "have no rights",
             "can't write", "cannot write", "topic_closed")


def _classify(e: Exception) -> tuple[str, str]:
    t = str(e).lower()
    if any(k in t for k in _NORIGHTS):
        return "norights", "у бота нет прав писать (дай права / сними мут с бота)"
    if any(k in t for k in _GONE):
        return "gone", "бота нет в чате / заблокировал"
    return "fail", str(e)[:80]


async def _copy_to(bot: Bot, chat_id: int, src_chat: int, src_msg: int) -> tuple[str, str]:
    """(статус, пояснение): ok / blocked (бота удалили или заблокировали) / norights (нет прав писать) / fail.
    Группа, ставшая супергруппой, переезжает на новый id — бот сам находит его и досылает."""
    target = chat_id
    for _ in range(4):
        try:
            await bot.copy_message(target, src_chat, src_msg)
            return "ok", ""
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except TelegramAPIError as e:
            new_id = getattr(e, "migrate_to_chat_id", None)
            if new_id:                                   # «group chat was upgraded to a supergroup»
                await db.migrate_chat(target, new_id)
                target = new_id
                continue
            if isinstance(e, TelegramForbiddenError) or isinstance(e, TelegramBadRequest):
                kind, why = _classify(e)
                return ("blocked" if kind == "gone" else kind), why
            return "fail", str(e)[:80]
        except Exception as e:
            return "fail", str(e)[:80]
    return "fail", "слишком много повторов"


@router.callback_query(F.data == "bc:go")
async def cb_bc_go(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not is_owner(cq.from_user.id):
        return
    data = await state.get_data()
    await state.clear()
    src_chat, src_msg, aud = data.get("src_chat"), data.get("src_msg"), data.get("aud", "all")
    if not src_msg:
        return await cq.answer("Сообщение потерялось, начни заново", show_alert=True)
    users, chats = await _targets(aud)
    total = len(users) + len(chats)
    await safe_edit(cq.message, f"📢 Рассылка запущена: {total} получателей…\nЭто может занять некоторое время, я напишу, когда закончу.")
    await cq.answer("Запущено")
    await db.log(cq.from_user.id, "broadcast", f"aud={aud} total={total}")
    owner_chat = cq.from_user.id

    async def run():
        stat = {"ok": 0, "blocked": 0, "norights": 0, "fail": 0}
        removed = 0
        problems: list[str] = []
        titles = {g["chat_id"]: g["title"] for g in await db.known_groups()}
        for is_chat, ids in ((False, users), (True, chats)):
            for cid in ids:
                res, why = await _copy_to(bot, cid, src_chat, src_msg)
                stat[res] += 1
                if res == "blocked" and is_chat:   # бота выгнали из чата — убираем из списка
                    await db.remove_known_chat(cid)
                    removed += 1
                if is_chat and res != "ok" and len(problems) < 15:
                    problems.append(f"• {esc(titles.get(cid) or cid)} — {esc(why)}")
                await asyncio.sleep(0.05)
        extra = f"\n🧹 Убрано чатов, где бота уже нет: {removed}" if removed else ""
        bad = "\n\n<b>Чаты с проблемами:</b>\n" + "\n".join(problems) if problems else ""
        try:
            await bot.send_message(
                owner_chat,
                f"✅ <b>Рассылка завершена</b>\n\n📬 Доставлено: <b>{stat['ok']}</b>\n"
                f"🚫 Бота нет / заблокировал: {stat['blocked']}\n🔕 Нет прав писать в чате: {stat['norights']}\n"
                f"⚠️ Ошибок: {stat['fail']}{extra}{bad}",
                reply_markup=back_kb("admin:panel"))
        except Exception:
            pass

    from payments import spawn
    spawn(run())
