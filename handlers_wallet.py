"""Кошелёк: баланс ₽, пополнение, оплата с баланса, промокоды бота и друзья (рефералы).

• 💳 Баланс (/balance): сумма, «➕ Пополнить» (СБП вручную / CryptoBot авто), история, покупка пакета с баланса.
• Пополнение СБП: чек уходит владельцу с кнопками ✅/❌ (те же, что у обычных платежей).
• 🎟 Промокод (/promo КОД): монеты 🪙 или ₽ на баланс. Создаёт владелец: Админ-панель → 🎟 Промокоды.
• 👥 Друзья (/ref): личная ссылка; за каждого нового друга — монеты (config.REF_REWARD / REF_WELCOME).
"""
import datetime
import logging
import re

import aiohttp
from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
from handlers_sales import effective_package
from db import db
from handlers_user import get_usd_rate, rub_to_usd
from keyboards import back_kb, payment_review_kb
from payments import pay_with_balance
from utils import esc, fmt_num, fmt_wait, safe_edit

log = logging.getLogger("aurora.wallet")
router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE
_MSK = datetime.timezone(datetime.timedelta(hours=3))
_bot_username: dict = {}


class TopupFSM(StatesGroup):
    amount = State()
    screenshot = State()


class PromoFSM(StatesGroup):
    code = State()


class PromoAdminFSM(StatesGroup):
    data = State()


def not_cmd(m: Message) -> bool:
    return not (m.text or "").startswith("/")


# ═══════════════════════ БАЛАНС ═══════════════════════
async def _wallet_view(user_id: int, full_name: str, username):
    user = await db.get_or_create_user(user_id, username, full_name)
    prof = await db.get_profile(user_id)
    text = (f"💳 <b>Баланс</b>\n\n💰 Деньги: <b>{fmt_num(user['balance'])}₽</b>\n🪙 Игровые монеты: <b>{fmt_num(prof['coins'])}</b>\n\n"
            f"Баланс в ₽ можно пополнить и тратить на покупку донат-пакетов — без скриншотов и ожидания админа.")
    kb = Kb(inline_keyboard=[
        [Btn(text="➕ Пополнить баланс", callback_data="wal:topup"), Btn(text="💎 Купить пакет", callback_data="menu:donate")],
        [Btn(text="🧾 История", callback_data="wal:hist"), Btn(text="🎟 Промокод", callback_data="promo:enter")],
        [Btn(text="◀️ Назад", callback_data="menu:back")],
    ])
    return text, kb


@router.message(Command("balance", "баланс", "wallet"), PRIVATE)
async def cmd_balance(message: Message, state: FSMContext):
    await state.clear()
    text, kb = await _wallet_view(message.from_user.id, message.from_user.full_name, message.from_user.username)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "menu:wallet")
async def cb_wallet(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = await _wallet_view(cq.from_user.id, cq.from_user.full_name, cq.from_user.username)
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data == "wal:hist")
async def cb_hist(cq: CallbackQuery):
    items = await db.user_payments(cq.from_user.id, 10)
    st = {"approved": "✅", "pending": "⏳", "rejected": "❌", "failed": "⚠️", "processing": "⏳"}
    meth = {"sbp": "СБП", "crypto": "Crypto", "balance": "с баланса"}
    lines = ["🧾 <b>История операций</b>\n"]
    for p in items:
        kind = "➕ пополнение" if p.get("kind") == "topup" else "💎 пакет"
        when = datetime.datetime.fromtimestamp(p["created_at"], _MSK).strftime("%d.%m %H:%M")
        lines.append(f"{st.get(p['status'], '•')} {when} • {kind} {p['price_rub']}₽ ({meth.get(p['method'], p['method'])})")
    if not items:
        lines.append("Пока пусто.")
    await safe_edit(cq.message, "\n".join(lines), back_kb("menu:wallet"))
    await cq.answer()


# ═══════════════════════ ПОПОЛНЕНИЕ ═══════════════════════
def _topup_amount_kb() -> Kb:
    row = [Btn(text=f"{a}₽", callback_data=f"top:amt:{a}") for a in config.TOPUP_PRESETS]
    return Kb(inline_keyboard=[row[:3], row[3:], [Btn(text="✍️ Своя сумма", callback_data="top:custom")],
                               [Btn(text="◀️ Назад", callback_data="menu:wallet")]])


@router.callback_query(F.data == "wal:topup")
async def cb_topup(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(cq.message, f"➕ <b>Пополнение баланса</b>\n\nВыбери сумму (от {config.TOPUP_MIN}₽ до {fmt_num(config.TOPUP_MAX)}₽):", _topup_amount_kb())
    await cq.answer()


@router.callback_query(F.data == "top:custom")
async def cb_topup_custom(cq: CallbackQuery, state: FSMContext):
    await state.set_state(TopupFSM.amount)
    await safe_edit(cq.message, f"✍️ Напиши сумму пополнения числом (от {config.TOPUP_MIN} до {config.TOPUP_MAX}):", back_kb("wal:topup"))
    await cq.answer()


def _method_kb(rub: int, usd: float) -> Kb:
    rows = []
    if config.CRYPTO_TOKEN:
        rows.append([Btn(text=f"🪙 CryptoBot (авто) — ~{usd}$", callback_data=f"top:crypto:{rub}")])
    rows.append([Btn(text="📱 СБП (вручную)", callback_data=f"top:sbp:{rub}")])
    rows.append([Btn(text="◀️ Назад", callback_data="wal:topup")])
    return Kb(inline_keyboard=rows)


async def _show_methods(target, rub: int, edit: bool):
    usd = rub_to_usd(rub, await get_usd_rate())
    text = f"➕ <b>Пополнение на {rub}₽</b>\n\nВыбери способ оплаты:"
    if edit:
        await safe_edit(target, text, _method_kb(rub, usd))
    else:
        await target.answer(text, reply_markup=_method_kb(rub, usd))


@router.callback_query(F.data.regexp(r"^top:amt:\d+$"))
async def cb_topup_amt(cq: CallbackQuery):
    rub = int(cq.data.split(":")[2])
    if not config.TOPUP_MIN <= rub <= config.TOPUP_MAX:
        return await cq.answer("Недопустимая сумма", show_alert=True)
    await _show_methods(cq.message, rub, True)
    await cq.answer()


@router.message(TopupFSM.amount, PRIVATE, not_cmd)
async def topup_amount_msg(message: Message, state: FSMContext):
    raw = (message.text or "").strip().replace(" ", "")
    if not raw.isdigit() or not config.TOPUP_MIN <= int(raw) <= config.TOPUP_MAX:
        return await message.answer(f"❌ Нужно целое число от {config.TOPUP_MIN} до {config.TOPUP_MAX}.")
    await state.clear()
    await _show_methods(message, int(raw), False)


async def _cooldown_alert(cq: CallbackQuery) -> bool:
    cd = await db.get_cooldown(cq.from_user.id)
    if cd > 0:
        await cq.answer(f"⏳ Следующую операцию можно через {fmt_wait(cd)}.", show_alert=True)
        return True
    return False


@router.callback_query(F.data.regexp(r"^top:sbp:\d+$"))
async def cb_topup_sbp(cq: CallbackQuery, state: FSMContext):
    if await _cooldown_alert(cq):
        return
    rub = int(cq.data.split(":")[2])
    if not config.TOPUP_MIN <= rub <= config.TOPUP_MAX:
        return await cq.answer("Недопустимая сумма", show_alert=True)
    if not config.SBP_PHONE:
        return await cq.answer("СБП временно недоступен", show_alert=True)
    await state.set_state(TopupFSM.screenshot)
    await state.update_data(rub=rub)
    await safe_edit(cq.message, f"📱 <b>Пополнение через СБП</b>\n\nСумма: <b>{rub}₽</b>\nНомер:\n<code>{esc(config.SBP_PHONE)}</code>\n\n"
                                f"Переведи и отправь сюда <b>скриншот чека</b>. После проверки баланс пополнится.", back_kb("wal:topup"))
    await cq.answer()


@router.message(TopupFSM.screenshot, PRIVATE, F.photo)
async def topup_photo(message: Message, state: FSMContext, bot: Bot):
    cd = await db.get_cooldown(message.from_user.id)
    if cd > 0:
        await state.clear()
        return await message.answer(f"⏳ Следующую операцию можно через {fmt_wait(cd)}.")
    rub = (await state.get_data()).get("rub")
    await state.clear()
    if not rub:
        return await message.answer("Что-то пошло не так, начни заново: /balance")
    pid = await db.create_payment(message.from_user.id, rub, rub, "sbp")
    await db.update_payment(pid, photo_file_id=message.photo[-1].file_id, kind="topup")
    await db.log(message.from_user.id, "topup_create", f"#{pid} SBP {rub}₽")
    try:
        sent = await bot.send_photo(
            config.OWNER_ID, photo=message.photo[-1].file_id,
            caption=(f"➕ <b>Пополнение баланса (СБП)</b>\n\n#{pid}\n👤 <code>{message.from_user.id}</code> {esc(message.from_user.full_name)}\n"
                     f"💰 Зачислить: <b>{rub}₽</b>"),
            reply_markup=payment_review_kb(pid))
        await db.update_payment(pid, admin_msg_id=sent.message_id)
    except Exception:
        log.exception("send to owner failed")
    await message.answer("✅ Чек отправлен админу. Как только он проверит — баланс пополнится.")


@router.message(TopupFSM.screenshot, PRIVATE, not_cmd)
async def topup_wrong(message: Message):
    await message.answer("📸 Отправь <b>фото</b> чека.")


@router.callback_query(F.data.regexp(r"^top:crypto:\d+$"))
async def cb_topup_crypto(cq: CallbackQuery):
    if await _cooldown_alert(cq):
        return
    rub = int(cq.data.split(":")[2])
    if not config.CRYPTO_TOKEN or not config.TOPUP_MIN <= rub <= config.TOPUP_MAX:
        return await cq.answer("Способ недоступен", show_alert=True)
    usd = rub_to_usd(rub, await get_usd_rate())
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post("https://pay.crypt.bot/api/createInvoice",
                              headers={"Crypto-Pay-API-Token": config.CRYPTO_TOKEN},
                              json={"asset": "USDT", "amount": str(usd), "description": f"Пополнение {rub}₽",
                                    "payload": f"t:{cq.from_user.id}:{rub}", "expires_in": 3600},
                              timeout=aiohttp.ClientTimeout(total=10)) as r:
                data = await r.json()
        if not data.get("ok"):
            raise RuntimeError(str(data))
        inv = data["result"]
        pid = await db.create_payment(cq.from_user.id, rub, rub, "crypto")
        await db.update_payment(pid, invoice_id=str(inv.get("invoice_id", "")), kind="topup")
        await db.log(cq.from_user.id, "topup_create", f"#{pid} CRYPTO {rub}₽")
        await safe_edit(cq.message, f"🪙 <b>CryptoBot</b>\n\nПополнение: <b>{rub}₽</b> (~{usd}$)\n\nОплати и нажми «Проверить».",
                        Kb(inline_keyboard=[[Btn(text="💳 Оплатить", url=inv["bot_invoice_url"])],
                                            [Btn(text="🔄 Проверить", callback_data=f"crypto:check:{pid}")]]))
    except Exception:
        log.exception("crypto topup invoice failed")
        await safe_edit(cq.message, "⚠️ CryptoBot недоступен. Попробуй СБП.",
                        Kb(inline_keyboard=[[Btn(text="📱 СБП", callback_data=f"top:sbp:{rub}")]]))
    await cq.answer()


# ═══════════════════════ ОПЛАТА С БАЛАНСА ═══════════════════════
@router.callback_query(F.data.regexp(r"^method:bal:\d+(?::\d+)?$"))
async def cb_pay_balance_ask(cq: CallbackQuery):
    parts = cq.data.split(":")
    rub = int(parts[2])
    charged_rub = int(parts[3]) if len(parts) > 3 else rub
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg:
        return await cq.answer("Пакет не найден", show_alert=True)
    cd = await db.get_cooldown(cq.from_user.id)
    if cd > 0:
        return await cq.answer(f"⏳ Следующую покупку можно через {fmt_wait(cd)}.", show_alert=True)
    user = await db.get_or_create_user(cq.from_user.id, cq.from_user.username, cq.from_user.full_name)
    _new_rub, donate, _bonus_coins, virts = await effective_package(rub)
    charged_rub = _new_rub if charged_rub <= 0 else charged_rub
    if user["balance"] < charged_rub:
        return await cq.answer(f"Не хватает {charged_rub - user['balance']}₽. Пополни баланс.", show_alert=True)
    virt = f"\n• Вирты: <b>{virts}</b>" if virts else ""
    await safe_edit(cq.message,
                    f"💳 <b>Оплата с баланса</b>\n\nПакет: <b>{donate} доната</b>{virt}\nСпишем: <b>{charged_rub}₽</b>\n"
                    f"Баланс сейчас: <b>{user['balance']}₽</b> → останется <b>{user['balance'] - charged_rub}₽</b>\n\nПодтвердить покупку?",
                    Kb(inline_keyboard=[[Btn(text="✅ Купить", callback_data=f"bal:buy:{rub}:{charged_rub}"), Btn(text="◀️ Отмена", callback_data=f"buy:{rub}")]]))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^bal:buy:\d+(?::\d+)?$"))
async def cb_pay_balance(cq: CallbackQuery, bot: Bot):
    parts = cq.data.split(":")
    rub = int(parts[2])
    charged_rub = int(parts[3]) if len(parts) > 3 else rub
    cd = await db.get_cooldown(cq.from_user.id)
    if cd > 0:
        return await cq.answer(f"⏳ Следующую покупку можно через {fmt_wait(cd)}.", show_alert=True)
    ok, err = await pay_with_balance(cq.from_user.id, rub, bot, charged_rub)
    if not ok:
        return await cq.answer(err, show_alert=True)
    user = await db.get_user(cq.from_user.id)
    await safe_edit(cq.message, f"✅ <b>Покупка оплачена с баланса!</b>\nСписано {charged_rub}₽, осталось <b>{user['balance']}₽</b>.\nБонус-код — в сообщении выше ⬆️",
                    Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]))
    await cq.answer("Готово")


# ═══════════════════════ ПРОМОКОДЫ (игрок) ═══════════════════════
async def redeem_promo(user_id: int, code: str) -> str:
    code = code.strip().upper()
    status, promo = await db.promo_redeem(code, user_id)
    if status == "nocode":
        return "❌ Такого промокода нет."
    if status == "used":
        return "⚠️ Ты уже активировал этот промокод."
    if status == "exhausted":
        return "😔 Промокод уже закончился — все активации израсходованы."
    amount = promo["amount"]
    if promo["kind"] == "balance":
        await db.add_balance(user_id, amount)
        await db.log(user_id, "promo", f"{code} +{amount}₽")
        return f"🎉 Промокод <b>{esc(code)}</b> активирован!\n💰 На баланс зачислено <b>{fmt_num(amount)}₽</b>"
    await db.add_coins(user_id, amount)
    await db.log(user_id, "promo", f"{code} +{amount} coins")
    return f"🎉 Промокод <b>{esc(code)}</b> активирован!\n🪙 Начислено <b>{fmt_num(amount)}</b> монет"


@router.message(Command("promo", "промо", "промокод"), PRIVATE)
async def cmd_promo(message: Message, state: FSMContext):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        await state.clear()
        return await message.answer(await redeem_promo(message.from_user.id, parts[1]))
    await state.set_state(PromoFSM.code)
    await message.answer("🎟 Отправь промокод одним сообщением:", reply_markup=back_kb("menu:wallet"))


@router.callback_query(F.data == "promo:enter")
async def cb_promo_enter(cq: CallbackQuery, state: FSMContext):
    await state.set_state(PromoFSM.code)
    await safe_edit(cq.message, "🎟 Отправь промокод одним сообщением:", back_kb("menu:wallet"))
    await cq.answer()


@router.message(PromoFSM.code, PRIVATE, not_cmd)
async def promo_code_msg(message: Message, state: FSMContext):
    code = (message.text or "").strip()
    if not code or len(code) > 40:
        return await message.answer("❌ Пришли промокод текстом.")
    await state.clear()
    await message.answer(await redeem_promo(message.from_user.id, code),
                         reply_markup=Kb(inline_keyboard=[[Btn(text="💳 Баланс", callback_data="menu:wallet")]]))


# ═══════════════════════ ДРУЗЬЯ (рефералы) ═══════════════════════
async def _ref_link(bot: Bot, seq_id: int) -> str:
    if "name" not in _bot_username:
        _bot_username["name"] = (await bot.get_me()).username
    return f"https://t.me/{_bot_username['name']}?start=ref{seq_id}"


async def _ref_view(bot: Bot, user_id: int, full_name: str, username):
    user = await db.get_or_create_user(user_id, username, full_name)
    n = await db.count_referrals(user_id)
    text = (f"👥 <b>Пригласи друзей</b>\n\nЗа каждого нового игрока, который запустит бота по твоей ссылке:\n"
            f"• ты получаешь <b>{fmt_num(config.REF_REWARD)}</b> 🪙\n• друг получает <b>{fmt_num(config.REF_WELCOME)}</b> 🪙\n\n"
            f"🔗 Твоя ссылка:\n<code>{await _ref_link(bot, user['seq_id'])}</code>\n\n"
            f"👤 Приглашено друзей: <b>{n}</b>\n🪙 Заработано: <b>{fmt_num(n * config.REF_REWARD)}</b>")
    return text, back_kb("menu:back")


@router.message(Command("ref", "друзья", "реф"), PRIVATE)
async def cmd_ref(message: Message, bot: Bot):
    text, kb = await _ref_view(bot, message.from_user.id, message.from_user.full_name, message.from_user.username)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "menu:ref")
async def cb_ref(cq: CallbackQuery, bot: Bot):
    text, kb = await _ref_view(bot, cq.from_user.id, cq.from_user.full_name, cq.from_user.username)
    await safe_edit(cq.message, text, kb)
    await cq.answer()


# ═══════════════════════ ПРОМОКОДЫ (админ-панель, владелец) ═══════════════════════
KIND_TXT = {"coins": "🪙 монеты", "balance": "💰 баланс ₽"}


async def _promo_admin_view():
    items = await db.promo_list()
    rows = [[Btn(text=f"🗑 {p['code']} • {p['amount']}{'₽' if p['kind'] == 'balance' else '🪙'} • {p['used']}/{p['max_uses'] or '∞'}",
                 callback_data=f"promo:del:{p['code']}")] for p in items]
    rows.append([Btn(text="➕ Монеты 🪙", callback_data="promo:new:coins"), Btn(text="➕ Баланс ₽", callback_data="promo:new:balance")])
    rows.append([Btn(text="◀️ Назад", callback_data="admin:panel")])
    text = ("🎟 <b>Промокоды</b>\n\nИгрок вводит код в боте (/promo КОД или Баланс → Промокод) и получает награду.\n"
            "Строка = код • награда • использовано/лимит. Нажми на строку, чтобы удалить код.\n\n"
            + ("Пока кодов нет." if not items else f"Всего кодов: {len(items)}"))
    return text, Kb(inline_keyboard=rows)


@router.callback_query(F.data == "promo:admin")
async def cb_promo_admin(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await cq.answer("⛔ Только владелец", show_alert=True)
    await state.clear()
    text, kb = await _promo_admin_view()
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("promo:new:"))
async def cb_promo_new(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return
    kind = cq.data.split(":")[2]
    if kind not in KIND_TXT:
        return await cq.answer()
    await state.set_state(PromoAdminFSM.data)
    await state.update_data(kind=kind)
    await safe_edit(cq.message,
                    f"➕ Новый промокод: {KIND_TXT[kind]}\n\nПришли одной строкой: <code>КОД СУММА ЛИМИТ</code>\n"
                    f"Например: <code>SUMMER 500 100</code> — код SUMMER даёт 500 и работает для первых 100 человек.\n"
                    f"Лимит <code>0</code> = без ограничений. Один человек может активировать код только раз.",
                    back_kb("promo:admin"))
    await cq.answer()


@router.message(PromoAdminFSM.data, PRIVATE, not_cmd)
async def promo_new_msg(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not re.fullmatch(r"[A-Za-z0-9_\-]{3,24}", parts[0]) or not parts[1].isdigit() or not parts[2].isdigit():
        return await message.answer("❌ Формат: <code>КОД СУММА ЛИМИТ</code> (код — латиница/цифры 3–24 символа, сумма и лимит — числа).")
    code, amount, limit = parts[0].upper(), int(parts[1]), int(parts[2])
    if not 0 < amount <= 10 ** 9:
        return await message.answer("❌ Сумма должна быть больше 0.")
    kind = (await state.get_data()).get("kind", "coins")
    if not await db.promo_create(code, kind, amount, limit):
        return await message.answer("⚠️ Такой код уже есть. Придумай другой.")
    await state.clear()
    await db.log(message.from_user.id, "promo_create", f"{code} {kind} {amount} limit={limit}")
    await message.answer(f"✅ Промокод <code>{code}</code> создан: {KIND_TXT[kind]} • {fmt_num(amount)} • лимит {limit or '∞'}",
                         reply_markup=Kb(inline_keyboard=[[Btn(text="🎟 К промокодам", callback_data="promo:admin")]]))


@router.callback_query(F.data.startswith("promo:del:"))
async def cb_promo_del(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return
    code = cq.data.split(":", 2)[2]
    await db.promo_delete(code)
    await db.log(cq.from_user.id, "promo_delete", code)
    text, kb = await _promo_admin_view()
    await safe_edit(cq.message, text, kb)
    await cq.answer("Удалён")
