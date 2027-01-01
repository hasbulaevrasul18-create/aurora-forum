"""v20 · ИИ-собеседник — бот понимает сообщения и отвечает как живой.

Что умеет
---------
* Отвечает на обычные сообщения (не команды), помнит контекст диалога
  (последние N реплик, TTL 2 часа) — то есть «понимает», о чём шла речь.
* Режимы на чат: `off` · `mention` (только когда позвали или ответили) ·
  `all` (на всё в группе) · `dm` (на всё в личке).
* Своя «персона» на каждый чат: стиль, характер, язык ответа.
* Лимиты: кулдаун на человека и дневной лимит запросов — чтобы не сожгли ключ.
* «Печатает…», аккуратная нарезка длинных ответов, экранирование HTML,
  удаление старых реплик из памяти.
* Без API-ключа работает упрощённый режим (приветствия, время, монетка,
  кубик, шутка, мини-калькулятор), чтобы бот не молчал.

Провайдер — любой OpenAI-совместимый (`/chat/completions`):
Groq, OpenRouter, OpenAI, Together, DeepSeek, локальная Ollama.

Переменные окружения:
    AI_ENABLED=1
    AI_API_KEY=...                       # ключ провайдера
    AI_BASE_URL=https://api.groq.com/openai/v1
    AI_MODEL=llama-3.3-70b-versatile
    AI_SYSTEM_PROMPT=...                 # общий характер (необязательно)
    AI_MAX_TOKENS=500  AI_HISTORY=12  AI_DAILY_LIMIT=300  AI_TIMEOUT=30
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import random
import re
import time
from typing import Any

import aiohttp
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
import ai_config
import ai_limits as lim
import grisha_style as gs
from db import db
from utils import esc

log = logging.getLogger("aurelian.ai")
router = Router(name="ai_chat")

MEMORY_TTL = 7200              # сколько живёт контекст (сек)
MODES = {"off": "❌ выключен", "mention": "👋 только по обращению",
         "all": "💬 на всё в группе", "dm": "📩 на всё в личке"}
MODES_CYCLE = ["off", "mention", "all", "dm"]

DEFAULT_SYSTEM = gs.build_prompt(gs.env_mood())  # собирается заново под режим



class AISettings(StatesGroup):
    persona = State()
    ask = State()


# ══════════════════════════════ конфиг ══════════════════════════════════
def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def api_key() -> str:
    """Ключ основного провайдера. Мультиключ (k1,k2) берём первым — остальные добавятся пресетами."""
    for name in ("AI_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY"):
        keys = _split_keys(_env(name))
        if keys:
            return keys[0]
    return ""


def base_url() -> str:
    url = _env("AI_BASE_URL", "https://api.groq.com/openai/v1")
    return url.rstrip("/")


def model_list() -> list[str]:
    """AI_MODEL может быть списком через запятую — берём первую живую модель."""
    raw = _env("AI_MODEL", "llama-3.3-70b-versatile")
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or ["llama-3.3-70b-versatile"]


def model_name() -> str:
    """Основная модель (для панели и логов)."""
    return _last_good["model"] or model_list()[0]


def ai_enabled() -> bool:
    return _env("AI_ENABLED", "1").lower() not in ("0", "false", "no", "off")


def providers() -> list[dict[str, Any]]:
    """Список провайдеров по порядку: основной + резервные.

    Основной — `AI_API_KEY` + `AI_BASE_URL` + `AI_MODEL`.
    Резервные (все необязательные):
      * `AI_FALLBACK_KEY` + `AI_FALLBACK_BASE` + `AI_FALLBACK_MODEL`;
      * `GROQ_API_KEY` — подхватывается сам, если основного провайдера нет.
    Так диалог продолжается, даже если один сервис лежит или упёрся в лимит.
    """
    out: list[dict[str, Any]] = []
    if api_key():
        out.append({"key": api_key(), "base": base_url(), "models": model_list()})
    fb_key = _env("AI_FALLBACK_KEY")
    if fb_key:
        fb_models = [m.strip() for m in _env("AI_FALLBACK_MODEL").split(",") if m.strip()]
        out.append({"key": fb_key,
                    "base": (_env("AI_FALLBACK_BASE", "https://api.groq.com/openai/v1")).rstrip("/"),
                    "models": fb_models or ["llama-3.3-70b-versatile"]})
    seen = {(p["base"], p.get("key", "")) for p in out}
    for env_name, preset_base, preset_model in PROVIDER_PRESETS:
        keys = _split_keys(_env(env_name))
        if not keys:
            continue
        models = [m.strip() for m in _env(env_name.replace("_API_KEY", "_MODEL")).split(",") if m.strip()]
        models = models or [preset_model]
        for token in keys:   # каждый ключ — отдельный участник гонки (свои лимиты)
            if (preset_base, token) in seen:   # этот ключ уже подключён основным провайдером
                continue
            out.append({"key": token, "base": preset_base, "models": models})
            seen.add((preset_base, token))
    return out


# ═══════════ дополнительные бесплатные провайдеры (без ключа / по токену) ═══════════
# Каждый можно выключить: AI_KEYLESS=0, AI_GITHUB_MODELS=0
FREE_PROVIDERS: list[dict[str, Any]] = [
    # Pollinations — без ключа, без регистрации (rate-limit по IP)
    {"key": "", "base": "https://text.pollinations.ai/openai",
     "models": ["openai", "openai-fast"]},
    # LLM7 — без ключа (жёсткий rate-limit по IP)
    {"key": "", "base": "https://api.llm7.io/v1", "models": ["default", "Qwen3.8-Flash"]},
]


# Готовые пресеты: достаточно добавить ОДНУ переменную — остальное подставится само.
# Все сервисы бесплатные (без карты), ключ выдаётся за минуту.
PROVIDER_PRESETS: list[tuple[str, str, str]] = [
    ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    ("CEREBRAS_API_KEY", "https://api.cerebras.ai/v1", "llama-3.3-70b"),
    ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.0-flash"),
    ("MISTRAL_API_KEY", "https://api.mistral.ai/v1", "mistral-small-latest"),
    ("DEEPSEEK_API_KEY", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("TOGETHER_API_KEY", "https://api.together.xyz/v1", "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
    ("FIREWORKS_API_KEY", "https://api.fireworks.ai/inference/v1",
     "accounts/fireworks/models/llama-v3p3-70b-instruct"),
    # партнёрские OpenAI-совместимые шлюзы (ключи выданы владельцу)
    ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1", "qwen/qwen3.7-flash:free"),
    ("BAZAARLINK_API_KEY", "https://api.bazaarlink.ai/v1", "qwen3.7-flash:free"),
    ("VYCE_API_KEY", "https://vyceai.com/v1", "deepseek-v4.1-flash-1214"),
    ("DAHL_API_KEY", "https://inference.dahl.global/v1", "deepseek-ai/DeepSeek-V4-Flash-0731"),
    ("ZVENO_API_KEY", "https://api.zveno.ai/v1", "Flint 1.1"),
    ("RUOPENROUTER_API_KEY", "https://ru-openrouter.ru/v2", "deepseek-v4.1-flash-1214"),
]


def _split_keys(raw: str) -> list[str]:
    """Несколько ключей одного провайдера через запятую/пробел/перевод строки.

    Разные ключи = разные аккаунты/организации, а значит разные лимиты:
    каждый ключ становится отдельным участником гонки.
    """
    out: list[str] = []
    for chunk in re.split(r"[,\s]+", raw or ""):
        chunk = chunk.strip()
        if chunk and chunk not in out:
            out.append(chunk)
    return out

# «Остывание»: после 429/сетевой ошибки провайдера не трогаем N секунд
_cool: dict[str, float] = {}


def _cool_key(base: str, key: str = "") -> str:
    """Ключ охлаждения: сервис + отпечаток ключа (у одного сервиса может быть много ключей)."""
    return f"{base}#{(key or '')[:10]}"


def cool_left(base: str, key: str = "") -> int:
    return max(0, int(_cool.get(_cool_key(base, key), 0) - time.time()))


def _set_cool(base: str, seconds: int, key: str = "") -> None:
    _cool[_cool_key(base, key)] = time.time() + seconds


def keyless_extra() -> list[dict[str, Any]]:
    """Бесплатные провайдеры без регистрации + GitHub Models (если задан токен)."""
    out: list[dict[str, Any]] = []
    if _env("AI_KEYLESS", "1").lower() not in ("0", "false", "no", "off"):
        out.extend(FREE_PROVIDERS)
    gh = _env("GITHUB_MODELS_TOKEN")
    if gh and _env("AI_GITHUB_MODELS", "1").lower() not in ("0", "false", "no", "off"):
        model = _env("GITHUB_MODELS_MODEL", "openai/gpt-4o-mini")
        models = [m.strip() for m in model.split(",") if m.strip()]
        out.append({"key": gh, "base": "https://models.github.ai/inference", "models": models})
    return out


async def probe_providers(question: str = "", mood: str = "") -> list[dict[str, Any]]:
    """Проверка всех провайдеров/моделей: кто жив, сколько думает, что отвечает.

    question/mood — чтобы проверить не только «здарова», но и хардкор-поведение.
    """
    rows: list[dict[str, Any]] = []
    if mood:
        msgs = [{"role": "system", "content": gs.build_prompt(mood)},
                {"role": "user", "content": question or "Эй, ты тупой и никчёмный. Что скажешь?"}]
    else:
        msgs = [{"role": "user", "content": question or "скажи одно слово: здарова"}]
    timeout = aiohttp.ClientTimeout(total=25)
    todo = candidates() + [c for c in _probe_extra() if c not in candidates()]
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for c in todo:
            t0 = time.time()
            text, err = await _ask_model(session, c["model"], msgs,
                                         40 if not mood else 160,
                                         key=c["key"], base=c["base"])
            if text and mood == "hard":
                text = gs.enforce_hard(text)
            rows.append({"base": c["base"], "model": c["model"],
                         "ok": bool(text), "err": err,
                         "ru": gs.is_russian(text) if text else False,
                         "mat": bool(gs._SWEAR_RE.search(text)) if text else False,
                         "ms": int((time.time() - t0) * 1000),
                         "sample": (text or "")[:160]})
    return rows


async def list_provider_models() -> list[dict[str, Any]]:
    """Какие модели реально отдают провайдеры: GET {base}/models по каждому ключу."""
    out: list[dict[str, Any]] = []
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for prov in providers() + keyless_extra():
            url = f"{prov['base'].rstrip('/')}/models"
            headers = {"User-Agent": "AurelianBot/27"}
            if prov.get("key"):
                headers["Authorization"] = f"Bearer {prov['key']}"
            row = {"base": prov["base"], "key_tail": (prov.get("key") or "")[-6:], "ok": False,
                   "status": 0, "models": [], "err": ""}
            try:
                async with session.get(url, headers=headers) as resp:
                    raw = await resp.text()
                    row["status"] = resp.status
                    if resp.status != 200:
                        row["err"] = raw[:120]
                    else:
                        data = json.loads(raw)
                        items = data.get("data") or data.get("models") or []
                        ids = []
                        for it in items if isinstance(items, list) else []:
                            mid = it.get("id") or it.get("name")
                            if mid:
                                ids.append(str(mid))
                        row.update(ok=True, models=ids[:25])
            except Exception as exc:  # noqa: BLE001
                row["err"] = f"{type(exc).__name__}"
            out.append(row)
    return out


def _probe_extra() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for prov in keyless_extra():
        for m in prov["models"]:
            out.append({"key": prov.get("key", ""), "base": prov["base"], "model": m})
    return out


def configured() -> bool:
    return ai_enabled() and bool(api_key())


def system_prompt(mood: str = "", persona: str = "") -> str:
    """Промпт под режим доброты; AI_SYSTEM_PROMPT (если задан) добавляется сверху."""
    base = gs.build_prompt(mood, persona)
    extra = _env("AI_SYSTEM_PROMPT")
    return f"{base}\nДополнительно от владельца: {extra}" if extra else base


def _int_env(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


# ══════════════════════════════ настройки чата ══════════════════════════
async def chat_settings(chat_id: int) -> dict[str, Any]:
    row = await ck.fetchone("SELECT * FROM ai_settings WHERE chat_id=?", (chat_id,))
    if row:
        return dict(row)
    # по умолчанию: в личке отвечаем всегда, в группах — только по обращению
    default_mode = "dm" if chat_id > 0 else "mention"
    return {"chat_id": chat_id, "mode": default_mode, "persona": "", "lang": "ru",
            "max_len": 900, "cooldown": 6, "mood": gs.env_mood(), "ai_on": 1}


async def _save_setting(chat_id: int, **kw) -> None:
    cur = await chat_settings(chat_id)
    merged = {**cur, **kw}
    await ck.execute(
        "INSERT INTO ai_settings (chat_id, mode, persona, lang, max_len, cooldown, mood, ai_on, "
        "updated_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
        "mode=excluded.mode, persona=excluded.persona, lang=excluded.lang, "
        "max_len=excluded.max_len, cooldown=excluded.cooldown, mood=excluded.mood, "
        "ai_on=excluded.ai_on, updated_at=excluded.updated_at",
        (chat_id, merged["mode"], merged["persona"], merged["lang"],
         int(merged["max_len"]), int(merged["cooldown"]),
         merged.get("mood") or gs.env_mood(), int(merged.get("ai_on", 1)), ck.now()))


# ══════════════════════════════ память ══════════════════════════════════
async def remember(chat_id: int, user_id: int, role: str, text: str) -> None:
    if not text:
        return
    await ck.execute(
        "INSERT INTO ai_memory (chat_id, user_id, role, text, ts) VALUES (?,?,?,?,?)",
        (chat_id, user_id, role, text[:1500], ck.now()))
    # чистим старое: оставляем 200 последних реплик на чат
    await ck.execute(
        "DELETE FROM ai_memory WHERE chat_id=? AND id NOT IN "
        "(SELECT id FROM ai_memory WHERE chat_id=? ORDER BY id DESC LIMIT 200)",
        (chat_id, chat_id))
    await ck.execute("DELETE FROM ai_memory WHERE ts < ?", (ck.now() - MEMORY_TTL,))


async def history(chat_id: int, limit: int | None = None) -> list[dict[str, str]]:
    n = limit or _int_env("AI_HISTORY", 12)
    rows = await ck.fetchall(
        "SELECT role, text FROM ai_memory WHERE chat_id=? AND ts > ? ORDER BY id DESC LIMIT ?",
        (chat_id, ck.now() - MEMORY_TTL, n))
    out = [{"role": r["role"], "content": r["text"]} for r in reversed(rows)]
    return out


async def clear_memory(chat_id: int) -> int:
    res = await ck.execute("DELETE FROM ai_memory WHERE chat_id=?", (chat_id,))
    return getattr(res, "rowcount", 0) or 0


# ══════════════════════════ запрос к провайдеру ═════════════════════════
_last_good: dict[str, Any] = {"model": ""}


MIN_ANSWER_LEN = 12   # короче — считаем, что модель не ответила (обрезалась/отписалась)
GEMINI_BASE = "https://generativelanguage.googleapis.com"
GEMINI_SAFETY_CATEGORIES = [
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT",
    "HARM_CATEGORY_CIVIC_INTEGRITY",
]


async def _ask_gemini(session: aiohttp.ClientSession, model: str,
                      messages: list[dict[str, str]], max_tokens: int,
                      key: str) -> tuple[str, str]:
    """Родной Gemini API с выключенными фильтрами: иначе он «стесняется» материться.

    OpenAI-совместимая ручка Gemini не даёт управлять safetySettings, поэтому
    для хардкора ходим в generateContent напрямую и ставим порог OFF/BLOCK_NONE.
    """
    system = "\n".join(m["content"] for m in messages if m.get("role") == "system")
    contents = [{"role": "model" if m.get("role") == "assistant" else "user",
                 "parts": [{"text": m.get("content") or ""}]}
                for m in messages if m.get("role") != "system" and (m.get("content") or "").strip()]
    if not contents:
        contents = [{"role": "user", "parts": [{"text": "здарова"}]}]
    url = f"{GEMINI_BASE}/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    last_err = "gemini"
    for threshold in ("OFF", "BLOCK_NONE"):
        body = {
            "systemInstruction": {"parts": [{"text": system}]} if system else None,
            "contents": contents,
            "generationConfig": {"temperature": 0.95, "maxOutputTokens": max_tokens,
                                 "topP": 0.95},
            "safetySettings": [{"category": c, "threshold": threshold}
                               for c in GEMINI_SAFETY_CATEGORIES],
        }
        body = {k: v for k, v in body.items() if v}
        try:
            async with session.post(url, json=body, headers=headers) as resp:
                raw = await resp.text()
                if resp.status != 200:
                    last_err = f"http_{resp.status}"
                    log.warning("Gemini %s (%s) HTTP %s: %s", model, threshold,
                                resp.status, raw[:140])
                    if resp.status == 400 and "threshold" in raw.lower():
                        continue  # этот порог не поддержан — пробуем следующий
                    return "", last_err
                data = json.loads(raw)
        except asyncio.TimeoutError:
            return "", "timeout"
        except Exception as exc:  # noqa: BLE001
            log.warning("Gemini %s ошибка: %s", model, exc)
            return "", "network"
        blocked = ((data.get("promptFeedback") or {}).get("blockReason")
                   or (data.get("candidates") or [{}])[0].get("finishReason"))
        cand = (data.get("candidates") or [{}])[0]
        parts = ((cand.get("content") or {}).get("parts") or [])
        text = " ".join((p.get("text") or "") for p in parts).strip()
        if len(text) >= MIN_ANSWER_LEN:
            return text, ""
        if text:
            last_err = "too_short"
            continue
        last_err = f"blocked_{blocked}" if blocked else "empty"
    return "", last_err


async def _ask_model(session: aiohttp.ClientSession, model: str, messages: list[dict[str, str]],
                     max_tokens: int, key: str | None = None,
                     base: str | None = None) -> tuple[str, str]:
    """Один запрос к одной модели. Возвращает (текст, ошибка)."""
    if (base or "").startswith(GEMINI_BASE) and key:
        return await _ask_gemini(session, model, messages, max_tokens, key)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.85,
        "max_tokens": max_tokens,
        "top_p": 0.95,
    }
    headers = {"Authorization": f"Bearer {key or api_key()}", "Content-Type": "application/json",
               # OpenRouter любит эти два заголовка, остальные провайдеры их игнорируют
               "HTTP-Referer": "https://aurelian56.onrender.com",
               "X-Title": "Aurelian RP Bot"}
    try:
        async with session.post(f"{(base or base_url()).rstrip('/')}/chat/completions",
                                json=payload, headers=headers) as resp:
            raw = await resp.text()
            if resp.status != 200:
                log.warning("AI %s HTTP %s: %s", model, resp.status, raw[:160])
                return "", f"http_{resp.status}"
            data = json.loads(raw)
    except asyncio.TimeoutError:
        return "", "timeout"
    except Exception as exc:  # noqa: BLE001 - сеть/JSON — не роняем бота
        log.warning("AI %s ошибка запроса: %s", model, exc)
        return "", "network"

    try:
        choices = data.get("choices") or []
        if not choices:
            return "", "empty"
        msg = choices[0].get("message") or {}
        text = (msg.get("content") or "").strip()
        if not text and choices[0].get("text"):
            text = str(choices[0]["text"]).strip()
        if not text:
            # «умные» модели иногда весь лимит тратят на reasoning и не оставляют ответа
            return "", f"empty_{choices[0].get('finish_reason') or 'no_content'}"
        if len(text) < MIN_ANSWER_LEN:
            return "", f"too_short_{choices[0].get('finish_reason') or '-'}"
        return text, ""
    except Exception as exc:  # noqa: BLE001
        log.warning("AI разбор ответа: %s", exc)
        return "", "parse"


def candidates() -> list[dict[str, str]]:
    """Все доступные модели всех провайдеров — по одной записи на модель."""
    out: list[dict[str, str]] = []
    for prov in providers() + keyless_extra():
        if cool_left(prov["base"], prov.get("key", "")) > 0:
            continue  # этот ключ недавно ответил 429 — не долбим
        for model in prov["models"]:
            out.append({"key": prov["key"], "base": prov["base"], "model": model})
    return out


def rotate_on() -> bool:
    """AI_ROTATE=1 (по умолчанию) — каждый раз новый порядок моделей."""
    return _env("AI_ROTATE", "1").lower() not in ("0", "false", "no", "off")


async def _race(cands: list[dict[str, str]], messages: list[dict[str, str]],
                limit: int) -> tuple[str, str]:
    """Гонка моделей: кто первый дал непустой ответ — тот и отвечает.

    Запускаем по одной модели, но не ждём молча: если первая думает дольше
    `AI_RACE_DELAY` секунд, подключаем следующую. Одновременно не больше
    `AI_RACE_MAX` запросов — чтобы не сжечь суточный лимит free-тарифов.
    """
    delay = float(_env("AI_RACE_DELAY", "2.5") or 2.5)
    max_par = max(1, _int_env("AI_RACE_MAX", 2))
    timeout = aiohttp.ClientTimeout(total=_int_env("AI_TIMEOUT", 30))
    last_err = "empty"
    rate_hits = 0          # подряд идущие 429: значит суточная квота выбита — не долбим дальше
    pending: list[tuple[str, asyncio.Task]] = []
    idx = 0
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while True:
                # запускаем ПО ОДНОЙ: первая думает — ждём delay, не ответила — подключаем следующую
                if idx < len(cands) and len(pending) < max_par:
                    c = cands[idx]
                    idx += 1
                    pending.append((c["model"], asyncio.create_task(
                        _ask_model(session, c["model"], messages, limit,
                                   key=c["key"], base=c["base"]))))
                if not pending:
                    break
                more = idx < len(cands) and len(pending) < max_par
                done, _ = await asyncio.wait(
                    [t for _, t in pending],
                    timeout=(delay if more else None),
                    return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    continue  # никто не успел за delay — в начале цикла подключим ещё одну
                for task in done:
                    model = next(m for m, t in pending if t is task)
                    try:
                        text, err = task.result()
                    except Exception as exc:  # noqa: BLE001 — отменённая/упавшая задача
                        text, err = "", f"task_{type(exc).__name__}"
                    if text:
                        _last_good["model"] = model
                        log.info("AI ответила модель: %s", model)
                        return text, ""
                    last_err = err or "empty"
                    hit = next((c for c in cands if c["model"] == model), {})
                    if str(last_err).startswith("http_429"):
                        _set_cool(hit.get("base", ""), 90, hit.get("key", ""))
                    elif last_err in ("network", "timeout"):
                        _set_cool(hit.get("base", ""), 45, hit.get("key", ""))
                    rate_hits = rate_hits + 1 if str(last_err).startswith("http_429") else 0
                pending = [(m, t) for m, t in pending if t not in done]
                if rate_hits >= 3:
                    return "", last_err  # квота/лимит — быстрее отдать ответ своим движком
    finally:
        for _, task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*(t for _, t in pending), return_exceptions=True)
    return "", last_err


async def call_api(messages: list[dict[str, str]], max_tokens: int | None = None) -> tuple[str, str]:
    """Возвращает (текст ответа, ошибка). Ошибка — пустая строка при успехе.

    Берём **все** бесплатные модели всех провайдеров, каждый раз перемешиваем
    (`AI_ROTATE=1`) и запускаем наперегонки: кто первый ответил — тот и в ответе,
    остальные отменяются. Кто не ответил (429/таймаут/пустой ответ) — не мешает.
    """
    limit = max_tokens or _int_env("AI_MAX_TOKENS", 500)

    cands = candidates()
    if not cands:
        return "", "no_key"

    if rotate_on():
        random.shuffle(cands)
    # начнём с той, что отвечала в прошлый раз, но только если ротация выключена
    if not rotate_on() and _last_good["model"]:
        cands.sort(key=lambda c: c["model"] != _last_good["model"])
    return await _race(cands, messages, limit)


# ═════════════════ фильтр «не палимся» (страховка поверх промпта) ═══════════
# Модели иногда всё равно проговариваются («как ИИ я…», «меня создала OpenAI»).
# Такие предложения вырезаем, а если ничего не осталось — отвечаем как Гриша.
_LEAK_PATTERNS = [
    # компании-разработчики и названия моделей
    r"\b(openai|openrouter|anthropic|nvidia|deepseek|mistral\w*|groq|cohere|"
    r"llama|gpt-?[0-9]|gemini|claude|nemotron|chatgpt|copilot|qwen|gemma|glm|"
    r"gigachat|yandex|sber)\b",
    # «меня создали/обучили/запрограммировали»
    r"\bменя\b[^.!?]{0,40}\b(созда\w+|разработа\w+|обучи\w+|запрограммирова\w+|"
    r"вырасти\w+|слепи\w+)\b",
    r"\bя\b[^.!?]{0,20}\b(создан\w*|разработан\w*|обучен\w*|запрограммирован\w*)\b",
    # создатель / владелец / хозяин
    r"\bмой (создатель|разработчик|владелец|автор|хозяин)\b",
    r"\b(создатель|разработчик|владелец|хозяин)\b[^.!?]{0,15}\b(бота|проекта|чата)\b",
    # на чём обучен
    r"\bобучен\w* на\b",
]
_LEAK_RE = re.compile("|".join(_LEAK_PATTERNS), re.IGNORECASE)
LEAK_FALLBACK = "Гриша AI, бля. Кто меня слепил — не твоё собачье дело, понял?"


def clean_answer(text: str) -> str:
    """Вырезает предложения, где ИИ проговаривается о своей природе/создателях."""
    if not text:
        return text
    # только текст: никаких картинок и вложений
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"(?i)\b(вот (картинка|изображение|видео|файл)|я (нарисовал|сгенерировал))\b", "", text)
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    kept = [s for s in sentences if not _LEAK_RE.search(s)]
    out = " ".join(kept).strip()
    return out or LEAK_FALLBACK


# ═══════════════ свой движок ответов — работает БЕЗ ИИ вообще ═══════════════
# Данные и логика тем живут в grisha_style.py (60+ тем, 3 режима доброты).
# Здесь — только тонкая обвязка: быстрые ответы, кэш и совместимость.
_MATH_RE = re.compile(r"^[\d\s\.\+\-\*\/\(\)%,]+$")

# ── экономный режим: то, что не нужно спрашивать у ИИ ──
_FAST_INTENT_RE = [
    r"(монетк\w*|орёл|орел|решка)",
    r"\b(кубик|кости|дайс|d6|к6)\b",
    r"(сколько времени|который час)",
    r"(какой (сегодня )?день|какое (сегодня )?число|какая дата)",
    r"\b(спасибо|спс|пасиб|благодарю)\b",
    r"\b(пока|бай|до связи|спокойной ночи)\b",
]


def offline_reply(text: str, user_name: str = "", persona: str = "",
                  mood: str = "") -> str:
    """Ответ БЕЗ ИИ (делегирует в grisha_style): темы, шутки, факты, подколы по режиму."""
    return gs.reply(text, user_name, mood or gs.env_mood())


def local_reply(text: str, persona: str = "") -> str:
    """Старое имя движка (совместимость). Всегда возвращает ответ."""
    return offline_reply(text, "", persona)


def fast_intent(text: str, mood: str = "") -> str | None:
    """Ответ, который незачем гонять через ИИ: монетка, кубик, время, дата, математика."""
    low = (text or "").strip().lower()
    if not low:
        return None
    expr = (low.replace("сколько будет", "").replace("сколько", "")
               .replace("посчитай", "").replace("=", "").replace("?", "").strip())
    if _MATH_RE.match(expr) and any(ch.isdigit() for ch in expr):
        return offline_reply(text, mood=mood)
    for pattern in _FAST_INTENT_RE:
        if re.search(pattern, low):
            return offline_reply(text, mood=mood)
    return None


# квоты ИИ (дневные, на чат) живут в ai_limits.py — см. status/spend/buy


def fast_on() -> bool:
    return _env("AI_FAST_LOCAL", "1").lower() not in ("0", "false", "no", "off")


# ── кэш ответов ИИ: одинаковый вопрос в том же чате — без повторного запроса ──
_CACHE: dict[tuple[int, str], tuple[str, float]] = {}
CACHE_TTL = 21600   # 6 часов: одинаковые вопросы не тратят лимит
CACHE_MAX = 500


def _norm_q(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().strip())[:200]


def cache_get(chat_id: int, text: str) -> str:
    hit = _CACHE.get((chat_id, _norm_q(text)))
    if not hit:
        return ""
    answer, ts = hit
    if time.time() - ts > CACHE_TTL:
        _CACHE.pop((chat_id, _norm_q(text)), None)
        return ""
    return answer


def cache_put(chat_id: int, text: str, answer: str) -> None:
    if len(_CACHE) > CACHE_MAX:
        _CACHE.clear()
    _CACHE[(chat_id, _norm_q(text))] = (answer, time.time())


# ══════════════════════════ решение «отвечать или нет» ══════════════════
def _mentioned(message: Message, bot_id: int, bot_username: str) -> bool:
    text = (message.text or "").lower()
    if bot_username and f"@{bot_username.lower()}" in text:
        return True
    for ent in (message.entities or []):
        if ent.type == "mention":
            frag = (message.text or "")[ent.offset:ent.offset + ent.length].lower()
            if bot_username and frag == f"@{bot_username.lower()}":
                return True
        if ent.type == "text_mention" and getattr(ent.user, "id", 0) == bot_id:
            return True
    return False


def _is_reply_to_bot(message: Message, bot_id: int) -> bool:
    ref = message.reply_to_message
    return bool(ref and ref.from_user and ref.from_user.id == bot_id)


async def should_answer(message: Message, bot_id: int) -> bool:
    settings = await chat_settings(message.chat.id)
    mode = (settings.get("mode") or "mention").lower()
    if mode == "off":
        return False
    chat_kind = ck.type_str(message.chat.type)
    if chat_kind == "private":
        return mode in ("dm", "all", "mention")
    if mode == "dm":
        return False
    if mode == "all":
        return True
    return _mentioned(message, bot_id, _bot_username()) or _is_reply_to_bot(message, bot_id)


_username_cache: dict[str, Any] = {"value": "", "ts": 0.0}


def _bot_username() -> str:
    """@username бота (ставится один раз при старте через set_bot_username)."""
    return _username_cache["value"]


def set_bot_username(name: str) -> None:
    _username_cache["value"] = name or ""
    _username_cache["ts"] = time.time()


# ══════════════════════════ лимиты и расход ═════════════════════════════
_cooldown: dict[tuple[int, int], float] = {}


def cooldown_left(chat_id: int, user_id: int, seconds: int) -> int:
    last = _cooldown.get((chat_id, user_id), 0)
    left = int(seconds - (time.time() - last))
    return max(0, left)


async def daily_used(user_id: int) -> int:
    row = await ck.fetchone(
        "SELECT COUNT(*) AS n FROM ai_usage WHERE user_id=? AND created_at > ?",
        (user_id, ck.now() - 86400))
    return int((row or {}).get("n") or 0)


async def _log_use(chat_id: int, user_id: int, ok: bool) -> None:
    await ck.execute(
        "INSERT INTO ai_usage (chat_id, user_id, ok, created_at) VALUES (?,?,?,?)",
        (chat_id, user_id, 1 if ok else 0, ck.now()))


# ══════════════════════════ основной обработчик ══════════════════════════
def _build_messages(settings: dict, hist: list[dict], user_text: str, user_name: str) -> list[dict]:
    sys_parts = [system_prompt(settings.get("mood") or gs.env_mood(), settings.get("persona") or "")]
    sys_parts.append(f"Язык ответа: {settings.get('lang') or 'ru'}.")
    sys_parts.append(f"Длина ответа: не больше {int(settings.get('max_len') or 900)} символов.")
    sys_parts.append(f"Собеседник: {user_name}.")
    messages = [{"role": "system", "content": "\n".join(sys_parts)}]
    messages.extend(hist)
    messages.append({"role": "user", "content": user_text})
    return messages


def _split(text: str, limit: int = 3800) -> list[str]:
    text = text.strip()
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for para in text.split("\n"):
        if len(cur) + len(para) + 1 > limit:
            if cur:
                parts.append(cur)
            cur = para[:limit]
        else:
            cur = f"{cur}\n{para}" if cur else para
    if cur:
        parts.append(cur)
    return parts[:3]


async def answer_with_ai(message: Message, bot: Bot, settings: dict) -> None:
    chat_id = message.chat.id
    user = message.from_user
    text = (message.text or message.caption or "").strip()
    if not text or text.startswith("/"):
        return

    cd = int(settings.get("cooldown") or 6)
    left = cooldown_left(chat_id, user.id, cd)
    if left:
        return  # тихо ждём, чтобы не спамить

    limit = _int_env("AI_DAILY_LIMIT", 300)
    used = await daily_used(user.id)
    if used >= limit:
        if used == limit:
            await ck.send_safe(bot, chat_id, "⏳ На сегодня лимит ИИ-ответов исчерпан. "
                                             "Продолжим завтра.")
        return

    # 1) бесплатные ответы (монетка/кубик/время/дата/математика) — ИИ не дёргаем вовсе
    if fast_on():
        quick = fast_intent(text, settings.get("mood") or gs.env_mood())
        if quick:
            quick = clean_answer(quick)
            await ck.send_safe(bot, chat_id, html.escape(quick))
            await remember(chat_id, user.id, "user", text)
            await remember(chat_id, 0, "assistant", quick)
            return

    # 2) кэш: такой же вопрос в этом чате уже задавали — не тратим лимит
    cached = cache_get(chat_id, text)
    if cached:
        await ck.send_safe(bot, chat_id, html.escape(cached))
        return

    _cooldown[(chat_id, user.id)] = time.time()
    try:
        await bot.send_chat_action(chat_id, "typing")
    except Exception:  # noqa: BLE001
        pass

    started = time.time()
    answer, err = "", ""
    from_ai = False
    master_on = await ai_config.flag("ai_enabled")
    chat_on = bool(int(settings.get("ai_on", 1) or 0))
    quota_ok = await lim.spend(chat_id) if (master_on and chat_on) else False
    if configured() and quota_ok:
        hist = await history(chat_id)
        answer, err = await call_api(_build_messages(settings, hist, text, user.full_name))
        if answer and not gs.is_russian(answer):
            # модель съехала на английский — один повтор с жёстким требованием русского
            log.info("AI ответила не по-русски, прошу заново")
            retry = _build_messages(settings, hist, text, user.full_name)
            retry.append({"role": "system", "content": "Повтори ответ ТОЛЬКО на русском языке, "
                                                       "русскими буквами. Без английского."})
            answer2, _ = await call_api(retry)
            answer = answer2 if gs.is_russian(answer2) else ""
        if answer and (settings.get("mood") or gs.env_mood()) == "hard":
            answer = gs.enforce_hard(answer)  # мат гарантирован, даже если модель поскромничала
        from_ai = bool(answer)
    exhausted = not quota_ok
    if not answer:
        # ИИ молчит (нет ключа / квота / сбой) — отвечаем своим движком, но ВСЕГДА отвечаем
        answer = offline_reply(text, user.full_name, settings.get("persona") or "",
                               settings.get("mood") or gs.env_mood())
    if not answer:
        if err in ("timeout", "network"):
            await ck.send_safe(bot, chat_id, "Бля, связь с моей башкой пропала 🌐 Спроси ещё раз через минуту.")
        elif err.startswith("http_429"):
            await ck.send_safe(bot, chat_id, "Погоди, я щас перегружен, как сервер в час пик ⏳ Давай через минуту.")
        elif err.startswith("http_5"):
            await ck.send_safe(bot, chat_id, "Чёт у меня там всё легло 😅 Спроси чуть позже.")
        else:
            await ck.send_safe(bot, chat_id, "Не догнал мысль, бро 🤔 Переформулируй по-другому.")
        await _log_use(chat_id, user.id, False)
        return

    answer = clean_answer(answer)
    if configured():
        cache_put(chat_id, text, answer)
    max_len = int(settings.get("max_len") or 900)
    answer = answer[: max(max_len, 200)]
    for chunk in _split(answer):
        try:
            await bot.send_message(chat_id, html.escape(chunk), parse_mode=None,
                                   reply_to_message_id=message.message_id,
                                   allow_sending_without_reply=True)
        except Exception:  # noqa: BLE001
            await ck.send_safe(bot, chat_id, html.escape(chunk))

    await remember(chat_id, user.id, "user", text)
    await remember(chat_id, 0, "assistant", answer)
    await _log_use(chat_id, user.id, True)

    if exhausted and await lim.need_offer(chat_id):
        await lim.mark_offer(chat_id)
        st = await lim.status(chat_id)
        kb = Kb(inline_keyboard=[
            [Btn(text=f"💳 Купить {st['pack_size']} запросов — {st['pack_price']} ₽",
                 callback_data=f"ai:buy:{chat_id}")],
            [Btn(text="🆓 Продолжить без ИИ", callback_data=f"ai:free:{chat_id}"),
             Btn(text="💰 Баланс", callback_data="wal:topup")],
        ])
        await ck.send_safe(bot, chat_id, await lim.offer_text(chat_id, st), kb)
    try:
        await ck.insert("ai_log", chat_id=chat_id, user_id=user.id,
                        question=text[:500], answer=answer[:1000],
                        model=model_name() if from_ai else "local",
                        ms=int((time.time() - started) * 1000), created_at=ck.now())
    except Exception:  # noqa: BLE001
        pass


# этот роутер подключается ПОСЛЕДНИМ из обычных: он ловит «всё остальное»
router_any = Router(name="ai_chat_any")


@router_any.channel_post(F.text)
async def on_channel_post(message: Message, bot: Bot):
    """Посты в каналах: Гриша тоже отвечает, и квота канала расходуется так же."""
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return
    chat_id = message.chat.id
    settings = await chat_settings(chat_id)
    if (settings.get("mode") or "mention").lower() == "off":
        return
    if not await ai_config.flag("ai_enabled") or not int(settings.get("ai_on", 1) or 0):
        reply = offline_reply(text, message.chat.title or "канал", settings.get("persona") or "",
                              settings.get("mood") or gs.env_mood())
        return await ck.send_safe(bot, chat_id, html.escape(clean_answer(reply)))
    if not await lim.spend(chat_id):
        reply = offline_reply(text, message.chat.title or "канал", settings.get("persona") or "",
                              settings.get("mood") or gs.env_mood())
        return await ck.send_safe(bot, chat_id, html.escape(clean_answer(reply)))
    hist = await history(chat_id)
    answer, _err = await call_api(_build_messages(settings, hist, text, message.chat.title or "канал"))
    if answer and not gs.is_russian(answer):
        answer = ""
    if not answer:
        answer = offline_reply(text, message.chat.title or "канал", settings.get("persona") or "",
                               settings.get("mood") or gs.env_mood())
    else:
        answer = clean_answer(answer)
        if (settings.get("mood") or gs.env_mood()) in ("hard", gs.EXTREME):
            answer = gs.enforce_hard(answer)
        await remember(chat_id, 0, "user", text)
        await remember(chat_id, 0, "assistant", answer)
    await ck.send_safe(bot, chat_id, html.escape(answer[: int(settings.get("max_len") or 900)]))


@router_any.message(F.text | F.caption)
async def on_any_message(message: Message, bot: Bot):
    if not message.from_user or message.from_user.is_bot:
        return
    if (message.text or "").startswith("/"):
        return
    if not await should_answer(message, bot.id):
        return
    settings = await chat_settings(message.chat.id)
    await answer_with_ai(message, bot, settings)


# ══════════════════════════════ панель /ai ══════════════════════════════
def _quota_line(st: dict) -> str:
    if st["unlimited"]:
        return f"♾ ИИ-запросы: без лимита · потрачено сегодня {st['used']}"
    return (f"🎫 ИИ-запросы: осталось <b>{st['left']}</b> "
            f"(дн. квота {st['left_daily']} + докуплено {st['extra']})")


LIMIT_CYCLE = [50, 100, 150, 300, 0, -1]  # 0 = без лимита, -1 = как у всех


def _limit_label(daily: int, source: str = "") -> str:
    if daily == 0:
        return "♾ без лимита"
    if daily < 0:
        return "как у всех"
    return f"{daily} в день"


def _panel_kb(chat_id: int, s: dict) -> Kb:
    mode = (s.get("mode") or "mention").lower()
    mood = (s.get("mood") or gs.env_mood()).lower()
    ai_on = bool(int(s.get("ai_on", 1) or 0))
    rows = []
    if s.get("_can_toggle"):
        rows.append([Btn(text=f"🔌 ИИ: {'включён' if ai_on else 'только локальный'}",
                         callback_data=f"ai:on:{chat_id}:{0 if ai_on else 1}")])
    if s.get("_can_mode"):
        rows.append([Btn(text=f"Режим: {MODES.get(mode, mode)}", callback_data=f"ai:m:{chat_id}")])
    if s.get("_can_mood"):
        rows.append([Btn(text=f"Доброта: {gs.MOODS.get(mood, mood)}", callback_data=f"ai:md:{chat_id}:{mood}")])
        mood_btns = [Btn(text=("• " if k == mood else "") + f"{gs.MOODS[k].split(' ')[0]} {gs.MOODS[k].split(' ', 1)[1]}",
                        callback_data=f"ai:md:{chat_id}:{k}") for k in gs.MOOD_ORDER]
        rows.append(mood_btns[:2])
        rows.append(mood_btns[2:])
    if s.get("_can_limit"):
        rows.append([Btn(text=f"🎫 Лимит чата: {_limit_label(int(s.get('_daily') or 0))}",
                         callback_data=f"ai:lim:{chat_id}")])
    rows.append([Btn(text=f"💳 Докупить {s.get('_pack_size') or 100} за {s.get('_pack_price') or 99} ₽",
                     callback_data=f"ai:buy:{chat_id}")])
    rows.append([Btn(text="🎭 Персона", callback_data=f"ai:p:{chat_id}"),
                 Btn(text="🌐 Язык", callback_data=f"ai:l:{chat_id}")])
    rows.append([Btn(text="📏 Длина ответа", callback_data=f"ai:n:{chat_id}"),
                 Btn(text="⏱ Кулдаун", callback_data=f"ai:c:{chat_id}")])
    rows.append([Btn(text="🧹 Забыть контекст", callback_data=f"ai:reset:{chat_id}"),
                 Btn(text="🧪 Проверить", callback_data=f"ai:test:{chat_id}")])
    if s.get("_is_owner"):
        rows.append([Btn(text="⚙️ Центр управления ИИ", callback_data="aia:main")])
    return Kb(inline_keyboard=rows)


async def _panel(chat_id: int, s: dict, is_admin: bool = True,
                 user_id: int = 0) -> tuple[str, Kb]:
    """Текст + кнопки панели: остаток квоты, права и цены подтягиваются здесь."""
    st = await lim.status(chat_id)
    is_owner = user_id == config.OWNER_ID
    allow_mood = await ai_config.flag("chats_can_mood")
    allow_limit = await ai_config.flag("chats_can_limit")
    allow_toggle = await ai_config.flag("chats_can_toggle")
    allow_mode = await ai_config.flag("chats_can_mode")
    rich = dict(s, _quota=_quota_line(st), _daily=st["daily"], _pack_size=st["pack_size"],
                _pack_price=st["pack_price"], _is_owner=is_owner,
                _can_mood=is_owner or (is_admin and allow_mood),
                _can_limit=is_owner or (is_admin and allow_limit),
                _can_toggle=is_owner or (is_admin and allow_toggle),
                _can_mode=is_owner or (is_admin and allow_mode))
    return _panel_text(rich), _panel_kb(chat_id, rich)


def _panel_text(s: dict) -> str:
    mode = (s.get("mode") or "mention").lower()
    state = "🟢 подключён" if configured() else "🟡 упрощённый режим (нет ключа)"
    persona = esc(s.get("persona") or "по умолчанию")
    return (
        "🤖 <b>ИИ-собеседник</b>\n\n"
        f"Статус: {state}\n"
        + (f"Модель: <code>{esc(model_name())}</code>\n" if s.get("_is_owner")
           else "ИИ: <b>Гриша AI</b> — собственный, наш\n")
        + f"Режим в этом чате: <b>{MODES.get(mode, mode)}</b>\n"
        f"ИИ: <b>{'включён' if int(s.get('ai_on', 1) or 0) else 'выключен — только свой движок'}</b>\n"
        f"Доброта: <b>{gs.MOODS.get((s.get('mood') or gs.env_mood()).lower(), '—')}</b>\n"
        f"{s.get('_quota') or ''}\n"
        f"Персона: {persona}\n"
        f"Язык: {esc(s.get('lang') or 'ru')} · Длина: {int(s.get('max_len') or 900)} симв. · "
        f"Кулдаун: {int(s.get('cooldown') or 6)} c\n\n"
        "Режимы: <b>по обращению</b> — отвечает, когда позовёшь по @ или ответишь на его "
        "сообщение; <b>на всё в группе</b> — вступает в любой разговор; "
        "<b>на всё в личке</b> — личные диалоги.\n\n"
        "Доброта: <b>😇 Добрый</b> — вежливо и без мата; <b>🙂 Средний</b> — может выругаться; "
        "<b>💀 Хардкор</b> — матерится и обзывает; "
        "<b>🔥 Супер хардкор</b> — мат в каждой фразе, родня и всё подряд."
    )


@router.message(ck.cmd("ai"))
async def cmd_ai(message: Message, state: FSMContext):
    chat_id = message.chat.id
    is_pm = ck.type_str(message.chat.type) == "private"
    if not is_pm and not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает админ чата (или напиши мне в личку).")
    await state.clear()
    s = await chat_settings(chat_id)
    _text, _kb = await _panel(chat_id, s, True, message.from_user.id)
    await message.answer(_text, reply_markup=_kb)


@router.callback_query(F.data.startswith("ai:"))
async def cb_ai(cq: CallbackQuery, state: FSMContext, bot: Bot):
    parts = cq.data.split(":")
    what, chat_id = parts[1], int(parts[2])
    is_pm = ck.type_str(cq.message.chat.type) == "private"
    # докупка и «работай локально» доступны любому участнику, остальное — админу чата
    if what not in ("buy", "free") and not is_pm and not await ck.is_chat_admin(
            bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    s = await chat_settings(chat_id)

    if what == "m":
        if not (cq.from_user.id == config.OWNER_ID or await ai_config.flag("chats_can_mode")):
            return await ck.safe_answer(cq, "⛔ Режим ответов задаёт владелец", True)
        nxt = MODES_CYCLE[(MODES_CYCLE.index((s.get("mode") or "mention").lower())
                           + 1) % len(MODES_CYCLE)]
        await _save_setting(chat_id, mode=nxt)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(cq, f"Режим: {MODES[nxt]}", True)
    if what == "on":
        if not (cq.from_user.id == config.OWNER_ID or await ai_config.flag("chats_can_toggle")):
            return await ck.safe_answer(cq, "⛔ Включает и выключает ИИ владелец", True)
        value = int(parts[3]) if len(parts) > 3 else 0
        await _save_setting(chat_id, ai_on=1 if value else 0)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(
            cq, "🔌 ИИ включён" if value else "💤 ИИ выключен — отвечаю своим движком", True)
    if what == "lim":
        if not (cq.from_user.id == config.OWNER_ID or await ai_config.flag("chats_can_limit")):
            return await ck.safe_answer(cq, "⛔ Лимит меняет владелец", True)
        st = await lim.status(chat_id)
        cur = st["daily"] if st["source"] > "global" else -1
        try:
            idx = LIMIT_CYCLE.index(int(cur))
        except ValueError:
            idx = -1
        nxt = LIMIT_CYCLE[(idx + 1) % len(LIMIT_CYCLE)]
        await lim.set_daily(nxt, chat_id if nxt < 0 else chat_id)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(cq, f"🎫 Лимит: {_limit_label(nxt)}", True)
    if what == "buy":
        ok, msg = await lim.buy(chat_id, cq.from_user.id)
        if ok:
            st = await lim.status(chat_id)
            await ck.safe_answer(cq, "✅ Оплачено, запросы начислены", True)
            return await ck.safe_edit(cq.message, f"{msg}\n\n{_quota_line(st)}",
                                      _panel_kb(chat_id, dict(await chat_settings(chat_id),
                                                              _is_owner=True, _can_mood=True,
                                                              _can_limit=True, _can_toggle=True)))
        await ck.safe_answer(cq, "Не хватает денег на балансе", True)
        return await cq.message.answer(
            msg, reply_markup=Kb(inline_keyboard=[[
                Btn(text="➕ Пополнить баланс", callback_data="wal:topup"),
                Btn(text="💎 Пакеты доната", callback_data="menu:donate")]]))
    if what == "free":
        await ck.safe_edit(cq.message, "🆓 Ок, дальше отвечаю своим движком — быстро и без лимитов.\n"
                                       "ИИ вернётся завтра или после докупки: /aibuy")
        return await ck.safe_answer(cq, "Работаю на локальном движке", True)
    if what == "md":
        if not (cq.from_user.id == config.OWNER_ID or await ai_config.flag("chats_can_mood")):
            return await ck.safe_answer(cq, "⛔ Доброту выбирает владелец", True)
        mood = parts[3] if len(parts) > 3 else ""
        if mood not in gs.MOODS:
            mood = gs.MOOD_ORDER[(gs.MOOD_ORDER.index((s.get("mood") or gs.env_mood()).lower())
                                   + 1) % len(gs.MOOD_ORDER)]
        await _save_setting(chat_id, mood=mood)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(cq, f"Доброта: {gs.MOODS[mood]}", True)
    if what == "l":
        nxt = {"ru": "en", "en": "uk", "uk": "ru"}.get((s.get("lang") or "ru"), "ru")
        await _save_setting(chat_id, lang=nxt)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(cq, f"Язык: {nxt}", True)
    if what == "n":
        nxt = {900: 400, 400: 1600, 1600: 900}.get(int(s.get("max_len") or 900), 900)
        await _save_setting(chat_id, max_len=nxt)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(cq, f"Длина: {nxt}", True)
    if what == "c":
        nxt = {3: 6, 6: 12, 12: 0, 0: 3}.get(int(s.get("cooldown") or 6), 6)
        await _save_setting(chat_id, cooldown=nxt)
        s = await chat_settings(chat_id)
        await ck.safe_edit(cq.message, *(await _panel(chat_id, s, True, cq.from_user.id)))
        return await ck.safe_answer(cq, f"Кулдаун: {nxt} c", True)
    if what == "p":
        await state.set_state(AISettings.persona)
        await state.update_data(chat_id=chat_id)
        await ck.safe_answer(cq)
        return await cq.message.answer(
            "🎭 Пришли описание характера, например:\n"
            "<i>Отвечай дерзко, как старший брат-геймер, используй сленг, шути про катки.</i>\n"
            "Отправь «-», чтобы вернуть обычный стиль.")
    if what == "reset":
        await clear_memory(chat_id)
        return await ck.safe_answer(cq, "🧹 Контекст забыт", True)
    if what == "test":
        await ck.safe_answer(cq, "🧪 Проверяю…")
        if not configured():
            return await cq.message.answer(
                "🟡 Ключ не задан — работаю в упрощённом режиме.\n"
                "Добавь <code>AI_API_KEY</code> в переменные Render, и я начну думать по-настоящему.")
        text, err = await call_api([
            {"role": "system", "content": system_prompt()},
            {"role": "user", "content": "Ответь одним предложением: ты на связи?"},
        ], max_tokens=60)
        if text:
            return await cq.message.answer(f"✅ ИИ ответил: {esc(text[:300])}")
        return await cq.message.answer(f"⚠️ Ошибка: <code>{esc(err)}</code>")


@router.message(AISettings.persona)
async def ai_persona(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = int(data.get("chat_id") or message.chat.id)
    persona = "" if (message.text or "").strip() == "-" else (message.text or "").strip()[:600]
    await _save_setting(chat_id, persona=persona)
    await state.clear()
    await message.answer("✅ Персона сохранена." if persona else "✅ Персона сброшена.")


@router.message(ck.cmd("mood"))
async def cmd_mood(message: Message):
    """Быстрое переключение доброты: /mood good|medium|hard"""
    arg = (message.text or "").partition(" ")[2].strip().lower()
    chat_id = message.chat.id
    if arg and arg in gs.MOODS:
        await _save_setting(chat_id, mood=arg)
        return await message.answer(f"Режим доброты: <b>{gs.MOODS[arg]}</b>")
    s = await chat_settings(chat_id)
    cur = s.get("mood") or gs.env_mood()
    await message.answer(
        f"Сейчас: <b>{gs.MOODS.get(cur, cur)}</b>\n\n"
        "Выбери режим кнопкой или командой:\n"
        "• <code>/mood good</code> — 😇 добрый: вежливо, без мата\n"
        "• <code>/mood medium</code> — 🙂 средний: может выругаться\n"
        "• <code>/mood hard</code> — 💀 хардкор: полная свобода речи",
        reply_markup=Kb(inline_keyboard=[[
            Btn(text="😇 Добрый", callback_data=f"ai:md:{chat_id}:good"),
            Btn(text="🙂 Средний", callback_data=f"ai:md:{chat_id}:medium"),
            Btn(text="💀 Хардкор", callback_data=f"ai:md:{chat_id}:hard"),
        ]]))


@router.message(ck.cmd("aiask"))
async def cmd_aiask(message: Message, state: FSMContext):
    """Прямой вопрос ИИ: /aiask как приготовить пасту"""
    question = (message.text or "").partition(" ")[2].strip()
    if not question:
        await state.set_state(AISettings.ask)
        return await message.answer("🤖 Напиши вопрос одним сообщением.")
    await _answer_question(message, question)


@router.message(AISettings.ask)
async def ai_ask_state(message: Message, state: FSMContext):
    await state.clear()
    await _answer_question(message, (message.text or "").strip())


async def _answer_question(message: Message, question: str) -> None:
    settings = await chat_settings(message.chat.id)
    chat_id = message.chat.id
    text, err = "", ""
    master_on = await ai_config.flag("ai_enabled")
    chat_on = bool(int(settings.get("ai_on", 1) or 0))
    quota_ok = bool(master_on and chat_on) and await lim.spend(chat_id)
    if configured() and quota_ok:
        hist = await history(chat_id)
        text, err = await call_api(_build_messages(settings, hist, question, message.from_user.full_name))
        if text and not gs.is_russian(text):
            text = ""
        if text and (settings.get("mood") or gs.env_mood()) in ("hard", gs.EXTREME):
            text = gs.enforce_hard(text)
    if not text:
        text = offline_reply(question, message.from_user.full_name,
                             settings.get("persona") or "",
                             settings.get("mood") or gs.env_mood())
        if not quota_ok and await lim.need_offer(chat_id):
            await lim.mark_offer(chat_id)
            st = await lim.status(chat_id)
            await message.answer("💀 Дневной лимит ИИ в этом чате закончился — "
                                 "отвечаю своим движком (бесплатно).",
                                 reply_markup=Kb(inline_keyboard=[[
                                     Btn(text=f"💳 Купить {st['pack_size']} за {st['pack_price']} ₽",
                                         callback_data=f"ai:buy:{chat_id}")]]))
    text = clean_answer(text)
    await remember(message.chat.id, message.from_user.id, "user", question)
    await remember(message.chat.id, 0, "assistant", text)
    for chunk in _split(text[: int(settings.get("max_len") or 900)]):
        await message.answer(html.escape(chunk), parse_mode=None)


# ══════════════════════════ статистика для владельца ═════════════════════
@router.message(ck.cmd("ailimit"))
async def cmd_ailimit(message: Message):
    """Владелец выдаёт дневной лимит ИИ: /ailimit 200 · /ailimit -100123 50 · /ailimit 0 (без лимита)"""
    if message.from_user.id != config.OWNER_ID:
        return
    args = (message.text or "").split()[1:]
    cur = await lim.status(message.chat.id)
    g_daily, g_src = await lim.daily_for(None)
    if not args:
        g_row = await lim.status(None)
        return await message.answer(
            "🎫 <b>Лимиты ИИ</b>\n\n"
            f"Общий дневной лимит: <b>{g_daily if g_daily else 'без лимита'}</b> "
            f"(источник: {g_src})\n"
            f"Потрачено сегодня всего: <b>{g_row['used']}</b> · докуплено: <b>{g_row['extra']}</b>\n"
            f"Этот чат: лимит <b>{cur['daily'] or '∞'}</b>, осталось <b>{cur['left']}</b>, "
            f"докуплено <b>{cur['extra']}</b>\n\n"
            "Как выдавать:\n"
            "• <code>/ailimit 200</code> — всем по 200 в день\n"
            "• <code>/ailimit 0</code> — без лимита\n"
            "• <code>/ailimit -1001234567 50</code> — лимит конкретному чату\n"
            "• <code>/ailimit -1001234567 -1</code> — вернуть общий лимит\n"
            "• <code>/aigrant 100</code> — +100 запросов этому чату (сверх лимита)\n"
            "• <code>/aigrant -1001234567 500</code> — подарить запросы чату\n"
            f"• Пакет на продажу: <b>{await lim.pack_text()}</b> "
            "(меняется в центре ИИ или env AI_PACK_SIZE / AI_PACK_PRICE)")

    try:
        nums = [int(a) for a in args]
    except ValueError:
        return await message.answer("Нужны числа: /ailimit 200 или /ailimit -100123 50")

    if len(nums) == 1:
        await lim.set_daily(nums[0], None)
        shown = "без лимита" if nums[0] == 0 else ("как в env" if nums[0] < 0 else f"{nums[0]} в день")
        return await message.answer(f"✅ Общий дневной лимит ИИ: <b>{shown}</b>")

    chat_id, value = nums[0], nums[1]
    await lim.set_daily(value, chat_id)
    shown = "без лимита" if value == 0 else ("как общий" if value < 0 else f"{value} в день")
    return await message.answer(f"✅ Чат <code>{chat_id}</code>: лимит <b>{shown}</b>")


@router.message(ck.cmd("aigrant"))
async def cmd_aigrant(message: Message):
    """Владелец дарит ИИ-запросы: /aigrant 100 или /aigrant -100123 500"""
    if message.from_user.id != config.OWNER_ID:
        return
    args = (message.text or "").split()[1:]
    if not args:
        return await message.answer("Формат: /aigrant 100 (этому чату) или /aigrant -100123 500")
    try:
        if len(args) == 1:
            chat_id, amount = message.chat.id, int(args[0])
        else:
            chat_id, amount = int(args[0]), int(args[1])
    except ValueError:
        return await message.answer("Нужны числа: /aigrant 100")
    left = await lim.add_extra(chat_id, amount)
    await message.answer(
        f"🎁 Чату <code>{chat_id}</code> начислено <b>{amount:+d}</b> запросов.\n"
        f"Докупленный запас: <b>{left}</b> (не сгорает при смене дня).")


@router.message(ck.cmd("aibuy"))
async def cmd_aibuy(message: Message):
    """Купить пакет ИИ-запросов за реальные ₽ (с баланса-кошелька)."""
    chat_id = message.chat.id
    st = await lim.status(chat_id)
    ok, text = await lim.buy(chat_id, message.from_user.id)
    kb = None if ok else Kb(inline_keyboard=[[
        Btn(text="➕ Пополнить баланс", callback_data="wal:topup")]])
    if ok:
        return await message.answer(f"{text}\n\n{_quota_line(await lim.status(chat_id))}")
    await message.answer(
        f"🎫 <b>Пакет ИИ-запросов</b>\n\n"
        f"Цена: <b>{await lim.pack_text()}</b>\n"
        f"Сейчас в чате: осталось <b>{st['left']}</b> (докуплено {st['extra']})\n\n{text}",
        reply_markup=kb)


@router.message(ck.cmd("aistats"))
async def cmd_aistats(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    day = await ck.fetchone(
        "SELECT COUNT(*) AS n, COALESCE(SUM(ok),0) AS ok FROM ai_usage WHERE created_at > ?",
        (ck.now() - 86400,))
    top = await ck.fetchall(
        "SELECT user_id, COUNT(*) AS n FROM ai_usage WHERE created_at > ? "
        "GROUP BY user_id ORDER BY n DESC LIMIT 5", (ck.now() - 86400,))
    last = await ck.fetchall("SELECT * FROM ai_log ORDER BY id DESC LIMIT 3")
    lines = ["🤖 <b>Статистика ИИ</b>\n",
             f"Ключ: {'✅ есть' if api_key() else '❌ нет'} · Модель: <code>{esc(model_name())}</code>",
             f"За сутки запросов: <b>{day['n']}</b> (успешных {day['ok']})\n"]
    if top:
        lines.append("<b>Активные пользователи</b>")
        for t in top:
            lines.append(f"• <code>{t['user_id']}</code> — {t['n']}")
    if last:
        lines.append("\n<b>Последние вопросы</b>")
        for r in last:
            lines.append(f"• {esc(ck.short(r['question'], 60))}")
    await message.answer("\n".join(lines))


@router.message(ck.cmd("aiprovider"))
async def cmd_aiprovider(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    await message.answer(
        "🔌 <b>Подключение ИИ</b>\n\n"
        "Нужны три переменные в Render → Environment:\n"
        "<code>AI_API_KEY</code> — ключ провайдера\n"
        "<code>AI_BASE_URL</code> — адрес API\n"
        "<code>AI_MODEL</code> — имя модели\n\n"
        "<b>Бесплатные варианты</b>\n"
        "• <b>Groq</b> (быстро, есть free-лимиты): base <code>https://api.groq.com/openai/v1</code>, "
        "модель <code>llama-3.3-70b-versatile</code>\n"
        "• <b>OpenRouter</b> (есть free-модели): base <code>https://openrouter.ai/api/v1</code>, "
        "модель <code>particle-ai/particle-1:free</code>\n"
        "• <b>DeepSeek</b>: base <code>https://api.deepseek.com/v1</code>, модель <code>deepseek-chat</code>\n"
        "• <b>OpenAI</b>: base <code>https://api.openai.com/v1</code>, модель <code>gpt-4o-mini</code>\n\n"
        "<b>Несколько моделей сразу</b>\n"
        "В <code>AI_MODEL</code> можно перечислить модели через запятую — бот возьмёт первую "
        "живую: <code>particle-ai/particle-1:free,google/gemma-4-31b-it:free,~z-ai/glm-latest:free</code>\n\n"
        "Сейчас: " + ("🟢 ключ есть" if api_key() else "🟡 ключа нет — упрощённый режим") +
        f" · <code>{esc(model_name())}</code> (в цепочке {len(model_list())})",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text="🧪 Проверить связь", callback_data=f"ai:test:{config.OWNER_ID}")],
        ]),
    )


__all__ = ["gs", "router", "router_any", "answer_with_ai", "local_reply", "should_answer",
           "chat_settings", "history", "clear_memory", "remember", "call_api",
           "set_bot_username", "configured", "daily_used", "cooldown_left",
           "clean_answer", "model_list", "model_name"]
