"""Анкеты: заявки игроков на должности «Лидер» и «Администратор».

ИГРОК:  📝 Подать заявку → выбирает тип (лидер / админ) → выбирает открытую должность → отвечает на вопросы
        по очереди → проверяет анкету → отправляет. Статус своих заявок смотрит в «📋 Мои заявки».
ВЛАДЕЛЕЦ (Админ-панель → 📝 Заявки):
        • 📌 Должности — добавить / открыть / закрыть / удалить должность (на какую сейчас идёт набор);
        • заявки: новые / принятые / отклонённые → открыть, ✅ принять или ❌ отклонить (с комментарием),
          ✉️ написать игроку.
Новая заявка прилетает владельцу сразу (и админам поддержки, если config.APP_STAFF_CAN_REVIEW = True).
"""
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
import dossier
from db import db
from handlers_exam import exam_intro_view, exam_needed
from handlers_support import fmt_ts, who_line
from utils import esc, fmt_num, fmt_wait, post_label, safe_edit

log = logging.getLogger("aurora.apps")
router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE

STATUS_TXT = {"pending": "⏳ на рассмотрении", "accepted": "✅ принята", "rejected": "❌ отклонена"}
STATUS_ICON = {"pending": "⏳", "accepted": "✅", "rejected": "❌"}
PAGE = 8
MSG_LIMIT = 3900


class AppFSM(StatesGroup):
    answering = State()   # игрок отвечает на вопросы
    confirm = State()     # игрок проверяет анкету


class AppAdminFSM(StatesGroup):
    pos_desc = State()     # владелец присылает описание (можно несколькими сообщениями, лимита нет)
    pos_term = State()     # срок отстоя для должности (дней)
    comment = State()
    leader_new = State()   # названия новых лидерок


def _full_access(uid: int) -> bool:
    """Видит и решает ВСЕ заявки: владелец (и админы поддержки, если включено APP_STAFF_CAN_REVIEW)."""
    return uid == config.OWNER_ID or (config.APP_STAFF_CAN_REVIEW and uid in db.staff_ids)


def can_review(uid: int) -> bool:
    """Может открыть раздел заявок: владелец или старший админ (ЗГА и выше)."""
    return _full_access(uid) or uid in db.senior_ids


def scope_level(uid: int):
    """None — все заявки; число — старший админ видит только заявки на админку уровней 1..число."""
    return None if _full_access(uid) else config.SENIOR_REVIEW_MAX_APP_LEVEL


def _in_senior_scope(a: dict) -> bool:
    return a.get("kind") == "admin" and 1 <= int(a.get("level") or 0) <= config.SENIOR_REVIEW_MAX_APP_LEVEL


def can_review_app(uid: int, a: dict) -> bool:
    if _full_access(uid):
        return True
    # старший админ: только Хелпер/Админ, и не свою собственную заявку
    return uid in db.senior_ids and _in_senior_scope(a) and a["user_id"] != uid


def reviewers_for(a: dict) -> list[int]:
    ids = [config.OWNER_ID]
    if config.APP_STAFF_CAN_REVIEW:
        ids += sorted(db.staff_ids - {config.OWNER_ID})
    if _in_senior_scope(a):
        ids += sorted(i for i in db.senior_ids if i not in ids and i != a["user_id"])
    return ids


def _can_dm(uid: int) -> bool:
    return uid == config.OWNER_ID or uid in db.staff_ids


def _back(uid: int) -> str:
    if uid == config.OWNER_ID:
        return "admin:panel"
    return "staff:panel" if uid in db.staff_ids else "menu:back"


def kind_title(kind: str) -> str:
    return config.APP_KINDS.get(kind, kind)


def split_text(text: str, limit: int = MSG_LIMIT) -> list[str]:
    """Режет длинный текст на куски под лимит Telegram: по абзацам, длинные абзацы — по переносам/пробелам
    (HTML-сущности вроде &amp; не рвутся). Ничего не теряется."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for para in text.split("\n\n"):
        while len(para) > limit:
            cut = max(para.rfind("\n", 0, limit), para.rfind(" ", 0, limit))
            if cut < limit // 2:
                cut = limit
                amp = para.rfind("&", 0, cut)
                if amp != -1 and ";" not in para[amp:cut]:
                    cut = amp or limit
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(para[:cut])
            para = para[cut:].lstrip("\n ")
        if not para:
            continue
        if cur and len(cur) + len(para) + 2 > limit:
            parts.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        parts.append(cur)
    return parts


async def send_long(bot: Bot, chat_id: int, text: str, kb=None):
    parts = split_text(text)
    for i, part in enumerate(parts):
        await bot.send_message(chat_id, part, reply_markup=kb if i == len(parts) - 1 else None)


def app_card(a: dict, dossier_text: str = "") -> str:
    who = who_line(a["user_id"], a.get("full_name"), a.get("username"))
    seq = f" • ID в боте: <b>{a['seq_id']}</b>" if a.get("seq_id") is not None else ""
    head = (f"📝 <b>Заявка #{a['id']}</b> — {esc(kind_title(a['kind']))}\n"
            f"📌 Должность: <b>{esc(a['position_title'])}</b>\n"
            f"👤 {who}{seq}\n"
            + (f"🎮 Ник: <code>{esc(a['game_nick'])}</code>\n" if a.get("game_nick") else "")
            + f"📅 {fmt_ts(a['created_at'])} • {STATUS_TXT.get(a['status'], a['status'])}")
    if a["status"] != "pending" and a.get("comment"):
        head += f"\n💬 Комментарий: {esc(a['comment'])}"
    body = "\n\n".join(f"<b>{esc(q)}</b>\n{esc(ans)}" for q, ans in a["answers"])
    if dossier_text:   # досье — сразу под шапкой, чтобы решение принималось не листая анкету
        head += "\n\n" + dossier_text
    return head + "\n\n" + body


def review_kb(a: dict, uid: int) -> Kb:
    rows = []
    if a["status"] == "pending":
        rows.append([Btn(text="✅ Принять", callback_data=f"apps:ok:{a['id']}"),
                     Btn(text="❌ Отклонить", callback_data=f"apps:no:{a['id']}")])
    rows.append([Btn(text="🗂 Полное досье", callback_data=f"ds:{a['user_id']}:{a['id']}")])
    if _can_dm(uid):
        rows.append([Btn(text="✉️ Написать игроку", callback_data=f"dm:to:{a['user_id']}")])
    rows.append([Btn(text="◀️ К заявкам", callback_data="apps:panel")])
    return Kb(inline_keyboard=rows)


# ═══════════════════════ СТОРОНА ИГРОКА ═══════════════════════
async def _menu_view():
    kinds = []
    for kind in config.APP_KINDS:
        n = len(await db.pos_list(kind, only_open=True))
        if n:
            kinds.append((kind, n))
    rows = [[Btn(text=f"{kind_title(k)} • открыто: {n}", callback_data=f"app:k:{k}")] for k, n in kinds]
    rows.append([Btn(text="📋 Мои заявки", callback_data="app:mine")])
    rows.append([Btn(text="◀️ Назад", callback_data="menu:back")])
    if kinds:
        text = ("📝 <b>Подать заявку</b>\n\nНа какую должность хочешь подать анкету?\n"
                "Список открытых должностей ведёт администрация — он меняется.")
    else:
        text = ("📝 <b>Подать заявку</b>\n\n🔒 Сейчас набор закрыт — открытых должностей нет.\n"
                "Загляни позже, когда администрация откроет набор.")
    return text, Kb(inline_keyboard=rows)


@router.message(Command("apply", "анкета", "заявка"), PRIVATE)
async def cmd_apply(message: Message, state: FSMContext):
    await state.clear()
    text, kb = await _menu_view()
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "app:menu")
async def cb_app_menu(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = await _menu_view()
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("app:k:"))
async def cb_app_kind(cq: CallbackQuery):
    kind = cq.data.split(":")[2]
    poss = await db.pos_list(kind, only_open=True)
    if not poss:
        return await cq.answer("Набор на эту роль закрыт", show_alert=True)
    rows = [[Btn(text=p["title"][:60], callback_data=f"app:p:{p['id']}")] for p in poss]
    rows.append([Btn(text="◀️ Назад", callback_data="app:menu")])
    await safe_edit(cq.message, f"{esc(kind_title(kind))}\n\nВыбери, куда подать заявку:", Kb(inline_keyboard=rows))
    await cq.answer()


async def _can_apply(uid: int, pos: dict | None):
    """(ok, текст_ошибки)"""
    if not pos or not pos["is_open"]:
        return False, "Набор на эту должность уже закрыт"
    if await db.app_pending_for(uid, pos["id"]):
        return False, "Твоя заявка на эту должность уже на рассмотрении ⏳"
    cd = await db.get_fcd(uid, "app")
    if cd > 0:
        return False, f"⏳ Следующую заявку можно подать через {fmt_wait(cd)}"
    if await exam_needed(uid, pos["kind"]):
        return False, "📚 Сначала нужно сдать экзамен по правилам — выбери должность заново"
    return True, ""


def _is_free(pos: dict) -> bool:
    """Есть описание → игрок присылает анкету одним сообщением по этому описанию. Нет — обычные вопросы."""
    return bool((pos.get("description") or "").strip())


async def _show(cq: CallbackQuery, text: str, kb: Kb):
    """Короткий текст правим на месте, длинный (описание без лимита) шлём несколькими сообщениями."""
    if len(text) <= MSG_LIMIT:
        return await safe_edit(cq.message, text, kb)
    try:
        await cq.message.delete()
    except Exception:
        pass
    await send_long(cq.bot, cq.message.chat.id, text, kb)


@router.callback_query(F.data.startswith("app:p:"))
async def cb_app_position(cq: CallbackQuery):
    pos = await db.pos_get(int(cq.data.split(":")[2]))
    ok, err = await _can_apply(cq.from_user.id, pos)
    if not ok and pos and pos["is_open"] and await exam_needed(cq.from_user.id, pos["kind"]) \
            and not await db.app_pending_for(cq.from_user.id, pos["id"]) and await db.get_fcd(cq.from_user.id, "app") <= 0:
        # единственное, что мешает, — несданный экзамен: показываем экран экзамена вместо ошибки
        text, kb = await exam_intro_view(cq.from_user.id, pos)
        await safe_edit(cq.message, text, kb)
        return await cq.answer()
    if not ok:
        return await cq.answer(err, show_alert=True)
    desc = f"\n\n{esc(pos['description'])}" if _is_free(pos) else ""
    if _is_free(pos):
        tail = (f"✍️ Заполни анкету <b>строго по описанию выше</b> и отправь её <b>одним сообщением</b> "
                f"(до {fmt_num(config.APP_FORM_MAX)} символов).")
    else:
        tail = f"В анкете <b>{len(config.APP_QUESTIONS[pos['kind']])}</b> вопросов, отвечай честно и развёрнуто (до {config.APP_ANSWER_MAX} символов на ответ)."
    text = f"📌 <b>{esc(pos['title'])}</b> — {esc(kind_title(pos['kind']))}{desc}\n\n{tail}"
    kb = Kb(inline_keyboard=[
        [Btn(text="✍️ Заполнить анкету", callback_data=f"app:go:{pos['id']}")],
        [Btn(text="◀️ Назад", callback_data=f"app:k:{pos['kind']}")],
    ])
    await _show(cq, text, kb)
    await cq.answer()


def _question_text(pos: dict, idx: int) -> str:
    qs = config.APP_QUESTIONS[pos["kind"]]
    return (f"📝 <b>{esc(pos['title'])}</b> • вопрос {idx + 1}/{len(qs)}\n\n{qs[idx][2]}\n\n"
            f"<i>Ответь одним сообщением (до {config.APP_ANSWER_MAX} символов).</i>")


def _free_text(pos: dict) -> str:
    return (f"📝 <b>{esc(pos['title'])}</b>\n\nОтправь анкету <b>одним сообщением</b> по описанию должности "
            f"(до {fmt_num(config.APP_FORM_MAX)} символов).\n\n"
            f"<i>Если описание ушло наверх — прокрути чат вверх, скопируй шаблон и заполни его.</i>")


def _cancel_kb() -> Kb:
    return Kb(inline_keyboard=[[Btn(text="❌ Отмена", callback_data="app:cancel")]])


@router.callback_query(F.data.startswith("app:go:"))
async def cb_app_go(cq: CallbackQuery, state: FSMContext):
    pos = await db.pos_get(int(cq.data.split(":")[2]))
    ok, err = await _can_apply(cq.from_user.id, pos)
    if not ok:
        return await cq.answer(err, show_alert=True)
    free = _is_free(pos)
    await state.set_state(AppFSM.answering)
    await state.update_data(pos_id=pos["id"], idx=0, answers=[], free=free)
    await safe_edit(cq.message, _free_text(pos) if free else _question_text(pos, 0), _cancel_kb())
    await cq.answer()


@router.callback_query(F.data == "app:cancel")
async def cb_app_cancel(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = await _menu_view()
    await safe_edit(cq.message, "❌ Анкета отменена.\n\n" + text, kb)
    await cq.answer()


@router.message(AppFSM.answering, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def app_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    pos = await db.pos_get(data.get("pos_id", 0))
    if not pos or not pos["is_open"]:
        await state.clear()
        return await message.answer("😔 Набор на эту должность закрыли, пока ты заполнял анкету.")
    text = (message.text or "").strip()
    if not text:
        return await message.answer("✍️ Отправь ответ <b>текстом</b>.")
    free = bool(data.get("free"))
    limit = config.APP_FORM_MAX if free else config.APP_ANSWER_MAX
    if len(text) > limit:
        return await message.answer(f"✂️ Слишком длинно ({fmt_num(len(text))}). Сократи до {fmt_num(limit)} символов и отправь снова.")
    if free:
        answers = [["Анкета", text]]
    else:
        qs = config.APP_QUESTIONS[pos["kind"]]
        idx = data["idx"]
        answers = data["answers"] + [[qs[idx][1], text]]
        idx += 1
        if idx < len(qs):
            await state.update_data(idx=idx, answers=answers)
            return await message.answer(_question_text(pos, idx), reply_markup=_cancel_kb())
    await state.set_state(AppFSM.confirm)
    await state.update_data(answers=answers)
    preview = "\n\n".join(f"<b>{esc(q)}</b>\n{esc(a)}" for q, a in answers)
    kb = Kb(inline_keyboard=[
        [Btn(text="✅ Отправить", callback_data="app:send")],
        [Btn(text="🔄 Заполнить заново", callback_data=f"app:go:{pos['id']}"), Btn(text="❌ Отмена", callback_data="app:cancel")],
    ])
    await send_long(message.bot, message.chat.id, f"👀 <b>Проверь анкету</b> — {esc(pos['title'])}\n\n{preview}", kb)


@router.callback_query(F.data == "app:send", StateFilter(AppFSM.confirm))
async def cb_app_send(cq: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    pos = await db.pos_get(data.get("pos_id", 0))
    ok, err = await _can_apply(cq.from_user.id, pos)
    if not ok:
        await state.clear()
        return await cq.answer(err, show_alert=True)
    await state.clear()
    aid = await db.app_create(cq.from_user.id, pos, data["answers"])
    await db.log(cq.from_user.id, "app_create", f"#{aid} {pos['kind']} «{pos['title']}»")
    try:
        await cq.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await cq.message.answer(
        f"✅ <b>Анкета #{aid} отправлена!</b>\nДолжность: {esc(pos['title'])}\n\nКак только администрация рассмотрит заявку — я напишу тебе здесь.",
        reply_markup=Kb(inline_keyboard=[[Btn(text="📋 Мои заявки", callback_data="app:mine")], [Btn(text="◀️ В меню", callback_data="menu:back")]]))
    await cq.answer("Отправлено")
    a = await db.app_get(aid)
    card = app_card(a, await dossier.compact(a["user_id"], exclude_app=aid))
    for rid in reviewers_for(a):
        try:
            await send_long(bot, rid, "🔔 <b>Новая заявка!</b>\n\n" + card, review_kb(a, rid))
        except Exception:
            log.warning("Не удалось отправить заявку #%s пользователю %s", aid, rid)


@router.callback_query(F.data.in_({"app:send", "app:redo"}))
async def cb_app_stale(cq: CallbackQuery):
    await cq.answer("Анкета устарела, начни заново: /apply", show_alert=True)


@router.callback_query(F.data == "app:mine")
async def cb_app_mine(cq: CallbackQuery):
    items = await db.user_apps(cq.from_user.id, 10)
    if not items:
        text = "📋 <b>Мои заявки</b>\n\nТы пока не подавал заявок."
    else:
        lines = ["📋 <b>Мои заявки</b>\n"]
        for a in items:
            line = f"{STATUS_ICON.get(a['status'], '•')} #{a['id']} • {esc(a['position_title'])} — {STATUS_TXT.get(a['status'], a['status'])}"
            if a["status"] != "pending" and a.get("comment"):
                line += f"\n    💬 {esc(a['comment'])}"
            lines.append(line)
        text = "\n".join(lines)
    await safe_edit(cq.message, text, Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="app:menu")]]))
    await cq.answer()


# ═══════════════════════ ПРОВЕРКА ЗАЯВОК (владелец / админы) ═══════════════════════
@router.callback_query(F.data == "apps:panel")
async def cb_apps_panel(cq: CallbackQuery, state: FSMContext):
    if not can_review(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    c = await db.app_counts(scope_level(cq.from_user.id))
    p, a, r = c.get("pending", 0), c.get("accepted", 0), c.get("rejected", 0)
    open_n = len(await db.pos_list(only_open=True))
    all_n = len(await db.pos_list())
    rows = [
        [Btn(text=f"⏳ Новые ({p})", callback_data="apps:l:pending:0")],
        [Btn(text=f"✅ Принятые ({a})", callback_data="apps:l:accepted:0"),
         Btn(text=f"❌ Отклонённые ({r})", callback_data="apps:l:rejected:0")],
    ]
    if cq.from_user.id == config.OWNER_ID:
        rows.append([Btn(text=f"📌 Должности (открыто {open_n} из {all_n})", callback_data="pos:menu")])
    rows.append([Btn(text="◀️ Назад", callback_data=_back(cq.from_user.id))])
    await safe_edit(cq.message, f"📝 <b>Заявки</b>\n\n⏳ Ждут решения: <b>{p}</b>\n✅ Принято: <b>{a}</b>\n❌ Отклонено: <b>{r}</b>", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("apps:l:"))
async def cb_apps_list(cq: CallbackQuery):
    if not can_review(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    _, _, status, page_s = cq.data.split(":")
    page = max(int(page_s), 0)
    scope = scope_level(cq.from_user.id)
    total = (await db.app_counts(scope)).get(status, 0)
    pages = max(1, -(-total // PAGE))
    page = min(page, pages - 1)
    items = await db.apps_by_status(status, PAGE, page * PAGE, max_admin_level=scope)
    rows = []
    for a in items:
        name = a.get("full_name") or (f"@{a['username']}" if a.get("username") else str(a["user_id"]))
        rows.append([Btn(text=f"#{a['id']} • {a['position_title'][:22]} • {name[:18]}", callback_data=f"apps:v:{a['id']}")])
    nav = []
    if page > 0:
        nav.append(Btn(text="◀️", callback_data=f"apps:l:{status}:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="admin:noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶️", callback_data=f"apps:l:{status}:{page + 1}"))
    rows.append(nav)
    rows.append([Btn(text="◀️ Назад", callback_data="apps:panel")])
    title = {"pending": "⏳ Новые заявки", "accepted": "✅ Принятые", "rejected": "❌ Отклонённые"}[status]
    await safe_edit(cq.message, f"{title}: <b>{total}</b>" + ("" if items else "\n\nПусто."), Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("apps:v:"))
async def cb_apps_view(cq: CallbackQuery, bot: Bot):
    if not can_review(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    a = await db.app_get(int(cq.data.split(":")[2]))
    if not a:
        return await cq.answer("Заявка не найдена", show_alert=True)
    if not can_review_app(cq.from_user.id, a):
        return await cq.answer("⛔ Эту заявку рассматривает только владелец", show_alert=True)
    await send_long(bot, cq.from_user.id, app_card(a, await dossier.compact(a["user_id"], exclude_app=a["id"])), review_kb(a, cq.from_user.id))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^apps:(ok|no):\d+$"))
async def cb_apps_decide(cq: CallbackQuery, state: FSMContext):
    if not can_review(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    _, dec, aid_s = cq.data.split(":")
    aid = int(aid_s)
    a = await db.app_get(aid)
    if not a or a["status"] != "pending":
        return await cq.answer("Заявка уже обработана", show_alert=True)
    if not can_review_app(cq.from_user.id, a):
        return await cq.answer("⛔ Эту заявку рассматривает только владелец", show_alert=True)
    await state.set_state(AppAdminFSM.comment)
    await state.update_data(aid=aid, dec=dec, card_chat=cq.message.chat.id, card_msg=cq.message.message_id)
    word = "принять ✅" if dec == "ok" else "отклонить ❌"
    await cq.message.answer(
        f"Заявка #{aid}: <b>{word}</b>\n\nНапиши комментарий для игрока (например, что делать дальше или причину отказа) — "
        f"или нажми «Без комментария».",
        reply_markup=Kb(inline_keyboard=[
            [Btn(text="➡️ Без комментария", callback_data="apps:skip")],
            [Btn(text="◀️ Отмена", callback_data="apps:panel")],
        ]))
    await cq.answer()


async def _finalize(bot: Bot, reviewer_id: int, data: dict, comment: str) -> str:
    aid, dec = data["aid"], data["dec"]
    status = "accepted" if dec == "ok" else "rejected"
    if not await db.app_decide(aid, status, reviewer_id, comment):
        return "⚠️ Заявку уже обработал кто-то другой."
    a = await db.app_get(aid)
    await db.log(reviewer_id, f"app_{status}", f"#{aid} user={a['user_id']} {a['position_title']}")
    # кулдаун на новую заявку — одинаково и после отказа, и после одобрения
    await db.set_fcd(a["user_id"], "app", config.APP_COOLDOWN)
    wait = f"\n\n⏳ Следующую заявку можно подать через {fmt_wait(config.APP_COOLDOWN)}."
    tail = f"\n\n💬 Комментарий администрации:\n{esc(comment)}" if comment else ""
    granted = ""
    if status == "accepted":
        lvl = int(a.get("level") or 0)
        kind = a["kind"]
        title = config.ADMIN_LEVELS.get(lvl) or a["position_title"] if kind == "admin" else a["position_title"]
        pos = await db.pos_get(a["position_id"])
        term = pos["term_days"] if pos else config.DEFAULT_TERM_DAYS
        await db.post_grant(a["user_id"], kind, title, lvl if kind == "admin" else 0, aid, term_days=term)
        label = post_label(kind, title, lvl if kind == "admin" else 0)
        granted = f"\n{'🛡' if kind == 'admin' else '👑'} Тебе выдана должность: <b>{esc(label)}</b>"
        await db.log(reviewer_id, "post_grant", f"user={a['user_id']} {kind} {label} app=#{aid}")
        text = f"🎉 <b>Заявка #{aid} ПРИНЯТА!</b>\nДолжность: <b>{esc(a['position_title'])}</b>{granted}{tail}{wait}"
    else:
        text = f"😔 <b>Заявка #{aid} отклонена.</b>\nДолжность: <b>{esc(a['position_title'])}</b>{tail}{wait}"
    note = ""
    try:
        await bot.send_message(a["user_id"], text, reply_markup=Kb(inline_keyboard=[[Btn(text="✉️ Ответить администрации", callback_data=f"dm:r:{reviewer_id}")]]))
    except Exception:
        note = "\n⚠️ Игроку не удалось доставить сообщение (он заблокировал бота)."
    try:  # убираем кнопки с исходной карточки
        await bot.edit_message_reply_markup(chat_id=data["card_chat"], message_id=data["card_msg"], reply_markup=None)
    except Exception:
        pass
    extra = "\n🏷 Должность выдана автоматически (профиль и список «Состав» обновлены)." if status == "accepted" else ""
    return f"{'✅ Принята' if status == 'accepted' else '❌ Отклонена'}: заявка #{aid}. Игрок уведомлён.{extra}{note}"


def _done_kb(uid_player: int | None, reviewer_id: int | None = None) -> Kb:
    rows = []
    if uid_player and (reviewer_id is None or _can_dm(reviewer_id)):
        rows.append([Btn(text="✉️ Написать игроку", callback_data=f"dm:to:{uid_player}")])
    rows.append([Btn(text="📝 К заявкам", callback_data="apps:panel")])
    return Kb(inline_keyboard=rows)


@router.callback_query(F.data == "apps:skip", StateFilter(AppAdminFSM.comment))
async def cb_apps_skip(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not can_review(cq.from_user.id):
        return
    data = await state.get_data()
    await state.clear()
    a0 = await db.app_get(data["aid"])
    if not a0 or not can_review_app(cq.from_user.id, a0):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    res = await _finalize(bot, cq.from_user.id, data, "")
    a = await db.app_get(data["aid"])
    await safe_edit(cq.message, res, _done_kb(a["user_id"] if a else None, cq.from_user.id))
    await cq.answer()


@router.message(AppAdminFSM.comment, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_apps_comment(message: Message, state: FSMContext, bot: Bot):
    if not can_review(message.from_user.id):
        return
    comment = (message.text or "").strip()
    if not comment:
        return await message.answer("✍️ Нужен текст. Или нажми «Без комментария».")
    data = await state.get_data()
    await state.clear()
    a0 = await db.app_get(data["aid"])
    if not a0 or not can_review_app(message.from_user.id, a0):
        return await message.answer("⛔ Нет доступа")
    res = await _finalize(bot, message.from_user.id, data, comment[:800])
    a = await db.app_get(data["aid"])
    await message.answer(res, reply_markup=_done_kb(a["user_id"] if a else None, message.from_user.id))


# ═══════════════════════ ДОЛЖНОСТИ (только владелец) ═══════════════════════
# Владелец сам выбирает, на кого открыть набор: тип → уровень админки / лидерка из списка → описание
# (что именно должен прислать игрок). Описание — без лимита: можно слать хоть десятью сообщениями подряд.
def _owner_only(cq: CallbackQuery) -> bool:
    return cq.from_user.id == config.OWNER_ID


async def _pos_screen():
    poss = await db.pos_list()
    rows = []
    for p in poss:
        mark = "🟢" if p["is_open"] else "🔴"
        icon = "👑" if p["kind"] == "leader" else "🛡"
        rows.append([Btn(text=f"{mark} {icon} {p['title'][:40]}", callback_data=f"pos:v:{p['id']}")])
    rows.append([Btn(text="➕ Открыть набор на…", callback_data="pos:add")])
    rows.append([Btn(text="🗂 Список лидерок", callback_data="lead:menu")])
    rows.append([Btn(text="◀️ Назад", callback_data="apps:panel")])
    text = ("📌 <b>Должности для заявок</b>\n\n"
            "🟢 — набор открыт, игроки видят её в боте\n🔴 — закрыта (скрыта от игроков)\n"
            "👑 — лидерка, 🛡 — админка\n\n"
            "Нажми на должность — откроется карточка (открыть/закрыть, описание, удалить).\n\n"
            + ("Пока должностей нет — нажми «Открыть набор на…»." if not poss else f"Всего: {len(poss)}"))
    return text, Kb(inline_keyboard=rows)


@router.callback_query(F.data == "pos:menu")
async def cb_pos_menu(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return await cq.answer("⛔ Только владелец", show_alert=True)
    await state.clear()
    text, kb = await _pos_screen()
    await _show(cq, text, kb)
    await cq.answer()


async def _pos_card(pid: int):
    p = await db.pos_get(pid)
    if not p:
        return None, None
    d = p["description"] or ""
    preview = esc(d[:700]) + ("…" if len(d) > 700 else "")
    lvl = f" • {p['level']} ур." if p.get("level") else ""
    text = (f"📌 <b>{esc(p['title'])}</b> — {esc(kind_title(p['kind']))}{lvl}\n"
            f"Статус: {'🟢 набор открыт' if p['is_open'] else '🔴 набор закрыт'}\n"
            f"Срок отстоя: <b>{(str(p.get('term_days')) + ' дн.') if p.get('term_days') else 'без срока'}</b>\n"
            f"Описание: <b>{fmt_num(len(d))}</b> симв.\n\n"
            + (preview if d else "<i>Описания нет — игрок увидит обычные вопросы анкеты.</i>"))
    rows = [[Btn(text="🔴 Закрыть набор" if p["is_open"] else "🟢 Открыть набор", callback_data=f"pos:t:{pid}")],
            [Btn(text="✏️ Изменить описание", callback_data=f"pos:ed:{pid}")],
            [Btn(text="⏱ Срок отстоя", callback_data=f"pos:term:{pid}")]]
    if len(d) > 700:
        rows.append([Btn(text="👁 Показать описание полностью", callback_data=f"pos:full:{pid}")])
    rows.append([Btn(text="🗑 Удалить", callback_data=f"pos:d:{pid}")])
    rows.append([Btn(text="◀️ К должностям", callback_data="pos:menu")])
    return text, Kb(inline_keyboard=rows)


@router.callback_query(F.data.startswith("pos:v:"))
async def cb_pos_view(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    await state.clear()
    text, kb = await _pos_card(int(cq.data.split(":")[2]))
    if not text:
        return await cq.answer("Должность не найдена", show_alert=True)
    await _show(cq, text, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("pos:full:"))
async def cb_pos_full(cq: CallbackQuery, bot: Bot):
    if not _owner_only(cq):
        return
    p = await db.pos_get(int(cq.data.split(":")[2]))
    if not p:
        return await cq.answer("Не найдена", show_alert=True)
    await send_long(bot, cq.from_user.id, f"📄 <b>Описание — {esc(p['title'])}</b>\n\n{esc(p['description'])}",
                    Kb(inline_keyboard=[[Btn(text="◀️ К карточке", callback_data=f"pos:v:{p['id']}")]]))
    await cq.answer()


@router.callback_query(F.data.startswith("pos:t:"))
async def cb_pos_toggle(cq: CallbackQuery):
    if not _owner_only(cq):
        return
    pid = int(cq.data.split(":")[2])
    await db.pos_toggle(pid)
    p = await db.pos_get(pid)
    if p:
        await db.log(cq.from_user.id, "pos_toggle", f"#{pid} {p['title']} open={p['is_open']}")
    text, kb = await _pos_card(pid)
    if text:
        await _show(cq, text, kb)
    await cq.answer("Набор открыт" if p and p["is_open"] else "Набор закрыт")


@router.callback_query(F.data.startswith("pos:d:"))
async def cb_pos_delete_ask(cq: CallbackQuery):
    if not _owner_only(cq):
        return
    p = await db.pos_get(int(cq.data.split(":")[2]))
    if not p:
        return await cq.answer("Уже удалена", show_alert=True)
    await safe_edit(cq.message, f"🗑 Удалить должность <b>{esc(p['title'])}</b>?\nУже поданные заявки и выданные должности останутся.",
                    Kb(inline_keyboard=[[Btn(text="✅ Да, удалить", callback_data=f"pos:dd:{p['id']}"), Btn(text="◀️ Нет", callback_data=f"pos:v:{p['id']}")]]))
    await cq.answer()


@router.callback_query(F.data.startswith("pos:dd:"))
async def cb_pos_delete(cq: CallbackQuery):
    if not _owner_only(cq):
        return
    pid = int(cq.data.split(":")[2])
    p = await db.pos_get(pid)
    await db.pos_delete(pid)
    if p:
        await db.log(cq.from_user.id, "pos_delete", f"#{pid} {p['title']}")
    text, kb = await _pos_screen()
    await _show(cq, text, kb)
    await cq.answer("Удалена")


# ───── выбор «на кого открыть набор» ─────
@router.callback_query(F.data == "pos:add")
async def cb_pos_add(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    await state.clear()
    rows = [[Btn(text=kind_title(k), callback_data=f"pos:addk:{k}")] for k in config.APP_KINDS]
    rows.append([Btn(text="◀️ Отмена", callback_data="pos:menu")])
    await safe_edit(cq.message, "➕ <b>Открыть набор</b>\n\nНа что набор — лидерка или админка?", Kb(inline_keyboard=rows))
    await cq.answer()


async def _leader_picker() -> tuple[str, Kb]:
    leaders = await db.leader_list()
    rows, row = [], []
    for l in leaders:
        row.append(Btn(text=l["title"][:28], callback_data=f"pos:addf:{l['id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([Btn(text="➕ Добавить лидерку в список", callback_data="lead:add")])
    rows.append([Btn(text="◀️ Назад", callback_data="pos:add")])
    text = ("👑 <b>Набор на лидерку</b>\n\nВыбери, на кого открыть заявки"
            + (f" (в списке: {len(leaders)})." if leaders else ".\nСписок пуст — добавь лидерки кнопкой ниже."))
    return text, Kb(inline_keyboard=rows)


@router.callback_query(F.data.startswith("pos:addk:"))
async def cb_pos_add_kind(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    kind = cq.data.split(":")[2]
    if kind not in config.APP_KINDS:
        return await cq.answer()
    await state.clear()
    if kind == "admin":
        rows = [[Btn(text=f"{lvl}. {name}", callback_data=f"pos:addl:{lvl}")]
                for lvl, name in config.ADMIN_LEVELS.items() if lvl < config.OWNER_ADMIN_LEVEL]
        rows.append([Btn(text="◀️ Назад", callback_data="pos:add")])
        await safe_edit(cq.message, "🛡 <b>Набор в админку</b>\n\nНа какой уровень открыть заявки?", Kb(inline_keyboard=rows))
    else:
        text, kb = await _leader_picker()
        await safe_edit(cq.message, text, kb)
    await cq.answer()


async def _start_desc(cq: CallbackQuery, state: FSMContext, kind: str, title: str, level: int):
    ex = await db.pos_find(kind, title)
    await state.set_state(AppAdminFSM.pos_desc)
    await state.update_data(kind=kind, title=title, level=level, parts=[], edit_pid=ex["id"] if ex else 0)
    note = "\n\n⚠️ Такая должность уже есть — описание заменится, набор откроется." if ex else ""
    await safe_edit(cq.message, _desc_prompt(f"{esc(kind_title(kind))} • <b>{esc(title)}</b>{note}"), _desc_kb())


def _desc_prompt(head: str) -> str:
    return (f"{head}\n\n✍️ Пришли <b>описание</b>: что именно человек должен прислать в заявке "
            f"(шаблон анкеты, требования, что указать).\n\n"
            f"Лимита нет — можно отправить несколько сообщений подряд, я склею их по порядку. "
            f"Закончил — нажми «✅ Готово». Игрок отправит анкету одним сообщением до {fmt_num(config.APP_FORM_MAX)} символов.\n\n"
            f"«📋 Без описания» — игрок ответит на стандартные вопросы анкеты.")


def _desc_kb(count: int = 0) -> Kb:
    rows = []
    if count:
        rows.append([Btn(text="✅ Готово", callback_data="pos:done")])
    rows.append([Btn(text="📋 Без описания", callback_data="pos:nodesc"), Btn(text="◀️ Отмена", callback_data="pos:menu")])
    return Kb(inline_keyboard=rows)


@router.callback_query(F.data.startswith("pos:addl:"))
async def cb_pos_add_level(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    lvl = int(cq.data.split(":")[2])
    if lvl not in config.ADMIN_LEVELS or lvl >= config.OWNER_ADMIN_LEVEL:
        return await cq.answer("Такого уровня нет", show_alert=True)
    await _start_desc(cq, state, "admin", config.ADMIN_LEVELS[lvl], lvl)
    await cq.answer()


@router.callback_query(F.data.startswith("pos:addf:"))
async def cb_pos_add_leader(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    l = await db.leader_get(int(cq.data.split(":")[2]))
    if not l:
        return await cq.answer("Лидерки нет в списке", show_alert=True)
    await _start_desc(cq, state, "leader", l["title"], 0)
    await cq.answer()


@router.callback_query(F.data.startswith("pos:ed:"))
async def cb_pos_edit(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    p = await db.pos_get(int(cq.data.split(":")[2]))
    if not p:
        return await cq.answer("Не найдена", show_alert=True)
    await state.set_state(AppAdminFSM.pos_desc)
    await state.update_data(kind=p["kind"], title=p["title"], level=p.get("level") or 0, parts=[], edit_pid=p["id"])
    await safe_edit(cq.message, _desc_prompt(f"✏️ <b>{esc(p['title'])}</b> — новое описание (старое заменится)"), _desc_kb())
    await cq.answer()


@router.message(AppAdminFSM.pos_desc, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def pos_desc_msg(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    text = (message.text or "").strip()
    if not text:
        return await message.answer("✍️ Нужен текст.")
    data = await state.get_data()
    # id сообщения нужен, чтобы склеить части в правильном порядке, даже если они обработались вразнобой
    parts = list(data.get("parts", [])) + [[message.message_id, text]]
    await state.update_data(parts=parts)
    total = sum(len(t) for _, t in parts)
    await message.answer(f"✅ Принято: частей {len(parts)}, всего {fmt_num(total)} симв.\nПришли ещё или нажми «Готово».",
                         reply_markup=_desc_kb(len(parts)))


async def _save_position(uid: int, data: dict, desc: str) -> int:
    """Создаёт должность или обновляет существующую (и открывает набор). Возвращает id."""
    pid = data.get("edit_pid") or 0
    if pid and await db.pos_get(pid):
        was_edit = True
    else:
        ex = await db.pos_find(data["kind"], data["title"])
        pid, was_edit = (ex["id"], True) if ex else (0, False)
    if was_edit:
        await db.pos_set_desc(pid, desc, open_=True)
    else:
        pid = await db.pos_add(data["kind"], data["title"], desc, data.get("level") or 0)
    await db.log(uid, "pos_save", f"#{pid} {data['kind']} {data['title']} desc={len(desc)}")
    return pid


async def _finish_desc(cq: CallbackQuery, state: FSMContext, desc: str):
    data = await state.get_data()
    await state.clear()
    if not data.get("kind"):
        return await cq.answer("Сессия устарела, начни заново", show_alert=True)
    pid = await _save_position(cq.from_user.id, data, desc)
    text, kb = await _pos_card(pid)
    await safe_edit(cq.message, "✅ <b>Готово, набор открыт.</b>\n\n" + text, kb)
    await cq.answer("Сохранено")


@router.callback_query(F.data == "pos:done", StateFilter(AppAdminFSM.pos_desc))
async def cb_pos_done(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    data = await state.get_data()
    parts = sorted(data.get("parts", []), key=lambda x: x[0])
    desc = "\n".join(t for _, t in parts).strip()
    if not desc:
        return await cq.answer("Сначала пришли текст или нажми «Без описания»", show_alert=True)
    await _finish_desc(cq, state, desc)


@router.callback_query(F.data == "pos:nodesc", StateFilter(AppAdminFSM.pos_desc))
async def cb_pos_nodesc(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    await _finish_desc(cq, state, "")


@router.callback_query(F.data.in_({"pos:done", "pos:nodesc"}))
async def cb_pos_stale(cq: CallbackQuery):
    await cq.answer("Это уже сохранено или сессия устарела", show_alert=True)


# ───── список лидерок ─────
async def _lead_screen():
    leaders = await db.leader_list()
    rows, row = [], []
    for l in leaders:
        row.append(Btn(text=f"🗑 {l['title'][:24]}", callback_data=f"lead:d:{l['id']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([Btn(text="➕ Добавить лидерки", callback_data="lead:add")])
    rows.append([Btn(text="◀️ К должностям", callback_data="pos:menu")])
    text = (f"🗂 <b>Список лидерок</b> — {len(leaders)}\n\n"
            "Это те лидерки, на которые ты можешь открывать набор. Нажми на лидерку, чтобы убрать её из списка "
            "(открытые должности и выданные места не пострадают).")
    return text, Kb(inline_keyboard=rows)


@router.callback_query(F.data == "lead:menu")
async def cb_lead_menu(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    await state.clear()
    text, kb = await _lead_screen()
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("lead:d:"))
async def cb_lead_delete(cq: CallbackQuery):
    if not _owner_only(cq):
        return
    l = await db.leader_get(int(cq.data.split(":")[2]))
    await db.leader_delete(int(cq.data.split(":")[2]))
    if l:
        await db.log(cq.from_user.id, "leader_list_del", l["title"])
    text, kb = await _lead_screen()
    await safe_edit(cq.message, text, kb)
    await cq.answer("Убрана из списка")


@router.callback_query(F.data == "lead:add")
async def cb_lead_add(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    await state.set_state(AppAdminFSM.leader_new)
    await safe_edit(cq.message, "➕ <b>Новые лидерки</b>\n\nПришли названия — <b>каждое с новой строки</b>, например:\n"
                    "<code>Полиция ЛС\nПолиция СФ\nПолиция ЛВ</code>",
                    Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="lead:menu")]]))
    await cq.answer()


@router.message(AppAdminFSM.leader_new, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def lead_new_msg(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    names = [x.strip() for x in (message.text or "").splitlines() if x.strip()]
    if not names:
        return await message.answer("✍️ Пришли хотя бы одно название.")
    added = 0
    for n in names:
        if await db.leader_add(n[:40]):
            added += 1
    await state.clear()
    await db.log(message.from_user.id, "leader_list_add", f"{added} шт.")
    text, kb = await _lead_screen()
    await message.answer(f"✅ Добавлено: {added} (повторы пропущены)\n\n" + text, reply_markup=kb)


# ───── срок отстоя для должности ─────
@router.callback_query(F.data.startswith("pos:term:"))
async def cb_pos_term(cq: CallbackQuery, state: FSMContext):
    if not _owner_only(cq):
        return
    p = await db.pos_get(int(cq.data.split(":")[2]))
    if not p:
        return await cq.answer("Не найдена", show_alert=True)
    await state.set_state(AppAdminFSM.pos_term)
    await state.update_data(pid=p["id"])
    await safe_edit(cq.message, f"⏱ <b>Срок отстоя</b> — {esc(p['title'])}\n\nСейчас: <b>{p.get('term_days') or 0}</b> дн. "
                    f"Пришли новое число дней (<code>0</code> — без срока).\n"
                    f"Это для новых назначений; тем, кто уже стоит, срок меняется в «Состав» → карточка человека.",
                    Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data=f"pos:v:{p['id']}")]]))
    await cq.answer()


@router.message(AppAdminFSM.pos_term, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def pos_term_msg(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return
    t = (message.text or "").strip()
    if not t.isdigit() or int(t) > 3650:
        return await message.answer("✍️ Пришли число дней от 0 до 3650.")
    data = await state.get_data()
    await state.clear()
    await db.pos_set_term(data["pid"], int(t))
    text, kb = await _pos_card(data["pid"])
    if text:
        await message.answer(f"✅ Срок отстоя: <b>{t}</b> дн.\n\n" + text, reply_markup=kb)
