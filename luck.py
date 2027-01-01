"""🍀 Удача в играх на монеты (настраивает только владелец).

Удача — число 0…100 (проценты). 0 = обычная игра. N = шанс, что конкретная игра / ход
будет «счастливым» (см. описание в handlers_luck.py и README).
Работает только с игровыми монетами 🪙 — на баланс ₽ и донат не влияет.

Личная удача игрока и общая (для всех) складываются так: берётся БОЛЬШАЯ из двух.
Значения кэшируются в памяти, в базе хранятся в таблице `luck` и в kv ('luck_global').
"""
import random

from db import db

MAX_PCT = 100

_personal: dict[int, int] = {}
_global: int = 0


async def load() -> None:
    """Вызывается один раз при старте бота (после db.init())."""
    global _global
    await db.conn.execute("CREATE TABLE IF NOT EXISTS luck (user_id INTEGER PRIMARY KEY, pct INTEGER DEFAULT 0)")
    await db.conn.commit()
    _personal.clear()
    async with db.conn.execute("SELECT user_id, pct FROM luck WHERE pct > 0") as cur:
        for row in await cur.fetchall():
            _personal[int(row[0])] = int(row[1])
    try:
        _global = max(0, min(MAX_PCT, int(await db.kv_get("luck_global", "0") or 0)))
    except ValueError:
        _global = 0


def clamp(pct: int) -> int:
    return max(0, min(MAX_PCT, int(pct)))


def get(uid: int) -> int:
    """Итоговая удача игрока: большая из личной и общей."""
    return max(_personal.get(uid, 0), _global)


def get_personal(uid: int) -> int:
    return _personal.get(uid, 0)


def get_global() -> int:
    return _global


def personal_all() -> dict[int, int]:
    return dict(_personal)


def lucky(uid: int) -> bool:
    """True, если в этот раз игроку «повезло» (шанс = его удача в процентах)."""
    pct = get(uid)
    return pct > 0 and random.random() * 100 < pct


async def set_personal(uid: int, pct: int) -> int:
    pct = clamp(pct)
    if pct:
        _personal[uid] = pct
        await db.conn.execute("INSERT OR REPLACE INTO luck (user_id, pct) VALUES (?, ?)", (uid, pct))
    else:
        _personal.pop(uid, None)
        await db.conn.execute("DELETE FROM luck WHERE user_id=?", (uid,))
    await db.conn.commit()
    return pct


async def set_global(pct: int) -> int:
    global _global
    _global = clamp(pct)
    await db.kv_set("luck_global", _global)
    await db.conn.commit()
    return _global


async def reset_all() -> None:
    """Всё в обычный режим: общая удача и личные настройки обнуляются."""
    global _global
    _global = 0
    _personal.clear()
    await db.conn.execute("DELETE FROM luck")
    await db.kv_set("luck_global", 0)
    await db.conn.commit()
