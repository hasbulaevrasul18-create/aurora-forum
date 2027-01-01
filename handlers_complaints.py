"""🚨 Жалобы на админов и лидеров.

ИГРОК: «🚨 Жалоба на админа» (или /complaint) → выбирает человека из списка текущего состава → описывает нарушение
       (до 2500 символов; можно приложить скриншот — фото с подписью) → жалоба уходит владельцу. Кулдаун — COMPLAINT_COOLDOWN.
ВЛАДЕЛЕЦ: карточка жалобы с кнопками ✅ Принять / ❌ Отклонить / ⚠️ Принять и выдать выговор. Игроку приходит решение.
          Все жалобы — Админ-панель → «🚨 Жалобы».
"""
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
from db import db
from handlers_apps import send_long
from handlers_staff import issue_warn
from handlers_support import fmt_ts
from utils import esc, fmt_num, fmt_wait, mention, post_label, safe_edit

log = logging.getLogger("aurora.complaints")
router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE
PAGE = 8

STATUS_TXT = {"pending": "⏳ ждёт решения", "accepted": "✅ принята", "rejected": "❌ отклонена"}


class CmpFSM(StatesGroup):
    text = State()


def _pname(p: dict) -> str:
    return p.get("game_nick") or p.get("full_name") or (f"@{p['username']}" if p.get("username") else str(p["user_id"]))


# ═══════════════════════ СТОРОНА ИГРОКА ═══════════════════════
async def _list_view(uid: int, page: int):
    items = [p for p in await db.post_list(None, 200, 0, exclude_user=uid) if p["user_id"] != config.OWNER_ID]
    total = len(items)
    pages = max(1, -(-total // PAGE))
    page = min(max(page, 0), pages - 1)
    chunk = items[page * PAGE:(page + 1) * PAGE]
    rows = [[Btn(text=f"{'🛡' if p['kind'] == 'admin' else '👑'} {_pname(p)[:20]} • {post_label(p['kind'], p['title'], p['level'])[:22]}",
                 callback_data=f"cmp:t:{p['id']}")] for p in chunk]
    nav = []
    if page > 0:
        nav.append(Btn(text="◀️", callback_data=f"cmp:p:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="admin:noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶️", callback_data=f"cmp:p:{page + 1}"))
    rows.append(nav)
    rows.append([Btn(text="◀️ Назад", callback_data="menu:back")])
    text = ("🚨 <b>Жалоба на админа / лидера</b>\n\nВыбери того, на кого жалуешься."
            if items else "🚨 <b>Жалоба</b>\n\nСейчас в составе нет людей, на которых можно пожаловаться.")
    return text, Kb(inline_keyboard=rows)


async def _start(uid: int):
    cd = await db.get_fcd(uid, "cmp")
    if cd > 0:
        return False, f"⏳ Следующую жалобу можно отправить через {fmt_wait(cd)}"
    return True, ""


@router.message(Command("complaint", "жалоба"), PRIVATE)
async def cmd_complaint(message: Message, state: FSMContext):
    await state.clear()
    ok, err = await _start(message.from_user.id)
    if not ok:
        return await message.answer(err)
    text, kb = await _list_view(message.from_user.id, 0)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "cmp:menu")
async def cb_menu(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    ok, err = await _start(cq.from_user.id)
    if not ok:
        return await cq.answer(err, show_alert=True)
    text, kb = await _list_view(cq.from_user.id, 0)
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.regexp(r"^cmp:p:\d+$"))
async def cb_page(cq: CallbackQuery):
    text, kb = await _list_view(cq.from_user.id, int(cq.data.split(":")[2]))
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.regexp(r"^cmp:t:\d+$"))
async def cb_target(cq: CallbackQuery, state: FSMContext):
    ok, err = await _start(cq.from_user.id)
    if not ok:
        return await cq.answer(err, show_alert=True)
    p = await db.post_get(int(cq.data.split(":")[2]))
    if not p or p["status"] != "active" or p["user_id"] == cq.from_user.id or p["user_id"] == config.OWNER_ID:
        return await cq.answer("Этого человека выбрать нельзя", show_alert=True)
    await state.set_state(CmpFSM.text)
    await state.update_data(post_id=p["id"])
    await safe_edit(cq.message,
                    f"🚨 Жалоба на <b>{esc(_pname(p))}</b> — {esc(post_label(p['kind'], p['title'], p['level']))}\n\n"
                    f"Опиши нарушение: что произошло, когда, кто видел (до {fmt_num(config.COMPLAINT_MAX)} символов).\n"
                    f"📎 Скриншот приложи <b>фото с подписью</b> — подпись и будет текстом жалобы.",
                    Kb(inline_keyboard=[[Btn(text="❌ Отмена", callback_data="cmp:cancel")]]))
    await cq.answer()


@router.callback_query(F.data == "cmp:cancel")
async def cb_cancel(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(cq.message, "❌ Жалоба отменена.", Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]))
    await cq.answer()


def _card(c: dict) -> str:
    who = mention(c["user_id"], c.get("u_name") or str(c["user_id"]))
    if c.get("u_username"):
        who += f" (@{esc(c['u_username'])})"
    tname = c.get("t_nick") or c.get("t_name") or str(c["target_user_id"])
    t = mention(c["target_user_id"], tname) + (f" (@{esc(c['t_username'])})" if c.get("t_username") else "")
    head = (f"🚨 <b>Жалоба #{c['id']}</b> — {STATUS_TXT.get(c['status'], c['status'])}\n"
            f"👤 От: {who} • <code>{c['user_id']}</code>"
            + (f" • ник <code>{esc(c['u_nick'])}</code>" if c.get("u_nick") else "") + "\n"
            f"🎯 На: {t} • {esc(c['target_label'])}\n"
            f"📅 {fmt_ts(c['created_at'])}" + (" • 📎 есть скриншот" if c.get("photo_id") else ""))
    return head + "\n\n" + esc(c["text"])


def _review_kb(c: dict) -> Kb:
    rows = []
    if c["status"] == "pending":
        rows.append([Btn(text="✅ Принять", callback_data=f"cmpa:ok:{c['id']}"), Btn(text="❌ Отклонить", callback_data=f"cmpa:no:{c['id']}")])
        rows.append([Btn(text="⚠️ Принять и выдать выговор", callback_data=f"cmpa:warn:{c['id']}")])
    rows.append([Btn(text="✉️ Написать игроку", callback_data=f"dm:to:{c['user_id']}")])
    rows.append([Btn(text="◀️ К жалобам", callback_data="cmpa:panel")])
    return Kb(inline_keyboard=rows)


@router.message(CmpFSM.text, PRIVATE, lambda m: not (m.text or m.caption or "").startswith("/"))
async def msg_text(message: Message, state: FSMContext, bot: Bot):
    text = (message.text or message.caption or "").strip()
    photo = message.photo[-1].file_id if message.photo else ""
    if not text:
        return await message.answer("✍️ Нужно описание текстом (или фото с подписью).")
    if len(text) > config.COMPLAINT_MAX:
        return await message.answer(f"✂️ Слишком длинно ({fmt_num(len(text))}). Сократи до {fmt_num(config.COMPLAINT_MAX)} символов и отправь снова.")
    data = await state.get_data()
    p = await db.post_get(data.get("post_id", 0))
    await state.clear()
    if not p or p["status"] != "active":
        return await message.answer("😔 Этот человек уже не в составе.")
    ok, err = await _start(message.from_user.id)
    if not ok:
        return await message.answer(err)
    label = f"{post_label(p['kind'], p['title'], p['level'])}"
    cid = await db.complaint_create(message.from_user.id, p["user_id"], p["id"], label, text, photo)
    await db.set_fcd(message.from_user.id, "cmp", config.COMPLAINT_COOLDOWN)
    await db.log(message.from_user.id, "complaint_create", f"#{cid} на {_pname(p)} ({label})")
    await message.answer(f"✅ <b>Жалоба #{cid} отправлена.</b>\nАдминистрация рассмотрит её, и я напишу тебе решение.",
                         reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ В меню", callback_data="menu:back")]]))
    c = await db.complaint_get(cid)
    try:
        if photo:
            await bot.send_photo(config.OWNER_ID, photo, caption=f"📎 Скриншот к жалобе #{cid}")
        await send_long(bot, config.OWNER_ID, "🔔 <b>Новая жалоба!</b>\n\n" + _card(c), _review_kb(c))
    except Exception:
        log.warning("Не удалось отправить жалобу #%s владельцу", cid)


# ═══════════════════════ ВЛАДЕЛЕЦ ═══════════════════════
def _owner(uid: int) -> bool:
    return uid == config.OWNER_ID


@router.callback_query(F.data == "cmpa:panel")
async def cb_panel(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return await cq.answer("⛔ Только владелец", show_alert=True)
    await state.clear()
    cnt = await db.complaint_counts()
    items = await db.complaints_by_status("pending", 20, 0)
    rows = [[Btn(text=f"#{c['id']} • {(c.get('t_nick') or c.get('t_name') or c['target_user_id'])}"[:30] + f" ← {(c.get('u_nick') or c.get('u_name') or c['user_id'])}"[:22],
                callback_data=f"cmpa:v:{c['id']}")] for c in items]
    rows.append([Btn(text=f"✅ Принятые ({cnt.get('accepted', 0)})", callback_data="cmpa:h:accepted"),
                 Btn(text=f"❌ Отклонённые ({cnt.get('rejected', 0)})", callback_data="cmpa:h:rejected")])
    rows.append([Btn(text="◀️ Назад", callback_data="admin:panel")])
    await safe_edit(cq.message, f"🚨 <b>Жалобы</b>\n\n⏳ Ждут решения: <b>{cnt.get('pending', 0)}</b>", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^cmpa:h:(accepted|rejected)$"))
async def cb_history(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    status = cq.data.split(":")[2]
    items = await db.complaints_by_status(status, 20, 0)
    rows = [[Btn(text=f"#{c['id']} • {(c.get('t_nick') or c.get('t_name') or c['target_user_id'])}"[:40], callback_data=f"cmpa:v:{c['id']}")] for c in items]
    rows.append([Btn(text="◀️ Назад", callback_data="cmpa:panel")])
    await safe_edit(cq.message, f"{'✅ Принятые' if status == 'accepted' else '❌ Отклонённые'} жалобы (последние 20)" + ("" if items else "\n\nПусто."),
                    Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^cmpa:v:\d+$"))
async def cb_view(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    c = await db.complaint_get(int(cq.data.split(":")[2]))
    if not c:
        return await cq.answer("Не найдена", show_alert=True)
    if c.get("photo_id"):
        try:
            await bot.send_photo(cq.from_user.id, c["photo_id"], caption=f"📎 Скриншот к жалобе #{c['id']}")
        except Exception:
            pass
    await send_long(bot, cq.from_user.id, _card(c), _review_kb(c))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^cmpa:(ok|no|warn):\d+$"))
async def cb_decide(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    _, dec, cid_s = cq.data.split(":")
    cid = int(cid_s)
    status = "rejected" if dec == "no" else "accepted"
    if not await db.complaint_decide(cid, status, cq.from_user.id):
        return await cq.answer("Жалоба уже обработана", show_alert=True)
    c = await db.complaint_get(cid)
    await db.log(cq.from_user.id, f"complaint_{status}", f"#{cid} на {c.get('t_nick') or c.get('t_name') or c['target_user_id']}")
    extra = ""
    if dec == "warn":
        p = await db.post_get(c["post_id"])
        if p and p["status"] == "active":
            extra = "\n" + await issue_warn(bot, p, f"Жалоба #{cid}: {c['text'][:200]}", cq.from_user.id)
        else:
            extra = "\n⚠️ Выговор не выдан — человек уже не в составе."
    msg = (f"✅ <b>Жалоба #{cid} принята.</b> Спасибо, что сообщил — меры будут приняты." if status == "accepted"
           else f"❌ <b>Жалоба #{cid} отклонена.</b> Нарушения не подтвердились.")
    note = ""
    try:
        await bot.send_message(c["user_id"], msg)
    except Exception:
        note = "\n⚠️ Игроку не удалось отправить решение."
    try:
        await cq.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await cq.message.answer(f"{'✅ Принята' if status == 'accepted' else '❌ Отклонена'}: жалоба #{cid}.{extra}{note}",
                            reply_markup=Kb(inline_keyboard=[[Btn(text="🚨 К жалобам", callback_data="cmpa:panel")]]))
    await cq.answer("Готово")
