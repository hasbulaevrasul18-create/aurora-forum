"""Статистика казино: недельный топ и 🔔 jackpot-лента.

Любая игра на ставку после выплаты вызывает `record(uid, bet, payout, game)`:
  • результат копится в недельной таблице (топ казино);
  • если выигрыш большой — он попадает в jackpot-ленту: запись в базу + уведомление в чаты.
Функция не бросает исключений — игра не должна ломаться из-за статистики.
"""
import asyncio
import logging

from aiogram import Bot

import config
import levels
from db import db
from payments import spawn
from utils import fmt_num, mention, week_key

log = logging.getLogger("aurora.casino")

bot: Bot | None = None

GAME_NAMES = {
    "mines": "💣 Сапёр", "crash": "🚀 Ракета", "wheel": "🎡 Колесо удачи", "scratch": "🎟 Скретч-карта",
    "darts": "🎯 Дартс", "basket": "🏀 Баскетбол", "football": "⚽ Футбол", "bowling": "🎳 Боулинг",
    "dice2": "🎲 Два кубика", "slots": "🎰 Слоты", "blackjack": "🃏 Блэкджек", "tower": "🗼 Башня",
    "roulette": "🎰 Рулетка", "coin": "🪙 Монетка", "hilo": "🃏 Хай-Лоу", "tourney": "⚔️ Турнир", "case": "📦 Кейсы",
}


def install(b: Bot):
    global bot
    bot = b


def is_jackpot(bet: int, payout: int) -> bool:
    net = payout - bet
    if net <= 0 or bet <= 0:
        return False
    if net >= config.JACKPOT_MIN_WIN:
        return True
    return payout / bet >= config.JACKPOT_MIN_MULT and net >= config.JACKPOT_MIN_WIN_SMALL


async def feed_chats() -> list[int]:
    """Куда слать ленту: один заданный чат или все группы, где она не отключена (/jackfeed off)."""
    if config.JACKPOT_CHAT_ID:
        return [config.JACKPOT_CHAT_ID]
    out = []
    for cid in await db.group_chat_ids():
        if await db.kv_get(f"feed_off:{cid}", "") != "1":
            out.append(cid)
    return out


def jackpot_text(uid: int, name: str, game: str, bet: int, payout: int) -> str:
    net = payout - bet
    return (f"🔔 <b>ДЖЕКПОТ!</b>\n{mention(uid, name)} сорвал <b>+{fmt_num(net)}</b> 🪙\n"
            f"{GAME_NAMES.get(game, game)} • ставка {fmt_num(bet)} 🪙 → выплата <b>{fmt_num(payout)}</b> 🪙 (x{payout / bet:.1f})")


async def broadcast(text: str):
    """Рассылка в чаты ленты с небольшой паузой (лимиты Telegram); недоступные чаты тихо пропускаем."""
    if bot is None:
        return
    for cid in await feed_chats():
        try:
            await bot.send_message(cid, text, disable_notification=True)
        except Exception as e:
            log.debug("лента: чат %s недоступен (%s)", cid, e)
        await asyncio.sleep(0.07)


async def _announce(uid: int, game: str, bet: int, payout: int):
    try:
        u = await db.get_user(uid)
        name = (u or {}).get("game_nick") or (u or {}).get("full_name") or str(uid)
        await db.jackpot_add(uid, name, game, bet, payout)
        await broadcast(jackpot_text(uid, name, game, bet, payout))
    except Exception:
        log.exception("jackpot announce failed")


async def record(uid: int, bet: int, payout: int, game: str, weekly: bool = True):
    """Учесть сыгранный раунд. weekly=False — только jackpot-лента (например, турнир не идёт в топ казино)."""
    try:
        if weekly and bet > 0:
            await db.week_add(week_key(), uid, bet, payout)
        if is_jackpot(bet, payout):
            spawn(_announce(uid, game, bet, payout))
    except Exception:
        log.exception("casino_stats.record failed")
    if game != "case":      # кейсы сами начисляют опыт; остальные игры дают XP за раунд
        try:
            await levels.on_game_xp(uid, bet, payout)
        except Exception:
            log.exception("levels.on_game_xp failed")
