"""VIP-магазин Aurelian: оплата игровыми монетами, СБП или CryptoBot."""
import logging
import time

import aiohttp
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
from db import db
from keyboards import back_kb, payment_review_kb
from media import send_media
from payments import approve_payment
from utils import esc, fmt_num, safe_edit
from vip_system import perks_text, status_line

log = logging.getLogger("aurora.vip")
router = Router()


class VIPFSM(StatesGroup):
    sbp_screenshot = State()


def _vip_kb():
    rows = []
    for days, plan in config.VIP_DAYS_PLANS.items():
        rows.append([
            Btn(text=f"💎 {days} дн. • {fmt_num(plan['coins'])} 🪙", callback_data=f"vip:coins:{days}"),
            Btn(text=f"₽ {days} дн. • {plan['rub']} ₽", callback_data=f"vip:rub:{days}"),
        ])
    rows.append([Btn(text="🎁 Забрать VIP-бонус", callback_data="vip:daily")])
    rows.append([Btn(text="◀️ В меню", callback_data="menu:back")])
    return Kb(inline_keyboard=rows)


async def _show_vip(message: Message, replace: bool = False):
    caption = await perks_text(message.chat.id if message.chat.type == "private" else message.from_user.id)
    return await send_media(message, "vip", caption, _vip_kb(), replace=replace)


@router.message(Command("vip"), F.chat.type == "private")
async def cmd_vip(message: Message, state: FSMContext):
    await state.clear()
    await _show_vip(message)


@router.callback_query(F.data == "menu:vip")
async def cb_vip(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await _show_vip(cq.message, replace=True)
    await cq.answer()


@router.callback_query(F.data.startswith("vip:coins:"))
async def cb_vip_coins(cq: CallbackQuery):
    try:
        days = int(cq.data.rsplit(":", 1)[1])
        plan = config.VIP_DAYS_PLANS[days]
    except (ValueError, KeyError):
        return await cq.answer("Тариф не найден", show_alert=True)
    order_id = await db.vip_create_coin_order(cq.from_user.id, days, plan["coins"])
    kb = Kb(inline_keyboard=[
        [Btn(text="✅ Подтвердить покупку", callback_data=f"vip:confirm:{order_id}")],
        [Btn(text="◀️ Отмена", callback_data="menu:vip")],
    ])
    await cq.message.answer(
        f"💎 <b>Покупка AURELIAN VIP</b>\n\nСрок: <b>{days} дней</b>\nЦена: <b>{fmt_num(plan['coins'])} 🪙</b>\n\n"
        "После подтверждения монеты будут списаны, а срок VIP добавится к текущему.", reply_markup=kb
    )
    await cq.answer()


@router.callback_query(F.data.startswith("vip:confirm:"))
async def cb_vip_confirm(cq: CallbackQuery):
    try:
        order_id = int(cq.data.rsplit(":", 1)[1])
    except ValueError:
        return await cq.answer("Некорректный заказ", show_alert=True)
    ok, msg, until = await db.vip_complete_coin_order(order_id, cq.from_user.id)
    if not ok:
        return await cq.answer(msg, show_alert=True)
    await cq.message.edit_text(
        f"👑 <b>AURELIAN VIP активирован!</b>\n\n{await status_line(cq.from_user.id)}\n\nВсе преимущества уже действуют.",
        reply_markup=back_kb("menu:vip"),
    )
    await cq.answer("VIP активирован!")


@router.callback_query(F.data.startswith("vip:rub:"))
async def cb_vip_rub(cq: CallbackQuery):
    try:
        days = int(cq.data.rsplit(":", 1)[1])
        plan = config.VIP_DAYS_PLANS[days]
    except (ValueError, KeyError):
        return await cq.answer("Тариф не найден", show_alert=True)
    rows = []
    if config.SBP_PHONE:
        rows.append([Btn(text="📱 СБП", callback_data=f"vip:sbp:{days}")])
    if config.CRYPTO_TOKEN:
        rows.append([Btn(text="🪙 CryptoBot", callback_data=f"vip:crypto:{days}")])
    rows.append([Btn(text="◀️ Назад", callback_data="menu:vip")])
    if not config.SBP_PHONE and not config.CRYPTO_TOKEN:
        return await cq.answer("Оплата рублями пока не настроена администратором", show_alert=True)
    await cq.message.answer(
        f"💎 <b>AURELIAN VIP за рубли</b>\n\nСрок: <b>{days} дней</b>\nСтоимость: <b>{plan['rub']} ₽</b>\n\nВыбери способ оплаты:",
        reply_markup=Kb(inline_keyboard=rows),
    )
    await cq.answer()


@router.callback_query(F.data.startswith("vip:sbp:"))
async def cb_vip_sbp(cq: CallbackQuery, state: FSMContext):
    try:
        days = int(cq.data.rsplit(":", 1)[1])
        plan = config.VIP_DAYS_PLANS[days]
    except (ValueError, KeyError):
        return await cq.answer("Тариф не найден", show_alert=True)
    if not config.SBP_PHONE:
        return await cq.answer("СБП не настроен", show_alert=True)
    await state.set_state(VIPFSM.sbp_screenshot)
    await state.update_data(vip_days=days)
    await cq.message.answer(
        f"📱 <b>Оплата VIP через СБП</b>\n\nПереведи <b>{plan['rub']} ₽</b> по номеру:\n<code>{esc(config.SBP_PHONE)}</code>\n\n"
        "После оплаты отправь сюда фото чека. Администратор проверит его и активирует VIP."
    )
    await cq.answer()


@router.message(VIPFSM.sbp_screenshot, F.chat.type == "private", F.photo)
async def vip_sbp_photo(message: Message, state: FSMContext, bot):
    data = await state.get_data()
    days = int(data.get("vip_days") or 0)
    plan = config.VIP_DAYS_PLANS.get(days)
    if not plan:
        await state.clear()
        return await message.answer("Тариф устарел. Открой /vip и создай новую заявку.")
    pid = await db.create_payment(message.from_user.id, days, plan["rub"], "sbp")
    await db.update_payment(pid, kind="vip", photo_file_id=message.photo[-1].file_id)
    await db.log(message.from_user.id, "vip_payment_create", f"#{pid} {days} days / {plan['rub']} RUB")
    await state.clear()
    try:
        await bot.send_photo(
            config.OWNER_ID,
            photo=message.photo[-1].file_id,
            caption=(f"💎 <b>Заявка на AURELIAN VIP</b>\n\n#{pid}\n👤 <code>{message.from_user.id}</code> {esc(message.from_user.full_name)}\n"
                     f"Срок: <b>{days} дней</b>\nСумма: <b>{plan['rub']} ₽</b>"),
            reply_markup=payment_review_kb(pid),
        )
    except Exception:
        log.exception("Не удалось отправить VIP-чек владельцу")
        await message.answer("⚠️ Не удалось отправить чек администратору. Напиши в поддержку, номер заявки: " + str(pid))
        return
    await message.answer(f"✅ Чек отправлен администратору. Заявка №{pid}. VIP включится после проверки оплаты.")


@router.message(VIPFSM.sbp_screenshot, F.chat.type == "private")
async def vip_sbp_wrong(message: Message):
    await message.answer("📸 Отправь фото чека, чтобы администратор мог проверить оплату.")


@router.callback_query(F.data.startswith("vip:crypto:"))
async def cb_vip_crypto(cq: CallbackQuery):
    try:
        days = int(cq.data.rsplit(":", 1)[1])
        plan = config.VIP_DAYS_PLANS[days]
    except (ValueError, KeyError):
        return await cq.answer("Тариф не найден", show_alert=True)
    if not config.CRYPTO_TOKEN:
        return await cq.answer("CryptoBot не настроен", show_alert=True)
    try:
        from handlers_user import get_usd_rate, rub_to_usd
        usd = rub_to_usd(plan["rub"], await get_usd_rate())
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://pay.crypt.bot/api/createInvoice",
                headers={"Crypto-Pay-API-Token": config.CRYPTO_TOKEN},
                json={"asset": "USDT", "amount": str(usd), "description": f"Aurelian VIP на {days} дней",
                      "payload": f"vip:{cq.from_user.id}:{days}", "expires_in": 3600},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                data = await response.json()
        if not data.get("ok"):
            raise RuntimeError(str(data))
        invoice = data["result"]
        pid = await db.create_payment(cq.from_user.id, days, plan["rub"], "crypto")
        await db.update_payment(pid, kind="vip", invoice_id=str(invoice.get("invoice_id", "")))
        await db.log(cq.from_user.id, "vip_payment_create", f"#{pid} CryptoBot {days} days")
        await cq.message.answer(
            f"🪙 <b>CryptoBot • AURELIAN VIP</b>\n\nСрок: <b>{days} дней</b>\nСумма: <b>{usd}$</b>\n\nОплати счёт, затем нажми «Проверить оплату».",
            reply_markup=Kb(inline_keyboard=[
                [Btn(text="💳 Оплатить", url=invoice["bot_invoice_url"])],
                [Btn(text="🔄 Проверить оплату", callback_data=f"vip:check:{pid}")],
            ]),
        )
    except Exception:
        log.exception("Не удалось создать CryptoBot invoice для VIP")
        await cq.answer("Не удалось создать счёт. Попробуй СБП или позже", show_alert=True)
        return
    await cq.answer()


@router.callback_query(F.data.startswith("vip:check:"))
async def cb_vip_check(cq: CallbackQuery, bot):
    try:
        pid = int(cq.data.rsplit(":", 1)[1])
    except ValueError:
        return await cq.answer("Некорректный платёж", show_alert=True)
    payment = await db.get_payment(pid)
    if not payment or payment["user_id"] != cq.from_user.id or payment.get("kind") != "vip":
        return await cq.answer("Платёж не найден", show_alert=True)
    if payment["status"] != "pending":
        return await cq.answer("Платёж уже обработан", show_alert=True)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://pay.crypt.bot/api/getInvoices",
                headers={"Crypto-Pay-API-Token": config.CRYPTO_TOKEN},
                params={"invoice_ids": payment["invoice_id"]},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                data = await response.json()
        paid = data["result"]["items"][0]["status"] == "paid"
    except Exception:
        log.exception("Ошибка проверки VIP-платежа %s", pid)
        return await cq.answer("Не удалось проверить оплату. Попробуй позже", show_alert=True)
    if not paid:
        return await cq.answer("Оплата пока не поступила", show_alert=True)
    ok, result = await approve_payment(pid, bot)
    if not ok:
        return await cq.answer(result, show_alert=True)
    await cq.message.edit_text("✅ <b>Оплата подтверждена!</b> AURELIAN VIP активирован.", reply_markup=back_kb("menu:vip"))
    await cq.answer("VIP активирован!")


@router.callback_query(F.data == "vip:daily")
async def cb_vip_daily(cq: CallbackQuery):
    ok, msg, balance = await db.vip_claim_daily(cq.from_user.id, config.VIP_DAILY_BONUS)
    if not ok:
        return await cq.answer(msg, show_alert=True)
    await cq.message.answer(
        f"🎁 VIP-бонус получен: <b>+{fmt_num(config.VIP_DAILY_BONUS)} 🪙</b>\nБаланс: <b>{fmt_num(balance)} 🪙</b>"
    )
    await cq.answer("Бонус начислен")
