"""🗂 Кнопка «Полное досье» в карточке заявки и в карточке состава."""
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb

import config
import dossier
from handlers_apps import can_review, send_long

router = Router()


@router.callback_query(F.data.regexp(r"^ds:\d+(:\d+)?$"))
async def cb_dossier(cq: CallbackQuery, bot: Bot):
    if not can_review(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    parts = cq.data.split(":")
    uid = int(parts[1])
    exclude_app = int(parts[2]) if len(parts) > 2 else 0
    text = await dossier.full(uid, exclude_app, show_complaint_text=cq.from_user.id == config.OWNER_ID)
    await send_long(bot, cq.from_user.id, text, Kb(inline_keyboard=[[Btn(text="✖️ Закрыть", callback_data="ds:x")]]))
    await cq.answer()


@router.callback_query(F.data == "ds:x")
async def cb_close(cq: CallbackQuery):
    try:
        await cq.message.delete()
    except Exception:
        await cq.answer("Ок")
        return
    await cq.answer()
