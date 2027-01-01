"""Expanded owner control center for Aurora Bot v16.

This module adds owner-only inline administration for existing project entities.
It deliberately does not install or modify automatic chat moderation/security rules.
"""
import time
import json
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton as B, InlineKeyboardMarkup as K

import config
from db import db
from utils import esc, fmt_num, safe_edit

router = Router()

class AdminCenterFSM(StatesGroup):
    user_search = State()
    balance_change = State()
    vip_days = State()
    catalog_search = State()
    catalog_price = State()
    catalog_sell_price = State()
    coins_change = State()
    asset_adjust = State()


def owner(uid: int) -> bool:
    return int(uid) == int(config.OWNER_ID)


def kb(rows):
    return K(inline_keyboard=rows)


def home_kb():
    return kb([
        [B(text="🎛 Единый Центр Aurelian (v2)", callback_data="hub:home")],
        [B(text="📱 Управление Лаунчером", callback_data="lnch:menu"), B(text="☁️ Turso / Восстановление", callback_data="hub:turso")],
        [B(text="👥 Игроки", callback_data="ac:users"), B(text="💰 Экономика", callback_data="ac:economy")],
        [B(text="👑 Кланы", callback_data="ac:clans"), B(text="💳 Платежи", callback_data="ac:payments")],
        [B(text="🏷 Маркет", callback_data="ac:market"), B(text="🎉 События", callback_data="ac:events")],
        [B(text="💎 Донаты и акции", callback_data="ac:donate"), B(text="🛡 Антифрод экономики", callback_data="ac:fraud")],
        [B(text="🔨 Ручная модерация", callback_data="ac:moderation"), B(text="🏅 Цели и достижения", callback_data="ac:goals")],
        [B(text="📊 Статистика", callback_data="ac:stats"), B(text="📜 Журнал", callback_data="ac:logs")],
        [B(text="💾 Резервные копии", callback_data="ac:backups"), B(text="⚙️ Настройки", callback_data="ac:settings")],
        [B(text="🏆 Турниры", callback_data="ac:tournaments"), B(text="🎟 Промокоды", callback_data="ac:promos")],
        [B(text="👑 VIP-заказы", callback_data="ac:viporders"), B(text="🤝 Обмены", callback_data="ac:trades")],
        [B(text="🌟 Сезон и награды", callback_data="ac:season")],
        [B(text="◀️ Старая админ-панель", callback_data="admin:panel")],
    ])

async def show_home(target, state=None):
    text = ("🛠 <b>Центр управления Aurelian RP</b>\n\n"
            "Управление лаунчером, игроками, экономикой, кланами, платежами, рынком, бэкапами и Turso.\n"
            "Автоматические правила защиты чатов этим модулем не изменяются.")
    if isinstance(target, Message):
        await target.answer(text, reply_markup=home_kb())
    else:
        await safe_edit(target.message, text, home_kb())

@router.message(Command("adminplus"), F.chat.type == "private")
async def adminplus(message: Message, state: FSMContext):
    if not owner(message.from_user.id):
        return
    await state.clear()
    await show_home(message)

@router.callback_query(F.data == "ac:home")
async def ac_home(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    await state.clear(); await show_home(cq, state); await cq.answer()

@router.callback_query(F.data == "ac:users")
async def ac_users(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа", show_alert=True)
    await state.set_state(AdminCenterFSM.user_search)
    await safe_edit(cq.message, "👥 <b>Управление игроками</b>\n\nОтправь Telegram ID или @username игрока. Он должен хотя бы раз запустить бота.", kb([[B(text="◀️ Назад", callback_data="ac:home")]]))
    await cq.answer()

@router.message(AdminCenterFSM.user_search, F.chat.type == "private")
async def ac_user_search(message: Message, state: FSMContext):
    if not owner(message.from_user.id): return
    user = await db.find_user((message.text or "").strip())
    if not user:
        return await message.answer("Игрок не найден. Проверь ID/username или попроси его запустить /start.")
    await state.clear()
    uid = int(user["user_id"])
    async with db.conn.execute("SELECT coins,rep,vip_until,wins,losses FROM profiles WHERE user_id=?", (uid,)) as cur:
        profile = await cur.fetchone()
    async with db.conn.execute("SELECT xp,level FROM levels WHERE user_id=?", (uid,)) as cur:
        level = await cur.fetchone()
    async with db.conn.execute("SELECT COUNT(*) FROM businesses WHERE user_id=?", (uid,)) as cur:
        businesses = (await cur.fetchone())[0]
    async with db.conn.execute("SELECT COUNT(*) FROM owned_cars WHERE user_id=?", (uid,)) as cur:
        cars = (await cur.fetchone())[0]
    async with db.conn.execute("SELECT COUNT(*) FROM owned_houses WHERE user_id=?", (uid,)) as cur:
        houses = (await cur.fetchone())[0]
    profile = dict(profile) if profile else {}
    level = dict(level) if level else {}
    vip_until = int(profile.get("vip_until", 0) or 0)
    vip = "активен до " + time.strftime("%d.%m.%Y", time.localtime(vip_until)) if vip_until > int(time.time()) else "не активен"
    text = (f"👤 <b>{esc(user.get('full_name') or 'Игрок')}</b>\n"
            f"ID: <code>{uid}</code>\nUsername: @{esc(user.get('username') or '—')}\n\n"
            f"💰 Баланс: <b>{fmt_num(int(user.get('balance',0) or 0))} ₽</b>\n"
            f"🪙 Игровые монеты: <b>{fmt_num(int(profile.get('coins',0) or 0))}</b>\n"
            f"⭐ Уровень: <b>{int(level.get('level',1) or 1)}</b> • XP: {fmt_num(int(level.get('xp',0) or 0))}\n"
            f"👑 VIP: <b>{vip}</b>\n"
            f"🏢 Бизнесов: {businesses} • 🏠 Домов: {houses} • 🚗 Машин: {cars}\n"
            f"🏅 Репутация: {int(profile.get('rep',0) or 0)} • Победы/поражения: {int(profile.get('wins',0) or 0)}/{int(profile.get('losses',0) or 0)}")
    await message.answer(text, reply_markup=kb([
        [B(text="➕/➖ Баланс ₽", callback_data=f"ac:bal:{uid}"), B(text="👑 Выдать VIP", callback_data=f"ac:vip:{uid}")],
        [B(text="⛔ Снять VIP", callback_data=f"ac:vipremove:{uid}")],
        [B(text="🎁 XP / уровень / имущество", callback_data="admin:rewards")],
        [B(text="🎒 Инвентарь и история", callback_data=f"ac:assets:{uid}")],
        [B(text="💳 Платежи игрока", callback_data=f"ac:userpayments:{uid}")],
        [B(text="🪙 Изменить игровые монеты", callback_data=f"ac:coins:{uid}")],
        [B(text="🚫 ЧС бота", callback_data=f"ac:block:{uid}"), B(text="✅ Убрать из ЧС", callback_data=f"ac:unblock:{uid}")],
        [B(text="🔄 Найти другого", callback_data="ac:users"), B(text="◀️ Меню", callback_data="ac:home")],
    ]))

@router.callback_query(F.data.startswith("ac:bal:"))
async def ac_balance(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа", show_alert=True)
    uid=int(cq.data.split(":")[2]); await state.set_state(AdminCenterFSM.balance_change); await state.update_data(target_uid=uid)
    await safe_edit(cq.message, f"💰 Введи изменение баланса для <code>{uid}</code>. Положительное число — начислить, отрицательное — снять. Например: <code>500</code> или <code>-200</code>.", kb([[B(text="Отмена",callback_data="ac:home")]])); await cq.answer()

@router.message(AdminCenterFSM.balance_change, F.chat.type == "private")
async def ac_balance_apply(message: Message, state: FSMContext):
    if not owner(message.from_user.id): return
    try: delta=int((message.text or "").strip())
    except ValueError: return await message.answer("Нужно целое число.")
    if delta == 0 or abs(delta) > 10**12: return await message.answer("Сумма должна быть ненулевой и не превышать 1 000 000 000 000.")
    data=await state.get_data(); uid=int(data["target_uid"])
    if delta > 0:
        await db.add_balance(uid, delta)
    else:
        ok=await db.take_balance(uid, -delta)
        if not ok: return await message.answer("Недостаточно средств у игрока — списание не выполнено.")
    await db.log(message.from_user.id,"admin_center_balance",f"user={uid} delta={delta}")
    await state.clear()
    user=await db.get_user(uid)
    await message.answer(f"✅ Баланс обновлён. Новый баланс: <b>{fmt_num(int((user or {}).get('balance',0))) } ₽</b>",reply_markup=home_kb())

@router.callback_query(F.data.startswith("ac:vip:"))
async def ac_vip(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа", show_alert=True)
    uid=int(cq.data.split(":")[2]); await state.set_state(AdminCenterFSM.vip_days); await state.update_data(target_uid=uid)
    await safe_edit(cq.message, f"👑 Сколько дней VIP добавить игроку <code>{uid}</code>? Существующий срок будет продлён, если VIP ещё активен.", kb([[B(text="7 дней",callback_data="ac:vipdays:7"),B(text="30 дней",callback_data="ac:vipdays:30"),B(text="90 дней",callback_data="ac:vipdays:90")],[B(text="Отмена",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data.startswith("ac:vipdays:"))
async def ac_vip_apply(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа", show_alert=True)
    days=int(cq.data.split(":")[2]); data=await state.get_data(); uid=int(data.get("target_uid",0))
    if days not in (7,30,90) or not uid: return await cq.answer("Сессия истекла",show_alert=True)
    now=int(time.time())
    await db.conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)",(uid,))
    await db.conn.execute("UPDATE profiles SET vip_until=MAX(vip_until,?)+? WHERE user_id=?",(now,days*86400,uid))
    await db.conn.commit(); await db.log(cq.from_user.id,"admin_center_vip",f"user={uid} days={days}")
    await state.clear(); await safe_edit(cq.message,f"✅ Добавлено {days} дней VIP игроку <code>{uid}</code>.",home_kb()); await cq.answer("VIP продлён")

@router.callback_query(F.data.startswith("ac:vipremove:"))
async def ac_vip_remove_prompt(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        uid = int(cq.data.rsplit(":", 1)[1])
    except ValueError:
        return await cq.answer("Некорректный ID", show_alert=True)
    await safe_edit(cq.message,
        f"⚠️ Снять VIP у игрока <code>{uid}</code>? Это установит срок VIP в 0 и не затронет баланс или покупки.",
        kb([[B(text="Да, снять VIP", callback_data=f"ac:vipremove_yes:{uid}")],
            [B(text="Отмена", callback_data="ac:home")]]))
    await cq.answer()

@router.callback_query(F.data.startswith("ac:vipremove_yes:"))
async def ac_vip_remove_apply(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        uid = int(cq.data.rsplit(":", 1)[1])
    except ValueError:
        return await cq.answer("Некорректный ID", show_alert=True)
    cur = await db.conn.execute("UPDATE profiles SET vip_until=0 WHERE user_id=?", (uid,))
    await db.conn.commit()
    if cur.rowcount != 1:
        return await cq.answer("Профиль не найден", show_alert=True)
    await db.log(cq.from_user.id, "admin_center_vip_removed", f"user={uid}")
    await safe_edit(cq.message, f"✅ VIP снят у игрока <code>{uid}</code>.", home_kb())
    await cq.answer("VIP снят")

@router.callback_query(F.data.startswith("ac:block:") | F.data.startswith("ac:unblock:"))
async def ac_block(cq: CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    action, raw = cq.data.split(":")[1:]
    uid=int(raw)
    if action == "block":
        await db.conn.execute("INSERT OR REPLACE INTO bot_blacklist(user_id,reason,added_at) VALUES(?,?,?)",(uid,"Решение владельца",int(time.time())))
        label="добавлен в ЧС бота"
    else:
        await db.conn.execute("DELETE FROM bot_blacklist WHERE user_id=?",(uid,)); label="удалён из ЧС бота"
    await db.conn.commit(); await db.log(cq.from_user.id,"admin_center_blacklist",f"user={uid} action={action}")
    await cq.answer(f"Игрок {label}",show_alert=True)

@router.callback_query(F.data == "ac:economy")
async def ac_economy(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT kind,COUNT(*) n FROM economy_catalog WHERE active=1 GROUP BY kind ORDER BY kind") as cur: rows=await cur.fetchall()
    lines=["💰 <b>Экономика и каталог</b>"]+[f"• {esc(r['kind'])}: {r['n']} позиций" for r in rows]
    await safe_edit(cq.message,"\n".join(lines)+"\n\nВыбери категорию для просмотра и изменения цен.",kb([[B(text="🏢 Бизнесы",callback_data="ac:cat:business"),B(text="🏠 Дома",callback_data="ac:cat:house")],[B(text="🚗 Машины",callback_data="ac:cat:car")],[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data.startswith("ac:cat:"))
async def ac_catalog(cq: CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    kind=cq.data.split(":")[2]
    async with db.conn.execute("SELECT key,name,price,sell_price FROM economy_catalog WHERE kind=? AND active=1 ORDER BY price LIMIT 25",(kind,)) as cur: rows=await cur.fetchall()
    buttons=[]
    for r in rows:
        buttons.append([B(text=f"{str(r['name'])[:22]} · {fmt_num(r['price'])}",callback_data=f"ac:item:{kind}:{r['key']}")])
    buttons.append([B(text="◀️ Назад",callback_data="ac:economy")])
    await safe_edit(cq.message,f"📚 <b>{esc(kind)}</b> — выбери позицию для изменения цены:",kb(buttons)); await cq.answer()

@router.callback_query(F.data.startswith("ac:item:"))
async def ac_catalog_item(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        _, _, kind, key = cq.data.split(":", 3)
    except ValueError:
        return await cq.answer("Некорректная позиция", show_alert=True)
    async with db.conn.execute(
        "SELECT name,price,sell_price,active FROM economy_catalog WHERE kind=? AND key=?",
        (kind, key),
    ) as cur:
        item = await cur.fetchone()
    if not item:
        return await cq.answer("Позиция не найдена", show_alert=True)
    active = int(item["active"] or 0)
    text = (f"📦 <b>{esc(item['name'])}</b>\nКлюч: <code>{esc(key)}</code>\n"
            f"Категория: {esc(kind)}\nПокупка: <b>{fmt_num(item['price'])}</b>\n"
            f"Продажа: <b>{fmt_num(item['sell_price'])}</b>\n"
            f"В каталоге: {'да' if active else 'нет'}")
    await safe_edit(cq.message, text, kb([
        [B(text="Изменить цену покупки", callback_data=f"ac:price:{kind}:{key}")],
        [B(text="Изменить цену продажи", callback_data=f"ac:sellprice:{kind}:{key}")],
        [B(text="Скрыть из каталога" if active else "Вернуть в каталог", callback_data=f"ac:toggle:{kind}:{key}")],
        [B(text="◀️ К списку", callback_data=f"ac:cat:{kind}")],
    ]))
    await cq.answer()

@router.callback_query(F.data.startswith("ac:sellprice:"))
async def ac_sell_price(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        _, _, kind, key = cq.data.split(":", 3)
    except ValueError:
        return await cq.answer("Некорректная позиция", show_alert=True)
    await state.set_state(AdminCenterFSM.catalog_sell_price)
    await state.update_data(catalog_kind=kind, catalog_key=key)
    await safe_edit(cq.message,
        f"Введи новую цену продажи для <code>{esc(key)}</code> (0–1 000 000 000).",
        kb([[B(text="Отмена", callback_data=f"ac:item:{kind}:{key}")]]))
    await cq.answer()

@router.message(AdminCenterFSM.catalog_sell_price, F.chat.type == "private")
async def ac_sell_price_apply(message: Message, state: FSMContext):
    if not owner(message.from_user.id):
        return
    try:
        price = int((message.text or "").strip())
    except ValueError:
        return await message.answer("Нужно целое число.")
    if not 0 <= price <= 1_000_000_000:
        return await message.answer("Цена вне допустимого диапазона.")
    data = await state.get_data()
    kind, key = data.get("catalog_kind"), data.get("catalog_key")
    cur = await db.conn.execute(
        "UPDATE economy_catalog SET sell_price=? WHERE kind=? AND key=?",
        (price, kind, key),
    )
    await db.conn.commit()
    if cur.rowcount != 1:
        return await message.answer("Позиция не найдена; изменение не применено.")
    await db.log(message.from_user.id, "admin_catalog_sell_price", f"{kind}:{key}={price}")
    await state.clear()
    await message.answer("✅ Цена продажи обновлена.", reply_markup=home_kb())

@router.callback_query(F.data.startswith("ac:toggle:"))
async def ac_catalog_toggle(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        _, _, kind, key = cq.data.split(":", 3)
    except ValueError:
        return await cq.answer("Некорректная позиция", show_alert=True)
    async with db.conn.execute(
        "SELECT active FROM economy_catalog WHERE kind=? AND key=?", (kind, key)
    ) as cur:
        row = await cur.fetchone()
    if not row:
        return await cq.answer("Позиция не найдена", show_alert=True)
    new_active = 0 if int(row["active"] or 0) else 1
    await db.conn.execute(
        "UPDATE economy_catalog SET active=? WHERE kind=? AND key=?", (new_active, kind, key)
    )
    await db.conn.commit()
    await db.log(cq.from_user.id, "admin_catalog_visibility", f"{kind}:{key} active={new_active}")
    await ac_catalog_item(cq)

@router.callback_query(F.data.startswith("ac:price:"))
async def ac_price(cq: CallbackQuery,state: FSMContext):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    _,_,kind,key=cq.data.split(":",3)
    await state.set_state(AdminCenterFSM.catalog_price); await state.update_data(catalog_kind=kind,catalog_key=key)
    await safe_edit(cq.message,f"Введи новую цену покупки для <code>{esc(key)}</code> (целое число от 0 до 1 000 000 000).",kb([[B(text="Отмена",callback_data="ac:economy")]])); await cq.answer()

@router.message(AdminCenterFSM.catalog_price,F.chat.type=="private")
async def ac_price_apply(message:Message,state:FSMContext):
    if not owner(message.from_user.id): return
    try: price=int((message.text or "").strip())
    except ValueError: return await message.answer("Нужно целое число.")
    if not 0<=price<=1_000_000_000: return await message.answer("Цена вне допустимого диапазона.")
    data=await state.get_data(); kind=data["catalog_kind"]; key=data["catalog_key"]
    await db.conn.execute("UPDATE economy_catalog SET price=? WHERE kind=? AND key=?",(price,kind,key)); await db.conn.commit()
    await db.log(message.from_user.id,"admin_catalog_price",f"{kind}:{key}={price}")
    await state.clear(); await message.answer("✅ Цена обновлена.",reply_markup=home_kb())

@router.callback_query(F.data == "ac:clans")
async def ac_clans(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT id,name,owner_id,treasury,(SELECT COUNT(*) FROM clan_members m WHERE m.clan_id=clans.id) members FROM clans ORDER BY treasury DESC LIMIT 20") as cur: rows=await cur.fetchall()
    lines=["👑 <b>Кланы</b>"]+[f"#{r['id']} <b>{esc(r['name'])}</b> — {r['members']} уч. • казна {fmt_num(r['treasury'])}" for r in rows]
    if not rows: lines.append("Пока кланов нет.")
    buttons = [[B(text=f"Открыть {str(r['name'])[:20]}", callback_data=f"ac:clan:{r['id']}")] for r in rows]
    buttons += [[B(text="Открыть управление кланами",callback_data="ac:clanhelp")], [B(text="◀️ Назад",callback_data="ac:home")]]
    await safe_edit(cq.message,"\n".join(lines),kb(buttons)); await cq.answer()

@router.callback_query(F.data == "ac:clanhelp")
async def ac_clanhelp(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    await safe_edit(cq.message,"👑 <b>Управление кланами</b>\n\nНастройки зарплат пяти рангов, роли, казна, улучшения, войны, территории и магазин доступны в `/clanpanel`, `/clan_salary` и `/clan_history`.\n\nДля выплаты зарплат: `/clan_payroll` (выплата из казны с защитой от повторного запуска).",kb([[B(text="◀️ Назад",callback_data="ac:clans")]])); await cq.answer()

@router.callback_query(F.data == "ac:payments")
async def ac_payments(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT status,COUNT(*) n,COALESCE(SUM(price_rub),0) total FROM payments GROUP BY status") as cur: rows=await cur.fetchall()
    lines=["💳 <b>Платежи</b>"]+[f"• {esc(r['status'])}: {r['n']} шт. на {fmt_num(r['total'])} ₽" for r in rows]
    async with db.conn.execute("SELECT id,user_id,price_rub,method,created_at FROM payments WHERE status='pending' ORDER BY id DESC LIMIT 10") as cur: pending=await cur.fetchall()
    lines.append("\n<b>Последние ожидающие:</b>")
    lines.extend([f"#{r['id']} • {r['user_id']} • {r['price_rub']} ₽ • {esc(r['method'])}" for r in pending] or ["Нет ожидающих платежей."])
    lines.append("\nПодтверждение платежей по-прежнему выполняется существующим способом; кнопка админки не подменяет проверку провайдера.")
    await safe_edit(cq.message,"\n".join(lines),kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:market")
async def ac_market(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT status,COUNT(*) n FROM marketplace GROUP BY status") as cur: rows=await cur.fetchall()
    lines=["🏷 <b>Маркетплейс</b>"]+[f"• {esc(r['status'])}: {r['n']}" for r in rows]
    async with db.conn.execute("SELECT id,seller_id,asset_type,asset_key,price FROM marketplace WHERE status='active' ORDER BY id DESC LIMIT 10") as cur: items=await cur.fetchall()
    lines.append("\n<b>Последние объявления:</b>")
    lines.extend([f"#{r['id']} • продавец {r['seller_id']} • {esc(r['asset_type'])}:{esc(r['asset_key'])} • {fmt_num(r['price'])}" for r in items] or ["Активных объявлений нет."])
    buttons = [[B(text=f"Снять объявление #{r['id']}", callback_data=f"ac:market_cancel:{r['id']}")] for r in items]
    buttons.append([B(text="◀️ Назад",callback_data="ac:home")])
    await safe_edit(cq.message,"\n".join(lines)+"\n\nМожно снять ошибочное активное объявление; продажа и перевод активов не выполняются.",kb(buttons)); await cq.answer()

@router.callback_query(F.data == "ac:events")
async def ac_events(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT id,title,status,starts_at,ends_at,reward FROM live_events ORDER BY id DESC LIMIT 12") as cur: rows=await cur.fetchall()
    lines=["🎉 <b>События</b>"]+[f"#{r['id']} {esc(r['title'])} • {esc(r['status'])} • награда {fmt_num(r['reward'])}" for r in rows]
    if not rows: lines.append("Событий пока нет.")
    for r in rows:
        lines.append(f"\nУчастники события #{r['id']}: "+str(await _ac_count("SELECT COUNT(*) FROM event_participants WHERE event_id=?", (r['id'],))))
    lines.append("\nСоздание и изменение параметров события оставлены существующей команде `/event_create`; админ-панель не подменяет игровой обработчик.")
    await safe_edit(cq.message,"\n".join(lines),kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:stats")
async def ac_stats(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    stats={}
    for table in ("users","payments","clans","marketplace","live_events","tournaments","suspicious_activity"):
        try:
            async with db.conn.execute(f"SELECT COUNT(*) FROM {table}") as cur: stats[table]=(await cur.fetchone())[0]
        except Exception: stats[table]=0
    text=("📊 <b>Статистика Aurelian</b>\n\n"+"\n".join(f"• {k}: <b>{v}</b>" for k,v in stats.items()))
    await safe_edit(cq.message,text,kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:logs")
async def ac_logs(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT actor_id,action,details,ts FROM logs ORDER BY id DESC LIMIT 15") as cur: rows=await cur.fetchall()
    lines=["📜 <b>Последние действия</b>"]
    lines += [f"{time.strftime('%d.%m %H:%M',time.localtime(r['ts'] or 0))} • {r['actor_id']} • <b>{esc(r['action'])}</b>\n{esc((r['details'] or '')[:180])}" for r in rows]
    if not rows: lines.append("Журнал пуст.")
    await safe_edit(cq.message,"\n\n".join(lines),kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:backups")
async def ac_backups(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    chat=await db.kv_get("backup_chat_id",str(config.OWNER_ID)); interval=await db.kv_get("backup_interval",str(config.BACKUP_INTERVAL))
    await safe_edit(cq.message,f"💾 <b>Резервные копии</b>\n\nЧат назначения: <code>{esc(chat)}</code>\nИнтервал: <b>{int(interval)//3600} ч.</b>\n\nНастройка: `/backup_settings`. Создать копию: кнопка в старой админ-панели.",kb([[B(text="⚙️ Настройки копий",callback_data="ac:backupcmd")],[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:backupcmd")
async def ac_backupcmd(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    await cq.answer("Откройте /backup_settings в личном чате с ботом",show_alert=True)


@router.callback_query(F.data == "ac:donate")
async def ac_donate(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    from handlers_sales import get_discount, get_active_sale
    discount=await get_discount(); sale=await get_active_sale()
    lines=["💎 <b>Донаты и акции</b>",f"Глобальная скидка: <b>{discount}%</b>","", "<b>Пакеты:</b>"]
    for rub,pkg in sorted(config.DONATE_PACKAGES.items()):
        lines.append(f"• {rub} ₽ → {fmt_num(pkg['donate'])} доната" + (f" + {fmt_num(pkg.get('virts',0))} вирт" if pkg.get('virts') else ""))
    lines.append("\nАктивная акция: " + (esc(sale.get("name",sale.get("id","акция"))) if sale else "нет"))
    lines.append("\nИзменение скидок и запуск сезонных предложений доступны через существующий раздел «Скидка / Акции» старой админ-панели.")
    await safe_edit(cq.message,"\n".join(lines),kb([[B(text="🏷 Управление скидками и акциями",callback_data="sale:menu")],[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:moderation")
async def ac_moderation(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    text = "🔨 <b>Ручная модерация</b>\n\nСуществующие команды ручных наказаний сохранены:\n• `/ban` — бан\n• `/mute` — мут\n• Разбан и размут — через существующие команды/панели модерации\n• Кик — через штатные инструменты Telegram и модерации\n• Предупреждения и история — в существующем модуле модерации\n\nАвтоматические правила защиты чатов этим центром не меняются."
    await safe_edit(cq.message,text,kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:fraud")
async def ac_fraud(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    async with db.conn.execute("SELECT id,user_id,kind,details,risk,created_at FROM suspicious_activity WHERE reviewed=0 ORDER BY risk DESC,id DESC LIMIT 12") as cur: rows=await cur.fetchall()
    lines=["🛡 <b>Подозрительные операции игровой экономики</b>"]
    buttons=[]
    for r in rows:
        lines.append(f"\n#{r['id']} • игрок <code>{r['user_id']}</code> • риск {r['risk']}/10\n{esc(r['kind'])}: {esc((r['details'] or '')[:180])}")
        buttons.append([B(text=f"Отметить #{r['id']} проверенным",callback_data=f"ac:fraud_done:{r['id']}")])
    if not rows: lines.append("Непроверенных записей нет.")
    buttons.append([B(text="◀️ Назад",callback_data="ac:home")])
    await safe_edit(cq.message,"\n".join(lines),kb(buttons)); await cq.answer()

@router.callback_query(F.data.startswith("ac:fraud_done:"))
async def ac_fraud_done(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    rid=int(cq.data.rsplit(":",1)[1])
    await db.conn.execute("UPDATE suspicious_activity SET reviewed=1 WHERE id=?",(rid,)); await db.conn.commit()
    await db.log(cq.from_user.id,"fraud_reviewed",f"record={rid}")
    await ac_fraud(cq)

@router.callback_query(F.data == "ac:goals")
async def ac_goals(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    queries=[("Достижения","SELECT COUNT(*) FROM achievements"),("Активные цели","SELECT COUNT(*) FROM player_goals WHERE status='active'"),("Завершённые цели","SELECT COUNT(*) FROM player_goals WHERE status='completed'"),("Награды Season Pass","SELECT COUNT(*) FROM season_claims")]
    lines=["🏅 <b>Цели, достижения и Season Pass</b>"]
    for label,sql in queries:
        try:
            async with db.conn.execute(sql) as cur: n=(await cur.fetchone())[0]
        except Exception: n=0
        lines.append(f"• {label}: <b>{n}</b>")
    lines.append("\nПропуск на 100 уровней: `/seasonpass`. Личные цели: `/goals`.")
    await safe_edit(cq.message,"\n".join(lines),kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()

@router.callback_query(F.data == "ac:settings")
async def ac_settings(cq:CallbackQuery):
    if not owner(cq.from_user.id): return await cq.answer("Нет доступа",show_alert=True)
    await safe_edit(cq.message,"⚙️ <b>Настройки проекта</b>\n\n• Цены каталога меняются в разделе «Экономика».\n• Зарплаты пяти клановых рангов: `/clan_salary`.\n• Настройки резервных копий: `/backup_settings`.\n• Настройки VIP/донат-пакетов и провайдеров находятся в конфигурации и существующих обработчиках.\n\nАвтоматические правила защиты чатов не изменяются.",kb([[B(text="◀️ Назад",callback_data="ac:home")]])); await cq.answer()


# --- Дополнительное управление активами игрока (только владелец) ---
@router.callback_query(F.data.startswith("ac:assets:"))
async def ac_player_assets(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        uid = int(cq.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return await cq.answer("Некорректный ID игрока", show_alert=True)

    async def rows(sql, params=(uid,)):
        async with db.conn.execute(sql, params) as cur:
            return await cur.fetchall()

    businesses = await rows("SELECT business_key,level,last_claim FROM businesses WHERE user_id=? ORDER BY business_key")
    houses = await rows("SELECT house_key,bought_at FROM owned_houses WHERE user_id=?")
    cars = await rows("SELECT car_key,bought_at FROM owned_cars WHERE user_id=? ORDER BY car_key")
    items = await rows("SELECT item,qty FROM case_items WHERE user_id=? AND qty>0 ORDER BY item LIMIT 30")
    tickets = await rows("SELECT case_key,qty FROM case_tickets WHERE user_id=? AND qty>0 ORDER BY case_key LIMIT 20")
    luxury = await rows("SELECT item_key FROM luxury WHERE user_id=? ORDER BY item_key LIMIT 30")
    achievements = await rows("SELECT key,unlocked_at FROM achievements WHERE user_id=? ORDER BY unlocked_at DESC LIMIT 15")
    ledger = await rows("SELECT operation,asset,amount,before_value,after_value,reason,created_at FROM economy_ledger WHERE user_id=? ORDER BY id DESC LIMIT 8")

    lines = [f"🎒 <b>Активы игрока {uid}</b>"]
    lines.append("\n<b>Бизнесы:</b> " + (", ".join(f"{esc(r['business_key'])} ур.{r['level']}" for r in businesses) if businesses else "нет"))
    lines.append("<b>Недвижимость:</b> " + (", ".join(esc(r['house_key']) for r in houses) if houses else "нет"))
    lines.append("<b>Автомобили:</b> " + (", ".join(esc(r['car_key']) for r in cars) if cars else "нет"))
    lines.append("<b>Предметы кейсов:</b> " + (", ".join(f"{esc(r['item'])} ×{r['qty']}" for r in items) if items else "нет"))
    lines.append("<b>Билеты кейсов:</b> " + (", ".join(f"{esc(r['case_key'])} ×{r['qty']}" for r in tickets) if tickets else "нет"))
    lines.append("<b>Премиум-предметы:</b> " + (", ".join(esc(r['item_key']) for r in luxury) if luxury else "нет"))
    lines.append("<b>Достижения:</b> " + (", ".join(esc(r['key']) for r in achievements) if achievements else "нет"))
    lines.append("\n<b>Последние операции экономики:</b>")
    for r in ledger:
        stamp = time.strftime("%d.%m %H:%M", time.localtime(int(r['created_at'] or 0)))
        lines.append(f"• {stamp} · {esc(r['operation'])}/{esc(r['asset'])}: {fmt_num(int(r['amount'] or 0))}; {esc(r['reason'] or '')}")
    if not ledger:
        lines.append("История операций пуста.")
    await safe_edit(cq.message, "\n".join(lines), kb([
        [B(text="🪙 Изменить игровые монеты", callback_data=f"ac:coins:{uid}")],
        [B(text="🎁 Предметы кейсов ±", callback_data=f"ac:assetadjust:{uid}:item")],
        [B(text="🎟 Билеты кейсов ±", callback_data=f"ac:assetadjust:{uid}:ticket")],
        [B(text="💎 Премиум-предметы", callback_data=f"ac:assetadjust:{uid}:luxury")],
        [B(text="🏢 Бизнесы ±", callback_data=f"ac:assetadjust:{uid}:business")],
        [B(text="🏠 Недвижимость ±", callback_data=f"ac:assetadjust:{uid}:house")],
        [B(text="🚗 Автомобили ±", callback_data=f"ac:assetadjust:{uid}:car")],
        [B(text="◀️ В меню игрока", callback_data="ac:home")],
        [B(text="◀️ В меню", callback_data="ac:home")],
    ]))
    await cq.answer()


@router.callback_query(F.data.startswith("ac:coins:"))
async def ac_coins_prompt(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        uid = int(cq.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return await cq.answer("Некорректный ID игрока", show_alert=True)
    await state.set_state(AdminCenterFSM.coins_change)
    await state.update_data(target_uid=uid)
    await safe_edit(cq.message,
        f"🪙 Введи изменение игровых монет игрока <code>{uid}</code>. Положительное число — начислить, отрицательное — списать. Списание ниже нуля не допускается.",
        kb([[B(text="Отмена", callback_data=f"ac:assets:{uid}")]]))
    await cq.answer()


@router.message(AdminCenterFSM.coins_change, F.chat.type == "private")
async def ac_coins_apply(message: Message, state: FSMContext):
    if not owner(message.from_user.id):
        return
    try:
        delta = int((message.text or "").strip())
    except (TypeError, ValueError):
        return await message.answer("Введи целое число, например 250 или -100.")
    if delta == 0 or abs(delta) > 1_000_000_000:
        return await message.answer("Изменение должно быть ненулевым и не превышать 1 000 000 000 по модулю.")
    data = await state.get_data()
    uid = int(data.get("target_uid") or 0)
    if not uid:
        await state.clear()
        return await message.answer("Сессия истекла. Найди игрока заново.")
    await db.conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (uid,))
    # Атомарное условное списание: баланс не может уйти в отрицательное значение.
    if delta < 0:
        cur = await db.conn.execute(
            "UPDATE profiles SET coins=coins+? WHERE user_id=? AND coins>=?",
            (delta, uid, -delta))
        if cur.rowcount != 1:
            await db.conn.rollback()
            return await message.answer("Недостаточно игровых монет. Списание не выполнено.")
    else:
        await db.conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (delta, uid))
    async with db.conn.execute("SELECT coins FROM profiles WHERE user_id=?", (uid,)) as cur:
        row = await cur.fetchone()
    new_balance = int(row["coins"] if row else 0)
    now = int(time.time())
    await db.conn.execute(
        """INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (message.from_user.id, uid, "admin_adjust", "coins", delta,
         new_balance-delta, new_balance, "Ручная корректировка владельцем", now))
    await db.conn.commit()
    await db.log(message.from_user.id, "admin_center_coins", f"user={uid} delta={delta} after={new_balance}")
    await state.clear()
    await message.answer(
        f"✅ Игровые монеты обновлены. Игрок <code>{uid}</code>, новый баланс: <b>{fmt_num(new_balance)}</b>.",
        reply_markup=home_kb())


# --- Ручная корректировка предметов игрока. Не затрагивает чат-защиту. ---
@router.callback_query(F.data.startswith("ac:assetadjust:"))
async def ac_asset_adjust_prompt(cq: CallbackQuery, state: FSMContext):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        _, _, _, raw_uid, kind = cq.data.split(":", 4)
        uid = int(raw_uid)
    except (TypeError, ValueError):
        return await cq.answer("Некорректные параметры", show_alert=True)
    if kind not in {"item", "ticket", "luxury", "business", "house", "car"}:
        return await cq.answer("Неизвестный тип актива", show_alert=True)
    await state.set_state(AdminCenterFSM.asset_adjust)
    await state.update_data(asset_uid=uid, asset_kind=kind)
    labels = {"item": "предмет кейса", "ticket": "билет кейса", "luxury": "премиум-предмет",
              "business": "бизнес из каталога", "house": "дом из каталога", "car": "автомобиль из каталога"}
    await safe_edit(cq.message,
        f"Введи ключ {labels[kind]} и количество через пробел. Пример: <code>golden_key 3</code> или <code>golden_key -1</code>. Для премиум-предмета, дома, бизнеса и автомобиля допустимо только 1 или -1. Ключ должен существовать в каталоге.",
        kb([[B(text="Отмена", callback_data=f"ac:assets:{uid}")]]))
    await cq.answer()


@router.message(AdminCenterFSM.asset_adjust, F.chat.type == "private")
async def ac_asset_adjust_apply(message: Message, state: FSMContext):
    if not owner(message.from_user.id):
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or len(parts[0]) > 80 or not parts[0].replace("_", "").replace("-", "").isalnum():
        return await message.answer("Формат: <code>ключ количество</code>, например <code>golden_key 2</code>. Допустимы буквы, цифры, дефис и подчёркивание.")
    key = parts[0]
    try:
        delta = int(parts[1])
    except ValueError:
        return await message.answer("Количество должно быть целым числом.")
    if delta == 0 or abs(delta) > 10000:
        return await message.answer("Количество должно быть от -10000 до 10000, но не равно нулю.")
    data = await state.get_data()
    uid, kind = int(data.get("asset_uid") or 0), data.get("asset_kind")
    if not uid or kind not in {"item", "ticket", "luxury", "business", "house", "car"}:
        await state.clear()
        return await message.answer("Сессия истекла. Открой карточку игрока заново.")
    now = int(time.time())
    table = {"item": ("case_items", "item", "qty"), "ticket": ("case_tickets", "case_key", "qty")}
    try:
        await db.conn.execute("BEGIN IMMEDIATE")
        if kind in {"business", "house", "car"}:
            catalog_kind = {"business": "business", "house": "house", "car": "car"}[kind]
            async with db.conn.execute(
                "SELECT 1 FROM economy_catalog WHERE kind=? AND key=?", (catalog_kind, key)) as cur:
                catalog_row = await cur.fetchone()
            if not catalog_row:
                await db.conn.rollback()
                return await message.answer("Такого ключа нет в каталоге. Проверь написание или сначала добавь позицию в каталог.")
            if abs(delta) != 1:
                await db.conn.rollback()
                return await message.answer("Для бизнеса, дома и автомобиля допустимо только 1 или -1.")
            if kind == "business":
                async with db.conn.execute("SELECT level FROM businesses WHERE user_id=? AND business_key=?", (uid, key)) as cur:
                    existing = await cur.fetchone()
                before = 1 if existing else 0
                if delta > 0:
                    if existing:
                        await db.conn.rollback()
                        return await message.answer("У игрока уже есть этот бизнес.")
                    await db.conn.execute("INSERT INTO businesses(user_id,business_key,level,bought_at,last_claim) VALUES(?,?,1,?,0)", (uid, key, now))
                else:
                    cur = await db.conn.execute("DELETE FROM businesses WHERE user_id=? AND business_key=?", (uid, key))
                    if cur.rowcount != 1:
                        await db.conn.rollback()
                        return await message.answer("У игрока нет такого бизнеса.")
                after = 1 if delta > 0 else 0
            elif kind == "car":
                if delta > 0:
                    cur = await db.conn.execute("INSERT OR IGNORE INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)", (uid, key, now))
                    if cur.rowcount != 1:
                        await db.conn.rollback()
                        return await message.answer("У игрока уже есть этот автомобиль.")
                    before, after = 0, 1
                else:
                    cur = await db.conn.execute("DELETE FROM owned_cars WHERE user_id=? AND car_key=?", (uid, key))
                    if cur.rowcount != 1:
                        await db.conn.rollback()
                        return await message.answer("У игрока нет такого автомобиля.")
                    before, after = 1, 0
            else:
                async with db.conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?", (uid,)) as cur:
                    existing = await cur.fetchone()
                before = 1 if existing and existing["house_key"] == key else 0
                if delta > 0:
                    if existing:
                        await db.conn.rollback()
                        return await message.answer("У игрока уже есть недвижимость. Сначала убери текущий дом.")
                    await db.conn.execute("INSERT INTO owned_houses(user_id,house_key,bought_at) VALUES(?,?,?)", (uid, key, now))
                    after = 1
                else:
                    cur = await db.conn.execute("DELETE FROM owned_houses WHERE user_id=? AND house_key=?", (uid, key))
                    if cur.rowcount != 1:
                        await db.conn.rollback()
                        return await message.answer("У игрока нет такого дома.")
                    after = 0
            asset = f"{kind}:{key}"
        elif kind == "luxury":
            if abs(delta) != 1:
                await db.conn.rollback()
                return await message.answer("Для премиум-предмета допустимо только 1 или -1.")
            if delta > 0:
                async with db.conn.execute("SELECT 1 FROM luxury WHERE user_id=? AND item_key=?", (uid, key)) as cur:
                    exists = await cur.fetchone()
                if exists:
                    await db.conn.rollback()
                    return await message.answer("У игрока уже есть этот премиум-предмет.")
                await db.conn.execute("INSERT INTO luxury(user_id,item_key,bought_at) VALUES(?,?,?)", (uid, key, now))
            else:
                cur = await db.conn.execute("DELETE FROM luxury WHERE user_id=? AND item_key=?", (uid, key))
                if cur.rowcount != 1:
                    await db.conn.rollback()
                    return await message.answer("У игрока нет такого премиум-предмета.")
            asset = "luxury:" + key
            before, after = (0, 1) if delta > 0 else (1, 0)
        else:
            table_name, key_col, qty_col = table[kind]
            async with db.conn.execute(f"SELECT {qty_col} FROM {table_name} WHERE user_id=? AND {key_col}=?", (uid, key)) as cur:
                row = await cur.fetchone()
            before = int(row[qty_col] or 0) if row else 0
            after = before + delta
            if after < 0:
                await db.conn.rollback()
                return await message.answer(f"Недостаточно актива. Текущее количество: {before}.")
            if after == 0:
                await db.conn.execute(f"DELETE FROM {table_name} WHERE user_id=? AND {key_col}=?", (uid, key))
            else:
                await db.conn.execute(f"INSERT INTO {table_name}(user_id,{key_col},{qty_col}) VALUES(?,?,?) ON CONFLICT(user_id,{key_col}) DO UPDATE SET {qty_col}=excluded.{qty_col}", (uid, key, after))
            asset = f"{kind}:{key}"
        await db.conn.execute("INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (message.from_user.id, uid, "admin_adjust", asset, delta, before, after, "Ручная корректировка владельцем", now))
        await db.conn.commit()
    except Exception:
        await db.conn.rollback()
        raise
    await db.log(message.from_user.id, "admin_asset_adjust", f"user={uid} asset={asset} delta={delta}")
    await state.clear()
    await message.answer(f"✅ Актив обновлён: игрок <code>{uid}</code>, <code>{esc(asset)}</code>, было {before}, стало {after}.", reply_markup=home_kb())


# --- Дополнительные административные инструменты этапа 5 ---
async def _ac_count(sql, params=()):
    async with db.conn.execute(sql, params) as cur:
        row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


@router.callback_query(F.data.startswith("ac:userpayments:"))
async def ac_user_payments(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        uid = int(cq.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return await cq.answer("Некорректный ID игрока", show_alert=True)
    async with db.conn.execute(
        "SELECT id,price_rub,method,status,created_at,decided_at,invoice_id FROM payments WHERE user_id=? ORDER BY id DESC LIMIT 15",
        (uid,)) as cur:
        rows = await cur.fetchall()
    lines = [f"💳 <b>Платежи игрока {uid}</b>"]
    for r in rows:
        created = time.strftime("%d.%m.%Y %H:%M", time.localtime(int(r["created_at"] or 0)))
        lines.append(f"\n#{r['id']} · {fmt_num(int(r['price_rub'] or 0))} ₽ · {esc(r['method'] or '—')} · <b>{esc(r['status'] or '—')}</b>\nСоздан: {created}")
        if r["invoice_id"]:
            lines.append(f"Invoice: <code>{esc(str(r['invoice_id'])[:80])}</code>")
    if not rows:
        lines.append("Платежей не найдено.")
    lines.append("\nСтатусы отображаются из базы. Ручное подтверждение без проверки платёжного провайдера запрещено.")
    await safe_edit(cq.message, "\n".join(lines), kb([
        [B(text="◀️ К активам игрока", callback_data=f"ac:assets:{uid}")],
        [B(text="◀️ В меню", callback_data="ac:home")],
    ]))
    await cq.answer()


@router.callback_query(F.data.startswith("ac:market_cancel:"))
async def ac_market_cancel_prompt(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        listing_id = int(cq.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return await cq.answer("Некорректный ID объявления", show_alert=True)
    async with db.conn.execute(
        "SELECT seller_id,asset_type,asset_key,price FROM marketplace WHERE id=? AND status='active'",
        (listing_id,)) as cur:
        row = await cur.fetchone()
    if not row:
        return await cq.answer("Активное объявление не найдено", show_alert=True)
    await safe_edit(cq.message,
        f"⚠️ Снять объявление #{listing_id}?\nПродавец: <code>{row['seller_id']}</code>\nАктив: {esc(row['asset_type'])}:{esc(row['asset_key'])}\nЦена: {fmt_num(int(row['price'] or 0))}\n\nАктив не передаётся и деньги не перемещаются.",
        kb([[B(text="Да, снять объявление", callback_data=f"ac:market_cancel_yes:{listing_id}")],
            [B(text="Отмена", callback_data="ac:market")]]))
    await cq.answer()


@router.callback_query(F.data.startswith("ac:market_cancel_yes:"))
async def ac_market_cancel_apply(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        listing_id = int(cq.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return await cq.answer("Некорректный ID объявления", show_alert=True)
    try:
        await db.conn.execute("BEGIN IMMEDIATE")
        async with db.conn.execute(
            "SELECT * FROM marketplace WHERE id=? AND status='active'", (listing_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            await db.conn.rollback()
            return await cq.answer("Объявление уже изменено или продано", show_alert=True)
        if 'escrowed' in row.keys() and int(row['escrowed'] or 0):
            uid, at, ak, qty = int(row['seller_id']), str(row['asset_type']), str(row['asset_key']), int(row['qty'])
            now = int(time.time())
            try:
                snapshot = json.loads(row['asset_snapshot'] or '{}')
            except (TypeError, ValueError, KeyError):
                snapshot = {}
            if at == 'car':
                await db.conn.execute("INSERT INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)", (uid, ak, int(snapshot.get('bought_at') or now)))
            elif at == 'house':
                async with db.conn.execute("SELECT 1 FROM owned_houses WHERE user_id=?", (uid,)) as cur:
                    if await cur.fetchone():
                        await db.conn.rollback()
                        return await cq.answer("У продавца уже есть дом; возврат отменён, объявление сохранено", show_alert=True)
                await db.conn.execute("INSERT INTO owned_houses(user_id,house_key,bought_at) VALUES(?,?,?)", (uid, ak, int(snapshot.get('bought_at') or now)))
            elif at == 'business':
                await db.conn.execute("INSERT INTO businesses(user_id,business_key,level,bought_at,last_claim) VALUES(?,?,?,?,?)", (uid, ak, int(snapshot.get('level') or 1), int(snapshot.get('bought_at') or now), int(snapshot.get('last_claim') or 0)))
            elif at == 'item':
                await db.conn.execute("INSERT OR IGNORE INTO case_items(user_id,item,qty) VALUES(?,?,0)", (uid, ak))
                await db.conn.execute("UPDATE case_items SET qty=qty+? WHERE user_id=? AND item=?", (qty, uid, ak))
            elif at == 'ticket':
                await db.conn.execute("INSERT OR IGNORE INTO case_tickets(user_id,case_key,qty) VALUES(?,?,0)", (uid, ak))
                await db.conn.execute("UPDATE case_tickets SET qty=qty+? WHERE user_id=? AND case_key=?", (qty, uid, ak))
            elif at == 'premium':
                await db.conn.execute("INSERT INTO luxury(user_id,item_key,bought_at) VALUES(?,?,?)", (uid, ak, int(snapshot.get('bought_at') or now)))
        cur = await db.conn.execute(
            "UPDATE marketplace SET status='cancelled' WHERE id=? AND status='active'", (listing_id,))
        if cur.rowcount != 1:
            await db.conn.rollback()
            return await cq.answer("Объявление уже изменено или продано", show_alert=True)
        await db.conn.commit()
    except Exception:
        await db.conn.rollback()
        raise
    await db.log(cq.from_user.id, "admin_market_cancel", f"listing={listing_id}")
    await ac_market(cq)


@router.callback_query(F.data.startswith("ac:clan:"))
async def ac_clan_detail(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        clan_id = int(cq.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return await cq.answer("Некорректный ID клана", show_alert=True)
    async with db.conn.execute(
        "SELECT id,name,chat_id,owner_id,treasury,created_at FROM clans WHERE id=?", (clan_id,)) as cur:
        clan = await cur.fetchone()
    if not clan:
        return await cq.answer("Клан не найден", show_alert=True)
    async with db.conn.execute(
        "SELECT user_id,role,joined_at FROM clan_members WHERE clan_id=? ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'deputy' THEN 1 WHEN 'officer' THEN 2 WHEN 'veteran' THEN 3 ELSE 4 END,joined_at LIMIT 30",
        (clan_id,)) as cur:
        members = await cur.fetchall()
    lines = [f"👑 <b>{esc(clan['name'])}</b> · #{clan_id}",
             f"Владелец: <code>{clan['owner_id']}</code>",
             f"Казна: <b>{fmt_num(int(clan['treasury'] or 0))}</b>",
             f"Chat ID: <code>{clan['chat_id']}</code>", "", "<b>Участники:</b>"]
    lines.extend([f"• <code>{m['user_id']}</code> — {esc(m['role'])}" for m in members] or ["Участников нет."])
    await safe_edit(cq.message, "\n".join(lines), kb([[B(text="◀️ К списку кланов", callback_data="ac:clans")]]))
    await cq.answer()

# --- Дополнительные разделы админки: турниры, промокоды, VIP-заказы, обмены, сезон ---
@router.callback_query(F.data == "ac:tournaments")
async def ac_tournaments(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    async with db.conn.execute("SELECT id,chat_id,creator,fee,status,ends_at,created_at FROM tournaments ORDER BY id DESC LIMIT 15") as cur:
        rows = await cur.fetchall()
    lines = ["🏆 <b>Турниры</b>"]
    buttons = []
    for r in rows:
        count = await _ac_count("SELECT COUNT(*) FROM tournament_players WHERE tid=?", (r["id"],))
        ends = time.strftime("%d.%m.%Y %H:%M", time.localtime(int(r["ends_at"] or 0))) if r["ends_at"] else "не задано"
        lines.append(f"\n#{r['id']} · {esc(r['status'])} · участников {count}\nВзнос: {fmt_num(int(r['fee'] or 0))} · чат <code>{r['chat_id']}</code>\nОкончание: {ends}")
        buttons.append([B(text=f"Участники турнира #{r['id']} ({count})", callback_data=f"ac:tourney:{r['id']}")])
    if not rows:
        lines.append("Турниров пока нет.")
    lines.append("\nЗдесь показан текущий статус. Управление ходом турнира остаётся в существующем игровом обработчике, чтобы не обходить расчёт результатов и наград.")
    buttons.append([B(text="◀️ Назад", callback_data="ac:home")])
    await safe_edit(cq.message, "\n".join(lines), kb(buttons))
    await cq.answer()


@router.callback_query(F.data.startswith("ac:tourney:"))
async def ac_tourney_detail(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    try:
        tid = int(cq.data.rsplit(":", 1)[1])
    except ValueError:
        return await cq.answer("Некорректный ID", show_alert=True)
    async with db.conn.execute("SELECT id,chat_id,creator,fee,status,ends_at,created_at FROM tournaments WHERE id=?", (tid,)) as cur:
        tour = await cur.fetchone()
    if not tour:
        return await cq.answer("Турнир не найден", show_alert=True)
    async with db.conn.execute("SELECT user_id,name,joined_at FROM tournament_players WHERE tid=? ORDER BY joined_at LIMIT 40", (tid,)) as cur:
        players = await cur.fetchall()
    lines = [f"🏆 <b>Турнир #{tid}</b>", f"Статус: {esc(tour['status'])}", f"Создатель: <code>{tour['creator']}</code>", f"Чат: <code>{tour['chat_id']}</code>", f"Взнос: {fmt_num(int(tour['fee'] or 0))}", "", "<b>Участники:</b>"]
    lines.extend([f"• <code>{p['user_id']}</code> — {esc(p['name'] or '—')}" for p in players] or ["Участников нет."])
    await safe_edit(cq.message, "\n".join(lines), kb([[B(text="◀️ К турнирам", callback_data="ac:tournaments")]]))
    await cq.answer()


@router.callback_query(F.data == "ac:promos")
async def ac_promos(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    async with db.conn.execute("SELECT code,kind,amount,max_uses,used,created_at FROM promos ORDER BY created_at DESC LIMIT 20") as cur:
        rows = await cur.fetchall()
    lines = ["🎟 <b>Промокоды</b>"]
    for r in rows:
        limit = "без лимита" if int(r["max_uses"] or 0) <= 0 else str(r["max_uses"])
        lines.append(f"\n<code>{esc(r['code'])}</code> · {esc(r['kind'])} · {fmt_num(int(r['amount'] or 0))}\nИспользовано: {r['used']} / {limit}")
    if not rows:
        lines.append("Промокодов пока нет.")
    lines.append("\nРаздел показывает данные действующей системы промокодов. Выдача и применение кодов остаются в штатной логике, чтобы не создавать несовместимые записи.")
    await safe_edit(cq.message, "\n".join(lines), kb([[B(text="◀️ Назад", callback_data="ac:home")]]))
    await cq.answer()


@router.callback_query(F.data == "ac:viporders")
async def ac_viporders(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    async with db.conn.execute("SELECT id,user_id,days,coins,status,created_at,completed_at FROM vip_orders ORDER BY id DESC LIMIT 20") as cur:
        rows = await cur.fetchall()
    lines = ["👑 <b>Заказы VIP за игровые монеты</b>"]
    for r in rows:
        created = time.strftime("%d.%m %H:%M", time.localtime(int(r["created_at"] or 0)))
        lines.append(f"\n#{r['id']} · игрок <code>{r['user_id']}</code> · {r['days']} дн.\nЦена: {fmt_num(int(r['coins'] or 0))} монет · {esc(r['status'])} · {created}")
    if not rows:
        lines.append("VIP-заказов пока нет.")
    lines.append("\nСтатусы отображаются без ручного подтверждения: завершение заказа выполняется существующей логикой покупки и продления VIP.")
    await safe_edit(cq.message, "\n".join(lines), kb([[B(text="◀️ Назад", callback_data="ac:home")]]))
    await cq.answer()


@router.callback_query(F.data == "ac:trades")
async def ac_trades(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    async with db.conn.execute("SELECT id,sender_id,target_id,asset_type,asset_key,status,created_at FROM asset_trade_offers ORDER BY id DESC LIMIT 20") as cur:
        rows = await cur.fetchall()
    lines = ["🤝 <b>Обмены игровыми активами</b>"]
    for r in rows:
        lines.append(f"\n#{r['id']} · {esc(r['status'])}\n<code>{r['sender_id']}</code> → <code>{r['target_id']}</code>\n{esc(r['asset_type'])}: <code>{esc(r['asset_key'])}</code>")
    if not rows:
        lines.append("Предложений обмена пока нет.")
    lines.append("\nОбмены разрешаются только штатным обработчиком с проверкой получателя и подтверждений сторон.")
    await safe_edit(cq.message, "\n".join(lines), kb([[B(text="◀️ Назад", callback_data="ac:home")]]))
    await cq.answer()


@router.callback_query(F.data == "ac:season")
async def ac_season(cq: CallbackQuery):
    if not owner(cq.from_user.id):
        return await cq.answer("Нет доступа", show_alert=True)
    stats = {}
    for label, sql in (
        ("Участники сезонного пропуска", "SELECT COUNT(*) FROM season_pass"),
        ("Полученные награды пропуска", "SELECT COUNT(*) FROM season_claims"),
        ("Архив сезонных результатов", "SELECT COUNT(*) FROM season_archive"),
        ("Выданные одноразовые награды", "SELECT COUNT(*) FROM reward_claims"),
        ("Активные цели игроков", "SELECT COUNT(*) FROM player_goals WHERE status='active'"),
    ):
        try:
            stats[label] = await _ac_count(sql)
        except Exception:
            stats[label] = None
    lines = ["🌟 <b>Сезон, пропуск и награды</b>"]
    lines.extend([f"• {label}: {value if value is not None else 'таблица ещё не создана'}" for label, value in stats.items()])
    lines.append("\nРаздел информационный: не выдаёт награды повторно и не меняет сезонные очки. Защита от повторного получения остаётся в штатных уникальных ключах базы.")
    await safe_edit(cq.message, "\n".join(lines), kb([[B(text="◀️ Назад", callback_data="ac:home")]]))
    await cq.answer()
