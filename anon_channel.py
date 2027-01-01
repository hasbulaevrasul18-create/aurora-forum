"""📣 КАНАЛЫ И АНОНИМНЫЕ ПОСТЫ — говорить «от имени бота» или без авторства.

Важное и честное ограничение Telegram: бот НЕ может опубликовать сообщение от
твоего личного аккаунта — Bot API такого не позволяет (для этого нужен userbot
на MTProto, это отдельный проект и отдельный риск бана аккаунта).
Максимум анонимности, который даёт бот: пост публикуется от имени бота, без
любых упоминаний автора, без сохранения автора в базе (actor_id=0) и с
запретом пересылки. Именно это и реализовано.

Возможности
───────────
• `/post` — публикация в канал(ы): 🤖 от имени бота · 🕶 анонимно · ✍️ с подписью
• Выбор каналов кнопками, до 3 инлайн-кнопок под постом (текст + ссылка)
• Тихий режим, закрепление, автоудаление, отложенная публикация
• `/posts` — история постов по каналу: удалить / закрепить / открепить
• `/channels` — список каналов, проверка прав, добавление/удаление
• `.as <псевдоним>` — свой анонимный псевдоним в чате (таблица `anon_alias`)
• Автоматически подхватывает канал, когда бота добавляют туда админом
"""
from __future__ import annotations

import asyncio
import json
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
from utils import esc, fmt_dt

log = logging.getLogger("aurelian.channels")
router = Router(name="anon_channel")

MODES = {
    "bot": "🤖 От имени бота",
    "anon": "🕶 Анонимно (без автора)",
    "sign": "✍️ С подписью",
}


class ChnFSM(StatesGroup):
    add = State()
    content = State()
    sign = State()


# ═════════════════════════ каналы ═════════════════════════
async def verify_channel(bot: Bot, chat_id: int) -> dict | None:
    try:
        chat = await bot.get_chat(chat_id)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
    except Exception as exc:  # noqa: BLE001
        log.debug("verify_channel %s: %s", chat_id, exc)
        await ck.execute("UPDATE channels_v2 SET can_post=0, last_check=?, last_error=? WHERE chat_id=?",
                         (ck.now(), str(exc)[:200], chat_id))
        return None
    can_post = int(getattr(member, "can_post_messages", False) or
                   getattr(member, "status", "") in ("administrator", "creator"))
    await ck.execute(
        "INSERT INTO channels_v2 (chat_id, title, username, can_post, added_at, last_check, last_error) "
        "VALUES (?,?,?,?,?,?, '') "
        "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, username=excluded.username, "
        "can_post=excluded.can_post, last_check=excluded.last_check, last_error=''",
        (chat_id, chat.title or "", chat.username or "", can_post, ck.now(), ck.now()))
    await ck.set_chat_flags(chat_id, is_member=1, is_admin=can_post, can_post=can_post,
                            title=chat.title or "", username=chat.username or "", last_verified=ck.now())
    return {"chat_id": chat_id, "title": chat.title or "", "username": chat.username or "", "can_post": can_post}


async def list_channels() -> list[dict]:
    return await ck.fetchall("SELECT * FROM channels_v2 ORDER BY title COLLATE NOCASE")


async def channel(chat_id: int) -> dict | None:
    return await ck.fetchone("SELECT * FROM channels_v2 WHERE chat_id=?", (chat_id,))


# ═════════════════════════ панель каналов ═════════════════════════
async def channels_text_kb() -> tuple[str, Kb]:
    rows = await list_channels()
    lines = ["📣 <b>Мои каналы</b>\n"]
    kb_rows = []
    if not rows:
        lines.append("Пока ни одного канала.\n\nДобавь бота админом в канал — он появится тут сам. "
                     "Или нажми «➕ Добавить» и пришли @username / ID канала.")
    for r in rows:
        mark = "✅" if r["can_post"] else "❌"
        lines.append(f"{mark} <b>{esc(r['title'] or r['chat_id'])}</b> "
                     f"{'@' + r['username'] if r['username'] else ''} <code>{r['chat_id']}</code> — "
                     f"режим: {MODES.get(r['mode'], r['mode'])}"
                     + (f"\n   ⚠️ {esc(r['last_error'])}" if r["last_error"] else ""))
        kb_rows.append([Btn(text=f"{mark} {ck.short(r['title'] or r['chat_id'], 30)}",
                            callback_data=f"chn:open:{r['chat_id']}")])
    kb_rows.append([Btn(text="➕ Добавить канал", callback_data="chn:add"),
                    Btn(text="🔄 Проверить все", callback_data="chn:verify")])
    kb_rows.append([Btn(text="✍️ Написать пост", callback_data="chn:pick")])
    return "\n".join(lines), Kb(inline_keyboard=kb_rows)


@router.message(Command("channels", "каналы"))
@router.message(StateFilter(None), F.text.regexp(r"^\.channels(?:\s|$)"))
async def cmd_channels(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    text, kb = await channels_text_kb()
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "chn:home")
async def cb_home(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    text, kb = await channels_text_kb()
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data == "chn:add")
async def cb_add(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await state.set_state(ChnFSM.add)
    await ck.safe_edit(cq.message,
                       "➕ <b>Добавить канал</b>\n\n"
                       "Пришли <code>@username</code> канала (бот должен быть там админом с правом "
                       "«Публикация сообщений»),\nлибо числовой ID вида <code>-1001234567890</code>,\n"
                       "либо перешли любой пост из канала.",
                       Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="chn:home")]]))
    await ck.safe_answer(cq)


@router.message(ChnFSM.add)
async def msg_add_channel(message: Message, state: FSMContext, bot: Bot):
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
            name = raw.lstrip("@")
            try:
                chat = await bot.get_chat("@" + name)
                target = chat.id
            except Exception as exc:  # noqa: BLE001
                return await message.answer(f"❌ Не нашёл канал @{esc(name)}: {esc(str(exc))[:150]}")
    if not target:
        return await message.answer("❌ Нужен @username, ID канала или пересланный пост из канала.")
    res = await verify_channel(bot, target)
    if not res:
        return await message.answer("❌ Не смог проверить канал. Бот точно добавлен туда админом?")
    if not res["can_post"]:
        return await message.answer(f"⚠️ Канал <b>{esc(res['title'])}</b> добавлен, но у бота нет права "
                                   "«Публикация сообщений». Дай права и нажми «🔄 Проверить».")
    await ck.log_chat_event(target, "channel_added", message.from_user.id, res["title"])
    text, kb = await channels_text_kb()
    await message.answer(f"✅ Канал <b>{esc(res['title'])}</b> подключён.\n\n" + text, reply_markup=kb)


@router.callback_query(F.data.startswith("chn:open:"))
async def cb_open(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    await verify_channel(bot, chat_id)
    ch = await channel(chat_id)
    if not ch:
        return await ck.safe_answer(cq, "Канал не найден", True)
    buttons = json.loads(ch["buttons"] or "[]")
    text = (f"📣 <b>{esc(ch['title'] or chat_id)}</b>\n"
            f"{'@' + ch['username'] if ch['username'] else '<i>без @username</i>'} · <code>{chat_id}</code>\n\n"
            f"Право публикации: {'✅ есть' if ch['can_post'] else '❌ нет'}\n"
            f"Режим по умолчанию: <b>{MODES.get(ch['mode'], ch['mode'])}</b>\n"
            f"Подпись: {esc(ch['sign']) or '—'}\n"
            f"Кнопки под постом: <b>{len(buttons)}</b>\n"
            f"Проверен: {fmt_dt(ch['last_check']) if ch['last_check'] else '—'}")
    kb = Kb(inline_keyboard=[
        [Btn(text="✍️ Написать в этот канал", callback_data=f"chn:write:{chat_id}")],
        [Btn(text=f"Режим: {MODES.get(ch['mode'], ch['mode'])}", callback_data=f"chn:mode:{chat_id}")],
        [Btn(text="🖊 Подпись", callback_data=f"chn:sign:{chat_id}"),
         Btn(text=f"🔘 Кнопки ({len(buttons)})", callback_data=f"chn:btn:{chat_id}")],
        [Btn(text="📜 Посты канала", callback_data=f"chn:posts:{chat_id}:0")],
        [Btn(text="🔄 Проверить", callback_data=f"chn:re:{chat_id}"),
         Btn(text="🗑 Убрать из списка", callback_data=f"chn:del:{chat_id}")],
        [Btn(text="◀️ Назад", callback_data="chn:home")],
    ])
    await ck.safe_edit(cq.message, text, kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:re:"))
async def cb_reverify(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    res = await verify_channel(bot, chat_id)
    await ck.safe_answer(cq, "✅ Права есть" if res and res["can_post"] else "❌ Нет права публикации",
                         not (res and res["can_post"]))
    cq.data = f"chn:open:{chat_id}"
    await cb_open(cq, bot)


@router.callback_query(F.data.startswith("chn:del:"))
async def cb_del(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    await ck.execute("DELETE FROM channels_v2 WHERE chat_id=?", (chat_id,))
    await ck.safe_answer(cq, "Убрано из списка (из канала бот не выходил)")
    text, kb = await channels_text_kb()
    await ck.safe_edit(cq.message, text, kb)


@router.callback_query(F.data == "chn:verify")
async def cb_verify_all(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    rows = await list_channels()
    ok = 0
    for r in rows:
        res = await verify_channel(bot, r["chat_id"])
        ok += bool(res and res["can_post"])
        await asyncio.sleep(0.1)
    text, kb = await channels_text_kb()
    await ck.safe_edit(cq.message, f"🔄 Проверено {len(rows)}, с правом публикации: {ok}\n\n" + text, kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:mode:"))
async def cb_mode(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    kb = Kb(inline_keyboard=[[Btn(text=label, callback_data=f"chn:setmode:{chat_id}:{mode}")]
                             for mode, label in MODES.items()])
    kb.inline_keyboard.append([Btn(text="◀️ Назад", callback_data=f"chn:open:{chat_id}")])
    await ck.safe_edit(cq.message,
                       "🎭 <b>Режим публикации</b>\n\n"
                       "🤖 <b>От имени бота</b> — обычный пост, автор — бот.\n"
                       "🕶 <b>Анонимно</b> — пост без автора: бот не сохраняет, кто писал "
                       "(в базе остаётся actor_id=0), сообщение защищено от пересылки.\n"
                       "✍️ <b>С подписью</b> — в конце поста добавляется твоя подпись.\n\n"
                       "<i>Telegram не позволяет публиковать от твоего личного аккаунта через бота — "
                       "автором всегда будет бот. Это максимум анонимности, доступный Bot API.</i>", kb)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:setmode:"))
async def cb_set_mode(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, mode = cq.data.split(":")
    await ck.execute("UPDATE channels_v2 SET mode=? WHERE chat_id=?", (mode, int(chat_s)))
    await ck.safe_answer(cq, f"Режим: {MODES.get(mode, mode)}")
    cq.data = f"chn:open:{chat_s}"
    await cb_open(cq, cq.bot)


@router.callback_query(F.data.startswith("chn:sign:"))
async def cb_sign(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    await state.set_state(ChnFSM.sign)
    await state.update_data(chat_id=chat_id)
    await ck.safe_edit(cq.message, "✍️ Пришли текст подписи (например «— команда Aurelian RP»).\n"
                                   "Пустое сообщение или «-» уберёт подпись.",
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"chn:open:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.message(ChnFSM.sign)
async def msg_sign(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data.get("chat_id")
    await state.clear()
    if not chat_id:
        return
    sign = (message.html_text or "").strip()
    if sign in ("-", "—", "нет", "off"):
        sign = ""
    await ck.execute("UPDATE channels_v2 SET sign=? WHERE chat_id=?", (sign[:200], chat_id))
    await message.answer("✅ Подпись сохранена")


@router.callback_query(F.data.startswith("chn:btn:"))
async def cb_buttons(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    ch = await channel(chat_id)
    buttons = json.loads((ch or {}).get("buttons") or "[]")
    rows = [[Btn(text=f"❌ {ck.short(b['text'], 30)}", callback_data=f"chn:btndel:{chat_id}:{i}")]
            for i, b in enumerate(buttons)]
    rows.append([Btn(text="➕ Добавить кнопку", callback_data=f"chn:btnadd:{chat_id}")])
    rows.append([Btn(text="◀️ Назад", callback_data=f"chn:open:{chat_id}")])
    await ck.safe_edit(cq.message,
                       "🔘 <b>Кнопки под постом</b>\n\n"
                       "До 3 кнопок-ссылок. Отправь строкой: <code>Текст | https://ссылка</code>\n\n"
                       + ("\n".join(f"• {esc(b['text'])} → {esc(b['url'])}" for b in buttons) or "<i>пока нет</i>"),
                       Kb(inline_keyboard=rows))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:btnadd:"))
async def cb_btnadd(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    await state.set_state(ChnFSM.content)
    await state.update_data(chat_id=chat_id, waiting="button")
    await ck.safe_edit(cq.message, "🔘 Пришли кнопку строкой:\n<code>Открыть сайт | https://aurelian.layero.app</code>",
                       Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"chn:btn:{chat_id}")]]))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:btndel:"))
async def cb_btndel(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, idx_s = cq.data.split(":")
    chat_id, idx = int(chat_s), int(idx_s)
    ch = await channel(chat_id)
    buttons = json.loads((ch or {}).get("buttons") or "[]")
    if 0 <= idx < len(buttons):
        buttons.pop(idx)
        await ck.execute("UPDATE channels_v2 SET buttons=? WHERE chat_id=?",
                         (json.dumps(buttons, ensure_ascii=False), chat_id))
    await ck.safe_answer(cq, "Удалено")
    cq.data = f"chn:btn:{chat_id}"
    await cb_buttons(cq)


# ═════════════════════════ публикация ═════════════════════════
_pick: dict[int, set[int]] = {}


async def _pick_screen(cq: CallbackQuery, page: int = 0) -> None:
    rows = [r for r in await list_channels() if r["can_post"]]
    sel = _pick.setdefault(cq.from_user.id, set())
    chunk, page, total = ck.paginate(rows, page, 8)
    kb_rows = []
    for r in chunk:
        mark = "✅" if r["chat_id"] in sel else "☑️"
        kb_rows.append([Btn(text=f"{mark} {ck.short(r['title'] or r['chat_id'], 34)}",
                            callback_data=f"chn:t:{r['chat_id']}:{page}")])
    if not rows:
        kb_rows.append([Btn(text="➕ Добавить канал", callback_data="chn:add")])
    kb_rows.append(ck.pager_row("chn:page", page, total))
    kb_rows.append([Btn(text="▶️ Писать пост", callback_data="chn:write:0")])
    kb_rows.append([Btn(text="◀️ Назад", callback_data="chn:home")])
    await ck.safe_edit(cq.message,
                       f"📣 <b>Куда публикуем</b>\n\nОтмечено: <b>{len(sel)}</b>\n"
                       "Нажми на канал, чтобы отметить, потом — «▶️ Писать пост».", Kb(inline_keyboard=kb_rows))


@router.callback_query(F.data == "chn:pick")
async def cb_pick(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await _pick_screen(cq, 0)
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:page:"))
async def cb_page(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    page = cq.data.split(":")[2]
    if page == "noop":
        return await ck.safe_answer(cq)
    await _pick_screen(cq, int(page))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:t:"))
async def cb_toggle_pick(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, page_s = cq.data.split(":")
    chat_id = int(chat_s)
    sel = _pick.setdefault(cq.from_user.id, set())
    sel.symmetric_difference_update({chat_id})
    await ck.safe_answer(cq, "Отмечено" if chat_id in sel else "Снято")
    await _pick_screen(cq, int(page_s))


@router.callback_query(F.data.startswith("chn:write:"))
async def cb_write(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    chat_id = int(cq.data.split(":")[2])
    explicit = chat_id if chat_id else None
    target = [chat_id] if explicit else list(_pick.get(cq.from_user.id, set()))
    if not target:
        return await ck.safe_answer(cq, "Сначала отметь хотя бы один канал", True)
    await state.set_state(ChnFSM.content)
    await state.update_data(targets=target, waiting="post")
    await ck.safe_edit(cq.message,
                       f"✍️ <b>Пост в {len(target)} канал(ов)</b>\n\n"
                       "Пришли сообщение: текст с форматированием, фото, видео или файл.\n"
                       "Подпись/режим берутся из настроек канала, но можно переопределить кнопками ниже.",
                       Kb(inline_keyboard=[
                           [Btn(text="🕶 Анонимно", callback_data="chn:quickanon"),
                            Btn(text="🤖 Как бот", callback_data="chn:quickbot")],
                           [Btn(text="❌ Отмена", callback_data="chn:home")]]))
    await ck.safe_answer(cq)


@router.callback_query(F.data.in_({"chn:quickanon", "chn:quickbot"}))
async def cb_quick_mode(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    mode = "anon" if cq.data == "chn:quickanon" else "bot"
    data = await state.get_data()
    await state.update_data(mode_override=mode, **{k: v for k, v in data.items() if k != "mode_override"})
    await ck.safe_answer(cq, f"Режим: {MODES[mode]}", True)


@router.message(ChnFSM.content)
async def msg_content(message: Message, state: FSMContext, bot: Bot):
    if message.from_user.id != config.OWNER_ID:
        return
    data = await state.get_data()
    chat_id = data.get("chat_id")

    # добавление кнопки
    if data.get("waiting") == "button" and chat_id:
        raw = (message.text or "").strip()
        if "|" not in raw:
            return await message.answer("❌ Формат: <code>Текст | https://ссылка</code>")
        text, url = [p.strip() for p in raw.split("|", 1)]
        if not url.startswith(("http://", "https://", "tg://")):
            return await message.answer("❌ Ссылка должна начинаться с http(s):// или tg://")
        ch = await channel(chat_id)
        buttons = json.loads((ch or {}).get("buttons") or "[]")
        if len(buttons) >= 3:
            return await message.answer("❌ Максимум 3 кнопки.")
        buttons.append({"text": text[:40], "url": url})
        await ck.execute("UPDATE channels_v2 SET buttons=? WHERE chat_id=?",
                         (json.dumps(buttons, ensure_ascii=False), chat_id))
        await state.clear()
        return await message.answer("✅ Кнопка добавлена")

    targets = data.get("targets") or []
    if not targets:
        await state.clear()
        return await message.answer("❌ Каналы потерялись, начни заново: /post")
    mode_override = data.get("mode_override")
    await state.update_data(src_chat=message.chat.id, src_msg=message.message_id,
                            mode_final=mode_override or "auto")
    rows = []
    for cid in targets:
        ch = await channel(cid) or {}
        mode = mode_override or ch.get("mode") or "bot"
        rows.append(f"• {esc(ch.get('title') or cid)} — {MODES.get(mode, mode)}")
    kb = Kb(inline_keyboard=[
        [Btn(text="🚀 Опубликовать", callback_data="chn:go:now")],
        [Btn(text="⏱ Отложить на 1 час", callback_data="chn:go:3600"),
         Btn(text="🗓 На завтра", callback_data="chn:go:86400")],
        [Btn(text="🔇 Тихий", callback_data="chn:opt:silent"), Btn(text="📌 Закрепить", callback_data="chn:opt:pin")],
        [Btn(text="🧹 Удалить через час", callback_data="chn:opt:ttl")],
        [Btn(text="❌ Отмена", callback_data="chn:home")],
    ])
    await message.answer("👀 <b>Предпросмотр поста</b> — так увидят подписчики:")
    try:
        await bot.copy_message(message.chat.id, message.chat.id, message.message_id)
    except Exception:  # noqa: BLE001
        pass
    await message.answer("📣 <b>Публикуем в:</b>\n" + "\n".join(rows) +
                         "\n\nНастройки: тихо — " + ("да" if _opts.get(message.from_user.id, {}).get("silent") else "нет") +
                         ", закрепить — " + ("да" if _opts.get(message.from_user.id, {}).get("pin") else "нет") +
                         ", автоудаление — " + (str(_opts.get(message.from_user.id, {}).get("ttl") or "нет")),
                         reply_markup=kb)


_opts: dict[int, dict] = {}


@router.callback_query(F.data.startswith("chn:opt:"))
async def cb_opt(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    field = cq.data.split(":")[2]
    o = _opts.setdefault(cq.from_user.id, {"silent": False, "pin": False, "ttl": 0})
    if field in ("silent", "pin"):
        o[field] = not o[field]
    elif field == "ttl":
        o["ttl"] = {0: 3600, 3600: 86400, 86400: 0}.get(o["ttl"], 0)
    await ck.safe_answer(cq, f"{field}: {'вкл' if o.get(field) else 'выкл'}")


@router.callback_query(F.data.startswith("chn:go:"))
async def cb_go(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    data = await state.get_data()
    await state.clear()
    src_chat, src_msg = data.get("src_chat"), data.get("src_msg")
    targets = data.get("targets") or []
    mode_override = data.get("mode_final")
    when = cq.data.split(":")[2]
    if not src_msg or not targets:
        return await ck.safe_answer(cq, "Пост потерялся, начни заново", True)
    o = _opts.get(cq.from_user.id, {"silent": False, "pin": False, "ttl": 0})
    delay = 0 if when == "now" else int(when)
    results = []
    for cid in targets:
        ch = await channel(cid) or {}
        mode = mode_override if mode_override in MODES else (ch.get("mode") or "bot")
        buttons = json.loads(ch.get("buttons") or "[]")
        sign = ch.get("sign") or ""
        if delay:
            await ck.insert("channel_posts", channel_id=cid, actor_id=0 if mode == "anon" else cq.from_user.id,
                                  src_chat=src_chat, src_msg=src_msg, mode=mode, sign=sign,
                                  status="scheduled", scheduled_at=ck.now() + delay, created_at=ck.now())
            results.append(f"⏱ {esc(ch.get('title') or cid)} — через {ck.human_sec(delay)}")
            continue
        ok, err = await publish(bot, cid, src_chat, src_msg, mode, sign, buttons,
                                silent=o.get("silent", False), pin=o.get("pin", False), ttl=o.get("ttl", 0),
                                actor_id=0 if mode == "anon" else cq.from_user.id)
        results.append(("✅ " if ok else "❌ ") + f"{esc(ch.get('title') or cid)}" + ("" if ok else f" — {esc(err)}"))
        await asyncio.sleep(0.3)
    await ck.safe_edit(cq.message, "📣 <b>Результат публикации</b>\n\n" + "\n".join(results),
                       Kb(inline_keyboard=[[Btn(text="📣 Каналы", callback_data="chn:home")]]))
    await ck.safe_answer(cq, "Готово")


async def publish(bot: Bot, channel_id: int, src_chat: int, src_msg: int, mode: str, sign: str,
                  buttons: list, *, silent: bool = False, pin: bool = False, ttl: int = 0,
                  actor_id: int = 0) -> tuple[bool, str]:
    """Публикует сообщение в канал. Возвращает (успех, ошибка)."""
    kb = None
    if buttons:
        kb = Kb(inline_keyboard=[[Btn(text=b["text"], url=b["url"])] for b in buttons[:3]])
    caption_extra = ""
    if mode == "sign" and sign:
        caption_extra = f"\n\n{sign}"
    elif mode == "anon" and sign:
        caption_extra = f"\n\n🕶 {sign}"
    try:
        if caption_extra:
            # пробуем отредактировать подпись в пересылаемом сообщении
            try:
                msg = await bot.copy_message(channel_id, src_chat, src_msg, reply_markup=kb,
                                             disable_notification=silent,
                                             protect_content=(mode == "anon"))
            except TelegramAPIError:
                msg = None
            if msg is None:
                raise RuntimeError("не удалось скопировать сообщение")
            if msg and caption_extra.strip():
                try:
                    await bot.edit_message_caption(channel_id, msg.message_id,
                                                   caption=caption_extra.strip(), reply_markup=kb)
                except Exception:  # noqa: BLE001 — у текстовых сообщений подписи нет
                    try:
                        await bot.edit_message_text((caption_extra.strip()), channel_id, msg.message_id,
                                                    reply_markup=kb)
                    except Exception:  # noqa: BLE001
                        pass
        else:
            msg = await bot.copy_message(channel_id, src_chat, src_msg, reply_markup=kb,
                                         disable_notification=silent,
                                         protect_content=(mode == "anon"))
        if pin:
            try:
                await bot.pin_chat_message(channel_id, msg.message_id, disable_notification=True)
            except Exception:  # noqa: BLE001
                pass
        if ttl:
            asyncio.create_task(_del_later(bot, channel_id, msg.message_id, int(ttl)))
        await ck.insert("channel_posts", channel_id=channel_id, actor_id=actor_id, src_chat=src_chat,
                        src_msg=src_msg, mode=mode, sign=sign, tg_msg_id=msg.message_id,
                        status="sent", created_at=ck.now())
        return True, ""
    except TelegramAPIError as exc:
        await ck.insert("channel_posts", channel_id=channel_id, actor_id=actor_id, src_chat=src_chat,
                        src_msg=src_msg, mode=mode, sign=sign, status="fail", error=str(exc)[:200],
                        created_at=ck.now())
        return False, str(exc)[:150]
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:150]


async def _del_later(bot: Bot, chat_id: int, message_id: int, after: int) -> None:
    await asyncio.sleep(after)
    await ck.safe_delete_id(bot, chat_id, message_id)


# ═════════════════════════ история постов ═════════════════════════
@router.callback_query(F.data.startswith("chn:posts:"))
async def cb_posts(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, page_s = cq.data.split(":")
    chat_id, page = int(chat_s), int(page_s)
    rows = await ck.fetchall("SELECT * FROM channel_posts WHERE channel_id=? ORDER BY id DESC LIMIT 100", (chat_id,))
    chunk, page, total = ck.paginate(rows, page, 6)
    lines = [f"📜 <b>Посты канала</b> <code>{chat_id}</code>\n"]
    kb_rows = []
    if not rows:
        lines.append("Пока пусто.")
    for r in chunk:
        status = {"sent": "✅", "fail": "❌", "scheduled": "⏱"}.get(r["status"], r["status"])
        lines.append(f"{status} #{r['id']} · {MODES.get(r['mode'], r['mode'])} · "
                     f"{fmt_dt(r['created_at'])}"
                     + (f"\n   {esc(r['error'])}" if r["error"] else ""))
        if r["tg_msg_id"] and r["status"] == "sent":
            kb_rows.append([
                Btn(text=f"🗑 Удалить #{r['id']}", callback_data=f"chn:pd:{chat_id}:{r['tg_msg_id']}"),
                Btn(text=f"📌 #{r['id']}", callback_data=f"chn:pp:{chat_id}:{r['tg_msg_id']}"),
            ])
    kb_rows.append(ck.pager_row(f"chn:posts:{chat_id}", page, total))
    kb_rows.append([Btn(text="◀️ Назад", callback_data=f"chn:open:{chat_id}")])
    await ck.safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=kb_rows))
    await ck.safe_answer(cq)


@router.callback_query(F.data.startswith("chn:pd:"))
async def cb_post_delete(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, msg_s = cq.data.split(":")
    ok = await ck.safe_delete_id(bot, int(chat_s), int(msg_s))
    await ck.safe_answer(cq, "🗑 Удалено" if ok else "❌ Не смог удалить", not ok)


@router.callback_query(F.data.startswith("chn:pp:"))
async def cb_post_pin(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    _, _, chat_s, msg_s = cq.data.split(":")
    try:
        await bot.pin_chat_message(int(chat_s), int(msg_s), disable_notification=True)
        await ck.safe_answer(cq, "📌 Закреплено")
    except Exception as exc:  # noqa: BLE001
        await ck.safe_answer(cq, f"❌ {exc}"[:190], True)


# ═════════════════════════ быстрый пост и алиасы ═════════════════════════
@router.message(Command("post", "пост"))
async def cmd_post(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    rows = [r for r in await list_channels() if r["can_post"]]
    if not rows:
        text, kb = await channels_text_kb()
        return await message.answer("Сначала подключи канал.\n\n" + text, reply_markup=kb)
    if len(rows) == 1:
        await state.set_state(ChnFSM.content)
        await state.update_data(targets=[rows[0]["chat_id"]], waiting="post")
        return await message.answer(f"✍️ Пришли пост для канала <b>{esc(rows[0]['title'])}</b>.")
    await _pick.setdefault(message.from_user.id, set())
    fake = Kb(inline_keyboard=[[Btn(text=ck.short(r["title"] or r["chat_id"], 34),
                                   callback_data=f"chn:t:{r['chat_id']}:0")] for r in rows]
                              + [[Btn(text="▶️ Писать пост", callback_data="chn:write:0")]])
    await message.answer("📣 <b>Куда публикуем?</b> Отметь каналы и нажми «▶️ Писать пост».", reply_markup=fake)


@router.message(Command("as", "alias", "псевдоним"))
@router.message(StateFilter(None), F.text.regexp(r"^\.as(?:\s|$)"))
async def cmd_alias(message: Message):
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL):
        return await message.reply("🕶 Псевдоним задаётся в чате или канале.")
    arg = (message.text or "").split(maxsplit=1)
    if len(arg) < 2:
        row = await ck.fetchone("SELECT alias FROM anon_alias WHERE chat_id=? AND user_id=?",
                                (message.chat.id, message.from_user.id))
        return await message.reply(f"🕶 Твой псевдоним здесь: <b>{esc((row or {}).get('alias') or 'Аноним')}</b>\n"
                                   "Сменить: <code>.as НовыйПсевдоним</code>")
    alias = arg[1].strip()[:32]
    await ck.execute(
        "INSERT OR REPLACE INTO anon_alias (chat_id, user_id, alias, created_at) VALUES (?,?,?,?)",
        (message.chat.id, message.from_user.id, alias, ck.now()))
    await message.reply(f"🕶 Готово. Посты через <code>.anon</code> будут подписаны <b>{esc(alias)}</b>.")


# ═════════════════════════ планировщик ═════════════════════════
async def scheduler_loop(bot: Bot) -> None:
    """Публикует отложенные посты, когда подходит время."""
    await asyncio.sleep(45)
    while True:
        try:
            due = await ck.fetchall(
                "SELECT * FROM channel_posts WHERE status='scheduled' AND scheduled_at<=? LIMIT 10", (ck.now(),))
            for p in due:
                await ck.execute("UPDATE channel_posts SET status='sending' WHERE id=?", (p["id"],))
                ch = await channel(p["channel_id"]) or {}
                buttons = json.loads(ch.get("buttons") or "[]")
                ok, err = await publish(bot, p["channel_id"], p["src_chat"], p["src_msg"], p["mode"],
                                        p["sign"], buttons, actor_id=p["actor_id"])
                if not ok:
                    await ck.execute("UPDATE channel_posts SET status='fail', error=? WHERE id=?",
                                     (err, p["id"]))
                    await ck.send_safe(bot, config.OWNER_ID,
                                       f"❌ Отложенный пост #{p['id']} в канал <code>{p['channel_id']}</code> "
                                       f"не опубликован: {esc(err)}")
                await asyncio.sleep(0.5)
        except Exception as exc:  # noqa: BLE001
            log.debug("scheduler_loop: %s", exc)
        await asyncio.sleep(30)


async def init_anon_channel(bot: Bot | None = None) -> None:
    """Подтягивает каналы из реестра чатов в channels_v2."""
    try:
        await ck.execute(
            "INSERT OR IGNORE INTO channels_v2 (chat_id, title, username, mode, can_post, added_at, last_check) "
            "SELECT chat_id, COALESCE(title,''), COALESCE(username,''), 'bot', COALESCE(can_post,0), ?, 0 "
            "FROM bot_chats WHERE chat_type='channel'", (ck.now(),))
    except Exception as exc:  # noqa: BLE001
        log.debug("init_anon_channel: %s", exc)
    log.info("Каналы и анонимные посты готовы")
