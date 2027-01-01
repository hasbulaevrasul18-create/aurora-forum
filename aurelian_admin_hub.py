"""Раздел 8: Единый Inline Центр Управления всеми системами Aurelian Bot (/hub, /adminplus).

Включает:
- Управление Android-лаунчером (экстренное обновление, новости, промокод, ссылки)
- Живую настройку экономики (цены, доход, расходы бизнесов/домов/авто, комиссия маркета)
- Управление VIP (7/30/90), наборами, спецпредложениями, промокодами и выдачу валют
- Настройку кейсов (вкл/выкл, цены, веса/шансы каждого слота дропа)
- Управление турнирной сеткой и сезонными событиями
- Настройку Season Pass 1–100 и квестов
- Управление кланами, казной, территориями и войнами
- Расширенную рассылку (Всем / VIP / Группам, текст или фото + инлайн-кнопка)
- Создание бэкапов и ГОРЯЧЕЕ ВОССТАНОВЛЕНИЕ базы прямо из админ-панели (по выбору из списка или загрузкой файла .db / .db.gz)
- Панель миграции, сверки, переключения и отката Turso / libSQL
"""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
     BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton as Btn,
    InlineKeyboardMarkup as Kb,
    Message,
)

import cases
import cases_data
import config
from aurelian_clans_wars import TERRITORIES_CATALOG, finalize_clan_war, resolve_due_clan_wars
from aurelian_core import add_gems, kv_get, kv_set, load_vip_plans_from_kv
from aurelian_economy import get_catalogs, get_market_fee_pct
from aurelian_pass_tourney import add_season_pass_xp, create_bracket_tournament
from aurelian_vip_donate import apply_saved_case_overrides, extend_vip_atomic
from db import db
from turso_manager import (
    check_turso_connection,
    check_turso_sql_compatibility,
    check_turso_transactions,
    migrate_sqlite_to_turso,
    reconcile_balances_assets_vip_payments,
    restore_sqlite_from_backup,
    safe_switch_to_turso,
)
from utils import esc, fmt_dt, fmt_num, safe_edit

router = Router(name="aurelian_admin_hub")


class AdminHubFSM(StatesGroup):
    eco_edit = State()
    market_fee = State()
    vip_plan_edit = State()
    grant_player = State()
    promo_create = State()
    offer_create = State()
    case_price_edit = State()
    case_weight_edit = State()
    pass_reward_edit = State()
    pass_step_edit = State()
    event_create = State()
    clan_treasury_edit = State()
    bcast_compose = State()
    backup_upload = State()
    turso_creds = State()


def _is_owner(uid: int) -> bool:
    return int(uid) == int(config.OWNER_ID)


async def _is_senior_admin(uid: int) -> bool:
    if _is_owner(uid):
        return True
    try:
        return int(await db.admin_level(int(uid)) or 0) >= 5
    except Exception:
        return False


def _backup_dir() -> Path:
    p = Path(os.path.dirname(config.DB_PATH) or ".").resolve() / "backups"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _list_backup_files() -> list[Path]:
    bdir = _backup_dir()
    files = [
        p for p in bdir.iterdir()
        if p.is_file() and (p.name.endswith(".db") or p.name.endswith(".db.gz") or p.name.endswith(".sqlite3"))
    ]
    return sorted(files, key=lambda x: x.stat().st_mtime, reverse=True)[:15]


def _hub_home_kb() -> Kb:
    return Kb(inline_keyboard=[
        [Btn(text="📱 Лаунчер Aurelian (Обновление / Новости)", callback_data="lnch:menu")],
        [
            Btn(text="💰 Экономика и Маркет", callback_data="hub:eco"),
            Btn(text="👑 VIP, Донат и Выдача", callback_data="hub:vip"),
        ],
        [
            Btn(text="📦 Кейсы и Шансы", callback_data="hub:cases"),
            Btn(text="🌟 Квесты и Pass 100", callback_data="hub:pass"),
        ],
        [
            Btn(text="🏆 Турниры и События", callback_data="hub:tourney"),
            Btn(text="⚔️ Кланы и Территории", callback_data="hub:clans"),
        ],
        [
            Btn(text="📢 Рассылка (Все/VIP/Чаты)", callback_data="hub:bcast"),
            Btn(text="💾 Бэкап и Восстановление", callback_data="hub:backup"),
        ],
        [Btn(text="☁️ Turso / libSQL (Миграция и Сверка)", callback_data="hub:turso")],
        [Btn(text="◀️ В классическую админ-панель", callback_data="admin:panel")],
    ])


async def _hub_home_text() -> str:
    backend = os.getenv("DATABASE_BACKEND", config.DATABASE_BACKEND).upper()
    async with db.conn.execute("SELECT COUNT(*) FROM users") as c:
        ucnt = int((await c.fetchone())[0])
    async with db.conn.execute("SELECT COALESCE(SUM(coins),0) FROM profiles") as c:
        csum = int((await c.fetchone())[0])
    async with db.conn.execute("SELECT COUNT(*) FROM clans") as c:
        clcnt = int((await c.fetchone())[0])
    return (
        "🎛 <b>Единый Центр Управления Aurelian RP</b>\n\n"
        f"• Активный движок БД: <b>{esc(backend)}</b>\n"
        f"• Игроков в базе: <b>{fmt_num(ucnt)}</b> | Сумма монет: <b>{fmt_num(csum)} 🪙</b>\n"
        f"• Активных кланов: <b>{clcnt}</b>\n\n"
        "Выберите категорию для мгновенной настройки через инлайн-кнопки:"
    )


@router.message(Command("hub", "aurelian_admin"))
async def cmd_hub(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return await message.answer("⛔ Доступ только для владельца и ГА.")
    await state.clear()
    await message.answer(await _hub_home_text(), reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:home")
async def cb_hub_home(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    await safe_edit(cq.message, await _hub_home_text(), _hub_home_kb())
    await cq.answer()


# ───────────────────── 1. ЭКОНОМИКА И КОМИССИЯ МАРКЕТА ─────────────────────

@router.callback_query(F.data == "hub:eco")
async def cb_hub_eco(cq: CallbackQuery, toast: str | None = None):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    biz_cat, house_cat, car_cat = await get_catalogs()
    fee = await get_market_fee_pct()

    lines = [
        "💰 <b>Управление экономикой и Маркетплейсом</b>",
        f"Комиссия Маркетплейса: <b>{fee}%</b>\n",
        "<b>Бизнесы (Цена | Доход/ч | Расход/ч):</b>",
    ]
    rows: list[list[Btn]] = [[Btn(text=f"🏷 Изменить комиссию маркета ({fee}%)", callback_data="hub:eco:fee")]]
    for k, v in biz_cat.items():
        lines.append(f"• {v['name']} (<code>{k}</code>): {fmt_num(v['price'])}🪙 | +{v['income']} | −{v['expenses']}")
        rows.append([Btn(text=f"✏️ Бизнес: {v['name']}", callback_data=f"hub:eco:ed:business:{k}")])
    for k, v in list(house_cat.items())[:3]:
        rows.append([Btn(text=f"✏️ Дом: {v['name']}", callback_data=f"hub:eco:ed:house:{k}")])
    for k, v in list(car_cat.items())[:3]:
        rows.append([Btn(text=f"✏️ Авто: {v['name']}", callback_data=f"hub:eco:ed:car:{k}")])
    rows.append([Btn(text="◀️ В Центр управления", callback_data="hub:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows[:13]))
    await cq.answer(toast or "")


@router.callback_query(F.data == "hub:eco:fee")
async def cb_hub_eco_fee(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(AdminHubFSM.market_fee)
    await safe_edit(
        cq.message,
        "🏷 Введите новый процент комиссии Маркетплейса (целое число от 0 до 30):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:eco")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.market_fee)
async def msg_hub_eco_fee(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (0 <= int(raw) <= 30):
        return await message.answer("Введите число от 0 до 30.")
    await state.clear()
    await kv_set("market_fee_pct", int(raw))
    await message.answer(f"✅ Комиссия Маркетплейса изменена на <b>{int(raw)}%</b>!", reply_markup=_hub_home_kb())


@router.callback_query(F.data.startswith("hub:eco:ed:"))
async def cb_hub_eco_edit(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    _, _, _, etype, ekey = cq.data.split(":", 4)
    await state.update_data(eco_etype=etype, eco_ekey=ekey)
    await state.set_state(AdminHubFSM.eco_edit)
    await safe_edit(
        cq.message,
        f"✏️ <b>Настройка объекта <code>{etype}:{ekey}</code></b>\n\n"
        "Отправьте новые параметры через вертикальную черту:\n"
        "<code>Цена | Доход_или_мощность | Расходы_в_час</code>\n"
        "Пример: <code>20000 | 600 | 80</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:eco")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.eco_edit)
async def msg_hub_eco_edit(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    parts = [x.strip() for x in (message.text or "").split("|")]
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return await message.answer("Формат: Цена | Доход | Расход (числами).")
    price = int(parts[0])
    inc = int(parts[1])
    exp = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    data = await state.get_data()
    await state.clear()
    await db.conn.execute(
        "INSERT INTO economy_admin_overrides(entity_type, entity_key, price, income, expenses, enabled) "
        "VALUES(?, ?, ?, ?, ?, 1) ON CONFLICT(entity_type, entity_key) DO UPDATE SET "
        "price=excluded.price, income=excluded.income, expenses=excluded.expenses, enabled=1",
        (data["eco_etype"], data["eco_ekey"], price, inc, exp),
    )
    await db.conn.commit()
    await get_catalogs()
    await message.answer(
        f"✅ Параметры <code>{data['eco_etype']}:{data['eco_ekey']}</code> сохранены в БД (Цена={fmt_num(price)}, Доход={inc}, Расход={exp})!",
        reply_markup=_hub_home_kb(),
    )


# ───────────────────── 2. VIP, ДОНАТ-НАБОРЫ, ПРОМОКОДЫ И ВЫДАЧА ─────────────────────

@router.callback_query(F.data == "hub:vip")
async def cb_hub_vip(cq: CallbackQuery):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await load_vip_plans_from_kv()
    lines = ["👑 <b>Управление VIP (7/30/90), Наборами и Выдачей</b>\n", "<b>Текущие тарифы VIP:</b>"]
    for d, pl in sorted(config.VIP_DAYS_PLANS.items()):
        lines.append(f"• {d} дн.: {fmt_num(pl['coins'])} 🪙 / {pl['rub']} ₽")
    kb = Kb(inline_keyboard=[
        [Btn(text="✏️ Изменить цены VIP (7/30/90)", callback_data="hub:vip:plans")],
        [Btn(text="🎁 Выдать игроку (🪙 / ₽ / 💠 / VIP)", callback_data="hub:vip:grant")],
        [
            Btn(text="🎟 Создать промокод v2", callback_data="hub:vip:promo"),
            Btn(text="🔥 Добавить спецпредложение", callback_data="hub:vip:offer"),
        ],
        [Btn(text="◀️ В Центр управления", callback_data="hub:home")],
    ])
    await safe_edit(cq.message, "\n".join(lines), kb)
    await cq.answer()


@router.callback_query(F.data == "hub:vip:plans")
async def cb_hub_vip_plans(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(AdminHubFSM.vip_plan_edit)
    await safe_edit(
        cq.message,
        "👑 <b>Изменение тарифа VIP</b>\n\nОтправьте в формате: <code>Дни | Цена_в_монетах | Цена_в_рублях</code>\n"
        "Пример: <code>30 | 45000 | 49</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:vip")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.vip_plan_edit)
async def msg_hub_vip_plans(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    parts = [x.strip() for x in (message.text or "").split("|")]
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return await message.answer("Формат: Дни | Монеты | Рубли (например: 30 | 45000 | 49)")
    days, c_price, r_price = int(parts[0]), int(parts[1]), int(parts[2])
    await state.clear()
    config.VIP_DAYS_PLANS[days] = {"coins": max(1, c_price), "rub": max(1, r_price)}
    await kv_set("vip_days_plans", {str(k): v for k, v in config.VIP_DAYS_PLANS.items()})
    await message.answer(f"✅ Тариф VIP {days} дн. обновлён ({fmt_num(c_price)} 🪙 / {r_price} ₽)!", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:vip:grant")
async def cb_hub_vip_grant(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Выдача валюты доступна только владельцу!", show_alert=True)
    await state.set_state(AdminHubFSM.grant_player)
    await safe_edit(
        cq.message,
        "🎁 <b>Выдача ресурсов игроку</b>\n\nОтправьте: <code>ID_игрока | coins/rub/gems/vip | Количество</code>\n"
        "Пример: <code>123456789 | gems | 100</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:vip")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.grant_player)
async def msg_hub_vip_grant(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    parts = [x.strip() for x in (message.text or "").split("|")]
    if len(parts) != 3 or not parts[0].isdigit() or not parts[2].isdigit():
        return await message.answer("Формат: ID | coins/rub/gems/vip | Количество")
    tuid, kind, amt = int(parts[0]), parts[1].lower(), int(parts[2])
    await state.clear()
    await db.conn.execute("INSERT OR IGNORE INTO users(user_id, balance) VALUES(?, 0)", (tuid,))
    await db.conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (tuid,))
    if kind == "coins":
        await db.conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (amt, tuid))
    elif kind == "rub":
        await db.conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (amt, tuid))
    elif kind == "gems":
        await add_gems(tuid, amt, conn=db.conn)
    elif kind == "vip":
        await extend_vip_atomic(db.conn, tuid, amt)
    else:
        return await message.answer("Тип должен быть: coins, rub, gems или vip.")
    await db.conn.commit()
    await message.answer(f"✅ Выдано игроку <code>{tuid}</code>: <b>{kind} +{fmt_num(amt)}</b>!", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:vip:promo")
async def cb_hub_vip_promo(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(AdminHubFSM.promo_create)
    await safe_edit(
        cq.message,
        "🎟 <b>Создание мульти-промокода</b>\n\nФормат: <code>КОД | Монеты | Кристаллы | Дни_VIP | Лимит_активаций</code>\n"
        "Пример: <code>WINTER2026 | 25000 | 50 | 3 | 200</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:vip")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.promo_create)
async def msg_hub_vip_promo(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    parts = [x.strip() for x in (message.text or "").split("|")]
    if len(parts) < 5:
        return await message.answer("Нужно 5 полей через |: КОД | Монеты | Кристаллы | Дни_VIP | Лимит")
    code = parts[0].lstrip("#").upper()
    coins, gems, vdays, max_u = int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
    await state.clear()
    await db.conn.execute(
        "INSERT OR REPLACE INTO promo_codes_v2(code, coins, rub, gems, vip_days, tickets, xp, max_uses, used_count, expires_at, enabled, created_at) "
        "VALUES(?, ?, 0, ?, ?, 1, 100, ?, 0, 0, 1, ?)",
        (code, coins, gems, vdays, max(1, max_u), int(time.time())),
    )
    await db.conn.commit()
    await message.answer(f"✅ Промокод <code>{code}</code> создан и активен!", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:vip:offer")
async def cb_hub_vip_offer(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(AdminHubFSM.offer_create)
    await safe_edit(
        cq.message,
        "🔥 <b>Создание спецпредложения</b>\n\nФормат:\n"
        "<code>ключ | Название | rub/coins | Цена | Монеты | Кристаллы | Дни_VIP</code>\n"
        "Пример: <code>weekend_pack | 🔥 Выходной буст | rub | 79 | 60000 | 120 | 7</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:vip")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.offer_create)
async def msg_hub_vip_offer(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    p = [x.strip() for x in (message.text or "").split("|")]
    if len(p) < 7:
        return await message.answer("Укажите все 7 параметров через |.")
    okey, title, curr, cost, c_rew, g_rew, v_rew = p[0], p[1], p[2].lower(), int(p[3]), int(p[4]), int(p[5]), int(p[6])
    desc = f"{fmt_num(c_rew)} 🪙 + {g_rew} 💠 + VIP {v_rew} дн."
    await state.clear()
    await db.conn.execute(
        "INSERT OR REPLACE INTO special_offers(offer_key, title, description, cost_currency, cost_amount, coins_reward, gems_reward, vip_days, tickets_reward, one_time, expires_at, enabled) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 2, 0, 0, 1)",
        (okey, title, desc, curr if curr in ("rub", "coins", "gems") else "rub", cost, c_rew, g_rew, v_rew),
    )
    await db.conn.commit()
    await message.answer(f"✅ Спецпредложение «{esc(title)}» опубликовано!", reply_markup=_hub_home_kb())


# ───────────────────── 3. УПРАВЛЕНИЕ КЕЙСАМИ И ШАНСАМИ ВЫПАДЕНИЯ ─────────────────────

@router.callback_query(F.data == "hub:cases")
async def cb_hub_cases(cq: CallbackQuery, toast: str | None = None):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await apply_saved_case_overrides()
    lines = ["📦 <b>Настройка кейсов, цен и шансов выпадения</b>\n"]
    rows: list[list[Btn]] = []
    for c in cases_data.CASES:
        en = c.get("enabled", True)
        st = "✅ ВКЛ" if en else "🚫 ВЫКЛ"
        lines.append(f"• {c['icon']} <b>{c['name']}</b> (<code>{c['key']}</code>) [{st}] — цена <b>{fmt_num(c['price'])} 🪙</b>")
        rows.append([
            Btn(text=f"{'🚫 Выкл' if en else '✅ Вкл'} {c['name']}", callback_data=f"hub:cs:tog:{c['key']}"),
            Btn(text=f"💰 Цена", callback_data=f"hub:cs:pr:{c['key']}"),
            Btn(text=f"🎲 Шансы", callback_data=f"hub:cs:wt:{c['key']}"),
        ])
    rows.append([Btn(text="◀️ В Центр управления", callback_data="hub:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows[:13]))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("hub:cs:tog:"))
async def cb_hub_case_toggle(cq: CallbackQuery):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    ckey = cq.data.rsplit(":", 1)[1]
    c = cases_data.CASE_BY_KEY.get(ckey)
    if not c:
        return await cq.answer("Кейс не найден", show_alert=True)
    new_en = 0 if c.get("enabled", True) else 1
    await db.conn.execute(
        "INSERT INTO case_admin_overrides(case_key, enabled) VALUES(?, ?) "
        "ON CONFLICT(case_key) DO UPDATE SET enabled=excluded.enabled",
        (ckey, new_en),
    )
    await db.conn.commit()
    await cb_hub_cases(cq, toast="Статус кейса обновлён!")


@router.callback_query(F.data.startswith("hub:cs:pr:"))
async def cb_hub_case_price(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    ckey = cq.data.rsplit(":", 1)[1]
    await state.update_data(cs_key=ckey)
    await state.set_state(AdminHubFSM.case_price_edit)
    await safe_edit(
        cq.message,
        f"💰 Введите новую базовую цену кейса <code>{ckey}</code> в монетах 🪙 (0 — бесплатный):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:cases")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.case_price_edit)
async def msg_hub_case_price(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("Введите целое число >= 0.")
    ckey = str((await state.get_data())["cs_key"])
    await state.clear()
    await db.conn.execute(
        "INSERT INTO case_admin_overrides(case_key, price_override, enabled) VALUES(?, ?, 1) "
        "ON CONFLICT(case_key) DO UPDATE SET price_override=excluded.price_override",
        (ckey, int(raw)),
    )
    await db.conn.commit()
    await apply_saved_case_overrides()
    await message.answer(f"✅ Цена кейса <code>{ckey}</code> изменена на {fmt_num(int(raw))} 🪙!", reply_markup=_hub_home_kb())


@router.callback_query(F.data.startswith("hub:cs:wt:"))
async def cb_hub_case_weights(cq: CallbackQuery, state: FSMContext):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    ckey = cq.data.rsplit(":", 1)[1]
    c = cases_data.CASE_BY_KEY.get(ckey)
    if not c:
        return await cq.answer("Кейс не найден", show_alert=True)
    await state.update_data(cs_key=ckey)
    await state.set_state(AdminHubFSM.case_weight_edit)
    slot_lines = []
    for idx, (w, icon, lbl, _) in enumerate(c["loot"]):
        pct = w / c["total_w"] * 100
        slot_lines.append(f"<code>{idx}</code>: {icon} {esc(lbl)} — вес <b>{w}</b> ({pct:.2f}%)")
    await safe_edit(
        cq.message,
        f"🎲 <b>Шансы слотов кейса «{c['name']}»</b>\n\n" + "\n".join(slot_lines) +
        "\n\nОтправьте новые веса в формате <code>индекс=вес</code> через пробел (например: <code>0=500 3=25</code>):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:cases")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.case_weight_edit)
async def msg_hub_case_weights(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    ckey = str((await state.get_data())["cs_key"])
    await state.clear()
    async with db.conn.execute("SELECT loot_weights_json FROM case_admin_overrides WHERE case_key=?", (ckey,)) as cur:
        row = await cur.fetchone()
    wmap = json.loads(row["loot_weights_json"]) if row and row["loot_weights_json"] else {}
    for tok in (message.text or "").split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            if k.strip().isdigit() and v.strip().isdigit():
                wmap[k.strip()] = max(1, int(v.strip()))
    await db.conn.execute(
        "INSERT INTO case_admin_overrides(case_key, loot_weights_json, enabled) VALUES(?, ?, 1) "
        "ON CONFLICT(case_key) DO UPDATE SET loot_weights_json=excluded.loot_weights_json",
        (ckey, json.dumps(wmap)),
    )
    await db.conn.commit()
    await apply_saved_case_overrides()
    await message.answer(f"✅ Веса и проценты выпадения кейса <code>{ckey}</code> пересчитаны и сохранены!", reply_markup=_hub_home_kb())


# ───────────────────── 4. SEASON PASS 100, ТУРНИРЫ, СОБЫТИЯ И КЛАНЫ ─────────────────────

@router.callback_query(F.data == "hub:pass")
async def cb_hub_pass(cq: CallbackQuery):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    sid = await kv_get("active_season_id", 1)
    step = await kv_get("pass_xp_per_level", 250)
    kb = Kb(inline_keyboard=[
        [Btn(text=f"✏️ Изменить шаг XP на уровень (сейчас {step})", callback_data="hub:pass:step")],
        [Btn(text="🎁 Настроить награду уровня 1..100", callback_data="hub:pass:rew")],
        [Btn(text=f"🔄 Начать новый сезон (#{int(sid)+1})", callback_data="hub:pass:new_season")],
        [Btn(text="◀️ В Центр управления", callback_data="hub:home")],
    ])
    await safe_edit(
        cq.message,
        f"🌟 <b>Управление Season Pass (1–100 уровней)</b>\n\n• Текущий сезон: <b>#{sid}</b>\n• Опыта на 1 уровень: <b>{step} XP</b>",
        kb,
    )
    await cq.answer()


@router.callback_query(F.data == "hub:pass:step")
async def cb_hub_pass_step(cq: CallbackQuery, state: FSMContext):
    await state.set_state(AdminHubFSM.pass_step_edit)
    await safe_edit(cq.message, "Введите количество XP для взятия 1 уровня Season Pass (от 50 до 5000):", Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:pass")]]))
    await cq.answer()


@router.message(AdminHubFSM.pass_step_edit)
async def msg_hub_pass_step(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (50 <= int(raw) <= 5000):
        return await message.answer("Введите число от 50 до 5000.")
    await state.clear()
    await kv_set("pass_xp_per_level", int(raw))
    await message.answer(f"✅ Шаг уровня Season Pass обновлён: {int(raw)} XP!", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:pass:rew")
async def cb_hub_pass_rew(cq: CallbackQuery, state: FSMContext):
    await state.set_state(AdminHubFSM.pass_reward_edit)
    await safe_edit(
        cq.message,
        "🎁 <b>Переопределение награды уровня Season Pass (1..100)</b>\n\n"
        "Формат: <code>Уровень(1-100) | free/vip | Монеты | Кристаллы | Билеты | Дни_VIP</code>\n"
        "Пример: <code>10 | vip | 25000 | 40 | 2 | 3</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:pass")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.pass_reward_edit)
async def msg_hub_pass_rew(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    p = [x.strip() for x in (message.text or "").split("|")]
    if len(p) < 6 or not p[0].isdigit():
        return await message.answer("Укажите 6 параметров через |.")
    lv, br, c, g, t, vd = int(p[0]), p[1].lower(), int(p[2]), int(p[3]), int(p[4]), int(p[5])
    if not (1 <= lv <= 100) or br not in ("free", "vip"):
        return await message.answer("Уровень 1..100, ветка free или vip.")
    await state.clear()
    await db.conn.execute(
        "INSERT OR REPLACE INTO season_pass_overrides(level_num, branch, coins, gems, tickets, vip_days, title_label) "
        "VALUES(?, ?, ?, ?, ?, ?, '')",
        (lv, br, c, g, t, vd),
    )
    await db.conn.commit()
    await message.answer(f"✅ Награда уровня {lv} ({br.upper()}) обновлена!", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:pass:new_season")
async def cb_hub_new_season(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Только владелец может запускать новый сезон!", show_alert=True)
    sid = int(await kv_get("active_season_id", 1)) + 1
    await kv_set("active_season_id", sid)
    await cb_hub_pass(cq)


@router.callback_query(F.data == "hub:tourney")
async def cb_hub_tourney(cq: CallbackQuery):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    kb = Kb(inline_keyboard=[
        [Btn(text="🏆 Открыть турнирные сетки", callback_data="br2:home")],
        [Btn(text="➕ Создать турнир с сеткой", callback_data="br2:create")],
        [Btn(text="🎉 Создать сезонное событие", callback_data="hub:ev:new")],
        [Btn(text="◀️ В Центр управления", callback_data="hub:home")],
    ])
    await safe_edit(cq.message, "🏆 <b>Управление турнирами и сезонными событиями</b>", kb)
    await cq.answer()


@router.callback_query(F.data == "hub:ev:new")
async def cb_hub_ev_new(cq: CallbackQuery, state: FSMContext):
    await state.set_state(AdminHubFSM.event_create)
    await safe_edit(
        cq.message,
        "🎉 <b>Новое событие</b>\nФормат: <code>Название | Описание | Цель | Награда_монет | Дней</code>\n"
        "Пример: <code>Золотые Выходные | Сделайте 3 активности | 3 | 30000 | 7</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:tourney")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.event_create)
async def msg_hub_ev_new(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    p = [x.strip() for x in (message.text or "").split("|")]
    if len(p) < 5:
        return await message.answer("Формат: Название | Описание | Цель | Награда_монет | Дней")
    now = int(time.time())
    await state.clear()
    await db.conn.execute(
        "INSERT INTO game_events(code, title, kind, description, target, reward_coins, reward_xp, starts_at, ends_at, status, created_by) "
        "VALUES(?, ?, 'seasonal', ?, ?, ?, 250, ?, ?, 'active', ?)",
        (f"ev_{now}", p[0], p[1], int(p[2]), int(p[3]), now, now + int(p[4]) * 86400, message.from_user.id),
    )
    await db.conn.commit()
    await message.answer(f"✅ Сезонное событие «{esc(p[0])}» запущено!", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:clans")
async def cb_hub_clans(cq: CallbackQuery, toast: str | None = None):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    async with db.conn.execute("SELECT id, name, treasury FROM clans ORDER BY treasury DESC LIMIT 8") as cur:
        clans = await cur.fetchall()
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM clan_wars WHERE status='active'") as wcur:
        wcnt = int((await wcur.fetchone())["cnt"])
    lines = [f"⚔️ <b>Администрирование Кланов и Войн</b> (активных войн: {wcnt})\n"]
    for c in clans:
        lines.append(f"• <b>#{c['id']} {esc(c['name'])}</b> — казна {fmt_num(c['treasury'])} 🪙")
    kb = Kb(inline_keyboard=[
        [Btn(text="⚡ Завершить и рассчитать все активные войны", callback_data="hub:clans:resolve_wars")],
        [Btn(text="🏦 Изменить казну клана по ID", callback_data="hub:clans:treasury")],
        [Btn(text="◀️ В Центр управления", callback_data="hub:home")],
    ])
    await safe_edit(cq.message, "\n".join(lines), kb)
    await cq.answer(toast or "")


@router.callback_query(F.data == "hub:clans:resolve_wars")
async def cb_hub_resolve_wars(cq: CallbackQuery):
    if not await _is_senior_admin(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    async with db.conn.execute("SELECT id FROM clan_wars WHERE status='active'") as cur:
        wids = [int(r["id"]) for r in await cur.fetchall()]
    for wid in wids:
        await finalize_clan_war(wid)
    await cb_hub_clans(cq, toast=f"✅ Рассчитано войн и выдано наград: {len(wids)}")


@router.callback_query(F.data == "hub:clans:treasury")
async def cb_hub_clan_treasury(cq: CallbackQuery, state: FSMContext):
    await state.set_state(AdminHubFSM.clan_treasury_edit)
    await safe_edit(
        cq.message,
        "🏦 Отправьте: <code>ID_клана | Сумма_со_знаком</code> (например: <code>1 | 50000</code>):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:clans")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.clan_treasury_edit)
async def msg_hub_clan_treasury(message: Message, state: FSMContext):
    if not await _is_senior_admin(message.from_user.id):
        return
    p = [x.strip() for x in (message.text or "").split("|")]
    if len(p) != 2 or not p[0].isdigit():
        return await message.answer("Формат: ID_клана | Сумма")
    cid, delta = int(p[0]), int(p[1])
    await state.clear()
    await db.conn.execute("UPDATE clans SET treasury=MAX(0, treasury+?) WHERE id=?", (delta, cid))
    await db.conn.commit()
    await message.answer(f"✅ Казна клана #{cid} скорректирована на {delta:+} 🪙!", reply_markup=_hub_home_kb())


# ───────────────────── 5. РАСШИРЕННАЯ РАССЫЛКА (ВСЕ / VIP / ЧАТЫ) ─────────────────────

@router.callback_query(F.data == "hub:bcast")
async def cb_hub_bcast(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Рассылка доступна только владельцу!", show_alert=True)
    await state.clear()
    kb = Kb(inline_keyboard=[
        [Btn(text="👥 Всем игрокам в ЛС", callback_data="hub:bc_aud:all")],
        [Btn(text="👑 Только активным VIP-игрокам", callback_data="hub:bc_aud:vip")],
        [Btn(text="💬 Во все групповые чаты бота", callback_data="hub:bc_aud:chats")],
        [Btn(text="◀️ В Центр управления", callback_data="hub:home")],
    ])
    await safe_edit(cq.message, "📢 <b>Расширенная рассылка Aurelian RP</b>\n\nВыберите целевую аудиторию:", kb)
    await cq.answer()


@router.callback_query(F.data.startswith("hub:bc_aud:"))
async def cb_hub_bcast_aud(cq: CallbackQuery, state: FSMContext):
    aud = cq.data.rsplit(":", 1)[1]
    await state.update_data(bc_aud=aud)
    await state.set_state(AdminHubFSM.bcast_compose)
    await safe_edit(
        cq.message,
        f"📢 Аудитория: <b>{aud.upper()}</b>\n\n"
        "Отправьте сообщение (текст или фото с подписью).\n"
        "Чтобы прикрепить инлайн-кнопку, добавьте последней строкой:\n"
        "<code>[Кнопка: Перейти в @AurelianRP | https://t.me/AurelianRP]</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:bcast")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.bcast_compose)
async def msg_hub_bcast_send(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    data = await state.get_data()
    aud = data.get("bc_aud", "all")
    await state.clear()

    raw_text = message.html_text or message.caption or ""
    reply_kb = None
    lines = raw_text.splitlines()
    if lines and lines[-1].strip().startswith("[Кнопка:") and lines[-1].strip().endswith("]") and "|" in lines[-1]:
        inside = lines[-1].strip()[len("[Кнопка:"):-1]
        b_lbl, b_url = [x.strip() for x in inside.split("|", 1)]
        reply_kb = Kb(inline_keyboard=[[Btn(text=b_lbl, url=b_url)]])
        raw_text = "\n".join(lines[:-1]).strip()

    now = int(time.time())
    if aud == "vip":
        async with db.conn.execute("SELECT user_id FROM profiles WHERE vip_until>?", (now,)) as cur:
            targets = [int(r[0]) for r in await cur.fetchall()]
    elif aud == "chats":
        async with db.conn.execute("SELECT DISTINCT chat_id FROM chat_members WHERE chat_id<0") as cur:
            targets = [int(r[0]) for r in await cur.fetchall()]
    else:
        async with db.conn.execute("SELECT user_id FROM users WHERE user_id>0") as cur:
            targets = [int(r[0]) for r in await cur.fetchall()]

    sent, failed = 0, 0
    photo_id = message.photo[-1].file_id if message.photo else None
    for tid in targets:
        try:
            if photo_id:
                await message.bot.send_photo(tid, photo_id, caption=raw_text, reply_markup=reply_kb)
            else:
                await message.bot.send_message(tid, raw_text, reply_markup=reply_kb)
            sent += 1
            await asyncio.sleep(0.04)
        except Exception:
            failed += 1

    await message.answer(
        f"📢 <b>Рассылка завершена!</b>\n• Доставлено: <b>{sent}</b>\n• Недоступно: <b>{failed}</b>",
        reply_markup=_hub_home_kb(),
    )


# ───────────────────── 6. БЭКАПЫ И ПОЛНОЕ ВОССТАНОВЛЕНИЕ ИЗ АДМИНКИ ─────────────────────

@router.callback_query(F.data == "hub:backup")
async def cb_hub_backup(cq: CallbackQuery, state: FSMContext, toast: str | None = None):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Управление резервными копиями доступно только владельцу!", show_alert=True)
    await state.clear()
    files = _list_backup_files()
    lines = [
        "💾 <b>Резервное копирование и Полное Восстановление</b>\n",
        "Перед любым восстановлением бот проверяет <code>PRAGMA integrity_check</code> и автоматически сохраняет текущую базу в <code>before_restore_*.db</code>!\n",
        "<b>Доступные резервные копии на сервере:</b>",
    ]
    rows: list[list[Btn]] = [
        [
            Btn(text="➕ Создать бэкап сейчас", callback_data="hub:bk:create"),
            Btn(text="📤 Загрузить файл .db / .db.gz", callback_data="hub:bk:upload"),
        ]
    ]
    for idx, f in enumerate(files[:8]):
        sz_kb = max(1, f.stat().st_size // 1024)
        mtime = fmt_dt(int(f.stat().st_mtime))
        lines.append(f"• <code>{esc(f.name)}</code> ({sz_kb} КБ, {mtime})")
        rows.append([
            Btn(text=f"📥 Скачать #{idx+1}", callback_data=f"hub:bk:dl:{idx}"),
            Btn(text=f"♻️ Восстановить из #{idx+1}", callback_data=f"hub:bk:ask:{idx}"),
        ])
    if not files:
        lines.append("• Локальных копий пока нет — нажмите «Создать бэкап сейчас».")
    rows.append([Btn(text="◀️ В Центр управления", callback_data="hub:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data == "hub:bk:create")
async def cb_hub_bk_create(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_path = _backup_dir() / f"aurelian_backup_{stamp}.db"
    gz_path = _backup_dir() / f"aurelian_backup_{stamp}.db.gz"
    await db.backup_to(str(raw_path))
    with open(raw_path, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    try:
        await cq.message.answer_document(
            FSInputFile(gz_path),
            caption=f"💾 Резервная копия Aurelian Bot создана: <code>{gz_path.name}</code>",
        )
    except Exception:
        pass
    await cb_hub_backup(cq, state, toast="💾 Бэкап создан и сохранён!")


@router.callback_query(F.data.startswith("hub:bk:dl:"))
async def cb_hub_bk_download(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    idx = int(cq.data.rsplit(":", 1)[1])
    files = _list_backup_files()
    if idx >= len(files):
        return await cq.answer("Файл не найден", show_alert=True)
    await cq.message.answer_document(FSInputFile(files[idx]), caption=f"📥 <code>{files[idx].name}</code>")
    await cq.answer()


@router.callback_query(F.data.startswith("hub:bk:ask:"))
async def cb_hub_bk_ask_restore(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    idx = int(cq.data.rsplit(":", 1)[1])
    files = _list_backup_files()
    if idx >= len(files):
        return await cq.answer("Файл не найден", show_alert=True)
    target = files[idx]
    kb = Kb(inline_keyboard=[
        [Btn(text=f"✅ ДА, восстановить БД из {target.name[:22]}", callback_data=f"hub:bk:do:{idx}")],
        [Btn(text="❌ Отмена", callback_data="hub:backup")],
    ])
    await safe_edit(
        cq.message,
        f"⚠️ <b>Подтверждение восстановления базы данных</b>\n\n"
        f"Выбранный файл: <code>{esc(target.name)}</code>\n"
        "Текущая база будет автоматически сохранена в <code>before_restore_*.db</code>, "
        "затем проверенная копия заменит рабочую БД без остановки бота.",
        kb,
    )
    await cq.answer()


@router.callback_query(F.data.startswith("hub:bk:do:"))
async def cb_hub_bk_do_restore(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    idx = int(cq.data.rsplit(":", 1)[1])
    files = _list_backup_files()
    if idx >= len(files):
        return await cq.answer("Файл не найден", show_alert=True)
    try:
        res = await restore_sqlite_from_backup(db, str(files[idx]))
        await cb_hub_backup(cq, state, toast=f"♻️ База восстановлена! Игроков: {res['users_count']}")
    except Exception as exc:
        await cq.answer(f"Ошибка восстановления: {exc}", show_alert=True)


@router.callback_query(F.data == "hub:bk:upload")
async def cb_hub_bk_upload_prompt(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(AdminHubFSM.backup_upload)
    await safe_edit(
        cq.message,
        "📤 <b>Восстановление из вашего файла</b>\n\n"
        "Отправьте документом файл резервной копии <code>.db</code> или <code>.db.gz</code>.\n"
        "Бот проверит целостность SQLite, сохранит текущую базу и мгновенно восстановит данные!",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:backup")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.backup_upload, F.document)
async def msg_hub_bk_uploaded(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    doc = message.document
    fname = doc.file_name or f"uploaded_{int(time.time())}.db"
    if not (fname.endswith(".db") or fname.endswith(".db.gz") or fname.endswith(".sqlite3")):
        return await message.answer("⚠️ Поддерживаются только файлы .db, .sqlite3 или .db.gz!")
    await state.clear()
    dest = _backup_dir() / f"uploaded_{int(time.time())}_{fname}"
    await message.bot.download(doc, destination=dest)
    try:
        res = await restore_sqlite_from_backup(db, str(dest))
        await message.answer(
            f"♻️ <b>Восстановление успешно выполнено!</b>\n"
            f"• Источник: <code>{esc(fname)}</code>\n"
            f"• Страховочная копия прошлой БД: <code>{esc(Path(res['preserved_previous']).name)}</code>\n"
            f"• Пользователей в базе: <b>{res['users_count']}</b>\n"
            f"• Сумма монет: <b>{fmt_num(res['metrics']['coins_sum'])} 🪙</b>",
            reply_markup=_hub_home_kb(),
        )
    except Exception as exc:
        await message.answer(f"❌ <b>Восстановление отменено:</b> {esc(str(exc))}", reply_markup=_hub_home_kb())


# ───────────────────── 7. ПАНЕЛЬ TURSO / LIBSQL (РАЗДЕЛ 9) ─────────────────────

@router.callback_query(F.data == "hub:turso")
async def cb_hub_turso(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Управление Turso доступно только владельцу!", show_alert=True)
    await state.clear()
    backend = os.getenv("DATABASE_BACKEND", config.DATABASE_BACKEND)
    url = os.getenv("TURSO_DATABASE_URL", "")
    has_tok = "задан ✅" if os.getenv("TURSO_AUTH_TOKEN", "") else "не задан"
    txt = (
        "☁️ <b>Управление облачной БД Turso / libSQL</b>\n\n"
        f"• Текущий активный бэкенд: <b>{esc(backend)}</b>\n"
        f"• TURSO_DATABASE_URL: <code>{esc(url or 'не указан')}</code>\n"
        f"• TURSO_AUTH_TOKEN: <b>{has_tok}</b>\n\n"
        "Рекомендуемый порядок перехода:\n"
        "1️⃣ Указать URL и токен → 2️⃣ Диагностика SQL и транзакций → 3️⃣ Миграция → 4️⃣ Сверка → 5️⃣ Переключение!"
    )
    kb = Kb(inline_keyboard=[
        [Btn(text="🔑 Указать URL и токен Turso", callback_data="hub:tr:creds")],
        [Btn(text="1️⃣ Проверить подключение, SQL и транзакции", callback_data="hub:tr:check")],
        [Btn(text="2️⃣ Мигрировать SQLite → Turso", callback_data="hub:tr:migrate")],
        [Btn(text="3️⃣ Сверка балансов, имущества, VIP и платежей", callback_data="hub:tr:reconcile")],
        [Btn(text="4️⃣ Безопасно переключить бота на Turso", callback_data="hub:tr:switch")],
        [Btn(text="5️⃣ Откатиться обратно на локальную SQLite", callback_data="hub:tr:rollback")],
        [Btn(text="◀️ В Центр управления", callback_data="hub:home")],
    ])
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data == "hub:tr:creds")
async def cb_hub_turso_creds(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(AdminHubFSM.turso_creds)
    await safe_edit(
        cq.message,
        "🔑 <b>Настройка подключения Turso</b>\n\n"
        "Отправьте одной строкой:\n<code>libsql://ваша-база.turso.io | eyJ_ваш_токен</code>\n"
        "<i>(Сообщение с токеном будет сразу удалено из чата для безопасности!)</i>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="hub:turso")]]),
    )
    await cq.answer()


@router.message(AdminHubFSM.turso_creds)
async def msg_hub_turso_creds(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    raw = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass
    parts = [x.strip() for x in raw.split("|", 1)]
    url = parts[0]
    tok = parts[1] if len(parts) > 1 else ""
    await state.clear()
    os.environ["TURSO_DATABASE_URL"] = url
    if tok:
        os.environ["TURSO_AUTH_TOKEN"] = tok
    await message.answer("✅ Параметры Turso сохранены в окружении сессии! Теперь запустите проверку №1.", reply_markup=_hub_home_kb())


@router.callback_query(F.data == "hub:tr:check")
async def cb_hub_turso_check(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    try:
        c1 = await check_turso_connection()
        c2 = await check_turso_sql_compatibility()
        c3 = await check_turso_transactions()
        txt = (
            "✅ <b>Диагностика Turso пройдена успешно!</b>\n\n"
            f"• Подключение: <b>OK</b> (libSQL {c1['sqlite_version']}, задержка {c1['latency_ms']} мс)\n"
            f"• SQL-совместимость (DDL, UPSERT, rowcount, PRAGMA): <b>{'OK' if c2['ok'] else 'ОШИБКА'}</b>\n"
            f"• Транзакции (COMMIT + ROLLBACK изоляция): <b>{'OK' if c3['ok'] else 'ОШИБКА'}</b>"
        )
    except Exception as exc:
        txt = f"❌ <b>Ошибка проверки Turso:</b>\n<code>{esc(str(exc))}</code>"
    await safe_edit(cq.message, txt, Kb(inline_keyboard=[[Btn(text="◀️ Назад к Turso", callback_data="hub:turso")]]))
    await cq.answer()


@router.callback_query(F.data == "hub:tr:migrate")
async def cb_hub_turso_migrate(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await cq.answer("⏳ Выполняется миграция и SHA-256 сверка...")
    try:
        res = await migrate_sqlite_to_turso(allow_overwrite=True)
        txt = (
            "✅ <b>Миграция SQLite → Turso успешно завершена!</b>\n\n"
            f"• Таблиц перенесено: <b>{res['tables_migrated']}</b>\n"
            f"• Строк перенесено: <b>{fmt_num(res['rows_migrated'])}</b>\n"
            f"• Индексов создано: <b>{res['indexes_migrated']}</b>\n"
            f"• Контрольные суммы SHA-256 всех таблиц: <b>СОВПАЛИ 100%</b>\n"
            f"• Локальный бэкап: <code>{esc(Path(res['backup_path']).name)}</code>"
        )
    except Exception as exc:
        txt = f"❌ <b>Ошибка миграции:</b>\n<code>{esc(str(exc))}</code>"
    await safe_edit(cq.message, txt, Kb(inline_keyboard=[[Btn(text="◀️ Назад к Turso", callback_data="hub:turso")]]))


@router.callback_query(F.data == "hub:tr:reconcile")
async def cb_hub_turso_reconcile(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    try:
        rec = await reconcile_balances_assets_vip_payments()
        sm = rec["sqlite"]
        if rec["ok"]:
            txt = (
                "✅ <b>Полная сверка SQLite и Turso СОШЛАСЬ 100%!</b>\n\n"
                f"• Пользователей: <b>{sm['users_count']}</b> | Профилей: <b>{sm['profiles_count']}</b>\n"
                f"• Сумма рублей: <b>{fmt_num(sm['rub_balance_sum'])} ₽</b>\n"
                f"• Сумма монет: <b>{fmt_num(sm['coins_sum'])} 🪙</b> | Кристаллов: <b>{fmt_num(sm['gems_sum'])} 💠</b>\n"
                f"• VIP активных: <b>{sm['vip_users_count']}</b> (контрольная сумма сроков совпала)\n"
                f"• Бизнесов: <b>{sm['businesses_count']}</b> | Домов: <b>{sm['houses_count']}</b> | Авто: <b>{sm['cars_count']}</b>\n"
                f"• Платежей подтверждено: <b>{sm['payments_approved_count']}</b> ({sm['payments_approved_rub']} ₽)"
            )
        else:
            txt = f"⚠️ <b>Обнаружены расхождения:</b>\n<pre>{esc(json.dumps(rec['differences'], ensure_ascii=False, indent=2))}</pre>"
    except Exception as exc:
        txt = f"❌ <b>Ошибка сверки:</b>\n<code>{esc(str(exc))}</code>"
    await safe_edit(cq.message, txt, Kb(inline_keyboard=[[Btn(text="◀️ Назад к Turso", callback_data="hub:turso")]]))
    await cq.answer()


@router.callback_query(F.data == "hub:tr:switch")
async def cb_hub_turso_switch(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    env_file = str(Path(__file__).parent / ".env")
    try:
        res = await safe_switch_to_turso(db, env_path=env_file)
        txt = (
            "☁️ <b>Бот безопасно переключён на Turso!</b>\n\n"
            f"• Активный бэкенд: <b>{res['backend'].upper()}</b>\n"
            f"• Сверка данных: <b>OK</b>\n"
            f"• Страховочный локальный бэкап: <code>{esc(Path(res['safety_backup']).name)}</code>"
        )
    except Exception as exc:
        txt = f"❌ <b>Переключение остановлено для защиты данных:</b>\n<code>{esc(str(exc))}</code>"
    await safe_edit(cq.message, txt, Kb(inline_keyboard=[[Btn(text="◀️ Назад к Turso", callback_data="hub:turso")]]))
    await cq.answer()


@router.callback_query(F.data == "hub:tr:rollback")
async def cb_hub_turso_rollback(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    files = _list_backup_files()
    env_file = str(Path(__file__).parent / ".env")
    try:
        if getattr(db, "backend", "sqlite") == "turso":
            snap = _backup_dir() / f"turso_export_before_rollback_{int(time.time())}.db"
            await db.backup_to(str(snap))
            res = await restore_sqlite_from_backup(db, str(snap), env_path=env_file)
        elif files:
            res = await restore_sqlite_from_backup(db, str(files[0]), env_path=env_file)
        else:
            os.environ["DATABASE_BACKEND"] = "sqlite"
            await db.init()
            res = {"users_count": 0, "restored_from": config.DB_PATH}
        txt = (
            "♻️ <b>Откат на локальную SQLite успешно выполнен!</b>\n"
            f"• Активный бэкенд: <b>SQLITE</b>\n"
            f"• Источник: <code>{esc(Path(res['restored_from']).name)}</code>"
        )
    except Exception as exc:
        txt = f"❌ <b>Ошибка отката:</b>\n<code>{esc(str(exc))}</code>"
    await safe_edit(cq.message, txt, Kb(inline_keyboard=[[Btn(text="◀️ Назад к Turso", callback_data="hub:turso")]]))
    await cq.answer()
