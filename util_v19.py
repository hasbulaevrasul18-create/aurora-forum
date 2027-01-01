"""v19 · Модуль 5 — утилиты и удобство (идеи 18–22).

18. `/snapshot` — снимок базы (все таблицы → JSON) в чат владельцу + ежедневный авто-снимок.
19. `/status`   — панель здоровья: база, аптайм, очередь, ошибки, память.
20. `/greet`    — конструктор приветствия: текст + кнопки + превью, применяется при входе.
21. Inline-режим — `@бот ник` в любом чате отдаёт карточку игрока.
22. `/report`   — жалоба на участника кнопкой, летит в лог-чат с «принять/отклонить».
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import time

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton as Btn,
    InlineKeyboardMarkup as Kb,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Message,
)

import chatkit as ck
import config
from db import db
from utils import esc, fmt_dt, mention

log = logging.getLogger("aurelian.util19")
router = Router(name="util_v19")

STARTED_AT = int(time.time())
MAX_ROWS_PER_TABLE = 500


class GreetFSM(StatesGroup):
    text = State()
    buttons = State()


# ═══════════════════════════ 19. /status ═════════════════════════════════
def _mem_mb() -> str:
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return f"{int(line.split()[1]) / 1024:.0f} МБ"
    except Exception:  # noqa: BLE001
        pass
    return "—"


async def status_text() -> str:
    uptime = ck.human_sec(ck.now() - STARTED_AT)
    backend = getattr(db, "backend", "?")
    try:
        tables = await ck.fetchone(
            "SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table'")
        tables_n = int((tables or {}).get("n") or 0)
    except Exception:  # noqa: BLE001
        tables_n = -1
    try:
        sched = await ck.fetchone(
            "SELECT COUNT(*) AS n FROM scheduled_posts WHERE status='pending'")
        sched_n = int((sched or {}).get("n") or 0)
    except Exception:  # noqa: BLE001
        sched_n = -1
    counts = await ck.chat_counts()
    jp = await ck.fetchone("SELECT pool FROM jackpot WHERE id=1")
    return (
        "🩺 <b>Состояние бота</b>\n\n"
        f"🗄 База: <b>{backend}</b>, таблиц {tables_n}\n"
        f"⏱ Аптайм: <b>{uptime}</b>\n"
        f"🧠 Память: {_mem_mb()} · {platform.python_version()}\n"
        f"🛰 Чаты: групп {counts.get('groups', 0)}, каналов {counts.get('channels', 0)}\n"
        f"🕒 Отложенных рассылок в очереди: {sched_n}\n"
        f"🏆 Джекпот: {(jp or {}).get('pool', 0)} монет\n"
        f"🐍 Режим: {'polling' if os.getenv('USE_POLLING', '1') not in ('0', 'false') else 'webhook'}"
    )


@router.message(ck.cmd("status"))
async def cmd_status(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    await message.answer(
        await status_text(),
        reply_markup=Kb(inline_keyboard=[
            [Btn(text="📸 Снимок базы", callback_data="ut19:snap"),
             Btn(text="🔄 Обновить", callback_data="ut19:refresh")],
        ]),
    )


@router.callback_query(F.data == "ut19:refresh")
async def cb_refresh(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await ck.safe_edit(cq.message, await status_text(), Kb(inline_keyboard=[
        [Btn(text="📸 Снимок базы", callback_data="ut19:snap")],
    ]))
    await ck.safe_answer(cq, "Обновлено")


# ═══════════════════════════ 18. снимок базы ═════════════════════════════
async def make_snapshot(limit: int = MAX_ROWS_PER_TABLE) -> tuple[bytes, dict]:
    """Дамп всех таблиц в JSON. Работает и на SQLite, и на Turso."""
    tables = await ck.fetchall("SELECT name FROM sqlite_master WHERE type='table' "
                               "AND name NOT LIKE 'sqlite_%' ORDER BY name")
    dump: dict[str, list] = {}
    total_rows = 0
    for t in tables:
        name = t["name"]
        try:
            rows = await ck.fetchall(f'SELECT * FROM "{name}" LIMIT ?', (limit,))
        except Exception:  # noqa: BLE001
            rows = []
        dump[name] = [dict(r) for r in rows]
        total_rows += len(rows)
    payload = {
        "created_at": ck.now(),
        "backend": getattr(db, "backend", "?"),
        "tables": len(dump),
        "rows": total_rows,
        "data": dump,
    }
    raw = json.dumps(payload, ensure_ascii=False, default=str).encode()
    return raw, {"tables": len(dump), "rows": total_rows, "size": len(raw)}


@router.message(ck.cmd("snapshot"))
async def cmd_snapshot(message: Message, bot: Bot):
    if message.from_user.id != config.OWNER_ID:
        return
    note = await message.answer("📸 Делаю снимок базы…")
    raw, info = await make_snapshot()
    try:
        await bot.send_document(
            message.chat.id,
            BufferedInputFile(raw, filename=f"aurelian_snapshot_{ck.now()}.json"),
            caption=f"📸 Снимок базы\nтаблиц: {info['tables']}, строк: {info['rows']}, "
                    f"{info['size'] / 1024:.0f} КБ",
        )
        await ck.insert("snapshot_log", tables=info["tables"], rows=info["rows"],
                        size=info["size"], status="ok", created_at=ck.now())
    except Exception as exc:  # noqa: BLE001
        await note.edit_text(f"⚠️ Снимок не отправлен: {type(exc).__name__}")
        return
    try:
        await note.delete()
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data == "ut19:snap")
async def cb_snapshot(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await ck.safe_answer(cq, "📸 Делаю снимок…", True)
    await cmd_snapshot(cq.message, bot)


async def snapshot_loop(bot: Bot) -> None:
    """Раз в сутки делает снимок и присылает владельцу (тихо, без звука)."""
    while True:
        try:
            await asyncio.sleep(24 * 3600)
            raw, info = await make_snapshot()
            await bot.send_document(
                config.OWNER_ID,
                BufferedInputFile(raw, filename=f"aurelian_auto_{ck.now()}.json"),
                caption=f"📸 Авто-снимок: таблиц {info['tables']}, строк {info['rows']}",
                disable_notification=True,
            )
            await ck.insert("snapshot_log", tables=info["tables"], rows=info["rows"],
                            size=info["size"], status="auto", created_at=ck.now())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("snapshot_loop: %s", exc)


# ═══════════════════════════ 20. приветствие ═════════════════════════════
async def _greet_row(chat_id: int) -> dict:
    row = await ck.fetchone("SELECT * FROM greetings WHERE chat_id=?", (chat_id,))
    if row:
        return dict(row)
    return {"chat_id": chat_id, "enabled": 1, "text": "", "buttons": "[]", "image": ""}


@router.message(ck.cmd("greet"))
async def cmd_greet(message: Message, state: FSMContext):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает админ чата.")
    g = await _greet_row(chat_id)
    await state.clear()
    btns = json.loads(g["buttons"] or "[]")
    preview = g["text"] or "— пока пусто —"
    await message.answer(
        "👋 <b>Приветствие новичкам</b>\n\n"
        f"Статус: {'включено' if g['enabled'] else 'выключено'}\n"
        f"Текст: {esc(ck.short(preview, 120))}\n"
        f"Кнопок: {len(btns)}\n\n"
        "Можно использовать {name} и {chat} — подставится имя и название чата.",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"{'✅' if g['enabled'] else '❌'} Включено", callback_data=f"ut19:g:t:{chat_id}")],
            [Btn(text="✍️ Задать текст", callback_data=f"ut19:g:txt:{chat_id}"),
             Btn(text="🔗 Кнопки", callback_data=f"ut19:g:btn:{chat_id}")],
            [Btn(text="👀 Превью", callback_data=f"ut19:g:prev:{chat_id}")],
        ]),
    )


@router.callback_query(F.data.startswith("ut19:g:"))
async def cb_greet(cq: CallbackQuery, state: FSMContext, bot: Bot):
    parts = cq.data.split(":")
    what, chat_id = parts[2], int(parts[3])
    if not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    g = await _greet_row(chat_id)
    if what == "t":
        await ck.execute(
            "INSERT INTO greetings (chat_id, enabled, text, buttons, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET enabled=excluded.enabled",
            (chat_id, 0 if g["enabled"] else 1, g["text"], g["buttons"], ck.now()))
        return await ck.safe_answer(cq, "Переключено", True)
    if what == "prev":
        btns = json.loads(g["buttons"] or "[]")
        kb = Kb(inline_keyboard=[[Btn(text=b["text"], url=b["url"])] for b in btns if b.get("url")]) or None
        await ck.safe_answer(cq)
        return await bot.send_message(
            chat_id, (g["text"] or "Привет, {name}!").replace("{name}", "Новичок")
            .replace("{chat}", cq.message.chat.title or "чат"), reply_markup=kb)
    if what == "txt":
        await state.set_state(GreetFSM.text)
        await state.update_data(chat_id=chat_id)
        await ck.safe_answer(cq)
        return await cq.message.answer("Пришли текст приветствия (можно HTML, {name} и {chat}).")
    if what == "btn":
        await state.set_state(GreetFSM.buttons)
        await state.update_data(chat_id=chat_id)
        await ck.safe_answer(cq)
        return await cq.message.answer(
            "Пришли кнопки в формате <code>Текст|https://ссылка</code> — по одной в строке.\n"
            "Отправь «-», чтобы убрать все кнопки.")


@router.message(GreetFSM.text)
async def greet_text(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = int(data.get("chat_id"))
    text = message.html_text or message.text or ""
    g = await _greet_row(chat_id)
    await ck.execute(
        "INSERT INTO greetings (chat_id, enabled, text, buttons, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET text=excluded.text, updated_at=excluded.updated_at",
        (chat_id, int(g["enabled"] or 0) or 1, text, g["buttons"], ck.now()))
    await state.clear()
    await message.answer("✅ Текст приветствия сохранён.")


@router.message(GreetFSM.buttons)
async def greet_buttons(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = int(data.get("chat_id"))
    raw = (message.text or "").strip()
    items = []
    if raw != "-":
        for line in raw.splitlines():
            if "|" in line:
                label, _, url = line.partition("|")
                if label.strip() and url.strip().startswith("http"):
                    items.append({"text": label.strip()[:40], "url": url.strip()})
    g = await _greet_row(chat_id)
    await ck.execute(
        "INSERT INTO greetings (chat_id, enabled, text, buttons, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET buttons=excluded.buttons, updated_at=excluded.updated_at",
        (chat_id, int(g["enabled"] or 0) or 1, g["text"], json.dumps(items, ensure_ascii=False),
         ck.now()))
    await state.clear()
    await message.answer(f"✅ Сохранено кнопок: {len(items)}")


@router.chat_member()
async def on_member_join(event: ChatMemberUpdated, bot: Bot):
    """Новый участник → приветствие из конструктора."""
    try:
        old = event.old_chat_member.status
        new = event.new_chat_member.status
        if old in ("left", "kicked") and new in ("member", "restricted"):
            g = await _greet_row(event.chat.id)
            if not int(g["enabled"] or 0) or not g["text"]:
                return
            text = (g["text"].replace("{name}", event.new_chat_member.user.full_name)
                    .replace("{chat}", event.chat.title or "чат"))
            btns = json.loads(g["buttons"] or "[]")
            kb = Kb(inline_keyboard=[[Btn(text=b["text"], url=b["url"])] for b in btns if b.get("url")])
            await bot.send_message(event.chat.id, text,
                                   reply_markup=kb if btns else None,
                                   disable_web_page_preview=True)
    except Exception as exc:  # noqa: BLE001 - приветствие не должно ломать вход
        log.debug("greeting: %s", exc)


# ═══════════════════════════ 21. inline-режим ════════════════════════════
@router.inline_query()
async def on_inline(q: InlineQuery):
    query = (q.query or "").strip().lstrip("@")
    try:
        user = None
        if query:
            user = await db.get_user_by_username(query)
            if not user and query.isdigit():
                user = await db.get_user(int(query))
        me = await db.get_user(q.from_user.id)
    except Exception:  # noqa: BLE001
        user, me = None, None

    def card(u: dict | None, title: str) -> InlineQueryResultArticle:
        if not u:
            body = "Профиль не найден"
        else:
            body = (f"🆔 #{u.get('seq_id')} · {u.get('full_name') or 'без имени'}\n"
                    f"🎮 Ник: {u.get('game_nick') or '—'}\n"
                    f"🪙 Монеты: {int((u.get('coins') or 0))}")
        return InlineQueryResultArticle(
            id=str(abs(hash(title)) % 10**9),
            title=title,
            description=body.replace("\n", " · "),
            input_message_content=InputTextMessageContent(message_text=f"<b>{esc(title)}</b>\n\n{body}"),
        )

    results = [card(user, f"Карточка: {query}")] if query else []
    results.append(card(me, "Моя карточка"))
    try:
        await q.answer(results, cache_time=5, is_personal=True)
    except Exception as exc:  # noqa: BLE001 - inline может быть выключен в BotFather
        log.debug("inline: %s", exc)


# ═══════════════════════════ 22. жалобы ══════════════════════════════════
@router.message(ck.cmd("report"))
async def cmd_report(message: Message, bot: Bot):
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if target is None:
        return await message.answer(
            "🚩 Ответь на сообщение нарушителя командой <code>/report причина</code>.")
    reason = (message.text or "").partition(" ")[2].strip() or "без причины"
    rid = await ck.insert(
        "reports", chat_id=message.chat.id, user_id=message.from_user.id, target_id=target.id,
        msg_id=message.reply_to_message.message_id, reason=reason, status="new", created_at=ck.now())
    await message.answer("🚩 Жалоба отправлена админам.")
    log_chat = int(getattr(config, "LOG_CHAT_ID", 0) or 0) or message.chat.id
    text = (f"🚩 <b>Жалоба #{rid}</b>\n\n"
            f"На: {mention(target.id, target.full_name)} (<code>{target.id}</code>)\n"
            f"От: {mention(message.from_user.id, message.from_user.full_name)}\n"
            f"Чат: {esc(message.chat.title or str(message.chat.id))}\n"
            f"Причина: {esc(reason)}\n\n"
            f"<blockquote>{esc(ck.short(message.reply_to_message.text or '[медиа]', 300))}</blockquote>")
    try:
        await bot.send_message(log_chat, text, reply_markup=Kb(inline_keyboard=[[
            Btn(text="✅ Принять", callback_data=f"ut19:rp:{rid}:ok"),
            Btn(text="❌ Отклонить", callback_data=f"ut19:rp:{rid}:no"),
        ]]))
    except Exception as exc:  # noqa: BLE001
        log.debug("report notify: %s", exc)


@router.callback_query(F.data.startswith("ut19:rp:"))
async def cb_report(cq: CallbackQuery):
    _, _, rid, verdict = cq.data.split(":")
    if cq.from_user.id != config.OWNER_ID and not await ck.is_chat_admin(
            cq.bot, cq.message.chat.id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ", True)
    await ck.execute("UPDATE reports SET status=? WHERE id=?",
                     ("accepted" if verdict == "ok" else "rejected", int(rid)))
    await ck.safe_answer(cq, "✅ Принято" if verdict == "ok" else "❌ Отклонено", True)
    try:
        await cq.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass


@router.message(ck.cmd("reports19"))
async def cmd_reports(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    rows = await ck.fetchall("SELECT * FROM reports ORDER BY id DESC LIMIT 10")
    if not rows:
        return await message.answer("Жалоб пока нет.")
    lines = ["🚩 <b>Последние жалобы</b>\n"]
    for r in rows:
        lines.append(f"#{r['id']} [{r['status']}] на <code>{r['target_id']}</code> — "
                     f"{esc(ck.short(r['reason'], 40))} · {fmt_dt(r['created_at'])}")
    await message.answer("\n".join(lines))
