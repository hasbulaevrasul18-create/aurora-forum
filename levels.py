"""⭐ Уровни и опыт (XP).

XP даёт всё, что делает игрок: сообщения в чате, /daily, /chest, рыбалка, шахта, игры на ставку, кейсы.
Новый уровень = награда монетами + новые кейсы + скидка на кейсы (1% за каждые 5 уровней, максимум 20%).
Формула, награды и источники XP — в config.py (раздел «Уровни и XP»).
"""
import asyncio
import logging
import math
import time

import config
import cases_data
from db import db
from utils import esc, fmt_num, mention, msk_now

log = logging.getLogger("aurora.levels")

bot = None   # ставится в main.py: нужен, чтобы написать игроку «новый уровень!» в личку
_lock = asyncio.Lock()   # XP начисляется строго по очереди — награда за уровень не задвоится
_msg_last: dict[int, float] = {}
_msg_day: dict[int, tuple[str, int]] = {}
_game_day: dict[int, tuple[str, int]] = {}

# (с какого уровня, звание, значок)
TITLES = [(1, "Новичок", "🌱"), (5, "Игрок", "🎮"), (10, "Азартный", "🎲"), (15, "Знаток", "📘"), (20, "Профи", "💼"),
          (30, "Мастер", "🥋"), (40, "Эксперт", "🧠"), (50, "Легенда", "🏆"), (65, "Миф", "🔮"), (80, "Титан", "⚡"),
          (100, "Бог Авроры", "👑")]


def install(b):
    global bot
    bot = b


# ───────────────────────── математика уровней ─────────────────────────
def xp_for_level(level: int) -> int:
    """Сколько всего XP нужно, чтобы достичь уровня `level`."""
    return config.LEVEL_XP_STEP * level * (level - 1)


def level_of(xp: int) -> int:
    step = config.LEVEL_XP_STEP
    lvl = int((1 + math.sqrt(1 + 4 * max(0, xp) / step)) / 2)
    while xp_for_level(lvl + 1) <= xp:      # страховка от ошибок округления
        lvl += 1
    while lvl > 1 and xp_for_level(lvl) > xp:
        lvl -= 1
    return max(1, min(config.LEVEL_MAX, lvl))


def title_of(level: int) -> tuple[str, str]:
    """(значок, звание)."""
    icon, name = TITLES[0][2], TITLES[0][1]
    for need, nm, ic in TITLES:
        if level >= need:
            icon, name = ic, nm
    return icon, name


def discount_pct(level: int) -> int:
    return min(config.LEVEL_CASE_DISCOUNT_MAX, level // config.LEVEL_CASE_DISCOUNT_STEP)


def reward_for(level: int) -> int:
    base = config.LEVEL_REWARD_BASE + config.LEVEL_REWARD_PER_LEVEL * level
    return base * (config.LEVEL_REWARD_MILESTONE_MULT if level % 10 == 0 else 1)


def bar(frac: float, n: int = 10) -> str:
    full = max(0, min(n, int(round(frac * n))))
    return "▰" * full + "▱" * (n - full)


# ───────────────────────── начисление XP ─────────────────────────
async def add_xp(uid: int, amount: int, source: str = "", notify: bool = True) -> dict | None:
    """Начисляет XP. Если уровень вырос — выдаёт награду и возвращает {'old', 'new', 'coins', 'unlocked'}, иначе None.
    notify=True — игроку уходит сообщение в личку (если он запускал бота); False — текст покажет вызывающий через lvlup_text()."""
    amount = int(amount)
    if amount <= 0:
        return None
    try:
        async with _lock:
            amount = amount * (100 + config.VIP_XP_BONUS_PCT) // 100 if await _is_vip(uid) else amount
            before, after = await db.level_add_xp(uid, amount)
            season_key = time.strftime("%Y-%m", time.gmtime())
            await db.conn.execute(
                "INSERT INTO season_pass(season_key,user_id,xp) VALUES(?,?,?) "
                "ON CONFLICT(season_key,user_id) DO UPDATE SET xp=xp+excluded.xp",
                (season_key, int(uid), int(amount)),
            )
            await db.conn.commit()
            old, new = level_of(before), level_of(after)
            if new <= old:
                return None
            coins = sum(reward_for(lv) for lv in range(old + 1, new + 1))
            await db.add_coins(uid, coins)
            await db.level_set_level(uid, new)
        await db.log(0, "level_up", f"user={uid} {old}->{new} +{coins} src={source}")
        res = {"old": old, "new": new, "coins": coins,
               "unlocked": [c for c in cases_data.CASES if old < c["lvl"] <= new]}
        if notify and bot is not None:
            _bg(_dm(uid, lvlup_text(res)))      # в фоне: игра не ждёт Telegram
        return res
    except Exception:
        log.exception("add_xp failed")
        return None


async def _is_vip(uid: int) -> bool:
    from vip_system import is_vip
    return await is_vip(uid)


_tasks: set = set()


def _bg(coro):
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def _dm(uid: int, text: str):
    try:
        await bot.send_message(uid, text)
    except Exception:
        pass     # игрок не запускал бота / закрыл личку — не страшно


def lvlup_text(res: dict) -> str:
    ic, name = title_of(res["new"])
    lines = [f"🎉 <b>Новый уровень: {res['new']}!</b> {ic} {name}",
             f"🎁 Награда: <b>+{fmt_num(res['coins'])}</b> 🪙"]
    if title_of(res["old"])[1] != name:
        lines.append(f"🏅 Новое звание: <b>{name}</b>")
    d = discount_pct(res["new"])
    if d > discount_pct(res["old"]):
        lines.append(f"🏷 Скидка на кейсы теперь <b>{d}%</b>")
    for c in res.get("unlocked", []):
        lines.append(f"🔓 Открылся кейс: {c['icon']} <b>{c['name']}</b>")
    return "\n".join(lines)


async def on_message_xp(uid: int) -> dict | None:
    """XP за сообщение в чате: не чаще раза в XP_MSG_COOLDOWN сек и не больше XP_MSG_DAILY_CAP в сутки."""
    now = time.time()
    if now - _msg_last.get(uid, 0) < config.XP_MSG_COOLDOWN:
        return None
    day = msk_now().strftime("%Y-%m-%d")
    d, used = _msg_day.get(uid, (day, 0))
    if d != day:
        used = 0
    if used >= config.XP_MSG_DAILY_CAP:
        return None
    _msg_last[uid] = now
    _msg_day[uid] = (day, used + config.XP_MSG)
    return await add_xp(uid, config.XP_MSG, "msg", notify=False)


async def on_game_xp(uid: int, bet: int, payout: int) -> dict | None:
    """XP за раунд игры на ставку (вызывается из casino_stats.record)."""
    if bet < config.XP_GAME_MIN_BET:
        return None
    day = msk_now().strftime("%Y-%m-%d")
    d, used = _game_day.get(uid, (day, 0))
    if d != day:
        used = 0
    amount = config.XP_GAME_BASE + min(config.XP_GAME_BET_CAP, bet // config.XP_GAME_BET_DIV)
    if payout > bet:
        amount += config.XP_GAME_WIN_BONUS
    amount = min(amount, config.XP_GAME_DAILY_CAP - used)
    if amount <= 0:
        return None
    _game_day[uid] = (day, used + amount)
    return await add_xp(uid, amount, "game")


# ───────────────────────── тексты ─────────────────────────
async def info(uid: int) -> dict:
    row = await db.level_get(uid)
    xp = row["xp"]
    lvl = level_of(xp)
    cur, nxt = xp_for_level(lvl), xp_for_level(lvl + 1)
    maxed = lvl >= config.LEVEL_MAX
    return {"xp": xp, "level": lvl, "cur": cur, "nxt": nxt, "maxed": maxed,
            "frac": 1.0 if maxed else (xp - cur) / max(1, nxt - cur)}


async def short_line(uid: int) -> str:
    """Строка для профиля: «⭐ Уровень 7 • 🎮 Игрок • 850 XP»."""
    i = await info(uid)
    ic, name = title_of(i["level"])
    return f"⭐ Уровень: <b>{i['level']}</b> • {ic} {name} • {fmt_num(i['xp'])} XP"


async def card(uid: int, name: str) -> str:
    i = await info(uid)
    lvl = i["level"]
    ic, title = title_of(lvl)
    out = [f"⭐ <b>Уровень</b> • {mention(uid, name)}", "",
           f"{ic} <b>{lvl}</b> уровень — {title}"]
    if i["maxed"]:
        out.append(f"{bar(1.0)} <b>максимум!</b> • {fmt_num(i['xp'])} XP")
    else:
        out.append(f"{bar(i['frac'])} {fmt_num(i['xp'] - i['cur'])} / {fmt_num(i['nxt'] - i['cur'])} XP")
        out.append(f"🎁 За {lvl + 1}-й уровень: <b>+{fmt_num(reward_for(lvl + 1))}</b> 🪙")
    out.append(f"🏷 Скидка на кейсы: <b>{discount_pct(lvl)}%</b>")
    nxt_case = next((c for c in cases_data.CASES if c["lvl"] > lvl), None)
    if nxt_case:
        out.append(f"🔓 Следующий кейс: {nxt_case['icon']} {nxt_case['name']} — с {nxt_case['lvl']} ур.")
    out.append(f"🏆 Место в рейтинге: <b>#{await db.level_rank(uid)}</b>")
    out += ["", "<b>Откуда берётся XP:</b>",
            f"💬 сообщения в чате (+{config.XP_MSG}, не чаще раза в {config.XP_MSG_COOLDOWN} сек)",
            f"🎁 /daily +{config.XP_DAILY} • 📦 /chest +{config.XP_CHEST} • 🎣 +{config.XP_FISH} • ⛏ +{config.XP_MINE}",
            f"🎰 игры на ставку от {config.XP_GAME_MIN_BET} 🪙 • 📦 кейсы (особенно «Кейс опыта»)"]
    return "\n".join(out)


async def top_text(limit: int = 10) -> str:
    rows = await db.level_top(limit)
    if not rows:
        return "⭐ <b>Топ по уровню</b>\n\nПока никто не набрал опыта — пиши в чат, играй и открывай кейсы!"
    medals = ["🥇", "🥈", "🥉"] + [f"{i}." for i in range(4, limit + 1)]
    out = ["⭐ <b>Топ по уровню</b>", ""]
    for i, r in enumerate(rows):
        nm = esc(r.get("game_nick") or r.get("full_name") or r["user_id"])
        lvl = level_of(r["xp"])
        out.append(f"{medals[i]} {nm} — <b>{lvl}</b> ур. {title_of(lvl)[0]} <i>({fmt_num(r['xp'])} XP)</i>")
    return "\n".join(out)
