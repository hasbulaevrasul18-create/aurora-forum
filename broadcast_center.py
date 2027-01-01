"""📢 ЦЕНТР РАССЫЛОК — рабочая рассылка по всем чатам, где реально есть бот.

Что решает (по сравнению со старой рассылкой):

1. Берёт получателей из реестра `bot_chats` (а не из «кто когда-то написал»),
   отдельно умеет каналы, отдельно — личку, отдельно — «всё сразу».
2. Понимает, где бот есть, а где его уже нет: перед отправкой проверяет права,
   мёртвые чаты помечает `is_member=0` и больше в них не пишет.
3. Не падает на флуде: пауза между сообщениями, обработка `retry_after`,
   переезд группы в супергруппу (`migrate_to_chat_id`) и досылка в новый id.
4. Сохраняет очередь в базу (`broadcasts` + `broadcast_targets`), поэтому
   рассылка продолжается после перезапуска бота — никого не пропустит.
5. Прогресс-бар и кнопки «пауза / продолжить / отмена» прямо в сообщении.
6. Каждый чат может отписаться одной кнопкой «🔕 Отключить рассылки».
7. Полный отчёт: доставлено / нет прав / бота нет / ошибки + список проблемных чатов.

Открыть: `/broadcast` (владелец) или кнопка «📢 Рассылка» в админ-панели.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
from db import db
from utils import esc, fmt_dt

log = logging.getLogger("aurelian.broadcast")
router = Router(name="broadcast_center")

def _unsub_price_default() -> int:
    """Цена отписки от рассылки в монетах (0 = отписаться нельзя вообще)."""
    try:
        return max(0, int(os.getenv("BROADCAST_UNSUB_PRICE", "5000")))
    except ValueError:
        return 5000


DEFAULT_SETTINGS = {
    "silent": False,          # без звука
    "protect": False,         # запрет пересылки/сохранения
    # v18.4: бесплатной отписки больше нет. Кнопка появляется только если
    # владелец включит её в панели, и отписка стоит монеты (см. unsub_price).
    "unsub": False,
    "unsub_price": _unsub_price_default(),
    "pin": False,             # закрепить в чате
    "delay": 0.4,             # пауза между получателями
    "ttl": 0,                 # автоудаление через N секунд (0 — не удалять)
}


class BC(StatesGroup):
    content = State()
    button = State()
    schedule = State()


# ═════════════════════════ аудитории ═════════════════════════
async def get_targets(kind: str) -> list[dict]:
    """kind: chats | users | all | channels."""
    out: list[dict] = []
    if kind in ("chats", "all", "channels"):
        types = "('group','supergroup','channel')" if kind != "channels" else "('channel')"
        rows = await ck.fetchall(
            f"SELECT chat_id, title, chat_type, can_send, can_post, is_admin FROM bot_chats "
            f"WHERE is_member=1 AND broadcast_ok=1 AND chat_type IN {types} ORDER BY title")
        for r in rows:
            if r["chat_type"] == "channel" and not (r["can_post"] or r["is_admin"]):
                continue
            if r["chat_type"] != "channel" and not (r["can_send"] or r["is_admin"]):
                continue
            out.append({"chat_id": r["chat_id"], "title": r["title"] or str(r["chat_id"]),
                        "kind": "chat", "type": r["chat_type"]})
    if kind in ("users", "all"):
        bl = {b["user_id"] for b in await db.bl_list()}
        for uid in await db.all_user_ids():
            if uid in bl:
                continue
            out.append({"chat_id": uid, "title": str(uid), "kind": "user", "type": "private"})
    # v19: чаты, оплатившие приоритет, идут первыми (модуль money_v19)
    try:
        import money_v19
        out = await money_v19.sort_targets(out)
    except Exception:  # noqa: BLE001 - модуль может быть отключён
        pass
    return out


async def _counts() -> dict:
    c = await ck.chat_counts()
    users = c["users"]
    off = await ck.fetchone("SELECT COUNT(*) AS n FROM bot_chats WHERE broadcast_ok=0")
    return {"chats": c["groups"] + c["channels"], "alive": c["alive"], "users": users,
            "off": int((off or {}).get("n", 0))}


# ═════════════════════════ главное меню ═════════════════════════
def _main_kb(sel: set[int], settings: dict) -> Kb:
    st = settings or DEFAULT_SETTINGS
    return Kb(inline_keyboard=[
        [Btn(text="🎯 Всё сразу (чаты + личка)", callback_data="bc2:aud:all")],
        [Btn(text="💬 Только чаты и каналы", callback_data="bc2:aud:chats"),
         Btn(text="👤 Только в личку", callback_data="bc2:aud:users")],
        [Btn(text="🗂 Выбрать чаты вручную", callback_data="bc2:pick:groups:0")],
        [Btn(text=f"⚙️ Параметры ({'тихо' if st.get('silent') else 'обычно'}, "
                  f"{'без кнопки отписки' if not st.get('unsub') else 'с отпиской'})",
             callback_data="bc2:set")],
        [Btn(text="📊 История рассылок", callback_data="bc2:hist:0"),
         Btn(text="🩺 Проверить чаты", callback_data="bc2:verify")],
    ])


async def main_text() -> str:
    c = await _counts()
    return (
        "📢 <b>Центр рассылок</b>\n\n"
        f"💬 Чатов и каналов в реестре: <b>{c['chats']}</b>\n"
        f"✅ Доступны для отправки: <b>{c['alive']}</b>\n"
        f"🔕 Отписались: <b>{c['off']}</b>\n"
        f"👤 Пользователей бота: <b>{c['users']}</b>\n\n"
        "1️⃣ Выбери, куда отправляем.\n"
        "2️⃣ Пришли сообщение (текст, фото, видео, файл — с форматированием).\n"
        "3️⃣ Проверь предпросмотр и нажми «🚀 Отправить».\n\n"
        "<i>Рассылка идёт в фоне с паузой, переживает перезапуск бота и умеет "
        "докатываться с того места, где остановилась.</i>"
    )


@router.message(F.text.regexp(r"^/(broadcast|рассылка|bc)(?:\s|$)") | F.text.regexp(r"^\.broadcast(?:\s|$)"))
async def cmd_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    await state.clear()
    await message.answer(await main_text(), reply_markup=_main_kb(set(), DEFAULT_SETTINGS))


@router.callback_query(F.data == "bc2:main")
async def cb_main(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await state.clear()
    await ck.safe_edit(cq.message, await main_text(), _main_kb(set(), DEFAULT_SETTINGS))
    await ck.safe_answer(cq)


# ═════════════════════════ выбор чатов вручную ═════════════════════════
_picked: dict[int, set[int]] = {}


async def _pick_screen(cq: CallbackQuery, mode: str, page: int) -> None:
    kind = "all" if mode == "groups" else mode
    rows = await ck.list_chats(kind=kind, only_alive=True, limit=500)
    sel = _picked.setdefault(cq.from_user.id, set())
    chunk, page, total = ck.paginate(rows, page, 8)
    kb_rows = []
    for r in chunk:
        mark = "✅" if r["chat_id"] in sel else "☑️"
        kb_rows.append([Btn(text=f"{mark} {ck.short(r['title'] or r['chat_id'], 38)}",
                            callback_data=f"bc2:t:{r['chat_id']}:{mode}:{page}")])
    kb_rows.append([Btn(text="✅ Все", callback_data=f"bc2:all:{mode}:{page}"),
                    Btn(text="❌ Снять", callback_data=f"bc2:none:{mode}:{page}")])
    kb_rows.append(ck.pager_row(f"bc2:pick:{mode}", page, total))
    kb_rows.append([Btn(text="▶️ Дальше к сообщению", callback_data="bc2:compose:custom")])
    kb_rows.append([Btn(text="◀️ Меню", callback_data="bc2:main")])
    text = (f"🗂 <b>Выбор чатов</b>\n\nОтмечено: <b>{len(sel)}</b> из {len(rows)}\n"
            "Нажми на чат, чтобы отметить/снять. Потом — «▶️ Дальше».")
    await ck.safe_edit(cq.message, text, Kb(inline_keyboard=kb_rows))


@router.callback_query(F.data.startswith("bc2:pick:"))
async def cb_pick(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, mode, page_s = cq.data.split(":")
    await _pick_screen(cq, mode, int(page_s))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("bc2:t:"))
async def cb_pick_toggle(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, mode, page_s = cq.data.split(":")
    chat_id, page = int(chat_s), int(page_s)
    sel = _picked.setdefault(cq.from_user.id, set())
    if chat_id in sel:
        sel.discard(chat_id)
        await ck.safe_answer(cq, "Снят")
    else:
        sel.add(chat_id)
        await ck.safe_answer(cq, "Отмечен")
    await _pick_screen(cq, mode, page)


@router.callback_query(F.data.startswith("bc2:all:"))
async def cb_pick_all(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, mode, page_s = cq.data.split(":")
    rows = await ck.list_chats(kind="all" if mode == "groups" else mode, only_alive=True, limit=500)
    _picked[cq.from_user.id] = {r["chat_id"] for r in rows}
    await ck.safe_answer(cq, f"Отмечено {len(rows)}")
    await _pick_screen(cq, mode, int(page_s))


@router.callback_query(F.data.startswith("bc2:none:"))
async def cb_pick_none(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, mode, page_s = cq.data.split(":")
    _picked[cq.from_user.id] = set()
    await ck.safe_answer(cq, "Снято")
    await _pick_screen(cq, mode, int(page_s))


# ═════════════════════════ параметры ═════════════════════════
_bc_settings: dict[int, dict] = {}


def _settings(uid: int) -> dict:
    return _bc_settings.setdefault(uid, dict(DEFAULT_SETTINGS))


@router.callback_query(F.data == "bc2:set")
async def cb_settings(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    s = _settings(cq.from_user.id)
    rows = [
        [Btn(text=f"{'✅' if s['silent'] else '❌'} Без звука", callback_data="bc2:s:silent"),
         Btn(text=f"{'✅' if s['protect'] else '❌'} Запрет пересылки", callback_data="bc2:s:protect")],
        [Btn(text=f"{'✅' if s['unsub'] else '❌'} Кнопка «отписаться»", callback_data="bc2:s:unsub"),
         Btn(text=f"{'✅' if s['pin'] else '❌'} Закрепить в чате", callback_data="bc2:s:pin")],
        [Btn(text=f"💰 Цена отписки: {s['unsub_price']:,} монет".replace(",", " "),
             callback_data="bc2:s:unsub_price")],
        [Btn(text=f"⏱ Пауза: {s['delay']} с", callback_data="bc2:s:delay"),
         Btn(text=f"🧹 Автоудаление: {s['ttl'] or 'нет'}", callback_data="bc2:s:ttl")],
        [Btn(text="◀️ Меню", callback_data="bc2:main")],
    ]
    await ck.safe_edit(cq.message,
                       "⚙️ <b>Параметры рассылки</b>\n\n"
                       f"🔇 Без звука: {'да' if s['silent'] else 'нет'}\n"
                       f"🔒 Защита от пересылки: {'да' if s['protect'] else 'нет'}\n"
                       f"🔕 Кнопка отписки в каждом сообщении: {'да' if s['unsub'] else 'нет'}\n"
                       f"💰 Отписка стоит: {s['unsub_price']:,} монет"
                       .replace(",", " ")
                       + (" (кнопки не будет — отписка запрещена)" if int(s['unsub_price']) == 0 else "")
                       + "\n"
                       f"📌 Закреплять в чатах: {'да' if s['pin'] else 'нет'}\n"
                       f"⏱ Пауза между получателями: {s['delay']} с\n"
                       f"🧹 Автоудаление сообщения: {str(s['ttl']) + ' с' if s['ttl'] else 'выключено'}",
                       Kb(inline_keyboard=rows))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("bc2:s:"))
async def cb_setting_toggle(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    field = cq.data.split(":")[2]
    s = _settings(cq.from_user.id)
    if field in ("silent", "protect", "unsub", "pin"):
        s[field] = not s[field]
    elif field == "delay":
        s["delay"] = {0.2: 0.4, 0.4: 0.8, 0.8: 1.5, 1.5: 3.0, 3.0: 0.2}.get(s["delay"], 0.4)
    elif field == "ttl":
        s["ttl"] = {0: 300, 300: 3600, 3600: 86400, 86400: 0}.get(s["ttl"], 0)
    elif field == "unsub_price":
        # 0 = отписаться нельзя вообще (кнопка не показывается), 5000 — по умолчанию
        s["unsub_price"] = {0: 1000, 1000: 2500, 2500: 5000, 5000: 10000,
                            10000: 25000, 25000: 0}.get(int(s.get("unsub_price") or 0), 5000)
    await cb_settings(cq)


# ═════════════════════════ приём контента ═════════════════════════
@router.callback_query(F.data.startswith("bc2:aud:"))
async def cb_audience(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    kind = cq.data.split(":")[2]
    targets = await get_targets(kind)
    if not targets:
        return await ck.safe_answer(cq, "Некому отправлять — реестр пуст", True)
    await state.set_state(BC.content)
    await state.update_data(kind=kind, picked=None)
    await ck.safe_edit(cq.message,
                       f"✍️ <b>Пришли сообщение для рассылки</b>\n\n"
                       f"Получателей: <b>{len(targets)}</b>\n"
                       "Можно текст с форматированием, фото, видео, документ или гифку — "
                       "уйдёт ровно так, как ты отправишь.",
                       Kb(inline_keyboard=[[Btn(text="❌ Отмена", callback_data="bc2:main")]]))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("bc2:compose:"))
async def cb_compose_custom(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    picked = _picked.get(cq.from_user.id, set())
    if not picked:
        return await ck.safe_answer(cq, "Сначала отметь хотя бы один чат", True)
    await state.set_state(BC.content)
    await state.update_data(kind="custom", picked=list(picked))
    await ck.safe_edit(cq.message,
                       f"✍️ <b>Пришли сообщение</b>\n\nВыбранных чатов: <b>{len(picked)}</b>\n"
                       "<i>Отправь текст/фото/файл — дальше предпросмотр и подтверждение.</i>",
                       Kb(inline_keyboard=[[Btn(text="❌ Отмена", callback_data="bc2:main")]]))
    await ck.safe_answer(cq)


@router.message(BC.content)
async def msg_content(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    data = await state.get_data()
    kind, picked = data.get("kind", "all"), data.get("picked")
    if kind == "custom" and picked:
        targets = []
        for cid in picked:
            row = await ck.chat_row(cid)
            targets.append({"chat_id": cid, "kind": "chat", "title": (row or {}).get("title", str(cid))})
    else:
        targets = await get_targets(kind)
    if not targets:
        await state.clear()
        return await message.answer("❌ Получателей нет", reply_markup=Kb(
            inline_keyboard=[[Btn(text="◀️ Меню", callback_data="bc2:main")]]))
    await state.update_data(src_chat=message.chat.id, src_msg=message.message_id, total=len(targets))
    s = _settings(message.from_user.id)
    preview = await message.answer("👀 <b>Предпросмотр</b> — так увидят получатели:")
    try:
        await message.bot.copy_message(message.chat.id, message.chat.id, message.message_id)
    except Exception:  # noqa: BLE001
        pass
    chats = sum(1 for t in targets if t["kind"] == "chat")
    users = len(targets) - chats
    kb = Kb(inline_keyboard=[
        [Btn(text="🚀 Отправить сейчас", callback_data="bc2:go"),
         Btn(text="⏱ Запланировать", callback_data="bc2:plan")],
        [Btn(text="⚙️ Параметры", callback_data="bc2:set"),
         Btn(text="❌ Отмена", callback_data="bc2:main")],
    ])
    await message.answer(
        f"📢 <b>Готово к отправке</b>\n\n"
        f"💬 Чатов/каналов: <b>{chats}</b>\n👤 В личку: <b>{users}</b>\n"
        f"Всего: <b>{len(targets)}</b>\n\n"
        f"🔇 без звука: {'да' if s['silent'] else 'нет'} · "
        f"🔕 кнопка отписки: {'да' if s['unsub'] else 'нет'} · "
        f"📌 закрепление: {'да' if s['pin'] else 'нет'} · "
        f"⏱ пауза {s['delay']} с", reply_markup=kb)
    if preview:
        try:
            await preview.delete()
        except Exception:  # noqa: BLE001
            pass


# ═════════════════════════ запуск ═════════════════════════
async def _create_broadcast(actor_id: int, kind: str, src_chat: int, src_msg: int,
                            targets: list[dict], settings: dict) -> int:
    bid = await ck.insert(
        "broadcasts", actor_id=actor_id, kind=kind, src_chat=src_chat, src_msg=src_msg,
        payload=json.dumps({"targets_hint": kind}, ensure_ascii=False),
        settings=json.dumps(settings, ensure_ascii=False), status="running",
        total=len(targets), sent=0, failed=0, skipped=0,
        created_at=ck.now(), started_at=ck.now())
    for t in targets:
        await ck.execute(
            "INSERT INTO broadcast_targets (bid, chat_id, kind, status, ts) VALUES (?,?,?, 'pending', ?)",
            (bid, t["chat_id"], t["kind"], ck.now()), commit=False)
    await db.conn.commit()
    return bid


@router.callback_query(F.data == "bc2:go")
async def cb_go(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    data = await state.get_data()
    await state.clear()
    src_chat, src_msg = data.get("src_chat"), data.get("src_msg")
    kind, picked = data.get("kind", "all"), data.get("picked")
    if not src_msg:
        return await ck.safe_answer(cq, "Сообщение потерялось — начни заново", True)
    if kind == "custom" and picked:
        targets = [{"chat_id": cid, "kind": "chat"} for cid in picked]
    else:
        targets = await get_targets(kind)
    if not targets:
        return await ck.safe_answer(cq, "Некому отправлять", True)
    s = _settings(cq.from_user.id)
    bid = await _create_broadcast(cq.from_user.id, kind, src_chat, src_msg, targets, s)
    progress = await ck.send_safe(
        bot, cq.from_user.id,
        f"🚀 <b>Рассылка #{bid} запущена</b>\n\n{ck.bar(0, len(targets))} 0/{len(targets)}",
        kb=Kb(inline_keyboard=[[
            Btn(text="⏸ Пауза", callback_data=f"bc2:pause:{bid}"),
            Btn(text="⛔ Отмена", callback_data=f"bc2:abort:{bid}")]]))
    if progress:
        await ck.execute("UPDATE broadcasts SET progress_chat=?, progress_msg=? WHERE id=?",
                         (progress.chat.id, progress.message_id, bid))
    asyncio.create_task(run_broadcast(bot, bid))
    await ck.safe_edit(cq.message, f"📢 Рассылка #{bid} пошла по {len(targets)} получателям.\n"
                                   "Прогресс — в отдельном сообщении, его можно поставить на паузу.")
    await ck.safe_answer(cq, "Запущено")


@router.callback_query(F.data.startswith("bc2:pause:"))
async def cb_pause(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    bid = int(cq.data.split(":")[2])
    row = await ck.fetchone("SELECT status FROM broadcasts WHERE id=?", (bid,))
    if not row:
        return await ck.safe_answer(cq, "Нет такой рассылки", True)
    if row["status"] == "running":
        await ck.execute("UPDATE broadcasts SET status='paused' WHERE id=?", (bid,))
        await ck.safe_answer(cq, "⏸ Пауза — продолжить можно кнопкой ниже", True)
    elif row["status"] == "paused":
        await ck.execute("UPDATE broadcasts SET status='running' WHERE id=?", (bid,))
        await ck.safe_answer(cq, "▶️ Продолжаю", True)
        asyncio.create_task(run_broadcast(cq.bot, bid))
    else:
        await ck.safe_answer(cq, f"Статус: {row['status']}", True)


@router.callback_query(F.data.startswith("bc2:abort:"))
async def cb_abort(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    bid = int(cq.data.split(":")[2])
    await ck.execute("UPDATE broadcasts SET status='cancelled', finished_at=? WHERE id=?", (ck.now(), bid))
    await ck.safe_answer(cq, "⛔ Отменено", True)


@router.callback_query(F.data.startswith("bc2:resume:"))
async def cb_resume(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    bid = int(cq.data.split(":")[2])
    await ck.execute("UPDATE broadcasts SET status='running' WHERE id=?", (bid,))
    asyncio.create_task(run_broadcast(bot, bid))
    await ck.safe_answer(cq, "▶️ Продолжаю", True)


# ═════════════════════════ кнопка отписки ═════════════════════════
@router.callback_query(F.data.startswith("bc2:off:"))
async def cb_unsubscribe(cq: CallbackQuery, bot: Bot):
    """Отписка от рассылки — только платная (v18.4).

    Деньги списываются с того админа чата, кто нажал кнопку. Владелец бота
    отписывает любой чат бесплатно (отладка). Цена берётся из callback_data,
    поэтому работает даже после перезапуска бота.
    """
    parts = cq.data.split(":")
    chat_id = int(parts[2])
    try:
        price = int(parts[3]) if len(parts) > 3 else _unsub_price_default()
    except ValueError:
        price = _unsub_price_default()
    price = max(0, price)

    is_target_chat = getattr(cq.message, "chat", None) is not None and cq.message.chat.id == chat_id
    if is_target_chat and not await ck.is_chat_admin(bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Отключить рассылку может только админ чата", True)

    if price <= 0:
        return await ck.safe_answer(cq, "🔒 Кнопка отписки отключена — рассылки обязательны", True)

    if cq.from_user.id == config.OWNER_ID:
        await ck.set_chat_flags(chat_id, broadcast_ok=0)
        await ck.log_chat_event(chat_id, "broadcast_off", cq.from_user.id, "владелец, бесплатно")
        return await ck.safe_answer(cq, "🔕 Чат отписан от рассылок (владелец — бесплатно)", True)

    balance = 0
    try:
        prof = await ck.fetchone("SELECT coins FROM profiles WHERE user_id=?", (cq.from_user.id,))
        balance = int((prof or {}).get("coins") or 0)
    except Exception:  # noqa: BLE001 - баланс не должен ломать отписку
        balance = 0

    if balance < price:
        return await ck.safe_answer(
            cq,
            f"💰 Отписка стоит {price:,} монет.".replace(",", " ")
            + f" У тебя {balance:,}.".replace(",", " ") + " Не хватает.",
            True,
        )

    paid = False
    try:
        paid = await db.take_coins(cq.from_user.id, price)
    except Exception as exc:  # noqa: BLE001
        log.warning("Оплата отписки не прошла: %s", exc)
        paid = False
    if not paid:
        return await ck.safe_answer(cq, "💰 Не удалось списать монеты — попробуй ещё раз", True)

    await ck.set_chat_flags(chat_id, broadcast_ok=0)
    await ck.log_chat_event(chat_id, "broadcast_off", cq.from_user.id, f"оплачено {price} монет")
    await ck.safe_answer(
        cq,
        f"🔕 Чат отписан от рассылок. Списано {price:,} монет.".replace(",", " "),
        True,
    )


# ═════════════════════════ сам отправщик ═════════════════════════
async def _send_one(bot: Bot, bid: int, target, src_chat: int, src_msg: int, settings: dict) -> tuple[str, str]:
    chat_id, kind = target["chat_id"], target["kind"]
    kb = None
    if settings.get("unsub") and kind == "chat":
        price = int(settings.get("unsub_price") or 0)
        # цена 0 = отписаться нельзя вообще, кнопку не показываем
        if price > 0:
            kb = Kb(inline_keyboard=[[Btn(
                text=f"🔕 Отписаться от рассылок — {price:,} монет".replace(",", " "),
                callback_data=f"bc2:off:{chat_id}:{price}",
            )]])
    target_id = chat_id
    for attempt in range(3):
        try:
            msg = await bot.copy_message(
                target_id, src_chat, src_msg,
                reply_markup=kb,
                disable_notification=bool(settings.get("silent")),
                protect_content=bool(settings.get("protect")),
            )
            if settings.get("pin") and kind == "chat":
                try:
                    await bot.pin_chat_message(target_id, msg.message_id, disable_notification=True)
                except Exception:  # noqa: BLE001
                    pass
            if settings.get("ttl"):
                asyncio.create_task(_auto_delete(bot, target_id, msg.message_id, int(settings["ttl"])))
            return "ok", ""
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            continue
        except TelegramAPIError as exc:
            new_id = getattr(exc, "migrate_to_chat_id", None)
            if new_id:
                await ck.migrate_chat_ids(target_id, new_id)
                target_id = new_id
                continue
            kind_err = ck.classify_error(exc)
            if kind_err == "gone" and kind == "chat":
                await ck.set_chat_flags(chat_id, is_member=0)
                await ck.log_chat_event(chat_id, "bot_removed", 0, "рассылка")
            return ("gone" if kind_err == "gone" else kind_err, str(exc)[:120])
        except Exception as exc:  # noqa: BLE001
            return "fail", str(exc)[:120]
    return "fail", "не удалось после 3 попыток"


async def _auto_delete(bot: Bot, chat_id: int, message_id: int, after: int) -> None:
    await asyncio.sleep(after)
    await ck.safe_delete_id(bot, chat_id, message_id)


async def run_broadcast(bot: Bot, bid: int) -> None:
    """Отправляет всё, что ещё pending. Идемпотентно: можно вызывать повторно."""
    row = await ck.fetchone("SELECT * FROM broadcasts WHERE id=?", (bid,))
    if not row:
        return
    settings = DEFAULT_SETTINGS | json.loads(row["settings"] or "{}")
    src_chat, src_msg = int(row["src_chat"]), int(row["src_msg"])
    stats = {"ok": 0, "gone": 0, "norights": 0, "fail": 0, "flood": 0}
    problems: list[str] = []
    delay = float(settings.get("delay") or 0.4)

    while True:
        state = await ck.fetchone("SELECT status, sent, failed, skipped, total, progress_chat, progress_msg "
                                  "FROM broadcasts WHERE id=?", (bid,))
        if not state or state["status"] not in ("running",):
            return
        pending = await ck.fetchall(
            "SELECT id, chat_id, kind FROM broadcast_targets WHERE bid=? AND status='pending' LIMIT 25", (bid,))
        if not pending:
            break
        for t in pending:
            state = await ck.fetchone("SELECT status FROM broadcasts WHERE id=?", (bid,))
            if not state or state["status"] != "running":
                return
            res, why = await _send_one(bot, bid, t, src_chat, src_msg, settings)
            stats[res] = stats.get(res, 0) + 1
            await ck.execute("UPDATE broadcast_targets SET status=?, error=?, ts=? WHERE id=?",
                             (res, why, ck.now(), t["id"]))
            field = "sent" if res == "ok" else ("skipped" if res in ("gone", "norights") else "failed")
            await ck.execute(f"UPDATE broadcasts SET {field}={field}+1 WHERE id=?", (bid,))
            if res in ("gone", "norights") and len(problems) < 20:
                title = ""
                chat = await ck.chat_row(t["chat_id"])
                title = (chat or {}).get("title") or str(t["chat_id"])
                problems.append(f"• {esc(title)} — {esc(why)}")
            await asyncio.sleep(delay)
        await _update_progress(bot, bid)

    done = await ck.fetchone("SELECT sent, failed, skipped, total, progress_chat, progress_msg, actor_id FROM broadcasts WHERE id=?", (bid,))
    await ck.execute("UPDATE broadcasts SET status='done', finished_at=? WHERE id=?", (ck.now(), bid))
    if not done:
        return
    text = (f"✅ <b>Рассылка #{bid} завершена</b>\n\n"
            f"📬 Доставлено: <b>{done['sent']}</b>\n"
            f"🚫 Бот вышел/заблокирован: {done['skipped']}\n"
            f"🔕 Нет прав: {stats.get('norights', 0)}\n"
            f"⚠️ Ошибок: {done['failed']}")
    if problems:
        text += "\n\n<b>Проблемные чаты:</b>\n" + "\n".join(problems[:15])
    kb = Kb(inline_keyboard=[
        [Btn(text="🔁 Повторить по ошибкам", callback_data=f"bc2:retry:{bid}")],
        [Btn(text="📊 История", callback_data="bc2:hist:0")],
    ])
    if done.get("progress_chat") and done.get("progress_msg"):
        try:
            await bot.edit_message_text(text, done["progress_chat"], done["progress_msg"], reply_markup=kb)
            return
        except Exception:  # noqa: BLE001
            pass
    await ck.send_safe(bot, done["actor_id"], text, kb)


async def _update_progress(bot: Bot, bid: int) -> None:
    row = await ck.fetchone("SELECT sent, failed, skipped, total, progress_chat, progress_msg FROM broadcasts WHERE id=?", (bid,))
    if not row or not row.get("progress_chat") or not row.get("progress_msg"):
        return
    done = int(row["sent"]) + int(row["failed"]) + int(row["skipped"])
    try:
        await bot.edit_message_text(
            f"📢 <b>Рассылка #{bid}</b>\n\n{ck.bar(done, row['total'])} {done}/{row['total']}\n"
            f"📬 {row['sent']} · ⚠️ {row['failed']} · 🚫 {row['skipped']}",
            row["progress_chat"], row["progress_msg"],
            reply_markup=Kb(inline_keyboard=[[
                Btn(text="⏸ Пауза", callback_data=f"bc2:pause:{bid}"),
                Btn(text="⛔ Отмена", callback_data=f"bc2:abort:{bid}")]]))
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data.startswith("bc2:retry:"))
async def cb_retry(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    old = int(cq.data.split(":")[2])
    row = await ck.fetchone("SELECT * FROM broadcasts WHERE id=?", (old,))
    if not row:
        return await ck.safe_answer(cq, "Нет такой рассылки", True)
    targets = await ck.fetchall(
        "SELECT chat_id, kind FROM broadcast_targets WHERE bid=? AND status NOT IN ('ok')", (old,))
    if not targets:
        return await ck.safe_answer(cq, "Ошибок нет — всё доставлено", True)
    bid = await ck.insert(
        "broadcasts", actor_id=cq.from_user.id, kind=row["kind"], src_chat=row["src_chat"],
        src_msg=row["src_msg"], payload="", settings=row["settings"], status="running",
        total=len(targets), created_at=ck.now(), started_at=ck.now())
    for t in targets:
        await ck.execute("INSERT INTO broadcast_targets (bid, chat_id, kind, status, ts) VALUES (?,?,?, 'pending', ?)",
                         (bid, t["chat_id"], t["kind"], ck.now()), commit=False)
    await db.conn.commit()
    asyncio.create_task(run_broadcast(bot, bid))
    await ck.safe_answer(cq, f"🔁 Новый проход #{bid}: {len(targets)} получателей", True)


# ═════════════════════════ история и проверка ═════════════════════════
@router.callback_query(F.data.startswith("bc2:hist:"))
async def cb_history(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    page = int(cq.data.split(":")[2])
    rows = await ck.fetchall("SELECT * FROM broadcasts ORDER BY id DESC LIMIT 200")
    chunk, page, total = ck.paginate(rows, page, 5)
    lines = ["📊 <b>История рассылок</b>\n"]
    kb_rows = []
    if not rows:
        lines.append("Пока не было ни одной рассылки.")
    for r in chunk:
        status = {"running": "🚀 идёт", "paused": "⏸ пауза", "done": "✅ готово",
                  "cancelled": "⛔ отменена", "draft": "📝 черновик"}.get(r["status"], r["status"])
        lines.append(f"#{r['id']} · {status} · 📬 {r['sent']}/{r['total']} · "
                     f"⚠️ {r['failed']} · {fmt_dt(r['created_at'])}")
        kb_rows.append([Btn(text=f"#{r['id']} — открыть", callback_data=f"bc2:view:{r['id']}")])
    kb_rows.append(ck.pager_row("bc2:hist", page, total))
    kb_rows.append([Btn(text="◀️ Меню", callback_data="bc2:main")])
    await ck.safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=kb_rows))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("bc2:view:"))
async def cb_view(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    bid = int(cq.data.split(":")[2])
    r = await ck.fetchone("SELECT * FROM broadcasts WHERE id=?", (bid,))
    if not r:
        return await ck.safe_answer(cq, "Нет такой", True)
    bad = await ck.fetchall(
        "SELECT chat_id, status, error FROM broadcast_targets WHERE bid=? AND status!='ok' LIMIT 20", (bid,))
    lines = [f"📢 <b>Рассылка #{bid}</b>",
             f"Статус: <b>{r['status']}</b>",
             f"Всего: {r['total']} · 📬 {r['sent']} · ⚠️ {r['failed']} · 🚫 {r['skipped']}",
             f"Создана: {fmt_dt(r['created_at'])}",
             f"Завершена: {fmt_dt(r['finished_at']) if r['finished_at'] else '—'}"]
    if bad:
        lines.append("\n<b>Не доставлено:</b>")
        for b in bad:
            chat = await ck.chat_row(b["chat_id"])
            title = (chat or {}).get("title") or str(b["chat_id"])
            lines.append(f"• {esc(title)} — {esc(b['status'])} {esc(b['error'])}")
    rows = [[Btn(text="◀️ История", callback_data="bc2:hist:0")]]
    if r["status"] in ("paused", "running"):
        rows.insert(0, [Btn(text="🔁 Продолжить", callback_data=f"bc2:resume:{bid}")])
    if r["status"] in ("done", "cancelled"):
        rows.insert(0, [Btn(text="🔁 Повторить по ошибкам", callback_data=f"bc2:retry:{bid}")])
    await ck.safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await ck.safe_answer(cq)


@router.callback_query(F.data == "bc2:verify")
async def cb_verify(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await ck.safe_answer(cq, "🩺 Проверяю доступность чатов… (до 60)")
    rows = await ck.fetchall("SELECT chat_id FROM bot_chats WHERE is_member=1 ORDER BY COALESCE(last_verified,0) LIMIT 60")
    alive = dead = 0
    for r in rows:
        res = await ck.refresh_bot_rights(bot, r["chat_id"])
        alive += bool(res)
        dead += (not res)
        await asyncio.sleep(0.15)
    await ck.send_safe(bot, cq.from_user.id,
                       f"🩺 <b>Проверка завершена</b>\n\n✅ На связи: {alive}\n🚫 Недоступны: {dead}\n\n"
                       "Недоступные помечены в реестре и больше не получают рассылки.")


# ═════════════════════════ восстановление после перезапуска ═════════════════════════
async def resume_pending(bot: Bot) -> None:
    """Ищет незавершённые рассылки. Одну — продолжает сам, о других спрашивает."""
    try:
        rows = await ck.fetchall("SELECT id, status FROM broadcasts WHERE status IN ('running','paused') ORDER BY id DESC")
    except Exception as exc:  # noqa: BLE001
        log.debug("resume_pending: %s", exc)
        return
    for i, r in enumerate(rows):
        if i == 0 and r["status"] == "running":
            log.info("Продолжаю незавершённую рассылку #%s", r["id"])
            await ck.execute("UPDATE broadcasts SET progress_chat=0, progress_msg=0 WHERE id=?", (r["id"],))
            asyncio.create_task(run_broadcast(bot, r["id"]))
            continue
        await ck.send_safe(bot, config.OWNER_ID,
                           f"📢 Незавершённая рассылка #{r['id']} (статус: {r['status']}).\nПродолжить?",
                           kb=Kb(inline_keyboard=[[
                               Btn(text="▶️ Продолжить", callback_data=f"bc2:resume:{r['id']}"),
                               Btn(text="⛔ Отменить", callback_data=f"bc2:abort:{r['id']}")]]))


async def init_broadcast_center() -> None:
    log.info("Центр рассылок готов")
