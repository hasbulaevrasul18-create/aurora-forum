"""Анимированные игры на монеты бота.

💣 Сапёр (поле 4×3, кнопки)   🚀 Ракета (растущий множитель, кнопка «Забрать»)
🎡 Колесо удачи               🎟 Скретч-карта
🎯 Дартс  🏀 Баскетбол  ⚽ Футбол  🎳 Боулинг  🎰 Слоты  🎲 Два кубика (родные анимации Telegram)

Все игры доступны и командами (/mines 100), и из меню «🎮 Игры и фишки» (кнопки).
Ставка списывается атомарно, выплата — один раз (сапёр и ракета защищены от двойного клика).
"""
import asyncio
import logging
import math
import random

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import casino_stats
import config
import luck
from db import db
from keyboards import games_menu_kb
from payments import spawn
from utils import esc, fmt_num, mention

log = logging.getLogger("aurora")
router = Router()

BET_STEPS = (50, 100, 500, 1000, 5000)
BUSY_TXT = "⏳ Дождись окончания текущей игры"
NO_COINS_TXT = "❌ Не хватает монет — забери /daily"

_busy: set[int] = set()          # у игрока сейчас идёт анимация
_locks: dict[int, asyncio.Lock] = {}
_crash: dict[int, dict] = {}     # активные игры «Ракета» (в памяти; при перезапуске ставки возвращаются)


# ───────────────────────── общие помощники ─────────────────────────
def kb(rows) -> Kb:
    return Kb(inline_keyboard=rows)


def _lock(gid: int) -> asyncio.Lock:
    return _locks.setdefault(gid, asyncio.Lock())


def try_busy(uid: int) -> bool:
    if uid in _busy:
        return False
    _busy.add(uid)
    return True


def payout_of(bet: int, mult: float) -> int:
    return int(math.floor(bet * mult + 1e-6))


async def edit(msg: Message, text: str, markup=None, final: bool = False) -> bool:
    """Правка сообщения для анимации. Кадры не критичны (можно пропустить), финальный кадр — с повторами."""
    for _ in range(3 if final else 1):
        try:
            await msg.edit_text(text, reply_markup=markup)
            return True
        except TelegramRetryAfter as e:
            if not final:
                return False
            await asyncio.sleep(e.retry_after + 0.3)
        except TelegramBadRequest:
            return False
        except Exception:
            return False
    return False


async def _put(bot: Bot, chat_id: int, msg: Message | None, text: str, markup) -> Message:
    if msg is not None and await edit(msg, text, markup, final=True):
        return msg
    return await bot.send_message(chat_id, text, reply_markup=markup)


async def _strip_kb(msg: Message | None):
    if msg is not None:
        try:
            await msg.edit_reply_markup(reply_markup=None)
        except Exception:
            pass


def parse_bet_arg(raw: str | None, coins: int) -> int | None:
    word = (raw or "").split()[0].lower() if raw and raw.strip() else ""
    if word in ("all", "все", "всё", "ва-банк", "вабанк"):
        return min(coins, config.MAX_BET)
    return int(word) if word.isdigit() else None


def bet_error(bet: int, coins: int) -> str | None:
    if bet < 10:
        return "❌ Минимальная ставка — 10 🪙"
    if bet > config.MAX_BET:
        return f"❌ Максимальная ставка — {fmt_num(config.MAX_BET)} 🪙"
    if bet > coins:
        return f"❌ Не хватает монет. У тебя {fmt_num(coins)} 🪙 — забери /daily"
    return None


def delta_text(bet: int, payout: int) -> str:
    d = payout - bet
    return f"+{fmt_num(d)}" if d > 0 else ("±0" if d == 0 else f"-{fmt_num(-d)}")


def outcome_line(bet: int, payout: int) -> str:
    if payout > bet:
        return f"🎉 <b>Выигрыш: +{fmt_num(payout - bet)}</b> 🪙 (x{payout / bet:.2f})"
    if payout == bet:
        return "😏 Ставка возвращена"
    return f"💀 <b>Проигрыш: -{fmt_num(bet - payout)}</b> 🪙"


async def settle(uid: int, bet: int, payout: int, game: str = "") -> int:
    """Ставка уже списана. Начисляет выплату, пишет победу/поражение, возвращает баланс.
    game — ключ игры: результат идёт в недельный топ казино и (если выигрыш большой) в jackpot-ленту."""
    if payout > 0:
        await db.add_coins(uid, payout)
    if payout != bet:
        await db.record_result(uid, payout > bet)
    if game:
        await casino_stats.record(uid, bet, payout, game)
    return (await db.get_profile(uid))["coins"]


def replay_kb(game: str, bet: int, extra=None) -> Kb:
    cb = extra or f"g:{game}:{bet}"
    return kb([[Btn(text=f"🔁 Ещё раз ({fmt_num(bet)} 🪙)", callback_data=cb),
                Btn(text="◀️ К играм", callback_data="g:menu")]])


# ───────────────────────── описания и выбор ставки ─────────────────────────
TITLES = {
    "mines": "💣 Сапёр", "crash": "🚀 Ракета", "wheel": "🎡 Колесо удачи", "scratch": "🎟 Скретч-карта",
    "darts": "🎯 Дартс", "basket": "🏀 Баскетбол", "football": "⚽ Футбол", "bowling": "🎳 Боулинг",
    "dice2": "🎲 Два кубика", "slots": "🎰 Слоты",
    "blackjack": "🃏 Блэкджек", "tower": "🗼 Башня", "roulette": "🎰 Рулетка", "hilo": "🃏 Хай-Лоу",
}
RULES = {
    "mines": "Поле 4×3 — 12 клеток, под несколькими спрятаны мины. Открывай клетки: каждая 💎 повышает множитель. "
             "Попал на мину — ставка сгорает. Забрать выигрыш можно в любой момент.",
    "crash": "Ракета взлетает, множитель растёт. Успей нажать «Забрать», пока она не взорвалась! "
             "Чем дольше летишь — тем больше выигрыш и риск.",
    "wheel": "Колесо крутится и останавливается на секторе: 💀 x0 • 🥉 x0.5 • 🥈 x1 • 🥇 x2 • 💎 x3.",
    "scratch": "Стираем три клетки. Три одинаковых — крупный приз (🍒 x3 … 💎 x30), две одинаковых — x1.5.",
    "darts": "Бросок дротика: 🎯 яблочко x3 • почти в центр x1.5 • среднее кольцо x1.",
    "basket": "Бросок мяча: попал x2, чистый бросок x2.5.",
    "football": "Удар по воротам: гол — x1.5.",
    "bowling": "Бросаем шар: 🎳 страйк x3 • почти всё x1.5 • много кеглей x1.",
    "dice2": "Два кубика. Угадай сумму: меньше 7 (x2.2), ровно 7 (x5.5) или больше 7 (x2.2).",
    "slots": "Слот-машина: 777 = x10, три в ряд = x5, две одинаковых — ставка возвращается.",
    "blackjack": "Набери 21 или больше дилера, но не перебери. Блэкджек с двух карт платит 3:2, «Удвоить» — ещё одна карта за двойную ставку. Дилер берёт до 17.",
    "tower": "7 этажей, на каждом одна ловушка. Выбирай безопасную клетку и поднимайся: множитель растёт с каждым этажом. Чем меньше клеток — тем выше риск и награда.",
    "roulette": "Европейская рулетка 0–36. Красное/чёрное, чёт/нечет, половины — x1.9, дюжины — x2.8, число — x32.",
    "hilo": "Хай-Лоу: угадай, следующая карта выше или ниже текущей. Каждый верный ответ повышает множитель — чем менее вероятен исход, "
            "тем он выше. Одинаковый ранг — проигрыш. Забрать выигрыш можно после любого верного ответа.",
}


def picker_text(game: str, coins: int) -> str:
    return (f"<b>{TITLES[game]}</b>\n{RULES[game]}\n\n"
            f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙\nВыбери ставку:")


def bet_kb(game: str) -> Kb:
    rows = [[Btn(text=fmt_num(b), callback_data=f"g:{game}:{b}") for b in BET_STEPS[:3]],
            [Btn(text=fmt_num(b), callback_data=f"g:{game}:{b}") for b in BET_STEPS[3:]]
            + [Btn(text="Ва-банк", callback_data=f"g:{game}:all")],
            [Btn(text="◀️ К играм", callback_data="g:menu")]]
    return kb(rows)


def mines_pick_kb(bet: int) -> Kb:
    return kb([[Btn(text=f"{k} 💣", callback_data=f"mn:{bet}:{k}") for k in range(1, 6)],
               [Btn(text="◀️ Назад", callback_data="g:mines")]])


def dice2_pick_kb(bet: int) -> Kb:
    return kb([[Btn(text="⬇️ Меньше 7 (x2.2)", callback_data=f"d2:{bet}:l")],
               [Btn(text="🎯 Ровно 7 (x5.5)", callback_data=f"d2:{bet}:s")],
               [Btn(text="⬆️ Больше 7 (x2.2)", callback_data=f"d2:{bet}:h")],
               [Btn(text="◀️ Назад", callback_data="g:dice2")]])


# ═════════════════════ 🎯🏀⚽🎳🎰 игры на родных анимациях Telegram ═════════════════════
def _by_table(pay: dict, names: dict):
    return (lambda v: pay.get(v, 0.0)), (lambda v: names.get(v, "…"))


def _slots_mult(v: int) -> float:
    a, b, c = (v - 1) % 4, ((v - 1) // 4) % 4, (v - 1) // 16
    if v == 64:
        return 10.0
    if a == b == c:
        return 5.0
    if a == b or b == c or a == c:
        return 1.0
    return 0.0


def _slots_label(v: int) -> str:
    m = _slots_mult(v)
    return "🎰 <b>ДЖЕКПОТ 777!</b>" if m == 10 else "🎉 Три в ряд!" if m == 5 else "😏 Две одинаковые" if m == 1 else "Не повезло…"


_dm, _dl = _by_table({6: 3.0, 5: 1.5, 4: 1.0}, {1: "Мимо 🙈", 2: "Крайнее кольцо", 3: "Внешнее кольцо", 4: "Среднее кольцо", 5: "Почти в центр!", 6: "🎯 <b>В ЯБЛОЧКО!</b>"})
_bm, _bl = _by_table({4: 2.0, 5: 2.5}, {1: "Мимо 🙈", 2: "Отскок от щита", 3: "Мяч не зашёл", 4: "🏀 Попал!", 5: "🏀 <b>Чистый бросок!</b>"})
_fm, _fl = _by_table({3: 1.5, 4: 1.5, 5: 1.5}, {1: "Мимо ворот 🙈", 2: "Штанга!", 3: "⚽ Гол!", 4: "⚽ Гол!", 5: "⚽ <b>ГОЛ!</b>"})
_wm, _wl = _by_table({6: 3.0, 5: 1.5, 4: 1.0}, {1: "Шар в желоб 🙈", 2: "Пара кеглей", 3: "Несколько кеглей", 4: "Почти все кегли", 5: "Осталась одна!", 6: "🎳 <b>СТРАЙК!</b>"})

DICE = {
    "darts":    dict(emoji="🎯", wait=3.2, mult=_dm, label=_dl),
    "basket":   dict(emoji="🏀", wait=4.0, mult=_bm, label=_bl),
    "football": dict(emoji="⚽", wait=4.0, mult=_fm, label=_fl),
    "bowling":  dict(emoji="🎳", wait=3.6, mult=_wm, label=_wl),
    "slots":    dict(emoji="🎰", wait=3.2, mult=_slots_mult, label=_slots_label),
}


async def play_dice(bot: Bot, chat_id: int, user, game: str, bet: int, msg: Message | None) -> str | None:
    cfg, uid = DICE[game], user.id
    if not try_busy(uid):
        return BUSY_TXT
    try:
        if not await db.take_coins(uid, bet):
            return NO_COINS_TXT
        await _strip_kb(msg)
        try:
            dice = await bot.send_dice(chat_id, emoji=cfg["emoji"])
        except Exception:
            await db.add_coins(uid, bet)
            return "⚠️ Не получилось запустить игру, ставка возвращена"
        v = dice.dice.value
        await asyncio.sleep(cfg["wait"])
        payout = payout_of(bet, cfg["mult"](v))
        coins = await settle(uid, bet, payout, game)
        await dice.reply(
            f"{TITLES[game]} • {mention(uid, user.full_name)}\n{cfg['label'](v)}\n"
            f"{outcome_line(bet, payout)}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙",
            reply_markup=replay_kb(game, bet))
        return None
    finally:
        _busy.discard(uid)


async def play_dice2(bot: Bot, chat_id: int, user, bet: int, side: str, msg: Message | None) -> str | None:
    uid = user.id
    if not try_busy(uid):
        return BUSY_TXT
    try:
        if not await db.take_coins(uid, bet):
            return NO_COINS_TXT
        await _strip_kb(msg)
        try:
            d1 = await bot.send_dice(chat_id, emoji="🎲")
            d2 = await bot.send_dice(chat_id, emoji="🎲")
        except Exception:
            await db.add_coins(uid, bet)
            return "⚠️ Не получилось бросить кубики, ставка возвращена"
        await asyncio.sleep(4)
        total = d1.dice.value + d2.dice.value
        win = (side == "l" and total < 7) or (side == "h" and total > 7) or (side == "s" and total == 7)
        mult = {"l": 2.2, "h": 2.2, "s": 5.5}[side] if win else 0.0
        payout = payout_of(bet, mult)
        coins = await settle(uid, bet, payout, "dice2")
        pick = {"l": "меньше 7", "h": "больше 7", "s": "ровно 7"}[side]
        await d2.reply(
            f"🎲 <b>Два кубика</b> • {mention(uid, user.full_name)}\nСумма: <b>{total}</b> • твоя ставка: {pick}\n"
            f"{outcome_line(bet, payout)}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙",
            reply_markup=replay_kb("dice2", bet))
        return None
    finally:
        _busy.discard(uid)


# ═════════════════════════ 🎡 Колесо удачи ═════════════════════════
WHEEL = [("💀", 0.0), ("🥉", 0.5), ("💀", 0.0), ("🥈", 1.0), ("🥉", 0.5), ("🥇", 2.0), ("💀", 0.0), ("💎", 3.0)]


def wheel_text(bet: int, pos: int, tail: str = "") -> str:
    ring = " ".join(e for e, _ in WHEEL)
    ptr = " ".join("🔺" if i == pos else "▫️" for i in range(len(WHEEL)))
    return f"🎡 <b>Колесо удачи</b> • ставка {fmt_num(bet)} 🪙\n\n{ring}\n{ptr}\n\n{tail}".rstrip()


async def play_wheel(bot: Bot, chat_id: int, user, bet: int, msg: Message | None) -> str | None:
    uid = user.id
    if not try_busy(uid):
        return BUSY_TXT
    try:
        if not await db.take_coins(uid, bet):
            return NO_COINS_TXT
        msg = await _put(bot, chat_id, msg, wheel_text(bet, 0, "Крутим…"), None)
        target = random.randrange(len(WHEEL))
        if WHEEL[target][1] < 1.0 and luck.lucky(uid):          # 🍀 удача: сектор не меньше x1
            target = random.choice([i for i, (_, mm) in enumerate(WHEEL) if mm >= 1.0])
        steps = 16 + target                       # два круга + доезд до выпавшего сектора
        allsteps = list(range(1, steps + 1))
        head, tail = allsteps[:-6][2::3], allsteps[-6:]
        delays = [0.55] * len(head) + [0.6, 0.7, 0.8, 0.9, 1.0, 1.1]
        for s, d in zip(head + tail[:-1], delays):
            await edit(msg, wheel_text(bet, s % len(WHEEL), "Крутим…"))
            await asyncio.sleep(d)
        mult = WHEEL[target][1]
        payout = payout_of(bet, mult)
        coins = await settle(uid, bet, payout, "wheel")
        tail_txt = (f"{mention(uid, user.full_name)}: выпало {WHEEL[target][0]} <b>x{mult:g}</b>\n"
                    f"{outcome_line(bet, payout)}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")
        await edit(msg, wheel_text(bet, target, tail_txt), replay_kb("wheel", bet), final=True)
        return None
    finally:
        _busy.discard(uid)


# ═════════════════════════ 🎟 Скретч-карта ═════════════════════════
SCRATCH = [("🍒", 3), ("🍋", 4), ("🍇", 5), ("🔔", 8), ("⭐", 15), ("💎", 30)]


def scratch_mult(cells: list[str]) -> float:
    if cells[0] == cells[1] == cells[2]:
        return float(dict(SCRATCH)[cells[0]])
    if len(set(cells)) == 2:
        return 1.5
    return 0.0


def scratch_text(bet: int, shown: list[str | None], tail: str = "") -> str:
    row = "  ".join(f"【{c}】" if c else "【🔲】" for c in shown)
    return f"🎟 <b>Скретч-карта</b> • ставка {fmt_num(bet)} 🪙\n\n{row}\n\n{tail}".rstrip()


async def play_scratch(bot: Bot, chat_id: int, user, bet: int, msg: Message | None) -> str | None:
    uid = user.id
    if not try_busy(uid):
        return BUSY_TXT
    try:
        if not await db.take_coins(uid, bet):
            return NO_COINS_TXT
        cells = [random.choice(SCRATCH)[0] for _ in range(3)]
        if scratch_mult(cells) == 0 and luck.lucky(uid):        # 🍀 удача: минимум две одинаковые
            sym = random.choice(SCRATCH)[0]
            cells = [sym, sym, random.choice([s for s, _ in SCRATCH if s != sym])]
            random.shuffle(cells)
        shown: list[str | None] = [None, None, None]
        msg = await _put(bot, chat_id, msg, scratch_text(bet, shown, "Стираем защитный слой…"), None)
        await asyncio.sleep(1.0)
        for i in range(2):
            shown[i] = cells[i]
            await edit(msg, scratch_text(bet, shown, "Стираем защитный слой…"))
            await asyncio.sleep(1.1)
        shown[2] = cells[2]
        payout = payout_of(bet, scratch_mult(cells))
        coins = await settle(uid, bet, payout, "scratch")
        label = ("🎉 <b>Три одинаковых!</b>" if len(set(cells)) == 1 else "🙂 Две одинаковых!" if len(set(cells)) == 2 else "Ничего не совпало…")
        tail = (f"{mention(uid, user.full_name)}: {label}\n{outcome_line(bet, payout)}\n"
                f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")
        await edit(msg, scratch_text(bet, shown, tail), replay_kb("scratch", bet), final=True)
        return None
    finally:
        _busy.discard(uid)


# ═════════════════════════ 🚀 Ракета ═════════════════════════
def gen_crash() -> float:
    """Точка взрыва: P(crash >= x) = 0.95 / x — честный множитель с 5% преимуществом казино."""
    c = 0.95 / (1.0 - random.random())
    return min(max(math.floor(c * 100) / 100, 1.0), 100.0)


def crash_bar(m: float) -> str:
    filled = max(0, min(10, int(math.log2(max(m, 1.0)) * 2)))
    return "▰" * filled + "▱" * (10 - filled)


def crash_ship(m: float) -> str:
    return "🚀" if m < 1.5 else "🚀💨" if m < 3 else "🚀🔥" if m < 6 else "🚀🔥🔥" if m < 12 else "🚀🌟🔥🔥"


CH_W, CH_H = 9, 5


def crash_chart(hist: list[float], crashed: bool = False) -> str:
    """Мини-график полёта из эмодзи: 🟧 — след ракеты, 🚀 — она сама, 💥 — взрыв. Окно прокручивается."""
    pts = hist[-CH_W:] or [1.0]
    lt = math.log(max(max(pts), 2.0))
    grid = [["⬛"] * CH_W for _ in range(CH_H)]
    hs = [round(math.log(max(m, 1.0)) / lt * (CH_H - 1)) for m in pts]
    for i, h in enumerate(hs):
        grid[CH_H - 1 - h][i] = "🟧"
    grid[CH_H - 1 - hs[-1]][len(pts) - 1] = "💥" if crashed else "🚀"
    return "\n".join("".join(r) for r in grid)


def crash_text(g: dict, tail: str = "", ship: str | None = None) -> str:
    m = g["mult"]
    chart = crash_chart(g.get("hist") or [1.0], crashed=(ship == "💥"))
    s = (f"🚀 <b>Ракета</b> • {mention(g['uid'], g['name'])}\nСтавка: <b>{fmt_num(g['bet'])}</b> 🪙\n\n"
         f"{chart}\n\n{ship or crash_ship(m)} 📈 Множитель: <b>x{m:.2f}</b>")
    return f"{s}\n\n{tail}".rstrip()


def crash_kb(gid: int, g: dict) -> Kb:
    if g["mult"] <= 1.0:
        return kb([[Btn(text="🔥 Взлетаем…", callback_data="mx")]])
    return kb([[Btn(text=f"💰 Забрать {fmt_num(payout_of(g['bet'], g['mult']))} 🪙", callback_data=f"cr:{gid}")]])


async def play_crash(bot: Bot, chat_id: int, user, bet: int, msg: Message | None) -> str | None:
    uid = user.id
    if any(g["uid"] == uid for g in _crash.values()):
        return "🚀 Твоя ракета ещё летит — забери выигрыш!"
    if not await db.take_coins(uid, bet):
        return NO_COINS_TXT
    crash = gen_crash()
    if luck.lucky(uid):                                         # 🍀 удача: взрыв не раньше x1.9
        crash = min(max(math.floor(1.9 / (1.0 - random.random()) * 100) / 100, 1.9), 100.0)
    gid = await db.create_session(uid, "crash", bet, {"crash": crash})
    g = {"uid": uid, "name": user.full_name, "bet": bet, "crash": crash, "mult": 1.0, "hist": [1.0], "done": False, "msg": None}
    _crash[gid] = g
    try:
        g["msg"] = await _put(bot, chat_id, msg, crash_text(g, "Запуск двигателей…"), crash_kb(gid, g))
    except Exception:
        _crash.pop(gid, None)
        if await db.finish_session(gid, {"error": True}, bet):
            await db.add_coins(uid, bet)
        return "⚠️ Не получилось запустить ракету, ставка возвращена"
    spawn(_crash_loop(gid))
    return None


async def _crash_loop(gid: int):
    g = _crash.get(gid)
    if not g:
        return
    uid, bet, msg = g["uid"], g["bet"], g["msg"]
    try:
        await asyncio.sleep(1.3)
        while True:
            crashed = False
            async with _lock(gid):
                if g["done"]:
                    return
                nm = round(g["mult"] * 1.1 + 0.03, 2)
                if nm >= g["crash"]:
                    g["done"] = True
                    crashed = await db.finish_session(gid, {"crash": g["crash"], "busted": True}, 0)
                    if not crashed:
                        return
                else:
                    g["mult"] = nm
                    g["hist"].append(nm)
            if crashed:
                await db.record_result(uid, False)
                await casino_stats.record(uid, bet, 0, "crash")
                coins = (await db.get_profile(uid))["coins"]
                g["mult"] = g["crash"]
                g["hist"].append(g["crash"])
                tail = (f"💥 <b>Ракета взорвалась на x{g['crash']:.2f}!</b>\n"
                        f"💀 <b>Проигрыш: -{fmt_num(bet)}</b> 🪙\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")
                await edit(msg, crash_text(g, tail, ship="💥"), replay_kb("crash", bet), final=True)
                return
            await edit(msg, crash_text(g), crash_kb(gid, g))
            await asyncio.sleep(1.1)
    except Exception:
        log.exception("crash loop failed (gid=%s)", gid)
    finally:
        _crash.pop(gid, None)


@router.callback_query(F.data.startswith("cr:"))
async def cb_crash_cash(cq: CallbackQuery):
    gid = int(cq.data.split(":")[1])
    g = _crash.get(gid)
    if not g:
        return await cq.answer("Игра уже завершена")
    if cq.from_user.id != g["uid"]:
        return await cq.answer("Это не твоя ракета 🚀", show_alert=True)
    async with _lock(gid):
        if g["done"]:
            return await cq.answer("Игра уже завершена")
        mult = g["mult"]
        if mult <= 1.0:
            return await cq.answer("Ракета ещё взлетает…")
        payout = payout_of(g["bet"], mult)
        if not await db.finish_session(gid, {"crash": g["crash"], "cashed": mult}, payout):
            return await cq.answer("Игра уже завершена")
        g["done"] = True
        _crash.pop(gid, None)
    await cq.answer(f"+{fmt_num(payout - g['bet'])} 🪙")
    coins = await settle(g["uid"], g["bet"], payout, "crash")
    tail = (f"✅ <b>Забрал на x{mult:.2f}!</b>\n{outcome_line(g['bet'], payout)}\n"
            f"🔮 Ракета взорвалась бы на x{g['crash']:.2f}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")
    await edit(g["msg"], crash_text(g, tail), replay_kb("crash", g["bet"]), final=True)


# ═════════════════════════ 💣 Сапёр (4×3) ═════════════════════════
M_COLS, M_ROWS = 4, 3
M_TOTAL = M_COLS * M_ROWS


def mines_mult(k: int, opened: int) -> float:
    """Множитель после `opened` открытых безопасных клеток при k минах (с 5% преимуществом казино)."""
    if opened <= 0:
        return 1.0
    m = 1.0
    for i in range(opened):
        m *= (M_TOTAL - i) / (M_TOTAL - k - i)
    return m * 0.95


def mines_text(row: dict, tail: str = "", final: bool = False) -> str:
    st, bet, k = row["state"], row["bet"], row["state"]["k"]
    opened, safe_total = len(st["open"]), M_TOTAL - k
    lines = [f"💣 <b>Сапёр</b> • {mention(row['user_id'], st.get('name', ''))}",
             f"Ставка: <b>{fmt_num(bet)}</b> 🪙 • мин: <b>{k}</b> из {M_TOTAL}",
             f"💎 Открыто: <b>{opened}/{safe_total}</b>"]
    if opened:
        m = mines_mult(k, opened)
        lines.append(f"📈 Множитель: <b>x{m:.2f}</b> → забрать <b>{fmt_num(payout_of(bet, m))}</b> 🪙")
    if opened < safe_total and not final:
        lines.append(f"➡️ Следующая клетка: x{mines_mult(k, opened + 1):.2f}")
    lines += ["", tail or "Выбирай клетку 👇"]
    return "\n".join(lines)


def mines_kb(gid: int, row: dict, reveal: bool = False, marks: dict | None = None, hit: int | None = None) -> Kb:
    st, bet, k = row["state"], row["bet"], row["state"]["k"]
    marks = marks or {}
    rows = []
    for r in range(M_ROWS):
        line = []
        for c in range(M_COLS):
            i = r * M_COLS + c
            if i in marks:
                line.append(Btn(text=marks[i], callback_data="mx"))
            elif reveal:
                if i in st["mines"]:
                    line.append(Btn(text="💥" if i == hit else "💣", callback_data="mx"))
                elif i in st["open"]:
                    line.append(Btn(text="💎", callback_data="mx"))
                else:
                    line.append(Btn(text="▫️", callback_data="mx"))
            elif i in st["open"]:
                line.append(Btn(text="💎", callback_data="mx"))
            else:
                line.append(Btn(text="⬜", callback_data=f"mc:{gid}:{i}"))
        rows.append(line)
    if reveal:
        rows.append([Btn(text=f"🔁 Ещё раз ({fmt_num(bet)} 🪙)", callback_data=f"mn:{bet}:{k}"),
                     Btn(text="◀️ К играм", callback_data="g:menu")])
    elif marks:
        rows.append([Btn(text="⏳", callback_data="mx")])
    elif st["open"]:
        m = mines_mult(k, len(st["open"]))
        rows.append([Btn(text=f"💰 Забрать {fmt_num(payout_of(bet, m))} 🪙 (x{m:.2f})", callback_data=f"mw:{gid}")])
    else:
        rows.append([Btn(text="↩️ Отменить (вернуть ставку)", callback_data=f"mw:{gid}")])
    return kb(rows)


async def start_mines(bot: Bot, chat_id: int, user, bet: int, k: int, msg: Message | None = None) -> str | None:
    uid = user.id
    if not 1 <= k <= 5:
        return "❌ Мин может быть от 1 до 5"
    old = await db.active_session(uid, "mines")
    if old:                                   # незавершённая игра — просто показываем её снова
        await _put(bot, chat_id, msg, mines_text(old, "↩️ У тебя есть незавершённая игра — доиграй или забери выигрыш 👇"),
                   mines_kb(old["id"], old))
        return None
    coins = (await db.get_profile(uid))["coins"]
    err = bet_error(bet, coins)
    if err:
        return err
    if not await db.take_coins(uid, bet):
        return NO_COINS_TXT
    state = {"k": k, "mines": random.sample(range(M_TOTAL), k), "open": [], "name": user.full_name}
    gid = await db.create_session(uid, "mines", bet, state)
    row = await db.get_session(gid)
    await _put(bot, chat_id, msg, mines_text(row), mines_kb(gid, row))
    return None


async def _mines_end(msg: Message, gid: int, row: dict, tail: str, hit: int | None = None):
    row = dict(row)
    await edit(msg, mines_text(row, tail, final=True), mines_kb(gid, row, reveal=True, hit=hit), final=True)


@router.callback_query(F.data.startswith("mn:"))
async def cb_mines_new(cq: CallbackQuery, bot: Bot):
    if not cq.message:
        return await cq.answer()
    _, bet, k = cq.data.split(":")
    err = await start_mines(bot, cq.message.chat.id, cq.from_user, int(bet), int(k), cq.message)
    await (cq.answer(err, show_alert=True) if err else cq.answer())


@router.callback_query(F.data == "mx")
async def cb_noop(cq: CallbackQuery):
    await cq.answer()


@router.callback_query(F.data.startswith("mc:"))
async def cb_mines_click(cq: CallbackQuery):
    _, gid, cell = cq.data.split(":")
    gid, cell = int(gid), int(cell)
    lock = _lock(gid)
    if lock.locked():
        return await cq.answer("⏳")
    async with lock:
        row = await db.get_session(gid)
        if not row or row["kind"] != "mines":
            return await cq.answer("Игра не найдена", show_alert=True)
        if row["user_id"] != cq.from_user.id:
            return await cq.answer("Это не твоя игра 😉", show_alert=True)
        if row["status"] != "active":
            return await cq.answer("Игра уже завершена")
        st, uid, bet, k = row["state"], row["user_id"], row["bet"], row["state"]["k"]
        if cell in st["open"] or not 0 <= cell < M_TOTAL:
            return await cq.answer()
        await cq.answer()
        msg = cq.message
        await edit(msg, mines_text(row, "🔍 Проверяю клетку…"), mines_kb(gid, row, marks={cell: "🔍"}))
        await asyncio.sleep(0.6)

        if cell in st["mines"] and luck.lucky(uid):             # 🍀 удача: мина переезжает на другую клетку
            free = [c for c in range(M_TOTAL) if c not in st["mines"] and c not in st["open"] and c != cell]
            if free:
                st["mines"][st["mines"].index(cell)] = random.choice(free)
                row["state"] = st
        if cell in st["mines"]:
            if not await db.finish_session(gid, st, 0):
                return
            await db.record_result(uid, False)
            await casino_stats.record(uid, bet, 0, "mines")
            await edit(msg, mines_text(row, "💥 <b>БУМ!</b>"), mines_kb(gid, row, marks={cell: "💥"}))
            await asyncio.sleep(0.9)
            coins = (await db.get_profile(uid))["coins"]
            await _mines_end(msg, gid, row, f"💥 <b>Ты подорвался на мине!</b>\n💀 <b>Проигрыш: -{fmt_num(bet)}</b> 🪙\n"
                                            f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", hit=cell)
            return

        st["open"].append(cell)
        row["state"] = st
        if len(st["open"]) == M_TOTAL - k:    # всё поле зачищено
            payout = payout_of(bet, mines_mult(k, len(st["open"])))
            if not await db.finish_session(gid, st, payout):
                return
            coins = await settle(uid, bet, payout, "mines")
            await _mines_end(msg, gid, row, f"🏆 <b>Поле зачищено!</b>\n{outcome_line(bet, payout)}\n"
                                            f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")
            return
        await db.save_session_state(gid, st)
        await edit(msg, mines_text(row, "💎 <b>Чисто!</b> Рискнёшь дальше?"), mines_kb(gid, row), final=True)


@router.callback_query(F.data.startswith("mw:"))
async def cb_mines_cash(cq: CallbackQuery):
    gid = int(cq.data.split(":")[1])
    lock = _lock(gid)
    if lock.locked():
        return await cq.answer("⏳")
    async with lock:
        row = await db.get_session(gid)
        if not row or row["kind"] != "mines":
            return await cq.answer("Игра не найдена", show_alert=True)
        if row["user_id"] != cq.from_user.id:
            return await cq.answer("Это не твоя игра 😉", show_alert=True)
        if row["status"] != "active":
            return await cq.answer("Игра уже завершена")
        st, uid, bet, k = row["state"], row["user_id"], row["bet"], row["state"]["k"]
        opened = len(st["open"])
        if opened == 0:                        # ничего не открыто — отмена, ставка возвращается
            if not await db.finish_session(gid, st, bet):
                return await cq.answer("Игра уже завершена")
            await db.add_coins(uid, bet)
            await cq.answer("Ставка возвращена")
            await _mines_end(cq.message, gid, row, f"↩️ Игра отменена, ставка <b>{fmt_num(bet)}</b> 🪙 возвращена")
            return
        payout = payout_of(bet, mines_mult(k, opened))
        if not await db.finish_session(gid, st, payout):
            return await cq.answer("Игра уже завершена")
        coins = await settle(uid, bet, payout, "mines")
        await cq.answer(f"+{fmt_num(payout - bet)} 🪙")
        await _mines_end(cq.message, gid, row, f"✅ <b>Забрал выигрыш!</b>\n{outcome_line(bet, payout)}\n"
                                               f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")


# ═════════════════════════ запуск игр ═════════════════════════
EDIT_GAMES = {"wheel", "scratch", "crash"}


async def launch(game: str, bot: Bot, chat_id: int, user, bet: int, msg: Message | None = None) -> str | None:
    """Проверяет ставку и запускает игру. Возвращает текст ошибки или None."""
    coins = (await db.get_profile(user.id))["coins"]
    err = bet_error(bet, coins)
    if err:
        return err
    if game in DICE:
        return await play_dice(bot, chat_id, user, game, bet, msg)
    if game == "wheel":
        return await play_wheel(bot, chat_id, user, bet, msg)
    if game == "scratch":
        return await play_scratch(bot, chat_id, user, bet, msg)
    if game == "crash":
        return await play_crash(bot, chat_id, user, bet, msg)
    return "❌ Неизвестная игра"


# ───────────── меню и кнопки ─────────────
async def _menu_text(uid: int) -> str:
    coins = (await db.get_profile(uid))["coins"]
    return f"🎮 <b>Игры</b>\n\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙\nВыбери игру 👇"


@router.message(Command("games", "игры"))
async def cmd_games(m: Message):
    await m.answer(await _menu_text(m.from_user.id), reply_markup=games_menu_kb(back=m.chat.type == "private"))


@router.callback_query(F.data.startswith("g:"))
async def cb_game(cq: CallbackQuery, bot: Bot):
    if not cq.message:
        return await cq.answer()
    parts = cq.data.split(":")
    game, uid = parts[1], cq.from_user.id
    if game == "menu":
        await edit(cq.message, await _menu_text(uid), games_menu_kb(back=cq.message.chat.type == "private"), final=True)
        return await cq.answer()
    if game not in TITLES:
        return await cq.answer()
    coins = (await db.get_profile(uid))["coins"]
    if len(parts) == 2:                       # выбор ставки
        await edit(cq.message, picker_text(game, coins), bet_kb(game), final=True)
        return await cq.answer()
    bet = min(coins, config.MAX_BET) if parts[2] == "all" else int(parts[2])
    err = bet_error(bet, coins)
    if err:
        return await cq.answer(err, show_alert=True)
    if game in ("blackjack", "tower", "roulette", "hilo"):
        import handlers_casino
        return await handlers_casino.after_bet(cq, bot, game, bet)
    if game == "mines":
        await edit(cq.message, f"💣 <b>Сапёр</b> • ставка {fmt_num(bet)} 🪙\nСколько мин спрятать на поле (из {M_TOTAL})?\n"
                               f"Чем больше мин — тем выше множитель.", mines_pick_kb(bet), final=True)
        return await cq.answer()
    if game == "dice2":
        await edit(cq.message, f"🎲 <b>Два кубика</b> • ставка {fmt_num(bet)} 🪙\nНа что ставишь?", dice2_pick_kb(bet), final=True)
        return await cq.answer()
    await cq.answer()
    err = await launch(game, bot, cq.message.chat.id, cq.from_user, bet, cq.message)
    if err:
        await bot.send_message(cq.message.chat.id, err)


@router.callback_query(F.data.startswith("d2:"))
async def cb_dice2(cq: CallbackQuery, bot: Bot):
    if not cq.message:
        return await cq.answer()
    _, bet, side = cq.data.split(":")
    bet = int(bet)
    coins = (await db.get_profile(cq.from_user.id))["coins"]
    err = bet_error(bet, coins)
    if err:
        return await cq.answer(err, show_alert=True)
    await cq.answer()
    err = await play_dice2(bot, cq.message.chat.id, cq.from_user, bet, side, cq.message)
    if err:
        await bot.send_message(cq.message.chat.id, err)


# ───────────── команды ─────────────
SIDES = {"меньше": "l", "мен": "l", "low": "l", "l": "l", "<": "l",
         "больше": "h", "бол": "h", "high": "h", "h": "h", ">": "h",
         "семь": "s", "7": "s", "seven": "s", "s": "s", "ровно": "s"}


async def entry(m: Message, bot: Bot, game: str, args: str | None):
    uid = m.from_user.id
    coins = (await db.get_profile(uid))["coins"]
    bet = parse_bet_arg(args, coins)
    if bet is None:                           # без ставки показываем кнопки
        return await m.reply(picker_text(game, coins), reply_markup=bet_kb(game))
    err = bet_error(bet, coins)
    if err:
        return await m.reply(err)
    parts = (args or "").split()
    if game == "mines":
        k = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        if k is None:
            return await m.reply(f"💣 <b>Сапёр</b> • ставка {fmt_num(bet)} 🪙\nСколько мин спрятать на поле (из {M_TOTAL})?",
                                 reply_markup=mines_pick_kb(bet))
        err = await start_mines(bot, m.chat.id, m.from_user, bet, k)
    elif game == "dice2":
        side = SIDES.get(parts[1].lower()) if len(parts) > 1 else None
        if side is None:
            return await m.reply(f"🎲 <b>Два кубика</b> • ставка {fmt_num(bet)} 🪙\nНа что ставишь?", reply_markup=dice2_pick_kb(bet))
        err = await play_dice2(bot, m.chat.id, m.from_user, bet, side, None)
    else:
        msg = await m.reply("🎲 Запускаю…") if game in EDIT_GAMES else None
        err = await launch(game, bot, m.chat.id, m.from_user, bet, msg)
        if err and msg:
            return await edit(msg, err, final=True)
    if err:
        await m.reply(err)


def _register(game: str, names: tuple[str, ...]):
    @router.message(Command(*names))
    async def _handler(m: Message, command: CommandObject, bot: Bot):
        await entry(m, bot, game, command.args)
    _handler.__name__ = f"cmd_{game}"


_register("mines", ("mines", "mine", "сапер", "сапёр", "мины"))
_register("crash", ("crash", "rocket", "ракета"))
_register("wheel", ("wheel", "колесо", "фортуна"))
_register("scratch", ("scratch", "скретч", "лотерея"))
_register("darts", ("darts", "дартс"))
_register("basket", ("basket", "basketball", "баскетбол"))
_register("football", ("football", "футбол"))
_register("bowling", ("bowling", "боулинг"))
_register("dice2", ("twodice", "dice2", "кости"))
