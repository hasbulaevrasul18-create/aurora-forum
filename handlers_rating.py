"""⭐ Оценка админов игроками.

После закрытия тикета или чата игрок получает «Оцени работу администратора» с кнопками 1–5 (см. handlers_support._close).
Оценивается тот, кто последним отвечал в тикете/чате; одна оценка на тикет, своего себе не поставишь.
ВЛАДЕЛЕЦ: Админ-панель → «⭐ Рейтинг админов» — рейтинг за текущий месяц и за всё время, «🏆 лучший за месяц» (нужно
          не меньше config.RATING_MIN_VOTES оценок за месяц, чтобы случайная «пятёрка» не победила).
АДМИН ПОДДЕРЖКИ: Панель поддержки → «⭐ Мой рейтинг».
"""
import logging

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb

import config
from db import db
from handlers_support import is_staff
from utils import esc, month_start_ts, month_title, safe_edit, stars_txt

log = logging.getLogger("aurora.rating")
router = Router()
MEDALS = ["🥇", "🥈", "🥉"]


def _name(r: dict) -> str:
    return r.get("game_nick") or r.get("full_name") or (f"@{r['username']}" if r.get("username") else str(r["uid"]))


@router.callback_query(F.data.regexp(r"^rt:\d+:[1-5]$"))
async def cb_rate(cq: CallbackQuery):
    _, tid_s, stars_s = cq.data.split(":")
    tid, stars = int(tid_s), int(stars_s)
    t = await db.get_ticket(tid)
    if not t or t["user_id"] != cq.from_user.id:
        return await cq.answer("Это не твоё обращение", show_alert=True)
    sid = t.get("answered_by")
    if not config.RATING_ENABLED or not sid or t["status"] != "closed":
        return await cq.answer("Оценка недоступна", show_alert=True)
    if not await db.rating_add(tid, cq.from_user.id, sid, stars):
        try:
            await cq.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return await cq.answer("Ты уже поставил оценку", show_alert=True)
    await db.log(cq.from_user.id, "rating", f"#{tid} admin={sid} stars={stars}")
    await safe_edit(cq.message, f"Спасибо за оценку! {'⭐' * stars}{'▫️' * (5 - stars)}\nМы передали её администратору.",
                    Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]))
    await cq.answer("Спасибо!")


# ═══════════════════════ РЕЙТИНГ ДЛЯ ВЛАДЕЛЬЦА ═══════════════════════
def _line(i: int, r: dict) -> str:
    mark = MEDALS[i] if i < 3 else f"{i + 1}."
    return f"{mark} {esc(_name(r))} — <b>{stars_txt(r['avg'])}</b> ({r['n']})"


async def board_text() -> tuple[str, int | None]:
    """(текст, id лучшего за месяц или None). Единый источник и для кнопки, и для статистики."""
    month = await db.rating_board(month_start_ts(), 15)
    total = await db.rating_board(0, 15)
    winner = next((r for r in month if r["n"] >= config.RATING_MIN_VOTES), None)
    lines = [f"⭐ <b>Рейтинг админов</b>\n\n<b>{month_title()}</b>"]
    lines += [_line(i, r) for i, r in enumerate(month)] or ["пока нет оценок"]
    if winner:
        lines.append(f"\n🏆 <b>Лучший за месяц: {esc(_name(winner))}</b> — {stars_txt(winner['avg'])} по {winner['n']} оценкам")
    else:
        lines.append(f"\n🏆 Лучший за месяц пока не определён (нужно минимум {config.RATING_MIN_VOTES} оценок).")
    lines.append("\n<b>За всё время</b>")
    lines += [_line(i, r) for i, r in enumerate(total)] or ["пока нет оценок"]
    lines.append("\n<i>В скобках — число оценок.</i>")
    return "\n".join(lines), winner["uid"] if winner else None


@router.callback_query(F.data == "rt:board")
async def cb_board(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await cq.answer("⛔ Только владелец", show_alert=True)
    text, winner = await board_text()
    rows = []
    if winner:
        rows.append([Btn(text="🏆 Написать победителю (приз)", callback_data=f"dm:to:{winner}")])
    rows.append([Btn(text="◀️ Назад", callback_data="admin:panel")])
    await safe_edit(cq.message, text, Kb(inline_keyboard=rows))
    await cq.answer()


# ═══════════════════════ СВОЙ РЕЙТИНГ ═══════════════════════
@router.callback_query(F.data == "rt:me")
async def cb_me(cq: CallbackQuery):
    if not is_staff(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    uid = cq.from_user.id
    m, a = await db.rating_of(uid, month_start_ts()), await db.rating_of(uid)
    dist = " ".join(f"{k}⭐×{v}" for k, v in a["dist"].items())
    text = (f"⭐ <b>Мой рейтинг</b>\n\n<b>{month_title()}</b>: "
            + (f"{stars_txt(m['avg'])} (оценок: {m['n']})" if m["n"] else "оценок пока нет")
            + "\n<b>За всё время</b>: " + (f"{stars_txt(a['avg'])} (оценок: {a['n']})\n{dist}" if a["n"] else "оценок пока нет"))
    back = "admin:panel" if uid == config.OWNER_ID else "staff:panel"
    await safe_edit(cq.message, text, Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=back)]]))
    await cq.answer()
