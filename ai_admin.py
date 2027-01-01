"""v25 «Центр управления ИИ» — всё про ИИ на inline-кнопках, без команд.

Открывается у владельца: /aiadmin (или кнопкой «⚙️ Центр управления ИИ» в панели /ai).

Что здесь можно сделать пальцем:
    * выключить ИИ целиком (бот остаётся на своём движке) или включить обратно;
    * задать дневной лимит по умолчанию и разослать его всем чатам;
    * выбрать доброту по умолчанию и раздать её всем чатам;
    * настроить цену и размер платного пакета запросов;
    * разрешить/запретить админам чатов самим менять доброту, лимит и включать ИИ;
    * зайти в любой чат и покрутить там всё отдельно: ИИ вкл/выкл, режим ответов,
      доброта, лимит, сброс сегодняшнего расхода, подарить запросы;
    * посмотреть расход за сутки.

Все значения хранятся в базе (ai_config), поэтому применяются сразу и переживают редеплой.
"""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
from aiogram.types import Message

import ai_config
import ai_limits as lim
import chatkit as ck
import config
from ai_chat import MODES, MODES_CYCLE, _save_setting, chat_settings
from grisha_style import MOODS, MOOD_ORDER

log = logging.getLogger("aurelian.ai_admin")

router = Router(name="ai_admin")

LIMIT_CHOICES = [50, 100, 150, 300, 500, 0]
PACK_SIZES = [50, 100, 200, 500, 1000]
PACK_PRICES = [49, 99, 149, 199, 299]


class AICfg(StatesGroup):
    value = State()


def _owner(user_id: int) -> bool:
    return user_id == config.OWNER_ID


async def _guard(cq: CallbackQuery) -> bool:
    if not _owner(cq.from_user.id):
        await ck.safe_answer(cq, "⛔ Только владелец бота", True)
        return False
    return True


# ══════════════════════════════ главный экран ══════════════════════════════
def _onoff(value: bool) -> str:
    return "вкл ✅" if value else "выкл ⛔"


async def main_text() -> str:
    cfg = await ai_config.all_values()
    global_st = await lim.status(None)
    chats = await ck.fetchall("SELECT COUNT(*) AS n FROM ai_settings") or [{}]
    with_ai = await ck.fetchone(
        "SELECT COUNT(*) AS n FROM ai_settings WHERE COALESCE(ai_on,1)=1") or {}
    used_today = (await ck.fetchone(
        "SELECT COUNT(*) AS n FROM ai_usage WHERE created_at > ?", (ck.now() - 86400,)) or {})
    daily = int(cfg.get("default_daily") or 0)
    return (
        "⚙️ <b>Центр управления ИИ</b>\n\n"
        f"🔌 ИИ вообще: <b>{_onoff(cfg.get('ai_enabled') == '1')}</b>\n"
        f"🎫 Лимит по умолчанию: <b>{'без лимита' if daily == 0 else str(daily) + ' в день'}</b>\n"
        f"😇 Доброта по умолчанию: <b>{MOODS.get(cfg.get('default_mood'), cfg.get('default_mood'))}</b>\n"
        f"💳 Пакет: <b>{cfg.get('pack_size')} запросов за {cfg.get('pack_price')} ₽</b>\n\n"
        f"👥 Чатов в базе: <b>{int(chats[0].get('n') or 0)}</b>, с включённым ИИ: "
        f"<b>{int(with_ai.get('n') or 0)}</b>\n"
        f"📈 Запросов к ИИ за сутки: <b>{int(used_today.get('n') or 0)}</b> · "
        f"докуплено всего: <b>{global_st['extra']}</b>\n\n"
        "🔓 <b>Что можно админам чатов:</b>\n"
        f"• менять доброту: <b>{_onoff(cfg.get('chats_can_mood') == '1')}</b>\n"
        f"• менять лимит и покупать: <b>{_onoff(cfg.get('chats_can_limit') == '1')}</b>\n"
        f"• включать/выключать ИИ у себя: <b>{_onoff(cfg.get('chats_can_toggle') == '1')}</b>\n"
        f"• выбирать режим по умолчанию: <b>{_onoff(cfg.get('chats_can_mode') == '1')}</b>"
    )


async def main_kb() -> Kb:
    cfg = await ai_config.all_values()
    rows = [
        [Btn(text=f"🔌 ИИ глобально: {_onoff(cfg['ai_enabled'] == '1')}",
             callback_data="aia:t:ai_enabled")],
        [Btn(text=f"🎫 Лимит по умолчанию: {cfg['default_daily'] or '∞'}",
             callback_data="aia:lim")],
        [Btn(text=f"😇 Доброта по умолчанию: {MOODS.get(cfg['default_mood'], '?')}",
             callback_data="aia:t:default_mood")],
        [Btn(text=f"💳 Пакет: {cfg['pack_size']} / {cfg['pack_price']} ₽",
             callback_data="aia:pack")],
        [Btn(text=f"🔓 Чаты сами: доброта {_onoff(cfg['chats_can_mood'] == '1')}",
             callback_data="aia:t:chats_can_mood")],
        [Btn(text=f"🔓 Чаты сами: лимит {_onoff(cfg['chats_can_limit'] == '1')}",
             callback_data="aia:t:chats_can_limit")],
        [Btn(text=f"🔓 Чаты сами: вкл/выкл ИИ {_onoff(cfg['chats_can_toggle'] == '1')}",
             callback_data="aia:t:chats_can_toggle")],
        [Btn(text=f"🔓 Чаты сами: режим ответов {_onoff(cfg['chats_can_mode'] == '1')}",
             callback_data="aia:t:chats_can_mode")],
        [Btn(text="👥 Чаты: управлять", callback_data="aia:ch:0")],
        [Btn(text="🔄 Обновить", callback_data="aia:main")],
    ]
    return Kb(inline_keyboard=rows)


async def _pack_screen(cq: CallbackQuery) -> None:
    cfg = await ai_config.all_values()
    rows = [
        [Btn(text=f"📦 Размер: {cfg['pack_size']} запросов", callback_data="aia:packsize")],
        [Btn(text=f"💰 Цена: {cfg['pack_price']} ₽", callback_data="aia:packprice")],
        [Btn(text="✏️ Задать вручную", callback_data="aia:set:pack")],
        [Btn(text="◀️ Назад", callback_data="aia:main")],
    ]
    await ck.safe_edit(
        cq.message,
        "💳 <b>Платный пакет ИИ-запросов</b>\n\n"
        f"Сейчас: <b>{cfg['pack_size']} запросов за {cfg['pack_price']} ₽</b>\n\n"
        "Покупается с баланса-кошелька кнопкой «Докупить» в /ai или командой /aibuy.\n"
        "Докупленные запросы не сгорают при смене дня.",
        Kb(inline_keyboard=rows))


async def _show_main(cq: CallbackQuery) -> None:
    await ck.safe_edit(cq.message, await main_text(), await main_kb())


# ══════════════════════════════ команда ════════════════════════════════════
@router.message(ck.cmd("aiadmin"))
async def cmd_aiadmin(message: Message, state: FSMContext):
    if not _owner(message.from_user.id):
        return
    await state.clear()
    await message.answer(await main_text(), reply_markup=await main_kb())


@router.message(ck.cmd("aic"))
async def cmd_aic(message: Message, state: FSMContext):
    await cmd_aiadmin(message, state)


# ══════════════════════════════ переключатели ══════════════════════════════
@router.callback_query(F.data.startswith("aia:"))
async def cb_aiadmin(cq: CallbackQuery, state: FSMContext, bot: Bot):
    if not await _guard(cq):
        return
    parts = cq.data.split(":")
    what = parts[1]

    if what == "main":
        await _show_main(cq)
        return await ck.safe_answer(cq, "Обновлено")

    if what == "t":  # переключатели ai_enabled / chats_can_* / default_mood
        key = parts[2]
        if key == "default_mood":
            cur = (await ai_config.get("default_mood") or "hard").lower()
            nxt = MOOD_ORDER[(MOOD_ORDER.index(cur) + 1) % len(MOOD_ORDER)] if cur in MOOD_ORDER else "hard"
            await ai_config.set("default_mood", nxt)
            await _show_main(cq)
            return await ck.safe_answer(cq, f"Доброта по умолчанию: {MOODS[nxt]}", True)
        cur = await ai_config.flag(key)
        await ai_config.set(key, "0" if cur else "1")
        await _show_main(cq)
        names = {"ai_enabled": "ИИ", "chats_can_mood": "Права на доброту",
                 "chats_can_limit": "Права на лимит", "chats_can_toggle": "Права на вкл/выкл ИИ",
                 "chats_can_mode": "Права на режим ответов"}
        return await ck.safe_answer(cq, f"{names.get(key, key)}: {'выкл' if cur else 'вкл'}", True)

    if what == "lim":  # лимит по умолчанию
        cur = await ai_config.get("default_daily")
        rows = [[Btn(text=("• " if str(v) == str(cur) else "") + (f"{v} в день" if v else "♾ без лимита"),
                     callback_data=f"aia:limv:{v}") for v in LIMIT_CHOICES[:3]],
                [Btn(text=("• " if str(v) == str(cur) else "") + (f"{v} в день" if v else "♾ без лимита"),
                     callback_data=f"aia:limv:{v}") for v in LIMIT_CHOICES[3:]],
                [Btn(text="✏️ Ввести своё число", callback_data="aia:set:default_daily")],
                [Btn(text="🌐 Применить ко всем чатам", callback_data="aia:all:limit")],
                [Btn(text="◀️ Назад", callback_data="aia:main")]]
        await ck.safe_edit(
            cq.message,
            "🎫 <b>Дневной лимит ИИ по умолчанию</b>\n\n"
            "Сколько запросов к ИИ может потратить один чат за сутки.\n"
            f"Сейчас: <b>{cur}</b> (0 = без лимита)\n\n"
            "Чаты, у которых лимит задан отдельно, это значение не трогает.",
            Kb(inline_keyboard=rows))
        return await ck.safe_answer(cq)

    if what == "limv":
        value = int(parts[2])
        await ai_config.set("default_daily", str(value))
        await _show_main(cq)
        return await ck.safe_answer(
            cq, "Лимит по умолчанию: " + (f"{value} в день" if value else "без лимита"), True)

    if what == "pack":
        return await _pack_screen(cq)

    if what == "packsize":
        cur = await ai_config.get_int("pack_size", 100)
        nxt = PACK_SIZES[(PACK_SIZES.index(cur) + 1) % len(PACK_SIZES)] if cur in PACK_SIZES else 100
        await ai_config.set("pack_size", str(nxt))
        await ck.safe_answer(cq, f"В пакете: {nxt} запросов", True)
        return await _pack_screen(cq)

    if what == "packprice":
        cur = await ai_config.get_int("pack_price", 99)
        nxt = PACK_PRICES[(PACK_PRICES.index(cur) + 1) % len(PACK_PRICES)] if cur in PACK_PRICES else 99
        await ai_config.set("pack_price", str(nxt))
        await ck.safe_answer(cq, f"Цена пакета: {nxt} ₽", True)
        return await _pack_screen(cq)

    if what == "set":  # ввод числа вручную
        field = parts[2]
        await state.set_state(AICfg.value)
        await state.update_data(field=field)
        prompts = {
            "default_daily": "Пришли число: дневной лимит на чат (0 = без лимита).",
            "pack": "Пришли два числа через пробел: сколько запросов и цена в ₽.\nНапример: <code>150 79</code>",
        }
        return await cq.message.answer(prompts.get(field, "Пришли число."))

    if what == "all":  # применить настройку ко всем чатам
        field = parts[2]
        if field == "limit":
            daily = await ai_config.get_int("default_daily", 150)
            rows = await ck.fetchall("SELECT chat_id FROM ai_settings")
            for r in rows:
                await lim.set_daily(daily, int(r["chat_id"]))
            await _show_main(cq)
            return await ck.safe_answer(cq, f"Лимит {daily} применён к {len(rows)} чатам", True)
        if field == "mood":
            mood = await ai_config.get("default_mood")
            rows = await ck.fetchall("SELECT chat_id FROM ai_settings")
            for r in rows:
                await _save_setting(int(r["chat_id"]), mood=mood)
            await _show_main(cq)
            return await ck.safe_answer(cq, f"Доброта {MOODS.get(mood, mood)} у {len(rows)} чатов", True)
        if field == "ai_off":
            rows = await ck.fetchall("SELECT chat_id FROM ai_settings")
            for r in rows:
                await _save_setting(int(r["chat_id"]), ai_on=0)
            await _show_main(cq)
            return await ck.safe_answer(cq, f"ИИ выключен в {len(rows)} чатах", True)
        if field == "ai_on":
            rows = await ck.fetchall("SELECT chat_id FROM ai_settings")
            for r in rows:
                await _save_setting(int(r["chat_id"]), ai_on=1)
            await _show_main(cq)
            return await ck.safe_answer(cq, f"ИИ включён в {len(rows)} чатах", True)
        return await ck.safe_answer(cq, "Неизвестное действие", True)

    if what == "ch":  # список чатов
        page = int(parts[2]) if len(parts) > 2 else 0
        rows = await ck.fetchall(
            "SELECT k.chat_id, COALESCE(s.mode,'mention') AS mode, COALESCE(s.mood,'') AS mood, "
            "COALESCE(s.ai_on,1) AS ai_on, COALESCE(k.title,'') AS title "
            "FROM known_chats k LEFT JOIN ai_settings s ON s.chat_id = k.chat_id "
            "ORDER BY k.chat_id LIMIT 8 OFFSET ?", (page * 8,))
        total = (await ck.fetchone("SELECT COUNT(*) AS n FROM known_chats") or {}).get("n") or 0
        btns = []
        for r in rows:
            title = (r["title"] or f"чат {r['chat_id']}")[:28]
            mark = "🟢" if int(r["ai_on"] if r["ai_on"] is not None else 1) else "💤"
            mood_name = MOODS.get((r["mood"] or "hard").lower(), "💀")
            btns.append([Btn(text=f"{mark} {title} · {mood_name}",
                             callback_data=f"aia:card:{r['chat_id']}")])
        nav = []
        if page > 0:
            nav.append(Btn(text="◀️", callback_data=f"aia:ch:{page - 1}"))
        if (page + 1) * 8 < int(total):
            nav.append(Btn(text="▶️", callback_data=f"aia:ch:{page + 1}"))
        if nav:
            btns.append(nav)
        btns.append([Btn(text="🔌 Выключить ИИ везде", callback_data="aia:all:ai_off"),
                     Btn(text="🟢 Включить везде", callback_data="aia:all:ai_on")])
        btns.append([Btn(text="😇 Раздать доброту всем", callback_data="aia:all:mood")])
        btns.append([Btn(text="◀️ Назад", callback_data="aia:main")])
        await ck.safe_edit(
            cq.message,
            f"👥 <b>Чаты с ИИ</b> · всего {total}\n\n"
            "🟢 — ИИ включён, 💤 — работает только свой движок.\n"
            "Нажми на чат, чтобы настроить его отдельно.",
            Kb(inline_keyboard=btns))
        return await ck.safe_answer(cq)

    if what == "card":  # карточка чата
        return await _card(cq, int(parts[2]))

    if what == "cai":
        chat_id, value = int(parts[2]), int(parts[3])
        await _save_setting(chat_id, ai_on=1 if value else 0)
        await ck.safe_answer(cq, "ИИ включён" if value else "ИИ выключен (только свой движок)", True)
        return await _card(cq, chat_id)

    if what == "cmode":
        chat_id = int(parts[2])
        s = await chat_settings(chat_id)
        cur = (s.get("mode") or "mention").lower()
        nxt = MODES_CYCLE[(MODES_CYCLE.index(cur) + 1) % len(MODES_CYCLE)] if cur in MODES_CYCLE else "mention"
        await _save_setting(chat_id, mode=nxt)
        await ck.safe_answer(cq, f"Режим: {MODES.get(nxt, nxt)}", True)
        return await _card(cq, chat_id)

    if what == "cmood":
        chat_id, mood = int(parts[2]), parts[3]
        if mood not in MOODS:
            return await ck.safe_answer(cq, "Неизвестный режим", True)
        await _save_setting(chat_id, mood=mood)
        await ck.safe_answer(cq, f"Доброта: {MOODS[mood]}", True)
        return await _card(cq, chat_id)

    if what == "clim":
        chat_id = int(parts[2])
        st = await lim.status(chat_id)
        cur = st["daily"] if st["source"] == "chat" else -1
        try:
            idx = LIMIT_CHOICES.index(int(cur))
            nxt = LIMIT_CHOICES[(idx + 1) % len(LIMIT_CHOICES)]
        except ValueError:
            nxt = LIMIT_CHOICES[0]
        await lim.set_daily(nxt, chat_id)
        await ck.safe_answer(cq, f"Лимит: {nxt if nxt else 'без лимита'}", True)
        return await _card(cq, chat_id)

    if what == "cgift":
        chat_id, amount = int(parts[2]), int(parts[3])
        left = await lim.add_extra(chat_id, amount)
        await ck.safe_answer(cq, f"+{amount} запросов, запас {left}", True)
        return await _card(cq, chat_id)

    if what == "creset":
        chat_id = int(parts[2])
        await lim.reset_today(chat_id)
        await ck.safe_answer(cq, "Расход за сегодня сброшен", True)
        return await _card(cq, chat_id)

    return await ck.safe_answer(cq, "Кнопка устарела, открой /aiadmin", True)


async def _card(cq: CallbackQuery, chat_id: int) -> None:
    """Нарисовать карточку чата (и после любого изменения тоже)."""
    s = await chat_settings(chat_id)
    st = await lim.status(chat_id)
    try:
        title = (await ck.fetchone(
            "SELECT title FROM known_chats WHERE chat_id=?", (chat_id,)) or {}).get("title") or ""
    except Exception:  # noqa: BLE001
        title = ""
    mood = (s.get("mood") or "hard").lower()
    ai_on = bool(int(s.get("ai_on", 1) or 0))
    text = (
        f"⚙️ <b>Чат</b> <code>{chat_id}</code>\n{ck.short(title or '—', 40)}\n\n"
        f"🔌 ИИ: <b>{'включён' if ai_on else 'только локальный движок'}</b>\n"
        f"💬 Режим ответов: <b>{MODES.get((s.get('mode') or 'mention').lower(), '?')}</b>\n"
        f"😇 Доброта: <b>{MOODS.get(mood, mood)}</b>\n"
        f"🎫 Лимит: <b>{st['daily'] if st['daily'] else '∞'}</b> · осталось "
        f"<b>{st['left']}</b> · докуплено <b>{st['extra']}</b> · потрачено сегодня "
        f"<b>{st['used']}</b>"
    )
    rows = [
        [Btn(text=f"🔌 ИИ: {'вкл' if ai_on else 'только локальный'}",
             callback_data=f"aia:cai:{chat_id}:{0 if ai_on else 1}")],
        [Btn(text=f"💬 Режим: {MODES.get((s.get('mode') or 'mention').lower(), '?')}",
             callback_data=f"aia:cmode:{chat_id}")],
        [Btn(text=("• " if k == mood else "") + MOODS[k],
             callback_data=f"aia:cmood:{chat_id}:{k}") for k in MOOD_ORDER[:2]],
        [Btn(text=("• " if k == mood else "") + MOODS[k],
             callback_data=f"aia:cmood:{chat_id}:{k}") for k in MOOD_ORDER[2:]],
        [Btn(text=f"🎫 Лимит: {st['daily'] if st['daily'] else '∞'}", callback_data=f"aia:clim:{chat_id}")],
        [Btn(text="🎁 +100 запросов", callback_data=f"aia:cgift:{chat_id}:100"),
         Btn(text="🧹 Сбросить расход", callback_data=f"aia:creset:{chat_id}")],
        [Btn(text="◀️ К списку", callback_data="aia:ch:0")],
    ]
    await ck.safe_edit(cq.message, text, Kb(inline_keyboard=rows))


# ══════════════════════════════ ввод чисел вручную ═════════════════════════
@router.message(StateFilter(AICfg.value))
async def on_value(message: Message, state: FSMContext):
    if not _owner(message.from_user.id):
        return
    data = await state.get_data()
    field = data.get("field")
    raw = (message.text or "").replace(",", " ").split()
    try:
        nums = [int(x) for x in raw if x.lstrip("-").isdigit()]
    except ValueError:
        nums = []
    if not nums:
        return await message.answer("Нужны числа. Попробуй ещё раз или /aiadmin.")
    if field == "pack":
        if len(nums) >= 2:
            await ai_config.set("pack_size", str(max(1, nums[0])))
            await ai_config.set("pack_price", str(max(1, nums[1])))
            await state.clear()
            return await message.answer(
                f"✅ Пакет: <b>{max(1, nums[0])} запросов за {max(1, nums[1])} ₽</b>",
                reply_markup=await main_kb())
        return await message.answer("Нужно два числа: размер и цена. Например: <code>150 79</code>")
    value = max(0, nums[0])
    await ai_config.set(field or "default_daily", str(value))
    await state.clear()
    await message.answer(
        f"✅ Лимит по умолчанию: <b>{value if value else 'без лимита'}</b>",
        reply_markup=await main_kb())
