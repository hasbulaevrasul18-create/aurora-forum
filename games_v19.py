"""v19 · Модуль 4 — игры (идеи 14–17).

14. `/fortune` — колесо фортуны с общим джекпотом (растёт с каждой ставкой).
15. `/quest`   — ежедневные задания (покрутить, открыть кейс, написать 5 сообщений).
16. `/battle`  — дуэль на монеты: ответ на сообщение + кнопки «принять/отказаться».
17. `/unbox`   — кейс с анимацией прокрутки (сообщение редактируется 5 раз).
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import random

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
from db import db
from utils import esc, fmt_num, mention

log = logging.getLogger("aurelian.games19")
router = Router(name="games_v19")

BETS = (100, 500, 1000, 5000)
WHEEL = [(0, 0.30), (1.5, 0.25), (2.0, 0.18), (3.0, 0.12), (5.0, 0.08), (10.0, 0.05), (0, 0.02)]
JACKPOT_CHANCE = 0.02
JACKPOT_FEE = 0.02          # 2 % ставки уходит в общий банк
QUEST_TASKS = {
    "spin": ("🎡 Покрутить колесо", 1, 300),
    "unbox": ("📦 Открыть кейс", 1, 300),
    "msg": ("💬 Написать 5 сообщений в чат", 5, 500),
}
_msg_counter: dict[tuple[int, str], int] = {}


def _fmt(n) -> str:
    return f"{int(n):,}".replace(",", " ")


async def _coins(user_id: int) -> int:
    row = await ck.fetchone("SELECT coins FROM profiles WHERE user_id=?", (user_id,))
    return int((row or {}).get("coins") or 0)


def _today() -> str:
    return datetime.date.today().isoformat()


async def _quest_add(user_id: int, task: str, amount: int = 1) -> None:
    day = _today()
    await ck.execute(
        "INSERT INTO quests_progress (user_id, day, task, done, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(user_id, day, task) DO UPDATE SET done=done+excluded.done, "
        "updated_at=excluded.updated_at",
        (user_id, day, task, amount, ck.now()))


# ═══════════════════════════ 14. колесо фортуны ══════════════════════════
async def _jackpot() -> dict:
    row = await ck.fetchone("SELECT * FROM jackpot WHERE id=1")
    if not row:
        await ck.execute("INSERT OR IGNORE INTO jackpot (id, pool) VALUES (1, 0)")
        row = await ck.fetchone("SELECT * FROM jackpot WHERE id=1")
    return dict(row or {"pool": 0})


@router.message(ck.cmd("fortune"))
async def cmd_fortune(message: Message):
    jp = await _jackpot()
    await message.answer(
        "🎡 <b>Колесо фортуны</b>\n\n"
        f"💰 Джекпот: <b>{_fmt(jp['pool'])}</b> монет\n"
        f"🎯 Шанс сорвать джекпот: {int(JACKPOT_CHANCE * 100)}%\n"
        f"💸 {int(JACKPOT_FEE * 100)}% каждой ставки идёт в общий банк\n\n"
        "Выбери ставку — и крути:",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"🎡 {_fmt(b)}", callback_data=f"gm19:spin:{b}") for b in BETS],
            [Btn(text=f"🏆 Джекпот: {_fmt(jp['pool'])}", callback_data="gm19:jp")],
        ]),
    )


@router.callback_query(F.data.startswith("gm19:spin:"))
async def cb_spin(cq: CallbackQuery):
    bet = int(cq.data.split(":")[2])
    user_id = cq.from_user.id
    if await _coins(user_id) < bet:
        return await ck.safe_answer(cq, f"💰 Нужно {_fmt(bet)} монет", True)
    if not await db.take_coins(user_id, bet):
        return await ck.safe_answer(cq, "💰 Не удалось списать ставку", True)

    fee = max(1, int(bet * JACKPOT_FEE))
    await ck.execute("UPDATE jackpot SET pool = pool + ? WHERE id=1", (fee,))
    jp = await _jackpot()

    jackpot_hit = random.random() < JACKPOT_CHANCE and int(jp["pool"]) > 0
    if jackpot_hit:
        payout = int(jp["pool"])
        await ck.execute("UPDATE jackpot SET pool=0, last_winner=?, last_win=?, dropped_at=? WHERE id=1",
                         (user_id, payout, ck.now()))
        mult = round(payout / bet, 2) if bet else 0
    else:
        mult = random.choices([m for m, _ in WHEEL], weights=[w for _, w in WHEEL])[0]
        payout = int(bet * mult)
        if payout:
            await db.add_coins(user_id, payout)
            await ck.execute("UPDATE jackpot SET pool = pool - 0 WHERE id=1")
    await ck.insert("wheel_spins", user_id=user_id, bet=bet, mult=float(mult),
                    payout=payout, created_at=ck.now())
    await _quest_add(user_id, "spin")
    if jackpot_hit:
        text = (f"🎉🎉 <b>ДЖЕКПОТ!</b> {mention(user_id, cq.from_user.full_name)}\n"
                f"Забрал весь банк: <b>{_fmt(payout)}</b> монет (×{mult})")
        try:
            await cq.bot.send_message(
                int(getattr(config, "LOG_CHAT_ID", 0) or cq.message.chat.id),
                f"🏆 {mention(user_id, cq.from_user.full_name)} сорвал джекпот: {_fmt(payout)} монет")
        except Exception:  # noqa: BLE001
            pass
    elif payout:
        text = (f"🎡 Ставка {_fmt(bet)} → множитель ×{mult} → "
                f"<b>+{_fmt(payout)}</b> монет")
    else:
        text = f"🎡 Ставка {_fmt(bet)} → мимо. Джекпот растёт: {_fmt(int(jp['pool']) + fee)}"
    await ck.safe_edit(cq.message, text, Kb(inline_keyboard=[
        [Btn(text="🎡 Ещё раз", callback_data=f"gm19:spin:{bet}")],
        [Btn(text="🏆 Джекпот", callback_data="gm19:jp")],
    ]))
    await ck.safe_answer(cq)


@router.callback_query(F.data == "gm19:jp")
async def cb_jackpot(cq: CallbackQuery):
    jp = await _jackpot()
    await ck.safe_answer(cq, f"🏆 В банке {_fmt(jp['pool'])} монет", True)


# ═══════════════════════════ 15. ежедневные задания ══════════════════════
@router.message(ck.cmd("quest"))
async def cmd_quest(message: Message):
    user_id = message.from_user.id
    day = _today()
    mem = _msg_counter.get((user_id, day), 0)
    if mem:
        await _quest_add(user_id, "msg", mem)
        _msg_counter[(user_id, day)] = 0
    rows = {r["task"]: dict(r) for r in await ck.fetchall(
        "SELECT * FROM quests_progress WHERE user_id=? AND day=?", (user_id, day))}
    lines = [f"🗓 <b>Задания на {day}</b>\n"]
    kb_rows = []
    for key, (label, need, reward) in QUEST_TASKS.items():
        r = rows.get(key, {"done": 0, "claimed": 0})
        done = min(int(r["done"] or 0), need)
        mark = "✅" if int(r["claimed"] or 0) else ("🎁" if done >= need else "▫️")
        lines.append(f"{mark} {label}: <b>{done}/{need}</b> → {_fmt(reward)} монет")
        if done >= need and not int(r["claimed"] or 0):
            kb_rows.append([Btn(text=f"🎁 Забрать за «{label.split(' ', 1)[1]}»",
                                callback_data=f"gm19:q:{key}")])
    kb_rows.append([Btn(text="🎡 Крутить колесо", callback_data="gm19:spin:100")])
    await message.answer("\n".join(lines), reply_markup=Kb(inline_keyboard=kb_rows))


@router.callback_query(F.data.startswith("gm19:q:"))
async def cb_quest_claim(cq: CallbackQuery):
    task = cq.data.split(":")[2]
    user_id, day = cq.from_user.id, _today()
    if task not in QUEST_TASKS:
        return await ck.safe_answer(cq, "Неизвестное задание", True)
    _label, need, reward = QUEST_TASKS[task]
    r = await ck.fetchone("SELECT * FROM quests_progress WHERE user_id=? AND day=? AND task=?",
                          (user_id, day, task))
    if not r or int(r["done"] or 0) < need:
        return await ck.safe_answer(cq, "Задание ещё не выполнено", True)
    if int(r["claimed"] or 0):
        return await ck.safe_answer(cq, "Награда уже получена", True)
    await ck.execute("UPDATE quests_progress SET claimed=1 WHERE user_id=? AND day=? AND task=?",
                     (user_id, day, task))
    await db.add_coins(user_id, reward)
    await ck.safe_answer(cq, f"🎁 +{_fmt(reward)} монет", True)


class QuestMiddleware(BaseMiddleware):
    """Считает сообщения для задания «написать 5 сообщений» (только счётчик в памяти)."""

    async def __call__(self, handler, event: Message, data):
        try:
            user = getattr(event, "from_user", None)
            chat = getattr(event, "chat", None)
            if user and chat and not user.is_bot and ck.type_str(chat.type) in ("group", "supergroup"):
                key = (user.id, _today())
                _msg_counter[key] = _msg_counter.get(key, 0) + 1
        except Exception:  # noqa: BLE001
            pass
        return await handler(event, data)


# ═══════════════════════════ 16. дуэли ══════════════════════════════════
@router.message(ck.cmd("battle"))
async def cmd_battle(message: Message):
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if target is None:
        return await message.answer(
            "⚔️ Ответь командой <code>/battle 500</code> на сообщение соперника.\n"
            "Победитель забирает ставку.")
    if target.id == message.from_user.id or target.is_bot:
        return await message.answer("Нужен живой соперник 🙂")
    parts = (message.text or "").split()
    try:
        bet = int(parts[1]) if len(parts) > 1 else 100
    except ValueError:
        bet = 100
    bet = max(1, bet)
    if await _coins(message.from_user.id) < bet:
        return await message.answer(f"💰 Нужно {_fmt(bet)} монет")
    if await _coins(target.id) < bet:
        return await message.answer(
            f"💰 У {mention(target.id, target.full_name)} не хватает монет на такую ставку")
    bid = await ck.insert("battles", chat_id=message.chat.id, challenger=message.from_user.id,
                          opponent=target.id, bet=bet, status="pending", created_at=ck.now())
    await message.answer(
        f"⚔️ <b>Дуэль</b>\n\n{mention(message.from_user.id, message.from_user.full_name)} "
        f"вызывает {mention(target.id, target.full_name)}\nСтавка: <b>{_fmt(bet)}</b> монет",
        reply_markup=Kb(inline_keyboard=[[
            Btn(text="✅ Принять", callback_data=f"gm19:b:ok:{bid}"),
            Btn(text="❌ Отказаться", callback_data=f"gm19:b:no:{bid}"),
        ]]),
    )


@router.callback_query(F.data.startswith("gm19:b:"))
async def cb_battle(cq: CallbackQuery):
    _, _, what, sid = cq.data.split(":")
    sid = int(sid)
    row = await ck.fetchone("SELECT * FROM battles WHERE id=?", (sid,))
    if not row or row["status"] != "pending":
        return await ck.safe_answer(cq, "Дуэль уже закрыта", True)
    if what == "no":
        if cq.from_user.id not in (int(row["opponent"]), int(row["challenger"])):
            return await ck.safe_answer(cq, "Это не твоя дуэль", True)
        await ck.execute("UPDATE battles SET status='declined', finished_at=? WHERE id=?",
                         (ck.now(), sid))
        return await ck.safe_edit(cq.message, "⚔️ Дуэль отменена.")
    if cq.from_user.id != int(row["opponent"]):
        return await ck.safe_answer(cq, "Принять может только соперник", True)
    bet = int(row["bet"])
    a, b = int(row["challenger"]), int(row["opponent"])
    if await _coins(a) < bet or await _coins(b) < bet:
        return await ck.safe_answer(cq, "У кого-то не хватает монет", True)
    if not await db.take_coins(a, bet) or not await db.take_coins(b, bet):
        return await ck.safe_answer(cq, "Не удалось списать ставки", True)
    winner = random.choice([a, b])
    await db.add_coins(winner, bet * 2)
    await ck.execute("UPDATE battles SET status='done', winner=?, finished_at=? WHERE id=?",
                     (winner, ck.now(), sid))
    await ck.safe_edit(
        cq.message,
        f"⚔️ <b>Дуэль завершена</b>\n\nПобедитель: {mention(winner, 'победитель')}\n"
        f"Забрал <b>{_fmt(bet * 2)}</b> монет.",
    )
    await ck.safe_answer(cq, "Дуэль завершена", True)


# ═══════════════════════════ 17. кейс с анимацией ════════════════════════
@router.message(ck.cmd("unbox"))
async def cmd_unbox(message: Message):
    if await _coins(message.from_user.id) < 300:
        return await message.answer("💰 Кейс стоит 300 монет — не хватает баланса.")
    if not await db.take_coins(message.from_user.id, 300):
        return await message.answer("💰 Не удалось списать 300 монет.")
    msg = await message.answer("📦 <b>Открываем кейс…</b>\n\n[ ▫️▫️▫️▫️▫️ ]")
    frames = ["🟥", "🟦", "🟨", "🟩", "🟪"]
    for i in range(5):
        await asyncio.sleep(0.45)
        try:
            await msg.edit_text(
                f"📦 <b>Открываем кейс…</b>\n\n[ {' '.join(frames[:i + 1])}"
                f"{' ▫️' * (4 - i)} ]")
        except Exception:  # noqa: BLE001
            pass
    prizes = [(0, 0.35), (200, 0.30), (500, 0.20), (1500, 0.10), (5000, 0.045), (20000, 0.005)]
    prize = random.choices([p for p, _ in prizes], weights=[w for _, w in prizes])[0]
    if prize:
        await db.add_coins(message.from_user.id, prize)
    await _quest_add(message.from_user.id, "unbox")
    tail = f"🎉 Выпало <b>{_fmt(prize)}</b> монет!" if prize else "😔 Пусто. В следующий раз повезёт."
    try:
        await msg.edit_text(
            f"📦 <b>Кейс открыт!</b>\n\n[ {' '.join(frames)} ]\n\n{tail}",
            reply_markup=Kb(inline_keyboard=[
                [Btn(text="📦 Ещё кейс (300)", callback_data="gm19:unbox")],
            ]),
        )
    except Exception:  # noqa: BLE001
        await message.answer(tail)


@router.callback_query(F.data == "gm19:unbox")
async def cb_unbox(cq: CallbackQuery):
    await ck.safe_answer(cq)
    await cmd_unbox(cq.message)


@router.message(ck.cmd("jackpot19"))
async def cmd_jackpot_info(message: Message):
    jp = await _jackpot()
    top = await ck.fetchall(
        "SELECT user_id, payout FROM wheel_spins WHERE payout > 0 ORDER BY payout DESC LIMIT 5")
    lines = [f"🏆 <b>Джекпот</b>: {_fmt(jp['pool'])} монет\n"]
    if jp.get("last_winner"):
        lines.append(f"Последний сорвал: <code>{jp['last_winner']}</code> — {_fmt(jp['last_win'])}")
    if top:
        lines.append("\n<b>Крупнейшие выигрыши</b>")
        for r in top:
            lines.append(f"• <code>{r['user_id']}</code> — {_fmt(r['payout'])}")
    await message.answer("\n".join(lines))


__all__ = ["router", "QuestMiddleware", "fmt_num"]
