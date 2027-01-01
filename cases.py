"""📦 Движок кейсов: выбор приза, выдача наград, билеты, коллекция. Без aiogram — только логика и база.

Интерфейс для handlers_cases.py:
    price_for(case, level)            — цена с учётом скидки уровня
    availability(case, level)         — (можно ли открыть, причина отказа)
    chances(case)                     — таблица выпадений с процентами
    open_cases(uid, key, qty, ticket) — открывает кейс(ы), возвращает итог или текст ошибки
"""
import asyncio
import datetime
import logging
import math
import random

import casino_stats
import cases_data
import config
import levels
from db import db
from utils import fmt_num, msk_now

log = logging.getLogger("aurora.cases")

_busy: set[int] = set()


# ───────────────────────── цены и доступность ─────────────────────────
def price_for(case: dict, level: int) -> int:
    if case["price"] <= 0:
        return 0
    disc = levels.discount_pct(level)
    return max(1, math.ceil(case["price"] * (100 - disc) / 100))


def availability(case: dict, level: int) -> tuple[bool, str]:
    if level < case["lvl"]:
        return False, f"🔒 Нужен {case['lvl']} уровень (у тебя {level})"
    if case.get("months") and msk_now().month not in case["months"]:
        names = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"]
        return False, "🔒 Сезонный кейс — доступен в: " + ", ".join(n for i, n in enumerate(names, 1) if i in case["months"])
    return True, ""


def rarity_of(prob: float) -> str:
    return "🟡" if prob < 1 else "🟣" if prob < 5 else "🔵" if prob < 15 else "⚪"


def _reward_short(r) -> str:
    kind = r[0]
    if kind == "coins":
        return f"{fmt_num(r[1])}–{fmt_num(r[2])} 🪙" if r[1] != r[2] else f"{fmt_num(r[1])} 🪙"
    if kind == "xp":
        return f"{fmt_num(r[1])}–{fmt_num(r[2])} XP"
    if kind == "rub":
        return f"{r[1]} ₽"
    if kind == "ticket":
        return f"🎫×{r[2]}"
    if kind == "item":
        return "предмет"
    return ""


def chances(case: dict) -> list[tuple[str, str, float]]:
    """[(значок редкости, 'значок название — что внутри', шанс %)] по убыванию шанса."""
    out = []
    for w, icon, label, rewards in case["loot"]:
        p = w / case["total_w"] * 100
        parts = [_reward_short(r) for r in rewards if r[0] != "coins" or r[2] > 0]
        out.append((rarity_of(p), f"{icon} {label}" + (f" ({', '.join(parts)})" if parts else ""), p))
    return sorted(out, key=lambda x: -x[2])


# ───────────────────────── выдача наград ─────────────────────────
def roll(case: dict, luck: int = 0) -> tuple[str, str, list[tuple]]:
    """Один бросок. luck 0..100 мягко увеличивает вес редких призов.
    При 0 шансы полностью исходные, при 100 редкие позиции получают заметную прибавку,
    но кейс не превращается в гарантированный джекпот."""
    luck = max(0, min(100, int(luck or 0)))
    weights = [e[0] for e in case["loot"]]
    if luck:
        # Чем меньше исходный вес, тем сильнее влияние накрутки.
        exponent = 1.0 - 0.35 * (luck / 100.0)
        weights = [max(0.001, float(w) ** exponent) for w in weights]
    entry = random.choices(case["loot"], weights=weights, k=1)[0]
    w, icon, label, rewards = entry
    res = []
    for r in rewards:
        kind = r[0]
        if kind in ("coins", "xp"):
            res.append((kind, random.randint(r[1], r[2])))
        elif kind == "rub":
            res.append(("rub", r[1]))
        elif kind == "ticket":
            res.append(("ticket", r[1], r[2]))
        elif kind == "item":
            what = r[1]
            if what.startswith("set:"):
                what = random.choice(cases_data_set_items(what[4:]))
            res.append(("item", what))
    return icon, label, res


def cases_data_set_items(set_key: str) -> list[str]:
    return cases_data.ITEM_SETS[set_key]["items"]


async def _rub_today(uid: int) -> int:
    try:
        return int(await db.kv_get(f"case_rub:{uid}:{msk_now():%Y-%m-%d}", "0") or 0)
    except ValueError:
        return 0


async def apply_rewards(uid: int, case: dict, rewards: list[tuple]) -> dict:
    """Начисляет награды. Возвращает сводку: coins, xp, rub, tickets{}, items[(ключ, впервые?)], notes[]."""
    s = {"coins": 0, "xp": 0, "rub": 0, "tickets": {}, "items": [], "notes": [], "set_bonus": []}
    for r in rewards:
        kind = r[0]
        if kind == "coins":
            s["coins"] += r[1]
        elif kind == "xp":
            s["xp"] += r[1]
        elif kind == "rub":
            n = r[1]
            if not config.CASE_RUB_ENABLED:
                s["coins"] += n * config.CASE_RUB_FALLBACK_COINS
                continue
            used = await _rub_today(uid)
            ok = max(0, min(n, config.CASE_RUB_DAILY_CAP - used))
            if ok:
                await db.add_balance(uid, ok)
                await db.kv_set(f"case_rub:{uid}:{msk_now():%Y-%m-%d}", used + ok)
                await db.log(uid, "case_rub", f"case={case['key']} +{ok}₽")
                s["rub"] += ok
            if ok < n:   # дневной лимит рублей исчерпан — остаток монетами
                s["coins"] += (n - ok) * config.CASE_RUB_FALLBACK_COINS
                s["notes"].append(f"ℹ️ Дневной лимит рублей из кейсов ({config.CASE_RUB_DAILY_CAP} ₽) исчерпан — остаток выдан монетами")
        elif kind == "ticket":
            await db.ticket_add(uid, r[1], r[2])
            s["tickets"][r[1]] = s["tickets"].get(r[1], 0) + r[2]
        elif kind == "item":
            qty = await db.item_add(uid, r[1], 1)
            s["items"].append((r[1], qty == 1))
    if s["coins"]:
        await db.add_coins(uid, s["coins"])
    # первая находка предмета → XP; полный набор → награда
    for key, first in s["items"]:
        if not first:
            continue
        it = cases_data.ITEMS[key]
        s["xp"] += config.CASE_TICKET_FIRST_XP.get(it["rarity"], 5)
        st = it["set"]
        have = await db.items_all(uid)
        if all(have.get(k, 0) > 0 for k in cases_data.ITEM_SETS[st]["items"]):
            flag = f"set_done:{uid}:{st}"
            if await db.kv_get(flag, "") != "1":
                await db.kv_set(flag, "1")
                cs = cases_data.ITEM_SETS[st]
                await db.add_coins(uid, cs["coins"])
                s["coins"] += cs["coins"]
                s["xp"] += cs["xp"]
                s["set_bonus"].append(st)
    return s


def merge(a: dict, b: dict) -> dict:
    a["coins"] += b["coins"]
    a["xp"] += b["xp"]
    a["rub"] += b["rub"]
    for k, v in b["tickets"].items():
        a["tickets"][k] = a["tickets"].get(k, 0) + v
    a["items"] += b["items"]
    a["set_bonus"] += b["set_bonus"]
    for n in b["notes"]:
        if n not in a["notes"]:
            a["notes"].append(n)
    return a


# ───────────────────────── открытие ─────────────────────────
async def open_cases(uid: int, key: str, qty: int = 1, use_ticket: bool = False) -> dict:
    """Открывает кейс(ы). Возвращает {'ok': False, 'error': текст} или
    {'ok': True, 'case', 'qty', 'paid', 'rolls': [(icon, label, payout)], 'sum', 'levelup', 'new_balance'}."""
    case = cases_data.CASE_BY_KEY.get(key)
    if not case:
        return {"ok": False, "error": "❌ Такого кейса нет"}
    if uid in _busy:
        return {"ok": False, "error": "⏳ Ещё открывается предыдущий кейс"}
    _busy.add(uid)
    try:
        qty = max(1, min(int(qty), config.CASE_MULTI_MAX))
        lvl = (await levels.info(uid))["level"]
        okay, why = availability(case, lvl)
        if not okay:
            return {"ok": False, "error": why}
        free = case["price"] <= 0
        if free:
            qty, use_ticket = 1, False
            left = await db.get_fcd(uid, "case_free")
            if left > 0:
                h, m = left // 3600, left % 3600 // 60
                return {"ok": False, "error": f"⏳ Бесплатный кейс будет доступен через <b>{h} ч {m} мин</b>"}
        paid = 0
        if free:
            await db.set_fcd(uid, "case_free", config.CASE_FREE_COOLDOWN)     # кулдаун ставим сразу
        elif use_ticket:
            if not await db.ticket_take(uid, key, qty):
                return {"ok": False, "error": "❌ Не хватает билетов на этот кейс"}
        else:
            paid = price_for(case, lvl) * qty
            if not await db.take_coins(uid, paid):
                prof = await db.get_profile(uid)
                return {"ok": False, "error": f"❌ Не хватает монет: нужно {fmt_num(paid)} 🪙, у тебя {fmt_num(prof['coins'])}. Забери /daily или /chest"}
        try:
            total = {"coins": 0, "xp": 0, "rub": 0, "tickets": {}, "items": [], "notes": [], "set_bonus": []}
            rolls = []
            raw_luck = await db.kv_get(f"case_luck:{uid}", "")
            if raw_luck == "":
                raw_luck = await db.kv_get("case_luck:all", "0")
            luck = max(0, min(100, int(raw_luck or 0)))
            for _ in range(qty):
                icon, label, rewards = roll(case, luck)
                summ = await apply_rewards(uid, case, rewards)
                rolls.append((icon, label, summ))
                merge(total, {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in summ.items()})
        except Exception:
            log.exception("open_cases: сбой выдачи — возвращаем оплату")
            if paid:
                await db.add_coins(uid, paid)
            elif use_ticket:
                await db.ticket_add(uid, key, qty)
            elif free:
                await db.set_fcd(uid, "case_free", 0)
            return {"ok": False, "error": "⚠️ Что-то пошло не так — оплата возвращена, попробуй ещё раз"}
        await db.case_stat_add(uid, key, qty, paid, total["coins"])
        base_price = case["price"]
        if base_price > 0:     # большие выигрыши и рубли — в jackpot-ленту (в недельный топ кейсы не идут)
            for icon, label, summ in rolls:
                try:
                    await casino_stats.record(uid, base_price, summ["coins"], "case", weekly=False)
                except Exception:
                    pass
                if summ["rub"] >= config.CASE_RUB_ANNOUNCE_MIN:
                    asyncio.create_task(_announce_rub(uid, case, summ["rub"]))
        # опыт: за каждое открытие + выпавший
        xp_total = case["xp"] * qty + total["xp"]
        total["xp"] = xp_total
        lvlup = await levels.add_xp(uid, xp_total, f"case:{key}", notify=False)
        prof = await db.get_profile(uid)
        return {"ok": True, "case": case, "qty": qty, "paid": paid, "ticket": use_ticket, "rolls": rolls,
                "sum": total, "levelup": lvlup, "balance": prof["coins"]}
    finally:
        _busy.discard(uid)


async def _announce_rub(uid: int, case: dict, rub: int):
    try:
        u = await db.get_user(uid)
        name = (u or {}).get("game_nick") or (u or {}).get("full_name") or str(uid)
        from utils import mention
        await casino_stats.broadcast(f"💸 <b>Удача!</b> {mention(uid, name)} выбил <b>{rub} ₽</b> на баланс из кейса "
                                     f"{case['icon']} {case['name']}!")
    except Exception:
        log.exception("announce rub failed")
