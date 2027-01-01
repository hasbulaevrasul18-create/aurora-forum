"""Раздел 6 (Уровни, 18 достижений по категориям, титулы, репутация, ежедневные /
еженедельные / сезонные квесты и 100-уровневый Season Pass Free + VIP с историей наград)
и Раздел 7 (Полноценная турнирная сетка Single-Elimination, матчи, авто-выплата призов,
турнирный ELO-рейтинг, история турниров и сезонные события).
"""
from __future__ import annotations

import json
import math
import random
import time
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
import levels
from aurelian_core import add_gems, entity_lock, get_gems, kv_get, kv_set, open_tx_conn, user_lock
from aurelian_vip_donate import extend_vip_atomic
from db import db
from utils import esc, fmt_dt, fmt_num, msk_now, safe_edit
from vip_system import is_vip

router = Router(name="aurelian_pass_tourney")

PASS_XP_PER_LEVEL = 250  # 100 уровней = 25 000 сезонного XP (настраивается из админки)


class BracketCreateFSM(StatesGroup):
    title_and_fee = State()


# ═════════════════════ РАЗДЕЛ 6: SEASON PASS 1..100, КВЕСТЫ, ДОСТИЖЕНИЯ, ТИТУЛЫ ═════════════════════

async def current_season_id() -> int:
    val = await kv_get("active_season_id", 1)
    return max(1, int(val or 1))


async def pass_xp_step() -> int:
    val = await kv_get("pass_xp_per_level", PASS_XP_PER_LEVEL)
    return max(50, int(val or PASS_XP_PER_LEVEL))


def default_pass_reward(level_num: int, branch: str) -> dict[str, Any]:
    """Генерирует сбалансированную награду для каждого из 100 уровней (1..100) веток Free и VIP."""
    lv = max(1, min(100, int(level_num)))
    is_v = branch == "vip"
    mult = 2 if is_v else 1

    rew = {"coins": (400 + lv * 120) * mult, "gems": 0, "tickets": 0, "vip_days": 0, "title": ""}
    if lv % 5 == 0:
        rew["gems"] = (5 + lv // 5 * 2) * mult
        rew["tickets"] = 1 * mult
    if lv % 25 == 0:
        rew["gems"] += 25 * mult
        rew["tickets"] += 2 * mult
        if is_v:
            rew["vip_days"] = 3 if lv < 100 else 7
    if lv == 50:
        rew["title"] = "⚔️ Гвардеец Сезона" if not is_v else "👑 Аристократ Aurelian"
    if lv == 100:
        rew["coins"] = 100_000 if not is_v else 250_000
        rew["gems"] = 100 if not is_v else 300
        rew["title"] = "🌟 Покоритель 100 Уровня" if not is_v else "🏛 Император Сезона Aurelian"
    return rew


async def get_pass_reward(level_num: int, branch: str) -> dict[str, Any]:
    base = default_pass_reward(level_num, branch)
    async with db.conn.execute(
        "SELECT * FROM season_pass_overrides WHERE level_num=? AND branch=?",
        (int(level_num), str(branch)),
    ) as cur:
        ov = await cur.fetchone()
    if ov:
        base["coins"] = int(ov["coins"])
        base["gems"] = int(ov["gems"])
        base["tickets"] = int(ov["tickets"])
        base["vip_days"] = int(ov["vip_days"])
        if ov["title_label"]:
            base["title"] = str(ov["title_label"])
    return base


def format_pass_reward(rew: dict[str, Any]) -> str:
    parts = []
    if rew.get("coins", 0) > 0:
        parts.append(f"{fmt_num(rew['coins'])}🪙")
    if rew.get("gems", 0) > 0:
        parts.append(f"{rew['gems']}💠")
    if rew.get("tickets", 0) > 0:
        parts.append(f"🎫×{rew['tickets']}")
    if rew.get("vip_days", 0) > 0:
        parts.append(f"VIP+{rew['vip_days']}д")
    if rew.get("title"):
        parts.append(f"«{rew['title']}»")
    return " + ".join(parts) or "Бонус"


async def get_season_pass_progress(user_id: int) -> tuple[int, int, int]:
    """Возвращает (season_id, pass_xp, current_pass_level 1..100).
    Также синхронизирует стартовый прогресс с общим XP профиля, чтобы активные игроки сразу видели уровни!
    """
    uid = int(user_id)
    sid = await current_season_id()
    step = await pass_xp_step()
    async with db.conn.execute("SELECT xp FROM season_pass_state WHERE user_id=? AND season_id=?", (uid, sid)) as cur:
        row = await cur.fetchone()
    if row is None:
        # Стартовая синхронизация с общим игровым опытом игрока
        prof = await db.get_profile(uid)
        seed_xp = int(prof.get("xp", 0) or 0) + step  # минимум 1-й уровень доступен сразу!
        await db.conn.execute(
            "INSERT OR IGNORE INTO season_pass_state(user_id, season_id, xp, updated_at) VALUES(?, ?, ?, ?)",
            (uid, sid, seed_xp, int(time.time())),
        )
        await db.conn.commit()
        pxp = seed_xp
    else:
        pxp = int(row["xp"] or 0)
    lvl = min(100, max(1, pxp // step))
    return sid, pxp, lvl


async def add_season_pass_xp(user_id: int, delta_xp: int) -> tuple[int, int]:
    uid = int(user_id)
    sid, cur_xp, _ = await get_season_pass_progress(uid)
    new_xp = max(0, cur_xp + int(delta_xp))
    await db.conn.execute(
        "UPDATE season_pass_state SET xp=?, updated_at=? WHERE user_id=? AND season_id=?",
        (new_xp, int(time.time()), uid, sid),
    )
    await db.conn.commit()
    step = await pass_xp_step()
    return new_xp, min(100, max(1, new_xp // step))


async def claim_season_pass_level(user_id: int, level_num: int, branch: str) -> tuple[bool, str]:
    """Атомарно выдаёт награду конкретного уровня (1..100) ветки free или vip строго 1 раз."""
    uid = int(user_id)
    lv = int(level_num)
    if lv < 1 or lv > 100 or branch not in ("free", "vip"):
        return False, "Некорректный уровень или ветка пропуска."

    sid, _, cur_lvl = await get_season_pass_progress(uid)
    if lv > cur_lvl:
        return False, f"Этот уровень ещё не открыт (ваш уровень пропуска: {cur_lvl}/100)!"
    if branch == "vip" and not await is_vip(uid):
        return False, "Для получения наград элитной ветки нужен активный статус Aurelian VIP!"

    rew = await get_pass_reward(lv, branch)
    summary = format_pass_reward(rew)

    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            ins = await conn.execute(
                "INSERT OR IGNORE INTO season_pass_claims_100(user_id, season_id, level_num, branch, reward_summary, claimed_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (uid, sid, lv, branch, summary, now),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return False, f"Награда уровня {lv} ({branch.upper()}) уже получена!"

            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            if rew["coins"] > 0:
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(rew["coins"]), uid))
            if rew["gems"] > 0:
                await add_gems(uid, int(rew["gems"]), conn=conn)
            if rew["tickets"] > 0:
                await conn.execute(
                    "INSERT INTO case_tickets(user_id, case_key, qty) VALUES(?, 'classic', ?) "
                    "ON CONFLICT(user_id, case_key) DO UPDATE SET qty=qty+excluded.qty",
                    (uid, int(rew["tickets"])),
                )
            if rew["vip_days"] > 0:
                await extend_vip_atomic(conn, uid, int(rew["vip_days"]))
            if rew["title"]:
                await conn.execute(
                    "INSERT OR IGNORE INTO player_titles(user_id, title_key, title_label, unlocked_at) VALUES(?, ?, ?, ?)",
                    (uid, f"sp_{sid}_{lv}_{branch}", str(rew["title"]), now),
                )
            await conn.commit()
            return True, f"🎁 Уровень {lv} ({branch.upper()}): {summary}"
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def claim_all_available_pass_rewards(user_id: int) -> tuple[int, list[str]]:
    uid = int(user_id)
    sid, _, cur_lvl = await get_season_pass_progress(uid)
    vip_on = await is_vip(uid)
    async with db.conn.execute(
        "SELECT level_num, branch FROM season_pass_claims_100 WHERE user_id=? AND season_id=?",
        (uid, sid),
    ) as cur:
        done = {(int(r["level_num"]), str(r["branch"])) for r in await cur.fetchall()}

    claimed_msgs: list[str] = []
    for lv in range(1, cur_lvl + 1):
        if (lv, "free") not in done:
            ok, m = await claim_season_pass_level(uid, lv, "free")
            if ok:
                claimed_msgs.append(m)
        if vip_on and (lv, "vip") not in done:
            ok, m = await claim_season_pass_level(uid, lv, "vip")
            if ok:
                claimed_msgs.append(m)
    return len(claimed_msgs), claimed_msgs


# ───────────────────── КВЕСТЫ (ЕЖЕДНЕВНЫЕ / ЕЖЕНЕДЕЛЬНЫЕ / СЕЗОННЫЕ) ─────────────────────

QUEST_CATALOG: dict[str, list[dict[str, Any]]] = {
    "daily": [
        {"key": "d_coins_5k", "title": "Накопить 5 000 🪙 на счету", "metric": "coins", "target": 5000, "coins": 1500, "pass_xp": 150},
        {"key": "d_cases_1", "title": "Открыть хотя бы 1 кейс", "metric": "cases_opened", "target": 1, "coins": 2000, "pass_xp": 200},
        {"key": "d_level_2", "title": "Достичь 2+ уровня игрока", "metric": "level", "target": 2, "coins": 1800, "pass_xp": 150},
    ],
    "weekly": [
        {"key": "w_biz_own", "title": "Владеть минимум 1 бизнесом", "metric": "biz_count", "target": 1, "coins": 8000, "pass_xp": 500},
        {"key": "w_cases_5", "title": "Открыть 5 кейсов", "metric": "cases_opened", "target": 5, "coins": 10000, "pass_xp": 600},
        {"key": "w_car_own", "title": "Иметь автомобиль в гараже", "metric": "car_count", "target": 1, "coins": 12000, "pass_xp": 650},
    ],
    "season": [
        {"key": "s_empire_3", "title": "Построить сеть из 3 бизнесов", "metric": "biz_count", "target": 3, "coins": 45000, "pass_xp": 2000},
        {"key": "s_house_own", "title": "Приобрести собственную резиденцию", "metric": "house_count", "target": 1, "coins": 30000, "pass_xp": 1500},
        {"key": "s_clan_join", "title": "Состоять в клане Aurelian", "metric": "in_clan", "target": 1, "coins": 25000, "pass_xp": 1500},
    ],
}

ACHIEVEMENTS_V2: tuple[dict[str, Any], ...] = (
    {"key": "ach_rich_50k", "cat": "💰 Капитал", "title": "Первые 50 000 🪙", "metric": "coins", "target": 50000, "coins": 5000, "gems": 10, "title_unlock": "💼 Инвестор"},
    {"key": "ach_rich_1m", "cat": "💰 Капитал", "title": "Миллионер Aurelian", "metric": "coins", "target": 1000000, "coins": 50000, "gems": 50, "title_unlock": "💎 Миллионер"},
    {"key": "ach_biz_1", "cat": "🏢 Империя", "title": "Предприниматель (1 бизнес)", "metric": "biz_count", "target": 1, "coins": 4000, "gems": 5, "title_unlock": ""},
    {"key": "ach_biz_3", "cat": "🏢 Империя", "title": "Холдинг (3 бизнеса)", "metric": "biz_count", "target": 3, "coins": 20000, "gems": 25, "title_unlock": "🏢 Магнат"},
    {"key": "ach_house_1", "cat": "🏡 Недвижимость", "title": "Домовладелец", "metric": "house_count", "target": 1, "coins": 7500, "gems": 10, "title_unlock": "🏡 Резидент"},
    {"key": "ach_car_2", "cat": "🚗 Автопарк", "title": "Коллекционер авто (2 машины)", "metric": "car_count", "target": 2, "coins": 12000, "gems": 15, "title_unlock": "🏎 Гонщик"},
    {"key": "ach_case_10", "cat": "📦 Кейсы", "title": "Охотник за удачей (10 кейсов)", "metric": "cases_opened", "target": 10, "coins": 8000, "gems": 15, "title_unlock": "🍀 Везунчик"},
    {"key": "ach_clan_1", "cat": "👑 Кланы", "title": "Братство Синдиката", "metric": "in_clan", "target": 1, "coins": 6000, "gems": 10, "title_unlock": "⚔️ Синдикат"},
    {"key": "ach_rep_5", "cat": "⭐️ Репутация", "title": "Уважаемый житель (5 репутации)", "metric": "rep", "target": 5, "coins": 10000, "gems": 20, "title_unlock": "🌟 Авторитет"},
    {"key": "ach_lvl_10", "cat": "📈 Прогресс", "title": "Ветеран штата (10 уровень)", "metric": "level", "target": 10, "coins": 15000, "gems": 30, "title_unlock": "🛡 Ветеран Aurelian"},
)


async def _collect_player_metrics(uid: int) -> dict[str, int]:
    prof = await db.get_profile(uid)
    lvl = int((await levels.info(uid))["level"])
    async with db.conn.execute("SELECT COUNT(*) FROM businesses WHERE user_id=?", (uid,)) as c:
        biz_cnt = int((await c.fetchone())[0])
    async with db.conn.execute("SELECT COUNT(*) FROM owned_houses WHERE user_id=?", (uid,)) as c:
        house_cnt = int((await c.fetchone())[0])
    async with db.conn.execute("SELECT COUNT(*) FROM owned_cars WHERE user_id=?", (uid,)) as c:
        car_cnt = int((await c.fetchone())[0])
    async with db.conn.execute("SELECT COALESCE(SUM(opened),0) FROM case_stats WHERE user_id=?", (uid,)) as c:
        cases_cnt = int((await c.fetchone())[0])
    async with db.conn.execute("SELECT COUNT(*) FROM clan_members WHERE user_id=?", (uid,)) as c:
        in_clan = 1 if int((await c.fetchone())[0]) > 0 else 0
    return {
        "coins": int(prof.get("coins", 0) or 0),
        "rep": int(prof.get("rep", 0) or 0),
        "level": lvl,
        "biz_count": biz_cnt,
        "house_count": house_cnt,
        "car_count": car_cnt,
        "cases_opened": cases_cnt,
        "in_clan": in_clan,
    }


def _quest_period_key(scope: str) -> str:
    now = msk_now()
    if scope == "daily":
        return f"daily:{now:%Y-%m-%d}"
    if scope == "weekly":
        iso = now.isocalendar()
        return f"weekly:{iso[0]}-W{iso[1]:02d}"
    return "season:S1"


async def claim_quest_reward(user_id: int, scope: str, quest_key: str) -> tuple[bool, str]:
    uid = int(user_id)
    qlist = QUEST_CATALOG.get(scope, [])
    q = next((x for x in qlist if x["key"] == quest_key), None)
    if not q:
        return False, "Задание не найдено."
    metrics = await _collect_player_metrics(uid)
    val = metrics.get(q["metric"], 0)
    if val < int(q["target"]):
        return False, f"Задание ещё не выполнено ({val}/{q['target']})!"

    pkey = _quest_period_key(scope)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            await conn.execute(
                "INSERT INTO aurelian_quests_progress(user_id, period_scope, quest_key, progress, claimed, updated_at) "
                "VALUES(?, ?, ?, ?, 0, ?) ON CONFLICT(user_id, period_scope, quest_key) DO UPDATE SET progress=excluded.progress",
                (uid, pkey, quest_key, val, now),
            )
            upd = await conn.execute(
                "UPDATE aurelian_quests_progress SET claimed=1, updated_at=? WHERE user_id=? AND period_scope=? AND quest_key=? AND claimed=0",
                (now, uid, pkey, quest_key),
            )
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Награда за это задание уже получена!"
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(q["coins"]), uid))
            await conn.commit()
        finally:
            await conn.close()

    await add_season_pass_xp(uid, int(q["pass_xp"]))
    return True, f"✅ Получено +{fmt_num(q['coins'])} 🪙 и +{q['pass_xp']} XP Сезонного пропуска!"


async def sync_and_claim_achievements(user_id: int) -> list[str]:
    uid = int(user_id)
    metrics = await _collect_player_metrics(uid)
    newly_unlocked: list[str] = []

    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            for ach in ACHIEVEMENTS_V2:
                if metrics.get(ach["metric"], 0) < int(ach["target"]):
                    continue
                idem = f"ach:{uid}:{ach['key']}"
                ins = await conn.execute(
                    "INSERT OR IGNORE INTO aurelian_idempotency(idem_key, user_id, category, payload_json, created_at) "
                    "VALUES(?, ?, 'achievement', '{}', ?)",
                    (idem, uid, now),
                )
                if int(ins.rowcount or 0) != 1:
                    continue
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(ach["coins"]), uid))
                if int(ach["gems"]) > 0:
                    await add_gems(uid, int(ach["gems"]), conn=conn)
                if ach.get("title_unlock"):
                    await conn.execute(
                        "INSERT OR IGNORE INTO player_titles(user_id, title_key, title_label, unlocked_at) VALUES(?, ?, ?, ?)",
                        (uid, ach["key"], str(ach["title_unlock"]), now),
                    )
                newly_unlocked.append(f"{ach['title']} (+{fmt_num(ach['coins'])}🪙, +{ach['gems']}💠)")
            await conn.commit()
        finally:
            await conn.close()
    return newly_unlocked


# ───────────────────── TELEGRAM UI РАЗДЕЛА 6 (sp2:*) ─────────────────────

async def _render_pass_page(uid: int, page: int = 1) -> tuple[str, Kb]:
    page = max(1, min(10, int(page)))
    sid, pxp, cur_lvl = await get_season_pass_progress(uid)
    step = await pass_xp_step()
    vip_on = await is_vip(uid)

    async with db.conn.execute(
        "SELECT level_num, branch FROM season_pass_claims_100 WHERE user_id=? AND season_id=?",
        (uid, sid),
    ) as cur:
        claimed = {(int(r["level_num"]), str(r["branch"])) for r in await cur.fetchall()}

    start_lv = (page - 1) * 10 + 1
    end_lv = page * 10

    lines = [
        f"🌟 <b>Season Pass Aurelian #{sid} (Уровни {start_lv}–{end_lv} из 100)</b>",
        f"📈 Ваш уровень пропуска: <b>{cur_lvl} / 100</b> ({fmt_num(pxp)} XP, шаг {step} XP)",
        f"👑 Элитная ветка VIP: <b>{'АКТИВНА ✅' if vip_on else 'заблокирована 🔒 (/vip)'}</b>\n",
    ]
    rows: list[list[Btn]] = []

    for lv in range(start_lv, end_lv + 1):
        f_rew = await get_pass_reward(lv, "free")
        v_rew = await get_pass_reward(lv, "vip")
        f_done = (lv, "free") in claimed
        v_done = (lv, "vip") in claimed
        mark = "🟢" if lv <= cur_lvl else "⚪️"
        lines.append(
            f"{mark} <b>Ур.{lv}</b> | Free [{'✅' if f_done else '🎁'}]: {format_pass_reward(f_rew)} | "
            f"VIP [{'✅' if v_done else ('👑' if vip_on else '🔒')}]: {format_pass_reward(v_rew)}"
        )
        btn_pair = []
        if lv <= cur_lvl and not f_done:
            btn_pair.append(Btn(text=f"🎁 Ур.{lv} Free", callback_data=f"sp2:cl:{lv}:free:{page}"))
        if lv <= cur_lvl and vip_on and not v_done:
            btn_pair.append(Btn(text=f"👑 Ур.{lv} VIP", callback_data=f"sp2:cl:{lv}:vip:{page}"))
        if btn_pair:
            rows.append(btn_pair)

    nav_jumps = [
        Btn(text=("•" if page == p else "") + f"{(p-1)*10+1}-{p*10}", callback_data=f"sp2:page:{p}")
        for p in (1, 3, 5, 8, 10)
    ]
    rows.append([
        Btn(text="⬅️ Пред. 10", callback_data=f"sp2:page:{max(1, page - 1)}"),
        Btn(text=f"Стр. {page}/10", callback_data=f"sp2:page:{page}"),
        Btn(text="След. 10 ➡️", callback_data=f"sp2:page:{min(10, page + 1)}"),
    ])
    rows.append(nav_jumps)
    rows.append([
        Btn(text="⚡ Забрать все доступные", callback_data=f"sp2:claim_all:{page}"),
        Btn(text="📜 История наград", callback_data="sp2:hist"),
    ])
    rows.append([
        Btn(text="📋 Квесты (День/Нед/Сезон)", callback_data="sp2:quests:daily"),
        Btn(text="🏅 Достижения и Титулы", callback_data="sp2:ach"),
    ])
    rows.append([Btn(text="◀️ В главное меню", callback_data="menu:back")])
    return "\n".join(lines), Kb(inline_keyboard=rows[:13])


@router.message(Command("pass", "pass100", "quests", "titles"))
async def cmd_pass100(message: Message):
    txt, kb = await _render_pass_page(message.from_user.id, page=1)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("sp2:page:"))
async def cb_sp2_page(cq: CallbackQuery):
    page = int(cq.data.rsplit(":", 1)[1])
    txt, kb = await _render_pass_page(cq.from_user.id, page=page)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("sp2:cl:"))
async def cb_sp2_claim_one(cq: CallbackQuery):
    _, _, lv_s, branch, page_s = cq.data.split(":", 4)
    ok, msg = await claim_season_pass_level(cq.from_user.id, int(lv_s), branch)
    txt, kb = await _render_pass_page(cq.from_user.id, page=int(page_s))
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("sp2:claim_all:"))
async def cb_sp2_claim_all(cq: CallbackQuery):
    page = int(cq.data.rsplit(":", 1)[1])
    cnt, _ = await claim_all_available_pass_rewards(cq.from_user.id)
    txt, kb = await _render_pass_page(cq.from_user.id, page=page)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(f"🎁 Собрано наград: {cnt}!" if cnt > 0 else "Все открытые награды уже получены!", show_alert=True)


@router.callback_query(F.data == "sp2:hist")
async def cb_sp2_history(cq: CallbackQuery):
    uid = cq.from_user.id
    async with db.conn.execute(
        "SELECT * FROM season_pass_claims_100 WHERE user_id=? ORDER BY claimed_at DESC, level_num DESC LIMIT 18",
        (uid,),
    ) as cur:
        rows = await cur.fetchall()
    lines = ["📜 <b>История полученных сезонных наград</b>\n"]
    if not rows:
        lines.append("Вы ещё не забирали награды Season Pass.")
    for r in rows:
        lines.append(
            f"• Сезон #{r['season_id']} | Ур.{r['level_num']} ({r['branch'].upper()}): <b>{esc(r['reward_summary'])}</b> ({fmt_dt(r['claimed_at'])})"
        )
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ К Season Pass", callback_data="sp2:page:1")]]))
    await cq.answer()


@router.callback_query(F.data.startswith("sp2:quests:"))
async def cb_sp2_quests(cq: CallbackQuery, toast: str | None = None):
    scope = cq.data.rsplit(":", 1)[1]
    if scope not in QUEST_CATALOG:
        scope = "daily"
    uid = cq.from_user.id
    metrics = await _collect_player_metrics(uid)
    pkey = _quest_period_key(scope)
    async with db.conn.execute(
        "SELECT quest_key, claimed FROM aurelian_quests_progress WHERE user_id=? AND period_scope=?",
        (uid, pkey),
    ) as cur:
        claimed_map = {str(r["quest_key"]): int(r["claimed"]) == 1 for r in await cur.fetchall()}

    scope_titles = {"daily": "☀️ Ежедневные", "weekly": "📅 Еженедельные", "season": "🌟 Сезонные"}
    lines = [f"📋 <b>{scope_titles[scope]} квесты Aurelian RP</b>\n"]
    rows: list[list[Btn]] = [[
        Btn(text=("• " if scope == "daily" else "") + "День", callback_data="sp2:quests:daily"),
        Btn(text=("• " if scope == "weekly" else "") + "Неделя", callback_data="sp2:quests:weekly"),
        Btn(text=("• " if scope == "season" else "") + "Сезон", callback_data="sp2:quests:season"),
    ]]
    for q in QUEST_CATALOG[scope]:
        val = metrics.get(q["metric"], 0)
        done = claimed_map.get(q["key"], False)
        st = "✅ Выполнено" if done else f"{min(val, q['target'])}/{q['target']}"
        lines.append(
            f"• <b>{q['title']}</b> [{st}]\n"
            f"  └ Награда: +{fmt_num(q['coins'])} 🪙 и +{q['pass_xp']} XP пропуска"
        )
        if not done and val >= q["target"]:
            rows.append([Btn(text=f"🎁 Забрать: {q['title'][:24]}", callback_data=f"sp2:q_cl:{scope}:{q['key']}")])
    rows.append([Btn(text="◀️ К Season Pass (1–100)", callback_data="sp2:page:1")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("sp2:q_cl:"))
async def cb_sp2_quest_claim(cq: CallbackQuery):
    _, _, scope, qkey = cq.data.split(":", 3)
    ok, msg = await claim_quest_reward(cq.from_user.id, scope, qkey)
    cq_copy = cq.model_copy(update={"data": f"sp2:quests:{scope}"})
    await cb_sp2_quests(cq_copy, toast=msg if ok else None)
    if not ok:
        await cq.answer(msg, show_alert=True)


@router.callback_query(F.data == "sp2:ach")
async def cb_sp2_achievements(cq: CallbackQuery):
    uid = cq.from_user.id
    unlocked_now = await sync_and_claim_achievements(uid)
    metrics = await _collect_player_metrics(uid)
    async with db.conn.execute(
        "SELECT idem_key FROM aurelian_idempotency WHERE user_id=? AND category='achievement'",
        (uid,),
    ) as cur:
        done = {str(r["idem_key"]).split(":", 2)[2] for r in await cur.fetchall()}

    async with db.conn.execute("SELECT title_label FROM player_active_title WHERE user_id=?", (uid,)) as tcur:
        trow = await tcur.fetchone()
    active_title = trow["title_label"] if trow and trow["title_label"] else "Не выбран"

    lines = [
        "🏅 <b>Достижения, Титулы и Репутация Aurelian</b>",
        f"🎖 Активный титул: <b>{esc(active_title)}</b> | ⭐️ Репутация: <b>{metrics['rep']}</b>\n",
    ]
    if unlocked_now:
        lines.append("🎉 <b>Только что открыто:</b> " + "; ".join(unlocked_now) + "\n")
    for ach in ACHIEVEMENTS_V2:
        is_done = ach["key"] in done
        val = metrics.get(ach["metric"], 0)
        mark = "✅" if is_done else f"({min(val, ach['target'])}/{ach['target']})"
        lines.append(f"{mark} [{ach['cat']}] <b>{ach['title']}</b> — +{fmt_num(ach['coins'])}🪙, +{ach['gems']}💠")

    kb = Kb(inline_keyboard=[
        [Btn(text="🎖 Мои титулы (выбрать титул)", callback_data="sp2:titles")],
        [Btn(text="◀️ К Season Pass", callback_data="sp2:page:1")],
    ])
    await safe_edit(cq.message, "\n".join(lines), kb)
    await cq.answer()


@router.callback_query(F.data == "sp2:titles")
async def cb_sp2_titles(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    async with db.conn.execute("SELECT title_key, title_label FROM player_titles WHERE user_id=?", (uid,)) as cur:
        titles = await cur.fetchall()
    async with db.conn.execute("SELECT title_key, title_label FROM player_active_title WHERE user_id=?", (uid,)) as acur:
        act = await acur.fetchone()
    act_key = str(act["title_key"]) if act else ""

    lines = ["🎖 <b>Ваша коллекция титулов</b>\n"]
    rows: list[list[Btn]] = []
    if not titles:
        lines.append("У вас пока нет разблокированных титулов. Выполняйте достижения, коллекции авто и Season Pass!")
    for t in titles:
        tk = str(t["title_key"])
        tl = str(t["title_label"])
        mark = "✅ Экипирован" if tk == act_key else "Доступен"
        lines.append(f"• <b>{esc(tl)}</b> [{mark}]")
        if tk != act_key:
            rows.append([Btn(text=f"🎖 Надеть: {tl}", callback_data=f"sp2:eq_t:{tk}")])
    rows.append([Btn(text="◀️ К достижениям", callback_data="sp2:ach")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows[:10]))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("sp2:eq_t:"))
async def cb_sp2_equip_title(cq: CallbackQuery):
    uid = cq.from_user.id
    tk = cq.data.rsplit(":", 1)[1]
    async with db.conn.execute("SELECT title_label FROM player_titles WHERE user_id=? AND title_key=?", (uid, tk)) as cur:
        row = await cur.fetchone()
    if not row:
        return await cq.answer("Титул не найден", show_alert=True)
    await db.conn.execute(
        "INSERT INTO player_active_title(user_id, title_key, title_label) VALUES(?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET title_key=excluded.title_key, title_label=excluded.title_label",
        (uid, tk, str(row["title_label"])),
    )
    await db.conn.commit()
    await cb_sp2_titles(cq, toast=f"🎖 Выбран титул: {row['title_label']}!")


# ═════════════════════ РАЗДЕЛ 7: ТУРНИРНАЯ СЕТКА (BRACKET), РЕЙТИНГ И СОБЫТИЯ ═════════════════════

def _round_name(round_num: int, total_rounds: int) -> str:
    diff = total_rounds - round_num
    if diff == 0:
        return "🏆 ФИНАЛ"
    if diff == 1:
        return "⚔️ 1/2 финала"
    if diff == 2:
        return "🛡 1/4 финала"
    return f"Раунд {round_num}"


async def create_bracket_tournament(
    creator_id: int,
    title: str,
    max_players: int = 8,
    entry_fee: int = 500,
    sponsor_bonus: int = 5000,
) -> int:
    mp = 4 if max_players <= 4 else (8 if max_players <= 8 else 16)
    now = int(time.time())
    cur = await db.conn.execute(
        "INSERT INTO bracket_tournaments(title, discipline, max_players, entry_fee, prize_pool, sponsor_bonus, status, created_by, created_at) "
        "VALUES(?, 'Арена Aurelian', ?, ?, ?, ?, 'open', ?, ?)",
        (title[:80], mp, max(0, int(entry_fee)), max(0, int(sponsor_bonus)), max(0, int(sponsor_bonus)), int(creator_id), now),
    )
    await db.conn.commit()
    return int(cur.lastrowid)


async def join_bracket_tournament(user_id: int, tourney_id: int) -> tuple[bool, str]:
    uid = int(user_id)
    tid = int(tourney_id)
    async with entity_lock(f"br:{tid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT * FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
                t = await cur.fetchone()
            if not t or str(t["status"]) != "open":
                await conn.rollback()
                return False, "Регистрация на турнир уже закрыта!"
            async with conn.execute("SELECT COUNT(*) AS cnt FROM bracket_participants WHERE tourney_id=?", (tid,)) as pcur:
                cnt = int((await pcur.fetchone())["cnt"])
            if cnt >= int(t["max_players"]):
                await conn.rollback()
                return False, "Все слоты турнирной сетки уже заняты!"

            ins = await conn.execute(
                "INSERT OR IGNORE INTO bracket_participants(tourney_id, user_id, seed, joined_at) VALUES(?, ?, ?, ?)",
                (tid, uid, cnt + 1, int(time.time())),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Вы уже зарегистрированы в этой сетке!"

            fee = int(t["entry_fee"] or 0)
            if fee > 0:
                await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
                upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (fee, uid, fee))
                if int(upd.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, f"Недостаточно монет для взноса ({fmt_num(fee)} 🪙)!"
                await conn.execute("UPDATE bracket_tournaments SET prize_pool=prize_pool+? WHERE id=?", (fee, tid))

            await conn.commit()
            return True, f"✅ Вы зарегистрированы в турнире «{t['title']}»!"
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def start_bracket_tournament(tourney_id: int) -> tuple[bool, str]:
    """Формирует олимпийскую сетку (Single-Elimination) с автоматическим проходом BYE-слотов."""
    tid = int(tourney_id)
    async with entity_lock(f"br:{tid}"):
        async with db.conn.execute("SELECT * FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
            t = await cur.fetchone()
        if not t or str(t["status"]) != "open":
            return False, "Турнир уже запущен или завершён."
        async with db.conn.execute(
            "SELECT user_id FROM bracket_participants WHERE tourney_id=? ORDER BY seed ASC",
            (tid,),
        ) as pcur:
            players = [int(r["user_id"]) for r in await pcur.fetchall()]
        if len(players) < 2:
            return False, "Для построения сетки нужно минимум 2 участника!"

        # Размер сетки — ближайшая степень двойки (2, 4, 8, 16)
        size = 1
        while size < len(players):
            size *= 2
        total_rounds = int(math.log2(size))
        padded = players + [0] * (size - len(players))

        await db.conn.execute(
            "UPDATE bracket_tournaments SET status='active', current_round=1, total_rounds=? WHERE id=?",
            (total_rounds, tid),
        )
        # Создаём все ячейки сетки по раундам
        for rnum in range(1, total_rounds + 1):
            matches_in_r = size // (2 ** rnum)
            for midx in range(matches_in_r):
                p1 = padded[midx * 2] if rnum == 1 else 0
                p2 = padded[midx * 2 + 1] if rnum == 1 else 0
                await db.conn.execute(
                    "INSERT OR REPLACE INTO bracket_matches(tourney_id, round_num, match_index, p1_id, p2_id, status) "
                    "VALUES(?, ?, ?, ?, ?, 'pending')",
                    (tid, rnum, midx, p1, p2),
                )
        await db.conn.commit()

    # Автоматически продвигаем BYE-пары (где один соперник = 0)
    await _advance_bye_and_check_round(tid)
    return True, f"🔥 Турнирная сетка сформирована ({len(players)} игроков, раундов: {total_rounds})!"


async def _advance_winner_to_next_round(tid: int, round_num: int, match_index: int, winner_id: int, loser_id: int) -> None:
    async with db.conn.execute("SELECT total_rounds FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
        t = await cur.fetchone()
    total_rounds = int(t["total_rounds"])
    if loser_id > 0:
        await db.conn.execute(
            "UPDATE bracket_participants SET eliminated=1 WHERE tourney_id=? AND user_id=?",
            (tid, loser_id),
        )
        await db.conn.execute("INSERT OR IGNORE INTO bracket_ratings(user_id, elo) VALUES(?, 1000)", (loser_id,))
        await db.conn.execute("INSERT OR IGNORE INTO bracket_ratings(user_id, elo) VALUES(?, 1000)", (winner_id,))
        await db.conn.execute("UPDATE bracket_ratings SET elo=elo+20, wins=wins+1 WHERE user_id=?", (winner_id,))
        await db.conn.execute("UPDATE bracket_ratings SET elo=MAX(800, elo-15), losses=losses+1 WHERE user_id=?", (loser_id,))

    if round_num >= total_rounds:
        # ФИНАЛ СЫГРАН — фиксируем текущую транзакцию перед атомарной выплатой призов!
        await db.conn.commit()
        await _finalize_bracket_prizes(tid, winner_id, loser_id)
        return

    next_r = round_num + 1
    next_idx = match_index // 2
    col = "p1_id" if (match_index % 2 == 0) else "p2_id"
    await db.conn.execute(
        f"UPDATE bracket_matches SET {col}=? WHERE tourney_id=? AND round_num=? AND match_index=?",
        (winner_id, tid, next_r, next_idx),
    )


async def _advance_bye_and_check_round(tid: int) -> None:
    async with db.conn.execute("SELECT status, current_round, total_rounds FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
        t = await cur.fetchone()
    if not t or str(t["status"]) != "active":
        return
    rnum = int(t["current_round"])
    async with db.conn.execute(
        "SELECT * FROM bracket_matches WHERE tourney_id=? AND round_num=? ORDER BY match_index ASC",
        (tid, rnum),
    ) as mcur:
        matches = await mcur.fetchall()

    now = int(time.time())
    for m in matches:
        if str(m["status"]) == "finished":
            continue
        p1, p2 = int(m["p1_id"]), int(m["p2_id"])
        if p1 > 0 and p2 == 0:
            await db.conn.execute(
                "UPDATE bracket_matches SET winner_id=?, p1_score=1, p2_score=0, status='finished', finished_at=? WHERE id=?",
                (p1, now, int(m["id"])),
            )
            await _advance_winner_to_next_round(tid, rnum, int(m["match_index"]), p1, 0)
        elif p2 > 0 and p1 == 0:
            await db.conn.execute(
                "UPDATE bracket_matches SET winner_id=?, p1_score=0, p2_score=1, status='finished', finished_at=? WHERE id=?",
                (p2, now, int(m["id"])),
            )
            await _advance_winner_to_next_round(tid, rnum, int(m["match_index"]), p2, 0)
        elif p1 == 0 and p2 == 0:
            await db.conn.execute("UPDATE bracket_matches SET status='finished', finished_at=? WHERE id=?", (now, int(m["id"])))

    await db.conn.commit()

    # Проверяем, завершились ли все матчи текущего раунда
    async with db.conn.execute("SELECT status FROM bracket_tournaments WHERE id=?", (tid,)) as tcur2:
        st_now = str((await tcur2.fetchone())["status"])
    if st_now != "active":
        return

    async with db.conn.execute(
        "SELECT COUNT(*) AS left_cnt FROM bracket_matches WHERE tourney_id=? AND round_num=? AND status!='finished'",
        (tid, rnum),
    ) as lcur:
        left_cnt = int((await lcur.fetchone())["left_cnt"])

    if left_cnt == 0 and rnum < int(t["total_rounds"]):
        await db.conn.execute("UPDATE bracket_tournaments SET current_round=current_round+1 WHERE id=?", (tid,))
        await db.conn.commit()
        await _advance_bye_and_check_round(tid)


async def _finalize_bracket_prizes(tourney_id: int, winner_id: int, runner_up_id: int) -> None:
    """Атомарно завершает турнир и выплачивает призовой фонд (70% за 1-е место, 30% за 2-е) строго 1 раз!"""
    tid = int(tourney_id)
    idem_key = f"bracket_payout:{tid}"
    conn = await open_tx_conn()
    try:
        await conn.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        ins = await conn.execute(
            "INSERT OR IGNORE INTO aurelian_idempotency(idem_key, user_id, category, payload_json, created_at) "
            "VALUES(?, ?, 'tournament_prize', '{}', ?)",
            (idem_key, int(winner_id), now),
        )
        if int(ins.rowcount or 0) != 1:
            await conn.rollback()
            return

        async with conn.execute("SELECT prize_pool, title FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
            t = await cur.fetchone()
        pool = max(1000, int(t["prize_pool"] or 1000))
        p1_prize = pool * 70 // 100 if runner_up_id > 0 else pool
        p2_prize = pool - p1_prize if runner_up_id > 0 else 0

        await conn.execute(
            "UPDATE bracket_tournaments SET status='finished', winner_id=?, runner_up_id=?, finished_at=? WHERE id=?",
            (int(winner_id), int(runner_up_id), now, tid),
        )

        if winner_id > 0:
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (int(winner_id),))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (p1_prize, int(winner_id)))
            await add_gems(int(winner_id), 30, conn=conn)
            await conn.execute("INSERT OR IGNORE INTO bracket_ratings(user_id, elo) VALUES(?, 1000)", (int(winner_id),))
            await conn.execute(
                "UPDATE bracket_ratings SET tournaments_won=tournaments_won+1, total_prize=total_prize+? WHERE user_id=?",
                (p1_prize, int(winner_id)),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO player_titles(user_id, title_key, title_label, unlocked_at) VALUES(?, 'arena_champ', '🏆 Чемпион Арены Aurelian', ?)",
                (int(winner_id), now),
            )

        if runner_up_id > 0 and p2_prize > 0:
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (int(runner_up_id),))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (p2_prize, int(runner_up_id)))
            await conn.execute("INSERT OR IGNORE INTO bracket_ratings(user_id, elo) VALUES(?, 1000)", (int(runner_up_id),))
            await conn.execute(
                "UPDATE bracket_ratings SET total_prize=total_prize+? WHERE user_id=?",
                (p2_prize, int(runner_up_id)),
            )

        await conn.commit()
    finally:
        await conn.close()


async def play_bracket_match(match_id: int, actor_id: int, force_auto: bool = False) -> tuple[bool, str]:
    """Проводит бросок игрока в матче сетки (или авто-расчёт матча организатором)."""
    mid = int(match_id)
    uid = int(actor_id)
    async with entity_lock(f"brmatch:{mid}"):
        async with db.conn.execute("SELECT * FROM bracket_matches WHERE id=?", (mid,)) as cur:
            m = await cur.fetchone()
        if not m or str(m["status"]) == "finished":
            return False, "Матч уже завершён!"
        p1, p2 = int(m["p1_id"]), int(m["p2_id"])
        if p1 == 0 or p2 == 0:
            return False, "Ожидается соперник из предыдущего раунда."

        p1_sc, p2_sc = int(m["p1_score"]), int(m["p2_score"])
        p1_r, p2_r = int(m["p1_rolled"]), int(m["p2_rolled"])

        if force_auto:
            if not p1_r:
                p1_sc, p1_r = random.randint(20, 99), 1
            if not p2_r:
                p2_sc, p2_r = random.randint(20, 99), 1
        else:
            if uid == p1 and not p1_r:
                p1_sc, p1_r = random.randint(25, 100), 1
            elif uid == p2 and not p2_r:
                p2_sc, p2_r = random.randint(25, 100), 1
            elif uid in (p1, p2):
                return False, "Вы уже сделали свой турнирный ход! Ожидаем соперника."
            else:
                return False, "Вы не участник этого матча!"

        if p1_r and p2_r:
            if p1_sc == p2_sc:
                # Тай-брейк без ничьих в плей-офф!
                if random.random() < 0.5:
                    p1_sc += 1
                else:
                    p2_sc += 1
            winner = p1 if p1_sc > p2_sc else p2
            loser = p2 if winner == p1 else p1
            await db.conn.execute(
                "UPDATE bracket_matches SET p1_score=?, p2_score=?, p1_rolled=1, p2_rolled=1, winner_id=?, status='finished', finished_at=? WHERE id=?",
                (p1_sc, p2_sc, winner, int(time.time()), mid),
            )
            await _advance_winner_to_next_round(int(m["tourney_id"]), int(m["round_num"]), int(m["match_index"]), winner, loser)
            await db.conn.commit()
            await _advance_bye_and_check_round(int(m["tourney_id"]))
            return True, f"⚔️ Матч завершён ({p1_sc}:{p2_sc})! Победитель: {winner}!"
        else:
            await db.conn.execute(
                "UPDATE bracket_matches SET p1_score=?, p2_score=?, p1_rolled=?, p2_rolled=? WHERE id=?",
                (p1_sc, p2_sc, p1_r, p2_r, mid),
            )
            await db.conn.commit()
            my_sc = p1_sc if uid == p1 else p2_sc
            return True, f"🎲 Ваш результат: {my_sc} очк.! Ожидаем ход соперника."


async def autorun_current_round(tourney_id: int) -> int:
    tid = int(tourney_id)
    async with db.conn.execute("SELECT current_round, status FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
        t = await cur.fetchone()
    if not t or str(t["status"]) != "active":
        return 0
    rnum = int(t["current_round"])
    async with db.conn.execute(
        "SELECT id FROM bracket_matches WHERE tourney_id=? AND round_num=? AND status!='finished'",
        (tid, rnum),
    ) as mcur:
        mids = [int(r["id"]) for r in await mcur.fetchall()]
    played = 0
    for mid in mids:
        ok, _ = await play_bracket_match(mid, 0, force_auto=True)
        if ok:
            played += 1
    return played


# ───────────────────── TELEGRAM UI РАЗДЕЛА 7 (br2:*) ─────────────────────

async def _render_brackets_home(uid: int) -> tuple[str, Kb]:
    async with db.conn.execute("SELECT * FROM bracket_tournaments ORDER BY id DESC LIMIT 6") as cur:
        rows = await cur.fetchall()
    if not rows:
        # Автоматически создаём открытый демонстрационный турнир Aurelian Cup, если таблица пуста!
        await create_bracket_tournament(config.OWNER_ID or 0, "Кубок Империи Aurelian #1", max_players=8, entry_fee=500, sponsor_bonus=10000)
        async with db.conn.execute("SELECT * FROM bracket_tournaments ORDER BY id DESC LIMIT 6") as cur:
            rows = await cur.fetchall()

    lines = [
        "🏆 <b>Турнирная Арена и События Aurelian RP</b>\n",
        "Полноценная олимпийская сетка (1/4 → 1/2 → Финал), автоматическая выплата призового фонда и личный ELO-рейтинг!\n",
    ]
    kb_rows: list[list[Btn]] = []
    for t in rows:
        st_icon = "🟢 Набор" if t["status"] == "open" else ("🔥 Идёт" if t["status"] == "active" else "🏁 Завершён")
        lines.append(
            f"• <b>#{t['id']} {esc(t['title'])}</b> [{st_icon}] — Банк: <b>{fmt_num(t['prize_pool'])} 🪙</b> (взнос {fmt_num(t['entry_fee'])} 🪙)"
        )
        kb_rows.append([Btn(text=f"{st_icon} • Открыть сетку #{t['id']}", callback_data=f"br2:view:{t['id']}")])

    if uid == config.OWNER_ID or (await db.admin_level(uid) or 0) >= 3:
        kb_rows.append([Btn(text="➕ Создать новый турнир с сеткой", callback_data="br2:create")])

    kb_rows.append([
        Btn(text="🥇 Турнирный ELO-рейтинг", callback_data="br2:rating"),
        Btn(text="📜 История чемпионов", callback_data="br2:hist"),
    ])
    kb_rows.append([
        Btn(text="🎉 Сезонные события", callback_data="br2:events"),
        Btn(text="◀️ В главное меню", callback_data="menu:back"),
    ])
    return "\n".join(lines), Kb(inline_keyboard=kb_rows)


@router.message(Command("bracket", "tournaments", "сетка"))
async def cmd_bracket(message: Message, state: FSMContext):
    await state.clear()
    txt, kb = await _render_brackets_home(message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data == "br2:home")
async def cb_br2_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    txt, kb = await _render_brackets_home(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data == "br2:create")
async def cb_br2_create(cq: CallbackQuery, state: FSMContext):
    if cq.from_user.id != config.OWNER_ID and (await db.admin_level(cq.from_user.id) or 0) < 3:
        return await cq.answer("Создавать турнирную сетку могут администраторы и владелец!", show_alert=True)
    await state.set_state(BracketCreateFSM.title_and_fee)
    await safe_edit(
        cq.message,
        "🏆 <b>Создание турнирной сетки</b>\n\n"
        "Отправьте параметры одной строкой:\n"
        "<code>Название | Макс_игроков(4/8/16) | Взнос | Бонус_в_банк</code>\n"
        "Пример: <code>Вечерний Кубок Aurelian | 8 | 1000 | 15000</code>",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="br2:home")]]),
    )
    await cq.answer()


@router.message(BracketCreateFSM.title_and_fee)
async def msg_br2_create(message: Message, state: FSMContext):
    parts = [x.strip() for x in (message.text or "").split("|")]
    title = parts[0] if parts and parts[0] else "Кубок Aurelian"
    mp = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 8
    fee = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 500
    bonus = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 10000
    await state.clear()
    tid = await create_bracket_tournament(message.from_user.id, title, mp, fee, bonus)
    txt, kb = await _render_bracket_view(tid, message.from_user.id)
    await message.answer(f"✅ Турнир #{tid} создан!\n\n{txt}", reply_markup=kb)


async def _render_bracket_view(tid: int, uid: int) -> tuple[str, Kb]:
    async with db.conn.execute("SELECT * FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
        t = await cur.fetchone()
    if not t:
        return "Турнир не найден.", Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="br2:home")]])

    async with db.conn.execute("SELECT user_id FROM bracket_participants WHERE tourney_id=? ORDER BY seed ASC", (tid,)) as pcur:
        parts = [int(r["user_id"]) for r in await pcur.fetchall()]

    is_adm = uid == config.OWNER_ID or uid == int(t["created_by"]) or (await db.admin_level(uid) or 0) >= 3
    lines = [
        f"🏆 <b>{esc(t['title'])} (#{tid})</b>",
        f"💰 Призовой фонд: <b>{fmt_num(t['prize_pool'])} 🪙</b> + 30 💠 чемпиону",
        f"👥 Участников: <b>{len(parts)} / {t['max_players']}</b> | Взнос: {fmt_num(t['entry_fee'])} 🪙",
        f"📌 Статус: <b>{t['status'].upper()}</b>\n",
    ]
    rows: list[list[Btn]] = []

    if t["status"] == "open":
        lines.append("<b>Зарегистрированные бойцы:</b> " + (", ".join(f"<code>{p}</code>" for p in parts) if parts else "пока никого"))
        if uid not in parts:
            rows.append([Btn(text=f"✅ Участвовать ({fmt_num(t['entry_fee'])} 🪙)", callback_data=f"br2:join:{tid}")])
        if is_adm and len(parts) >= 2:
            rows.append([Btn(text="🔥 Сформировать сетку и начать!", callback_data=f"br2:start:{tid}")])
    else:
        total_r = int(t["total_rounds"])
        for rnum in range(1, total_r + 1):
            lines.append(f"\n<b>{_round_name(rnum, total_r)}:</b>")
            async with db.conn.execute(
                "SELECT * FROM bracket_matches WHERE tourney_id=? AND round_num=? ORDER BY match_index ASC",
                (tid, rnum),
            ) as mcur:
                ms = await mcur.fetchall()
            for m in ms:
                p1_lbl = f"ID {m['p1_id']}" if m["p1_id"] else "BYE"
                p2_lbl = f"ID {m['p2_id']}" if m["p2_id"] else "BYE"
                if m["status"] == "finished":
                    lines.append(f"  ✅ М{m['match_index']+1}: {p1_lbl} (<b>{m['p1_score']}</b>) vs {p2_lbl} (<b>{m['p2_score']}</b>) → Поб: <code>{m['winner_id']}</code>")
                else:
                    lines.append(f"  ⚔️ М{m['match_index']+1}: {p1_lbl} vs {p2_lbl} [ожидание бросков]")
                    if uid in (int(m["p1_id"]), int(m["p2_id"])) and rnum == int(t["current_round"]):
                        rows.append([Btn(text=f"🎲 Сделать мой ход в матче #{m['id']}", callback_data=f"br2:roll:{m['id']}:{tid}")])

        if t["status"] == "finished":
            lines.append(
                f"\n🥇 <b>Победитель турнира:</b> <code>{t['winner_id']}</code>\n"
                f"🥈 <b>Серебряный призёр:</b> <code>{t['runner_up_id']}</code>\n"
                "✅ Призовой фонд выплачен автоматически!"
            )
        elif is_adm:
            rows.append([Btn(text="⚡ Авто-разыграть текущий раунд", callback_data=f"br2:auto:{tid}")])

    rows.append([Btn(text="🔄 Обновить сетку", callback_data=f"br2:view:{tid}")])
    rows.append([Btn(text="◀️ Ко всем турнирам", callback_data="br2:home")])
    return "\n".join(lines), Kb(inline_keyboard=rows)


@router.callback_query(F.data.startswith("br2:view:"))
async def cb_br2_view(cq: CallbackQuery):
    tid = int(cq.data.rsplit(":", 1)[1])
    txt, kb = await _render_bracket_view(tid, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("br2:join:"))
async def cb_br2_join(cq: CallbackQuery):
    tid = int(cq.data.rsplit(":", 1)[1])
    ok, msg = await join_bracket_tournament(cq.from_user.id, tid)
    txt, kb = await _render_bracket_view(tid, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("br2:start:"))
async def cb_br2_start(cq: CallbackQuery):
    tid = int(cq.data.rsplit(":", 1)[1])
    ok, msg = await start_bracket_tournament(tid)
    txt, kb = await _render_bracket_view(tid, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("br2:roll:"))
async def cb_br2_roll(cq: CallbackQuery):
    _, _, mid_s, tid_s = cq.data.split(":", 3)
    ok, msg = await play_bracket_match(int(mid_s), cq.from_user.id, force_auto=False)
    txt, kb = await _render_bracket_view(int(tid_s), cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("br2:auto:"))
async def cb_br2_autorun(cq: CallbackQuery):
    tid = int(cq.data.rsplit(":", 1)[1])
    cnt = await autorun_current_round(tid)
    txt, kb = await _render_bracket_view(tid, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(f"⚡ Разыграно матчей раунда: {cnt}!", show_alert=True)


@router.callback_query(F.data == "br2:rating")
async def cb_br2_rating(cq: CallbackQuery):
    async with db.conn.execute(
        "SELECT r.*, u.full_name, u.game_nick FROM bracket_ratings r "
        "LEFT JOIN users u ON u.user_id=r.user_id ORDER BY r.elo DESC, r.tournaments_won DESC LIMIT 15"
    ) as cur:
        rows = await cur.fetchall()
    lines = ["🥇 <b>Мировой турнирный рейтинг Aurelian RP</b>\n"]
    if not rows:
        lines.append("Матчей в турнирной сетке пока не сыграно.")
    for i, r in enumerate(rows, 1):
        nm = esc(r["game_nick"] or r["full_name"] or f"ID {r['user_id']}")
        lines.append(
            f"{i}. <b>{nm}</b> — ⚡ <b>{r['elo']} ELO</b> | 🏆 Кубков: {r['tournaments_won']} | В/П: {r['wins']}/{r['losses']} | Призовые: {fmt_num(r['total_prize'])} 🪙"
        )
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ К турнирам", callback_data="br2:home")]]))
    await cq.answer()


@router.callback_query(F.data == "br2:hist")
async def cb_br2_history(cq: CallbackQuery):
    async with db.conn.execute(
        "SELECT * FROM bracket_tournaments WHERE status='finished' ORDER BY finished_at DESC LIMIT 12"
    ) as cur:
        rows = await cur.fetchall()
    lines = ["📜 <b>История завершённых турниров</b>\n"]
    if not rows:
        lines.append("Завершённых турниров пока нет.")
    for r in rows:
        lines.append(
            f"• <b>#{r['id']} {esc(r['title'])}</b> ({fmt_dt(r['finished_at'])}) — "
            f"🥇 <code>{r['winner_id']}</code> | Банк {fmt_num(r['prize_pool'])} 🪙"
        )
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ К турнирам", callback_data="br2:home")]]))
    await cq.answer()


@router.callback_query(F.data == "br2:events")
async def cb_br2_events(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    now = int(time.time())
    async with db.conn.execute("SELECT * FROM game_events WHERE status='active' AND ends_at>? ORDER BY id DESC", (now,)) as cur:
        evs = await cur.fetchall()
    if not evs:
        # Гарантируем активное сезонное событие Империи Aurelian
        await db.conn.execute(
            "INSERT INTO game_events(code, title, kind, description, target, reward_coins, reward_xp, starts_at, ends_at, status, created_by) "
            "VALUES(?, ?, 'seasonal', ?, 5, 25000, 300, ?, ?, 'active', 0)",
            (f"aurelian_fest_{now}", "🎉 Золотая Лихорадка Aurelian", "Внесите 5 вкладов активности и получите 25 000 🪙 + 300 XP!", now, now + 14 * 86400),
        )
        await db.conn.commit()
        async with db.conn.execute("SELECT * FROM game_events WHERE status='active' AND ends_at>? ORDER BY id DESC", (now,)) as cur:
            evs = await cur.fetchall()

    lines = ["🎉 <b>Активные игровые и сезонные события</b>\n"]
    rows: list[list[Btn]] = []
    for ev in evs:
        eid = int(ev["id"])
        async with db.conn.execute("SELECT progress, claimed FROM game_event_progress WHERE event_id=? AND user_id=?", (eid, uid)) as pcur:
            pr = await pcur.fetchone()
        prog = int(pr["progress"] or 0) if pr else 0
        claimed = bool(pr and int(pr["claimed"]) == 1)
        st = "✅ Награда получена" if claimed else f"{prog}/{ev['target']}"
        lines.append(
            f"• <b>{esc(ev['title'])}</b> [{st}]\n"
            f"  └ {esc(ev['description'])}\n"
            f"  └ Приз: <b>+{fmt_num(ev['reward_coins'])} 🪙</b> и <b>+{ev['reward_xp']} XP</b> (до {fmt_dt(ev['ends_at'])})"
        )
        if not claimed:
            if prog < int(ev["target"]):
                rows.append([Btn(text=f"⚡ Выполнить этап «{ev['title'][:18]}» (+1)", callback_data=f"br2:ev_hit:{eid}")])
            else:
                rows.append([Btn(text=f"🎁 Забрать приз «{ev['title'][:18]}»", callback_data=f"br2:ev_cl:{eid}")])
    rows.append([Btn(text="◀️ К турнирам", callback_data="br2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("br2:ev_hit:"))
async def cb_br2_event_hit(cq: CallbackQuery):
    eid = int(cq.data.rsplit(":", 1)[1])
    uid = cq.from_user.id
    await db.conn.execute(
        "INSERT INTO game_event_progress(event_id, user_id, progress, claimed, updated_at) VALUES(?, ?, 1, 0, ?) "
        "ON CONFLICT(event_id, user_id) DO UPDATE SET progress=progress+1, updated_at=excluded.updated_at",
        (eid, uid, int(time.time())),
    )
    await db.conn.commit()
    await cb_br2_events(cq, toast="⚡ Вклад в событие засчитан!")


@router.callback_query(F.data.startswith("br2:ev_cl:"))
async def cb_br2_event_claim(cq: CallbackQuery):
    eid = int(cq.data.rsplit(":", 1)[1])
    uid = cq.from_user.id
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT * FROM game_events WHERE id=?", (eid,)) as cur:
                ev = await cur.fetchone()
            async with conn.execute("SELECT progress, claimed FROM game_event_progress WHERE event_id=? AND user_id=?", (eid, uid)) as pcur:
                pr = await pcur.fetchone()
            if not ev or not pr or int(pr["progress"]) < int(ev["target"]):
                await conn.rollback()
                return await cq.answer("Этапы события ещё не завершены!", show_alert=True)
            upd = await conn.execute(
                "UPDATE game_event_progress SET claimed=1, updated_at=? WHERE event_id=? AND user_id=? AND claimed=0",
                (int(time.time()), eid, uid),
            )
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Награда уже получена!", show_alert=True)
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(ev["reward_coins"]), uid))
            await conn.commit()
        finally:
            await conn.close()
    await levels.add_xp(uid, int(ev["reward_xp"]), f"event:{eid}", notify=False)
    await add_season_pass_xp(uid, int(ev["reward_xp"]))
    await cb_br2_events(cq, toast=f"🎉 Получено +{fmt_num(ev['reward_coins'])} 🪙 и +{ev['reward_xp']} XP!")
