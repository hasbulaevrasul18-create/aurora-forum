"""📚 Экзамен перед анкетой.

Кандидат выбирает должность → если экзамен ещё не сдан, вместо описания видит экран экзамена:
EXAM_QUESTIONS_COUNT случайных вопросов из банка (config.EXAM_QUESTIONS), варианты перемешиваются, ответы проверяются автоматически.
Набрал EXAM_PASS_SCORE и больше — экзамен засчитан на EXAM_VALID_DAYS дней и открывается анкета. Не набрал — повтор через EXAM_RETRY_COOLDOWN.
Кулдаун считается с НАЧАЛА попытки, поэтому «выйти и зайти заново» не помогает. Владельцу экзамен не нужен.
Правильные ответы кандидату не показываются (чтобы нельзя было выучить банк по результатам).
"""
import logging
import random
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb

import config
from db import db
from utils import esc, fmt_wait, safe_edit

log = logging.getLogger("aurora.exam")
router = Router()


class ExamFSM(StatesGroup):
    running = State()


# ───────── настройки с защитой от кривых значений в config ─────────
def _pool() -> list:
    return config.EXAM_QUESTIONS if config.EXAM_ENABLED else []


def _total() -> int:
    return max(1, min(config.EXAM_QUESTIONS_COUNT, len(_pool())))


def _need() -> int:
    return max(1, min(config.EXAM_PASS_SCORE, _total()))


async def exam_needed(uid: int, kind: str) -> bool:
    """True — чтобы подать анкету этого типа, человеку сначала нужно сдать экзамен."""
    if not _pool() or kind not in config.EXAM_KINDS or uid == config.OWNER_ID:
        return False
    since = int(time.time()) - config.EXAM_VALID_DAYS * 86400
    return await db.exam_passed_since(uid, since) is None


# ───────── экран перед экзаменом ─────────
async def exam_intro_view(uid: int, pos: dict):
    cd = await db.get_fcd(uid, "exam")
    last = await db.exam_last(uid)
    text = (f"📚 <b>Экзамен по правилам</b>\n\nПеред анкетой на «{esc(pos['title'])}» нужно сдать короткий экзамен.\n\n"
            f"• Вопросов: <b>{_total()}</b>, у каждого один правильный ответ\n"
            f"• Проходной балл: <b>{_need()}</b> из {_total()}\n"
            f"• Сдан — действует <b>{config.EXAM_VALID_DAYS}</b> дн.\n"
            f"• Провалил — повтор через <b>{fmt_wait(config.EXAM_RETRY_COOLDOWN)}</b> (отсчёт с начала попытки)\n\n"
            f"<i>Читай внимательно: вернуться к прошлому вопросу нельзя.</i>")
    if last and not last["passed"]:
        text += f"\n\nПрошлая попытка: <b>{last['score']}/{last['total']}</b> — не хватило."
    rows = []
    if cd > 0:
        text += f"\n\n⏳ Следующая попытка через <b>{fmt_wait(cd)}</b>."
    else:
        rows.append([Btn(text="📚 Начать экзамен", callback_data=f"ex:go:{pos['id']}")])
    rows.append([Btn(text="◀️ Назад", callback_data=f"app:k:{pos['kind']}")])
    return text, Kb(inline_keyboard=rows)


# ───────── вопросы ─────────
def _new_order(q: dict) -> list[int]:
    order = list(range(len(q["a"])))
    random.shuffle(order)
    return order


def _render(data: dict):
    idx, total = data["idx"], data["total"]
    q = _pool()[data["qids"][idx]]
    order = data["order"]
    opts = "\n".join(f"<b>{n + 1}.</b> {esc(q['a'][o])}" for n, o in enumerate(order))
    text = f"📚 <b>Экзамен</b> • вопрос {idx + 1}/{total}\n\n<b>{esc(q['q'])}</b>\n\n{opts}"
    rows = [[Btn(text=str(n + 1), callback_data=f"ex:a:{idx}:{n}") for n in range(len(order))],
            [Btn(text="❌ Прервать", callback_data="ex:quit")]]
    return text, Kb(inline_keyboard=rows)


@router.callback_query(F.data.regexp(r"^ex:go:\d+$"))
async def cb_start(cq: CallbackQuery, state: FSMContext):
    pos = await db.pos_get(int(cq.data.split(":")[2]))
    if not pos or not pos["is_open"]:
        return await cq.answer("Набор на эту должность закрыт", show_alert=True)
    uid = cq.from_user.id
    if not await exam_needed(uid, pos["kind"]):
        await safe_edit(cq.message, "✅ Экзамен у тебя уже сдан — можно подавать анкету.",
                        Kb(inline_keyboard=[[Btn(text="✍️ К анкете", callback_data=f"app:p:{pos['id']}")]]))
        return await cq.answer()
    cd = await db.get_fcd(uid, "exam")
    if cd > 0:
        return await cq.answer(f"⏳ Следующая попытка через {fmt_wait(cd)}", show_alert=True)
    if await state.get_state() == ExamFSM.running.state:   # уже идёт попытка (двойной клик / второе окно)
        return await cq.answer("Экзамен уже идёт", show_alert=True)

    qids = random.sample(range(len(_pool())), _total())
    data = {"pos_id": pos["id"], "kind": pos["kind"], "qids": qids, "idx": 0, "score": 0, "total": len(qids),
            "order": _new_order(_pool()[qids[0]])}
    await state.set_state(ExamFSM.running)          # сначала фиксируем состояние (защита от гонки двойного клика)
    await state.update_data(**data)
    await db.set_fcd(uid, "exam", config.EXAM_RETRY_COOLDOWN)
    attempt = await db.exam_start(uid, len(qids))
    await state.update_data(attempt=attempt)
    await db.log(uid, "exam_start", f"#{attempt} {pos['kind']} «{pos['title']}»")
    text, kb = _render(data)
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data.regexp(r"^ex:a:\d+:\d+$"), ExamFSM.running)
async def cb_answer(cq: CallbackQuery, state: FSMContext):
    _, _, idx_s, n_s = cq.data.split(":")
    data = await state.get_data()
    idx, n = int(idx_s), int(n_s)
    if idx != data.get("idx") or n >= len(data["order"]):
        return await cq.answer("Ответ на этот вопрос уже принят")
    # всё до update_data — без сетевых await, чтобы двойной клик не засчитался дважды
    q = _pool()[data["qids"][idx]]
    score = data["score"] + (1 if data["order"][n] == q["ok"] else 0)
    idx += 1
    if idx < data["total"]:
        data.update(idx=idx, score=score, order=_new_order(_pool()[data["qids"][idx]]))
        await state.update_data(idx=idx, score=score, order=data["order"])
        text, kb = _render(data)
        await safe_edit(cq.message, text, kb)
        return await cq.answer()
    await state.clear()
    await _finish(cq, data, score)


async def _finish(cq: CallbackQuery, data: dict, score: int):
    uid, total, need = cq.from_user.id, data["total"], _need()
    passed = score >= need
    await db.exam_finish(data["attempt"], score, passed)
    await db.log(uid, "exam_pass" if passed else "exam_fail", f"#{data['attempt']} {score}/{total}")
    if passed:
        text = (f"🎉 <b>Экзамен сдан!</b>\n\nРезультат: <b>{score}/{total}</b> (нужно {need}).\n"
                f"Он действует {config.EXAM_VALID_DAYS} дн. — теперь можно заполнить анкету.")
        kb = Kb(inline_keyboard=[[Btn(text="✍️ К анкете", callback_data=f"app:p:{data['pos_id']}")]])
    else:
        cd = await db.get_fcd(uid, "exam")
        text = (f"😔 <b>Экзамен не сдан.</b>\n\nРезультат: <b>{score}/{total}</b>, нужно минимум {need}.\n"
                f"Повторить правила и попробовать снова можно через <b>{fmt_wait(cd)}</b>.")
        kb = Kb(inline_keyboard=[[Btn(text="◀️ К должностям", callback_data=f"app:k:{data['kind']}")]])
    await safe_edit(cq.message, text, kb)
    await cq.answer()


@router.callback_query(F.data == "ex:quit", ExamFSM.running)
async def cb_quit(cq: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    await db.exam_finish(data["attempt"], data["score"], False, status="quit")
    cd = await db.get_fcd(cq.from_user.id, "exam")
    await safe_edit(cq.message, "❌ <b>Экзамен прерван</b> — попытка засчитана как несданная."
                    + (f"\nПовтор через {fmt_wait(cd)}." if cd > 0 else ""),
                    Kb(inline_keyboard=[[Btn(text="◀️ К должностям", callback_data=f"app:k:{data['kind']}")]]))
    await cq.answer()


@router.callback_query(F.data.regexp(r"^ex:(a:\d+:\d+|quit)$"))
async def cb_stale(cq: CallbackQuery):
    """Экзамен потерялся (перезапуск бота, /apply посреди попытки) — состояния нет."""
    await cq.answer("Экзамен устарел. Открой должность заново: /apply", show_alert=True)
