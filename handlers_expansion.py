"""Дополнительные игровые механики Aurora v13: безопасный обмен активами и события."""
import time

import time

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

import config
from db import db
from media import send_media

router = Router(name="aurelian_expansion")


@router.message(Command("aurelian_health"))
@router.message(Command("aurora_health"))
async def aurora_health_cmd(message: Message):
    """Диагностика локальной SQLite без раскрытия секретов и содержимого БД."""
    if not config.OWNER_ID or message.from_user.id != config.OWNER_ID:
        return
    try:
        async with db.conn.execute("PRAGMA integrity_check") as cur:
            integrity = (await cur.fetchone())[0]
        async with db.conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ) as cur:
            tables = int((await cur.fetchone())[0])
        import os
        db_path = config.DB_PATH
        size = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
        await message.answer(
            "🩺 <b>Диагностика Aurelian</b>\\n"
            f"SQLite: <b>{'OK' if integrity == 'ok' else 'ОШИБКА'}</b>\\n"
            f"Таблиц: <b>{tables}</b>\\n"
            f"Файл БД: <b>{size:,} байт</b>\\n"
            "Режим: локальная SQLite (Turso не подключён).".replace(",", " ")
        )
    except Exception as exc:
        # Не отправляем пользователю SQL/пути/секреты из исключения.
        await message.answer(f"🩺 Проверка БД не пройдена: {type(exc).__name__}. Проверь журнал сервера.")




@router.message(Command("tradeasset"))
async def trade_asset_cmd(message: Message):
    """Формат: /tradeasset @username house|car asset_key"""
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) != 4 or parts[2] not in {"house", "car"}:
        await message.answer(
            "🤝 <b>Обмен активами</b>\n"
            "Формат: <code>/tradeasset @игрок house ключ_дома</code>\n"
            "Или: <code>/tradeasset @игрок car ключ_машины</code>\n\n"
            "Получатель должен принять предложение. Оно действует 24 часа.")
        return
    target_name = parts[1].lstrip("@")
    target = await db.get_user_by_username(target_name)
    if not target:
        await message.answer("Не нашёл получателя. Он должен хотя бы раз запустить бота.")
        return
    target_id = int(target["user_id"])
    if target_id == message.from_user.id:
        await message.answer("Нельзя отправить предложение самому себе.")
        return
    ok, result = await db.asset_trade_create(message.from_user.id, target_id, parts[2], parts[3])
    if not ok:
        await message.answer(str(result))
        return
    offer_id = int(result)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Принять", callback_data=f"assettrade:yes:{offer_id}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"assettrade:no:{offer_id}")
    ]])
    asset_name = "дом" if parts[2] == "house" else "машину"
    try:
        await message.bot.send_message(
            target_id,
            f"🤝 <b>Тебе предложили обмен</b>\n"
            f"Игрок: {message.from_user.full_name}\n"
            f"Актив: {asset_name} <code>{parts[3]}</code>\n"
            f"Предложение действует 24 часа.",
            reply_markup=keyboard)
    except Exception:
        await db.asset_trade_cancel(offer_id, message.from_user.id)
        await message.answer("Не удалось доставить предложение. Проверь, что получатель запустил бота и не блокировал его.")
        return
    await message.answer(f"📨 Предложение #{offer_id} отправлено пользователю @{target_name}.")


@router.callback_query(F.data.startswith("assettrade:"))
async def asset_trade_callback(call: CallbackQuery):
    try:
        _, decision, offer_raw = call.data.split(":")
        offer_id = int(offer_raw)
    except (ValueError, AttributeError):
        await call.answer("Некорректное предложение.", show_alert=True)
        return
    offer = await db.asset_trade_get(offer_id)
    if not offer:
        await call.answer("Предложение не найдено.", show_alert=True)
        return
    if int(offer["target_id"]) != call.from_user.id:
        await call.answer("Это предложение адресовано другому игроку.", show_alert=True)
        return
    ok, text = await db.asset_trade_resolve(offer_id, call.from_user.id, decision == "yes")
    await call.answer(text, show_alert=not ok)
    if ok:
        try:
            await call.message.edit_text(f"{call.message.text}\n\n{text}")
        except Exception:
            pass


@router.message(Command("events"))
async def events_cmd(message: Message):
    events = await db.event_list(active_only=True)
    if not events:
        await message.answer("🎉 Сейчас нет активных событий. Заглядывай позже!")
        return
    lines = ["🎉 <b>События Aurelian</b>"]
    buttons = []
    now = int(time.time())
    for event in events:
        status = "идёт" if int(event["starts_at"]) <= now else "скоро"
        count = await db.event_participants_count(event["id"])
        lines.append(
            f"\n<b>#{event['id']} · {event['title']}</b> — {status}\n"
            f"{event['description']}\nНаграда: {int(event['reward'])} 🪙 · Участников: {count}")
        if status == "идёт":
            buttons.append([InlineKeyboardButton(text=f"Участвовать в #{event['id']}",
                                                 callback_data=f"eventjoin:{event['id']}")])
    await send_media(message, "events", "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None)


@router.callback_query(F.data.startswith("eventjoin:"))
async def event_join_callback(call: CallbackQuery):
    try:
        event_id = int(call.data.split(":")[1])
    except (ValueError, IndexError):
        await call.answer("Некорректное событие.", show_alert=True)
        return
    ok = await db.event_join(event_id, call.from_user.id)
    await call.answer("Ты зарегистрирован!" if ok else "Событие уже завершено или ты уже участвуешь.",
                      show_alert=not ok)


@router.message(Command("event_create"))
async def event_create_cmd(message: Message):
    if not config.OWNER_ID or message.from_user.id != config.OWNER_ID:
        await message.answer("Эта команда доступна только владельцу бота.")
        return
    # Формат: /event_create часы награда название события
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) != 4:
        await message.answer("Формат: <code>/event_create 24 5000 Название события</code>")
        return
    try:
        hours, reward = int(parts[1]), int(parts[2])
        if not 1 <= hours <= 720 or not 0 <= reward <= 10_000_000:
            raise ValueError
    except ValueError:
        await message.answer("Часы: 1–720, награда: 0–10 000 000.")
        return
    now = int(time.time())
    event_id = await db.event_create(parts[3], "Участвуй и следи за новостями Aurelian!", reward,
                                     now, now + hours * 3600, message.from_user.id)
    if not event_id:
        await message.answer("Не удалось создать событие.")
        return
    await message.answer(f"✅ Создано событие #{event_id}. Оно появилось в /events.")


@router.message(Command("security_report"))
async def security_report_cmd(message: Message):
    if not config.OWNER_ID or message.from_user.id != config.OWNER_ID:
        return
    rows = await db.suspicious_recent(20)
    if not rows:
        await message.answer("🛡 Подозрительных операций на проверке нет.")
        return
    lines = ["🛡 <b>Подозрительная активность</b>"]
    for row in rows:
        lines.append(f"#{row['id']} · <code>{row['user_id']}</code> · {row['kind']} · риск {row['risk']}/10\n{row['details']}")
    await message.answer("\n\n".join(lines))


@router.message(Command("event_claim"))
async def event_claim_cmd(message: Message):
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: <code>/event_claim ID</code>. Забрать награду можно после завершения события.")
        return
    ok, result = await db.event_claim_reward(int(parts[1]), message.from_user.id)
    await message.answer(("🎁 " if ok else "ℹ️ ") + str(result))


@router.message(Command("guard"))
async def guard_cmd(message: Message):
    if message.chat.type not in {"group", "supergroup"}:
        await message.answer("Команда работает в группе.")
        return
    try:
        member = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in {"administrator", "creator"}:
            await message.answer("Настраивать защиту могут только администраторы чата.")
            return
    except Exception:
        await message.answer("Не удалось проверить права администратора.")
        return
    parts = (message.text or "").split()
    if len(parts) == 1 or parts[1] == "status":
        cfg = await db.chat_guard_get(message.chat.id)
        await message.answer(
            "🛡 <b>Защита чата</b>\\n"
            f"Состояние: {'включена' if cfg['enabled'] else 'выключена'}\\n"
            f"Удаление ссылок: {'да' if cfg['links'] else 'нет'}\\n"
            f"Лимит флуда: {cfg['flood_limit']} сообщений за {cfg['flood_window']} сек.\\n"
            "Настройки: /guard on | off | links on | links off | flood 2-30")
        return
    action = parts[1].lower()
    if action in {"on", "off"}:
        cfg = await db.chat_guard_set(message.chat.id, message.from_user.id, enabled=1 if action == "on" else 0)
    elif action == "links" and len(parts) == 3 and parts[2].lower() in {"on", "off"}:
        cfg = await db.chat_guard_set(message.chat.id, message.from_user.id, links=1 if parts[2].lower() == "on" else 0)
    elif action == "flood" and len(parts) == 3 and parts[2].isdigit():
        cfg = await db.chat_guard_set(message.chat.id, message.from_user.id, flood_limit=int(parts[2]))
    else:
        await message.answer("Формат: /guard on|off, /guard links on|off, /guard flood 2-30")
        return
    await message.answer(
        f"🛡 Настройки сохранены. Защита: {'включена' if cfg['enabled'] else 'выключена'}, "
        f"ссылки: {'удалять' if cfg['links'] else 'разрешены'}, лимит флуда: {cfg['flood_limit']}.")
