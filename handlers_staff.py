"""Состав: кто стоит на админке / лидерке (только владелец).

• Админ-панель → «👥 Состав» → 🛡 Админы / 👑 Лидеры → нажимаешь на человека → видишь карточку.
• Снятие с должности — три исхода:
    🚪 ушёл по желанию  /  ❌ не отстоял  /  ✅ отстоял
  За «✅ отстоял» создаётся бонус-код на STAFF_REWARD_DONATE (15 000) в MySQL (fake_promo) и уходит игроку в бот.
  Если MySQL недоступен — награда помечается «не выдана», в карточке появляется кнопка «🔁 Выдать награду».
• ⬆️ / ⬇️ — менять уровень админа (1–5; 6 — владелец, его снять нельзя).
• ➕ Назначить вручную — для тех, кто уже стоит на сервере и не подавал заявку (игрок должен хотя бы раз запустить бота).
• 📜 История — все, кого сняли, и чем закончилось.
"""
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
import dossier
from db import db
import time

from jobs import do_backup
from mysql_db import add_donate_by_nick
from payments import issue_promo, spawn
from utils import esc, fmt_dt, fmt_num, mention, month_start_ts, month_title, post_label, safe_edit, stars_txt

log = logging.getLogger("aurora.staff")
router = Router()
PRIVATE = F.chat.type == ChatType.PRIVATE
PAGE = 8

KIND_ICON = {"admin": "🛡", "leader": "👑"}
KIND_NAME = {"admin": "Админы", "leader": "Лидеры"}
OUTCOME_TXT = {
    "left": "🚪 ушёл по желанию",
    "failed": "❌ не отстоял",
    "served": "✅ отстоял",
    "replaced": "🔄 заменён другой должностью",
}


class StaffFSM(StatesGroup):
    add_user = State()      # владелец присылает @username / ID / ник человека для ручного назначения
    warn_reason = State()   # причина выговора
    term = State()          # новый срок отстоя (дней)


def _owner(uid: int) -> bool:
    return uid == config.OWNER_ID


def _name(p: dict) -> str:
    return p.get("game_nick") or p.get("full_name") or (f"@{p['username']}" if p.get("username") else str(p["user_id"]))


def _label(p: dict) -> str:
    return post_label(p["kind"], p["title"], p.get("level") or 0)


def _days(p: dict) -> int:
    end = p.get("ended_at") or int(time.time())
    return max(0, (end - (p.get("started_at") or end)) // 86400)


def _is_owner_post(p: dict) -> bool:
    return p["kind"] == "admin" and (p.get("level") or 0) >= config.OWNER_ADMIN_LEVEL


# ═══════════════════════ НАГРАДА ═══════════════════════
async def give_reward(bot: Bot, pid: int) -> tuple[bool, str]:
    """Создаёт бонус-код на STAFF_REWARD_DONATE в MySQL и отправляет его игроку. Один «отстоял» = одна награда."""
    p = await db.post_get(pid)
    if not p:
        return False, "Должность не найдена"
    if not await db.reward_claim(pid):
        return False, "Награда уже выдана (или выдаётся прямо сейчас)"
    amount = config.STAFF_REWARD_DONATE
    nick = (p.get("game_nick") or "").strip()
    note = ""
    if config.direct_donate_enabled():
        if nick:
            ok_d, why = await add_donate_by_nick(nick, amount)
            if ok_d:
                await db.reward_set(pid, "paid", f"direct:{nick}")
                await db.log(0, "staff_reward", f"post=#{pid} user={p['user_id']} +{amount} прямо на аккаунт {nick}")
                try:
                    await bot.send_message(p["user_id"], f"🎁 <b>Награда за отстоянную должность!</b>\n\n💎 <b>{fmt_num(amount)}</b> доната "
                                                         f"зачислено на аккаунт <b>{esc(nick)}</b>.")
                except Exception:
                    return True, f"Донат зачислен на аккаунт {nick}, но игроку не удалось отправить сообщение"
                return True, f"Донат зачислен прямо на аккаунт {nick}"
            note = f" (автовыдача не сработала: {why} → выдан бонус-код)"
        else:
            note = " (у игрока не указан ник → выдан бонус-код)"
    if not config.mysql_enabled():
        await db.reward_set(pid, "failed")
        return False, "MySQL не настроен (MYSQL_HOST / MYSQL_USER / MYSQL_NAME) — награда не выдана"
    code, why = None, ""
    try:
        code, why = await issue_promo(p["user_id"], config.STAFF_REWARD_DONATE, 0, "staff", pid)
    except Exception:
        log.exception("reward: ошибка записи в MySQL")
    if not code:
        await db.reward_set(pid, "failed")
        return False, f"Не удалось создать бонус-код ({why or 'ошибка MySQL'}) — награда не выдана, можно повторить кнопкой"
    await db.reward_set(pid, "paid", code)
    await db.log(0, "staff_reward", f"post=#{pid} user={p['user_id']} +{config.STAFF_REWARD_DONATE} code={code}")
    try:
        await bot.send_message(
            p["user_id"],
            f"🎁 <b>Награда за отстоянную должность!</b>\n\n💎 Донат: <b>{fmt_num(config.STAFF_REWARD_DONATE)}</b>\n\n"
            f"🎫 Твой бонус-код:\n<code>{esc(code)}</code>")
        await bot.send_message(
            p["user_id"], f"<code>{esc(code)}</code>",
            reply_markup=Kb(inline_keyboard=[[Btn(text="📋 Скопировать", callback_data=f"copy:{code}")]]))
    except Exception:
        return True, "Награда выдана, но игроку не удалось доставить код (бот заблокирован) — код в карточке" + note
    return True, "Награда выдана, код отправлен игроку" + note


# ═══════════════════════ МЕНЮ / СПИСКИ ═══════════════════════
@router.callback_query(F.data == "st:menu")
async def cb_menu(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return await cq.answer("⛔ Только владелец", show_alert=True)
    await state.clear()
    a, l = await db.post_count("admin"), await db.post_count("leader")
    h = await db.post_history_count()
    rows = [
        [Btn(text=f"🛡 Админы ({a})", callback_data="st:l:admin:0"), Btn(text=f"👑 Лидеры ({l})", callback_data="st:l:leader:0")],
        [Btn(text="➕ Назначить вручную", callback_data="st:add")],
        [Btn(text=f"📜 История ({h})", callback_data="st:h:0"), Btn(text="📈 Статистика", callback_data="st:stats")],
        [Btn(text="◀️ Назад", callback_data="admin:panel")],
    ]
    await safe_edit(cq.message,
                    "👥 <b>Состав</b>\n\nКто сейчас стоит на админке и лидерках. Нажми на список → на человека — "
                    "там можно снять его (ушёл / не отстоял / отстоял) или поменять уровень.", Kb(inline_keyboard=rows))
    await cq.answer()


def _nav(prefix: str, page: int, pages: int, back: str) -> list[list[Btn]]:
    nav = []
    if page > 0:
        nav.append(Btn(text="◀️", callback_data=f"{prefix}:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="admin:noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶️", callback_data=f"{prefix}:{page + 1}"))
    return [nav, [Btn(text="◀️ Назад", callback_data=back)]]


@router.callback_query(F.data.regexp(r"^st:l:(admin|leader):\d+$"))
async def cb_list(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    _, _, kind, page_s = cq.data.split(":")
    total = await db.post_count(kind)
    pages = max(1, -(-total // PAGE))
    page = min(max(int(page_s), 0), pages - 1)
    items = await db.post_list(kind, PAGE, page * PAGE)
    rows = [[Btn(text=f"{_label(p)} • {_name(p)[:22]}", callback_data=f"st:v:{p['id']}")] for p in items]
    rows += _nav(f"st:l:{kind}", page, pages, "st:menu")
    text = f"{KIND_ICON[kind]} <b>{KIND_NAME[kind]}</b>: {total}" + ("" if items else "\n\nПока никого. Люди появятся после принятых заявок или «Назначить вручную».")
    await safe_edit(cq.message, text, Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^st:h:\d+$"))
async def cb_history(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    total = await db.post_history_count()
    pages = max(1, -(-total // PAGE))
    page = min(max(int(cq.data.split(":")[2]), 0), pages - 1)
    items = await db.post_history(PAGE, page * PAGE)
    rows = []
    for p in items:
        mark = {"served": "✅", "left": "🚪", "failed": "❌"}.get(p["outcome"], "•")
        rows.append([Btn(text=f"{mark} {_label(p)[:22]} • {_name(p)[:20]}", callback_data=f"st:v:{p['id']}")])
    rows += _nav("st:h", page, pages, "st:menu")
    await safe_edit(cq.message, f"📜 <b>История</b>: {total}" + ("" if items else "\n\nПока пусто."), Kb(inline_keyboard=rows))
    await cq.answer()


# ═══════════════════════ КАРТОЧКА ═══════════════════════
def _card(p: dict) -> tuple[str, Kb]:
    who = mention(p["user_id"], p.get("full_name") or str(p["user_id"]))
    if p.get("username"):
        who += f" (@{esc(p['username'])})"
    lines = [
        f"{KIND_ICON[p['kind']]} <b>{esc(_label(p))}</b>",
        f"👤 {who} • <code>{p['user_id']}</code>",
        f"🎮 Ник: <b>{esc(p['game_nick']) if p.get('game_nick') else '— не указал'}</b>",
    ]
    if p.get("seq_id") is not None:
        lines.append(f"🆔 ID в боте: <b>{p['seq_id']}</b>")
    lines.append(f"📅 Назначен: {fmt_dt(p.get('started_at'))}")
    rows: list[list[Btn]] = []
    if p["status"] == "active":
        term = p.get("term_days") or 0
        if _is_owner_post(p):
            lines.append(f"⏱ Стоит: <b>{_days(p)}</b> дн.")
        else:
            left = max(0, term - _days(p))
            lines.append(f"⏱ Стоит: <b>{_days(p)}</b> дн. • срок отстоя: <b>{f'{term} дн. (осталось {left})' if term else 'без срока'}</b>")
            lines.append(f"⚠️ Выговоры: <b>{p.get('warn_n', 0)}/{config.WARN_LIMIT}</b>")
        if _is_owner_post(p):
            lines.append("\n👑 Это владелец бота — снять нельзя.")
        else:
            rows.append([Btn(text=f"✅ Отстоял (+{fmt_num(config.STAFF_REWARD_DONATE)} доната)", callback_data=f"st:o:served:{p['id']}")])
            rows.append([Btn(text="🚪 Ушёл по желанию", callback_data=f"st:o:left:{p['id']}"),
                         Btn(text="❌ Не отстоял", callback_data=f"st:o:failed:{p['id']}")])
            if p["kind"] == "admin":
                rows.append([Btn(text="⬆️ Повысить", callback_data=f"st:up:{p['id']}"),
                             Btn(text="⬇️ Понизить", callback_data=f"st:dn:{p['id']}")])
            rows.append([Btn(text="⚠️ Выговор", callback_data=f"st:w:{p['id']}"),
                         Btn(text=f"📋 Выговоры ({p.get('warn_n', 0)})", callback_data=f"st:wl:{p['id']}")])
            rows.append([Btn(text="⏱ Изменить срок", callback_data=f"st:term:{p['id']}")])
    else:
        lines.append(f"🏁 Итог: <b>{OUTCOME_TXT.get(p['outcome'], p['outcome'])}</b>")
        lines.append(f"📅 Снят: {fmt_dt(p.get('ended_at'))} • отстоял дней: {_days(p)}")
        if p["outcome"] == "served":
            rs = p.get("reward_status")
            if rs == "paid":
                lines.append(f"🎁 Награда: выдана — <code>{esc(p.get('reward_code'))}</code>")
            else:
                lines.append("🎁 Награда: <b>НЕ выдана</b>")
                rows.append([Btn(text="🔁 Выдать награду", callback_data=f"st:rw:{p['id']}")])
    rows.append([Btn(text="🗂 Полное досье", callback_data=f"ds:{p['user_id']}"),
                 Btn(text="✉️ Написать игроку", callback_data=f"dm:to:{p['user_id']}")])
    back = f"st:l:{p['kind']}:0" if p["status"] == "active" else "st:h:0"
    rows.append([Btn(text="◀️ Назад", callback_data=back)])
    return "\n".join(lines), Kb(inline_keyboard=rows)


async def _render_card(p: dict) -> tuple[str, Kb]:
    """Карточка + короткое досье под ней (прошлые заявки, выговоры, жалобы, оценка игроков) — всё видно сразу."""
    text, kb = _card(p)
    return text + "\n\n" + await dossier.compact(p["user_id"]), kb


@router.callback_query(F.data.regexp(r"^st:v:\d+$"))
async def cb_view(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    await state.clear()
    p = await db.post_get(int(cq.data.split(":")[2]))
    if not p:
        return await cq.answer("Запись не найдена", show_alert=True)
    text, kb = await _render_card(p)
    await safe_edit(cq.message, text, kb)
    await cq.answer()


# ═══════════════════════ СНЯТИЕ С ДОЛЖНОСТИ ═══════════════════════
ASK = {
    "served": "✅ <b>Отстоял?</b>\n\n{who} — {label}\n\nБудет снят с должности как «отстоявший», а в MySQL создастся бонус-код на "
              "<b>{reward} доната</b> — он сразу уйдёт игроку в бот.",
    "left": "🚪 <b>Ушёл по желанию?</b>\n\n{who} — {label}\n\nБудет снят с должности. Награды не будет.",
    "failed": "❌ <b>Не отстоял?</b>\n\n{who} — {label}\n\nБудет снят с должности. Награды не будет.",
}


@router.callback_query(F.data.regexp(r"^st:o:(served|left|failed):\d+$"))
async def cb_outcome_ask(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    _, _, outcome, pid_s = cq.data.split(":")
    p = await db.post_get(int(pid_s))
    if not p or p["status"] != "active":
        return await cq.answer("Уже снят или не найден", show_alert=True)
    if _is_owner_post(p):
        return await cq.answer("Владельца снять нельзя", show_alert=True)
    text = ASK[outcome].format(who=esc(_name(p)), label=esc(_label(p)), reward=fmt_num(config.STAFF_REWARD_DONATE))
    if outcome == "served" and not config.mysql_enabled():
        text += "\n\n⚠️ MySQL не настроен — награда не выдастся сразу, её можно будет выдать позже кнопкой."
    await safe_edit(cq.message, text, Kb(inline_keyboard=[[
        Btn(text="✅ Да", callback_data=f"st:oc:{outcome}:{p['id']}"), Btn(text="◀️ Нет", callback_data=f"st:v:{p['id']}")]]))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^st:oc:(served|left|failed):\d+$"))
async def cb_outcome_do(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    _, _, outcome, pid_s = cq.data.split(":")
    pid = int(pid_s)
    p = await db.post_get(pid)
    if not p or p["status"] != "active":
        return await cq.answer("Уже обработано", show_alert=True)
    if _is_owner_post(p):
        return await cq.answer("Владельца снять нельзя", show_alert=True)
    if not await db.post_finish(pid, outcome, cq.from_user.id):
        return await cq.answer("Уже обработано", show_alert=True)
    await db.log(cq.from_user.id, f"post_{outcome}", f"post=#{pid} user={p['user_id']} {_label(p)}")
    msgs = {
        "left": f"🚪 Ты снят с должности <b>{esc(_label(p))}</b> — по собственному желанию.",
        "failed": f"❌ Ты снят с должности <b>{esc(_label(p))}</b>: срок не отстоян.",
        "served": f"🎉 <b>Ты отстоял должность {esc(_label(p))}!</b> Спасибо за работу.",
    }
    notify_fail = ""
    try:
        await bot.send_message(p["user_id"], msgs[outcome])
    except Exception:
        notify_fail = "\n⚠️ Игроку не удалось отправить сообщение (он заблокировал бота)."
    reward_line = ""
    if outcome == "served":
        ok, msg = await give_reward(bot, pid)
        reward_line = f"\n🎁 {'✅' if ok else '⚠️'} {msg}"
    p = await db.post_get(pid)
    text, kb = await _render_card(p)
    await safe_edit(cq.message, f"✅ Готово: {OUTCOME_TXT[outcome]}{reward_line}{notify_fail}\n\n{text}", kb)
    await cq.answer("Готово")


@router.callback_query(F.data.regexp(r"^st:rw:\d+$"))
async def cb_reward_retry(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    pid = int(cq.data.split(":")[2])
    ok, msg = await give_reward(bot, pid)
    p = await db.post_get(pid)
    if p:
        text, kb = await _render_card(p)
        await safe_edit(cq.message, f"{'✅' if ok else '⚠️'} {msg}\n\n{text}", kb)
    await cq.answer("Готово" if ok else msg[:150], show_alert=not ok)


# ═══════════════════════ УРОВЕНЬ АДМИНА ═══════════════════════
@router.callback_query(F.data.regexp(r"^st:(up|dn):\d+$"))
async def cb_level(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    _, d, pid_s = cq.data.split(":")
    p = await db.post_get(int(pid_s))
    if not p or p["status"] != "active" or p["kind"] != "admin":
        return await cq.answer("Недоступно", show_alert=True)
    if _is_owner_post(p):
        return await cq.answer("Уровень владельца не меняется", show_alert=True)
    new = (p["level"] or 0) + (1 if d == "up" else -1)
    if new < 1 or new >= config.OWNER_ADMIN_LEVEL:
        return await cq.answer("Дальше менять некуда (доступно 1–5 уровни)", show_alert=True)
    await db.post_set_level(p["id"], new, config.ADMIN_LEVELS[new])
    await db.log(cq.from_user.id, "post_level", f"post=#{p['id']} user={p['user_id']} {p['level']}→{new}")
    try:
        await bot.send_message(p["user_id"], f"{'⬆️ Повышение' if d == 'up' else '⬇️ Понижение'}! Твоя должность: <b>{esc(post_label('admin', config.ADMIN_LEVELS[new], new))}</b>")
    except Exception:
        pass
    p = await db.post_get(p["id"])
    text, kb = await _render_card(p)
    await safe_edit(cq.message, text, kb)
    await cq.answer("Изменено")


# ═══════════════════════ НАЗНАЧИТЬ ВРУЧНУЮ ═══════════════════════
@router.callback_query(F.data == "st:add")
async def cb_add(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    await state.clear()
    rows = [[Btn(text="🛡 Админа", callback_data="st:ak:admin"), Btn(text="👑 Лидера", callback_data="st:ak:leader")],
            [Btn(text="◀️ Назад", callback_data="st:menu")]]
    await safe_edit(cq.message, "➕ <b>Назначить вручную</b>\n\nКого ставим? Это для тех, кто уже на сервере и не подавал заявку.", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^st:ak:(admin|leader)$"))
async def cb_add_kind(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    kind = cq.data.split(":")[2]
    if kind == "admin":
        rows = [[Btn(text=f"{lvl}. {name}", callback_data=f"st:al:{lvl}")] for lvl, name in config.ADMIN_LEVELS.items() if lvl < config.OWNER_ADMIN_LEVEL]
    else:
        rows, row = [], []
        for l in await db.leader_list():
            row.append(Btn(text=l["title"][:28], callback_data=f"st:af:{l['id']}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    rows.append([Btn(text="◀️ Назад", callback_data="st:add")])
    await safe_edit(cq.message, "Выбери уровень:" if kind == "admin" else "Выбери лидерку:", Kb(inline_keyboard=rows))
    await cq.answer()


async def _ask_user(cq: CallbackQuery, state: FSMContext, kind: str, title: str, level: int):
    await state.set_state(StaffFSM.add_user)
    await state.update_data(kind=kind, title=title, level=level)
    await safe_edit(cq.message,
                    f"➕ <b>{esc(post_label(kind, title, level))}</b>\n\nПришли <b>@username</b>, <b>Telegram ID</b>, <b>#ID в боте</b> или "
                    f"<b>игровой ник</b> человека.\n<i>Он должен хотя бы раз запустить бота.</i>",
                    Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="st:menu")]]))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^st:al:\d+$"))
async def cb_add_level(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    lvl = int(cq.data.split(":")[2])
    if lvl not in config.ADMIN_LEVELS or lvl >= config.OWNER_ADMIN_LEVEL:
        return await cq.answer("Нет такого уровня", show_alert=True)
    await _ask_user(cq, state, "admin", config.ADMIN_LEVELS[lvl], lvl)


@router.callback_query(F.data.regexp(r"^st:af:\d+$"))
async def cb_add_leader(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    l = await db.leader_get(int(cq.data.split(":")[2]))
    if not l:
        return await cq.answer("Лидерки нет в списке", show_alert=True)
    await _ask_user(cq, state, "leader", l["title"], 0)


@router.message(StaffFSM.add_user, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_add_user(message: Message, state: FSMContext, bot: Bot):
    if not _owner(message.from_user.id):
        return
    u = await db.find_user((message.text or "").strip())
    if not u:
        return await message.answer("❌ Не нашёл такого человека. Он должен хотя бы раз запустить бота. Пришли @username / ID / #ID / ник ещё раз.")
    data = await state.get_data()
    await state.clear()
    if u["user_id"] == config.OWNER_ID and data["kind"] == "admin":
        return await message.answer("👑 Тебе уже выдан 6 уровень — менять не нужно.")
    pos = await db.pos_find(data["kind"], data["title"])
    term = pos["term_days"] if pos else config.DEFAULT_TERM_DAYS
    pid = await db.post_grant(u["user_id"], data["kind"], data["title"], data["level"], term_days=term)
    label = post_label(data["kind"], data["title"], data["level"])
    await db.log(message.from_user.id, "post_grant", f"user={u['user_id']} {data['kind']} {label} (вручную)")
    note = ""
    try:
        await bot.send_message(u["user_id"], f"{KIND_ICON[data['kind']]} Тебе выдана должность: <b>{esc(label)}</b>")
    except Exception:
        note = "\n⚠️ Игроку не удалось отправить сообщение."
    p = await db.post_get(pid)
    text, kb = await _render_card(p)
    await message.answer(f"✅ Назначен.{note}\n\n{text}", reply_markup=kb)


# ═══════════════════════ ВЫГОВОРЫ ═══════════════════════
async def issue_warn(bot: Bot, p: dict, reason: str, by: int) -> str:
    """Выдаёт выговор на должности p, уведомляет игрока. Возвращает строку-итог для владельца."""
    await db.warn_add(p["user_id"], p["id"], reason, by)
    n = await db.warn_count(p["id"])
    await db.log(by, "warn_add", f"{_name(p)} • {_label(p)} • {n}/{config.WARN_LIMIT} • {reason or 'без причины'}")
    try:
        await bot.send_message(p["user_id"], f"⚠️ <b>Тебе выдан выговор</b> ({n}/{config.WARN_LIMIT}) на должности <b>{esc(_label(p))}</b>.\n"
                                             f"💬 Причина: {esc(reason) or '—'}")
    except Exception:
        pass
    res = f"⚠️ Выговор выдан: <b>{n}/{config.WARN_LIMIT}</b>"
    if n >= config.WARN_LIMIT:
        res += f"\n🚨 <b>Лимит выговоров достигнут — пора снимать.</b>"
    return res


@router.callback_query(F.data.regexp(r"^st:w:\d+$"))
async def cb_warn(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    p = await db.post_get(int(cq.data.split(":")[2]))
    if not p or p["status"] != "active" or _is_owner_post(p):
        return await cq.answer("Недоступно", show_alert=True)
    await state.set_state(StaffFSM.warn_reason)
    await state.update_data(pid=p["id"])
    await safe_edit(cq.message, f"⚠️ <b>Выговор</b>: {esc(_name(p))} — {esc(_label(p))}\n\nНапиши <b>причину</b> (её увидит игрок) или нажми кнопку.",
                    Kb(inline_keyboard=[[Btn(text="➡️ Без причины", callback_data="st:wnr")],
                                        [Btn(text="◀️ Отмена", callback_data=f"st:v:{p['id']}")]]))
    await cq.answer()


async def _do_warn(bot: Bot, by: int, state: FSMContext, reason: str):
    data = await state.get_data()
    await state.clear()
    p = await db.post_get(data.get("pid", 0))
    if not p or p["status"] != "active":
        return None, "Должность уже недоступна"
    res = await issue_warn(bot, p, reason, by)
    p = await db.post_get(p["id"])
    text, kb = await _render_card(p)
    return (f"{res}\n\n{text}", kb), None


@router.callback_query(F.data == "st:wnr", StateFilter(StaffFSM.warn_reason))
async def cb_warn_noreason(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not _owner(cq.from_user.id):
        return
    out, err = await _do_warn(bot, cq.from_user.id, state, "")
    if err:
        return await cq.answer(err, show_alert=True)
    await safe_edit(cq.message, out[0], out[1])
    await cq.answer("Выдан")


@router.message(StaffFSM.warn_reason, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_warn(message: Message, state: FSMContext, bot: Bot):
    if not _owner(message.from_user.id):
        return
    out, err = await _do_warn(bot, message.from_user.id, state, (message.text or "").strip()[:300])
    if err:
        return await message.answer(err)
    await message.answer(out[0], reply_markup=out[1])


async def _warn_list_view(pid: int):
    p = await db.post_get(pid)
    if not p:
        return None, None
    ws = await db.warn_list(pid)
    lines = [f"📋 <b>Выговоры</b>: {esc(_name(p))} — {esc(_label(p))}\n"]
    rows = []
    for i, w in enumerate(ws, 1):
        lines.append(f"{i}. {fmt_dt(w['created_at'])} — {esc(w['reason']) or 'без причины'}")
        rows.append([Btn(text=f"↩️ Снять №{i}", callback_data=f"st:wr:{w['id']}")])
    if not ws:
        lines.append("Выговоров нет.")
    rows.append([Btn(text="◀️ К карточке", callback_data=f"st:v:{pid}")])
    return "\n".join(lines), Kb(inline_keyboard=rows)


@router.callback_query(F.data.regexp(r"^st:wl:\d+$"))
async def cb_warn_list(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    text, kb = await _warn_list_view(int(cq.data.split(":")[2]))
    if not text:
        return await cq.answer("Не найдено", show_alert=True)
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.regexp(r"^st:wr:\d+$"))
async def cb_warn_remove(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    w = await db.warn_get(int(cq.data.split(":")[2]))
    if not w or not await db.warn_remove(w["id"]):
        return await cq.answer("Уже снят", show_alert=True)
    await db.log(cq.from_user.id, "warn_remove", f"post=#{w['post_id']} user={w['user_id']} «{w['reason'] or 'без причины'}»")
    text, kb = await _warn_list_view(w["post_id"])
    await safe_edit(cq.message, text, kb)
    await cq.answer("Выговор снят")


# ═══════════════════════ СРОК ОТСТОЯ ═══════════════════════
@router.callback_query(F.data.regexp(r"^st:term:\d+$"))
async def cb_term(cq: CallbackQuery, state: FSMContext):
    if not _owner(cq.from_user.id):
        return
    p = await db.post_get(int(cq.data.split(":")[2]))
    if not p or p["status"] != "active" or _is_owner_post(p):
        return await cq.answer("Недоступно", show_alert=True)
    await state.set_state(StaffFSM.term)
    await state.update_data(pid=p["id"])
    await safe_edit(cq.message, f"⏱ <b>Срок отстоя</b>: {esc(_name(p))} — {esc(_label(p))}\n\nСейчас: "
                    f"<b>{p.get('term_days') or 0}</b> дн. Пришли новое число дней (<code>0</code> — без срока). "
                    f"Срок считается с даты назначения; когда он выйдет, тебе придёт уведомление.",
                    Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data=f"st:v:{p['id']}")]]))
    await cq.answer()


@router.message(StaffFSM.term, PRIVATE, lambda m: not (m.text or "").startswith("/"))
async def msg_term(message: Message, state: FSMContext):
    if not _owner(message.from_user.id):
        return
    t = (message.text or "").strip()
    if not t.isdigit() or int(t) > 3650:
        return await message.answer("✍️ Пришли число дней от 0 до 3650.")
    data = await state.get_data()
    await state.clear()
    p = await db.post_get(data.get("pid", 0))
    if not p or p["status"] != "active":
        return await message.answer("Должность уже недоступна")
    await db.post_set_term(p["id"], int(t))
    await db.log(message.from_user.id, "post_term", f"{_name(p)} • {_label(p)} • {t} дн.")
    p = await db.post_get(p["id"])
    text, kb = await _render_card(p)
    await message.answer(f"✅ Срок: <b>{t}</b> дн.\n\n{text}", reply_markup=kb)


# ═══════════════════════ СТАТИСТИКА ═══════════════════════
async def _rating_block() -> str:
    """⭐ Рейтинг админов по оценкам игроков: топ-3 за месяц + лучший за месяц."""
    rows = await db.rating_board(month_start_ts(), 5)
    lines = [f"⭐ <b>Рейтинг админов</b> — {month_title()}"]
    for i, r in enumerate(rows[:3]):
        name = r.get("game_nick") or r.get("full_name") or (f"@{r['username']}" if r.get("username") else str(r["uid"]))
        lines.append(f"{['🥇', '🥈', '🥉'][i]} {esc(name)} — {stars_txt(r['avg'])} ({r['n']})")
    if not rows:
        lines.append("оценок за месяц пока нет")
    win = next((r for r in rows if r["n"] >= config.RATING_MIN_VOTES), None)
    if win:
        lines.append(f"🏆 Лучший за месяц: <b>{esc(win.get('game_nick') or win.get('full_name') or win['uid'])}</b>")
    lines.append("Полный рейтинг — Админ-панель → ⭐ Рейтинг админов")
    return "\n".join(lines)


@router.callback_query(F.data == "st:stats")
async def cb_stats(cq: CallbackQuery):
    if not _owner(cq.from_user.id):
        return
    now = int(time.time())
    all_a, m30 = await db.stats_apps(0), await db.stats_apps(now - 30 * 86400)

    def line(d: dict) -> str:
        tot = sum(d.values())
        ok, no, pe = d.get("accepted", 0), d.get("rejected", 0), d.get("pending", 0)
        pct = f" • принято {round(ok * 100 / (ok + no))}%" if ok + no else ""
        return f"подано <b>{tot}</b> • ✅ {ok} • ❌ {no} • ⏳ {pe}{pct}"

    revs = await db.stats_reviewers(5)
    rev_lines = "\n".join(
        f"• {esc(r.get('game_nick') or r.get('full_name') or r['uid'])} — {r['n']} (принял {r['ok']})" for r in revs) or "• пока нет решений"
    out = await db.stats_outcomes()
    served, left, failed = out.get("served", {}), out.get("left", {}), out.get("failed", {})
    cmp = await db.complaint_counts()
    text = (
        "📈 <b>Статистика</b>\n\n"
        f"📝 <b>Заявки</b>\nВсего: {line(all_a)}\nЗа 30 дней: {line(m30)}\n\n"
        f"👮 <b>Кто рассматривает заявки</b>\n{rev_lines}\n\n"
        f"🛡 Сейчас: админов <b>{await db.post_count('admin')}</b>, лидеров <b>{await db.post_count('leader')}</b>\n"
        f"🏁 <b>Итоги</b>: ✅ отстояли <b>{served.get('n', 0)}</b>"
        + (f" (в среднем {served['avg_days']} дн.)" if served.get("n") else "")
        + f" • 🚪 ушли <b>{left.get('n', 0)}</b> • ❌ не отстояли <b>{failed.get('n', 0)}</b>\n"
        f"⚠️ Активных выговоров: <b>{await db.stats_warns_active()}</b>\n"
        f"🚨 Жалобы: ждут <b>{cmp.get('pending', 0)}</b>, всего <b>{sum(cmp.values())}</b>\n"
        f"🔇 Мутов сейчас: <b>{await db.stats_mutes_active()}</b>\n\n"
        f"{await _rating_block()}"
    )
    await safe_edit(cq.message, text, Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="st:menu")]]))
    await cq.answer()


# ═══════════════════════ БЭКАП ВРУЧНУЮ ═══════════════════════
@router.callback_query(F.data == "bk:now")
async def cb_backup_now(cq: CallbackQuery, bot: Bot):
    if not _owner(cq.from_user.id):
        return await cq.answer("⛔ Только владелец", show_alert=True)
    await cq.answer("Делаю копию…")
    ok, msg = await do_backup(bot, manual=True)
    if not ok:
        await bot.send_message(cq.from_user.id, f"⚠️ Бэкап не удался: {esc(msg)}")
