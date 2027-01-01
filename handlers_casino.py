"""Новые игры казино: 🃏 Блэкджек, 🗼 Башня, 🎰 Рулетка (европейская, 0–36), 🃏 Хай-Лоу.

Блэкджек, Башня и Хай-Лоу хранятся в базе (game_sessions) — переживают перезапуск бота, как «Сапёр».
Рулетка — мгновенная игра с анимацией вращения. Запуск: кнопки из /games или команды
/blackjack 100, /tower 100, /roulette 100 красное.
"""
import asyncio
import logging
import math
import random

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, Message

import casino_stats
import config
import luck
from db import db
from handlers_games import (
    NO_COINS_TXT, _busy, _lock, _put, _strip_kb, bet_error, edit, kb, outcome_line,
    parse_bet_arg, payout_of, picker_text, replay_kb, settle, try_busy,
)
from utils import fmt_num, mention

log = logging.getLogger("aurora")
router = Router()


# ═════════════════════════ 🃏 Блэкджек ═════════════════════════
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠️", "♥️", "♦️", "♣️"]
BJ_NATURAL = 2.5      # блэкджек с двух карт платит 3:2


def card_txt(c: int) -> str:
    return f"{RANKS[c % 13]}{SUITS[c // 13]}"


def card_val(c: int) -> int:
    r = c % 13
    return 11 if r == 0 else min(r + 1, 10)


def hand_val(hand: list[int]) -> int:
    total = sum(card_val(c) for c in hand)
    aces = sum(1 for c in hand if c % 13 == 0)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def is_natural(hand: list[int]) -> bool:
    return len(hand) == 2 and hand_val(hand) == 21


def stake_of(row: dict) -> int:
    return row["bet"] * (2 if row["state"].get("dbl") else 1)


def bj_text(row: dict, tail: str = "", reveal: bool = False, np: int | None = None, nd: int | None = None) -> str:
    st = row["state"]
    p, d = st["p"], st["d"]
    p_show = p if np is None else p[:np]
    d_show = d if nd is None else d[:nd]
    if reveal:
        dealer = " ".join(card_txt(c) for c in d_show) + f"  <b>({hand_val(d_show)})</b>"
    else:
        dealer = " ".join([card_txt(d_show[0])] + ["🂠"] * (len(d_show) - 1)) if d_show else "…"
    you = " ".join(card_txt(c) for c in p_show) + (f"  <b>({hand_val(p_show)})</b>" if p_show else "")
    dbl = " • ⏫ удвоено" if st.get("dbl") else ""
    return (f"🃏 <b>Блэкджек</b> • {mention(row['user_id'], st.get('name', ''))}\n"
            f"Ставка: <b>{fmt_num(stake_of(row))}</b> 🪙{dbl}\n\n"
            f"🎩 Дилер: {dealer}\n🙂 Ты: {you or '…'}\n\n{tail or 'Твой ход 👇'}")


def bj_kb(gid: int, row: dict) -> object:
    st = row["state"]
    btns = [[Btn(text="➕ Взять", callback_data=f"bj:h:{gid}"), Btn(text="✋ Хватит", callback_data=f"bj:s:{gid}")]]
    if len(st["p"]) == 2 and not st.get("dbl"):
        btns.append([Btn(text=f"⏫ Удвоить (+{fmt_num(row['bet'])} 🪙)", callback_data=f"bj:d:{gid}")])
    return kb(btns)


async def start_blackjack(bot: Bot, chat_id: int, user, bet: int, msg: Message | None = None) -> str | None:
    uid = user.id
    old = await db.active_session(uid, "blackjack")
    if old:                                   # незавершённая раздача — показываем снова
        await _put(bot, chat_id, msg, bj_text(old, "↩️ У тебя есть незавершённая раздача — доиграй 👇"), bj_kb(old["id"], old))
        return None
    coins = (await db.get_profile(uid))["coins"]
    err = bet_error(bet, coins)
    if err:
        return err
    if not await db.take_coins(uid, bet):
        return NO_COINS_TXT
    deck = list(range(52))
    random.shuffle(deck)
    st = {"deck": deck, "p": [deck.pop(), deck.pop()], "d": [deck.pop(), deck.pop()], "name": user.full_name, "dbl": False}
    gid = await db.create_session(uid, "blackjack", bet, st)
    row = await db.get_session(gid)
    # анимация раздачи
    m = await _put(bot, chat_id, msg, bj_text(row, "🃏 Раздаю карты…", np=0, nd=0), None)
    for np_, nd_ in ((1, 0), (1, 1), (2, 1), (2, 2)):
        await asyncio.sleep(0.55)
        await edit(m, bj_text(row, "🃏 Раздаю карты…", np=np_, nd=nd_), None)
    await asyncio.sleep(0.4)
    if is_natural(st["p"]):
        await _bj_dealer_and_finish(m, gid, row)     # сразу вскрываем: возможна ничья с дилером
        return None
    await edit(m, bj_text(row), bj_kb(gid, row), final=True)
    return None


async def _bj_dealer_and_finish(msg: Message, gid: int, row: dict):
    """Дилер доигрывает до 17 (с анимацией), затем считаем выплату. Вызывать под локом игры."""
    st, uid = row["state"], row["user_id"]
    stake = stake_of(row)
    p, d, deck = st["p"], st["d"], st["deck"]
    pv = hand_val(p)
    await edit(msg, bj_text(row, "🎩 Дилер открывает карту…", reveal=True), None)
    await asyncio.sleep(0.9)
    if not (pv > 21 or is_natural(p)):
        while hand_val(d) < 17:
            d.append(deck.pop())
            await edit(msg, bj_text(row, "🎩 Дилер берёт карту…", reveal=True), None)
            await asyncio.sleep(0.9)
    dv = hand_val(d)
    if pv > 21:
        payout, line = 0, "💥 <b>Перебор!</b>"
    elif is_natural(p):
        payout = stake if is_natural(d) else payout_of(stake, BJ_NATURAL)
        line = "🤝 У обоих блэкджек — ничья" if is_natural(d) else "🃏 <b>БЛЭКДЖЕК!</b> Выплата 3:2"
    elif dv > 21:
        payout, line = stake * 2, "🎩 У дилера перебор!"
    elif pv > dv:
        payout, line = stake * 2, f"✅ {pv} против {dv} — ты выиграл"
    elif pv == dv:
        payout, line = stake, f"🤝 {pv} против {dv} — ничья"
    else:
        payout, line = 0, f"❌ {pv} против {dv} — дилер выиграл"
    if not await db.finish_session(gid, st, payout):
        return
    coins = await settle(uid, stake, payout, "blackjack")
    await edit(msg, bj_text(row, f"{line}\n{outcome_line(stake, payout)}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", reveal=True),
               replay_kb("blackjack", row["bet"]), final=True)


async def _bj_guard(cq: CallbackQuery, gid: int):
    """Общие проверки кнопок блэкджека. Возвращает row или None (ответ уже отправлен)."""
    row = await db.get_session(gid)
    if not row or row["kind"] != "blackjack":
        await cq.answer("Игра не найдена", show_alert=True)
        return None
    if row["user_id"] != cq.from_user.id:
        await cq.answer("Это не твоя игра 😉", show_alert=True)
        return None
    if row["status"] != "active":
        await cq.answer("Игра уже завершена")
        return None
    return row


def _bj_draw(st: dict, uid: int) -> int:
    """Карта игроку. 🍀 Если выпал бы перебор и «повезло» — подменяем на безопасную карту из колоды."""
    deck = st["deck"]
    card = deck.pop()
    if hand_val(st["p"] + [card]) > 21 and luck.lucky(uid):
        for i in range(len(deck) - 1, -1, -1):
            if hand_val(st["p"] + [deck[i]]) <= 21:
                card, deck[i] = deck[i], card
                break
    return card


@router.callback_query(F.data.startswith("bj:"))
async def cb_blackjack(cq: CallbackQuery):
    _, act, gid = cq.data.split(":")
    gid = int(gid)
    lock = _lock(gid)
    if lock.locked():
        return await cq.answer("⏳")
    async with lock:
        row = await _bj_guard(cq, gid)
        if not row:
            return
        st = row["state"]
        msg = cq.message
        if act == "h":
            if st.get("dbl"):
                return await cq.answer()
            st["p"].append(_bj_draw(st, row["user_id"]))
            row["state"] = st
            pv = hand_val(st["p"])
            await cq.answer()
            if pv >= 21:                       # перебор или ровно 21 — ход переходит к дилеру
                return await _bj_dealer_and_finish(msg, gid, row)
            await db.save_session_state(gid, st)
            return await edit(msg, bj_text(row), bj_kb(gid, row), final=True)
        if act == "s":
            await cq.answer()
            return await _bj_dealer_and_finish(msg, gid, row)
        if act == "d":
            if len(st["p"]) != 2 or st.get("dbl"):
                return await cq.answer("Удвоить можно только с первых двух карт", show_alert=True)
            if not await db.take_coins(row["user_id"], row["bet"]):
                return await cq.answer("❌ Не хватает монет на удвоение", show_alert=True)
            st["dbl"] = True
            st["p"].append(_bj_draw(st, row["user_id"]))
            await db.save_session_state(gid, st)
            row["state"] = st
            await cq.answer("⏫ Ставка удвоена")
            return await _bj_dealer_and_finish(msg, gid, row)
        await cq.answer()


# ═════════════════════════ 🗼 Башня ═════════════════════════
T_FLOORS = 7
T_MODES = {"e": (4, "🟢 Лёгкая"), "m": (3, "🟡 Средняя"), "h": (2, "🔴 Сложная")}
T_ALIASES = {"e": "e", "легко": "e", "лёгкая": "e", "легкая": "e", "easy": "e",
             "m": "m", "средняя": "m", "норм": "m", "medium": "m",
             "h": "h", "сложная": "h", "hard": "h", "хард": "h"}


def tower_mult(cells: int, floors_done: int) -> float:
    """Шанс пройти этаж = (cells-1)/cells; множитель с 5% преимуществом казино."""
    return 1.0 if floors_done <= 0 else 0.95 * (cells / (cells - 1)) ** floors_done


def tower_pick_kb(bet: int):
    rows = [[Btn(text=f"{name} • {cells} клетки • до x{tower_mult(cells, T_FLOORS):.1f}", callback_data=f"tn:{bet}:{code}")]
            for code, (cells, name) in T_MODES.items()]
    rows.append([Btn(text="◀️ Назад", callback_data="g:tower")])
    return kb(rows)


def tower_text(row: dict, tail: str = "", final: bool = False) -> str:
    st, bet = row["state"], row["bet"]
    cells, name = T_MODES[st["mode"]]
    done = len(st["picks"])
    lines = [f"🗼 <b>Башня</b> • {mention(row['user_id'], st.get('name', ''))}",
             f"Ставка: <b>{fmt_num(bet)}</b> 🪙 • {name} ({cells} клетки, 1 ловушка)",
             f"🧱 Этаж: <b>{done}/{T_FLOORS}</b>"]
    if done:
        m = tower_mult(cells, done)
        lines.append(f"📈 Множитель: <b>x{m:.2f}</b> → забрать <b>{fmt_num(payout_of(bet, m))}</b> 🪙")
    if done < T_FLOORS and not final:
        lines.append(f"➡️ Следующий этаж: x{tower_mult(cells, done + 1):.2f}")
    lines += ["", tail or "Выбери клетку на текущем этаже 👇"]
    return "\n".join(lines)


def tower_kb(gid: int, row: dict, reveal: bool = False, hit: int | None = None, mark: int | None = None):
    st, bet = row["state"], row["bet"]
    cells, picks, mines = st["cells"], st["picks"], st["mines"]
    cur = len(picks)
    rows = []
    for f in range(T_FLOORS - 1, -1, -1):          # верхний этаж — первым
        line = []
        for c in range(cells):
            if f < cur:                            # пройденный этаж
                txt = "💎" if c == picks[f] else ("💣" if reveal and c == mines[f] else "▫️")
                line.append(Btn(text=txt, callback_data="mx"))
            elif f == cur and not reveal:          # текущий этаж — кликабельный
                line.append(Btn(text="🔍" if mark == c else "⬜", callback_data="mx" if mark is not None else f"tw:{gid}:{c}"))
            elif f == cur and reveal:              # этаж, где закончилась игра
                txt = "💥" if c == hit else ("💣" if c == mines[f] else "▫️")
                line.append(Btn(text=txt, callback_data="mx"))
            else:                                  # этажи выше
                txt = "💣" if reveal and c == mines[f] else ("▫️" if reveal else "⬛")
                line.append(Btn(text=txt, callback_data="mx"))
        rows.append(line)
    if reveal:
        rows.append([Btn(text=f"🔁 Ещё раз ({fmt_num(bet)} 🪙)", callback_data=f"tn:{bet}:{st['mode']}"),
                     Btn(text="◀️ К играм", callback_data="g:menu")])
    elif mark is not None:
        rows.append([Btn(text="⏳", callback_data="mx")])
    elif cur:
        m = tower_mult(cells, cur)
        rows.append([Btn(text=f"💰 Забрать {fmt_num(payout_of(bet, m))} 🪙 (x{m:.2f})", callback_data=f"tc:{gid}")])
    else:
        rows.append([Btn(text="↩️ Отменить (вернуть ставку)", callback_data=f"tc:{gid}")])
    return kb(rows)


async def start_tower(bot: Bot, chat_id: int, user, bet: int, mode: str, msg: Message | None = None) -> str | None:
    uid = user.id
    if mode not in T_MODES:
        return "❌ Неизвестная сложность"
    old = await db.active_session(uid, "tower")
    if old:
        await _put(bot, chat_id, msg, tower_text(old, "↩️ У тебя есть незавершённая игра — доиграй или забери выигрыш 👇"),
                   tower_kb(old["id"], old))
        return None
    coins = (await db.get_profile(uid))["coins"]
    err = bet_error(bet, coins)
    if err:
        return err
    if not await db.take_coins(uid, bet):
        return NO_COINS_TXT
    cells = T_MODES[mode][0]
    st = {"mode": mode, "cells": cells, "mines": [random.randrange(cells) for _ in range(T_FLOORS)],
          "picks": [], "name": user.full_name}
    gid = await db.create_session(uid, "tower", bet, st)
    row = await db.get_session(gid)
    await _put(bot, chat_id, msg, tower_text(row), tower_kb(gid, row))
    return None


async def _tower_guard(cq: CallbackQuery, gid: int):
    row = await db.get_session(gid)
    if not row or row["kind"] != "tower":
        await cq.answer("Игра не найдена", show_alert=True)
        return None
    if row["user_id"] != cq.from_user.id:
        await cq.answer("Это не твоя игра 😉", show_alert=True)
        return None
    if row["status"] != "active":
        await cq.answer("Игра уже завершена")
        return None
    return row


@router.callback_query(F.data.startswith("tn:"))
async def cb_tower_new(cq: CallbackQuery, bot: Bot):
    if not cq.message:
        return await cq.answer()
    _, bet, mode = cq.data.split(":")
    err = await start_tower(bot, cq.message.chat.id, cq.from_user, int(bet), mode, cq.message)
    await (cq.answer(err, show_alert=True) if err else cq.answer())


@router.callback_query(F.data.startswith("tw:"))
async def cb_tower_click(cq: CallbackQuery):
    _, gid, cell = cq.data.split(":")
    gid, cell = int(gid), int(cell)
    lock = _lock(gid)
    if lock.locked():
        return await cq.answer("⏳")
    async with lock:
        row = await _tower_guard(cq, gid)
        if not row:
            return
        st, uid, bet = row["state"], row["user_id"], row["bet"]
        cells, cur = st["cells"], len(st["picks"])
        if not 0 <= cell < cells or cur >= T_FLOORS:
            return await cq.answer()
        await cq.answer()
        msg = cq.message
        await edit(msg, tower_text(row, "🔍 Проверяю клетку…"), tower_kb(gid, row, mark=cell))
        await asyncio.sleep(0.6)
        if cell == st["mines"][cur] and luck.lucky(uid):        # 🍀 удача: ловушка переезжает на другую клетку
            st["mines"][cur] = random.choice([c for c in range(cells) if c != cell])
            row["state"] = st
        if cell == st["mines"][cur]:
            if not await db.finish_session(gid, st, 0):
                return
            await db.record_result(uid, False)
            await casino_stats.record(uid, bet, 0, "tower")
            coins = (await db.get_profile(uid))["coins"]
            return await edit(msg, tower_text(row, f"💥 <b>Ловушка!</b>\n💀 <b>Проигрыш: -{fmt_num(bet)}</b> 🪙\n"
                                                   f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", final=True),
                              tower_kb(gid, row, reveal=True, hit=cell), final=True)
        st["picks"].append(cell)
        row["state"] = st
        if len(st["picks"]) == T_FLOORS:
            payout = payout_of(bet, tower_mult(st["cells"], T_FLOORS))
            if not await db.finish_session(gid, st, payout):
                return
            coins = await settle(uid, bet, payout, "tower")
            return await edit(msg, tower_text(row, f"🏆 <b>Ты покорил башню!</b>\n{outcome_line(bet, payout)}\n"
                                                   f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", final=True),
                              tower_kb(gid, row, reveal=True), final=True)
        await db.save_session_state(gid, st)
        await edit(msg, tower_text(row, "💎 <b>Этаж пройден!</b> Поднимаешься выше?"), tower_kb(gid, row), final=True)


@router.callback_query(F.data.startswith("tc:"))
async def cb_tower_cash(cq: CallbackQuery):
    gid = int(cq.data.split(":")[1])
    lock = _lock(gid)
    if lock.locked():
        return await cq.answer("⏳")
    async with lock:
        row = await _tower_guard(cq, gid)
        if not row:
            return
        st, uid, bet = row["state"], row["user_id"], row["bet"]
        done = len(st["picks"])
        if done == 0:
            if not await db.finish_session(gid, st, bet):
                return await cq.answer("Игра уже завершена")
            await db.add_coins(uid, bet)
            await cq.answer("Ставка возвращена")
            return await edit(cq.message, tower_text(row, f"↩️ Игра отменена, ставка <b>{fmt_num(bet)}</b> 🪙 возвращена", final=True),
                              tower_kb(gid, row, reveal=True), final=True)
        payout = payout_of(bet, tower_mult(st["cells"], done))
        if not await db.finish_session(gid, st, payout):
            return await cq.answer("Игра уже завершена")
        coins = await settle(uid, bet, payout, "tower")
        await cq.answer(f"+{fmt_num(payout - bet)} 🪙")
        await edit(cq.message, tower_text(row, f"✅ <b>Забрал выигрыш!</b>\n{outcome_line(bet, payout)}\n"
                                               f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", final=True),
                   tower_kb(gid, row, reveal=True), final=True)


# ═════════════════════════ 🎰 Рулетка ═════════════════════════
RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
WHEEL_ORDER = [0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20, 14,
               31, 9, 22, 18, 29, 7, 28, 12, 35, 3, 26]
STRAIGHT_MULT = 32.0


def r_color(n: int) -> str:
    return "🟢" if n == 0 else ("🔴" if n in RED else "⚫")


# код → (название, множитель, функция «выиграло ли число»)
R_BETS = {
    "red": ("🔴 Красное", 1.9, lambda n: n in RED),
    "black": ("⚫ Чёрное", 1.9, lambda n: n != 0 and n not in RED),
    "even": ("Чётное", 1.9, lambda n: n != 0 and n % 2 == 0),
    "odd": ("Нечётное", 1.9, lambda n: n % 2 == 1),
    "low": ("1–18", 1.9, lambda n: 1 <= n <= 18),
    "high": ("19–36", 1.9, lambda n: 19 <= n <= 36),
    "d1": ("1–12", 2.8, lambda n: 1 <= n <= 12),
    "d2": ("13–24", 2.8, lambda n: 13 <= n <= 24),
    "d3": ("25–36", 2.8, lambda n: 25 <= n <= 36),
}
R_WORDS = {
    "красное": "red", "красный": "red", "кр": "red", "red": "red", "r": "red",
    "черное": "black", "чёрное": "black", "черный": "black", "чёрный": "black", "чер": "black", "black": "black", "b": "black",
    "чет": "even", "чёт": "even", "четное": "even", "чётное": "even", "even": "even",
    "нечет": "odd", "нечёт": "odd", "нечетное": "odd", "нечётное": "odd", "odd": "odd",
    "1-18": "low", "1–18": "low", "low": "low", "19-36": "high", "19–36": "high", "high": "high",
    "1-12": "d1", "1–12": "d1", "13-24": "d2", "13–24": "d2", "25-36": "d3", "25–36": "d3",
    "зеро": "n0", "zero": "n0",
}


def r_resolve(code: str):
    """code → (название, множитель, проверка) либо None. 'n17' — ставка на число."""
    if code in R_BETS:
        return R_BETS[code]
    if code.startswith("n") and code[1:].isdigit() and 0 <= int(code[1:]) <= 36:
        n = int(code[1:])
        return (f"{r_color(n)} Число {n}", STRAIGHT_MULT, lambda x, n=n: x == n)
    return None


def roulette_pick_kb(bet: int):
    def b(code):
        name, mult, _ = R_BETS[code]
        return Btn(text=f"{name} x{mult:g}", callback_data=f"rt:{bet}:{code}")
    return kb([[b("red"), b("black")], [b("even"), b("odd")], [b("low"), b("high")],
               [b("d1"), b("d2"), b("d3")],
               [Btn(text=f"🟢 Зеро x{STRAIGHT_MULT:g}", callback_data=f"rt:{bet}:n0")],
               [Btn(text="◀️ Назад", callback_data="g:roulette")]])


def roulette_frame(pos: int, tail: str = "") -> str:
    n = len(WHEEL_ORDER)
    cells = []
    for k in range(-2, 3):
        x = WHEEL_ORDER[(pos + k) % n]
        t = f"{r_color(x)}{x}"
        cells.append(f"「{t}」" if k == 0 else t)
    return "🎰 <b>Рулетка</b>\n\n" + "  ".join(cells) + (f"\n\n{tail}" if tail else "\n\n🌀 Шарик крутится…")


async def play_roulette(bot: Bot, chat_id: int, user, bet: int, code: str, msg: Message | None) -> str | None:
    uid = user.id
    spec = r_resolve(code)
    if not spec:
        return "❌ Неизвестная ставка"
    name, mult, wins = spec
    if not try_busy(uid):
        return "⏳ Дождись окончания текущей игры"
    try:
        if not await db.take_coins(uid, bet):
            return NO_COINS_TXT
        n = random.randrange(37)
        if not wins(n) and luck.lucky(uid):                     # 🍀 удача: выпадает выигрышное число
            n = random.choice([x for x in range(37) if wins(x)] or [n])
        idx = WHEEL_ORDER.index(n)
        L = len(WHEEL_ORDER)
        try:
            m = await _put(bot, chat_id, msg, roulette_frame(idx - 16, f"Ставка: <b>{fmt_num(bet)}</b> 🪙 на {name}\n🌀 Крутим…"), None)
            for off, pause in ((13, 0.5), (10, 0.55), (7, 0.65), (5, 0.75), (3, 0.9), (2, 1.0), (1, 1.1), (0, 0)):
                await asyncio.sleep(pause or 0.2)
                await edit(m, roulette_frame((idx - off) % L, f"Ставка: <b>{fmt_num(bet)}</b> 🪙 на {name}"), None)
        except Exception:
            log.exception("roulette animation failed")
            m = None
        win = wins(n)
        payout = payout_of(bet, mult) if win else 0
        coins = await settle(uid, bet, payout, "roulette")
        text = (f"🎰 <b>Рулетка</b>\n\nВыпало: <b>{r_color(n)} {n}</b>\nТвоя ставка: {name} (x{mult:g})\n\n"
                f"{outcome_line(bet, payout)}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙")
        markup = replay_kb("roulette", bet, extra=f"rt:{bet}:{code}")
        if m is not None:
            await edit(m, text, markup, final=True)
        else:
            await bot.send_message(chat_id, text, reply_markup=markup)
        return None
    finally:
        _busy.discard(uid)


@router.callback_query(F.data.startswith("rt:"))
async def cb_roulette(cq: CallbackQuery, bot: Bot):
    if not cq.message:
        return await cq.answer()
    _, bet, code = cq.data.split(":")
    bet = int(bet)
    coins = (await db.get_profile(cq.from_user.id))["coins"]
    err = bet_error(bet, coins)
    if err:
        return await cq.answer(err, show_alert=True)
    await cq.answer()
    err = await play_roulette(bot, cq.message.chat.id, cq.from_user, bet, code, cq.message)
    if err:
        await bot.send_message(cq.message.chat.id, err)


# ═════════════════════════ 🃏 Хай-Лоу ═════════════════════════
def hl_val(c: int) -> int:
    """Старшинство карты 2…14 (туз — старший)."""
    return 14 if c % 13 == 0 else c % 13 + 1


def hl_probs(v: int) -> tuple[float, float]:
    """(шанс «выше», шанс «ниже») для карты старшинства v; одинаковый ранг проигрывает."""
    return (14 - v) / 13, (v - 2) / 13


def hl_step_mult(v: int, high: bool) -> float:
    p = hl_probs(v)[0 if high else 1]
    return config.HILO_EDGE / p if p > 0 else 0.0


def hl_text(row: dict, tail: str = "", cur: int | None = None) -> str:
    st, bet = row["state"], row["bet"]
    cur = st["cur"] if cur is None else cur
    lines = [f"🃏 <b>Хай-Лоу</b> • {mention(row['user_id'], st.get('name', ''))}",
             f"Ставка: <b>{fmt_num(bet)}</b> 🪙"]
    if len(st["hist"]) > 1:
        lines.append("🂠 Карты: " + " → ".join(card_txt(c) for c in st["hist"][-6:]))
    lines += ["", f"🎴 Текущая карта: <b>【{card_txt(cur)}】</b>"]
    if st["steps"]:
        lines.append(f"📈 Верных ответов: <b>{st['steps']}</b> • множитель <b>x{st['mult']:.2f}</b> → забрать "
                     f"<b>{fmt_num(payout_of(bet, st['mult']))}</b> 🪙")
    lines += ["", tail or "Следующая карта будет выше или ниже? 👇"]
    return "\n".join(lines)


def hl_kb(gid: int, row: dict, busy: bool = False, final: bool = False):
    st, bet = row["state"], row["bet"]
    if final:
        return replay_kb("hilo", bet)
    if busy:
        return kb([[Btn(text="⏳", callback_data="mx")]])
    v = hl_val(st["cur"])
    ph, pl = hl_probs(v)
    btns = []
    if ph > 0:
        btns.append(Btn(text=f"⬆️ Выше x{hl_step_mult(v, True):.2f} ({ph * 100:.0f}%)", callback_data=f"hl:h:{gid}"))
    if pl > 0:
        btns.append(Btn(text=f"⬇️ Ниже x{hl_step_mult(v, False):.2f} ({pl * 100:.0f}%)", callback_data=f"hl:l:{gid}"))
    rows = [btns]
    if st["steps"]:
        rows.append([Btn(text=f"💰 Забрать {fmt_num(payout_of(bet, st['mult']))} 🪙 (x{st['mult']:.2f})", callback_data=f"hl:c:{gid}")])
    else:
        rows.append([Btn(text="↩️ Отменить (вернуть ставку)", callback_data=f"hl:c:{gid}")])
    return kb(rows)


async def start_hilo(bot: Bot, chat_id: int, user, bet: int, msg: Message | None = None) -> str | None:
    uid = user.id
    old = await db.active_session(uid, "hilo")
    if old:
        await _put(bot, chat_id, msg, hl_text(old, "↩️ У тебя есть незавершённая игра — доиграй или забери выигрыш 👇"), hl_kb(old["id"], old))
        return None
    coins = (await db.get_profile(uid))["coins"]
    err = bet_error(bet, coins)
    if err:
        return err
    if not await db.take_coins(uid, bet):
        return NO_COINS_TXT
    first = random.randrange(52)
    st = {"cur": first, "hist": [first], "mult": 1.0, "steps": 0, "name": user.full_name}
    gid = await db.create_session(uid, "hilo", bet, st)
    row = await db.get_session(gid)
    await _put(bot, chat_id, msg, hl_text(row), hl_kb(gid, row))
    return None


async def _hl_guard(cq: CallbackQuery, gid: int):
    row = await db.get_session(gid)
    if not row or row["kind"] != "hilo":
        await cq.answer("Игра не найдена", show_alert=True)
        return None
    if row["user_id"] != cq.from_user.id:
        await cq.answer("Это не твоя игра 😉", show_alert=True)
        return None
    if row["status"] != "active":
        await cq.answer("Игра уже завершена")
        return None
    return row


async def _hl_cashout(msg: Message, gid: int, row: dict, head: str):
    """Забрать выигрыш (вызывать под локом игры). Возвращает False, если игра уже закрыта."""
    st, uid, bet = row["state"], row["user_id"], row["bet"]
    payout = payout_of(bet, st["mult"])
    if not await db.finish_session(gid, st, payout):
        return False
    coins = await settle(uid, bet, payout, "hilo")
    await edit(msg, hl_text(row, f"{head}\n{outcome_line(bet, payout)}\n💰 Баланс: <b>{fmt_num(coins)}</b> 🪙"),
               hl_kb(gid, row, final=True), final=True)
    return True


@router.callback_query(F.data.startswith("hl:"))
async def cb_hilo(cq: CallbackQuery):
    _, act, gid = cq.data.split(":")
    gid = int(gid)
    lock = _lock(gid)
    if lock.locked():
        return await cq.answer("⏳")
    async with lock:
        row = await _hl_guard(cq, gid)
        if not row:
            return
        st, uid, bet = row["state"], row["user_id"], row["bet"]
        msg = cq.message
        if act == "c":
            if st["steps"] == 0:                 # ничего не угадано — отмена, ставка возвращается
                if not await db.finish_session(gid, st, bet):
                    return await cq.answer("Игра уже завершена")
                await db.add_coins(uid, bet)
                await cq.answer("Ставка возвращена")
                return await edit(msg, hl_text(row, f"↩️ Игра отменена, ставка <b>{fmt_num(bet)}</b> 🪙 возвращена"),
                                  hl_kb(gid, row, final=True), final=True)
            await cq.answer(f"+{fmt_num(payout_of(bet, st['mult']) - bet)} 🪙")
            return await _hl_cashout(msg, gid, row, "✅ <b>Забрал выигрыш!</b>")
        if act not in ("h", "l"):
            return await cq.answer()
        high = act == "h"
        v = hl_val(st["cur"])
        if hl_probs(v)[0 if high else 1] <= 0:
            return await cq.answer("Так не получится — выбери другое 😉", show_alert=True)
        await cq.answer()
        await edit(msg, hl_text(row, "🃏 Открываю карту…"), hl_kb(gid, row, busy=True))
        await asyncio.sleep(0.7)
        new = random.randrange(52)
        if not (hl_val(new) > v if high else hl_val(new) < v) and luck.lucky(uid):   # 🍀 удача: выпадает верная карта
            new = random.choice([c for c in range(52) if (hl_val(c) > v if high else hl_val(c) < v)] or [new])
        nv = hl_val(new)
        win = nv > v if high else nv < v
        if not win:
            if not await db.finish_session(gid, st, 0):
                return
            st["hist"].append(new)
            await db.record_result(uid, False)
            await casino_stats.record(uid, bet, 0, "hilo")
            coins = (await db.get_profile(uid))["coins"]
            why = "одинаковый ранг" if nv == v else ("выпала " + ("меньшая" if high else "большая"))
            return await edit(msg, hl_text(row, f"❌ <b>Не угадал</b> ({why}: {card_txt(new)})\n💀 <b>Проигрыш: -{fmt_num(bet)}</b> 🪙\n"
                                              f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", cur=new),
                              hl_kb(gid, row, final=True), final=True)
        st["mult"] *= hl_step_mult(v, high)
        st["steps"] += 1
        st["cur"] = new
        st["hist"].append(new)
        row["state"] = st
        if st["mult"] >= config.HILO_MAX_MULT:    # потолок множителя — выигрыш забирается сам
            st["mult"] = config.HILO_MAX_MULT
            return await _hl_cashout(msg, gid, row, "🏆 <b>Максимальный множитель!</b> Выигрыш забран автоматически.")
        await db.save_session_state(gid, st)
        await edit(msg, hl_text(row, "✅ <b>Верно!</b> Что дальше?"), hl_kb(gid, row), final=True)


# ═════════════════════════ вход из меню /games и команд ═════════════════════════
async def after_bet(cq: CallbackQuery, bot: Bot, game: str, bet: int):
    """Вызывается из handlers_games.cb_game, когда игрок выбрал ставку кнопкой."""
    if game == "blackjack":
        await cq.answer()
        err = await start_blackjack(bot, cq.message.chat.id, cq.from_user, bet, cq.message)
    elif game == "hilo":
        await cq.answer()
        err = await start_hilo(bot, cq.message.chat.id, cq.from_user, bet, cq.message)
    elif game == "tower":
        await edit(cq.message, f"🗼 <b>Башня</b> • ставка {fmt_num(bet)} 🪙\nВыбери сложность:", tower_pick_kb(bet), final=True)
        return await cq.answer()
    else:  # roulette
        await edit(cq.message, f"🎰 <b>Рулетка</b> • ставка {fmt_num(bet)} 🪙\nНа что ставишь?\n"
                               f"<i>На конкретное число: /roulette {bet} 17 (x{STRAIGHT_MULT:g})</i>",
                   roulette_pick_kb(bet), final=True)
        return await cq.answer()
    if err:
        await bot.send_message(cq.message.chat.id, err)


@router.message(Command("blackjack", "bj", "блэкджек", "очко", "21"))
async def cmd_blackjack(m: Message, command: CommandObject, bot: Bot):
    coins = (await db.get_profile(m.from_user.id))["coins"]
    bet = parse_bet_arg(command.args, coins)
    if bet is None:
        from handlers_games import bet_kb
        return await m.reply(picker_text("blackjack", coins), reply_markup=bet_kb("blackjack"))
    err = bet_error(bet, coins)
    if not err:
        err = await start_blackjack(bot, m.chat.id, m.from_user, bet)
    if err:
        await m.reply(err)


@router.message(Command("tower", "башня"))
async def cmd_tower(m: Message, command: CommandObject, bot: Bot):
    coins = (await db.get_profile(m.from_user.id))["coins"]
    bet = parse_bet_arg(command.args, coins)
    if bet is None:
        from handlers_games import bet_kb
        return await m.reply(picker_text("tower", coins), reply_markup=bet_kb("tower"))
    err = bet_error(bet, coins)
    if err:
        return await m.reply(err)
    parts = (command.args or "").split()
    mode = T_ALIASES.get(parts[1].lower()) if len(parts) > 1 else None
    if mode is None:
        return await m.reply(f"🗼 <b>Башня</b> • ставка {fmt_num(bet)} 🪙\nВыбери сложность:", reply_markup=tower_pick_kb(bet))
    err = await start_tower(bot, m.chat.id, m.from_user, bet, mode)
    if err:
        await m.reply(err)


@router.message(Command("roulette", "рулетка"))
async def cmd_roulette(m: Message, command: CommandObject, bot: Bot):
    coins = (await db.get_profile(m.from_user.id))["coins"]
    bet = parse_bet_arg(command.args, coins)
    if bet is None:
        from handlers_games import bet_kb
        return await m.reply(picker_text("roulette", coins), reply_markup=bet_kb("roulette"))
    err = bet_error(bet, coins)
    if err:
        return await m.reply(err)
    parts = (command.args or "").split()
    word = parts[1].lower() if len(parts) > 1 else ""
    code = R_WORDS.get(word)
    if code is None and word.isdigit() and 0 <= int(word) <= 36:
        code = f"n{int(word)}"
    if code is None:
        return await m.reply(f"🎰 <b>Рулетка</b> • ставка {fmt_num(bet)} 🪙\nНа что ставишь?", reply_markup=roulette_pick_kb(bet))
    err = await play_roulette(bot, m.chat.id, m.from_user, bet, code, None)
    if err:
        await m.reply(err)


@router.message(Command("hilo", "highlow", "хайлоу", "хай-лоу"))
async def cmd_hilo(m: Message, command: CommandObject, bot: Bot):
    coins = (await db.get_profile(m.from_user.id))["coins"]
    bet = parse_bet_arg(command.args, coins)
    if bet is None:
        from handlers_games import bet_kb
        return await m.reply(picker_text("hilo", coins), reply_markup=bet_kb("hilo"))
    err = bet_error(bet, coins)
    if not err:
        err = await start_hilo(bot, m.chat.id, m.from_user, bet)
    if err:
        await m.reply(err)
