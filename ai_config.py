"""v25 «Настройки ИИ» — всё, что владелец может менять на лету, без редеплоя.

Настройки лежат в таблице `ai_config` (ключ-значение) и кэшируются в памяти.
Переменные окружения остаются значениями по умолчанию: если в базе пусто — берём env.

Ключи:
    ai_enabled       — 1/0: вообще дёргать провайдеров ИИ. 0 → бот работает только
                       на своём движке grisha_style (мгновенно и бесплатно);
    chats_can_toggle — 1/0: могут ли админы чатов включать/выключать ИИ у себя;
    chats_can_mood   — 1/0: могут ли админы чатов выбирать доброту;
    chats_can_limit  — 1/0: могут ли админы чатов менять дневной лимит и покупать пакеты;
    default_daily    — дневная квота ИИ по умолчанию на чат (0 = без лимита);
    default_mood     — режим доброты по умолчанию: good / medium / hard;
    pack_size        — сколько запросов в платном пакете;
    pack_price       — цена пакета в ₽.
"""

from __future__ import annotations

import logging
import os
import time

import chatkit as ck

log = logging.getLogger("aurelian.ai_config")

# ключ → (значение по умолчанию из env или константа)
DEFAULTS: dict[str, str] = {
    "ai_enabled": "1",
    "chats_can_toggle": "1",
    "chats_can_mood": "1",
    "chats_can_limit": "0",
    "chats_can_mode": "1",
    "default_daily": os.getenv("AI_DAY_BUDGET", "150"),
    "default_mood": os.getenv("AI_MOOD", "hard"),
    "pack_size": os.getenv("AI_PACK_SIZE", "100"),
    "pack_price": os.getenv("AI_PACK_PRICE", "99"),
}

TITLES = {
    "ai_enabled": "ИИ включён",
    "chats_can_toggle": "Чаты сами включают ИИ",
    "chats_can_mood": "Чаты сами выбирают доброту",
    "chats_can_limit": "Чаты сами меняют лимит",
    "chats_can_mode": "Чаты сами выбирают режим ответов",
    "default_daily": "Дневной лимит по умолчанию",
    "default_mood": "Доброта по умолчанию",
    "pack_size": "Запросов в пакете",
    "pack_price": "Цена пакета, ₽",
}

_cache: dict[str, tuple[str, float]] = {}
CACHE_TTL = 20.0


def _env_default(key: str) -> str:
    if key == "pack_size":
        return os.getenv("AI_PACK_SIZE", "100")
    if key == "pack_price":
        return os.getenv("AI_PACK_PRICE", "99")
    if key == "default_daily":
        return os.getenv("AI_DAY_BUDGET", "150")
    if key == "default_mood":
        return os.getenv("AI_MOOD", "hard")
    return DEFAULTS.get(key, "")


async def get(key: str) -> str:
    """Значение настройки: сначала база, потом env, потом константа."""
    hit = _cache.get(key)
    if hit and time.time() - hit[1] < CACHE_TTL:
        return hit[0]
    try:
        row = await ck.fetchone("SELECT value FROM ai_config WHERE key=?", (key,))
        value = (row or {}).get("value")
        if value is None or value == "":
            value = _env_default(key)
    except Exception:  # noqa: BLE001 - таблицы может не быть на самом старте
        value = _env_default(key)
    _cache[key] = (value, time.time())
    return value


async def get_int(key: str, fallback: int = 0) -> int:
    try:
        return int(await get(key))
    except (TypeError, ValueError):
        return fallback


async def flag(key: str, default: bool = True) -> bool:
    val = (await get(key) or "").strip().lower()
    if not val:
        return default
    return val not in ("0", "false", "no", "off")


async def set(key: str, value: str) -> None:
    """Записать настройку (и сразу сбросить кэш)."""
    value = str(value)
    try:
        cur = await ck.execute("UPDATE ai_config SET value=?, updated_at=? WHERE key=?",
                              (value, ck.now(), key))
        if not getattr(cur, "rowcount", 0):
            await ck.execute(
                "INSERT INTO ai_config (key, value, updated_at) VALUES (?,?,?)",
                (key, value, ck.now()))
    except Exception:  # noqa: BLE001
        log.warning("Не удалось сохранить настройку ИИ %s", key)
    _cache[key] = (value, time.time())


async def all_values() -> dict[str, str]:
    out = {}
    for key in DEFAULTS:
        out[key] = await get(key)
    return out


def clear_cache() -> None:
    _cache.clear()
