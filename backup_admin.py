"""Owner controls for configurable database backups. Does not alter chat moderation."""
import os
import time
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
import config
from db import db
from jobs import do_backup
from utils import esc

router = Router()

class BackupFSM(StatesGroup):
    destination = State()


def _is_owner(uid: int) -> bool:
    return int(uid) == int(config.OWNER_ID)


def _keyboard():
    return Kb(inline_keyboard=[
        [Btn(text="📤 Указать чат назначения", callback_data="bk:setdest")],
        [Btn(text="📍 Использовать этот чат", callback_data="bk:usehere")],
        [Btn(text="⏱ 1 час", callback_data="bk:interval:3600"), Btn(text="⏱ 6 часов", callback_data="bk:interval:21600")],
        [Btn(text="⏱ 12 часов", callback_data="bk:interval:43200"), Btn(text="⏱ 24 часа", callback_data="bk:interval:86400")],
        [Btn(text="💾 Создать и отправить сейчас", callback_data="bk:now")],
        [Btn(text="📥 Восстановление базы", callback_data="bk:restore")],
    ])

async def _show(target):
    chat_id = await db.kv_get("backup_chat_id", str(config.OWNER_ID))
    interval = int(await db.kv_get("backup_interval", str(config.BACKUP_INTERVAL)) or config.BACKUP_INTERVAL)
    hours = max(1, interval // 3600)
    return await target.answer(
        "💾 <b>Настройки резервных копий</b>\n\n"
        f"Чат назначения: <code>{esc(chat_id)}</code>\n"
        f"Интервал: <b>{hours} ч.</b>\n\n"
        "Для назначения можно указать ID личного чата, группы или канала. Бот должен иметь право отправлять туда файлы.",
        reply_markup=_keyboard())

@router.callback_query(F.data == "bk:settings")
async def backup_settings_button(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Недоступно", show_alert=True)
    await _show(cq.message)
    await cq.answer()

@router.message(Command("backup_settings"), F.chat.type == "private")
async def backup_settings(m: Message):
    if not _is_owner(m.from_user.id):
        return
    await _show(m)

@router.callback_query(F.data == "bk:setdest")
async def backup_setdest(cq: CallbackQuery, state: FSMContext):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Недоступно", show_alert=True)
    await state.set_state(BackupFSM.destination)
    await cq.message.answer("Пришли ID чата назначения (например, <code>-1001234567890</code>) или <code>owner</code> для личных сообщений владельцу.")
    await cq.answer()

@router.message(BackupFSM.destination, F.chat.type == "private")
async def backup_destination_input(m: Message, state: FSMContext):
    if not _is_owner(m.from_user.id):
        return
    raw = (m.text or "").strip().lower()
    if raw == "owner":
        value = str(config.OWNER_ID)
    else:
        try:
            value = str(int(raw))
        except ValueError:
            return await m.answer("Нужен числовой chat_id или слово <code>owner</code>.")
    await db.kv_set("backup_chat_id", value)
    await state.clear()
    await m.answer(f"✅ Чат назначения сохранён: <code>{esc(value)}</code>")
    await _show(m)

@router.callback_query(F.data == "bk:usehere")
async def backup_use_here(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Недоступно", show_alert=True)
    await db.kv_set("backup_chat_id", str(cq.message.chat.id))
    await cq.answer("Чат назначения сохранён")
    await cq.message.edit_text("✅ Этот чат выбран для резервных копий.", reply_markup=_keyboard())

@router.callback_query(F.data.startswith("bk:interval:"))
async def backup_interval(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Недоступно", show_alert=True)
    try:
        seconds = int(cq.data.rsplit(":", 1)[1])
    except ValueError:
        return await cq.answer("Некорректный интервал", show_alert=True)
    if seconds not in (3600, 21600, 43200, 86400):
        return await cq.answer("Недопустимый интервал", show_alert=True)
    await db.kv_set("backup_interval", seconds)
    await cq.answer("Интервал сохранён")
    await cq.message.edit_text(f"✅ Интервал резервного копирования установлен: <b>{seconds // 3600} ч.</b>", reply_markup=_keyboard())

@router.callback_query(F.data == "bk:now")
async def backup_now(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Недоступно", show_alert=True)
    await cq.answer("Создаю копию…")
    ok, detail = await do_backup(cq.bot, manual=True)
    await cq.message.answer(("✅ Резервная копия отправлена: " if ok else "❌ Не удалось создать копию: ") + esc(detail))

@router.callback_query(F.data == "bk:restore")
async def backup_restore_help(cq: CallbackQuery):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Недоступно", show_alert=True)
    await cq.message.answer(
        "📥 <b>Безопасное восстановление</b>\n\n"
        "Чтобы не повредить открытую SQLite-БД, восстановление выполняется после остановки бота на хостинге. "
        "Скачай резервную копию и выполни: \n"
        "<code>python tools/restore_backup.py aurora_YYYY-MM-DD_HH-MM.db.gz aurora.db</code>\n\n"
        "Скрипт проверит целостность копии и сохранит текущую БД перед заменой. После этого запусти бота снова."
    )
    await cq.answer()
