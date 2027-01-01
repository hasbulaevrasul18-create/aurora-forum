"""v19 · Модуль 2 — защита (идеи 5–9).

5. `/gate`   — автоприём заявок в закрытый чат: капча-кнопка + вопрос.
6. Антифрод — рейд по одной инвайт-ссылке: считаем входы, ссылку отзываем, алерт.
7. `/night`  — тихий час: ночью бот чистит всё, кроме админов.
8. Умный антиспам — эмодзи-мусор, повторы, скам-фразы (включается по кнопке).
9. `/rep`    — репутация и варны с кнопками, авто-мут и авто-бан по порогам.

Модуль ничего не переписывает: свои таблицы, свои роутеры, свой middleware.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import re
import time
from typing import Any

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ChatJoinRequest,
    ChatPermissions,
    InlineKeyboardButton as Btn,
    InlineKeyboardMarkup as Kb,
    Message,
)

import chatkit as ck
import config
from utils import esc, mention

log = logging.getLogger("aurelian.guard19")
router = Router(name="guard_plus_v19")
# в этот роутер попадает «ловящий всё» обработчик — подключать его в main ПОСЛЕДНИМ
router_last = Router(name="guard_plus_v19_last")


class GateFSM(StatesGroup):
    question = State()

SCAM_PATTERNS = [
    r"заработ\w*\s+(от|на)\s*\d+", r"инвест\w*\s+\d+\s*%", r"крипт\w* (раздач|бонус)",
    r"casino|казино\s+онлайн", r"ставк\w+ на\s+спорт\s*—", r"перейди\s+по\s+ссылке\s+и\s+получи",
    r"free\s+crypto", r"airdrop\s+claim", r"\bпирамид", r"гарантированн\w+ доход",
]
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002190-\U000021FF]+"
)

DEFAULT_SMART = {"enabled": 1, "emoji_limit": 25, "repeat_limit": 3, "action": "delete"}


# ════════════════════════════ 5. gate — заявки ══════════════════════════
async def _gate_row(chat_id: int) -> dict[str, Any]:
    row = await ck.fetchone("SELECT * FROM gate_settings WHERE chat_id=?", (chat_id,))
    return dict(row) if row else {"chat_id": chat_id, "enabled": 0, "mode": "captcha",
                                  "question": "", "answer": "", "timeout": 300, "auto_decline": 1}


@router.message(ck.cmd("gate"))
async def cmd_gate(message: Message, state: FSMContext):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает админ чата.")
    g = await _gate_row(chat_id)
    await state.clear()
    text = (
        "🚪 <b>Автоприём заявок</b>\n\n"
        f"Режим: <b>{'включён' if g['enabled'] else 'выключен'}</b>\n"
        f"Проверка: {'капча-кнопка' if g['mode'] == 'captcha' else 'вопрос'}\n"
        + (f"Вопрос: «{esc(g['question'])}»\n" if g['mode'] == 'question' else "")
        + f"Время на ответ: {int(g['timeout']) // 60} мин\n\n"
        "Бот должен быть админом чата с правом «приглашать участников»."
    )
    kb = Kb(inline_keyboard=[
        [Btn(text=f"{'✅' if g['enabled'] else '❌'} Включить приём", callback_data=f"gp19:g:t:{chat_id}")],
        [Btn(text="🔘 Капча-кнопка", callback_data=f"gp19:g:m:{chat_id}:captcha"),
         Btn(text="❓ Вопрос", callback_data=f"gp19:g:m:{chat_id}:question")],
        [Btn(text="✍️ Задать вопрос/ответ", callback_data=f"gp19:g:q:{chat_id}")],
    ])
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("gp19:g:t:"))
async def cb_gate_toggle(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[3])
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    g = await _gate_row(chat_id)
    new = 0 if g["enabled"] else 1
    await ck.execute(
        "INSERT INTO gate_settings (chat_id, enabled, created_at) VALUES (?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET enabled=excluded.enabled",
        (chat_id, new, ck.now()),
    )
    await ck.safe_answer(cq, "🚪 Приём заявок: " + ("включён" if new else "выключен"), True)


@router.callback_query(F.data.startswith("gp19:g:m:"))
async def cb_gate_mode(cq: CallbackQuery):
    _, _, _, _, chat_id, mode = cq.data.split(":")
    chat_id = int(chat_id)
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    await ck.execute(
        "INSERT INTO gate_settings (chat_id, mode, created_at) VALUES (?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET mode=excluded.mode",
        (chat_id, mode, ck.now()),
    )
    await ck.safe_answer(cq, f"Режим: {'капча-кнопка' if mode == 'captcha' else 'вопрос'}", True)


@router.callback_query(F.data.startswith("gp19:g:q:"))
async def cb_gate_question(cq: CallbackQuery, state: FSMContext):
    chat_id = int(cq.data.split(":")[3])
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    await state.set_state(GateFSM.question)
    await state.update_data(chat_id=chat_id)
    await ck.safe_answer(cq)
    await cq.message.answer("Пришли вопрос и ответ через <b>|</b>\nПример: <code>Столица РФ?|Москва</code>")


@router.message(GateFSM.question)
async def msg_gate_question(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data.get("chat_id"):
        return
    question, _, answer = (message.text or "").partition("|")
    if not answer:
        return await message.answer("Нужно два значения через <b>|</b>. Пример: <code>Столица РФ?|Москва</code>")
    await ck.execute(
        "INSERT INTO gate_settings (chat_id, mode, question, answer, created_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET mode='question', question=excluded.question, "
        "answer=excluded.answer",
        (int(data["chat_id"]), "question", question.strip(), answer.strip(), ck.now()),
    )
    await state.clear()
    await message.answer("✅ Вопрос сохранён. Заявки будут проверяться по нему.")


@router.chat_join_request()
async def on_join_request(req: ChatJoinRequest, bot: Bot):
    chat_id, user = req.chat.id, req.from_user
    # ── антифрод по ссылке (п.6) ──
    await _track_invite(bot, chat_id, req.invite_link.invite_link if req.invite_link else "")
    g = await _gate_row(chat_id)
    if not g["enabled"]:
        return
    await ck.execute(
        "INSERT INTO gate_pending (chat_id, user_id, until_ts, status) VALUES (?,?,?,'pending') "
        "ON CONFLICT(chat_id, user_id) DO UPDATE SET until_ts=excluded.until_ts, status='pending'",
        (chat_id, user.id, ck.now() + int(g["timeout"])),
    )
    title = esc(req.chat.title or "чат")
    if g["mode"] == "question" and g["question"]:
        try:
            await bot.send_message(
                user.id,
                f"🚪 Заявка в <b>{title}</b>\n\nОтветь на вопрос:\n<b>{esc(g['question'])}</b>",
            )
        except Exception:  # noqa: BLE001 - у пользователя может быть закрыта личка
            log.debug("gate: не смог написать %s", user.id)
        return
    try:
        await bot.send_message(
            user.id,
            f"🚪 Заявка в <b>{title}</b>\n\nНажми кнопку ниже, чтобы подтвердить, что ты человек.",
            reply_markup=Kb(inline_keyboard=[[Btn(
                text="✅ Я человек", callback_data=f"gp19:gc:{chat_id}:{user.id}")]]),
        )
    except Exception:  # noqa: BLE001
        log.debug("gate: личка закрыта у %s", user.id)


@router.callback_query(F.data.startswith("gp19:gc:"))
async def cb_gate_captcha(cq: CallbackQuery, bot: Bot):
    _, _, chat_id, user_id = cq.data.split(":")
    chat_id, user_id = int(chat_id), int(user_id)
    if cq.from_user.id != user_id:
        return await ck.safe_answer(cq, "Это кнопка другого человека", True)
    try:
        await bot.approve_chat_join_request(chat_id, user_id)
        await ck.execute("UPDATE gate_pending SET status='passed' WHERE chat_id=? AND user_id=?",
                         (chat_id, user_id))
        await ck.log_chat_event(chat_id, "gate_passed", user_id, "капча")
        await ck.safe_answer(cq, "✅ Добро пожаловать!", True)
    except Exception as exc:  # noqa: BLE001
        log.warning("approve не удался: %s", exc)
        await ck.safe_answer(cq, "⚠️ Не получилось подтвердить — напиши админу", True)


@router_last.message(F.chat.type == "private", F.text)
async def on_gate_answer(message: Message, bot: Bot):
    """Ответ на вопрос gate в личке бота — проверяем и одобряем заявку."""
    if not message.from_user or not message.text or message.text.startswith("/"):
        raise SkipHandler
    pend = await ck.fetchone(
        "SELECT * FROM gate_pending WHERE user_id=? AND status='pending' "
        "AND until_ts > ? ORDER BY until_ts DESC LIMIT 1",
        (message.from_user.id, ck.now()))
    if not pend:
        raise SkipHandler
    chat_id = int(pend["chat_id"])
    g = await _gate_row(chat_id)
    if not g["question"]:
        return
    if (message.text or "").strip().lower() == str(g["answer"]).strip().lower():
        try:
            await bot.approve_chat_join_request(chat_id, message.from_user.id)
        except Exception:  # noqa: BLE001
            pass
        await ck.execute("UPDATE gate_pending SET status='passed' WHERE chat_id=? AND user_id=?",
                         (chat_id, message.from_user.id))
        await message.answer("✅ Верно! Заявка одобрена.")
    else:
        await message.answer("❌ Неверный ответ. Попробуй ещё раз или напиши админу.")


# ═══════════════════════════ 6. антифрод ссылок ═════════════════════════
async def _track_invite(bot: Bot, chat_id: int, link: str) -> None:
    if not link:
        return
    row = await ck.fetchone(
        "SELECT * FROM join_links WHERE chat_id=?", (chat_id,))
    limit = int((row or {}).get("limit_per_10m") or 20)
    enabled = bool((row or {}).get("enabled", 1))
    if not enabled:
        return
    stat = await ck.fetchone("SELECT * FROM invite_stats WHERE chat_id=? AND link=?", (chat_id, link))
    now = ck.now()
    if not stat or now - int(stat["window_start"] or 0) > 600:
        await ck.execute(
            "INSERT INTO invite_stats (chat_id, link, joins, window_start, status) VALUES (?,?,1,?,'ok') "
            "ON CONFLICT(chat_id, link) DO UPDATE SET joins=1, window_start=excluded.window_start",
            (chat_id, link, now))
        return
    joins = int(stat["joins"] or 0) + 1
    await ck.execute("UPDATE invite_stats SET joins=? WHERE chat_id=? AND link=?", (joins, chat_id, link))
    if joins >= limit and stat["status"] != "revoked":
        await ck.execute("UPDATE invite_stats SET status='revoked' WHERE chat_id=? AND link=?",
                         (chat_id, link))
        try:
            await bot.revoke_chat_invite_link(chat_id, link)
            note = "ссылка отозвана"
        except Exception as exc:  # noqa: BLE001
            note = f"отозвать не смог ({type(exc).__name__})"
        await _alert(bot, chat_id, f"🚨 <b>Похоже на рейд</b>\n\n"
                                   f"По одной ссылке зашли <b>{joins}</b> человек за 10 минут.\n"
                                   f"Лимит: {limit}. {note}.\n"
                                   f"Ссылка: <code>{esc(link)}</code>")


async def _alert(bot: Bot, chat_id: int, text: str) -> None:
    target = int(getattr(config, "LOG_CHAT_ID", 0) or 0) or chat_id
    try:
        await bot.send_message(target, text, disable_web_page_preview=True)
    except Exception:  # noqa: BLE001
        log.debug("алерт не отправлен")


@router.message(ck.cmd("antiraid"))
async def cmd_antiraid(message: Message):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает админ чата.")
    row = await ck.fetchone("SELECT * FROM join_links WHERE chat_id=?", (chat_id,))
    cur = int((row or {}).get("limit_per_10m") or 20)
    await message.answer(
        "🚨 <b>Антифрод по инвайт-ссылкам</b>\n\n"
        f"Лимит входов: <b>{cur}</b> человек за 10 минут с одной ссылки.\n"
        "Если больше — бот отзовёт ссылку и пришлёт алерт.",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"🔢 Лимит {n}", callback_data=f"gp19:ar:{chat_id}:{n}") for n in (5, 10, 20)],
            [Btn(text=f"🔢 {n}", callback_data=f"gp19:ar:{chat_id}:{n}") for n in (50, 100, 200)],
        ]),
    )


@router.callback_query(F.data.startswith("gp19:ar:"))
async def cb_antiraid(cq: CallbackQuery):
    _, _, chat_id, n = cq.data.split(":")
    chat_id, n = int(chat_id), int(n)
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    await ck.execute(
        "INSERT INTO join_links (chat_id, limit_per_10m, enabled) VALUES (?,?,1) "
        "ON CONFLICT(chat_id) DO UPDATE SET limit_per_10m=excluded.limit_per_10m",
        (chat_id, n))
    await ck.safe_answer(cq, f"Лимит: {n} за 10 минут", True)


# ═══════════════════════════ 7. тихий час ═══════════════════════════════
@router.message(ck.cmd("night"))
async def cmd_night(message: Message):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает админ чата.")
    row = await ck.fetchone("SELECT * FROM night_mode WHERE chat_id=?", (chat_id,))
    on = bool((row or {}).get("enabled"))
    start = int((row or {}).get("start_hour") or 23)
    end = int((row or {}).get("end_hour") or 7)
    await message.answer(
        "🌙 <b>Тихий час</b>\n\n"
        f"Сейчас: {'включён' if on else 'выключен'} — с {start:02d}:00 до {end:02d}:00.\n"
        "Ночью бот удаляет сообщения обычных участников (админы пишут свободно) "
        "и мягко напоминает, что чат спит.",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"{'✅' if on else '❌'} Тихий час", callback_data=f"gp19:n:t:{chat_id}")],
            [Btn(text=f"🕙 Начало {start}", callback_data=f"gp19:n:s:{chat_id}"),
             Btn(text=f"🕕 Конец {end}", callback_data=f"gp19:n:e:{chat_id}")],
        ]),
    )


@router.callback_query(F.data.startswith("gp19:n:"))
async def cb_night(cq: CallbackQuery):
    parts = cq.data.split(":")
    what, chat_id = parts[2], int(parts[3])
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    row = await ck.fetchone("SELECT * FROM night_mode WHERE chat_id=?", (chat_id,))
    cur = dict(row) if row else {"enabled": 0, "start_hour": 23, "end_hour": 7, "tz_offset": 3}
    if what == "t":
        cur["enabled"] = 0 if cur.get("enabled") else 1
    elif what == "s":
        cur["start_hour"] = (int(cur.get("start_hour") or 23) + 1) % 24
    elif what == "e":
        cur["end_hour"] = (int(cur.get("end_hour") or 7) + 1) % 24
    await ck.execute(
        "INSERT INTO night_mode (chat_id, enabled, start_hour, end_hour, tz_offset) VALUES (?,?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET enabled=excluded.enabled, "
        "start_hour=excluded.start_hour, end_hour=excluded.end_hour",
        (chat_id, int(cur.get("enabled") or 0), int(cur.get("start_hour") or 23),
         int(cur.get("end_hour") or 7), int(cur.get("tz_offset") or 3)))
    await ck.safe_answer(cq, "Сохранено", True)


def _is_night(row: dict) -> bool:
    tz = int(row.get("tz_offset") or 3)
    hour = (datetime.datetime.utcnow().hour + tz) % 24
    start, end = int(row.get("start_hour") or 23), int(row.get("end_hour") or 7)
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


# ═══════════════════════ 8. умный антиспам (middleware) ══════════════════
_last_msgs: dict[tuple[int, int], list[str]] = {}
_last_warn: dict[tuple[int, int], float] = {}


async def _smart_row(chat_id: int) -> dict[str, Any]:
    row = await ck.fetchone("SELECT * FROM smart_spam WHERE chat_id=?", (chat_id,))
    return dict(row) if row else dict(DEFAULT_SMART)


def _emoji_count(text: str) -> int:
    return sum(len(m.group(0)) for m in _EMOJI_RE.finditer(text or ""))


def _looks_like_scam(text: str, words: str) -> bool:
    low = (text or "").lower()
    for pat in SCAM_PATTERNS:
        if re.search(pat, low):
            return True
    for w in (words or "").split(","):
        w = w.strip().lower()
        if w and w in low:
            return True
    return False


async def _notify(bot: Bot, chat_id: int, text: str, ttl: int = 20) -> None:
    """Пишет в чат и убирает сообщение через ttl секунд (чтобы не засорять)."""
    msg = await ck.send_safe(bot, chat_id, text)
    if msg is None:
        return

    async def _later() -> None:
        await asyncio.sleep(ttl)
        try:
            await bot.delete_message(chat_id, msg.message_id)
        except Exception:  # noqa: BLE001
            pass

    asyncio.create_task(_later())


class GuardPlusMiddleware(BaseMiddleware):
    """Тихий час + умный антиспам. Стоит после штатных middleware v18."""

    async def __call__(self, handler, event: Message, data):
        try:
            chat = getattr(event, "chat", None)
            if chat is not None and ck.type_str(chat.type) in ("group", "supergroup"):
                await self._check(event, data)
        except Exception as exc:  # noqa: BLE001 - защита не должна ломать обработку
            log.debug("guard_plus middleware: %s", exc)
        return await handler(event, data)

    async def _check(self, event: Message, data) -> None:
        bot = data.get("bot")
        chat_id = event.chat.id
        user = getattr(event, "from_user", None)
        if bot is None or user is None or user.is_bot:
            return
        if user.id == config.OWNER_ID:
            return
        try:
            if await ck.is_chat_admin(bot, chat_id, user.id):
                return
        except Exception:  # noqa: BLE001
            pass

        # тихий час
        night = await ck.fetchone("SELECT * FROM night_mode WHERE chat_id=? AND enabled=1", (chat_id,))
        if night and _is_night(dict(night)) and (event.text or event.caption or event.voice):
            await ck.safe_delete(event)
            key = (chat_id, user.id)
            if time.time() - _last_warn.get(key, 0) > 600:
                _last_warn[key] = time.time()
                await _notify(bot, chat_id,
                              f"🌙 Сейчас тихий час — сообщения удаляются. "
                              f"{mention(user.id, user.full_name)}", ttl=20)
            return

        # умный антиспам
        smart = await _smart_row(chat_id)
        if not int(smart.get("enabled") or 0):
            return
        text = event.text or event.caption or ""
        if not text:
            return
        bad = None
        if _emoji_count(text) > int(smart.get("emoji_limit") or 25):
            bad = "эмодзи-мусор"
        elif _looks_like_scam(text, smart.get("scam_words") or ""):
            bad = "похоже на скам"
        else:
            key = (chat_id, user.id)
            history = _last_msgs.setdefault(key, [])
            history.append(text.strip().lower()[:200])
            if len(history) > 10:
                history.pop(0)
            limit = int(smart.get("repeat_limit") or 3)
            if limit and history.count(history[-1]) >= limit:
                bad = "повтор одного и того же"
        if not bad:
            return
        await ck.safe_delete(event)
        await ck.log_chat_event(chat_id, "smart_spam", user.id, bad)
        await _notify(bot, chat_id, f"🧹 Удалено: {bad}. {mention(user.id, user.full_name)}", ttl=15)


@router.message(ck.cmd("smartspam"))
async def cmd_smartspam(message: Message):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает админ чата.")
    s = await _smart_row(chat_id)
    await message.answer(
        "🧠 <b>Умный антиспам</b>\n\n"
        f"Статус: {'включён' if int(s['enabled']) else 'выключен'}\n"
        f"Лимит эмодзи: {s['emoji_limit']}\n"
        f"Повторов подряд: {s['repeat_limit']}\n\n"
        "Ловит: эмодзи-мусор, повторы одного сообщения, скам-фразы "
        "(«заработок от», «крипта раздача», «казино», airdrop и т.п.).",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"{'✅' if int(s['enabled']) else '❌'} Включён",
                 callback_data=f"gp19:ss:t:{chat_id}")],
            [Btn(text="🧠 Это спам (обучить)", callback_data=f"gp19:ss:learn:{chat_id}")],
        ]),
    )


@router.callback_query(F.data.startswith("gp19:ss:"))
async def cb_smartspam(cq: CallbackQuery):
    parts = cq.data.split(":")
    what, chat_id = parts[2], int(parts[3])
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    s = await _smart_row(chat_id)
    if what == "t":
        s["enabled"] = 0 if int(s["enabled"]) else 1
        await ck.execute(
            "INSERT INTO smart_spam (chat_id, enabled, emoji_limit, repeat_limit, action) "
            "VALUES (?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET enabled=excluded.enabled",
            (chat_id, s["enabled"], s["emoji_limit"], s["repeat_limit"], s["action"]))
        return await ck.safe_answer(cq, "Антиспам: " + ("вкл" if s["enabled"] else "выкл"), True)
    if what == "learn":
        ref = cq.message.reply_to_message if cq.message else None
        if not ref or not ref.text:
            return await ck.safe_answer(cq, "Ответь этой кнопкой на сообщение-спам", True)
        word = ck.short(ref.text.strip().lower(), 40)
        words = [w for w in (s.get("scam_words") or "").split(",") if w.strip()]
        if word not in words:
            words.append(word)
        await ck.execute(
            "INSERT INTO smart_spam (chat_id, enabled, emoji_limit, repeat_limit, scam_words, action) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET scam_words=excluded.scam_words",
            (chat_id, s["enabled"], s["emoji_limit"], s["repeat_limit"], ",".join(words), s["action"]))
        await ck.safe_delete(ref)
        return await ck.safe_answer(cq, "🧠 Запомнил: теперь такое удаляется", True)


# ═══════════════════════════ 9. репутация ═══════════════════════════════
async def _rep_row(chat_id: int, user_id: int) -> dict[str, Any]:
    row = await ck.fetchone("SELECT * FROM reputation WHERE chat_id=? AND user_id=?",
                            (chat_id, user_id))
    return dict(row) if row else {"chat_id": chat_id, "user_id": user_id, "points": 0,
                                  "warns": 0, "muted_until": 0, "banned": 0}


async def _rep_apply(bot: Bot, chat_id: int, user_id: int, delta: int, admin_id: int,
                     reason: str = "") -> dict[str, Any]:
    cur = await _rep_row(chat_id, user_id)
    points = int(cur["points"]) + delta
    warns = int(cur["warns"]) + (1 if delta < 0 else 0)
    await ck.execute(
        "INSERT INTO reputation (chat_id, user_id, points, warns, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(chat_id, user_id) DO UPDATE SET points=excluded.points, "
        "warns=excluded.warns, updated_at=excluded.updated_at",
        (chat_id, user_id, points, warns, ck.now()))
    await ck.insert("rep_log", chat_id=chat_id, user_id=user_id, admin_id=admin_id,
                    delta=delta, reason=reason, created_at=ck.now())
    # авто-наказания
    try:
        if points <= -10 and not int(cur.get("banned") or 0):
            await bot.ban_chat_member(chat_id, user_id)
            await ck.execute("UPDATE reputation SET banned=1 WHERE chat_id=? AND user_id=?",
                             (chat_id, user_id))
            await ck.send_safe(bot, chat_id, f"⛔ Репутация {points} — участник забанен.")
        elif points <= -5 and int(cur["muted_until"] or 0) < ck.now():
            until = ck.now() + 3600
            await bot.restrict_chat_member(
                chat_id, user_id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until)
            await ck.execute("UPDATE reputation SET muted_until=? WHERE chat_id=? AND user_id=?",
                             (until, chat_id, user_id))
            await ck.send_safe(bot, chat_id, f"🔇 Репутация {points} — мут на час.")
    except Exception as exc:  # noqa: BLE001 - нет прав и т.п.
        log.debug("репутация: наказание не применено (%s)", exc)
    return await _rep_row(chat_id, user_id)


@router.message(ck.cmd("rep"))
async def cmd_rep(message: Message):
    chat_id = message.chat.id
    target = message.reply_to_message.from_user if message.reply_to_message else message.from_user
    if target is None:
        return
    r = await _rep_row(chat_id, target.id)
    await message.answer(
        f"⭐ <b>Репутация</b> {mention(target.id, target.full_name)}\n\n"
        f"Очки: <b>{r['points']}</b>\n"
        f"Предупреждений: <b>{r['warns']}</b>\n\n"
        "Правила: −5 очков → мут на час, −10 → бан.\n"
        "Админы могут ставить оценки кнопками.",
        reply_markup=Kb(inline_keyboard=[[
            Btn(text="👍 +1", callback_data=f"gp19:r:{chat_id}:{target.id}:1"),
            Btn(text="👎 −1", callback_data=f"gp19:r:{chat_id}:{target.id}:-1"),
            Btn(text="🔇 Мут", callback_data=f"gp19:r:{chat_id}:{target.id}:-5"),
        ]]),
    )


@router.callback_query(F.data.startswith("gp19:r:"))
async def cb_rep(cq: CallbackQuery, bot: Bot):
    _, _, chat_id, user_id, delta = cq.data.split(":")
    chat_id, user_id, delta = int(chat_id), int(user_id), int(delta)
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    r = await _rep_apply(bot, chat_id, user_id, delta, cq.from_user.id, "кнопка")
    await ck.safe_answer(cq, f"⭐ Репутация: {r['points']} (варнов {r['warns']})", True)


@router.message(ck.cmd("reptop19"))
async def cmd_reptop(message: Message):
    rows = await ck.fetchall(
        "SELECT user_id, points FROM reputation WHERE chat_id=? ORDER BY points DESC LIMIT 10",
        (message.chat.id,))
    if not rows:
        return await message.answer("Пока никто не получал репутацию.")
    lines = ["⭐ <b>Топ репутации</b>\n"]
    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. <code>{r['user_id']}</code> — {r['points']}")
    await message.answer("\n".join(lines))


# ═══════════════════ фоновые задачи (просроченные заявки) ════════════════
async def gate_cleanup_loop(bot: Bot) -> None:
    """Раз в минуту: отклоняет заявки, которые не прошли проверку вовремя."""
    while True:
        try:
            await asyncio.sleep(60)
            rows = await ck.fetchall(
                "SELECT * FROM gate_pending WHERE status='pending' AND until_ts < ?", (ck.now(),))
            for r in rows:
                g = await _gate_row(int(r["chat_id"]))
                if int(g.get("auto_decline") or 0):
                    try:
                        await bot.decline_chat_join_request(int(r["chat_id"]), int(r["user_id"]))
                    except Exception:  # noqa: BLE001
                        pass
                await ck.execute(
                    "UPDATE gate_pending SET status='expired' WHERE chat_id=? AND user_id=?",
                    (int(r["chat_id"]), int(r["user_id"])))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("gate_cleanup: %s", exc)
