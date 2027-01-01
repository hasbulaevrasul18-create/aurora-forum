"""v19 · Модуль 3 — расширенная рассылка (идеи 10–13).

10. `/schedule`     — отложенная рассылка: «через 2 часа», «в 10:00 завтра», панель кнопок.
11. `/segment`      — сегменты: активные, спящие, все — и сразу отправка в сегмент.
12. `/autorepost`   — новый пост канала автоматически уходит во все чаты.
13. `/bstat`        — статистика: отправки, ошибки, нажатия кнопки «👍 Полезно».
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
from utils import esc, fmt_dt

log = logging.getLogger("aurelian.bc19")
router = Router(name="broadcast_plus_v19")

DELAYS = {"10m": 600, "1h": 3600, "3h": 10800, "12h": 43200}


class SchedFSM(StatesGroup):
    when = State()


# ═════════════════════════ сегменты ═════════════════════════════════════
async def segment_targets(segment: str = "all") -> list[dict]:
    """all | active (были активны 7 дней) | sleeping (молчат 30+ дней) | priority."""
    chats = await ck.list_chats(kind="all", only_alive=True, limit=800)
    if segment == "all":
        return chats
    if segment == "priority":
        rows = await ck.fetchall("SELECT chat_id FROM chat_priority WHERE until_ts > ?", (ck.now(),))
        ids = {int(r["chat_id"]) for r in rows}
        return [c for c in chats if int(c["chat_id"]) in ids]
    last: dict[int, int] = {}
    try:
        rows = await ck.fetchall(
            "SELECT chat_id, MAX(ts) AS last_ts FROM chat_events GROUP BY chat_id")
        last = {int(r["chat_id"]): int(r["last_ts"] or 0) for r in rows}
    except Exception:  # noqa: BLE001
        pass
    now = ck.now()
    if segment == "active":
        return [c for c in chats if now - last.get(int(c["chat_id"]), 0) <= 7 * 86400]
    if segment == "sleeping":
        return [c for c in chats if now - last.get(int(c["chat_id"]), 0) > 30 * 86400]
    return chats


@router.message(ck.cmd("segment"))
async def cmd_segment(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return await message.answer("⛔ Только владелец")
    counts = {}
    for seg in ("all", "active", "sleeping", "priority"):
        counts[seg] = len(await segment_targets(seg))
    await message.answer(
        "🎯 <b>Сегменты аудитории</b>\n\n"
        f"🌍 Все чаты: <b>{counts['all']}</b>\n"
        f"🔥 Активные (7 дней): <b>{counts['active']}</b>\n"
        f"😴 Спящие (30+ дней): <b>{counts['sleeping']}</b>\n"
        f"⚡ С приоритетом: <b>{counts['priority']}</b>\n\n"
        "Отправка в сегмент: ответь на сообщение командой\n"
        "<code>/schedule active 1h</code> — или выбери кнопкой:",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"🔥 Активным ({counts['active']})", callback_data="bp19:seg:active"),
             Btn(text=f"😴 Спящим ({counts['sleeping']})", callback_data="bp19:seg:sleeping")],
            [Btn(text=f"🌍 Всем ({counts['all']})", callback_data="bp19:seg:all")],
        ]),
    )


@router.callback_query(F.data.startswith("bp19:seg:"))
async def cb_segment(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    seg = cq.data.split(":")[2]
    await state.set_state(SchedFSM.when)
    await state.update_data(segment=seg)
    await ck.safe_answer(cq)
    await cq.message.answer(
        f"🎯 Сегмент: <b>{seg}</b>\n\n"
        "Ответь на сообщение, которое нужно разослать, командой с задержкой:\n"
        "<code>/schedule 10m</code>, <code>/schedule 1h</code>, <code>/schedule 3h</code>",
    )


# ═════════════════════════ отложенная рассылка ═══════════════════════════
def _parse_when(parts: list[str]) -> int | None:
    """'10m' / '1h' / '3h' / '12h' / '2026-12-30T10:00' → timestamp."""
    if not parts:
        return None
    raw = parts[0].strip().lower()
    if raw in DELAYS:
        return ck.now() + DELAYS[raw]
    if raw.isdigit():
        return ck.now() + int(raw) * 60
    if "t" in raw:
        try:
            import datetime as _dt
            return int(_dt.datetime.fromisoformat(raw).timestamp())
        except ValueError:
            return None
    return None


@router.message(ck.cmd("schedule"))
async def cmd_schedule(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return await message.answer("⛔ Только владелец")
    args = (message.text or "").split()[1:]
    data = await state.get_data() or {}
    segment = args[0] if args and args[0] in ("all", "active", "sleeping", "priority") else data.get("segment", "all")
    when_args = [a for a in args if a not in ("all", "active", "sleeping", "priority")]
    run_at = _parse_when(when_args)
    if run_at is None:
        await state.set_state(SchedFSM.when)
        await state.update_data(segment=segment)
        return await message.answer(
            "🕒 <b>Отложенная рассылка</b>\n\n"
            "Ответь на сообщение командой с задержкой, например:\n"
            "<code>/schedule 10m</code> — через 10 минут\n"
            "<code>/schedule 1h</code> — через час\n"
            "<code>/schedule active 3h</code> — активным через 3 часа",
        )
    src = message.reply_to_message or message
    sid = await ck.insert(
        "scheduled_posts", run_at=run_at, src_chat=src.chat.id, src_msg=src.message_id,
        target=segment, status="pending", created_by=message.from_user.id, created_at=ck.now())
    await state.clear()
    await message.answer(
        f"🕒 Запланировано #{sid}\nСегмент: <b>{segment}</b>\nВремя: <b>{fmt_dt(run_at)}</b>",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text="⏱ За 30 минут", callback_data=f"bp19:sch:{sid}:1800"),
             Btn(text="❌ Отменить", callback_data=f"bp19:sx:{sid}")],
        ]),
    )


@router.callback_query(F.data.startswith("bp19:sch:"))
async def cb_sched_shift(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, sid, shift = cq.data.split(":")
    await ck.execute("UPDATE scheduled_posts SET run_at = run_at - ? WHERE id=?",
                     (int(shift), int(sid)))
    row = await ck.fetchone("SELECT run_at FROM scheduled_posts WHERE id=?", (int(sid),))
    await ck.safe_answer(cq, f"Новое время: {fmt_dt(int(row['run_at']))}", True)


@router.callback_query(F.data.startswith("bp19:sx:"))
async def cb_sched_cancel(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    sid = int(cq.data.split(":")[2])
    await ck.execute("UPDATE scheduled_posts SET status='canceled' WHERE id=?", (sid,))
    await ck.safe_answer(cq, "❌ Отменено", True)


async def _send_scheduled(bot: Bot, row: dict) -> tuple[int, int]:
    targets = await segment_targets(row.get("target") or "all")
    token = f"sch{row['id']}"
    try:
        await ck.execute(
            "INSERT OR IGNORE INTO click_stats (token, label, url, created_at) VALUES (?,?,?,?)",
            (token, f"Рассылка #{row['id']}", "", ck.now()))
    except Exception:  # noqa: BLE001
        pass
    kb = Kb(inline_keyboard=[[Btn(text="👍 Полезно", callback_data=f"bp19:c:{token}")]])
    sent = failed = 0
    for t in targets:
        try:
            await bot.copy_message(int(t["chat_id"]), int(row["src_chat"]), int(row["src_msg"]),
                                   reply_markup=kb)
            sent += 1
        except Exception:  # noqa: BLE001
            failed += 1
        await asyncio.sleep(0.25)
    await ck.execute("UPDATE scheduled_posts SET status='sent', sent=?, failed=? WHERE id=?",
                     (sent, failed, int(row["id"])))
    return sent, failed


async def scheduler_loop(bot: Bot) -> None:
    """Раз в 30 секунд проверяет, что пора отправлять."""
    while True:
        try:
            await asyncio.sleep(30)
            due = await ck.fetchall(
                "SELECT * FROM scheduled_posts WHERE status='pending' AND run_at <= ? "
                "ORDER BY run_at LIMIT 5", (ck.now(),))
            for row in due:
                await ck.execute("UPDATE scheduled_posts SET status='sending' WHERE id=?",
                                 (int(row["id"]),))
                sent, failed = await _send_scheduled(bot, dict(row))
                log.info("Отложка #%s: %s отправлено, %s ошибок", row["id"], sent, failed)
                try:
                    await bot.send_message(
                        config.OWNER_ID,
                        f"🕒 Отложенная рассылка #{row['id']} отправлена: {sent}, ошибок {failed}")
                except Exception:  # noqa: BLE001
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("scheduler_loop: %s", exc)


# ═════════════════════════ авто-репост канала ════════════════════════════
@router.message(ck.cmd("autorepost"))
async def cmd_autorepost(message: Message):
    chat = message.chat
    is_channel = ck.type_str(chat.type) == "channel"
    if not is_channel:
        return await message.answer(
            "📣 Команда работает в канале: зайди в канал, где бот админ, и отправь /autorepost.\n"
            "Тогда каждый новый пост будет автоматически уходить во все чаты из реестра.")
    if not await ck.is_chat_admin(message.bot, chat.id, message.from_user.id):
        return await message.answer("⛔ Нужны права админа канала.")
    row = await ck.fetchone("SELECT * FROM auto_repost WHERE channel_id=?", (chat.id,))
    on = bool((row or {}).get("enabled"))
    sent = int((row or {}).get("sent") or 0)
    await message.answer(
        "📣 <b>Авто-репост постов канала</b>\n\n"
        f"Статус: {'включён' if on else 'выключен'}\n"
        f"Всего переслано: {sent}\n\n"
        "Когда включено, каждый новый пост этого канала бот копирует во все группы "
        "и каналы, где он есть (с кнопкой «👍 Полезно» для статистики).",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text=f"{'✅' if on else '❌'} Авто-репост", callback_data=f"bp19:ar:{chat.id}")],
        ]),
    )


@router.callback_query(F.data.startswith("bp19:ar:"))
async def cb_autorepost(cq: CallbackQuery):
    chat_id = int(cq.data.split(":")[2])
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ канала", True)
    row = await ck.fetchone("SELECT enabled FROM auto_repost WHERE channel_id=?", (chat_id,))
    new = 0 if (row and int(row["enabled"])) else 1
    await ck.execute(
        "INSERT INTO auto_repost (channel_id, enabled, target, created_at) VALUES (?,?,?,?) "
        "ON CONFLICT(channel_id) DO UPDATE SET enabled=excluded.enabled",
        (chat_id, new, "chats", ck.now()))
    await ck.safe_answer(cq, "📣 Авто-репост: " + ("включён" if new else "выключен"), True)


@router.channel_post()
async def on_channel_post(message: Message, bot: Bot):
    """Новый пост в канале → авто-репост во все чаты (если включено)."""
    chat_id = message.chat.id
    row = await ck.fetchone("SELECT * FROM auto_repost WHERE channel_id=? AND enabled=1", (chat_id,))
    if not row:
        return
    target = await ck.fetchone("SELECT 1 AS x")
    _ = target
    targets = await segment_targets("all")
    token = f"arp{chat_id}{message.message_id}"
    try:
        await ck.execute(
            "INSERT OR IGNORE INTO click_stats (token, label, url, created_at) VALUES (?,?,?,?)",
            (token, f"Пост канала {chat_id}", "", ck.now()))
    except Exception:  # noqa: BLE001
        pass
    kb = Kb(inline_keyboard=[[Btn(text="👍 Полезно", callback_data=f"bp19:c:{token}")]])
    sent = 0
    for t in targets:
        tid = int(t["chat_id"])
        if tid == chat_id:
            continue
        try:
            await bot.copy_message(tid, chat_id, message.message_id, reply_markup=kb)
            sent += 1
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.2)
    await ck.execute("UPDATE auto_repost SET sent = sent + ? WHERE channel_id=?", (sent, chat_id))
    log.info("Авто-репост поста канала %s: %s чатов", chat_id, sent)


# ═════════════════════════ статистика ════════════════════════════════════
@router.callback_query(F.data.startswith("bp19:c:"))
async def cb_click(cq: CallbackQuery):
    token = cq.data.split(":", 2)[2]
    await ck.execute("UPDATE click_stats SET clicks = clicks + 1 WHERE token=?", (token,))
    await ck.safe_answer(cq, "Спасибо! 👍")


@router.message(ck.cmd("bstat"))
async def cmd_bstat(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return await message.answer("⛔ Только владелец")
    sched = await ck.fetchone(
        "SELECT COUNT(*) AS n, COALESCE(SUM(sent),0) AS s, COALESCE(SUM(failed),0) AS f "
        "FROM scheduled_posts WHERE status='sent'")
    clicks = await ck.fetchall("SELECT * FROM click_stats ORDER BY clicks DESC LIMIT 7")
    ar = await ck.fetchall("SELECT * FROM auto_repost WHERE enabled=1")
    lines = ["📊 <b>Статистика рассылки</b>\n",
             f"🕒 Отложенных отправлено: <b>{sched['n']}</b> "
             f"(доставлено {sched['s']}, ошибок {sched['f']})",
             f"📣 Каналов с авто-репостом: <b>{len(ar)}</b>\n"]
    if clicks:
        lines.append("👆 <b>Нажатия кнопок</b>")
        for c in clicks:
            lines.append(f"• {esc(c['label'] or c['token'])} — <b>{c['clicks']}</b>")
    await message.answer("\n".join(lines))
