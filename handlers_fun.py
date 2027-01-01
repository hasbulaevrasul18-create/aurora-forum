"""Развлечения в стиле Iris: бонусы, казино, дуэли, браки, репутация, топы, РП, мини-игры."""
import asyncio
import datetime
import random
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import casino_stats
import config
import levels
import luck
from db import db
from keyboards import back_kb, games_menu_kb
from middlewares import today_str
from utils import esc, fmt_num, mention, safe_edit
from vip_system import income_bonus, is_vip

router = Router()
GROUP_F = F.chat.type.in_({"group", "supergroup"})
MEDALS = ["🥇", "🥈", "🥉"] + [f"{i}." for i in range(4, 51)]

RANKS = [
    (0, "🌱 Новичок"), (50, "🙂 Участник"), (200, "🔥 Активист"), (500, "⭐ Завсегдатай"),
    (1000, "🏅 Старожил"), (3000, "👑 Легенда чата"), (10000, "🌌 Бог чата"),
]

GAMES_HELP = (
    "🎮 <b>Игры и фишки</b>\n\n"
    "<b>🪙 Экономика</b>\n"
    "/daily — ежедневный бонус (серия = больше монет)\n"
    "/me — профиль, свой баланс ₽ и игровые монеты (ответом — чужой профиль без ₽)\n"
    "/transfer 100 — перевод монет (ответом, @ником или по ID; «руб» — рубли с баланса)\n"
    "/rich — топ богачей\n"
    "/business — 🏙 бизнесы, дома и машины\n"    "/work taxi — 💼 работа и зарплата\n"
    "/vip — 👑 AURELIAN VIP: +25% к заработку, +10% XP, скидки и ежедневный бонус\n"
    "/crime — 🕶 рискованное дело\n"
    "/rob — 🥷 ограбить игрока (ответом)\n"
    "/race — 🏎 гонка (ответом)\n"
    "/trade 500 — 🤝 обмен монетами (ответом)\n"
    "/clan — 👑 кланы и общая казна\n"
    "/clanpanel — панель клана; /clan_apply ID — заявка; /clan_apps — заявки\n"
    "/clan_salary — зарплаты пяти рангов; /clan_payroll — выплата раз в месяц\n"
    "/clan_role — назначить ранг ответом на сообщение; /clan_wars — войны\n"
    "/luxury — 💎 яхты, самолёты и роскошь\n"
    "/tasks — 📜 задания дня\n"
    "/achievements — 🏅 достижения\n"
    "/season — 🌟 сезонный прогресс; /seasonpass — пропуск на 100 уровней\n"

    "/house — 🏠 мои дома / покупка дома\n"
    "/cars — 🚗 мой гараж / покупка машины\n\n"
    "<b>🎰 Азарт</b>\n"
    "/slots 100 — слот-машина (777 = x10)\n"
    "/coin 50 орёл — монетка\n"
    "/duel 200 — дуэль на костях (ответом на сообщение)\n"
    "Ставку можно писать «все».\n\n"
    "<b>🕹 Анимированные игры</b> (команда без ставки покажет кнопки, или /games)\n"
    "/mines 100 — 💣 сапёр 4×3 (кнопки)\n"
    "/crash 100 — 🚀 ракета, успей забрать\n"
    "/wheel 100 — 🎡 колесо удачи\n"
    "/scratch 100 — 🎟 скретч-карта\n"
    "/darts, /basket, /football, /bowling — 🎯🏀⚽🎳\n"
    "/twodice 100 — 🎲 угадай сумму двух кубиков\n"
    "/blackjack 100 — 🃏 блэкджек (21)\n"
    "/tower 100 — 🗼 башня, поднимайся и забирай\n"
    "/roulette 100 красное — 🎰 рулетка (или число 0–36)\n"
    "/hilo 100 — 🃏 Хай-Лоу: карта выше или ниже?\n\n"
    "<b>🎁 Бонусы и заработок без ставок</b>\n"
    "/chest — 🎁 ежедневный сундук (серия дней = больше награда и бонусы за 3/7/14/30 дней)\n"
    "/fish — 🎣 рыбалка, /dig — ⛏ шахта (раз в полчаса / час)\n"
    "/weektop — 🏆 топ казино за неделю с призами\n"
    "/jackpots — 🔔 последние большие выигрыши, /jackfeed on|off — лента в этом чате\n\n"
    "<b>📦 Кейсы и ⭐ уровни</b>\n"
    "/cases — 20 кейсов (монеты, опыт, билеты, предметы, редко ₽ на баланс); <code>/case 3 5</code> — открыть №3 ×5\n"
    "/level — уровень и опыт, /toplevel — топ по уровню\n"
    "/collection — коллекция предметов, /tickets — билеты на кейсы\n\n"
    "<b>⚔️ Турниры в чате</b>\n"
    "/tourney 500 — турнир со взносом 500 🪙 (регистрация 3 мин, банк делят призёры)\n\n"
    "<b>💞 Социальное</b>\n"
    "/marry — предложить брак (ответом)\n"
    "/divorce — развод, /marriages — пары чата\n"
    "<b>+</b> или «спасибо» ответом — повысить репутацию, <b>-</b> — понизить\n"
    "/reptop — топ репутации\n\n"
    "<b>📊 Активность</b>\n"
    "/top — топ чата, /top день — топ дня\n\n"
    "<b>🎭 РП-действия</b> (ответом): обнять, поцеловать, ударить, погладить, пнуть, "
    "укусить, похвалить, пожать руку, дать пять, угостить\n\n"
    "<b>🎲 Мини-игры</b>\n"
    "/who текст — «кто тут …»\n"
    "/chance текст — шанс события\n"
    "/rate что-то — оценка 0–10\n"
    "/iq — твой IQ на сегодня\n"
    "/ball вопрос — шар судьбы\n"
    "/choose пицца или суши — выбор\n"
    "/roll — кубик, /roll 100 — число"
)


# ───────────────────────── helpers ─────────────────────────
def reply_user(m: Message):
    ru = m.reply_to_message.from_user if m.reply_to_message else None
    return ru if ru and not ru.is_bot else None


async def ensure(u):
    return await db.get_or_create_user(u.id, u.username, u.full_name)


def rank_of(msgs: int) -> str:
    title = RANKS[0][1]
    for need, name in RANKS:
        if msgs >= need:
            title = name
    return title


async def parse_bet(m: Message, raw: str | None):
    word = (raw or "").split()[0].lower() if raw and raw.strip() else ""
    prof = await db.get_profile(m.from_user.id)
    if word in ("all", "все", "всё", "ва-банк", "вабанк"):
        bet = min(prof["coins"], config.MAX_BET)
    elif word.isdigit():
        bet = int(word)
    else:
        await m.reply("❌ Укажи ставку числом, например <code>100</code> или «все»")
        return None
    if bet < 10:
        await m.reply("❌ Минимальная ставка — 10 🪙")
        return None
    if bet > config.MAX_BET:
        await m.reply(f"❌ Максимальная ставка — {fmt_num(config.MAX_BET)} 🪙")
        return None
    if bet > prof["coins"]:
        await m.reply(f"❌ Не хватает монет. У тебя {fmt_num(prof['coins'])} 🪙 — забери /daily")
        return None
    return bet


# ───────────────────────── help ─────────────────────────
@router.message(Command("help", "помощь", "команды"))
async def cmd_help(m: Message):
    text = GAMES_HELP
    if m.chat.type == "private" and m.from_user.id == config.OWNER_ID:
        text += "\n\n<b>🛠 Команды владельца</b>\n/admin — старая админ-панель\n/adminplus — расширенный центр управления\n/backup_settings — настройки резервных копий\n/security_report — подозрительные операции игровой экономики"
    await m.answer(text)


@router.callback_query(F.data == "menu:games")
async def cb_games(cq: CallbackQuery):
    await safe_edit(cq.message, GAMES_HELP, games_menu_kb())
    await cq.answer()


# ───────────────────────── daily ─────────────────────────
async def do_daily(user_id: int):
    """Возвращает (ok, текст)."""
    p = await db.get_profile(user_id)
    now = int(time.time())
    left = p["last_daily"] + 86400 - now
    if left > 0:
        return False, f"⏳ Бонус уже получен. Приходи через {left // 3600} ч {left % 3600 // 60} мин."
    streak = p["streak"] + 1 if now - p["last_daily"] < 172800 and p["last_daily"] else 1
    bonus = config.DAILY_BASE + config.DAILY_STREAK_STEP * min(streak - 1, config.DAILY_STREAK_MAX)
    bonus = await income_bonus(user_id, bonus)
    if not await db.claim_daily(user_id, p["last_daily"], now, streak, bonus):
        return False, "⏳ Бонус уже получен."
    p = await db.get_profile(user_id)
    await levels.add_xp(user_id, config.XP_DAILY, "daily")      # о новом уровне сообщит личным сообщением
    return True, (f"🎁 <b>Ежедневный бонус: +{bonus} 🪙</b> • ⭐ +{config.XP_DAILY} XP\n"
                  f"🔥 Серия: <b>{streak}</b> дн. (чем длиннее серия — тем больше бонус)\n"
                  f"💰 Баланс: <b>{fmt_num(p['coins'])}</b> 🪙")


@router.message(Command("daily", "бонус", "ежедневка"))
async def cmd_daily(m: Message):
    _, text = await do_daily(m.from_user.id)
    await m.reply(text)


@router.callback_query(F.data == "menu:daily")
async def cb_daily(cq: CallbackQuery):
    ok, text = await do_daily(cq.from_user.id)
    plain = text.replace("<b>", "").replace("</b>", "")
    await cq.answer(plain, show_alert=True)


# ───────────────────────── профиль ─────────────────────────
@router.message(Command("me", "я", "profile", "профиль", "whoami"), GROUP_F)
async def cmd_me(m: Message):
    tu = reply_user(m) or m.from_user
    u = await ensure(tu)
    prof = await db.get_profile(tu.id)
    st = await db.get_chat_stat(m.chat.id, tu.id)
    rank_pos = await db.chat_rank(m.chat.id, tu.id)
    role = await db.get_role(m.chat.id, tu.id)
    lines = [f"👤 <b>{mention(tu.id, u['full_name'])}</b>"]
    # Рублёвый кошелёк показываем только владельцу профиля, чтобы ответом
    # на чужое сообщение нельзя было раскрыть баланс игрока всему чату.
    if tu.id == m.from_user.id:
        lines.append(f"💰 Баланс: <b>{fmt_num(int(u.get('balance') or 0))} ₽</b>")
    nick = u.get("game_nick")
    if nick:
        lines.append(f"🎮 Ник: <b>{esc(nick)}</b>")
    if role:
        lines.append(f"🎭 Роль: <b>{esc(role)}</b>")
    if await is_vip(tu.id):
        lines.append("👑 <b>AURELIAN VIP</b>")
    lines += [
        f"🏅 Звание: {rank_of(st['msgs'])}",
        f"💬 Сообщений: <b>{fmt_num(st['msgs'])}</b> (сегодня: {st['day_msgs'] if st['day'] == today_str() else 0}) • #{rank_pos} в чате",
        f"🪙 Игровые монеты: <b>{fmt_num(prof['coins'])}</b>",
        await levels.short_line(tu.id),
        f"⭐ Репутация: <b>{prof['rep']:+d}</b>",
        f"🎰 Побед: {prof['wins']} • Поражений: {prof['losses']}",
    ]
    sp = await db.get_spouse(m.chat.id, tu.id)
    if sp:
        su = await db.get_user(sp["spouse"])
        days = max(0, (int(time.time()) - sp["since"]) // 86400)
        lines.append(f"💍 В браке с {mention(sp['spouse'], su['full_name'] if su else str(sp['spouse']))} ({days} дн.)")
    await m.reply("\n".join(lines))


# ───────────────────────── топы ─────────────────────────
def _board(title, rows, key, suffix=""):
    if not rows:
        return None
    out = [title, ""]
    for i, r in enumerate(rows):
        out.append(f"{MEDALS[i]} {esc(r['full_name'])} — <b>{fmt_num(r[key])}</b>{suffix}")
    return "\n".join(out)


async def send_top(m: Message, day: bool):
    rows = await db.top_chat(m.chat.id, today_str() if day else None, 10)
    text = _board("🏆 <b>Топ чата за сегодня</b>" if day else "🏆 <b>Топ чата за всё время</b>", rows, "n", " 💬")
    await m.reply(text or "Пока тихо — пишите больше, статистика копится 😉")


@router.message(Command("top", "топ"), GROUP_F)
async def cmd_top(m: Message, command: CommandObject):
    await send_top(m, (command.args or "").strip().lower() in ("день", "day", "сегодня", "today"))


async def rich_text():
    rows = await db.top_coins(10)
    return _board("💰 <b>Топ богачей</b>", rows, "coins", " 🪙") or "Пока никто не разбогател. Начни с /daily!"


@router.message(Command("rich", "богачи", "топмонет"))
async def cmd_rich(m: Message):
    await m.reply(await rich_text())


@router.callback_query(F.data == "menu:rich")
async def cb_rich(cq: CallbackQuery):
    await safe_edit(cq.message, await rich_text(), back_kb())
    await cq.answer()


@router.message(Command("reptop", "топреп"))
async def cmd_reptop(m: Message):
    rows = await db.top_rep(10)
    await m.reply(_board("⭐ <b>Топ репутации</b>", rows, "rep") or "Ни у кого пока нет репутации. Ответь «+» на сообщение!")


# ───────────────────────── переводы ─────────────────────────
TRANSFER_HELP = (
    "💸 <b>Перевод</b>\n\n"
    "<b>Монеты 🪙</b> (комиссия {fee}%):\n"
    "• ответом на сообщение: <code>/transfer 100</code>\n"
    "• по нику: <code>/transfer @user 100</code>\n"
    "• по ID: <code>/transfer 8020516073 100</code> или <code>/transfer #12 100</code>\n\n"
    "<b>Рубли ₽ с баланса</b> (без комиссии) — добавь «руб»:\n"
    "<code>/transfer @user 50 руб</code>\n\n"
    "Работает и в чате, и в личке с ботом. Получатель должен хотя бы раз запускать бота / писать при нём."
)
_RUB_WORDS = {"руб", "рубль", "рублей", "рубля", "р", "₽", "rub", "баланс", "bal"}


async def _transfer_target(m: Message, tokens: list[str]):
    """Определяет получателя и сумму. Вернёт (user_dict|None, amount|None, is_rub, ошибка)."""
    is_rub = any(t.lower() in _RUB_WORDS for t in tokens)
    tokens = [t for t in tokens if t.lower() not in _RUB_WORDS]
    ru = reply_user(m)
    target = None
    amount = None
    if ru:                                   # перевод ответом на сообщение: все числа — это сумма
        target = await ensure(ru)
        nums = [t for t in tokens if t.isdigit()]
        amount = int(nums[0]) if nums else None
    else:
        words = [t for t in tokens if not t.isdigit()]      # @ник, #12, игровой ник
        nums = [t for t in tokens if t.isdigit()]
        query = None
        if words:
            query = words[0]
            amount = int(nums[0]) if nums else None
        elif len(nums) >= 2:                                # «ID сумма»
            query, amount = nums[0], int(nums[1])
        if query:
            target = await db.find_user(query)
            if target is None:
                return None, amount, is_rub, f"❌ Не нашёл «{esc(query)}». Человек должен хотя бы раз запустить бота."
    if target is None:
        return None, amount, is_rub, "NEED_TARGET"
    return target, amount, is_rub, None


@router.message(Command("transfer", "дать", "перевод", "pay", "send"))
async def cmd_transfer(m: Message, command: CommandObject, bot: Bot):
    tokens = (command.args or "").split()
    if not tokens:
        return await m.reply(TRANSFER_HELP.format(fee=int(config.TRANSFER_FEE * 100)))
    sender = m.from_user
    await ensure(sender)
    target, amount, is_rub, err = await _transfer_target(m, tokens)
    if err == "NEED_TARGET":
        return await m.reply("❌ Кому переводим? Ответь на сообщение человека или укажи @ник / ID.\n\n"
                             + TRANSFER_HELP.format(fee=int(config.TRANSFER_FEE * 100)))
    if err:
        return await m.reply(err)
    if target is None or amount is None:
        return await m.reply("❌ Укажи сумму числом: <code>/transfer 100</code>")
    if target["user_id"] == sender.id:
        return await m.reply("🙃 Самому себе переводить смысла нет")
    if await db.bl_check(target["user_id"]):
        return await m.reply("🚫 Этому человеку нельзя переводить.")
    to_name = mention(target["user_id"], target.get("full_name") or target.get("username") or str(target["user_id"]))
    from_name = mention(sender.id, sender.full_name)
    if is_rub:
        if amount < 1:
            return await m.reply("❌ Минимум 1 ₽")
        if not await db.take_balance(sender.id, amount):
            return await m.reply("❌ Не хватает рублей на балансе. Проверь /balance")
        await db.add_balance(target["user_id"], amount)
        await db.log(sender.id, "balance_transfer", f"to={target['user_id']} amount={amount}")
        text = f"💸 {from_name} → {to_name}: <b>{fmt_num(amount)}₽</b>"
        note = f"💸 {from_name} перевёл тебе <b>{fmt_num(amount)}₽</b> на баланс."
    else:
        if amount < 10:
            return await m.reply("❌ Минимальный перевод — 10 🪙")
        if not await db.take_coins(sender.id, amount):
            return await m.reply("❌ Не хватает монет")
        fee = int(amount * config.TRANSFER_FEE)
        await db.add_coins(target["user_id"], amount - fee)
        await db.log(sender.id, "coins_transfer", f"to={target['user_id']} amount={amount}")
        text = f"💸 {from_name} → {to_name}: <b>{fmt_num(amount - fee)}</b> 🪙 (комиссия {fee})"
        note = f"💸 {from_name} перевёл тебе <b>{fmt_num(amount - fee)}</b> 🪙"
    await m.reply(text)
    if m.chat.type == "private":     # из лички получатель иначе не узнает о переводе
        try:
            await bot.send_message(target["user_id"], note)
        except Exception:
            pass


# ───────────────────────── казино ─────────────────────────
@router.message(Command("slots", "slot", "слоты", "казино"))
async def cmd_slots(m: Message, command: CommandObject):
    bet = await parse_bet(m, command.args)
    if bet is None:
        return
    uid = m.from_user.id
    if not await db.take_coins(uid, bet):
        return await m.reply("❌ Не хватает монет")
    try:
        dice = await m.reply_dice(emoji="🎰")
    except Exception:
        await db.add_coins(uid, bet)
        return await m.reply("⚠️ Не получилось запустить слоты, ставка возвращена")
    v = dice.dice.value
    await asyncio.sleep(3)
    a, b, c = (v - 1) % 4, ((v - 1) // 4) % 4, (v - 1) // 16
    if v == 64:
        mult, text = 10, "🎰 <b>ДЖЕКПОТ 777!</b>"
    elif a == b == c:
        mult, text = 5, "🎉 <b>Три в ряд!</b>"
    elif a == b or b == c or a == c:
        mult, text = 1, "😏 Две одинаковые — ставка возвращена"
    else:
        mult, text = 0, "💀 Не повезло"
    if mult:
        await db.add_coins(uid, bet * mult)
    if mult != 1:
        await db.record_result(uid, mult > 1)
    await casino_stats.record(uid, bet, bet * mult, "slots")
    prof = await db.get_profile(uid)
    delta = f"+{fmt_num(bet * (mult - 1))}" if mult > 1 else ("±0" if mult == 1 else f"-{fmt_num(bet)}")
    await dice.reply(f"{text}\n{delta} 🪙 • баланс: <b>{fmt_num(prof['coins'])}</b>")


@router.message(Command("coin", "монетка", "флип"))
async def cmd_coin(m: Message, command: CommandObject):
    parts = (command.args or "").split()
    bet = await parse_bet(m, command.args)
    if bet is None:
        return
    guess = parts[1].lower() if len(parts) > 1 else random.choice(["орёл", "решка"])
    guess = "решка" if guess.startswith(("реш", "tail", "р")) else "орёл"
    uid = m.from_user.id
    if not await db.take_coins(uid, bet):
        return await m.reply("❌ Не хватает монет")
    result = random.choice(["орёл", "решка"])
    if result != guess and luck.lucky(uid):                     # 🍀 удача: выпадает твоя сторона
        result = guess
    won = result == guess
    if won:
        await db.add_coins(uid, bet * 2)
    await db.record_result(uid, won)
    await casino_stats.record(uid, bet, bet * 2 if won else 0, "coin")
    prof = await db.get_profile(uid)
    await m.reply(f"🪙 Твой выбор: <b>{guess}</b> • выпало: <b>{result}</b>\n"
                  f"{'🎉 Победа' if won else '💀 Проигрыш'}: {'+' if won else '-'}{fmt_num(bet)} 🪙 • баланс: <b>{fmt_num(prof['coins'])}</b>")


# ───────────────────────── дуэли ─────────────────────────
_duels: dict[int, dict] = {}
_duel_seq = 0
DUEL_TTL = 120


@router.message(Command("duel", "дуэль"), GROUP_F)
async def cmd_duel(m: Message, command: CommandObject):
    global _duel_seq
    tu = reply_user(m)
    if not tu or tu.id == m.from_user.id:
        return await m.reply("⚔️ Ответь командой на сообщение соперника: <code>/duel 200</code>")
    bet = await parse_bet(m, command.args)
    if bet is None:
        return
    await ensure(tu)
    tp = await db.get_profile(tu.id)
    if tp["coins"] < bet:
        return await m.reply(f"❌ У {esc(tu.full_name)} не хватает монет на такую ставку")
    _duel_seq += 1
    did = _duel_seq
    # чистим протухшие
    for k in [k for k, d in _duels.items() if d["exp"] < time.time()]:
        _duels.pop(k, None)
    _duels[did] = {"chat": m.chat.id, "ch": m.from_user.id, "ch_name": m.from_user.full_name,
                   "tg": tu.id, "tg_name": tu.full_name, "bet": bet, "exp": time.time() + DUEL_TTL}
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⚔️ Принять", callback_data=f"duel:acc:{did}"),
        InlineKeyboardButton(text="🏳️ Отказаться", callback_data=f"duel:dec:{did}"),
    ]])
    await m.answer(f"⚔️ {mention(m.from_user.id, m.from_user.full_name)} вызывает на дуэль "
                   f"{mention(tu.id, tu.full_name)}!\nСтавка: <b>{fmt_num(bet)}</b> 🪙 (на кону {fmt_num(bet * 2)})",
                   reply_markup=kb)


@router.callback_query(F.data.startswith("duel:"))
async def cb_duel(cq: CallbackQuery, bot: Bot):
    _, act, did = cq.data.split(":")
    d = _duels.get(int(did))
    if not d or d["exp"] < time.time():
        _duels.pop(int(did), None)
        await safe_edit(cq.message, "⌛ Дуэль устарела")
        return await cq.answer()
    uid = cq.from_user.id
    if act == "dec":
        if uid not in (d["tg"], d["ch"]):
            return await cq.answer("Это не твоя дуэль", show_alert=True)
        _duels.pop(int(did), None)
        await safe_edit(cq.message, "🏳️ Дуэль отменена")
        return await cq.answer()
    if uid != d["tg"]:
        return await cq.answer("Принять может только вызванный игрок", show_alert=True)
    d = _duels.pop(int(did), None)
    if not d:
        return await cq.answer()
    bet = d["bet"]
    if not await db.take_coins(d["ch"], bet):
        await safe_edit(cq.message, "❌ У вызвавшего уже не хватает монет")
        return await cq.answer()
    if not await db.take_coins(d["tg"], bet):
        await db.add_coins(d["ch"], bet)
        await safe_edit(cq.message, "❌ У тебя не хватает монет на ставку")
        return await cq.answer()
    await safe_edit(cq.message, "🎲 Дуэль началась! Бросаем кости…")
    await cq.answer()
    d1 = await bot.send_dice(d["chat"], emoji="🎲")
    d2 = await bot.send_dice(d["chat"], emoji="🎲")
    await asyncio.sleep(4)
    v1, v2 = d1.dice.value, d2.dice.value
    n1, n2 = mention(d["ch"], d["ch_name"]), mention(d["tg"], d["tg_name"])
    if v1 == v2:
        await db.add_coins(d["ch"], bet)
        await db.add_coins(d["tg"], bet)
        return await bot.send_message(d["chat"], f"🤝 Ничья ({v1}:{v2}) — ставки возвращены")
    win, lose, wn = (d["ch"], d["tg"], n1) if v1 > v2 else (d["tg"], d["ch"], n2)
    pot = bet * 2
    prize = pot - int(pot * config.TRANSFER_FEE)
    await db.add_coins(win, prize)
    await db.record_result(win, True)
    await db.record_result(lose, False)
    await bot.send_message(d["chat"], f"🏆 Победил {wn}! ({v1}:{v2})\nПриз: <b>{fmt_num(prize)}</b> 🪙")


# ───────────────────────── браки ─────────────────────────
@router.message(Command("marry", "брак", "свадьба"), GROUP_F)
async def cmd_marry(m: Message):
    tu = reply_user(m)
    if not tu or tu.id == m.from_user.id:
        return await m.reply("💍 Ответь командой на сообщение того, кому делаешь предложение")
    if await db.get_spouse(m.chat.id, m.from_user.id):
        return await m.reply("😳 Ты уже в браке. Сначала /divorce")
    if await db.get_spouse(m.chat.id, tu.id):
        return await m.reply("💔 Этот человек уже в браке")
    await ensure(tu)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💍 Согласиться", callback_data=f"marry:y:{m.from_user.id}:{tu.id}"),
        InlineKeyboardButton(text="💔 Отказать", callback_data=f"marry:n:{m.from_user.id}:{tu.id}"),
    ]])
    await m.answer(f"💍 {mention(m.from_user.id, m.from_user.full_name)} делает предложение "
                   f"{mention(tu.id, tu.full_name)}!\nЧто ответишь?", reply_markup=kb)


@router.callback_query(F.data.startswith("marry:"))
async def cb_marry(cq: CallbackQuery):
    _, act, a, b = cq.data.split(":")
    a, b = int(a), int(b)
    if cq.from_user.id != b:
        return await cq.answer("Это предложение не для тебя", show_alert=True)
    chat_id = cq.message.chat.id
    ua, ub = await db.get_user(a), await db.get_user(b)
    na, nb = mention(a, ua["full_name"] if ua else "?"), mention(b, ub["full_name"] if ub else "?")
    if act == "n":
        await safe_edit(cq.message, f"💔 {nb} отказал(а) {na}")
        return await cq.answer()
    if await db.get_spouse(chat_id, a) or await db.get_spouse(chat_id, b):
        await safe_edit(cq.message, "😬 Кто-то из вас уже успел вступить в брак")
        return await cq.answer()
    await db.marry(chat_id, a, b)
    await safe_edit(cq.message, f"🎉💒 <b>Свадьба!</b> {na} и {nb} теперь в браке! Горько! 🥂")
    await cq.answer()


@router.message(Command("divorce", "развод"), GROUP_F)
async def cmd_divorce(m: Message):
    sp = await db.get_spouse(m.chat.id, m.from_user.id)
    if not sp:
        return await m.reply("Ты и так не в браке 🙂")
    await db.divorce(m.chat.id, m.from_user.id)
    su = await db.get_user(sp["spouse"])
    await m.reply(f"💔 {mention(m.from_user.id, m.from_user.full_name)} развёлся(лась) с "
                  f"{mention(sp['spouse'], su['full_name'] if su else '?')}")


@router.message(Command("marriages", "браки", "пары"), GROUP_F)
async def cmd_marriages(m: Message):
    rows = await db.list_marriages(m.chat.id)
    if not rows:
        return await m.reply("В этом чате пока нет браков. Начни первым: /marry 💍")
    now = int(time.time())
    out = ["💞 <b>Пары чата</b>\n"]
    for r in rows:
        out.append(f"💍 {esc(r['n1'] or r['user1'])} + {esc(r['n2'] or r['user2'])} — {max(0, (now - r['since']) // 86400)} дн.")
    await m.reply("\n".join(out))


# ───────────────────────── репутация / РП / алиасы (текстом) ─────────────────────────
REP_PLUS = {"+", "+реп", "+rep", "спасибо", "спс", "благодарю", "респект", "👍"}
REP_MINUS = {"-", "-реп", "-rep", "👎"}


def _is_rep(m: Message) -> bool:
    return bool(m.reply_to_message and m.text and m.text.strip().lower() in REP_PLUS | REP_MINUS)


@router.message(GROUP_F, _is_rep)
async def on_rep(m: Message):
    tu = reply_user(m)
    if not tu or tu.id == m.from_user.id:
        return
    plus = m.text.strip().lower() in REP_PLUS
    prof = await db.get_profile(m.from_user.id)
    now = int(time.time())
    left = prof["last_rep"] + config.REP_COOLDOWN - now
    if left > 0:
        return await m.reply(f"⏳ Репутацию можно менять раз в {config.REP_COOLDOWN // 60} мин. Осталось {left // 60 + 1} мин.")
    if not await db.claim_rep_slot(m.from_user.id, prof["last_rep"], now):
        return
    await ensure(tu)
    await db.add_rep(tu.id, 1 if plus else -1)
    tp = await db.get_profile(tu.id)
    await m.reply(f"{'⭐ Репутация повышена' if plus else '💢 Репутация понижена'}: "
                  f"{mention(tu.id, tu.full_name)} → <b>{tp['rep']:+d}</b>")


RP = {
    "обнять": ("🤗", "обнимает"), "поцеловать": ("😘", "целует"), "ударить": ("👊", "бьёт"),
    "погладить": ("🥰", "гладит"), "пнуть": ("🦶", "пинает"), "укусить": ("😈", "кусает"),
    "похвалить": ("👏", "хвалит"), "пожать руку": ("🤝", "пожимает руку"),
    "дать пять": ("🙏", "даёт пять"), "угостить": ("🍪", "угощает печеньем"),
}


def _rp_key(m: Message):
    if not (m.text and m.reply_to_message):
        return None
    t = m.text.strip().lower()
    for k in RP:
        if t == k or t.startswith(k + " "):
            return k
    return None


@router.message(GROUP_F, _rp_key)
async def on_rp(m: Message):
    key = _rp_key(m)
    tu = reply_user(m)
    emoji, verb = RP[key]
    a = mention(m.from_user.id, m.from_user.full_name)
    if not tu:
        return await m.reply("🤖 Роботов трогать не надо")
    if tu.id == m.from_user.id:
        return await m.reply(f"{emoji} {a} {verb} сам(а) себя… бывает 🙃")
    extra = m.text.strip()[len(key):].strip()
    text = f"{emoji} {a} {verb} {mention(tu.id, tu.full_name)}"
    if extra:
        text += f"\n💬 {esc(extra[:100])}"
    await m.answer(text)


# ───────────────────────── мини-игры ─────────────────────────
BALL = ["Бесспорно ✅", "Определённо да 👍", "Скорее всего да 🙂", "Знаки говорят «да» ✨",
        "Пока не ясно, спроси позже 🌫", "Лучше не рассказывать 🤐", "Сконцентрируйся и спроси снова 🧘",
        "Даже не думай ❌", "Мой ответ — нет 🙅", "Весьма сомнительно 🤔", "Перспективы не очень 😬"]


@router.message(Command("ball", "шар", "8ball"))
async def cmd_ball(m: Message, command: CommandObject):
    if not command.args:
        return await m.reply("🔮 Задай вопрос: <code>/ball я стану богатым?</code>")
    await m.reply(f"🔮 {random.choice(BALL)}")


@router.message(Command("who", "кто"), GROUP_F)
async def cmd_who(m: Message, command: CommandObject):
    if not command.args:
        return await m.reply("🎯 Пример: <code>/who съест всю пиццу</code>")
    r = await db.random_chat_member(m.chat.id)
    name = mention(r["user_id"], r["full_name"]) if r else mention(m.from_user.id, m.from_user.full_name)
    await m.reply(f"🎯 Я думаю, что {esc(command.args)} — это {name}")


@router.message(Command("chance", "шанс", "вероятность"))
async def cmd_chance(m: Message, command: CommandObject):
    if not command.args:
        return await m.reply("📊 Пример: <code>/chance я выиграю в лотерею</code>")
    p = random.randint(0, 100)
    await m.reply(f"📊 Вероятность того, что {esc(command.args)}: <b>{p}%</b>")


@router.message(Command("rate", "оцени", "рейтинг"))
async def cmd_rate(m: Message, command: CommandObject):
    if not command.args:
        return await m.reply("⭐ Пример: <code>/rate мой новый аватар</code>")
    score = random.Random(command.args.strip().lower()).randint(0, 10)
    await m.reply(f"⭐ Оцениваю «{esc(command.args)}» на <b>{score}/10</b>")


@router.message(Command("iq", "айкью"))
async def cmd_iq(m: Message):
    tu = reply_user(m) or m.from_user
    val = random.Random(f"{tu.id}:{today_str()}").randint(45, 190)
    verdict = "🧠 Гений!" if val >= 150 else "🙂 Норм." if val >= 90 else "🥔 Картофель, но любимый."
    await m.reply(f"🧠 IQ {mention(tu.id, tu.full_name)} на сегодня: <b>{val}</b>\n{verdict}")


@router.message(Command("choose", "выбери", "выбор"))
async def cmd_choose(m: Message, command: CommandObject):
    raw = command.args or ""
    for sep in (" или ", " / ", "|", ","):
        if sep in raw:
            options = [o.strip() for o in raw.split(sep) if o.strip()]
            break
    else:
        options = []
    if len(options) < 2:
        return await m.reply("🤔 Пример: <code>/choose пицца или суши</code>")
    await m.reply(f"🎲 Выбираю: <b>{esc(random.choice(options))}</b>")


@router.message(Command("roll", "кубик", "рандом"))
async def cmd_roll(m: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if arg.isdigit() and int(arg) >= 1:
        return await m.reply(f"🎲 Выпало: <b>{random.randint(1, min(int(arg), 10**9))}</b>")
    await m.reply_dice(emoji="🎲")


# Текстовые алиасы без слэша (как в Iris)
ALIASES = {"бонус": cmd_daily, "топ": cmd_top, "богачи": cmd_rich, "кто я": cmd_me, "браки": cmd_marriages}


def _is_alias(m: Message) -> bool:
    return bool(m.text and m.text.strip().lower() in ALIASES)


@router.message(_is_alias)
async def on_alias(m: Message):
    fn = ALIASES[m.text.strip().lower()]
    in_group = m.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if fn is cmd_top:
        if in_group:
            await send_top(m, False)
    elif fn in (cmd_me, cmd_marriages):
        if in_group:
            await fn(m)
    else:
        await fn(m)
