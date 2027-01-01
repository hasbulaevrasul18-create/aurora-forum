"""Бонусы и заработок без ставок + соревнования:

🎁 Ежедневный сундук (/chest) — награда зависит от редкости и серии дней подряд, плюс бонусы за 3/7/14/30… день серии
🎣 Рыбалка (/fish) и ⛏ Шахта (/dig) — мини-игры без ставок, награда монетами раз в N минут
🏆 Топ казино за неделю (/weektop) — по чистому выигрышу, призы топ-3 выдаются автоматически в понедельник
🔔 Jackpot-лента (/jackpots, /jackfeed) — последние большие выигрыши; сами уведомления шлёт casino_stats
Все числа (шансы, награды, кулдауны) — в config.py.
"""
import asyncio
import datetime
import json
import logging
import random
import time

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, Message

import casino_stats
import config
import levels
from db import db
from handlers_games import edit, kb
from keyboards import back_kb
from utils import (esc, fmt_dt, fmt_num, fmt_wait, mention, msk_now, safe_edit, until_midnight_txt, week_key,
                   week_left_txt, week_range_txt)
from vip_system import income_bonus

log = logging.getLogger("aurora.extra")
router = Router()
MEDALS = ["🥇", "🥈", "🥉"] + [f"{i}." for i in range(4, 51)]


def pick_loot(loot):
    """loot: [(вес, значок, название, мин, макс)] → (значок, название, награда)."""
    _, icon, name, lo, hi = random.choices(loot, weights=[x[0] for x in loot], k=1)[0]
    return icon, name, random.randint(lo, hi)


# ═════════════════════════ 🎁 Ежедневный сундук ═════════════════════════
def _next_milestone(streak: int):
    nxt = [d for d in sorted(config.CHEST_MILESTONES) if d > streak]
    return (nxt[0], config.CHEST_MILESTONES[nxt[0]]) if nxt else None


def _streak_line(streak: int) -> str:
    line = f"🔥 Серия: <b>{streak}</b> дн. подряд"
    nm = _next_milestone(streak)
    if nm:
        line += f"\n🎯 До бонуса <b>+{fmt_num(nm[1])}</b> 🪙 — ещё {nm[0] - streak} дн. (день {nm[0]})"
    return line


async def open_chest(uid: int):
    """Возвращает (ok, текст-результат). Без анимации — её рисует вызывающий."""
    today = msk_now().date()
    streak = await db.chest_claim(uid, today.isoformat(), (today - datetime.timedelta(days=1)).isoformat())
    if streak is None:
        ch = await db.chest_get(uid)
        return False, (f"📦 <b>Сегодня сундук уже открыт.</b>\n\n{_streak_line(ch['streak'])}\n"
                       f"⏳ Новый сундук — через <b>{until_midnight_txt()}</b> (в 00:00 МСК).\n"
                       f"<i>Пропустишь день — серия начнётся заново.</i>")
    icon, name, base = pick_loot([(w, i, n, lo, hi) for w, i, n, lo, hi in config.CHEST_LOOT])
    mult = 1 + config.CHEST_STREAK_STEP * min(streak - 1, config.CHEST_STREAK_CAP)
    reward = int(base * mult)
    bonus = config.CHEST_MILESTONES.get(streak, 0)
    reward = await income_bonus(uid, reward)
    bonus = await income_bonus(uid, bonus)
    await db.add_coins(uid, reward + bonus)
    coins = (await db.get_profile(uid))["coins"]
    lines = [f"{icon} <b>{name}!</b>", f"💰 Награда: <b>+{fmt_num(reward)}</b> 🪙"]
    if mult > 1:
        lines[-1] += f" <i>(база {fmt_num(base)} +{round((mult - 1) * 100)}% за серию)</i>"
    if bonus:
        lines.append(f"🎉 <b>Бонус за {streak}-й день серии: +{fmt_num(bonus)}</b> 🪙")
    lines += ["", _streak_line(streak), f"💰 Баланс: <b>{fmt_num(coins)}</b> 🪙", f"⭐ Опыт: <b>+{config.XP_CHEST}</b> XP"]
    up = await levels.add_xp(uid, config.XP_CHEST, "chest", notify=False)
    if up:
        lines += ["", levels.lvlup_text(up)]
    return True, "\n".join(lines)


async def run_chest(user, send):
    ok, text = await open_chest(user.id)
    if not ok:
        return await send(text)
    msg = await send("📦 <b>Сундук</b>\n\nСундук дрожит…")
    await asyncio.sleep(0.9)
    await edit(msg, "📦 <b>Сундук</b>\n\n✨ Крышка приоткрывается…")
    await asyncio.sleep(0.9)
    await edit(msg, f"🎁 <b>Ежедневный сундук</b> • {mention(user.id, user.full_name)}\n\n{text}", final=True)


@router.message(Command("chest", "сундук"))
async def cmd_chest(m: Message):
    await run_chest(m.from_user, m.reply)


# ═════════════════════════ 🎣 Рыбалка и ⛏ Шахта ═════════════════════════
MG = {
    "fish": dict(title="🎣 Рыбалка", cd=lambda: config.FISH_COOLDOWN, loot=lambda: config.FISH_LOOT, noun="улов", rest="Удочка сохнет",
                 frames=["🎣 Забрасываю удочку…", "🌊 Поплавок качнулся…", "🐟 Клюёт! Тяну…"]),
    "mine": dict(title="⛏ Шахта", cd=lambda: config.MINE_COOLDOWN, loot=lambda: config.MINE_LOOT, noun="добыча", rest="Кирка затупилась",
                 frames=["⛏ Спускаюсь в шахту…", "🔦 Стучу киркой по породе…", "✨ Что-то блеснуло!"]),
}
_mg_busy: set[tuple[int, str]] = set()


async def run_minigame(kind: str, user, send):
    cfg, uid = MG[kind], user.id
    if (uid, kind) in _mg_busy:
        return await send("⏳ Ещё идёт предыдущая попытка")
    _mg_busy.add((uid, kind))
    try:
        left = await db.get_fcd(uid, f"mg_{kind}")
        if left > 0:
            st = await db.mg_get(uid, kind)
            return await send(f"⏳ <b>{cfg['rest']}</b> — приходи через <b>{fmt_wait(left)}</b>.\n"
                              f"<i>Всего: {st['n']} раз, заработано {fmt_num(st['earned'])} 🪙</i>")
        await db.set_fcd(uid, f"mg_{kind}", cfg["cd"]())        # кулдаун ставим сразу — повторный клик не пройдёт
        icon, name, reward = pick_loot(cfg["loot"]())
        head = f"{cfg['title']} • {mention(uid, user.full_name)}\n\n"
        msg = await send(head + cfg["frames"][0])
        for fr in cfg["frames"][1:]:
            await asyncio.sleep(1.1)
            await edit(msg, head + fr)
        await asyncio.sleep(1.1)
        reward = await income_bonus(uid, reward)
        if reward:
            await db.add_coins(uid, reward)
        await db.mg_add(uid, kind, reward)
        st = await db.mg_get(uid, kind)
        coins = (await db.get_profile(uid))["coins"]
        res = f"{icon} <b>{name}</b>\n" + (f"💰 <b>+{fmt_num(reward)}</b> 🪙" if reward else "💨 Ничего не нашлось")
        xp_amt = config.XP_FISH if kind == "fish" else config.XP_MINE
        up = await levels.add_xp(uid, xp_amt, kind, notify=False)
        await edit(msg, f"{head}{res}\n\n💼 Баланс: <b>{fmt_num(coins)}</b> 🪙 • ⭐ +{xp_amt} XP\n"
                        f"📊 Всего: {st['n']} раз • {fmt_num(st['earned'])} 🪙\n"
                        f"⏱ Следующая попытка — через {fmt_wait(cfg['cd']())}"
                        + (f"\n\n{levels.lvlup_text(up)}" if up else ""), final=True)
    finally:
        _mg_busy.discard((uid, kind))


@router.message(Command("fish", "рыбалка", "рыбачить"))
async def cmd_fish(m: Message):
    await run_minigame("fish", m.from_user, m.reply)


@router.message(Command("dig", "mining", "шахта", "копать"))
async def cmd_dig(m: Message):
    await run_minigame("mine", m.from_user, m.reply)


# ═════════════════════════ 🏆 Топ казино за неделю ═════════════════════════
def _prizes_line() -> str:
    return "  ".join(f"{MEDALS[i]} {fmt_num(p)}" for i, p in enumerate(config.WEEKTOP_PRIZES)) + " 🪙"


def _net(n: int) -> str:
    return f"+{fmt_num(n)}" if n > 0 else (f"−{fmt_num(-n)}" if n < 0 else "0")


async def weektop_text(uid: int) -> str:
    wk = week_key()
    rows = await db.week_board(wk, config.WEEKTOP_MIN_WAGERED, config.WEEKTOP_MIN_GAMES, 10)
    out = [f"🏆 <b>Топ казино за неделю</b> ({week_range_txt(wk)})",
           f"🎁 Призы: {_prizes_line()}",
           f"⏳ До конца недели: <b>{week_left_txt()}</b>", ""]
    if rows:
        for i, r in enumerate(rows):
            out.append(f"{MEDALS[i]} {esc(r['full_name'] or r['user_id'])} — <b>{_net(r['net'])}</b> 🪙 "
                       f"<i>(оборот {fmt_num(r['wagered'])})</i>")
    else:
        out.append("Пока никто не в рейтинге — играй в казино и попади в топ! 🎰")
    place, mine = await db.week_rank(wk, uid, config.WEEKTOP_MIN_WAGERED, config.WEEKTOP_MIN_GAMES)
    out.append("")
    if place:
        out.append(f"📍 Твоё место: <b>#{place}</b> • {_net(mine['net'])} 🪙")
    elif mine:
        out.append(f"📍 Ты пока не в рейтинге: нужно поставить ≥ {fmt_num(config.WEEKTOP_MIN_WAGERED)} 🪙 "
                   f"и сыграть ≥ {config.WEEKTOP_MIN_GAMES} раз (сейчас {fmt_num(mine['wagered'])} 🪙 / {mine['games']})")
    else:
        out.append(f"<i>В рейтинг попадают игроки с оборотом ≥ {fmt_num(config.WEEKTOP_MIN_WAGERED)} 🪙 "
                   f"и ≥ {config.WEEKTOP_MIN_GAMES} раундами. Приз получают только те, кто в плюсе.</i>")
    last = await db.kv_get("weektop_last", "")
    if last:
        try:
            d = json.loads(last)
            w = d["winners"][0]
            out.append(f"\n🗓 Прошлая неделя ({week_range_txt(d['week'])}): 🥇 {esc(w['name'])} — {_net(w['net'])} 🪙")
        except Exception:
            pass
    return "\n".join(out)


@router.message(Command("weektop", "топказино", "топнедели", "недельныйтоп"))
async def cmd_weektop(m: Message):
    await m.reply(await weektop_text(m.from_user.id))


async def pay_week(bot: Bot, week: str):
    """Выдаёт призы за неделю `week` и объявляет итоги."""
    prizes = config.WEEKTOP_PRIZES
    rows = await db.week_board(week, config.WEEKTOP_MIN_WAGERED, config.WEEKTOP_MIN_GAMES, len(prizes))
    winners = [(r, prizes[i]) for i, r in enumerate(rows) if r["net"] > 0]
    if not winners:
        return
    lines = [f"🏆 <b>Итоги недели в казино</b> ({week_range_txt(week)})", ""]
    saved = []
    for i, (r, prize) in enumerate(winners):
        name = r["full_name"] or str(r["user_id"])
        await db.add_coins(r["user_id"], prize)
        await db.log(0, "weektop_prize", f"week={week} place={i + 1} user={r['user_id']} prize={prize}")
        lines.append(f"{MEDALS[i]} {mention(r['user_id'], name)} — <b>{_net(r['net'])}</b> 🪙 → приз <b>{fmt_num(prize)}</b> 🪙")
        saved.append({"name": name, "net": r["net"], "prize": prize})
        try:
            await bot.send_message(r["user_id"], f"🏆 Ты занял <b>{i + 1}-е место</b> в топе казино за неделю "
                                                 f"({week_range_txt(week)})!\n🎁 Приз: <b>+{fmt_num(prize)}</b> 🪙")
        except Exception:
            pass
    lines += ["", "Новая неделя началась — удачи! 🍀 /weektop"]
    await db.kv_set("weektop_last", json.dumps({"week": week, "winners": saved}, ensure_ascii=False))
    await casino_stats.broadcast("\n".join(lines))


async def weektop_loop(bot: Bot):
    """Раз в 10 минут проверяет: не закрылась ли неделя. Ключ «выплачено» ставится ДО выдачи — призы не задвоятся даже при сбое."""
    await asyncio.sleep(30)
    while True:
        try:
            prev = week_key(-1)
            if await db.kv_get("weektop_paid", "") != prev:
                await db.kv_set("weektop_paid", prev)
                await pay_week(bot, prev)
        except Exception:
            log.exception("weektop_loop")
        await asyncio.sleep(600)


# ═════════════════════════ 🔔 Jackpot-лента ═════════════════════════
async def jackpots_text() -> str:
    rows = await db.jackpot_last(10)
    if not rows:
        return (f"🔔 <b>Jackpot-лента</b>\n\nБольших выигрышей пока не было.\n"
                f"<i>В ленту попадает прибыль от {fmt_num(config.JACKPOT_MIN_WIN)} 🪙 или множитель x{config.JACKPOT_MIN_MULT}+.</i>")
    out = ["🔔 <b>Последние большие выигрыши</b>", ""]
    for r in rows:
        out.append(f"💥 {mention(r['user_id'], r['name'])} — <b>+{fmt_num(r['payout'] - r['bet'])}</b> 🪙 • "
                   f"{casino_stats.GAME_NAMES.get(r['game'], r['game'])} (x{r['payout'] / r['bet']:.1f}) • {fmt_dt(r['ts'])}")
    return "\n".join(out)


@router.message(Command("jackpots", "jackpot", "джекпоты", "джекпот"))
async def cmd_jackpots(m: Message):
    await m.reply(await jackpots_text())


async def is_chat_admin(bot: Bot, chat_id: int, uid: int) -> bool:
    if uid == config.OWNER_ID:
        return True
    try:
        return (await bot.get_chat_member(chat_id, uid)).status in ("creator", "administrator")
    except Exception:
        return False


@router.message(Command("jackfeed", "лента"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_jackfeed(m: Message, command: CommandObject, bot: Bot):
    if config.JACKPOT_CHAT_ID:
        return await m.reply("ℹ️ Лента идёт в отдельный чат, заданный владельцем бота — в этом чате её не включить.")
    arg = (command.args or "").strip().lower()
    key = f"feed_off:{m.chat.id}"
    if arg in ("on", "off", "вкл", "выкл"):
        if not await is_chat_admin(bot, m.chat.id, m.from_user.id):
            return await m.reply("❌ Включать и выключать ленту могут только админы чата")
        await db.kv_set(key, "0" if arg in ("on", "вкл") else "1")
    on = await db.kv_get(key, "") != "1"
    await m.reply(f"🔔 Jackpot-лента в этом чате: <b>{'включена ✅' if on else 'выключена ❌'}</b>\n"
                  f"Сюда приходят большие выигрыши игроков и итоги недельного топа. Изменить: <code>/jackfeed on</code> / "
                  f"<code>/jackfeed off</code> (админы чата).")


# ═════════════════════════ меню «Бонусы и заработок» ═════════════════════════
def extra_menu_kb():
    return kb([
        [Btn(text="🎁 Сундук", callback_data="x:chest"), Btn(text="🏆 Топ недели", callback_data="x:week")],
        [Btn(text="🎣 Рыбалка", callback_data="x:fish"), Btn(text="⛏ Шахта", callback_data="x:dig")],
        [Btn(text="🔔 Джекпоты", callback_data="x:jack"), Btn(text="🃏 Хай-Лоу", callback_data="g:hilo")],
        [Btn(text="📦 Кейсы", callback_data="cs:m:0"), Btn(text="⭐ Уровень", callback_data="cs:lvl")],
        [Btn(text="🏙 Бизнесы / дома / машины", callback_data="biz:claim")],
        [Btn(text="◀️ Назад", callback_data="menu:back")],
    ])


EXTRA_TEXT = (
    "🎁 <b>Бонусы и заработок</b>\n\n"
    "🎁 <b>Сундук</b> — раз в день, чем длиннее серия, тем больше награда\n"
    "🎣 <b>Рыбалка</b> и ⛏ <b>Шахта</b> — монеты без ставок\n"
    "🏆 <b>Топ недели</b> — лучшие игроки казино получают призы\n"
    "🔔 <b>Джекпоты</b> — большие выигрыши игроков\n"
    "📦 <b>Кейсы</b> — 20 кейсов: монеты, опыт, билеты, предметы и редко рубли на баланс\n"
    "⭐ <b>Уровень</b> — опыт за активность, награды за уровни и скидка на кейсы\n"
    "🏙 <b>Империя</b> — бизнесы приносят монеты каждый час; дома и машины сохраняются.\n"
    "⚔️ <b>Турниры</b> со взносом — в чате: <code>/tourney 500</code>"
)


@router.callback_query(F.data == "menu:extra")
async def cb_extra_menu(cq: CallbackQuery):
    await safe_edit(cq.message, EXTRA_TEXT, extra_menu_kb())
    await cq.answer()


@router.callback_query(F.data.startswith("x:"))
async def cb_extra(cq: CallbackQuery):
    if not cq.message:
        return await cq.answer()
    act, user = cq.data.split(":")[1], cq.from_user
    await cq.answer()
    if act == "chest":
        await run_chest(user, cq.message.answer)
    elif act == "fish":
        await run_minigame("fish", user, cq.message.answer)
    elif act == "dig":
        await run_minigame("mine", user, cq.message.answer)
    elif act == "week":
        await safe_edit(cq.message, await weektop_text(user.id), back_kb("menu:extra"))
    elif act == "jack":
        await safe_edit(cq.message, await jackpots_text(), back_kb("menu:extra"))
