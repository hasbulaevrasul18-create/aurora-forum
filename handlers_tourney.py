"""⚔️ Турниры в чате: взнос, общий банк, призы победителям.

/tourney 500        — открыть регистрацию на турнир со взносом 500 🪙 (по умолчанию TOURNEY_REG_MINUTES минут)
/tourney 500 5      — то же, регистрация 5 минут
/tourney отмена     — отменить открытый турнир (организатор / админ чата) — взносы вернутся

Участники жмут «✅ Участвовать» (взнос уходит в банк). Когда время вышло, каждый бросает 3 кубика; побеждает бо́льшая сумма
(при равенстве — старший кубик, потом жребий). Банк за вычетом комиссии TOURNEY_RAKE делят призёры:
до 3 игроков — всё победителю, 4–7 — 70/30, 8 и больше — 50/30/20. Не набралось TOURNEY_MIN_PLAYERS — взносы возвращаются.
Турниры хранятся в базе: после перезапуска бот сам закроет регистрацию в срок, а зависший розыгрыш вернёт взносы.
"""
import asyncio
import logging
import random
import time

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, Message

import casino_stats
import config
from db import db
from handlers_extra import is_chat_admin
from handlers_games import edit, kb
from utils import esc, fmt_num, fmt_wait, mention

log = logging.getLogger("aurora.tourney")
router = Router()
GROUP_F = F.chat.type.in_({"group", "supergroup"})
MEDALS = ["🥇", "🥈", "🥉"]
DICE_FACES = "⚀⚁⚂⚃⚄⚅"
_last_edit: dict[int, float] = {}     # tid → когда в последний раз правили сообщение регистрации


# ───────────────────────── призовой фонд ─────────────────────────
def split_pool(pool: int, n: int) -> list[int]:
    """Призы по местам. Остаток от округления уходит победителю."""
    shares = [1.0] if n < 4 else [0.7, 0.3] if n < 8 else [0.5, 0.3, 0.2]
    prizes = [int(pool * s) for s in shares]
    prizes[0] += pool - sum(prizes)
    return prizes


def money(fee: int, n: int) -> tuple[int, int, int]:
    """(банк, комиссия, призовой фонд)"""
    bank = fee * n
    rake = int(bank * config.TOURNEY_RAKE)
    return bank, rake, bank - rake


def rules_line() -> str:
    return "🎲 Каждый бросает 3 кубика — у кого сумма больше, тот выше. Призы: до 3 игроков — всё победителю, 4–7 — 70/30, 8+ — 50/30/20."


# ───────────────────────── сообщение регистрации ─────────────────────────
def reg_text(t: dict, players: list[dict]) -> str:
    n = len(players)
    bank, rake, pool = money(t["fee"], n)
    left = t["ends_at"] - int(time.time())
    names = ", ".join(esc(p["name"]) for p in players[:20]) + (f" и ещё {n - 20}" if n > 20 else "")
    return (f"⚔️ <b>Турнир #{t['id']}</b> • взнос <b>{fmt_num(t['fee'])}</b> 🪙\n\n"
            f"🏦 Банк: <b>{fmt_num(bank)}</b> 🪙 • призовой фонд <b>{fmt_num(pool)}</b> 🪙 <i>(комиссия {round(config.TOURNEY_RAKE * 100)}%)</i>\n"
            f"👥 Участники ({n}/{config.TOURNEY_MAX_PLAYERS}): {names or '— пока никого —'}\n"
            f"⏳ Регистрация закроется через <b>{fmt_wait(left)}</b> (нужно минимум {config.TOURNEY_MIN_PLAYERS} игрока)\n\n"
            f"{rules_line()}")


def reg_kb(t: dict):
    return kb([[Btn(text=f"✅ Участвовать ({fmt_num(t['fee'])} 🪙)", callback_data=f"tour:j:{t['id']}"),
                Btn(text="🚪 Выйти", callback_data=f"tour:l:{t['id']}")],
               [Btn(text="❌ Отменить (организатор / админ)", callback_data=f"tour:x:{t['id']}")]])


async def refresh(bot: Bot, tid: int, force: bool = False):
    """Обновляет сообщение регистрации; не чаще раза в ~2 секунды (лимиты Telegram)."""
    if not force and time.time() - _last_edit.get(tid, 0) < 2:
        return
    t = await db.tourney_get(tid)
    if not t or t["status"] != "open" or not t["msg_id"]:
        return
    _last_edit[tid] = time.time()
    try:
        await bot.edit_message_text(reg_text(t, await db.tourney_players(tid)), chat_id=t["chat_id"], message_id=t["msg_id"],
                                    reply_markup=reg_kb(t))
    except Exception:
        pass                                    # «не изменилось» / сообщение удалили — не критично


async def _edit_reg(bot: Bot, t: dict, text: str):
    if not t["msg_id"]:
        return
    try:
        await bot.edit_message_text(text, chat_id=t["chat_id"], message_id=t["msg_id"], reply_markup=None)
    except Exception:
        pass


# ───────────────────────── команда ─────────────────────────
HELP = ("⚔️ <b>Турниры в чате</b>\n\n"
        "<code>/tourney 500</code> — открыть регистрацию со взносом 500 🪙 (по умолчанию "
        f"{config.TOURNEY_REG_MINUTES} мин; свой срок: <code>/tourney 500 5</code>, до {config.TOURNEY_MAX_MINUTES} мин)\n"
        "<code>/tourney отмена</code> — отменить турнир, взносы вернутся\n\n"
        f"Взнос: {fmt_num(config.TOURNEY_FEE_MIN)}–{fmt_num(config.TOURNEY_FEE_MAX)} 🪙. "
        f"{'Создавать могут админы чата.' if config.TOURNEY_ADMINS_ONLY else 'Создавать может любой участник.'}\n\n{rules_line()}")


async def _refund_all(tid: int, fee: int) -> int:
    players = await db.tourney_players(tid)
    for p in players:
        await db.add_coins(p["user_id"], fee)
    return len(players)


async def cancel_tourney(bot: Bot, t: dict, why: str) -> bool:
    if not await db.tourney_set_status(t["id"], "open", "cancelled"):
        return False
    n = await _refund_all(t["id"], t["fee"])
    await _edit_reg(bot, t, f"❌ <b>Турнир #{t['id']} отменён</b> — {why}\nВзносы возвращены ({n} чел.).")
    _last_edit.pop(t["id"], None)
    return True


@router.message(Command("tourney", "турнир", "tournament"), GROUP_F)
async def cmd_tourney(m: Message, command: CommandObject, bot: Bot):
    args = (command.args or "").split()
    uid = m.from_user.id
    cur = await db.tourney_open_in_chat(m.chat.id)
    if not args:
        if cur:
            return await m.answer(f"⚔️ Сейчас идёт регистрация на турнир #{cur['id']} (взнос {fmt_num(cur['fee'])} 🪙) — жми «Участвовать» "
                                  f"под сообщением турнира.", reply_to_message_id=cur["msg_id"] or None)
        return await m.reply(HELP)
    if args[0].lower() in ("cancel", "отмена", "отменить"):
        if not cur:
            return await m.reply("Нет открытого турнира")
        if uid != cur["creator"] and not await is_chat_admin(bot, m.chat.id, uid):
            return await m.reply("❌ Отменить может организатор или админ чата")
        ok = await cancel_tourney(bot, cur, "отменил организатор")
        return await m.reply("✅ Турнир отменён, взносы возвращены" if ok else "Турнир уже закрыт")
    if not args[0].isdigit():
        return await m.reply(HELP)
    fee = int(args[0])
    minutes = int(args[1]) if len(args) > 1 and args[1].isdigit() else config.TOURNEY_REG_MINUTES
    if config.TOURNEY_ADMINS_ONLY and not await is_chat_admin(bot, m.chat.id, uid):
        return await m.reply("❌ Турниры создают только админы чата")
    if not config.TOURNEY_FEE_MIN <= fee <= config.TOURNEY_FEE_MAX:
        return await m.reply(f"❌ Взнос должен быть от {fmt_num(config.TOURNEY_FEE_MIN)} до {fmt_num(config.TOURNEY_FEE_MAX)} 🪙")
    if not 1 <= minutes <= config.TOURNEY_MAX_MINUTES:
        return await m.reply(f"❌ Регистрация — от 1 до {config.TOURNEY_MAX_MINUTES} минут")
    if cur:
        return await m.reply(f"⚔️ В этом чате уже идёт регистрация на турнир #{cur['id']}")
    tid = await db.tourney_create(m.chat.id, uid, fee, int(time.time()) + minutes * 60)
    t = await db.tourney_get(tid)
    msg = await m.answer(reg_text(t, []), reply_markup=reg_kb(t))
    await db.tourney_set_msg(tid, msg.message_id)
    _last_edit[tid] = time.time()


# ───────────────────────── кнопки ─────────────────────────
@router.callback_query(F.data.startswith("tour:"))
async def cb_tourney(cq: CallbackQuery, bot: Bot):
    _, act, tid = cq.data.split(":")
    tid, uid = int(tid), cq.from_user.id
    t = await db.tourney_get(tid)
    if not t or t["status"] != "open" or t["ends_at"] <= time.time() and act == "j":
        return await cq.answer("Регистрация уже закрыта", show_alert=True)
    if act == "x":
        if uid != t["creator"] and not await is_chat_admin(bot, t["chat_id"], uid):
            return await cq.answer("Отменить может организатор или админ чата", show_alert=True)
        ok = await cancel_tourney(bot, t, "отменён организатором / админом")
        return await cq.answer("Турнир отменён, взносы возвращены" if ok else "Турнир уже закрыт", show_alert=True)
    players = await db.tourney_players(tid)
    if act == "l":
        if uid not in {p["user_id"] for p in players}:
            return await cq.answer("Ты не участвуешь", show_alert=True)
        if await db.tourney_leave(tid, uid):
            await db.add_coins(uid, t["fee"])
            await cq.answer(f"Ты вышел, взнос {fmt_num(t['fee'])} 🪙 возвращён")
            await refresh(bot, tid)
        else:
            await cq.answer("Регистрация уже закрыта", show_alert=True)
        return
    if act != "j":
        return await cq.answer()
    if uid in {p["user_id"] for p in players}:
        return await cq.answer("Ты уже участвуешь 😉", show_alert=True)
    if len(players) >= config.TOURNEY_MAX_PLAYERS:
        return await cq.answer("Мест нет", show_alert=True)
    if not await db.take_coins(uid, t["fee"]):
        coins = (await db.get_profile(uid))["coins"]
        return await cq.answer(f"❌ Не хватает монет: взнос {fmt_num(t['fee'])} 🪙, у тебя {fmt_num(coins)} 🪙", show_alert=True)
    if not await db.tourney_join(tid, uid, cq.from_user.full_name, config.TOURNEY_MAX_PLAYERS):
        await db.add_coins(uid, t["fee"])      # не успел (регистрация закрылась / дубль клика) — взнос назад
        return await cq.answer("Не получилось записаться — взнос возвращён", show_alert=True)
    await cq.answer(f"✅ Ты в турнире! Взнос {fmt_num(t['fee'])} 🪙 внесён в банк")
    await refresh(bot, tid)


# ───────────────────────── розыгрыш ─────────────────────────
def roll_all(players: list[dict]) -> list[dict]:
    """Бросает 3 кубика каждому и сортирует: сумма ↓, затем старшие кубики ↓, затем жребий."""
    res = []
    for p in players:
        dice = sorted((random.randint(1, 6) for _ in range(3)), reverse=True)
        res.append({**p, "dice": dice, "sum": sum(dice), "tb": random.random()})
    res.sort(key=lambda r: (r["sum"], r["dice"], r["tb"]), reverse=True)
    return res


async def finish(bot: Bot, t: dict):
    tid = t["id"]
    if not await db.tourney_set_status(tid, "open", "running"):
        return                                   # уже закрыт (отмена / другой вызов)
    _last_edit.pop(tid, None)
    players = await db.tourney_players(tid)
    n = len(players)
    if n < config.TOURNEY_MIN_PLAYERS:
        for p in players:
            await db.add_coins(p["user_id"], t["fee"])
        await db.tourney_set_status(tid, "running", "cancelled")
        return await _edit_reg(bot, t, f"❌ <b>Турнир #{tid} не состоялся</b> — нужно минимум {config.TOURNEY_MIN_PLAYERS} игрока, "
                                       f"записалось {n}. Взносы возвращены.")
    try:
        await _edit_reg(bot, t, f"🎲 <b>Турнир #{tid}</b> • регистрация закрыта, участников: <b>{n}</b>\nБросаем кубики…")
        await asyncio.sleep(2.5)
        ranked = roll_all(players)
        bank, rake, pool = money(t["fee"], n)
        prizes = split_pool(pool, n)
        if not await db.tourney_set_status(tid, "running", "done"):
            return
    except Exception:
        log.exception("tourney %s: сбой до выплат — возвращаю взносы", tid)
        for p in players:
            await db.add_coins(p["user_id"], t["fee"])
        await db.tourney_set_status(tid, "running", "cancelled")
        return await _edit_reg(bot, t, f"⚠️ Турнир #{tid} отменён из-за ошибки. Взносы возвращены.")

    lines = [f"🏁 <b>Турнир #{tid} завершён!</b>",
             f"🏦 Банк: <b>{fmt_num(bank)}</b> 🪙 • комиссия {fmt_num(rake)} • призовой фонд <b>{fmt_num(pool)}</b> 🪙", ""]
    for i, r in enumerate(ranked):
        prize = prizes[i] if i < len(prizes) else 0
        if prize:
            await db.add_coins(r["user_id"], prize)
        await db.record_result(r["user_id"], prize > t["fee"])
        if prize:
            await casino_stats.record(r["user_id"], t["fee"], prize, "tourney", weekly=False)
        if i < 15:
            dice = " ".join(DICE_FACES[d - 1] for d in r["dice"])
            place = MEDALS[i] if i < 3 else f"{i + 1}."
            lines.append(f"{place} {mention(r['user_id'], r['name'])} — {dice} = <b>{r['sum']}</b>"
                         + (f" → <b>+{fmt_num(prize)}</b> 🪙" if prize else ""))
    if n > 15:
        lines.append(f"…и ещё {n - 15} уч.")
    lines += ["", "<i>При равной сумме выше тот, у кого старше кубик, затем — жребий.</i>"]
    await _edit_reg(bot, t, f"🏁 <b>Турнир #{tid}</b> • участников: {n} • победитель — {esc(ranked[0]['name'])} 🏆")
    try:
        await bot.send_message(t["chat_id"], "\n".join(lines))
    except Exception:
        log.exception("tourney %s: не удалось отправить итоги", tid)


async def tourney_loop(bot: Bot):
    """Фоновая задача: закрывает регистрацию в срок и обновляет обратный отсчёт. Переживает перезапуск бота."""
    try:                                          # зависшие «running» — бот упал посреди розыгрыша: возвращаем взносы
        for t in await db.tourney_by_status("running"):
            if await db.tourney_set_status(t["id"], "running", "cancelled"):
                n = await _refund_all(t["id"], t["fee"])
                log.warning("Турнир #%s завис при перезапуске — возвращено взносов: %s", t["id"], n)
                await _edit_reg(bot, t, f"⚠️ Турнир #{t['id']} прерван перезапуском бота. Взносы возвращены.")
    except Exception:
        log.exception("tourney recover")
    while True:
        try:
            now = int(time.time())
            for t in await db.tourney_due(now):
                await finish(bot, t)
            for t in await db.tourney_by_status("open"):
                if now - _last_edit.get(t["id"], 0) >= 20:
                    await refresh(bot, t["id"], force=True)
        except Exception:
            log.exception("tourney_loop")
        await asyncio.sleep(3)
