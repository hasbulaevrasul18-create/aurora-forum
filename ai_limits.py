"""v24 «Дневные лимиты ИИ» — сколько запросов в день, докупка за ₽ и уход на локальный движок.

Как это работает
----------------
* У каждого чата есть дневная квота ИИ-запросов: `daily` (0 = без ограничений).
  Квота берётся так: настройка чата → общая настройка (`global`) → переменная `AI_DAY_BUDGET` (150).
* Сверху копится `extra` — докупленные или выданные владельцем запросы. Они не сгорают
  при смене дня и тратятся только после дневной квоты.
* Кончилось → бот честно отвечает своим движком (мгновенно и бесплатно), а раз в день
  предлагает два пути: **купить пакет за реальные ₽** (списание с баланса-кошелька,
  пополнение — обычными способами бота: СБП / CryptoBot) либо **продолжить без ИИ**.
* Владелец может выдавать квоты: `/ailimit 200` (всем), `/ailimit <chat_id> 50` (конкретному
  чату), `/aigrant <n>` (бесплатные запросы сверху), `/ailimit 0` (без лимита).

Таблица `ai_quota` живёт в той же базе, что и остальной бот.
"""

from __future__ import annotations

import logging
import os
import time

import ai_config
import chatkit as ck
from db import db

log = logging.getLogger("aurelian.ai_limits")

DEFAULT_DAILY = 150
DEFAULT_PACK_SIZE = 100
DEFAULT_PACK_PRICE = 99

GLOBAL_KEY = "global"


# ══════════════════════════════ настройки из env ═══════════════════════════
def _int_env(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, "")).strip())
    except (TypeError, ValueError):
        return default


async def env_daily() -> int:
    """Дневная квота по умолчанию: живая настройка владельца, иначе AI_DAY_BUDGET."""
    try:
        return max(0, await ai_config.get_int("default_daily", DEFAULT_DAILY))
    except Exception:  # noqa: BLE001
        return max(0, _int_env("AI_DAY_BUDGET", DEFAULT_DAILY))


async def pack_size() -> int:
    try:
        return max(1, await ai_config.get_int("pack_size", DEFAULT_PACK_SIZE))
    except Exception:  # noqa: BLE001
        return max(1, _int_env("AI_PACK_SIZE", DEFAULT_PACK_SIZE))


async def pack_price() -> int:
    try:
        return max(1, await ai_config.get_int("pack_price", DEFAULT_PACK_PRICE))
    except Exception:  # noqa: BLE001
        return max(1, _int_env("AI_PACK_PRICE", DEFAULT_PACK_PRICE))


def today() -> str:
    return time.strftime("%Y-%m-%d")


def chat_key(chat_id: int | None) -> str:
    return GLOBAL_KEY if not chat_id else f"chat:{int(chat_id)}"


# ══════════════════════════════ хранилище ══════════════════════════════════
async def _row(key: str) -> dict:
    try:
        row = await ck.fetchone("SELECT * FROM ai_quota WHERE key=?", (key,))
    except Exception:  # noqa: BLE001 - таблицы может не быть на самом старте
        log.warning("ai_quota недоступна, работаю на env-лимитах")
        return {}
    return row or {}


async def _patch(key: str, **fields) -> None:
    """Мягкий upsert: пишем только нужные поля, остальное создаётся по умолчанию."""
    base = {"key": key, "daily": -1, "extra": 0, "used": 0, "day": "", "offered": "",
            "updated_at": 0}
    try:
        row = await ck.fetchone("SELECT * FROM ai_quota WHERE key=?", (key,))
    except Exception:  # noqa: BLE001
        return
    if not row:
        data = dict(base, **fields)
        data["updated_at"] = ck.now()
        try:
            await ck.execute(
                "INSERT INTO ai_quota (key, daily, extra, used, day, offered, updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (key, int(data["daily"]), int(data["extra"]), int(data["used"]),
                 data["day"] or "", data["offered"] or "", int(data["updated_at"])))
        except Exception:  # noqa: BLE001
            log.warning("Не смог создать запись квоты %s", key)
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    vals = tuple(int(v) if isinstance(v, bool) else v for v in fields.values())
    try:
        await ck.execute(f"UPDATE ai_quota SET {sets}, updated_at=? WHERE key=?",
                         (*vals, ck.now(), key))
    except Exception:  # noqa: BLE001
        log.warning("Не смог обновить квоту %s", key)


# ══════════════════════════════ чтение состояния ═══════════════════════════
async def daily_for(chat_id: int | None, _depth: int = 0) -> tuple[int, str]:
    """(квота, откуда взята). 0 = без ограничений."""
    if chat_id:
        row = await _row(chat_key(chat_id))
        val = row.get("daily")
        if val is not None and int(val) >= 0:
            return int(val), "chat"
    if _depth == 0:
        row = await _row(GLOBAL_KEY)
        val = row.get("daily")
        if val is not None and int(val) >= 0:
            return int(val), "global"
    return await env_daily(), "env"


async def status(chat_id: int | None) -> dict:
    """Полное состояние квоты чата: дневная, докупленная, потрачено, остаток."""
    key = chat_key(chat_id)
    row = await _row(key)
    day = today()
    daily, source = await daily_for(chat_id)
    extra = max(0, int(row.get("extra") or 0))
    used = int(row.get("used") or 0)
    if (row.get("day") or "") != day:
        used = 0  # новый день — дневная квота снова полная, extra остаётся
    unlimited = daily == 0
    left_daily = 0 if unlimited else max(0, daily - used)
    return {
        "key": key, "day": day, "daily": daily, "source": source, "extra": extra,
        "used": used, "unlimited": unlimited,
        "left": left_daily + extra, "left_daily": left_daily,
        "pack_size": await pack_size(), "pack_price": await pack_price(),
    }


async def can_spend(chat_id: int | None) -> bool:
    st = await status(chat_id)
    return st["unlimited"] or st["left"] > 0


async def spend(chat_id: int | None) -> bool:
    """Списывает один ИИ-запрос. False — квота кончилась (тогда отвечаем локально)."""
    st = await status(chat_id)
    if st["unlimited"]:
        await _patch(st["key"], day=st["day"], used=st["used"] + 1)
        return True
    if st["left_daily"] > 0:
        await _patch(st["key"], day=st["day"], used=st["used"] + 1,
                     extra=st["extra"])
        return True
    if st["extra"] > 0:
        await _patch(st["key"], day=st["day"], extra=st["extra"] - 1, used=st["used"])
        return True
    return False


# ══════════════════════════════ выдача и правка квот ═══════════════════════
async def set_daily(value: int, chat_id: int | None = None) -> None:
    """value: -1 — вернуть наследование, 0 — без лимита, >0 — своя дневная квота."""
    await _patch(chat_key(chat_id), daily=int(value))


async def add_extra(chat_id: int | None, amount: int) -> int:
    """Начисляет докупленные/подаренные запросы. Возвращает новый запас."""
    st = await status(chat_id)
    new_extra = max(0, st["extra"] + int(amount))
    await _patch(st["key"], extra=new_extra, day=st["day"], used=st["used"])
    return new_extra


async def reset_today(chat_id: int | None) -> None:
    await _patch(chat_key(chat_id), used=0, day=today())


# ══════════════════════════════ покупка за реальные ₽ ══════════════════════
async def pack_text() -> str:
    return f"{await pack_size()} запросов за {await pack_price()} ₽"


async def buy(chat_id: int | None, user_id: int) -> tuple[bool, str]:
    """Покупка пакета с баланса-кошелька. Возвращает (успех, текст для пользователя)."""
    price, size = await pack_price(), await pack_size()
    user = await db.get_or_create_user(user_id, None, None)
    balance = int((user or {}).get("balance") or 0)
    if balance < price:
        return False, (
            f"💸 На балансе <b>{balance} ₽</b>, а пакет стоит <b>{price} ₽</b>.\n"
            f"Не хватает <b>{price - balance} ₽</b>.\n\n"
            "Пополни баланс — и сразу вернись сюда: /balance → «Пополнить»."
        )
    if not await db.take_balance(user_id, price):
        return False, "💸 Не удалось списать деньги. Попробуй ещё раз."
    left = await add_extra(chat_id, size)
    try:
        await db.log(user_id, "ai_pack_buy", f"chat={chat_id} +{size} за {price}₽")
    except Exception:  # noqa: BLE001
        pass
    return True, (
        f"✅ <b>Оплачено!</b> Списано <b>{price} ₽</b>, начислено <b>+{size}</b> ИИ-запросов.\n"
        f"Теперь у тебя <b>{left}</b> докупленных — они не сгорают при смене дня."
    )


# ══════════════════════════════ предложение при исчерпании ═════════════════
async def need_offer(chat_id: int) -> bool:
    """True — сегодня ещё не показывали предложение «купить или без ИИ»."""
    row = await _row(chat_key(chat_id))
    return (row.get("offered") or "") != today()


async def mark_offer(chat_id: int) -> None:
    await _patch(chat_key(chat_id), offered=today())


async def offer_text(chat_id: int, st: dict) -> str:
    limit = "без ограничений" if st["unlimited"] else f"{st['daily']} в день"
    return (
        "💀 <b>Дневной лимит ИИ закончился</b>\n\n"
        f"Квота этого чата: <b>{limit}</b> · потрачено <b>{st['used']}</b> · "
        f"докуплено <b>{st['extra']}</b>\n\n"
        "Я не замолкаю: могу дальше отвечать своим движком — быстро и бесплатно.\n"
        "А если хочется полноценный ИИ — можно докупить запросы за деньги:\n\n"
        f"💳 <b>{await pack_text()}</b> — с баланса-кошелька (пополнение: СБП / CryptoBot)"
    )
