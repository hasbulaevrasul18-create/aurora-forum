import logging
import re
import time

import aiohttp
from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
import levels
from db import db
from handlers_sales import donate_kb_sale, effective_package, sale_banner
from keyboards import back_kb, donate_kb, main_menu_kb, method_kb, payment_review_kb
from media import send_media
from payments import approve_payment
from utils import esc, fmt_wait, post_label, safe_edit
from vip_system import status_line

log = logging.getLogger("aurora")
router = Router()
_rate_cache = {"rate": config.USD_FALLBACK_RATE, "ts": 0}


async def get_usd_rate():
    now = time.time()
    if now - _rate_cache["ts"] < config.RATE_CACHE_TTL:
        return _rate_cache["rate"]
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(config.RATE_API, timeout=aiohttp.ClientTimeout(total=5)) as r:
                data = await r.json()
        rate = float(data["rates"]["USD"])
        _rate_cache.update(rate=rate, ts=now)
        return rate
    except Exception:
        _rate_cache["ts"] = now
        return _rate_cache["rate"]


def rub_to_usd(rub, rate):
    return max(0.01, round(rub * rate, 2))


async def check_subs(bot: Bot, user_id: int):
    not_subbed = []
    for ch in await db.get_channels():
        try:
            m = await bot.get_chat_member(ch["chat_id"], user_id)
            if m.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                not_subbed.append(ch)
            elif m.status == ChatMemberStatus.RESTRICTED and not getattr(m, "is_member", True):
                not_subbed.append(ch)
        except Exception:
            not_subbed.append(ch)
    return not_subbed


def subs_keyboard(not_subbed):
    kb = [[InlineKeyboardButton(text=f"📢 {ch['title']}", url=ch.get("invite") or "https://t.me/")] for ch in not_subbed]
    kb.append([InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check_subs")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def profile_text(user):
    stats = await db.user_payment_stats(user["user_id"])
    prof = await db.get_profile(user["user_id"])
    posts = await db.user_posts_active(user["user_id"])
    leaders = [post_label(p["kind"], p["title"], p["level"]) for p in posts if p["kind"] == "leader"]
    admins = [post_label(p["kind"], p["title"], p["level"]) for p in posts if p["kind"] == "admin"]
    nick = user.get("game_nick")
    warns = await db.warn_count_user(user["user_id"]) if posts else 0
    warn_line = f"⚠️ Выговоры: <b>{warns}/{config.WARN_LIMIT}</b>\n" if warns else ""
    gems_val = 0
    active_title = ""
    try:
        from aurelian_core import get_gems
        gems_val = await get_gems(user["user_id"])
        async with db.conn.execute("SELECT title_label FROM player_active_title WHERE user_id=?", (user["user_id"],)) as tcur:
            trow = await tcur.fetchone()
            if trow and trow["title_label"]:
                active_title = str(trow["title_label"])
    except Exception:
        pass
    title_line = f"🎖 Титул: <b>{esc(active_title)}</b>\n" if active_title else ""
    return (
        f"👤 <b>Профиль Aurelian RP</b>\n\n"
        f"🆔 ID: <code>{user['seq_id']}</code>\n"
        f"👤 User ID: <code>{user['user_id']}</code>\n"
        f"🎮 Ник: <b>{esc(nick) if nick else '— не указан'}</b>\n"
        f"{title_line}"
        f"💰 Баланс: <b>{user['balance']}₽</b>\n"
        f"🪙 Монеты: <b>{prof['coins']}</b> | 💠 Кристаллы: <b>{gems_val}</b>\n"
        f"{await status_line(user['user_id'])}\n"
        f"{await levels.short_line(user['user_id'])}\n"
        f"⭐ Репутация: <b>{prof['rep']}</b>\n"
        f"👥 Приглашено друзей: <b>{await db.count_referrals(user['user_id'])}</b>\n"
        f"👑 Лидер: <b>{esc(', '.join(leaders)) if leaders else '—'}</b>\n"
        f"🛡 Админ: <b>{esc(', '.join(admins)) if admins else '—'}</b>\n"
        f"{warn_line}\n"
        f"📊 Покупки:\n✅ Одобрено: {stats.get('approved', 0)}\n❌ Отклонено: {stats.get('rejected', 0)}"
    )


async def show_profile(message: Message, user):
    await message.answer(await profile_text(user), reply_markup=main_menu_kb(user["user_id"]))


async def _donate_cooldown(cq: CallbackQuery) -> bool:
    """Кулдаун доната: после одобрения 2 мин, после отклонения 5 мин (config). True — ещё рано."""
    cd = await db.get_cooldown(cq.from_user.id)
    if cd > 0:
        await cq.answer(f"⏳ Следующую покупку можно через {fmt_wait(cd)}.", show_alert=True)
        return True
    return False


class SBP(StatesGroup):
    waiting_screenshot = State()


class NickFSM(StatesGroup):
    waiting = State()


NICK_RE = re.compile(r"^[^\s/]{3,32}$")


async def ask_nick(message: Message, state: FSMContext):
    """После /start (если ник ещё не указан) и по кнопке «Сменить ник»."""
    await state.set_state(NickFSM.waiting)
    await message.answer(
        "🎮 <b>Напиши свой игровой ник</b> с сервера (например, <code>Ivan_Petrov</code>).\n\n"
        "Он нужен для заявок и выдачи должностей. Одним сообщением, без пробелов.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⏭ Пропустить", callback_data="nick:skip")]]))


@router.message(NickFSM.waiting, F.chat.type == ChatType.PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def nick_save(message: Message, state: FSMContext):
    nick = (message.text or "").strip()
    if not NICK_RE.match(nick):
        return await message.answer("✍️ Ник — 3–32 символа, без пробелов. Напиши ещё раз (например, <code>Ivan_Petrov</code>) или нажми «Пропустить».")
    await state.clear()
    await db.get_or_create_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    await db.set_nick(message.from_user.id, nick)
    await db.log(message.from_user.id, "nick_set", nick)
    await message.answer(f"✅ Ник сохранён: <b>{esc(nick)}</b>",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👤 В профиль", callback_data="menu:profile")]]))


@router.callback_query(F.data == "nick:skip")
async def cb_nick_skip(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await cq.message.delete()
    except Exception:
        pass
    await cq.answer("Ник можно указать позже: кнопка «🎮 Сменить ник» или /nick")


@router.callback_query(F.data == "menu:nick")
async def cb_nick(cq: CallbackQuery, state: FSMContext):
    await ask_nick(cq.message, state)
    await cq.answer()


@router.message(Command("nick", "ник"), F.chat.type == ChatType.PRIVATE)
async def cmd_nick(message: Message, state: FSMContext):
    await ask_nick(message, state)


async def _gate(bot, user_id):
    """None если подписан на всё, иначе клавиатура подписок."""
    ns = await check_subs(bot, user_id)
    return subs_keyboard(ns) if ns else None


async def _handle_referral(message: Message, bot: Bot, user: dict):
    """/start ref<ID в боте> — первый запуск по ссылке друга: монеты обоим."""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].startswith("ref") or not parts[1][3:].isdigit():
        return
    inviter = await db.get_user_by_seq(int(parts[1][3:]))
    if not inviter:
        return
    if inviter["user_id"] == user["user_id"]:
        # человек открыл СВОЮ ссылку — профиль не трогаем, просто сообщаем
        await message.answer("ℹ️ Это ваша реферальная ссылка. Отправьте её друзьям — за каждого нового друга вы получите монеты 🪙")
        return "self"
    if not await db.set_referrer(user["user_id"], inviter["user_id"]):
        return
    await db.add_coins(inviter["user_id"], config.REF_REWARD)
    await db.add_coins(user["user_id"], config.REF_WELCOME)
    await db.log(user["user_id"], "referral", f"inviter={inviter['user_id']}")
    try:
        await message.answer(f"🎁 Ты пришёл по приглашению — тебе начислено <b>{config.REF_WELCOME}</b> 🪙!")
        await bot.send_message(inviter["user_id"],
                               f"👥 По твоей ссылке пришёл новый игрок: <b>{esc(user['full_name'])}</b>\n🪙 Тебе начислено <b>{config.REF_REWARD}</b> монет!")
    except Exception:
        pass


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot, state: FSMContext):
    if message.chat.type != ChatType.PRIVATE:
        me = await bot.get_me()
        return await message.reply(f"Напиши мне в лс: @{me.username}\nВсе команды для чата — /help")
    await state.clear()
    user = await db.get_or_create_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    first_start = not await db.is_starter(message.from_user.id)
    await db.record_starter(message.from_user.id, message.from_user.username, message.from_user.full_name)
    if first_start:
        await _handle_referral(message, bot, user)
    elif (message.text or "").split(maxsplit=1)[1:2] == [f"ref{user['seq_id']}"]:
        # повторный /start по своей ссылке
        await message.answer("ℹ️ Это ваша реферальная ссылка. Отправьте её друзьям — за каждого нового друга вы получите монеты 🪙")
    kb = await _gate(bot, message.from_user.id)
    if kb:
        return await message.answer("👋 Привет!\n\nПодпишись на каналы ниже:", reply_markup=kb)
    await show_profile(message, user)
    await send_media(message, "home", "🌌 <b>Добро пожаловать в AURELIAN RP BOT!</b>\nИграй, развивайся, собирай имущество и открывай новые возможности.")
    if not user.get("game_nick"):
        await ask_nick(message, state)


@router.callback_query(F.data == "check_subs")
async def cb_check_subs(cq: CallbackQuery, bot: Bot, state: FSMContext):
    user = await db.get_or_create_user(cq.from_user.id, cq.from_user.username, cq.from_user.full_name)
    if await check_subs(bot, cq.from_user.id):
        return await cq.answer("❌ Ты ещё не подписался!", show_alert=True)
    await cq.answer("✅ Подписка подтверждена!")
    try:
        await cq.message.delete()
    except Exception:
        pass
    await show_profile(cq.message, user)
    if not user.get("game_nick"):
        await ask_nick(cq.message, state)


@router.message(Command("profile", "профиль"), F.chat.type == ChatType.PRIVATE)
async def cmd_profile(message: Message):
    user = await db.get_or_create_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    await show_profile(message, user)


@router.callback_query(F.data.in_({"menu:profile", "menu:back"}))
async def cb_profile(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    user = await db.get_or_create_user(cq.from_user.id, cq.from_user.username, cq.from_user.full_name)
    await safe_edit(cq.message, await profile_text(user), main_menu_kb(cq.from_user.id))
    await cq.answer()


HELP_TEXT = (
    "ℹ️ <b>Помощь</b>\n\n"
    "<b>Личка:</b> /start, /profile, /donate, /support (поддержка), /chat (чат с админом)\n"
    "/nick — указать игровой ник, /apply — подать заявку на лидера / админа, /balance — баланс и пополнение, /promo КОД — промокод, /ref — пригласить друга\n\n"
    "<b>Модерация чата</b> (владелец чата):\n"
    "/ban, /unban, /mute, /unmute — по reply или @user, время: 10m, 2h, 1d\n"
    "/роль @user Название — выдать роль (только владелец чата), /roles — кто на каких ролях, /unrole — снять\n\n"
    "<b>Игры и развлечения</b> — жми «🎮 Игры и фишки» / «🎁 Бонусы и заработок» или /help в чате."
)


@router.callback_query(F.data == "menu:help")
async def cb_help(cq: CallbackQuery):
    await safe_edit(cq.message, HELP_TEXT, back_kb())
    await cq.answer()


@router.message(Command("donate"), F.chat.type == ChatType.PRIVATE)
async def cmd_donate(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    kb = await _gate(bot, message.from_user.id)
    if kb:
        return await message.answer("🔒 Сначала подпишись:", reply_markup=kb)
    banner = await sale_banner()
    header = ("💎 <b>Выбери пакет:</b>" + ("\n\n" + banner if banner else ""))
    await send_media(message, "donate", header, await donate_kb_sale(message.from_user.id))


@router.callback_query(F.data == "menu:donate")
async def cb_donate(cq: CallbackQuery, state: FSMContext, bot: Bot):
    await state.clear()
    kb = await _gate(bot, cq.from_user.id)
    if kb:
        await safe_edit(cq.message, "🔒 Сначала подпишись:", kb)
        return await cq.answer()
    banner = await sale_banner()
    header = ("💎 <b>Выбери пакет:</b>" + ("\n\n" + banner if banner else ""))
    await send_media(cq.message, "donate", header, await donate_kb_sale(cq.from_user.id), replace=True)
    await cq.answer()


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(cq: CallbackQuery):
    rub = int(cq.data.split(":")[1])
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg:
        return await cq.answer("Пакет не найден", show_alert=True)
    if await _donate_cooldown(cq):
        return
    rate = await get_usd_rate()
    new_rub, donate, bonus_coins, virts = await effective_package(rub)
    virt  = f"\n• Вирты: <b>{virts}</b>" if virts else ""
    bcoins = f"\n• 🪙 Монеты в подарок: <b>{bonus_coins}</b>" if bonus_coins else ""
    disc_line = (f"\n🏷 <s>{rub}₽</s> → <b>{new_rub}₽</b>" if new_rub < rub else "")
    await safe_edit(
        cq.message,
        f"💰 <b>Пакет {rub}₽</b>{disc_line}\n\n• Донат: <b>{donate}</b>{virt}{bcoins}\n\nВыбери способ:",
        method_kb(rub, new_rub, rub_to_usd(new_rub, rate), (await db.get_or_create_user(cq.from_user.id, cq.from_user.username, cq.from_user.full_name))["balance"]),
    )
    await cq.answer()


@router.callback_query(F.data.startswith("method:sbp:"))
async def cb_method_sbp(cq: CallbackQuery, state: FSMContext):
    if await _donate_cooldown(cq):
        return
    parts = cq.data.split(":")
    rub = int(parts[2])
    charged_rub = int(parts[3]) if len(parts) > 3 else rub
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg:
        return await cq.answer("Пакет не найден", show_alert=True)
    if not config.SBP_PHONE:
        return await cq.answer("СБП временно недоступен", show_alert=True)
    await state.set_state(SBP.waiting_screenshot)
    await state.update_data(rub=rub, charged_rub=charged_rub)
    await safe_edit(
        cq.message,
        f"📱 <b>СБП</b>\n\nСумма: <b>{charged_rub}₽</b>\nНомер:\n<code>{esc(config.SBP_PHONE)}</code>\n\nОтправь <b>скриншот чека</b> сюда.",
        back_kb("menu:donate"),
    )
    await cq.answer()


@router.message(SBP.waiting_screenshot, F.photo)
async def sbp_photo(message: Message, state: FSMContext, bot: Bot):
    cd = await db.get_cooldown(message.from_user.id)
    if cd > 0:
        await state.clear()
        return await message.answer(f"⏳ Следующую покупку можно через {fmt_wait(cd)}.")
    data = await state.get_data()
    await state.clear()
    rub = data.get("rub")
    charged_rub = int(data.get("charged_rub") or rub or 0)
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg:
        return await message.answer("Что-то пошло не так, начни заново: /donate")
    _new_rub, donate, _bonus_coins, virts = await effective_package(rub)
    charged_rub = _new_rub if charged_rub <= 0 else charged_rub
    pid = await db.create_payment(message.from_user.id, donate, charged_rub, "sbp", virts)
    await db.update_payment(pid, photo_file_id=message.photo[-1].file_id)
    await db.log(message.from_user.id, "payment_create", f"#{pid} SBP {rub}₽")
    virt = f" + {virts} вирт" if virts else ""
    try:
        sent = await bot.send_photo(
            config.OWNER_ID, photo=message.photo[-1].file_id,
            caption=f"💳 <b>Оплата (СБП)</b>\n\n#{pid}\n👤 <code>{message.from_user.id}</code> {esc(message.from_user.full_name)}\n💰 <b>{charged_rub}₽</b> → {donate} доната{virt}",
            reply_markup=payment_review_kb(pid),
        )
        await db.update_payment(pid, admin_msg_id=sent.message_id)
    except Exception:
        log.exception("send to owner failed")
    await message.answer("✅ Чек отправлен админу. Как только он проверит — придёт бонус-код.")


@router.message(SBP.waiting_screenshot)
async def sbp_wrong(message: Message):
    await message.answer("📸 Отправь <b>фото</b> чека.")


@router.callback_query(F.data.startswith("method:crypto:"))
async def cb_method_crypto(cq: CallbackQuery):
    if await _donate_cooldown(cq):
        return
    parts = cq.data.split(":")
    rub = int(parts[2])
    charged_rub = int(parts[3]) if len(parts) > 3 else rub
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg or not config.CRYPTO_TOKEN:
        return await cq.answer("Способ недоступен", show_alert=True)
    _new_rub, donate, _bonus_coins, virts = await effective_package(rub)
    charged_rub = _new_rub if charged_rub <= 0 else charged_rub
    usd = rub_to_usd(charged_rub, await get_usd_rate())
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(
                "https://pay.crypt.bot/api/createInvoice",
                headers={"Crypto-Pay-API-Token": config.CRYPTO_TOKEN},
                json={"asset": "USDT", "amount": str(usd), "description": f"{donate} доната",
                      "payload": f"u:{cq.from_user.id}:{rub}:{charged_rub}", "expires_in": 3600},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                data = await r.json()
        if not data.get("ok"):
            raise RuntimeError(str(data))
        inv = data["result"]
        pid = await db.create_payment(cq.from_user.id, donate, charged_rub, "crypto", virts)
        await db.update_payment(pid, invoice_id=str(inv.get("invoice_id", "")))
        await db.log(cq.from_user.id, "payment_create", f"#{pid} CRYPTO {rub}₽")
        await safe_edit(
            cq.message,
            f"🪙 <b>CryptoBot</b>\n\nСумма: <b>{charged_rub}₽</b> (~{usd}$)\n\nОплати и нажми «Проверить».",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💳 Оплатить", url=inv["bot_invoice_url"])],
                [InlineKeyboardButton(text="🔄 Проверить", callback_data=f"crypto:check:{pid}")],
            ]),
        )
    except Exception:
        log.exception("crypto invoice failed")
        await safe_edit(
            cq.message, "⚠️ CryptoBot недоступен. Попробуй СБП.",
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📱 СБП", callback_data=f"method:sbp:{rub}")]]),
        )
    await cq.answer()


@router.callback_query(F.data.startswith("crypto:check:"))
async def cb_crypto_check(cq: CallbackQuery, bot: Bot):
    pid = int(cq.data.split(":")[2])
    p = await db.get_payment(pid)
    if not p or p["user_id"] != cq.from_user.id:
        return await cq.answer("Платёж не найден", show_alert=True)
    if p["status"] != "pending":
        return await cq.answer("Платёж уже обработан", show_alert=True)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(
                "https://pay.crypt.bot/api/getInvoices",
                headers={"Crypto-Pay-API-Token": config.CRYPTO_TOKEN},
                params={"invoice_ids": p["invoice_id"]},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                data = await r.json()
        status = data["result"]["items"][0]["status"]
    except Exception:
        return await cq.answer("Ошибка проверки, попробуй позже", show_alert=True)
    if status != "paid":
        return await cq.answer("Оплата пока не поступила", show_alert=True)
    ok, msg = await approve_payment(pid, bot)
    if ok:
        await safe_edit(cq.message, "✅ Оплата подтверждена! Код отправлен выше.")
        await cq.answer()
    else:
        await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("copy:"))
async def cb_copy(cq: CallbackQuery):
    await cq.answer(f"Код: {cq.data.split(':', 1)[1]}", show_alert=True)
