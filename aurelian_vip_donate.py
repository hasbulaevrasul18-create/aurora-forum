"""Раздел 3 (VIP 7/30/90 дней, кристаллы 💠, наборы, спецпредложения, промокоды,
реферальные рубежи, авто-проверка платежей CryptoBot/СБП и защита от двойного зачисления)
и Раздел 4 (Кейсы по категориям, настройка шансов и цен из админки, анимация открытия,
бонусы коллекций, история дропа и подробная статистика).
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import aiohttp
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import cases
import cases_data
import config
import levels
from aurelian_core import add_gems, entity_lock, get_gems, kv_get, kv_set, open_tx_conn, user_lock
from db import db
from utils import esc, fmt_dt, fmt_num, safe_edit
from vip_system import is_vip, status_line, vip_until

router = Router(name="aurelian_vip_donate")

REFERRAL_MILESTONES: dict[int, dict[str, int]] = {
    3: {"coins": 5000, "gems": 15, "vip_days": 1},
    5: {"coins": 12000, "gems": 35, "vip_days": 3},
    10: {"coins": 30000, "gems": 80, "vip_days": 7},
    25: {"coins": 100000, "gems": 250, "vip_days": 30},
}

GEM_PACKS_RUB: dict[int, int] = {
    49: 60,
    149: 200,
    399: 600,
    990: 1650,
}


class VipDonateFSM(StatesGroup):
    promo_code_input = State()


# ═════════════════════ РАЗДЕЛ 3: ПЛАТЕЖИ, ИДЕМПОТЕНТНОСТЬ, VIP 7/30/90, НАБОРЫ ═════════════════════

async def extend_vip_atomic(conn, user_id: int, days: int) -> int:
    """Внутри активной транзакции продлевает VIP от max(now, current_vip_until)."""
    uid = int(user_id)
    now = int(time.time())
    await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
    async with conn.execute("SELECT vip_until FROM profiles WHERE user_id=?", (uid,)) as cur:
        row = await cur.fetchone()
    cur_until = int(row["vip_until"] or 0) if row else 0
    new_until = max(now, cur_until) + int(days) * 86400
    await conn.execute("UPDATE profiles SET vip_until=? WHERE user_id=?", (new_until, uid))
    return new_until


async def credit_verified_payment(
    payment_ref: str,
    user_id: int,
    rub_amount: int = 0,
    coins_amount: int = 0,
    gems_amount: int = 0,
    vip_days: int = 0,
    payment_row_id: int | None = None,
) -> tuple[bool, str]:
    """Строго идемпотентное зачисление платежа (CryptoBot / СБП / Донат-пакет).
    Даже при 20 одновременных вызовах с одним payment_ref начислит награду РОВНО 1 РАЗ!
    """
    uid = int(user_id)
    idem_key = f"pay:{payment_ref}"

    async with entity_lock(idem_key):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())

            ins = await conn.execute(
                "INSERT OR IGNORE INTO aurelian_idempotency(idem_key, user_id, category, payload_json, created_at) "
                "VALUES(?, ?, 'payment', ?, ?)",
                (
                    idem_key,
                    uid,
                    json.dumps({"rub": rub_amount, "coins": coins_amount, "gems": gems_amount, "vip_days": vip_days}),
                    now,
                ),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Платёж уже был зачислен ранее"

            if payment_row_id is not None:
                upd_p = await conn.execute(
                    "UPDATE payments SET status='approved', decided_at=? WHERE id=? AND status='pending'",
                    (now, int(payment_row_id)),
                )
                if int(upd_p.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, "Заявка платежа уже обработана"

            await conn.execute("INSERT OR IGNORE INTO users(user_id, balance) VALUES(?, 0)", (uid,))
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))

            if rub_amount > 0:
                await conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (int(rub_amount), uid))
            if coins_amount > 0:
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(coins_amount), uid))
            if gems_amount > 0:
                await add_gems(uid, int(gems_amount), conn=conn)
            if vip_days > 0:
                await extend_vip_atomic(conn, uid, int(vip_days))

            await conn.commit()
            return True, "Платёж успешно подтверждён и зачислен!"
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def check_cryptobot_invoice_paid(invoice_id: str) -> bool:
    if not config.CRYPTO_TOKEN or not invoice_id:
        return False
    url = "https://pay.crypt.bot/api/getInvoices"
    headers = {"Crypto-Pay-API-Token": config.CRYPTO_TOKEN}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, params={"invoice_ids": str(invoice_id)}, timeout=10) as resp:
                data = await resp.json()
        items = (data.get("result") or {}).get("items") or []
        return bool(items and items[0].get("status") == "paid")
    except Exception:
        return False


async def purchase_vip_with_balance_or_coins(user_id: int, days: int, currency: str) -> tuple[bool, str, int]:
    """Покупка/продление VIP на 7, 30 или 90 дней за монеты 🪙 или рублевый баланс ₽ бота."""
    uid = int(user_id)
    plan = config.VIP_DAYS_PLANS.get(int(days))
    if not plan:
        return False, "Тариф VIP не найден", 0

    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            if currency == "coins":
                cost = int(plan["coins"])
                await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
                upd = await conn.execute(
                    "UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?",
                    (cost, uid, cost),
                )
                if int(upd.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, f"Недостаточно монет (нужно {fmt_num(cost)} 🪙)", 0
            elif currency == "rub":
                cost = int(plan["rub"])
                await conn.execute("INSERT OR IGNORE INTO users(user_id, balance) VALUES(?, 0)", (uid,))
                upd = await conn.execute(
                    "UPDATE users SET balance=balance-? WHERE user_id=? AND balance>=?",
                    (cost, uid, cost),
                )
                if int(upd.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, f"Недостаточно средств на балансе бота (нужно {cost} ₽ — пополните в /balance)", 0
            else:
                await conn.rollback()
                return False, "Неизвестная валюта оплаты", 0

            new_until = await extend_vip_atomic(conn, uid, int(days))
            now = int(time.time())
            await conn.execute(
                "INSERT INTO vip_orders(user_id, days, coins, status, created_at, completed_at) "
                "VALUES(?, ?, ?, 'completed', ?, ?)",
                (
                    uid, int(days),
                    int(plan["coins"]) if currency == "coins" else 0,
                    now, now,
                ),
            )
            await conn.commit()
            return True, f"👑 Aurelian VIP продлён на {days} дн.!", new_until
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def buy_special_offer(user_id: int, offer_key: str) -> tuple[bool, str]:
    """Атомарная покупка спецпредложения или набора с проверкой лимита 1 раз на аккаунт и срока."""
    uid = int(user_id)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT * FROM special_offers WHERE offer_key=? AND enabled=1", (str(offer_key),)) as cur:
                off = await cur.fetchone()
            if not off:
                await conn.rollback()
                return False, "Спецпредложение недоступно или завершено."
            if int(off["expires_at"] or 0) > 0 and int(off["expires_at"]) < now:
                await conn.rollback()
                return False, "Срок действия спецпредложения истёк!"

            if int(off["one_time"] or 0) == 1:
                async with conn.execute(
                    "SELECT 1 FROM special_offer_purchases WHERE user_id=? AND offer_key=?",
                    (uid, str(offer_key)),
                ) as pcur:
                    if await pcur.fetchone():
                        await conn.rollback()
                        return False, "Этот стартовый набор можно приобрести только 1 раз на аккаунт!"

            curr = str(off["cost_currency"])
            cost = int(off["cost_amount"])
            await conn.execute("INSERT OR IGNORE INTO users(user_id, balance) VALUES(?, 0)", (uid,))
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))

            if curr == "rub":
                upd = await conn.execute("UPDATE users SET balance=balance-? WHERE user_id=? AND balance>=?", (cost, uid, cost))
                if int(upd.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, f"Недостаточно рублей на балансе (нужно {cost} ₽ — /balance)"
            elif curr == "coins":
                upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
                if int(upd.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, f"Недостаточно монет (нужно {fmt_num(cost)} 🪙)"
            elif curr == "gems":
                await add_gems(uid, -cost, conn=conn)
            else:
                await conn.rollback()
                return False, "Неизвестная валюта набора"

            if int(off["coins_reward"]) > 0:
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(off["coins_reward"]), uid))
            if int(off["gems_reward"]) > 0:
                await add_gems(uid, int(off["gems_reward"]), conn=conn)
            if int(off["vip_days"]) > 0:
                await extend_vip_atomic(conn, uid, int(off["vip_days"]))
            if int(off["tickets_reward"]) > 0:
                await conn.execute(
                    "INSERT INTO case_tickets(user_id, case_key, qty) VALUES(?, 'classic', ?) "
                    "ON CONFLICT(user_id, case_key) DO UPDATE SET qty=qty+excluded.qty",
                    (uid, int(off["tickets_reward"])),
                )

            await conn.execute(
                "INSERT INTO special_offer_purchases(user_id, offer_key, currency, paid_amount, created_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (uid, str(offer_key), curr, cost, now),
            )
            await conn.commit()
            return True, f"🎁 Набор «{off['title']}» успешно активирован!"
        except ValueError as ve:
            await conn.rollback()
            return False, str(ve)
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def redeem_promo_v2(user_id: int, raw_code: str) -> tuple[bool, str]:
    """Активация расширенного промокода с атомарной защитой от повторного ввода и превышения лимита."""
    uid = int(user_id)
    code = (raw_code or "").strip().lstrip("#").upper()
    if not code:
        return False, "Введите корректный промокод."

    async with entity_lock(f"promo:{code}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT * FROM promo_codes_v2 WHERE code=? AND enabled=1", (code,)) as cur:
                p = await cur.fetchone()
            if not p:
                await conn.rollback()
                return False, "Промокод не найден или отключён."
            if int(p["expires_at"] or 0) > 0 and int(p["expires_at"]) < now:
                await conn.rollback()
                return False, "Срок действия промокода истёк."

            ins = await conn.execute(
                "INSERT OR IGNORE INTO promo_uses_v2(code, user_id, used_at) VALUES(?, ?, ?)",
                (code, uid, now),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Вы уже активировали этот промокод!"

            upd = await conn.execute(
                "UPDATE promo_codes_v2 SET used_count=used_count+1 WHERE code=? AND used_count<max_uses",
                (code,),
            )
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Лимит активаций промокода исчерпан!"

            await conn.execute("INSERT OR IGNORE INTO users(user_id, balance) VALUES(?, 0)", (uid,))
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))

            parts: list[str] = []
            if int(p["coins"]) > 0:
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(p["coins"]), uid))
                parts.append(f"+{fmt_num(p['coins'])} 🪙")
            if int(p["rub"]) > 0:
                await conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (int(p["rub"]), uid))
                parts.append(f"+{p['rub']} ₽")
            if int(p["gems"]) > 0:
                await add_gems(uid, int(p["gems"]), conn=conn)
                parts.append(f"+{p['gems']} 💠")
            if int(p["vip_days"]) > 0:
                await extend_vip_atomic(conn, uid, int(p["vip_days"]))
                parts.append(f"VIP +{p['vip_days']} дн.")
            if int(p["tickets"]) > 0:
                await conn.execute(
                    "INSERT INTO case_tickets(user_id, case_key, qty) VALUES(?, 'classic', ?) "
                    "ON CONFLICT(user_id, case_key) DO UPDATE SET qty=qty+excluded.qty",
                    (uid, int(p["tickets"])),
                )
                parts.append(f"🎫×{p['tickets']}")

            await conn.commit()
        finally:
            await conn.close()

    if int(p["xp"]) > 0:
        await levels.add_xp(uid, int(p["xp"]), f"promo:{code}", notify=False)
        parts.append(f"+{p['xp']} XP")

    return True, f"🎉 Промокод #{code} активирован: " + ", ".join(parts)


# ───────────────────── TELEGRAM-ИНТЕРФЕЙС VIP И ДОНАТ-ЦЕНТРА ─────────────────────

async def _render_donate_hub(uid: int) -> tuple[str, Kb]:
    u = await db.get_user(uid) or {"balance": 0}
    prof = await db.get_profile(uid)
    gems = await get_gems(uid)
    until = await vip_until(uid)
    vip_str = f"активен до <b>{fmt_dt(until)} МСК</b>" if until > int(time.time()) else "не активен"

    lines = [
        "💎 <b>Донат-центр и Aurelian VIP</b>\n",
        f"💳 Рублёвый баланс: <b>{u.get('balance', 0)} ₽</b>",
        f"💠 Кристаллы Aurelian: <b>{fmt_num(gems)} 💠</b>",
        f"🪙 Игровые монеты: <b>{fmt_num(prof['coins'])} 🪙</b>",
        f"👑 Статус VIP: {vip_str}\n",
        "<b>Пакеты Aurelian VIP (7 / 30 / 90 дней):</b>",
    ]
    rows: list[list[Btn]] = []
    for days in sorted(config.VIP_DAYS_PLANS.keys()):
        pl = config.VIP_DAYS_PLANS[days]
        lines.append(f"• <b>{days} дн.</b> — {fmt_num(pl['coins'])} 🪙 или {pl['rub']} ₽")
        rows.append([
            Btn(text=f"👑 VIP {days}д ({fmt_num(pl['coins'])} 🪙)", callback_data=f"don2:vip_c:{days}"),
            Btn(text=f"👑 VIP {days}д ({pl['rub']} ₽ баланс)", callback_data=f"don2:vip_r:{days}"),
        ])

    rows.append([
        Btn(text="🔥 Спецпредложения и Наборы", callback_data="don2:offers"),
        Btn(text="💠 Обмен Кристаллов", callback_data="don2:gems"),
    ])
    rows.append([
        Btn(text="🎟 Ввести промокод", callback_data="don2:promo"),
        Btn(text="👥 Реферальные награды", callback_data="don2:ref"),
    ])
    rows.append([
        Btn(text="💳 Пополнить ₽ (СБП / CryptoBot)", callback_data="bal:topup"),
        Btn(text="🎁 VIP-бонус дня", callback_data="vip:daily"),
    ])
    rows.append([Btn(text="◀️ В главное меню", callback_data="menu:back")])
    return "\n".join(lines), Kb(inline_keyboard=rows)


@router.message(Command("vip_shop", "donate_shop"))
async def cmd_donate_hub(message: Message, state: FSMContext):
    await state.clear()
    txt, kb = await _render_donate_hub(message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data == "bal:topup")
async def cb_bal_topup(cq: CallbackQuery, state: FSMContext):
    """💳 Пополнить ₽ — открывает реальное меню пополнения баланса (СБП / CryptoBot / карта)."""
    try:
        from handlers_wallet import _topup_amount_kb
        kb = _topup_amount_kb()
    except Exception:
        kb = Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:wallet")]])
    await cq.answer()
    try:
        await cq.message.edit_text(
            f"➕ <b>Пополнение баланса</b>\n\nВыбери сумму (от {config.TOPUP_MIN}₽ до {fmt_num(config.TOPUP_MAX)}₽):",
            reply_markup=kb,
        )
    except Exception:
        await cq.message.answer(
            f"➕ <b>Пополнение баланса</b>\n\nВыбери сумму (от {config.TOPUP_MIN}₽ до {fmt_num(config.TOPUP_MAX)}₽):",
            reply_markup=kb,
        )


@router.callback_query(F.data == "don2:home")
async def cb_don2_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    txt, kb = await _render_donate_hub(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("don2:vip_c:"))
async def cb_don2_vip_coins(cq: CallbackQuery):
    days = int(cq.data.rsplit(":", 1)[1])
    ok, msg, _ = await purchase_vip_with_balance_or_coins(cq.from_user.id, days, "coins")
    txt, kb = await _render_donate_hub(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("don2:vip_r:"))
async def cb_don2_vip_rub(cq: CallbackQuery):
    days = int(cq.data.rsplit(":", 1)[1])
    ok, msg, _ = await purchase_vip_with_balance_or_coins(cq.from_user.id, days, "rub")
    txt, kb = await _render_donate_hub(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data == "don2:offers")
async def cb_don2_offers(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    async with db.conn.execute("SELECT * FROM special_offers WHERE enabled=1 ORDER BY cost_amount ASC") as cur:
        offers = await cur.fetchall()
    async with db.conn.execute("SELECT offer_key FROM special_offer_purchases WHERE user_id=?", (uid,)) as pcur:
        bought = {str(r["offer_key"]) for r in await pcur.fetchall()}

    lines = ["🔥 <b>Спецпредложения и Выгодные Наборы Aurelian</b>\n"]
    rows: list[list[Btn]] = []
    for o in offers:
        okey = str(o["offer_key"])
        curr_lbl = "₽" if o["cost_currency"] == "rub" else ("🪙" if o["cost_currency"] == "coins" else "💠")
        already = int(o["one_time"]) == 1 and okey in bought
        mark = "✅ Получено" if already else f"{fmt_num(o['cost_amount'])} {curr_lbl}"
        lines.append(f"• <b>{esc(o['title'])}</b> [{mark}]\n  └ {esc(o['description'])}")
        if not already:
            rows.append([Btn(text=f"🎁 Купить: {o['title']} ({mark})", callback_data=f"don2:buy_off:{okey}")])
    rows.append([Btn(text="◀️ В Донат-центр", callback_data="don2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("don2:buy_off:"))
async def cb_don2_buy_offer(cq: CallbackQuery):
    okey = cq.data.rsplit(":", 1)[1]
    ok, msg = await buy_special_offer(cq.from_user.id, okey)
    await cb_don2_offers(cq, toast=msg if ok else None)
    if not ok:
        await cq.answer(msg, show_alert=True)


@router.callback_query(F.data == "don2:gems")
async def cb_don2_gems(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    u = await db.get_user(uid) or {"balance": 0}
    gems = await get_gems(uid)
    lines = [
        "💠 <b>Кристаллы Aurelian (Премиум-валюта)</b>\n",
        f"Ваш баланс: <b>{u.get('balance', 0)} ₽</b> | <b>{fmt_num(gems)} 💠</b>\n",
        "<b>Покупка кристаллов с рублёвого баланса:</b>",
    ]
    rows: list[list[Btn]] = []
    for rub_cost, gem_qty in GEM_PACKS_RUB.items():
        lines.append(f"• {rub_cost} ₽ → <b>{gem_qty} 💠</b>")
        rows.append([Btn(text=f"💠 +{gem_qty} кристаллов за {rub_cost} ₽", callback_data=f"don2:gem_buy:{rub_cost}")])
    lines.append("\n<b>Обмен кристаллов на привилегии:</b>\n• 50 💠 → 25 000 🪙\n• 100 💠 → 3 билета кейсов + 3 дня VIP")
    rows.append([
        Btn(text="🔄 50 💠 → 25 000 🪙", callback_data="don2:gem_ex:coins"),
        Btn(text="🔄 100 💠 → VIP 3д + 🎫×3", callback_data="don2:gem_ex:vip"),
    ])
    rows.append([Btn(text="◀️ В Донат-центр", callback_data="don2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("don2:gem_buy:"))
async def cb_don2_gem_buy(cq: CallbackQuery):
    uid = cq.from_user.id
    rub_cost = int(cq.data.rsplit(":", 1)[1])
    gem_qty = GEM_PACKS_RUB.get(rub_cost)
    if not gem_qty:
        return await cq.answer("Пакет не найден", show_alert=True)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE users SET balance=balance-? WHERE user_id=? AND balance>=?", (rub_cost, uid, rub_cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer(f"Нужно {rub_cost} ₽ на балансе!", show_alert=True)
            await add_gems(uid, gem_qty, conn=conn)
            await conn.commit()
        finally:
            await conn.close()
    await cb_don2_gems(cq, toast=f"💠 Начислено +{gem_qty} кристаллов!")


@router.callback_query(F.data.startswith("don2:gem_ex:"))
async def cb_don2_gem_exchange(cq: CallbackQuery):
    uid = cq.from_user.id
    mode = cq.data.rsplit(":", 1)[1]
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            if mode == "coins":
                await add_gems(uid, -50, conn=conn)
                await conn.execute("UPDATE profiles SET coins=coins+25000 WHERE user_id=?", (uid,))
                msg = "🪙 Получено +25 000 монет!"
            else:
                await add_gems(uid, -100, conn=conn)
                await extend_vip_atomic(conn, uid, 3)
                await conn.execute(
                    "INSERT INTO case_tickets(user_id, case_key, qty) VALUES(?, 'classic', 3) "
                    "ON CONFLICT(user_id, case_key) DO UPDATE SET qty=qty+3",
                    (uid,),
                )
                msg = "👑 Получено +3 дня VIP и 3 билета кейсов!"
            await conn.commit()
        except ValueError as ve:
            await conn.rollback()
            return await cq.answer(str(ve), show_alert=True)
        finally:
            await conn.close()
    await cb_don2_gems(cq, toast=msg)


@router.callback_query(F.data == "don2:promo")
async def cb_don2_promo(cq: CallbackQuery, state: FSMContext):
    await state.set_state(VipDonateFSM.promo_code_input)
    await safe_edit(
        cq.message,
        "🎟 <b>Активация промокода Aurelian RP</b>\n\n"
        "Отправьте промокод сообщением (например: <code>AURELIAN</code>):",
        Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="don2:home")]]),
    )
    await cq.answer()


@router.message(VipDonateFSM.promo_code_input)
async def msg_don2_promo(message: Message, state: FSMContext):
    await state.clear()
    ok, msg = await redeem_promo_v2(message.from_user.id, message.text or "")
    txt, kb = await _render_donate_hub(message.from_user.id)
    await message.answer(f"{'✅' if ok else '⚠️'} <b>{esc(msg)}</b>\n\n{txt}", reply_markup=kb)


@router.callback_query(F.data == "don2:ref")
async def cb_don2_referrals(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    me = await cq.bot.get_me()
    ref_link = f"https://t.me/{me.username}?start=ref_{uid}"
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE referrer_id=?", (uid,)) as cur:
        ref_cnt = int((await cur.fetchone())["cnt"])
    async with db.conn.execute("SELECT milestone FROM referral_milestone_claims WHERE user_id=?", (uid,)) as cur:
        claimed = {int(r["milestone"]) for r in await cur.fetchall()}

    lines = [
        "👥 <b>Реферальная программа Aurelian RP</b>\n",
        f"🔗 Ваша ссылка: <code>{ref_link}</code>",
        f"👤 Приглашено друзей: <b>{ref_cnt}</b> (за каждого друга сразу +{config.REF_REWARD} 🪙)\n",
        "<b>Бонусные рубежи приглашений:</b>",
    ]
    rows: list[list[Btn]] = []
    for target, rew in sorted(REFERRAL_MILESTONES.items()):
        done = target in claimed
        st = "✅ Получено" if done else f"{min(ref_cnt, target)}/{target}"
        lines.append(
            f"• <b>{target} друзей</b> [{st}] → +{fmt_num(rew['coins'])} 🪙, +{rew['gems']} 💠, VIP +{rew['vip_days']} дн."
        )
        if not done and ref_cnt >= target:
            rows.append([Btn(text=f"🎁 Забрать рубеж {target} друзей", callback_data=f"don2:ref_claim:{target}")])
    rows.append([Btn(text="◀️ В Донат-центр", callback_data="don2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("don2:ref_claim:"))
async def cb_don2_ref_claim(cq: CallbackQuery):
    uid = cq.from_user.id
    target = int(cq.data.rsplit(":", 1)[1])
    rew = REFERRAL_MILESTONES.get(target)
    if not rew:
        return await cq.answer("Рубеж не найден", show_alert=True)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE referrer_id=?", (uid,)) as cur:
                cnt = int((await cur.fetchone())["cnt"])
            if cnt < target:
                await conn.rollback()
                return await cq.answer("Недостаточно приглашённых друзей!", show_alert=True)
            ins = await conn.execute(
                "INSERT OR IGNORE INTO referral_milestone_claims(user_id, milestone, claimed_at) VALUES(?, ?, ?)",
                (uid, target, int(time.time())),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Рубеж уже получен!", show_alert=True)
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (rew["coins"], uid))
            await add_gems(uid, rew["gems"], conn=conn)
            await extend_vip_atomic(conn, uid, rew["vip_days"])
            await conn.commit()
        finally:
            await conn.close()
    await cb_don2_referrals(cq, toast=f"🎉 Рубеж {target} друзей получен!")


# ═════════════════════ РАЗДЕЛ 4: КЕЙСЫ, КАТЕГОРИИ, АНИМАЦИЯ, КОЛЛЕКЦИИ, ИСТОРИЯ ═════════════════════

CASE_CATEGORIES: dict[str, str] = {
    "all": "📋 Все",
    "free": "🆓 Бесплатные",
    "classic": "🪙 Классика",
    "premium": "🏎 Премиум",
    "seasonal": "🎄 Сезонные",
}


def classify_case_category(c: dict[str, Any]) -> str:
    if c.get("cat_override"):
        return str(c["cat_override"])
    if int(c.get("price", 0)) <= 0:
        return "free"
    if c.get("months"):
        return "seasonal"
    if int(c.get("price", 0)) >= 2500:
        return "premium"
    return "classic"


async def apply_saved_case_overrides() -> None:
    """Применяет сохранённые админ-настройки цен, категорий, статуса вкл/выкл и весов дропа к cases_data."""
    # Сохраняем исходные эталоны при первом вызове
    for c in cases_data.CASES:
        c.setdefault("_orig_price", c["price"])
        c.setdefault("_orig_loot", [tuple(x) for x in c["loot"]])
        c["enabled"] = True

    async with db.conn.execute("SELECT * FROM case_admin_overrides") as cur:
        rows = await cur.fetchall()
    for r in rows:
        ckey = str(r["case_key"])
        c = cases_data.CASE_BY_KEY.get(ckey)
        if not c:
            continue
        c["enabled"] = bool(int(r["enabled"] if r["enabled"] is not None else 1))
        if r["category"]:
            c["cat_override"] = str(r["category"])
        if r["price_override"] is not None:
            c["price"] = max(0, int(r["price_override"]))
        if r["loot_weights_json"]:
            try:
                wmap = json.loads(r["loot_weights_json"])
                if isinstance(wmap, dict) and wmap:
                    new_loot = []
                    for idx, entry in enumerate(c["_orig_loot"]):
                        w_old, icon, label, rewards = entry
                        w_new = max(1, int(wmap.get(str(idx), w_old)))
                        new_loot.append((w_new, icon, label, rewards))
                    c["loot"] = new_loot
                    c["total_w"] = sum(x[0] for x in new_loot)
            except Exception:
                pass


# Патчим cases.availability и cases.open_cases так, чтобы учитывались enabled, VIP-удача, бонус коллекций и лог дропа!
_ORIG_AVAILABILITY = cases.availability
_ORIG_OPEN_CASES = cases.open_cases


def _aurelian_case_availability(case: dict, level: int) -> tuple[bool, str]:
    if not case.get("enabled", True):
        return False, "🔒 Кейс временно отключён администрацией"
    return _ORIG_AVAILABILITY(case, level)


async def open_cases_safe(uid: int, key: str, qty: int = 1, use_ticket: bool = False) -> dict:
    """Обёртка над cases.open_cases с user_lock, бонусной удачей VIP/коллекций и записью в историю дропа!"""
    uid = int(uid)
    async with user_lock(uid):
        # Подмешиваем бонус удачи от VIP и закрытых коллекций, если персональная удача не задана вручную
        manual_luck = await db.kv_get(f"case_luck:{uid}", "")
        temp_luck_set = False
        if manual_luck == "":
            bonus_luck = 10 if await is_vip(uid) else 0
            async with db.conn.execute(
                "SELECT COALESCE(SUM(bonus_val),0) AS b FROM case_collection_claims WHERE user_id=? AND bonus_type='luck'",
                (uid,),
            ) as bcur:
                brow = await bcur.fetchone()
            bonus_luck += int(brow["b"] or 0) if brow else 0
            if bonus_luck > 0:
                await db.kv_set(f"case_luck:{uid}", str(min(100, bonus_luck)))
                temp_luck_set = True
        try:
            res = await _ORIG_OPEN_CASES(uid, key, qty, use_ticket)
        finally:
            if temp_luck_set:
                await db.conn.execute("DELETE FROM kv WHERE k=?", (f"case_luck:{uid}",))
                await db.conn.commit()

        if res.get("ok"):
            now = int(time.time())
            for icon, label, summ in res.get("rolls", []):
                try:
                    await db.conn.execute(
                        "INSERT INTO case_drop_history(user_id, case_key, reward_kind, reward_label, reward_value, created_at) "
                        "VALUES(?, ?, ?, ?, ?, ?)",
                        (
                            uid,
                            key,
                            "item" if summ.get("items") else ("rub" if summ.get("rub") else "coins"),
                            f"{icon} {label}",
                            int(summ.get("coins", 0)) + int(summ.get("rub", 0)) * 200,
                            now,
                        ),
                    )
                except Exception:
                    pass
            await db.conn.commit()
        return res


cases.availability = _aurelian_case_availability
cases.open_cases = open_cases_safe


async def _render_cases_v2(uid: int, cat: str = "all") -> tuple[str, Kb]:
    await apply_saved_case_overrides()
    lvl_info = await levels.info(uid)
    lvl = int(lvl_info["level"])
    prof = await db.get_profile(uid)
    tickets = await db.tickets_all(uid)

    lines = [
        "📦 <b>Кейс-холл Aurelian RP</b>",
        f"🪙 Монеты: <b>{fmt_num(prof['coins'])}</b> | ⭐ Уровень: <b>{lvl}</b> (скидка −{levels.discount_pct(lvl)}%)\n",
    ]
    cat_btns = [
        Btn(text=("• " + lbl if k == cat else lbl), callback_data=f"cs2:cat:{k}")
        for k, lbl in CASE_CATEGORIES.items()
    ]
    rows: list[list[Btn]] = [cat_btns[:3], cat_btns[3:]]

    shown = 0
    for c in cases_data.CASES:
        if not c.get("enabled", True):
            continue
        ccat = classify_case_category(c)
        if cat != "all" and ccat != cat:
            continue
        shown += 1
        p = cases.price_for(c, lvl)
        price_lbl = "БЕСПЛАТНО" if p == 0 else f"{fmt_num(p)} 🪙"
        t_cnt = tickets.get(c["key"], 0)
        t_note = f" | 🎫×{t_cnt}" if t_cnt else ""
        lines.append(f"• {c['icon']} <b>{c['name']}</b> — <b>{price_lbl}</b>{t_note}\n  └ <i>{esc(c['desc'])}</i>")
        rows.append([Btn(text=f"{c['icon']} {c['name']} ({price_lbl})", callback_data=f"cs2:card:{c['key']}")])

    if shown == 0:
        lines.append("<i>В выбранной категории сейчас нет активных кейсов.</i>")

    rows.append([
        Btn(text="🏺 Коллекции и бонусы", callback_data="cs2:cols"),
        Btn(text="📜 История дропа", callback_data="cs2:hist"),
    ])
    rows.append([
        Btn(text="📊 Моя статистика", callback_data="cs2:stats"),
        Btn(text="◀️ В главное меню", callback_data="menu:back"),
    ])
    return "\n".join(lines), Kb(inline_keyboard=rows)


@router.message(Command("cases_pro", "кейсы_про"))
async def cmd_cases_pro(message: Message):
    txt, kb = await _render_cases_v2(message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("cs2:cat:"))
async def cb_cs2_cat(cq: CallbackQuery):
    cat = cq.data.rsplit(":", 1)[1]
    txt, kb = await _render_cases_v2(cq.from_user.id, cat=cat)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("cs2:card:"))
async def cb_cs2_card(cq: CallbackQuery):
    uid = cq.from_user.id
    ckey = cq.data.rsplit(":", 1)[1]
    c = cases_data.CASE_BY_KEY.get(ckey)
    if not c:
        return await cq.answer("Кейс не найден", show_alert=True)
    lvl = int((await levels.info(uid))["level"])
    p = cases.price_for(c, lvl)
    tickets = await db.tickets_all(uid)
    t_cnt = tickets.get(ckey, 0)

    ch_lines = [f"{rar} {lbl} — <b>{prob:.2f}%</b>" for rar, lbl, prob in cases.chances(c)[:10]]
    txt = (
        f"{c['icon']} <b>{c['name']}</b>\n"
        f"<i>{esc(c['desc'])}</i>\n\n"
        f"💰 Цена открытия: <b>{'Бесплатно' if p == 0 else fmt_num(p) + ' 🪙'}</b>\n"
        f"🎫 Билетов в наличии: <b>{t_cnt}</b>\n\n"
        "<b>Таблица шансов выпадения:</b>\n" + "\n".join(ch_lines)
    )
    rows: list[list[Btn]] = [
        [Btn(text=f"🎬 Открыть с анимацией ×1", callback_data=f"cs2:anim:{ckey}:1:0")],
    ]
    if p > 0:
        rows.append([
            Btn(text=f"⚡ Открыть ×3 ({fmt_num(p*3)} 🪙)", callback_data=f"cs2:anim:{ckey}:3:0"),
            Btn(text=f"🔥 Открыть ×5 ({fmt_num(p*5)} 🪙)", callback_data=f"cs2:anim:{ckey}:5:0"),
        ])
    if t_cnt > 0:
        rows.append([Btn(text=f"🎫 Открыть за билет (есть {t_cnt})", callback_data=f"cs2:anim:{ckey}:1:1")])
    rows.append([Btn(text="◀️ К категориям кейсов", callback_data="cs2:cat:all")])
    await safe_edit(cq.message, txt, Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("cs2:anim:"))
async def cb_cs2_animated_open(cq: CallbackQuery):
    _, _, ckey, qty_s, tick_s = cq.data.split(":", 4)
    qty = int(qty_s)
    use_ticket = tick_s == "1"
    c = cases_data.CASE_BY_KEY.get(ckey)
    if not c:
        return await cq.answer("Кейс не найден", show_alert=True)

    res = await cases.open_cases(cq.from_user.id, ckey, qty=qty, use_ticket=use_ticket)
    if not res.get("ok"):
        return await cq.answer(res.get("error", "Ошибка открытия").replace("<b>", "").replace("</b>", ""), show_alert=True)

    await cq.answer("🎰 Крутим барабан...")
    icons = [entry[1] for entry in c["loot"]] or ["📦", "💎", "👑"]
    # Плавная 2-шаговая анимация прокрутки перед финальным раскрытием приза
    for step in range(2):
        strip = " | ".join(icons[(step + i) % len(icons)] for i in range(min(5, len(icons))))
        try:
            await safe_edit(
                cq.message,
                f"{c['icon']} <b>Открываем «{c['name']}» (×{res['qty']})...</b>\n\n"
                f"🎰 <code>[ {strip} ]</code>\n"
                "<i>Определяем редкость награды...</i>",
                None,
            )
            await asyncio.sleep(0.45)
        except Exception:
            break

    roll_lines = []
    for icon, label, summ in res["rolls"]:
        parts = []
        if summ["coins"]:
            parts.append(f"+{fmt_num(summ['coins'])} 🪙")
        if summ["rub"]:
            parts.append(f"+{summ['rub']} ₽")
        for tk, tv in summ["tickets"].items():
            parts.append(f"🎫×{tv}")
        for ik, first in summ["items"]:
            it = cases_data.ITEMS.get(ik, {})
            parts.append(f"{it.get('icon','🏺')} {it.get('name', ik)}" + (" (НОВОЕ!)" if first else ""))
        roll_lines.append(f"• {icon} <b>{esc(label)}</b>" + (f" → {', '.join(parts)}" if parts else ""))

    tot = res["sum"]
    out = [
        f"🎉 <b>Результат открытия {c['icon']} «{c['name']}» ×{res['qty']}</b>\n",
        *roll_lines,
        f"\n💰 Итого монет: <b>+{fmt_num(tot['coins'])} 🪙</b> | ⭐ Опыт: <b>+{tot['xp']} XP</b>",
        f"🏦 Ваш баланс: <b>{fmt_num(res['balance'])} 🪙</b>",
    ]
    if tot.get("set_bonus"):
        out.append("🏆 <b>Собран полный сет коллекции! Проверьте бонусы в разделе «Коллекции»!</b>")

    kb = Kb(inline_keyboard=[
        [Btn(text=f"🔄 Открыть ещё раз", callback_data=f"cs2:card:{ckey}")],
        [
            Btn(text="📜 История дропа", callback_data="cs2:hist"),
            Btn(text="📦 Все кейсы", callback_data="cs2:cat:all"),
        ],
    ])
    await safe_edit(cq.message, "\n".join(out), kb)


@router.callback_query(F.data == "cs2:cols")
async def cb_cs2_collections(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    have = await db.items_all(uid)
    async with db.conn.execute("SELECT collection_key FROM case_collection_claims WHERE user_id=?", (uid,)) as cur:
        claimed = {str(r["collection_key"]) for r in await cur.fetchall()}

    lines = ["🏺 <b>Коллекции предметов из кейсов и Пассивные бонусы</b>\n"]
    rows: list[list[Btn]] = []
    for skey, sdata in cases_data.ITEM_SETS.items():
        req_items = sdata["items"]
        got = sum(1 for k in req_items if have.get(k, 0) > 0)
        done = skey in claimed
        st = "✅ Бонус активен" if done else f"{got}/{len(req_items)}"
        lines.append(
            f"• {sdata.get('icon','🏺')} <b>{sdata['name']}</b> [{st}]\n"
            f"  └ Награда сета: +{fmt_num(sdata['coins'])} 🪙, +25 💠 и <b>+3 к удаче кейсов навсегда</b>"
        )
        if not done and got == len(req_items):
            rows.append([Btn(text=f"🎁 Активировать бонус «{sdata['name']}»", callback_data=f"cs2:col_claim:{skey}")])
    rows.append([Btn(text="◀️ К кейсам", callback_data="cs2:cat:all")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cs2:col_claim:"))
async def cb_cs2_col_claim(cq: CallbackQuery):
    uid = cq.from_user.id
    skey = cq.data.rsplit(":", 1)[1]
    sdata = cases_data.ITEM_SETS.get(skey)
    if not sdata:
        return await cq.answer("Сет не найден", show_alert=True)
    have = await db.items_all(uid)
    if not all(have.get(k, 0) > 0 for k in sdata["items"]):
        return await cq.answer("Собраны не все предметы этого сета!", show_alert=True)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            ins = await conn.execute(
                "INSERT OR IGNORE INTO case_collection_claims(user_id, collection_key, reward_coins, reward_gems, bonus_type, bonus_val, claimed_at) "
                "VALUES(?, ?, ?, 25, 'luck', 3, ?)",
                (uid, skey, int(sdata["coins"]), int(time.time())),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Бонус уже активирован!", show_alert=True)
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(sdata["coins"]), uid))
            await add_gems(uid, 25, conn=conn)
            await conn.commit()
        finally:
            await conn.close()
    await cb_cs2_collections(cq, toast="🏆 Получено +25 💠 и +3 к удаче кейсов навсегда!")


@router.callback_query(F.data == "cs2:hist")
async def cb_cs2_drop_history(cq: CallbackQuery):
    uid = cq.from_user.id
    async with db.conn.execute(
        "SELECT * FROM case_drop_history WHERE user_id=? ORDER BY id DESC LIMIT 15",
        (uid,),
    ) as cur:
        rows = await cur.fetchall()
    lines = ["📜 <b>История последних выпадений из кейсов</b>\n"]
    if not rows:
        lines.append("Вы ещё не открывали кейсы в новой истории.")
    for r in rows:
        c = cases_data.CASE_BY_KEY.get(str(r["case_key"]), {})
        cname = c.get("name", r["case_key"])
        lines.append(f"• {fmt_dt(r['created_at'])} | <b>{esc(cname)}</b> → {esc(r['reward_label'])} (~{fmt_num(r['reward_value'])} 🪙)")
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ К кейсам", callback_data="cs2:cat:all")]]))
    await cq.answer()


@router.callback_query(F.data == "cs2:stats")
async def cb_cs2_stats(cq: CallbackQuery):
    uid = cq.from_user.id
    async with db.conn.execute(
        "SELECT case_key, opened, spent, won_coins FROM case_stats WHERE user_id=? ORDER BY opened DESC",
        (uid,),
    ) as cur:
        rows = await cur.fetchall()
    have = await db.items_all(uid)
    tot_open = sum(int(r["opened"]) for r in rows)
    tot_spent = sum(int(r["spent"]) for r in rows)
    tot_won = sum(int(r["won_coins"]) for r in rows)
    roi = round((tot_won / tot_spent) * 100, 1) if tot_spent > 0 else 100.0

    lines = [
        "📊 <b>Подробная статистика открытия кейсов</b>\n",
        f"📦 Всего открыто кейсов: <b>{fmt_num(tot_open)}</b>",
        f"💸 Потрачено монет: <b>{fmt_num(tot_spent)} 🪙</b>",
        f"💰 Выиграно монетами: <b>{fmt_num(tot_won)} 🪙</b> (окупаемость {roi}%)",
        f"🏺 Уникальных предметов в коллекции: <b>{sum(1 for v in have.values() if v > 0)} / {len(cases_data.ITEMS)}</b>\n",
        "<b>По каждому кейсу:</b>",
    ]
    for r in rows:
        c = cases_data.CASE_BY_KEY.get(str(r["case_key"]), {})
        lines.append(
            f"• {c.get('icon','📦')} <b>{c.get('name', r['case_key'])}</b>: открыто {r['opened']} | "
            f"потрачено {fmt_num(r['spent'])} | выиграно {fmt_num(r['won_coins'])} 🪙"
        )
    if not rows:
        lines.append("• Пока нет открытых кейсов")
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ К кейсам", callback_data="cs2:cat:all")]]))
    await cq.answer()
