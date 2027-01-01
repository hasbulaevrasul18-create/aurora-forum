"""📦 Кейсы, ⭐ уровни, 🏺 коллекция и 🎫 билеты — интерфейс (команды и кнопки).

Команды:
  /cases              — список кейсов (кнопки)           /case 3 5 · /case gold 10 — открыть кейс №3 ×5, золотой ×10
  /case free          — бесплатный кейс (раз в 8 часов)   /case gold билет — открыть по билету
  /level (/xp)        — твой уровень (ответом на сообщение — чужой)        /toplevel — топ по уровню
  /collection         — коллекция предметов и наборов     /tickets — твои билеты на кейсы
Сама логика (шансы, выдача) — cases.py, таблицы выпадений — cases_data.py, XP и уровни — levels.py.
"""
import asyncio
import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, Message

import cases
import cases_data as cd
import config
import levels
from db import db
from handlers_games import edit, kb
from utils import esc, fmt_num, mention, safe_edit
from media import send_media

router = Router()
PAGE = 8
_TAG = re.compile(r"<[^>]+>")


def plain(text: str) -> str:
    return _TAG.sub("", text)


def _is_private(msg: Message) -> bool:
    return msg.chat.type == "private"


# ───────────────────────── поиск кейса по команде ─────────────────────────
def find_case(token: str) -> dict | None:
    t = (token or "").strip().lower()
    if not t:
        return None
    if t in cd.CASE_BY_KEY:
        return cd.CASE_BY_KEY[t]
    if t.isdigit() and 1 <= int(t) <= len(cd.CASES):
        return cd.CASES[int(t) - 1]
    for c in cd.CASES:
        if t in c["name"].lower():
            return c
    return None


# ───────────────────────── список кейсов ─────────────────────────
async def menu_text(uid: int) -> tuple[str, int]:
    prof = await db.get_profile(uid)
    lvl = (await levels.info(uid))["level"]
    disc = levels.discount_pct(lvl)
    tk = sum((await db.tickets_all(uid)).values())
    text = ("📦 <b>Кейсы</b>\n\n"
            "Открывай кейсы за монеты — внутри монеты, опыт, билеты, предметы для коллекции и (редко) рубли на баланс.\n"
            f"Всего кейсов: <b>{len(cd.CASES)}</b> • новые открываются с ростом уровня.\n\n"
            f"💰 Баланс: <b>{fmt_num(prof['coins'])}</b> 🪙 • ⭐ Уровень: <b>{lvl}</b> • 🏷 Скидка: <b>{disc}%</b>")
    if tk:
        text += f"\n🎫 Билетов на кейсы: <b>{tk}</b>"
    return text, lvl


async def menu_kb(uid: int, lvl: int, page: int):
    pages = (len(cd.CASES) + PAGE - 1) // PAGE
    page = max(0, min(page, pages - 1))
    rows, row = [], []
    for c in cd.CASES[page * PAGE:(page + 1) * PAGE]:
        okay, _ = cases.availability(c, lvl)
        if not okay:
            label = f"🔒 {c['icon']} {c['name'].replace(' кейс', '')} • {c['lvl']} ур."
        elif c["price"] <= 0:
            label = f"{c['icon']} {c['name'].replace(' кейс', '')} • FREE"
        else:
            label = f"{c['icon']} {c['name'].replace(' кейс', '')} • {fmt_num(cases.price_for(c, lvl))}🪙"
        row.append(Btn(text=label[:40], callback_data=f"cs:v:{c['key']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    nav = []
    if page > 0:
        nav.append(Btn(text="◀️", callback_data=f"cs:m:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="cs:noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶️", callback_data=f"cs:m:{page + 1}"))
    rows.append(nav)
    rows.append([Btn(text="🏺 Коллекция", callback_data="cs:col"), Btn(text="⭐ Уровень", callback_data="cs:lvl"),
                 Btn(text="🎫 Билеты", callback_data="cs:tk")])
    rows.append([Btn(text="◀️ Назад", callback_data="menu:extra")])
    return kb(rows)


@router.message(Command("cases", "кейсы", "кейс"))
async def cmd_cases(m: Message):
    text, lvl = await menu_text(m.from_user.id)
    await send_media(m, "cases", text, await menu_kb(m.from_user.id, lvl, 0))


@router.callback_query(F.data.startswith("cs:m:"))
async def cb_menu(cq: CallbackQuery):
    text, lvl = await menu_text(cq.from_user.id)
    await safe_edit(cq.message, text, await menu_kb(cq.from_user.id, lvl, int(cq.data.split(":")[2])))
    await cq.answer()


@router.callback_query(F.data == "cs:noop")
async def cb_noop(cq: CallbackQuery):
    await cq.answer()


# ───────────────────────── страница кейса ─────────────────────────
async def case_text(uid: int, case: dict) -> tuple[str, int, int, int]:
    """(текст, уровень, цена со скидкой, билетов)."""
    prof = await db.get_profile(uid)
    lvl = (await levels.info(uid))["level"]
    tk = (await db.tickets_all(uid)).get(case["key"], 0)
    stat = (await db.case_stats_all(uid)).get(case["key"])
    price = cases.price_for(case, lvl)
    out = [f"{case['icon']} <b>{case['name']}</b>", f"<i>{case['desc']}</i>", ""]
    okay, why = cases.availability(case, lvl)
    if case["price"] <= 0:
        left = await db.get_fcd(uid, "case_free")
        out.append("💰 Цена: <b>бесплатно</b> — раз в " + f"{config.CASE_FREE_COOLDOWN // 3600} ч")
        if okay and left > 0:
            out.append(f"⏳ Следующий — через <b>{left // 3600} ч {left % 3600 // 60} мин</b>")
    else:
        d = levels.discount_pct(lvl)
        out.append(f"💰 Цена: <b>{fmt_num(price)}</b> 🪙" + (f" <s>{fmt_num(case['price'])}</s> (−{d}%)" if d and price != case["price"] else "")
                   + f" • у тебя {fmt_num(prof['coins'])} 🪙")
    out.append(f"⭐ Опыт за открытие: <b>+{case['xp']}</b> XP")
    if tk:
        out.append(f"🎫 Билетов на этот кейс: <b>{tk}</b>")
    if stat:
        out.append(f"📊 Ты открыл: {stat['opened']} • выбил {fmt_num(stat['earned'])} 🪙")
    if not okay:
        out += ["", why]
    out += ["", "<b>Что внутри:</b>"]
    for icon, name, p in cases.chances(case):
        out.append(f"{icon} {name} — {p:.2f}%".replace(".00%", "%") if p < 10 else f"{icon} {name} — {p:.1f}%")
    return "\n".join(out), lvl, price, tk


def case_kb(case: dict, lvl: int, price: int, tickets: int):
    okay, _ = cases.availability(case, lvl)
    rows = []
    if okay:
        if case["price"] <= 0:
            rows.append([Btn(text="🎁 Открыть бесплатно", callback_data=f"cs:o:{case['key']}:1")])
        else:
            rows.append([Btn(text=f"×{q} • {fmt_num(price * q)} 🪙", callback_data=f"cs:o:{case['key']}:{q}")
                         for q in (1, 5, config.CASE_MULTI_MAX)])
            if tickets:
                trow = [Btn(text=f"🎫 По билету ×1 ({tickets})", callback_data=f"cs:t:{case['key']}:1")]
                if tickets >= 5:
                    trow.append(Btn(text="🎫 ×5", callback_data=f"cs:t:{case['key']}:5"))
                rows.append(trow)
    rows.append([Btn(text="◀️ К кейсам", callback_data="cs:m:0")])
    return kb(rows)


@router.callback_query(F.data.startswith("cs:v:"))
async def cb_case(cq: CallbackQuery):
    case = cd.CASE_BY_KEY.get(cq.data.split(":")[2])
    if not case:
        return await cq.answer("Такого кейса нет", show_alert=True)
    text, lvl, price, tk = await case_text(cq.from_user.id, case)
    await safe_edit(cq.message, text, case_kb(case, lvl, price, tk))
    await cq.answer()


# ───────────────────────── открытие ─────────────────────────
def _parts(s: dict) -> list[str]:
    parts = []
    if s["coins"]:
        parts.append(f"+{fmt_num(s['coins'])} 🪙")
    if s["xp"]:
        parts.append(f"+{fmt_num(s['xp'])} XP")
    if s["rub"]:
        parts.append(f"💸 +{s['rub']} ₽ на баланс!")
    for k, n in s["tickets"].items():
        parts.append(f"🎫 {cd.CASE_BY_KEY[k]['name']} ×{n}")
    for k, first in s["items"]:
        it = cd.ITEMS[k]
        parts.append(f"{it['icon']} {it['name']} {cd.RARITY_ICON[it['rarity']]}" + (" 🆕" if first else ""))
    return parts


def result_text(res: dict) -> str:
    case, qty, total = res["case"], res["qty"], res["sum"]
    out = []
    if qty == 1:
        icon, label, s = res["rolls"][0]
        big = s["rub"] > 0 or (case["price"] and s["coins"] >= case["price"] * 5)
        out.append(f"{'🎊 ' if big else ''}{icon} <b>{label}</b>")
        out += [f"   {p}" for p in _parts({**s, "xp": max(0, s["xp"])})]
    else:
        out.append(f"📦 Открыто ×{qty}")
        for i, (icon, label, s) in enumerate(res["rolls"], 1):
            p = " • ".join(_parts({**s, "xp": s["xp"]})) or "—"
            out.append(f"{i}. {icon} {label} — {p}")
    for st in total["set_bonus"]:
        cs = cd.ITEM_SETS[st]
        out.append(f"\n🏆 <b>Коллекция «{cs['name']}» собрана!</b> +{fmt_num(cs['coins'])} 🪙 и +{cs['xp']} XP")
    out += total["notes"]
    out.append("")
    if qty > 1:
        out.append("<b>Итого:</b> " + (" • ".join(_parts({**total, "xp": 0})) or "—"))
    out.append(f"⭐ Опыт за открытие: <b>+{fmt_num(total['xp'])}</b> XP")
    if res["paid"]:
        net = total["coins"] - res["paid"]
        out.append(f"📊 Потрачено {fmt_num(res['paid'])} 🪙 → получено {fmt_num(total['coins'])} 🪙 "
                   f"(<b>{'+' if net >= 0 else '−'}{fmt_num(abs(net))}</b>)")
    elif res["ticket"]:
        out.append(f"🎫 Использовано билетов: ×{qty}")
    out.append(f"💰 Баланс: <b>{fmt_num(res['balance'])}</b> 🪙")
    if res["levelup"]:
        out += ["", levels.lvlup_text(res["levelup"])]
    return "\n".join(out)


async def again_kb(uid: int, res: dict):
    case, qty = res["case"], res["qty"]
    rows = []
    if case["price"] <= 0:
        pass
    elif res["ticket"]:
        left = (await db.tickets_all(uid)).get(case["key"], 0)
        if left:
            rows.append([Btn(text=f"🎫 Ещё по билету ({left})", callback_data=f"cs:t:{case['key']}:1")])
    else:
        lvl = (await levels.info(uid))["level"]
        rows.append([Btn(text=f"🔁 Ещё ×{qty} • {fmt_num(cases.price_for(case, lvl) * qty)} 🪙", callback_data=f"cs:o:{case['key']}:{qty}")])
    rows.append([Btn(text="📦 К кейсам", callback_data="cs:m:0"), Btn(text="📖 Кейс", callback_data=f"cs:v:{case['key']}")])
    return kb(rows)


async def do_open(user, key: str, qty: int, ticket: bool, send, msg: Message | None = None) -> str | None:
    """Открывает кейс с анимацией. Возвращает текст ошибки (если не вышло) или None."""
    res = await cases.open_cases(user.id, key, qty, ticket)
    if not res["ok"]:
        return res["error"]
    case = res["case"]
    head = f"{case['icon']} <b>{case['name']}</b> • {mention(user.id, user.full_name)}"
    frame = f"{head}\n\n📦 Кейс дрожит…"
    if msg is None:
        msg = await send(frame)
    else:
        await edit(msg, frame)
    await asyncio.sleep(0.9)
    await edit(msg, f"{head}\n\n✨ Крутим барабан…")
    await asyncio.sleep(0.9)
    final = f"{head}\n\n{result_text(res)}"
    markup = await again_kb(user.id, res)
    if not await edit(msg, final, markup, final=True):
        await send(final, reply_markup=markup)
    return None


@router.callback_query(F.data.regexp(r"^cs:[ot]:"))
async def cb_open(cq: CallbackQuery):
    _, mode, key, qty = cq.data.split(":")
    if not cq.message:
        return await cq.answer()
    await cq.answer()
    private = _is_private(cq.message)
    err = await do_open(cq.from_user, key, int(qty), mode == "t", cq.message.answer, cq.message if private else None)
    if err:
        await cq.message.answer(f"{mention(cq.from_user.id, cq.from_user.full_name)}\n{err}")


@router.message(Command("case", "открыть"))
async def cmd_case(m: Message, command: CommandObject):
    args = (command.args or "").split()
    if not args:
        return await cmd_cases(m)
    case = find_case(args[0])
    if not case:
        return await m.reply("❌ Такого кейса нет. Список — /cases. Пример: <code>/case 3 5</code> или <code>/case gold 10</code>")
    rest = [a.lower() for a in args[1:]]
    ticket = any(a in ("билет", "билеты", "ticket", "t") for a in rest)
    qty = next((int(a.lstrip("x×х")) for a in rest if a.lstrip("x×х").isdigit()), None)
    if qty is None and not ticket and case["price"] > 0:
        text, lvl, price, tk = await case_text(m.from_user.id, case)
        return await m.reply(text, reply_markup=case_kb(case, lvl, price, tk))
    err = await do_open(m.from_user, case["key"], qty or 1, ticket, m.reply)
    if err:
        await m.reply(err)


# ───────────────────────── уровень ─────────────────────────
def _lvl_kb():
    return kb([[Btn(text="🏆 Топ по уровню", callback_data="cs:top"), Btn(text="📦 Кейсы", callback_data="cs:m:0")]])


@router.message(Command("level", "lvl", "xp", "уровень", "опыт"))
async def cmd_level(m: Message):
    tu = (m.reply_to_message.from_user if m.reply_to_message and m.reply_to_message.from_user
          and not m.reply_to_message.from_user.is_bot else m.from_user)
    await db.get_or_create_user(tu.id, tu.username, tu.full_name)
    await m.reply(await levels.card(tu.id, tu.full_name), reply_markup=_lvl_kb())


@router.message(Command("toplevel", "toplvl", "уровни", "топуровней"))
async def cmd_toplevel(m: Message):
    await m.reply(await levels.top_text())


@router.callback_query(F.data == "cs:lvl")
async def cb_lvl(cq: CallbackQuery):
    await safe_edit(cq.message, await levels.card(cq.from_user.id, cq.from_user.full_name),
                    kb([[Btn(text="🏆 Топ по уровню", callback_data="cs:top")], [Btn(text="◀️ К кейсам", callback_data="cs:m:0")]]))
    await cq.answer()


@router.callback_query(F.data == "cs:top")
async def cb_top(cq: CallbackQuery):
    await safe_edit(cq.message, await levels.top_text(), kb([[Btn(text="◀️ Мой уровень", callback_data="cs:lvl")]]))
    await cq.answer()


# ───────────────────────── коллекция ─────────────────────────
async def collection_text(uid: int) -> str:
    have = await db.items_all(uid)
    total_items = len(cd.ITEMS)
    found = sum(1 for k in cd.ITEMS if have.get(k, 0) > 0)
    out = [f"🏺 <b>Коллекция</b> — найдено <b>{found}/{total_items}</b>",
           "<i>Предметы выпадают из тематических кейсов. Собрал набор целиком — получи награду!</i>", ""]
    for sk, cs in cd.ITEM_SETS.items():
        got = sum(1 for k in cs["items"] if have.get(k, 0) > 0)
        done = got == len(cs["items"])
        out.append(f"{cs['icon']} <b>{cs['name']}</b> {got}/{len(cs['items'])}" + (" ✅" if done else
                   f" • награда: {fmt_num(cs['coins'])} 🪙 + {cs['xp']} XP"))
        cells = []
        for k in cs["items"]:
            it, q = cd.ITEMS[k], have.get(k, 0)
            cells.append(f"{it['icon']}{cd.RARITY_ICON[it['rarity']]}" + (f"×{q}" if q > 1 else "") if q else "❔")
        out.append("   " + "  ".join(cells))
    return "\n".join(out)


@router.message(Command("collection", "коллекция", "items", "предметы"))
async def cmd_collection(m: Message):
    await m.reply(await collection_text(m.from_user.id), reply_markup=kb([[Btn(text="📦 Кейсы", callback_data="cs:m:0")]]))


@router.callback_query(F.data == "cs:col")
async def cb_col(cq: CallbackQuery):
    await safe_edit(cq.message, await collection_text(cq.from_user.id), kb([[Btn(text="◀️ К кейсам", callback_data="cs:m:0")]]))
    await cq.answer()


# ───────────────────────── билеты ─────────────────────────
async def tickets_view(uid: int):
    tk = await db.tickets_all(uid)
    if not tk:
        return ("🎫 <b>Билеты на кейсы</b>\n\nУ тебя пока нет билетов. Они выпадают из бесплатного кейса, "
                "«Бронзового», «Серебряного» и особенно из «Кейса билетов»."), kb([[Btn(text="◀️ К кейсам", callback_data="cs:m:0")]])
    out, rows = ["🎫 <b>Билеты на кейсы</b>", "<i>Билет = бесплатное открытие этого кейса.</i>", ""], []
    for k, q in tk.items():
        c = cd.CASE_BY_KEY.get(k)
        if not c:
            continue
        out.append(f"{c['icon']} {c['name']} — <b>×{q}</b>")
        rows.append([Btn(text=f"{c['icon']} {c['name']} ×{q}", callback_data=f"cs:v:{k}")])
    rows.append([Btn(text="◀️ К кейсам", callback_data="cs:m:0")])
    return "\n".join(out), kb(rows[:9])


@router.message(Command("tickets", "билеты"))
async def cmd_tickets(m: Message):
    text, markup = await tickets_view(m.from_user.id)
    await m.reply(text, reply_markup=markup)


@router.callback_query(F.data == "cs:tk")
async def cb_tk(cq: CallbackQuery):
    text, markup = await tickets_view(cq.from_user.id)
    await safe_edit(cq.message, text, markup)
    await cq.answer()
