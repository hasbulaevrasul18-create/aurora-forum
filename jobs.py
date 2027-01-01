"""Фоновые задачи: уведомление о выходе срока отстоя, ежедневный бэкап базы, лог решений в закрытый чат."""
import asyncio
import gzip
import logging
import os
import shutil
import tempfile
import time

from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb

import config
from db import db
from payments import process_used_promos, spawn
from utils import esc, fmt_dt, fmt_num, mention, post_label

log = logging.getLogger("aurora.jobs")


# ═══════════════════════ СРОК ОТСТОЯ ═══════════════════════
async def term_watcher(bot: Bot):
    """Каждые TERM_CHECK_INTERVAL сек ищет тех, у кого вышел срок, и пишет владельцу с кнопками снятия."""
    while True:
        try:
            for p in await db.posts_term_due(int(time.time())):
                await db.post_mark_notified(p["id"])   # сначала помечаем — чтобы не спамить, даже если отправка упадёт
                name = p.get("game_nick") or p.get("full_name") or str(p["user_id"])
                days = max(0, (int(time.time()) - p["started_at"]) // 86400)
                text = (f"⏱ <b>Срок отстоя вышел</b>\n\n{mention(p['user_id'], name)} — <b>{esc(post_label(p['kind'], p['title'], p['level']))}</b>\n"
                        f"Стоит: <b>{days}</b> дн. (срок {p['term_days']} дн.)\n"
                        f"⚠️ Выговоров: {p.get('warn_n', 0)}/{config.WARN_LIMIT}\n\nСнять как:")
                kb = Kb(inline_keyboard=[
                    [Btn(text=f"✅ Отстоял (+{fmt_num(config.STAFF_REWARD_DONATE)} доната)", callback_data=f"st:o:served:{p['id']}")],
                    [Btn(text="🚪 Ушёл по желанию", callback_data=f"st:o:left:{p['id']}"), Btn(text="❌ Не отстоял", callback_data=f"st:o:failed:{p['id']}")],
                    [Btn(text="📋 Карточка", callback_data=f"st:v:{p['id']}")],
                ])
                try:
                    await bot.send_message(config.OWNER_ID, text, reply_markup=kb)
                except Exception:
                    log.warning("Не удалось сообщить владельцу о сроке #%s", p["id"])
        except Exception:
            log.exception("term_watcher")
        await asyncio.sleep(config.TERM_CHECK_INTERVAL)


# ═══════════════════════ БОНУС-КОДЫ: ВВЕДЁН ЛИ В ИГРЕ ═══════════════════════
async def promo_watcher(bot: Bot):
    """Раз в PROMO_WATCH_INTERVAL сек смотрит fake_promo_use: если кто-то ввёл выданный ботом код — код удаляется из
    fake_promo, помечается использованным, а покупателю приходит «активирован игроком <ник>»."""
    await asyncio.sleep(20)
    while True:
        try:
            await process_used_promos(bot)
        except Exception:
            log.exception("promo_watcher")
        await asyncio.sleep(config.PROMO_WATCH_INTERVAL)


# ═══════════════════════ БЭКАП ═══════════════════════
async def do_backup(bot: Bot, manual: bool = False) -> tuple[bool, str]:
    tmpdir = tempfile.mkdtemp(prefix="aurora_bk_")
    try:
        raw = os.path.join(tmpdir, "aurora.db")
        await db.backup_to(raw)
        stamp = time.strftime("%Y-%m-%d_%H-%M", time.gmtime(time.time() + 3 * 3600))
        gz = os.path.join(tmpdir, f"aurora_{stamp}.db.gz")
        with open(raw, "rb") as f_in, gzip.open(gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
        size = os.path.getsize(gz)
        if size > 49 * 1024 * 1024:
            return False, f"Копия весит {size // 1024 // 1024} МБ — больше лимита Telegram (50 МБ)"
        destination = int(await db.kv_get("backup_chat_id", str(config.OWNER_ID)) or config.OWNER_ID)
        await bot.send_document(destination, FSInputFile(gz),
                                caption=f"💾 Бэкап базы • {fmt_dt(int(time.time()))} МСК • {size // 1024} КБ\n"
                                        f"Разархивируй (.gz) и положи как {os.path.basename(config.DB_PATH)} при восстановлении.")
        await db.kv_set("last_backup", int(time.time()))
        await db.log(0, "backup", f"{'вручную' if manual else 'авто'} {size // 1024} КБ")
        return True, f"{size // 1024} КБ"
    except Exception as e:
        log.exception("backup failed")
        return False, f"{type(e).__name__}: {e}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def backup_loop(bot: Bot):
    """Раз в BACKUP_INTERVAL шлёт владельцу сжатую копию базы. Переживает перезапуски (время последней копии — в базе)."""
    await asyncio.sleep(120)
    while True:
        try:
            last = int(await db.kv_get("last_backup", "0") or 0)
            interval = max(3600, int(await db.kv_get("backup_interval", str(config.BACKUP_INTERVAL)) or config.BACKUP_INTERVAL))
            if time.time() - last >= interval:
                ok, msg = await do_backup(bot)
                if not ok:
                    try:
                        await bot.send_message(config.OWNER_ID, f"⚠️ Не удалось сделать бэкап: {esc(msg)}")
                    except Exception:
                        pass
                    await asyncio.sleep(3600)   # повторим через час
                    continue
        except Exception:
            log.exception("backup_loop")
        try:
            interval = max(3600, int(await db.kv_get("backup_interval", str(config.BACKUP_INTERVAL)) or config.BACKUP_INTERVAL))
        except Exception:
            interval = max(3600, int(config.BACKUP_INTERVAL))
        await asyncio.sleep(min(600, interval))


# ═══════════════════════ ЛОГ В ЗАКРЫТЫЙ ЧАТ ═══════════════════════
LOG_LABELS = {
    "app_create": "📝 Новая заявка",
    "app_accepted": "✅ Заявка принята",
    "app_rejected": "❌ Заявка отклонена",
    "post_grant": "🏷 Выдана должность",
    "post_served": "✅ Отстоял должность",
    "post_left": "🚪 Ушёл по желанию",
    "post_failed": "❌ Не отстоял",
    "post_level": "↕️ Смена уровня",
    "post_term": "⏱ Изменён срок отстоя",
    "staff_reward": "🎁 Выдана награда",
    "warn_add": "⚠️ Выговор",
    "warn_remove": "↩️ Выговор снят",
    "complaint_create": "🚨 Новая жалоба",
    "complaint_accepted": "🚨 Жалоба принята",
    "complaint_rejected": "🚨 Жалоба отклонена",
    "bot_mute": "🔇 Мут в боте",
    "bot_unmute": "🔊 Мут снят",
    "pos_save": "📌 Набор открыт / описание обновлено",
    "pos_toggle": "📌 Набор открыт/закрыт",
    "backup": "💾 Бэкап базы",
}
_warned = {"x": False}


async def _send_log(bot: Bot, actor: int, action: str, details: str):
    who = "система"
    if actor:
        u = await db.get_user(actor)
        who = mention(actor, (u or {}).get("game_nick") or (u or {}).get("full_name") or str(actor))
    text = f"<b>{LOG_LABELS[action]}</b>\n{esc(details)}\n👤 {who} • {fmt_dt(int(time.time()))}"
    try:
        await bot.send_message(config.LOG_CHAT_ID, text[:4000], disable_notification=True)
    except Exception as e:
        if not _warned["x"]:
            _warned["x"] = True
            log.warning("Лог-чат недоступен (%s) — проверь LOG_CHAT_ID и что бот там админ", e)


def install_log_hook(bot: Bot):
    if not config.LOG_CHAT_ID:
        return

    def hook(actor, action, details):
        if action in LOG_LABELS:
            spawn(_send_log(bot, actor, action, details))
    db.log_hook = hook
