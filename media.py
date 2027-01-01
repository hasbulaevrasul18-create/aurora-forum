"""Локальные иллюстрации интерфейса Aurora Bot.

Файлы хранятся рядом с кодом, поэтому меню не зависят от внешних URL.
Если изображение отсутствует или Telegram не принимает файл, отправляем обычный текст.
"""
from pathlib import Path
import logging

from aiogram.types import FSInputFile, Message

log = logging.getLogger("aurora.media")
ASSET_DIR = Path(__file__).resolve().parent / "assets"

MEDIA = {
    "home": "aurora_banner.jpg",
    "vip": "vip.jpg",
    "donate": "donate.jpg",
    "business": "business_tower.jpg",
    "houses": "house_modern.jpg",
    "house_luxury": "house_mansion.jpg",
    "cars": "car_sport.jpg",
    "car_suv": "car_suv.jpg",
    "car_super": "car_super.jpg",
    "cases": "cases.jpg",
    "clans": "clan.jpg",
    "events": "events.jpg",
    "achievements": "achievements.jpg",
    "trade": "trade.jpg",
    "games": "games.jpg",
    "business_cafe": "business_cafe.jpg",
    "business_casino": "business_casino.jpg",
}


async def send_media(
    message: Message,
    key: str,
    caption: str,
    reply_markup=None,
    *,
    replace: bool = False,
):
    """Отправить фото-карточку категории; replace удаляет предыдущее меню."""
    if replace:
        try:
            await message.delete()
        except Exception:
            pass

    filename = MEDIA.get(key)
    path = ASSET_DIR / filename if filename else None
    if path and path.is_file():
        try:
            return await message.answer_photo(
                photo=FSInputFile(path), caption=caption[:1024], reply_markup=reply_markup
            )
        except Exception:
            log.exception("Не удалось отправить иллюстрацию %s", key)

    return await message.answer(caption, reply_markup=reply_markup)
