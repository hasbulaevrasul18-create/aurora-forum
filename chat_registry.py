"""🛰 Реестр чатов — бот ЗНАЕТ, в каких чатах и каналах он состоит.

Зачем: у Telegram нет метода «дай список всех чатов, где есть бот». Единственный
надёжный способ — запоминать каждый апдейт и отдельно проверять права через API.
Этот модуль делает ровно это:

• `ChatRegistryMiddleware` — на каждом сообщении/нажатии/событии участника
  записывает чат в таблицу `bot_chats` (название, тип, @username, время).
• `my_chat_member` — момент, когда бота добавили/выгнали/повысили: мгновенно
  обновляет запись (is_member, is_admin, права).
• `refresh_bot_rights` — реальный опрос Telegram: остался ли бот в чате, может ли
  писать/удалять/закреплять/банить. Мёртвые чаты помечаются, а не удаляются.
• `registry_watcher` — раз в несколько часов сам проверяет пачку чатов.
• `/chats` — инлайн-панель владельца: список чатов, карточка, проверка, тест-сообщение,
  выход из чата, снятие с рассылки.
• `.here` / `/chatinfo` — карточка текущего чата (ID, права бота, защита, рассылка).
"""
from __future__ import annotations

import asyncio
import logging

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton as Btn
from aiogram.types import InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
from utils import esc, fmt_dt

log = logging.getLogger("aurelian.chat_registry")
router = Router(name="chat_registry")

GROUPISH = (ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL)


class RegistryFSM(StatesGroup):
    add_chat = State()


# ═════════════════════════ middleware ═════════════════════════
class ChatRegistryMiddleware(BaseMiddleware):
    """Регистрирует любой чат, из которого пришёл апдейт. Максимально дешёвая."""

    def __init__(self) -> None:
        self._touched: dict[int, float] = {}

    async def __call__(self, handler, event, data):
        try:
            chat = getattr(event, "chat", None)
            if chat is not None and getattr(chat, "type", None) in GROUPISH:
                now = ck.now()
                # не дёргаем базу чаще, чем раз в 5 минут на чат — на каждый апдейт это дорого
                if now - self._touched.get(chat.id, 0) > 300:
                    self._touched[chat.id] = now
                    await ck.register_chat(
                        chat.id,
                        title=getattr(chat, "title", "") or "",
                        chat_type=chat.type.value if hasattr(chat.type, "value") else str(chat.type),
                        username=getattr(chat, "username", "") or "",
                        source="update",
                    )
                    # канал подтверждает своё существование постом — сразу проверим права
                    if chat.type == ChatType.CHANNEL:
                        await ck.refresh_bot_rights(event.bot, chat.id)
        except Exception:  # noqa: BLE001 — реестр никогда не должен ломать обработку
            pass
        return await handler(event, data)


class MembershipMiddleware(BaseMiddleware):
    """Ловит my_chat_member / chat_member: добавление, удаление, повышение бота."""

    async def __call__(self, handler, event, data):
        try:
            if isinstance(event, ChatMemberUpdated):
                await _apply_membership(event)
        except Exception:  # noqa: BLE001
            pass
        return await handler(event, data)


async def _apply_membership(ev: ChatMemberUpdated) -> None:
    chat = ev.chat
    if chat.type not in GROUPISH:
        return
    new = ev.new_chat_member
    old = ev.old_chat_member
    status = new.status
    in_chat = status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR,
                         ChatMemberStatus.CREATOR, ChatMemberStatus.RESTRICTED)
    flags = ck._rights_flags(new)
    await ck.register_chat(chat.id, chat.title or "", ck.type_str(chat.type),
                           getattr(chat, "username", "") or "", source="my_chat_member",
                           is_member=int(in_chat))
    await ck.set_chat_flags(chat.id, is_member=int(in_chat), last_verified=ck.now(), **flags)
    kind = "bot_added"
    if old.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED) and in_chat:
        kind = "bot_added"
    elif in_chat and status == ChatMemberStatus.ADMINISTRATOR and old.status != ChatMemberStatus.ADMINISTRATOR:
        kind = "bot_promoted"
    elif not in_chat:
        kind = "bot_removed"
    await ck.log_chat_event(chat.id, kind, ev.from_user.id if ev.from_user else 0,
                            f"{old.status} -> {status}")
    log.info("Реестр: %s — %s (%s)", chat.id, kind, chat.title)
    # мгновенно перепроверяем реальные права
    if in_chat:
        try:
            await ck.refresh_bot_rights(ev.bot, chat.id)
        except Exception:  # noqa: BLE001
            pass


# ═════════════════════════ фоновый обход ═════════════════════════
async def registry_watcher(bot: Bot, interval: int = 6 * 3600) -> None:
    """Периодически проверяет права бота в чатах и убирает «мёртвые» из рассылки."""
    await asyncio.sleep(90)  # не мешаем старту бота
    while True:
        try:
            rows = await ck.fetchall(
                "SELECT chat_id FROM bot_chats WHERE is_member=1 ORDER BY COALESCE(last_verified,0) ASC LIMIT 40"
            )
            for row in rows:
                await ck.refresh_bot_rights(bot, row["chat_id"])
                await asyncio.sleep(0.25)
            log.info("Реестр чатов: проверено %s чатов", len(rows))
        except Exception as exc:  # noqa: BLE001
            log.warning("registry_watcher: %s", exc)
        await asyncio.sleep(interval)


# ═════════════════════════ панель /chats ═════════════════════════
FILTERS = {
    "groups": "💬 Группы",
    "channels": "📣 Каналы",
    "all": "🌐 Все",
}


async def _list_screen(flt: str = "groups", page: int = 0) -> tuple[str, Kb]:
    counts = await ck.chat_counts()
    rows = await ck.list_chats(kind=flt, only_alive=False, limit=500)
    alive = [r for r in rows if r["is_member"]]
    dead = [r for r in rows if not r["is_member"]]
    items = alive + dead
    chunk, page, total = ck.paginate(items, page, 7)
    text = (
        "🛰 <b>Реестр чатов</b>\n\n"
        f"💬 Групп: <b>{counts['groups']}</b>   📣 Каналов: <b>{counts['channels']}</b>\n"
        f"✅ На связи: <b>{len(alive)}</b>   🚫 Бот вышел/выгнан: <b>{len(dead)}</b>\n"
        f"👤 Пользователей бота: <b>{counts['users']}</b>\n\n"
        f"Фильтр: <b>{FILTERS.get(flt, flt)}</b> — {len(items)} шт.\n"
        "<i>Бот узнаёт о чате, когда в нём появляется активность или когда его добавили.</i>"
    )
    kb_rows = [[Btn(text=("✅ " if f == flt else "") + label, callback_data=f"crm:list:{f}:0")
                for f, label in FILTERS.items()]]
    for r in chunk:
        mark = "✅" if r["is_member"] else "🚫"
        adm = " 👑" if r["is_admin"] else ""
        bc = "" if r["broadcast_ok"] else " 🔕"
        title = ck.short(r["title"] or r["username"] or str(r["chat_id"]), 32)
        kb_rows.append([Btn(text=f"{mark}{adm}{title}{bc}", callback_data=f"crm:chat:{r['chat_id']}")])
    kb_rows.append(ck.pager_row(f"crm:page:{flt}", page, total))
    kb_rows.append([
        Btn(text="🔄 Проверить все", callback_data="crm:verify"),
        Btn(text="🧭 Найти новые", callback_data="crm:hint"),
    ])
    kb_rows.append([Btn(text="➕ Добавить чат вручную", callback_data="crm:add")])
    return text, Kb(inline_keyboard=kb_rows)


@router.message(Command("chats", "чаты", "chatlist"))
async def cmd_chats(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    text, kb = await _list_screen("groups", 0)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("crm:list:"))
async def cb_list(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, flt, page = cq.data.split(":")
    text, kb = await _list_screen(flt, int(page))
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("crm:page:"))
async def cb_page(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, flt, page = cq.data.split(":")
    if page == "noop":
        return await ck.safe_answer(cq)
    text, kb = await _list_screen(flt, int(page))
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq)


async def _chat_card(chat_id: int) -> tuple[str, Kb]:
    row = await ck.chat_row(chat_id)
    if not row:
        return "❓ Чата нет в реестре", Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="crm:list:groups:0")]])
    guard = await ck.fetchone("SELECT * FROM guard_v2 WHERE chat_id=?", (chat_id,)) or {}
    text = (
        f"🛰 <b>{esc(row['title'] or '—')}</b>\n"
        f"{'@' + row['username'] if row['username'] else '<i>без @username</i>'}\n\n"
        f"🆔 <code>{row['chat_id']}</code>\n"
        f"🏷 Тип: <b>{esc(row['chat_type'])}</b>\n"
        f"👋 Бот в чате: {'✅ да' if row['is_member'] else '🚫 нет'}\n"
        f"👑 Бот админ: {'✅ да' if row['is_admin'] else '❌ нет'}\n\n"
        f"<b>Права бота:</b>\n"
        f"✍️ писать: {'✅' if row['can_send'] else '❌'}   "
        f"🗑 удалять: {'✅' if row['can_delete'] else '❌'}   "
        f"📌 закреплять: {'✅' if row['can_pin'] else '❌'}\n"
        f"🚫 банить: {'✅' if row['can_restrict'] else '❌'}   "
        f"📣 постить: {'✅' if row['can_post'] else '❌'}\n\n"
        f"📢 Рассылка: {'✅ разрешена' if row['broadcast_ok'] else '🔕 отключена'}\n"
        f"🛡 Защита: {'✅ включена' if guard.get('enabled') else '❌ выключена'}\n"
        f"👀 Замечен: {fmt_dt(row['last_seen']) if row['last_seen'] else '—'}\n"
        f"🔎 Проверен: {fmt_dt(row['last_verified']) if row['last_verified'] else '—'}"
    )
    if row["migrated_to"]:
        text += f"\n♻️ Переехал в <code>{row['migrated_to']}</code>"
    kb = Kb(inline_keyboard=[
        [Btn(text="🔄 Проверить права", callback_data=f"crm:re:{chat_id}")],
        [Btn(text=("🔕 Отключить рассылку" if row["broadcast_ok"] else "📢 Включить рассылку"),
             callback_data=f"crm:bc:{chat_id}"),
         Btn(text=("🛡 В защиту" if guard.get("enabled") else "🛡 Включить защиту"), callback_data=f"crm:gd:{chat_id}")],
        [Btn(text="✉️ Тест-сообщение", callback_data=f"crm:test:{chat_id}"),
         Btn(text="🚪 Выйти из чата", callback_data=f"crm:leave:{chat_id}")],
        [Btn(text="📜 События", callback_data=f"crm:ev:{chat_id}")],
        [Btn(text="◀️ Назад", callback_data="crm:list:groups:0")],
    ])
    return text, kb


@router.callback_query(F.data.startswith("crm:chat:"))
async def cb_chat(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    text, kb = await _chat_card(chat_id)
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("crm:re:"))
async def cb_refresh(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    res = await ck.refresh_bot_rights(bot, chat_id)
    await ck.safe_answer(cq, "✅ Права обновлены" if res else "❌ Чат недоступен или бот не в нём", not res)
    text, kb = await _chat_card(chat_id)
    await ck.safe_edit(cq.message, text, kb)


@router.callback_query(F.data.startswith("crm:bc:"))
async def cb_toggle_bc(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    row = await ck.chat_row(chat_id)
    await ck.set_chat_flags(chat_id, broadcast_ok=int(not row["broadcast_ok"]))
    text, kb = await _chat_card(chat_id)
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq, "Готово")


@router.callback_query(F.data.startswith("crm:gd:"))
async def cb_toggle_guard(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    import guard_pro
    guard = await guard_pro.get_guard(chat_id)
    await guard_pro.patch_guard(chat_id, cq.from_user.id, enabled=0 if guard["enabled"] else 1)
    await ck.safe_answer(cq, "🛡 Защита включена" if not guard["enabled"] else "Защита выключена")
    text, kb = await _chat_card(chat_id)
    await ck.safe_edit(cq.message, text, kb)


@router.callback_query(F.data.startswith("crm:test:"))
async def cb_test(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    msg = await ck.send_safe(bot, chat_id, "🧪 <b>Тест связи</b> от владельца — бот видит этот чат и может писать.")
    await ck.safe_answer(cq, "✅ Отправлено" if msg else "❌ Не смог написать в чат", msg is None)


@router.callback_query(F.data.startswith("crm:leave:"))
async def cb_leave(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    ok, err = True, ""
    try:
        await bot.leave_chat(chat_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("leave_chat %s: %s", chat_id, exc)
        ok, err = False, str(exc)
    await ck.set_chat_flags(chat_id, is_member=0)
    await ck.log_chat_event(chat_id, "bot_left", cq.from_user.id, "manual")
    await ck.safe_answer(cq, "🚪 Вышел из чата" if ok else f"❌ {err}"[:190], not ok)
    text, kb = await _chat_card(chat_id)
    await ck.safe_edit(cq.message, text, kb)


@router.callback_query(F.data.startswith("crm:ev:"))
async def cb_events(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    rows = await ck.fetchall(
        "SELECT kind, user_id, details, ts FROM chat_events WHERE chat_id=? ORDER BY id DESC LIMIT 15", (chat_id,))
    lines = ["📜 <b>События чата</b>\n"]
    if not rows:
        lines.append("Пока пусто.")
    for r in rows:
        lines.append(f"• {fmt_dt(r['ts'])} — <b>{esc(r['kind'])}</b> {esc(r['details'])}")
    await ck.safe_edit(cq.message, "\n".join(lines),
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"crm:chat:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.callback_query(F.data == "crm:verify")
async def cb_verify_all(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await ck.safe_answer(cq, "Проверяю…")
    rows = await ck.fetchall("SELECT chat_id FROM bot_chats ORDER BY COALESCE(last_verified,0) ASC LIMIT 60")
    ok, dead = 0, 0
    for r in rows:
        res = await ck.refresh_bot_rights(bot, r["chat_id"])
        ok += bool(res)
        dead += (not res)
        await asyncio.sleep(0.2)
    text, kb = await _list_screen("groups", 0)
    kb.inline_keyboard.insert(0, [Btn(text=f"🔎 Только что: на связи {ok}, недоступно {dead}",
                                     callback_data="crm:noop")])
    await ck.safe_edit(cq.message, text, kb)


@router.callback_query(F.data == "crm:add")
async def cb_add_chat(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await state.set_state(RegistryFSM.add_chat)
    await ck.safe_edit(cq.message,
                       "➕ <b>Добавить чат вручную</b>\n\n"
                       "Пришли <code>@username</code> группы/канала, её числовой ID "
                       "(<code>-100…</code>) или просто перешли любое сообщение из этого чата.\n\n"
                       "<i>Пригодится, если бот был в чате до переустановки базы: он сразу узнает чат "
                       "и сможет в него писать.</i>",
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="crm:list:groups:0")]]))
    await ck.safe_answer(cq)


@router.message(RegistryFSM.add_chat)
async def msg_add_chat(message: Message, state: FSMContext, bot: Bot):
    if message.from_user.id != config.OWNER_ID:
        return
    await state.clear()
    target = None
    if message.forward_from_chat:
        target = message.forward_from_chat.id
    raw = (message.text or "").strip()
    if not target and raw:
        if raw.lstrip("-").isdigit():
            target = int(raw)
        else:
            name = raw.lstrip("@").split()[0] if raw else ""
            try:
                chat = await bot.get_chat("@" + name)
                target = chat.id
            except Exception as exc:  # noqa: BLE001
                return await message.answer(f"❌ Не нашёл «{esc(name)}»: {esc(str(exc))[:150]}")
    if not target:
        return await message.answer("❌ Нужен @username, ID чата или пересланное сообщение.")
    await ck.register_chat(target, "", "group", "", "manual")
    res = await ck.refresh_bot_rights(bot, target)
    row = await ck.chat_row(target) or {}
    if res is None:
        await message.answer(f"⚠️ Чат <code>{target}</code> добавлен, но проверить права не удалось "
                             "(бот не в чате или неверный ID).")
    else:
        await message.answer(
            f"✅ Чат добавлен: <b>{esc(row.get('title') or target)}</b>\n"
            f"👑 админ: {'да' if row.get('is_admin') else 'нет'} · "
            f"✍️ писать: {'да' if row.get('can_send') else 'нет'} · "
            f"🗑 удалять: {'да' if row.get('can_delete') else 'нет'}")
    await ck.log_chat_event(target, "manual_add", message.from_user.id, "")
    text, kb = await _list_screen("groups", 0)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "crm:noop")
async def cb_noop(cq: CallbackQuery):
    await ck.safe_answer(cq)


@router.callback_query(F.data == "crm:hint")
async def cb_hint(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await ck.safe_answer(cq)
    await ck.send_safe(cq.from_user.id,
                       "🧭 <b>Как бот узнаёт о чатах</b>\n\n"
                       "У Telegram нет метода «покажи все чаты, где я есть». Поэтому:\n"
                       "1. Бот запоминает чат, как только в нём появляется любое сообщение или событие.\n"
                       "2. Мгновенно узнаёт, когда его добавили/выгнали/сделали админом.\n"
                       "3. Раз в 6 часов сам проверяет права в уже известных чатах.\n\n"
                       "👉 Чтобы новый чат появился в списке — просто напиши что-нибудь в нём (или добавь бота).")


# ═════════════════════════ каналы: тихая регистрация ═════════════════════════
@router.channel_post()
async def on_channel_post(message: Message):
    """Пост в канале — лучший признак, что бот там есть и может писать.

    Ничего не делает кроме регистрации (её выполнил middleware) и обновления прав,
    чтобы /post и рассылки точно знали про этот канал.
    """
    if message.chat.type == ChatType.CHANNEL:
        try:
            await ck.execute(
                "INSERT OR IGNORE INTO channels_v2 (chat_id, title, username, mode, added_at, last_check) "
                "VALUES (?,?,?, 'bot', ?, 0)",
                (message.chat.id, message.chat.title or "", message.chat.username or "", ck.now()))
        except Exception:  # noqa: BLE001
            pass


# ═════════════════════════ карточка текущего чата ═════════════════════════
@router.message(Command("chatinfo", "here", "чат"))
async def cmd_here(message: Message, bot: Bot):
    chat = message.chat
    if chat.type not in GROUPISH:
        return await message.reply("🛰 Эта команда работает в группах и каналах.")
    await ck.register_chat(chat.id, chat.title or "", ck.type_str(chat.type), getattr(chat, "username", ""), "cmd")
    row = await ck.chat_row(chat.id) or {}
    guard = await ck.fetchone("SELECT * FROM guard_v2 WHERE chat_id=?", (chat.id,)) or {}
    purge = await ck.fetchall("SELECT user_id, until_ts FROM purge_rules WHERE chat_id=?", (chat.id,))
    text = (
        f"🛰 <b>{esc(chat.title or 'Чат')}</b>\n\n"
        f"🆔 <code>{chat.id}</code>\n"
        f"🏷 {ck.type_str(chat.type)}\n"
        f"👑 Я админ здесь: {'✅' if row.get('is_admin') else '❌'}\n"
        f"🗑 Могу удалять сообщения: {'✅' if row.get('can_delete') else '❌'}\n"
        f"🛡 Защита: {'✅ включена' if guard.get('enabled') else '❌ выключена'}\n"
        f"📢 Рассылка в этот чат: {'✅ да' if row.get('broadcast_ok', 1) else '🔕 нет'}\n"
        f"🧹 Режим «удалять всё»: <b>{len(purge)}</b> чел.\n"
        f"👤 Твой ID: <code>{message.from_user.id}</code>"
    )
    kb = Kb(inline_keyboard=[
        [Btn(text="🛡 Защита", callback_data=f"gv2:home:{chat.id}"),
         Btn(text="📊 Статистика", callback_data=f"gv2:stats:{chat.id}")],
        [Btn(text="🧰 Мод-панель", callback_data=f"pw:home:{chat.id}")],
    ])
    await message.reply(text, reply_markup=kb)


# ═════════════════════════ старт ═════════════════════════
async def init_chat_registry(bot: Bot | None = None) -> None:
    """Переносит старые known_chats в реестр и (если есть бот) проверяет пачку чатов."""
    try:
        await ck.execute(
            "INSERT OR IGNORE INTO bot_chats (chat_id, title, chat_type, is_member, source) "
            "SELECT chat_id, COALESCE(title,''), COALESCE(type,'group'), 1, 'known_chats' FROM known_chats"
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("init_chat_registry: known_chats -> bot_chats: %s", exc)
    if bot is not None:
        try:
            rows = await ck.fetchall("SELECT chat_id FROM bot_chats WHERE last_verified=0 LIMIT 15")
            for r in rows:
                await ck.refresh_bot_rights(bot, r["chat_id"])
                await asyncio.sleep(0.2)
        except Exception:  # noqa: BLE001
            pass
    log.info("Реестр чатов инициализирован")
