"""
handlers_sales.py — Скидки и акции.

СКИДКА (владелец):
  /discount 30        — установить 30% скидку на весь донат
  /discount 0         — отключить скидку
  Или через Админ-панель → 🏷 Скидка / Акции

АКЦИИ (одноразовые и периодические события):
  Владелец выбирает акцию из списка, указывает параметры и запускает.
  Запущенная акция хранится в kv, отображается пользователям в меню
  /donate и истекает автоматически.

Как работают скидки:
  - purchase_price(rub, pct) → rub после скидки (не ниже 1₽)
  - donate_kb_with_discount() — клавиатура пакетов со скидкой/акцией
  - В момент оплаты берётся актуальный discount из kv, вписывается
    в payment как discount_pct; при approve_payment донат НЕ меняется
    (пакет уже выбран), а вот цена_₽ уменьшена ещё на этапе выбора.
"""
import json
import math
import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton as Btn,
    InlineKeyboardMarkup as Kb, Message,
)

import config
from db import db
from utils import esc, fmt_num, safe_edit

router = Router()

# ─── ключи kv ────────────────────────────────────────────────────────────────
KV_DISCOUNT = "sale_discount_pct"      # int 0–100
KV_SALE     = "sale_active_json"       # JSON {id, name, emoji, desc, until, params}

# ─── каталог акций ───────────────────────────────────────────────────────────
# Каждая акция: id, emoji, name, desc_tpl (шаблон описания для игроков),
#   params: список (ключ, подпись, тип "int"|"str"|"pct") — что спрашивать у владельца
#   apply: callable(params) → dict[extra_donate_per_rub|bonus_coins|x2|...]
#     (логика применяется в calculate_purchase)

SALE_CATALOG = [
    {
        "id": "x2_donate",
        "emoji": "🎁",
        "name": "Купи сегодня — получи ×2",
        "desc_tpl": "Сегодня все пакеты дают ×2 доната! Успей до {until_str}.",
        "params": [],
        "effect": {"multiply_donate": 2},
    },
    {
        "id": "x3_weekend",
        "emoji": "🔥",
        "name": "Выходной ×3",
        "desc_tpl": "В эти выходные донат ×3! Только до {until_str}.",
        "params": [],
        "effect": {"multiply_donate": 3},
    },
    {
        "id": "bonus_coins",
        "emoji": "🪙",
        "name": "Монеты в подарок",
        "desc_tpl": "К каждой покупке — {bonus_coins} 🪙 монет бесплатно! До {until_str}.",
        "params": [("bonus_coins", "Сколько монет дарить за любую покупку", "int")],
        "effect_key": "bonus_coins",   # значение берётся из params
    },
    {
        "id": "discount_sale",
        "emoji": "🏷",
        "name": "Скидка дня",
        "desc_tpl": "{discount_pct}% скидка на всё! Успей до {until_str}.",
        "params": [("discount_pct", "Скидка %% (1–99)", "pct")],
        "effect_key": "discount_pct",
    },
    {
        "id": "first_buy",
        "emoji": "🎉",
        "name": "Первая покупка ×2",
        "desc_tpl": "Первая покупка нового игрока — ×2 доната! Акция до {until_str}.",
        "params": [],
        "effect": {"first_buy_x2": True},
    },
    {
        "id": "top_up_bonus",
        "emoji": "💰",
        "name": "Пополнение + бонус",
        "desc_tpl": "Пополни баланс на {min_topup}₽ и получи {bonus_pct}% сверху! До {until_str}.",
        "params": [
            ("min_topup", "Минимальная сумма пополнения (₽)", "int"),
            ("bonus_pct", "Процент бонуса сверху (%%)", "pct"),
        ],
        "effect_key": "topup_bonus",
    },
    {
        "id": "night_x2",
        "emoji": "🌙",
        "name": "Ночная акция ×2",
        "desc_tpl": "С 00:00 до 06:00 — донат ×2! Акция до {until_str}.",
        "params": [],
        "effect": {"night_x2": True},
    },
    {
        "id": "ref_x3",
        "emoji": "👥",
        "name": "Акция: приведи друга — ×3 реф-монеты",
        "desc_tpl": "Приведи друга сейчас и получите оба тройные монеты за реферала! До {until_str}.",
        "params": [],
        "effect": {"ref_multiply": 3},
    },
    {
        "id": "lucky_hour",
        "emoji": "🍀",
        "name": "Счастливый час",
        "desc_tpl": "В течение часа с момента покупки — шанс выпадения EPIC кейса в подарок! До {until_str}.",
        "params": [],
        "effect": {"lucky_chest": True},
    },
    {
        "id": "free_virts",
        "emoji": "💸",
        "name": "Вирты бесплатно",
        "desc_tpl": "К каждому пакету — {bonus_virts} вирт бесплатно! До {until_str}.",
        "params": [("bonus_virts", "Сколько вирт добавлять к пакету", "int")],
        "effect_key": "bonus_virts",
    },
    {
        "id": "mega_pack",
        "emoji": "🚀",
        "name": "Мега-пак: самый большой пакет ×5",
        "desc_tpl": "Купи максимальный пакет и получи ×5 доната! До {until_str}.",
        "params": [],
        "effect": {"max_pack_x5": True},
    },
    {
        "id": "daily_surprise",
        "emoji": "🎲",
        "name": "Сюрприз дня (бонус от ×1.5 до ×3)",
        "desc_tpl": "Сегодня случайный множитель доната — от ×1.5 до ×3! До {until_str}.",
        "params": [],
        "effect": {"random_multiply": True},
    },
]

SALE_BY_ID = {s["id"]: s for s in SALE_CATALOG}


# ─── хелперы ─────────────────────────────────────────────────────────────────

async def get_discount() -> int:
    """Текущая скидка в % (0 = нет)."""
    return int(await db.kv_get(KV_DISCOUNT, "0") or 0)


async def set_discount(pct: int):
    await db.kv_set(KV_DISCOUNT, str(max(0, min(100, pct))))


async def get_active_sale() -> dict | None:
    """Возвращает dict акции или None. Автоистекает."""
    raw = await db.kv_get(KV_SALE, "")
    if not raw:
        return None
    try:
        sale = json.loads(raw)
    except Exception:
        return None
    if sale.get("until", 0) < time.time():
        await db.kv_set(KV_SALE, "")
        return None
    return sale


async def set_active_sale(sale: dict | None):
    if sale is None:
        await db.kv_set(KV_SALE, "")
    else:
        await db.kv_set(KV_SALE, json.dumps(sale))


def until_str(ts: float) -> str:
    import datetime
    dt = datetime.datetime.fromtimestamp(ts)
    return dt.strftime("%d.%m %H:%M")


def apply_discount(rub: int, pct: int) -> int:
    """Цена после скидки, не ниже 1₽."""
    if pct <= 0:
        return rub
    return max(1, math.ceil(rub * (100 - pct) / 100))


async def effective_package(rub: int) -> tuple[int, int, int, int]:
    """Возвращает (new_rub, donate, bonus_coins, bonus_virts) с учётом скидки и акции."""
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg:
        return rub, 0, 0, 0
    donate = pkg["donate"]
    virts  = pkg.get("virts", 0)
    bonus_coins = 0

    # 1. Скидка
    disc = await get_discount()
    new_rub = apply_discount(rub, disc)

    # 2. Акция
    sale = await get_active_sale()
    if sale:
        effect = sale.get("effect", {})
        if effect.get("multiply_donate"):
            donate = donate * effect["multiply_donate"]
        if effect.get("max_pack_x5") and rub == max(config.DONATE_PACKAGES.keys()):
            donate = pkg["donate"] * 5
        if effect.get("first_buy_x2"):
            # множитель применяется в момент покупки (проверка первой покупки — в обработчике)
            pass
        if effect.get("night_x2"):
            import datetime
            h = datetime.datetime.now().hour
            if 0 <= h < 6:
                donate = donate * 2
        if effect.get("random_multiply"):
            import random
            m = random.choice([1.5, 2.0, 2.5, 3.0])
            donate = int(donate * m)
        if "bonus_coins" in effect:
            bonus_coins = effect["bonus_coins"]
        if "bonus_virts" in effect:
            virts += effect["bonus_virts"]
        # discount_pct акции (если нет глобальной скидки или она меньше)
        if "discount_pct" in effect:
            sale_disc = effect["discount_pct"]
            if sale_disc > disc:
                new_rub = apply_discount(rub, sale_disc)

    return new_rub, donate, bonus_coins, virts


async def sale_banner() -> str:
    """Баннер скидки/акции для меню /donate."""
    parts = []
    disc = await get_discount()
    if disc > 0:
        parts.append(f"🏷 <b>Скидка {disc}%</b> на весь донат!")
    sale = await get_active_sale()
    if sale:
        u = until_str(sale["until"])
        tmpl = sale.get("desc_tpl", "")
        effect = sale.get("effect", {})
        try:
            desc = tmpl.format(until_str=u, **{k: v for k, v in effect.items()})
        except Exception:
            desc = sale.get("name", "Акция")
        parts.append(f"{sale['emoji']} <b>{esc(sale['name'])}</b>\n{esc(desc)}")
    return "\n\n".join(parts)


async def donate_kb_sale(user_id: int | None = None):
    """Клавиатура пакетов со скидкой/акцией."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    disc = await get_discount()
    sale = await get_active_sale()
    rows = []
    max_rub = max(config.DONATE_PACKAGES.keys())
    for rub, pkg in config.DONATE_PACKAGES.items():
        new_rub, donate, bonus_coins, virts = await effective_package(rub)
        orig_donate = pkg["donate"]
        price_str = f"{new_rub}₽" if new_rub < rub else f"{rub}₽"
        if new_rub < rub:
            price_str = f"<s>{rub}₽</s> → {new_rub}₽"
        donate_str = f"{fmt_num(donate)}" if donate != orig_donate else fmt_num(orig_donate)
        extra = ""
        if virts:
            extra += f" + {virts} вирт"
        if bonus_coins:
            extra += f" + {fmt_num(bonus_coins)}🪙"
        rows.append([InlineKeyboardButton(
            text=f"💎 {donate_str} доната{extra} — {new_rub}₽" + (" 🔥" if sale else ("" if disc == 0 else " 🏷")),
            callback_data=f"buy:{rub}"
        )])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="menu:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ─── FSM ─────────────────────────────────────────────────────────────────────

class DiscountFSM(StatesGroup):
    value = State()


class SaleFSM(StatesGroup):
    choose    = State()
    duration  = State()
    param     = State()


# ─── команды владельца ───────────────────────────────────────────────────────

def _is_owner(uid): return uid == config.OWNER_ID


@router.message(Command("discount"))
async def cmd_discount(message: Message):
    if not _is_owner(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) == 2 and parts[1].isdigit():
        pct = int(parts[1])
        if 0 <= pct <= 100:
            await set_discount(pct)
            await db.log(message.from_user.id, "discount_set", f"{pct}%")
            if pct == 0:
                await message.answer("✅ Скидка отключена.")
            else:
                await message.answer(f"✅ Скидка {pct}% активирована!")
            return
    cur = await get_discount()
    await message.answer(
        f"🏷 <b>Скидка</b>\n\nТекущая: <b>{cur}%</b>\n\n"
        f"Использование: <code>/discount 30</code> (от 0 до 100)\n"
        f"<code>/discount 0</code> — выключить"
    )


# ─── Админ-панель: секция «Скидка / Акции» ───────────────────────────────────

def _sale_admin_kb():
    return Kb(inline_keyboard=[
        [Btn(text="🏷 Установить скидку", callback_data="sale:discount"),
         Btn(text="🔥 Запустить акцию",   callback_data="sale:start")],
        [Btn(text="❌ Снять скидку/акцию", callback_data="sale:clear")],
        [Btn(text="◀️ Назад", callback_data="admin:panel")],
    ])


@router.callback_query(F.data == "sale:menu")
async def cb_sale_menu(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    await state.clear()
    disc = await get_discount()
    sale = await get_active_sale()
    disc_line = f"🏷 Скидка: <b>{disc}%</b>" if disc else "🏷 Скидка: <b>нет</b>"
    sale_line = (f"🔥 Акция: <b>{sale['name']}</b> до {until_str(sale['until'])}"
                 if sale else "🔥 Акция: <b>нет</b>")
    await safe_edit(cq.message, f"🏷🔥 <b>Скидки и акции</b>\n\n{disc_line}\n{sale_line}", _sale_admin_kb())
    await cq.answer()


@router.callback_query(F.data == "sale:clear")
async def cb_sale_clear(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    await set_discount(0)
    await set_active_sale(None)
    await db.log(cq.from_user.id, "sale_clear", "all")
    await cq.answer("Скидка и акция сняты ✅")
    await cb_sale_menu(cq, state)


# ── Скидка ────────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "sale:discount")
async def cb_sale_discount(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    await state.set_state(DiscountFSM.value)
    cur = await get_discount()
    presets = [5, 10, 15, 20, 25, 30, 40, 50, 75]
    rows = [[Btn(text=f"{p}%", callback_data=f"disc:set:{p}") for p in presets[:5]],
            [Btn(text=f"{p}%", callback_data=f"disc:set:{p}") for p in presets[5:]],
            [Btn(text="✍️ Своя", callback_data="disc:set:custom")],
            [Btn(text="◀️ Назад", callback_data="sale:menu")]]
    await safe_edit(cq.message, f"🏷 Текущая скидка: <b>{cur}%</b>\n\nВыбери или введи процент скидки:", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("disc:set:"))
async def cb_disc_set(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    val = cq.data.split(":")[2]
    if val == "custom":
        await state.set_state(DiscountFSM.value)
        await safe_edit(cq.message, "✍️ Введи скидку числом от 0 до 100:", Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="sale:discount")]]))
        return await cq.answer()
    pct = int(val)
    await set_discount(pct)
    await db.log(cq.from_user.id, "discount_set", f"{pct}%")
    await cq.answer(f"✅ Скидка {pct}% установлена!")
    await state.clear()
    await cb_sale_menu(cq, state)


@router.message(DiscountFSM.value)
async def disc_value_msg(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit() or not 0 <= int(raw) <= 100:
        return await message.answer("❌ Нужно число от 0 до 100.")
    pct = int(raw)
    await state.clear()
    await set_discount(pct)
    await db.log(message.from_user.id, "discount_set", f"{pct}%")
    await message.answer(f"✅ Скидка <b>{pct}%</b> установлена!" if pct else "✅ Скидка снята.")


# ── Акции ─────────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "sale:start")
async def cb_sale_start(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    await state.set_state(SaleFSM.choose)
    rows = [[Btn(text=f"{s['emoji']} {s['name']}", callback_data=f"sale:pick:{s['id']}")] for s in SALE_CATALOG]
    rows.append([Btn(text="◀️ Назад", callback_data="sale:menu")])
    await safe_edit(cq.message, "🔥 <b>Выбери акцию:</b>", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("sale:pick:"))
async def cb_sale_pick(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    sid = cq.data.split(":")[2]
    s = SALE_BY_ID.get(sid)
    if not s:
        return await cq.answer("Акция не найдена", show_alert=True)
    await state.update_data(sale_id=sid, params={}, param_idx=0)
    # Если у акции есть параметры — спрашиваем по очереди
    if s["params"]:
        key, label, typ = s["params"][0]
        await state.set_state(SaleFSM.param)
        hint = " (1–99)" if typ == "pct" else ""
        await safe_edit(cq.message, f"⚙️ <b>{esc(s['name'])}</b>\n\n✍️ {esc(label)}{hint}:", Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="sale:start")]]))
    else:
        # Нет параметров — спросим только продолжительность
        await _ask_duration(cq.message, state)
    await cq.answer()


async def _ask_duration(msg, state: FSMContext):
    await state.set_state(SaleFSM.duration)
    rows = [
        [Btn(text="1 час",    callback_data="sale:dur:3600"),
         Btn(text="3 часа",   callback_data="sale:dur:10800")],
        [Btn(text="6 часов",  callback_data="sale:dur:21600"),
         Btn(text="12 часов", callback_data="sale:dur:43200")],
        [Btn(text="1 день",   callback_data="sale:dur:86400"),
         Btn(text="2 дня",    callback_data="sale:dur:172800")],
        [Btn(text="✍️ Своя продолжительность (часы)", callback_data="sale:dur:custom")],
        [Btn(text="◀️ Назад", callback_data="sale:start")],
    ]
    await safe_edit(msg, "⏱ <b>Сколько будет длиться акция?</b>", Kb(inline_keyboard=rows))


@router.message(SaleFSM.param)
async def sale_param_msg(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    data = await state.get_data()
    sid = data["sale_id"]
    s = SALE_BY_ID[sid]
    idx = data["param_idx"]
    key, label, typ = s["params"][idx]
    raw = (message.text or "").strip()
    if typ in ("int", "pct"):
        if not raw.isdigit() or int(raw) <= 0:
            return await message.answer(f"❌ Нужно положительное число.")
        if typ == "pct" and int(raw) > 99:
            return await message.answer("❌ Процент от 1 до 99.")
        val = int(raw)
    else:
        val = raw
    params = data.get("params", {})
    params[key] = val
    idx += 1
    await state.update_data(params=params, param_idx=idx)
    if idx < len(s["params"]):
        nkey, nlabel, ntyp = s["params"][idx]
        hint = " (1–99)" if ntyp == "pct" else ""
        await message.answer(f"✍️ {esc(nlabel)}{hint}:")
    else:
        await _ask_duration(message, state)


@router.callback_query(F.data.startswith("sale:dur:"))
async def cb_sale_dur(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return
    val = cq.data.split(":")[2]
    if val == "custom":
        await safe_edit(cq.message, "✍️ Введи продолжительность в <b>часах</b> (число):", Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="sale:start")]]))
        await state.set_state(SaleFSM.duration)
        return await cq.answer()
    await _launch_sale(cq.message, state, int(val))
    await cq.answer()


@router.message(SaleFSM.duration)
async def sale_dur_msg(message: Message, state: FSMContext):
    if not _is_owner(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return await message.answer("❌ Нужно положительное число часов.")
    await _launch_sale(message, state, int(raw) * 3600)


async def _launch_sale(msg, state: FSMContext, seconds: int):
    data = await state.get_data()
    await state.clear()
    sid = data.get("sale_id")
    s = SALE_BY_ID.get(sid)
    if not s:
        return await msg.answer("❌ Акция не найдена.")

    params = data.get("params", {})
    # Собираем effect
    effect = dict(s.get("effect", {}))
    eff_key = s.get("effect_key")
    if eff_key and eff_key in params:
        effect[eff_key] = params[eff_key]

    until = time.time() + seconds
    u_str = until_str(until)
    desc_tpl = s["desc_tpl"]
    try:
        desc = desc_tpl.format(until_str=u_str, **{**params, **effect})
    except Exception:
        desc = s["name"]

    record = {
        "id": sid,
        "name": s["name"],
        "emoji": s["emoji"],
        "desc_tpl": desc_tpl,
        "desc": desc,
        "until": until,
        "params": params,
        "effect": effect,
    }
    await set_active_sale(record)
    await db.log(config.OWNER_ID, "sale_start", f"{sid} until={u_str}")

    # Немедленно применяем discount из акции, если есть
    if "discount_pct" in effect:
        cur = await get_discount()
        if effect["discount_pct"] > cur:
            await set_discount(effect["discount_pct"])

    text = (f"✅ <b>Акция запущена!</b>\n\n"
            f"{s['emoji']} <b>{esc(s['name'])}</b>\n"
            f"{esc(desc)}\n\n"
            f"⏱ До: <b>{u_str}</b>")
    kb = Kb(inline_keyboard=[[Btn(text="◀️ К панели скидок", callback_data="sale:menu")]])
    try:
        await safe_edit(msg, text, kb)
    except Exception:
        await msg.answer(text, reply_markup=kb)
