"""v19 · Модуль 1 — деньги вокруг рассылки (идеи 1–4).

1. `/priority` — чат покупает приоритет рассылки (его сообщение идёт первым).
2. `/ads`      — рекламные кампании: текст + ссылка, цена, рассылка, статистика.
3. `/pinbid`   — аукцион на закреп: чат ставит монеты за закреп своего сообщения.
4. `/topics`   — платная «тишина»: чат отключает рекламу, но новости получает.

Всё аддитивно: если модуль не подключён, рассылка работает как раньше.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import chatkit as ck
import config
from db import db
from utils import esc, fmt_dt

log = logging.getLogger("aurelian.money")
router = Router(name="money_v19")

PRIORITY_HOURS = (24, 72, 168)          # 1 день / 3 дня / неделя
PRIORITY_PRICE = {24: 5000, 72: 12000, 168: 25000}
ADS_OFF_DAYS = (7, 30)
ADS_OFF_PRICE = {7: 3000, 30: 9000}
PIN_STEPS = (1000, 5000, 15000, 50000)


def _fmt(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")


class AdsFSM(StatesGroup):
    text = State()
    url = State()
    price = State()


# ═════════════════════════ хелперы для рассылки ═════════════════════════
async def priority_map() -> dict[int, int]:
    """{chat_id: until_ts} — у кого оплачен приоритет."""
    rows = await ck.fetchall("SELECT chat_id, until_ts FROM chat_priority WHERE until_ts > ?", (ck.now(),))
    return {int(r["chat_id"]): int(r["until_ts"]) for r in rows}


async def sort_targets(targets: list[dict]) -> list[dict]:
    """Приоритетные чаты — вперёд (для broadcast_center)."""
    if not targets:
        return targets
    pmap = await priority_map()
    return sorted(targets, key=lambda t: (0 if int(t.get("chat_id") or 0) in pmap else 1,
                                          str(t.get("title") or "").lower()))


async def ads_blocked(chat_id: int) -> bool:
    row = await ck.fetchone("SELECT off_until FROM chat_ads_off WHERE chat_id=?", (chat_id,))
    return bool(row and int(row["off_until"] or 0) > ck.now())


async def coin_balance(user_id: int) -> int:
    row = await ck.fetchone("SELECT coins FROM profiles WHERE user_id=?", (user_id,))
    return int((row or {}).get("coins") or 0)


# ═════════════════════════ 1. приоритет рассылки ════════════════════════
@router.message(ck.cmd("priority"))
async def cmd_priority(message: Message):
    chat_id = message.chat.id
    is_adm = await ck.is_chat_admin(message.bot, chat_id, message.from_user.id)
    if not is_adm:
        return await message.answer("⛔ Приоритет покупает только админ чата.")
    row = await ck.fetchone("SELECT * FROM chat_priority WHERE chat_id=?", (chat_id,))
    until = int((row or {}).get("until_ts") or 0)
    status = f"✅ активен до {fmt_dt(until)}" if until > ck.now() else "❌ не куплен"
    rows = [[Btn(text=f"⚡ {h} ч — {_fmt(PRIORITY_PRICE[h])} монет", callback_data=f"mn19:pri:{chat_id}:{h}")]
            for h in PRIORITY_HOURS]
    rows.append([Btn(text="❓ Что это даёт", callback_data=f"mn19:prihelp:{chat_id}")])
    await message.answer(
        "⚡ <b>Приоритет рассылки</b>\n\n"
        f"Статус: {status}\n\n"
        "Чат с приоритетом получает рассылку <b>первым</b>, пока остальные ждут в очереди — "
        "а значит сообщение выше в ленте и его видно дольше.\n"
        "Оплата — монеты бота, списываются с того, кто нажал.",
        reply_markup=Kb(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("mn19:prihelp:"))
async def cb_prihelp(cq: CallbackQuery):
    await ck.safe_answer(
        cq,
        "Приоритетные чаты ставятся в начало очереди рассылки. Остальным сообщение "
        "уходит с обычной паузой, поэтому их лента заполняется позже.",
        True,
    )


@router.callback_query(F.data.startswith("mn19:pri:"))
async def cb_priority_buy(cq: CallbackQuery):
    _, _, chat_id, hours = cq.data.split(":")
    chat_id, hours = int(chat_id), int(hours)
    price = PRIORITY_PRICE.get(hours, 5000)
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    bal = await coin_balance(cq.from_user.id)
    if bal < price:
        return await ck.safe_answer(
            cq, f"💰 Нужно {_fmt(price)} монет, у тебя {_fmt(bal)}", True)
    if not await db.take_coins(cq.from_user.id, price):
        return await ck.safe_answer(cq, "💰 Не удалось списать монеты", True)
    row = await ck.fetchone("SELECT until_ts FROM chat_priority WHERE chat_id=?", (chat_id,))
    base = max(ck.now(), int((row or {}).get("until_ts") or 0))
    until = base + hours * 3600
    await ck.execute(
        "INSERT INTO chat_priority (chat_id, until_ts, bought_by, paid) VALUES (?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET until_ts=excluded.until_ts, "
        "bought_by=excluded.bought_by, paid=paid+excluded.paid",
        (chat_id, until, cq.from_user.id, price),
    )
    await ck.log_chat_event(chat_id, "priority_bought", cq.from_user.id, f"{hours} ч за {price}")
    await ck.safe_answer(cq, f"⚡ Приоритет оплачен до {fmt_dt(until)}", True)


# ═════════════════════════ 2. рекламные кампании ═════════════════════════
@router.message(ck.cmd("ads"))
async def cmd_ads(message: Message, state: FSMContext):
    if message.from_user.id != config.OWNER_ID:
        return await message.answer("⛔ Только владелец")
    await state.clear()
    rows = await ck.fetchall("SELECT * FROM ads_campaigns ORDER BY id DESC LIMIT 10")
    if not rows:
        await message.answer(
            "🤝 <b>Реклама</b>\n\nКампаний пока нет.\n"
            "Кампания — это текст + ссылка, который уходит во все чаты отдельным сообщением "
            "(с кнопкой-ссылкой и счётчиком переходов).",
            reply_markup=Kb(inline_keyboard=[[Btn(text="➕ Новая кампания", callback_data="mn19:ads:new")]]),
        )
        return
    lines = ["🤝 <b>Реклама</b>\n"]
    kb_rows = []
    for r in rows:
        state_icon = "🟢" if r["status"] == "on" else "🔴"
        lines.append(f"{state_icon} <b>#{r['id']}</b> {esc(ck.short(r['text'], 40))} — "
                     f"отправлено {r['sent']}, переходов {r['clicks']}")
        kb_rows.append([
            Btn(text=f"{state_icon} #{r['id']}", callback_data=f"mn19:ads:tg:{r['id']}"),
            Btn(text=f"📤 Разослать #{r['id']}", callback_data=f"mn19:ads:send:{r['id']}"),
        ])
    kb_rows.append([Btn(text="➕ Новая кампания", callback_data="mn19:ads:new")])
    await message.answer("\n".join(lines), reply_markup=Kb(inline_keyboard=kb_rows))


@router.callback_query(F.data == "mn19:ads:new")
async def cb_ads_new(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    await state.set_state(AdsFSM.text)
    await ck.safe_answer(cq)
    await cq.message.answer("1️⃣ Пришли текст рекламы (можно с HTML).")


@router.message(AdsFSM.text)
async def ads_text(message: Message, state: FSMContext):
    await state.update_data(text=message.html_text or message.text or "")
    await state.set_state(AdsFSM.url)
    await message.answer("2️⃣ Теперь ссылку (https://…). Если не нужна — пришли «-».")


@router.message(AdsFSM.url)
async def ads_url(message: Message, state: FSMContext):
    url = (message.text or "").strip()
    await state.update_data(url="" if url == "-" else url)
    await state.set_state(AdsFSM.price)
    await message.answer("3️⃣ Цена кампании в монетах (просто число, например 5000).")


@router.message(AdsFSM.price)
async def ads_price(message: Message, state: FSMContext):
    try:
        price = max(0, int((message.text or "0").strip()))
    except ValueError:
        return await message.answer("Нужно число. Попробуй ещё раз:")
    data = await state.get_data()
    await state.clear()
    cid = await ck.insert(
        "ads_campaigns", text=data.get("text", ""), url=data.get("url", ""), price=price,
        status="on", created_by=message.from_user.id, created_at=ck.now(),
    )
    await message.answer(f"✅ Кампания #{cid} создана. Разослать: /ads → 📤")


@router.callback_query(F.data.startswith("mn19:ads:tg:"))
async def cb_ads_toggle(cq: CallbackQuery):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    cid = int(cq.data.split(":")[3])
    row = await ck.fetchone("SELECT status FROM ads_campaigns WHERE id=?", (cid,))
    if not row:
        return await ck.safe_answer(cq, "Кампания не найдена", True)
    new = "off" if row["status"] == "on" else "on"
    await ck.execute("UPDATE ads_campaigns SET status=? WHERE id=?", (new, cid))
    await ck.safe_answer(cq, f"Кампания #{cid}: {new}", True)


@router.callback_query(F.data.startswith("mn19:ads:send:"))
async def cb_ads_send(cq: CallbackQuery, bot: Bot):
    if cq.from_user.id != config.OWNER_ID:
        return await ck.safe_answer(cq, "⛔ Только владелец", True)
    cid = int(cq.data.split(":")[3])
    row = await ck.fetchone("SELECT * FROM ads_campaigns WHERE id=?", (cid,))
    if not row:
        return await ck.safe_answer(cq, "Кампания не найдена", True)
    await ck.safe_answer(cq, "📤 Рассылаю рекламу…")
    sent = failed = skipped = 0
    targets = await ck.list_chats(kind="groups", only_alive=True, limit=500)
    targets += await ck.list_chats(kind="channels", only_alive=True, limit=200)
    for t in targets:
        chat_id = int(t["chat_id"])
        if await ads_blocked(chat_id):
            skipped += 1
            continue
        kb = None
        if row.get("url"):
            token = f"ad{cid}x{chat_id}"
            await ck.execute(
                "INSERT OR IGNORE INTO click_stats (token, label, url, created_at) VALUES (?,?,?,?)",
                (token, f"ads#{cid}", row["url"], ck.now()),
            )
            kb = Kb(inline_keyboard=[[Btn(text="🔗 Подробнее", url=row["url"])]])
        try:
            await bot.send_message(chat_id, f"🤝 <b>Реклама</b>\n\n{row['text']}",
                                   reply_markup=kb, disable_web_page_preview=True)
            sent += 1
        except Exception:  # noqa: BLE001 - чат мог уйти/заблокировать
            failed += 1
        await asyncio.sleep(0.25)
    await ck.execute("UPDATE ads_campaigns SET sent = sent + ? WHERE id=?", (sent, cid))
    await cq.message.answer(f"📤 Реклама #{cid}: доставлено {sent}, ошибок {failed}, "
                            f"пропущено (оплатили тишину) {skipped}")


# ═════════════════════════ 3. аукцион на закреп ═════════════════════════
@router.message(ck.cmd("pinbid"))
async def cmd_pinbid(message: Message):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Ставку делает только админ чата.")
    top = await ck.fetchall(
        "SELECT * FROM pin_bids WHERE status='active' ORDER BY coins DESC LIMIT 5")
    lines = ["📌 <b>Аукцион на закреп</b>\n",
             "Кто поставит больше монет — того сообщение бот закрепит в канале/чате "
             "первым в следующей рассылке.\n"]
    if top:
        for i, r in enumerate(top, 1):
            lines.append(f"{i}. {_fmt(r['coins'])} монет — {esc(ck.short(r['text'], 30))}")
    else:
        lines.append("Ставок пока нет — будь первым.")
    mine = await ck.fetchone(
        "SELECT * FROM pin_bids WHERE chat_id=? AND status='active' ORDER BY coins DESC LIMIT 1",
        (chat_id,))
    rows = [[Btn(text=f"📌 Поставить {_fmt(s)}", callback_data=f"mn19:pin:{chat_id}:{s}")]
            for s in PIN_STEPS]
    if mine:
        lines.append(f"\nТвоя ставка: <b>{_fmt(mine['coins'])}</b> — «{esc(ck.short(mine['text'], 30))}»")
    await message.answer("\n".join(lines), reply_markup=Kb(inline_keyboard=rows))


@router.callback_query(F.data.startswith("mn19:pin:"))
async def cb_pin_bid(cq: CallbackQuery):
    _, _, chat_id, coins = cq.data.split(":")
    chat_id, coins = int(chat_id), int(coins)
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    bal = await coin_balance(cq.from_user.id)
    if bal < coins:
        return await ck.safe_answer(cq, f"💰 Нужно {_fmt(coins)}, у тебя {_fmt(bal)}", True)
    if not await db.take_coins(cq.from_user.id, coins):
        return await ck.safe_answer(cq, "💰 Не удалось списать монеты", True)
    text = "Закреп от чата"
    if cq.message and cq.message.reply_to_message:
        text = ck.short(cq.message.reply_to_message.text or "Закреп", 60)
    await ck.insert("pin_bids", chat_id=chat_id, user_id=cq.from_user.id, coins=coins,
                    text=text, status="active", created_at=ck.now())
    await ck.log_chat_event(chat_id, "pin_bid", cq.from_user.id, str(coins))
    await ck.safe_answer(cq, f"📌 Ставка {_fmt(coins)} принята", True)


# ═════════════════════════ 4. платная «тишина» ═══════════════════════════
@router.message(ck.cmd("topics"))
async def cmd_topics(message: Message):
    chat_id = message.chat.id
    if not await ck.is_chat_admin(message.bot, chat_id, message.from_user.id):
        return await message.answer("⛔ Настраивает только админ чата.")
    row = await ck.fetchone("SELECT off_until FROM chat_ads_off WHERE chat_id=?", (chat_id,))
    until = int((row or {}).get("off_until") or 0)
    status = f"🔕 реклама отключена до {fmt_dt(until)}" if until > ck.now() else "📣 реклама приходит"
    rows = [[Btn(text=f"💰 Без рекламы {d} дней — {_fmt(ADS_OFF_PRICE[d])}",
                 callback_data=f"mn19:top:{chat_id}:{d}")] for d in ADS_OFF_DAYS]
    await message.answer(
        "🎛 <b>Темы рассылки</b>\n\n"
        f"Сейчас: {status}\n\n"
        "Новости проекта приходят всегда. Рекламу можно отключить — за монеты.",
        reply_markup=Kb(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("mn19:top:"))
async def cb_topics_buy(cq: CallbackQuery):
    _, _, chat_id, days = cq.data.split(":")
    chat_id, days = int(chat_id), int(days)
    price = ADS_OFF_PRICE.get(days, 3000)
    if not await ck.is_chat_admin(cq.bot, chat_id, cq.from_user.id):
        return await ck.safe_answer(cq, "⛔ Только админ чата", True)
    if await coin_balance(cq.from_user.id) < price:
        return await ck.safe_answer(cq, f"💰 Нужно {_fmt(price)} монет", True)
    if not await db.take_coins(cq.from_user.id, price):
        return await ck.safe_answer(cq, "💰 Не удалось списать монеты", True)
    row = await ck.fetchone("SELECT off_until FROM chat_ads_off WHERE chat_id=?", (chat_id,))
    base = max(ck.now(), int((row or {}).get("off_until") or 0))
    until = base + days * 86400
    await ck.execute(
        "INSERT INTO chat_ads_off (chat_id, off_until, bought_by, paid) VALUES (?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET off_until=excluded.off_until, "
        "bought_by=excluded.bought_by, paid=paid+excluded.paid",
        (chat_id, until, cq.from_user.id, price),
    )
    await ck.log_chat_event(chat_id, "ads_off_bought", cq.from_user.id, f"{days} дн.")
    await ck.safe_answer(cq, f"🔕 Реклама отключена до {fmt_dt(until)}", True)


# ═════════════════════════ владельцу: сводка по деньгам ══════════════════
@router.message(ck.cmd("moneystats"))
async def cmd_moneystats(message: Message):
    if message.from_user.id != config.OWNER_ID:
        return
    pr = await ck.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(paid),0) AS s FROM chat_priority")
    ad = await ck.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(paid),0) AS s FROM chat_ads_off")
    pb = await ck.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(coins),0) AS s FROM pin_bids")
    cp = await ck.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(sent),0) AS s, "
                           "COALESCE(SUM(clicks),0) AS c FROM ads_campaigns")
    await message.answer(
        "💰 <b>Деньги рассылки</b>\n\n"
        f"⚡ Приоритет: покупок {pr['n']}, монет {_fmt(pr['s'])}\n"
        f"🔕 Отключили рекламу: {ad['n']} раз, монет {_fmt(ad['s'])}\n"
        f"📌 Ставок за закреп: {pb['n']}, монет {_fmt(pb['s'])}\n"
        f"🤝 Реклама: кампаний {cp['n']}, отправок {cp['s']}, переходов {cp['c']}",
        reply_markup=Kb(inline_keyboard=[[Btn(text="🤝 Кампании", callback_data="mn19:ads:list")]]),
    )


@router.callback_query(F.data == "mn19:ads:list")
async def cb_ads_list(cq: CallbackQuery, state: FSMContext):
    await cmd_ads(cq.message, state)


def dump_settings() -> str:
    """Для /status: как настроены цены."""
    return json.dumps({
        "priority": PRIORITY_PRICE, "ads_off": ADS_OFF_PRICE,
        "unsub_price": os.getenv("BROADCAST_UNSUB_PRICE", "5000"),
        "ts": int(time.time()),
    }, ensure_ascii=False)
