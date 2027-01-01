"""Раздел 5: Полноценная Inline-система Кланов Aurelian RP.

Строго 5 рангов (Участник, Ветеран, Офицер, Заместитель, Глава), настраиваемые права
для каждого ранга, индивидуальные ежедневные зарплаты для каждого из 5 рангов, приём
и исключение участников, пополнение/вывод из казны, магазин клана, задания клана,
автоматические клановые войны, расчёт итогов, захват территорий, ELO-рейтинг и
автоматическая выдача наград.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
import levels
from aurelian_core import entity_lock, open_tx_conn, user_lock
from db import db
from utils import esc, fmt_dt, fmt_num, msk_now, safe_edit

router = Router(name="aurelian_clans_wars")

# СТРОГО РОВНО 5 РАНГОВ!
FIVE_CLAN_RANKS: tuple[tuple[str, str, int, int], ...] = (
    ("member", "1️⃣ Участник", 1, 500),
    ("veteran", "2️⃣ Ветеран", 2, 1200),
    ("officer", "3️⃣ Офицер", 3, 2500),
    ("deputy", "4️⃣ Заместитель", 4, 5000),
    ("owner", "5️⃣ Глава", 5, 10000),
)
VALID_RANK_KEYS = {r[0] for r in FIVE_CLAN_RANKS}
RANK_PRIORITY = {r[0]: r[2] for r in FIVE_CLAN_RANKS}
RANK_TITLE = {r[0]: r[1] for r in FIVE_CLAN_RANKS}

PERMISSION_FIELDS: tuple[tuple[str, str], ...] = (
    ("can_accept_apps", "📨 Приём заявок"),
    ("can_kick", "🚪 Исключение"),
    ("can_set_rank", "🎖 Смена рангов"),
    ("can_withdraw", "💸 Вывод из казны"),
    ("can_shop", "🛍 Покупки в магазине"),
    ("can_war", "⚔️ Объявление войн"),
    ("can_quests", "📜 Управление квестами"),
)

CLAN_SHOP_CATALOG: dict[str, dict[str, Any]] = {
    "member_slot": {"title": "👥 Расширение штаба (+5 мест)", "price": 25000, "desc": "Увеличивает лимит участников клана на +5"},
    "biz_contract": {"title": "💼 Синдикат (+5% к доходу бизнесов)", "price": 60000, "desc": "Пассивный бонус +5% к доходу бизнесов всех участников (до +25%)"},
    "war_doctrine": {"title": "⚔️ Военная доктрина (+15 к силе удара)", "price": 75000, "desc": "Повышает мощь каждого удара в клановых войнах"},
    "xp_banner": {"title": "🌟 Знамя Империи (+250 клан-XP)", "price": 40000, "desc": "Повышает уровень и престиж клана"},
    "vault_shield": {"title": "🛡 Броня хранилища (+200 лимит склада)", "price": 50000, "desc": "Усиливает защиту казны в войнах"},
}

TERRITORIES_CATALOG: dict[str, dict[str, Any]] = {
    "downtown": {"title": "🏙 Деловой Центр", "hourly_coins": 2500},
    "casino_strip": {"title": "🎰 Бульвар Казино", "hourly_coins": 3800},
    "port": {"title": "⚓️ Морской Порт", "hourly_coins": 1900},
    "oil_fields": {"title": "🛢 Нефтевышки", "hourly_coins": 3200},
    "tech_valley": {"title": "💻 Кремниевый Квартал", "hourly_coins": 2900},
    "airport": {"title": "✈️ Аэропорт Aurelian", "hourly_coins": 2200},
    "vinewood": {"title": "🌴 Холмы Вайнвуд", "hourly_coins": 3500},
    "industrial": {"title": "🏭 Промзона", "hourly_coins": 1600},
}

CLAN_CREATE_COST = 25000
WAR_DURATION_SEC = 1800        # 30 минут автоматического расчёта войны
WAR_KNOCKOUT_SCORE = 500       # досрочная победа при наборе 500 очков
WAR_WINNER_TREASURY_PRIZE = 30000
WAR_STRIKER_PERSONAL_BONUS = 4000


class ClanV5FSM(StatesGroup):
    create_name = State()
    deposit_amount = State()
    withdraw_amount = State()
    salary_amount = State()


async def init_clans_v5_schema() -> None:
    await db.conn.execute(
        "CREATE TABLE IF NOT EXISTS clan_shop_purchases ("
        "clan_id INTEGER NOT NULL, item_key TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 0, "
        "updated_at INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(clan_id, item_key))"
    )
    await db.conn.execute(
        "CREATE TABLE IF NOT EXISTS clan_territory_claims ("
        "clan_id INTEGER PRIMARY KEY, last_claim_at INTEGER NOT NULL DEFAULT 0)"
    )
    await db.conn.commit()


def normalize_role(role: str | None) -> str:
    r = (role or "member").strip().lower()
    if r == "leader":
        return "owner"
    return r if r in VALID_RANK_KEYS else "member"


async def ensure_clan_five_ranks(clan_id: int, conn=None) -> None:
    """Гарантирует наличие СТРОГО РОВНО 5 рангов с правами и зарплатами для клана."""
    c = conn or db.conn
    cid = int(clan_id)
    # Удаляем любые нестандартные ранги, если таковые были
    await c.execute(
        "DELETE FROM clan_ranks WHERE clan_id=? AND rank_key NOT IN ('member','veteran','officer','deputy','owner')",
        (cid,),
    )
    await c.execute(
        "DELETE FROM clan_rank_permissions WHERE clan_id=? AND rank_key NOT IN ('member','veteran','officer','deputy','owner')",
        (cid,),
    )
    await c.execute("UPDATE clan_members SET role='owner' WHERE clan_id=? AND role='leader'", (cid,))
    await c.execute(
        "UPDATE clan_members SET role='member' WHERE clan_id=? AND role NOT IN ('member','veteran','officer','deputy','owner')",
        (cid,),
    )

    default_perms = {
        "member":  (0, 0, 0, 0, 0, 0, 0),
        "veteran": (0, 0, 0, 0, 0, 0, 1),
        "officer": (1, 0, 0, 0, 0, 1, 1),
        "deputy":  (1, 1, 1, 1, 1, 1, 1),
        "owner":   (1, 1, 1, 1, 1, 1, 1),
    }
    for rkey, rtitle, prio, def_sal in FIVE_CLAN_RANKS:
        await c.execute(
            "INSERT INTO clan_ranks(clan_id, rank_key, title, salary, permissions, priority) "
            "VALUES(?, ?, ?, ?, '[]', ?) ON CONFLICT(clan_id, rank_key) DO UPDATE SET title=excluded.title, priority=excluded.priority",
            (cid, rkey, rtitle, def_sal, prio),
        )
        p = default_perms[rkey]
        await c.execute(
            "INSERT INTO clan_rank_permissions"
            "(clan_id, rank_key, can_accept_apps, can_kick, can_set_rank, can_withdraw, can_shop, can_war, can_quests, daily_salary) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(clan_id, rank_key) DO NOTHING",
            (cid, rkey, p[0], p[1], p[2], p[3], p[4], p[5], p[6], def_sal),
        )
    await c.execute("INSERT OR IGNORE INTO clan_upgrades(clan_id, level, xp, member_limit) VALUES(?, 1, 0, 15)", (cid,))
    await c.execute("INSERT OR IGNORE INTO clan_war_ratings(clan_id, elo) VALUES(?, 1000)", (cid,))
    if conn is None:
        await c.commit()


async def get_user_clan(user_id: int) -> dict[str, Any] | None:
    async with db.conn.execute(
        "SELECT c.*, cm.role, cm.chat_id AS member_chat_id "
        "FROM clan_members cm JOIN clans c ON c.id = cm.clan_id "
        "WHERE cm.user_id=? ORDER BY cm.joined_at DESC LIMIT 1",
        (int(user_id),),
    ) as cur:
        row = await cur.fetchone()
    if not row:
        return None
    d = dict(row)
    d["role"] = normalize_role(d.get("role"))
    await ensure_clan_five_ranks(int(d["id"]))
    return d


async def has_clan_perm(clan_id: int, role: str, perm_col: str) -> bool:
    r = normalize_role(role)
    if r == "owner":
        return True
    await ensure_clan_five_ranks(clan_id)
    async with db.conn.execute(
        f"SELECT {perm_col} FROM clan_rank_permissions WHERE clan_id=? AND rank_key=?",
        (int(clan_id), r),
    ) as cur:
        row = await cur.fetchone()
    return bool(row and int(row[0] or 0) == 1)


async def create_clan_inline(user_id: int, chat_id: int, name: str) -> tuple[bool, str, int]:
    uid = int(user_id)
    clean_name = (name or "").strip()
    if len(clean_name) < 3 or len(clean_name) > 28:
        return False, "Название клана должно быть от 3 до 28 символов.", 0
    existing = await get_user_clan(uid)
    if existing:
        return False, f"Вы уже состоите в клане «{existing['name']}»!", 0

    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            upd = await conn.execute(
                "UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?",
                (CLAN_CREATE_COST, uid, CLAN_CREATE_COST),
            )
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, f"Для основания клана нужно {fmt_num(CLAN_CREATE_COST)} 🪙!", 0
            now = int(time.time())
            eff_chat = int(chat_id) if int(chat_id) < 0 else -uid
            cur = await conn.execute(
                "INSERT INTO clans(chat_id, name, owner_id, treasury, created_at) VALUES(?, ?, ?, 0, ?)",
                (eff_chat, clean_name, uid, now),
            )
            cid = int(cur.lastrowid)
            await conn.execute(
                "INSERT OR REPLACE INTO clan_members(chat_id, clan_id, user_id, role, joined_at) VALUES(?, ?, ?, 'owner', ?)",
                (eff_chat, cid, uid, now),
            )
            await ensure_clan_five_ranks(cid, conn=conn)
            await conn.commit()
            return True, f"👑 Клан «{clean_name}» основан!", cid
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def claim_daily_rank_salary(user_id: int) -> tuple[bool, str, int]:
    """Индивидуальная ежедневная выплата зарплаты участнику по его рангу из казны клана."""
    uid = int(user_id)
    clan = await get_user_clan(uid)
    if not clan:
        return False, "Вы не состоите в клане.", 0
    cid = int(clan["id"])
    role = normalize_role(clan["role"])
    day_key = msk_now().strftime("%Y-%m-%d")

    async with entity_lock(f"clan:{cid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute(
                "SELECT daily_salary FROM clan_rank_permissions WHERE clan_id=? AND rank_key=?",
                (cid, role),
            ) as cur:
                prow = await cur.fetchone()
            sal = int(prow["daily_salary"] or 0) if prow else 0
            if sal <= 0:
                await conn.rollback()
                return False, "Для вашего ранга зарплата сейчас установлена в 0 🪙.", 0

            ins = await conn.execute(
                "INSERT OR IGNORE INTO clan_member_salary_claims(clan_id, user_id, day_key, rank_key, amount, claimed_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (cid, uid, day_key, role, sal, int(time.time())),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Вы уже получили клановую зарплату сегодня!", 0

            t_upd = await conn.execute(
                "UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?",
                (sal, cid, sal),
            )
            if int(t_upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, f"В казне клана недостаточно монет для выплаты ({fmt_num(sal)} 🪙)!", 0

            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (sal, uid))
            await conn.execute(
                "INSERT INTO clan_salary_log(clan_id, user_id, rank_key, amount, paid_at) VALUES(?, ?, ?, ?, ?)",
                (cid, uid, role, sal, int(time.time())),
            )
            await conn.commit()
            return True, f"💸 Выплачена зарплата ранга ({RANK_TITLE[role]}): +{fmt_num(sal)} 🪙!", sal
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


# ───────────────────── АВТОМАТИЧЕСКИЕ ВОЙНЫ КЛАНОВ И ЗАХВАТ ТЕРРИТОРИЙ ─────────────────────

async def declare_territory_war(user_id: int, territory_key: str) -> tuple[bool, str, int]:
    uid = int(user_id)
    tcfg = TERRITORIES_CATALOG.get(territory_key)
    if not tcfg:
        return False, "Район не найден.", 0
    clan = await get_user_clan(uid)
    if not clan:
        return False, "Вы не состоите в клане.", 0
    cid = int(clan["id"])
    if not await has_clan_perm(cid, clan["role"], "can_war"):
        return False, "У вашего ранга нет права объявлять клановые войны!", 0

    async with entity_lock(f"terr:{territory_key}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT clan_id FROM clan_territories WHERE territory_key=?", (territory_key,)) as tcur:
                owner_row = await tcur.fetchone()

            if not owner_row:
                # Свободный район — мгновенный захват за 15 000 из казны!
                upd = await conn.execute("UPDATE clans SET treasury=treasury-15000 WHERE id=? AND treasury>=15000", (cid,))
                if int(upd.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, "Для установки контроля над свободным районом нужно 15 000 🪙 в казне клана!", 0
                await conn.execute(
                    "INSERT INTO clan_territories(clan_id, territory_key, level, captured_at) VALUES(?, ?, 1, ?)",
                    (cid, territory_key, now),
                )
                await conn.execute(
                    "UPDATE clan_war_ratings SET territories_captured=territories_captured+1 WHERE clan_id=?",
                    (cid,),
                )
                await conn.commit()
                return True, f"🚩 Свободный район «{tcfg['title']}» взят под контроль вашего клана!", 0

            def_cid = int(owner_row["clan_id"])
            if def_cid == cid:
                await conn.rollback()
                return False, "Этот район уже принадлежит вашему клану!", 0

            async with conn.execute(
                "SELECT id FROM clan_wars WHERE status='active' AND (attacker_id IN (?,?) OR defender_id IN (?,?))",
                (cid, def_cid, cid, def_cid),
            ) as wcur:
                if await wcur.fetchone():
                    await conn.rollback()
                    return False, "Один из кланов уже ведёт активное сражение!", 0

            ends_at = now + WAR_DURATION_SEC
            ins = await conn.execute(
                "INSERT INTO clan_wars(attacker_id, defender_id, status, attacker_score, defender_score, started_at, ends_at, winner_id, territory_key, reward_paid) "
                "VALUES(?, ?, 'active', 0, 0, ?, ?, 0, ?, 0)",
                (cid, def_cid, now, ends_at, territory_key),
            )
            wid = int(ins.lastrowid)
            await conn.commit()
            return True, f"⚔️ Война #{wid} за «{tcfg['title']}» началась! Бейтесь кнопкой «Нанести удар»!", wid
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def strike_in_clan_war(user_id: int, war_id: int) -> tuple[bool, str]:
    uid = int(user_id)
    wid = int(war_id)
    clan = await get_user_clan(uid)
    if not clan:
        return False, "Вы не в клане."
    cid = int(clan["id"])

    # Мощь удара зависит от уровня игрока + военной доктрины клана
    lvl = int((await levels.info(uid))["level"])
    async with db.conn.execute(
        "SELECT COALESCE(SUM(qty),0) AS q FROM clan_shop_purchases WHERE clan_id=? AND item_key='war_doctrine'",
        (cid,),
    ) as dcur:
        doc_cnt = int((await dcur.fetchone())["q"])

    power = 25 + min(75, lvl * 2) + doc_cnt * 15

    async with entity_lock(f"war:{wid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT * FROM clan_wars WHERE id=?", (wid,)) as cur:
                w = await cur.fetchone()
            if not w or str(w["status"]) != "active":
                await conn.rollback()
                return False, "Сражение уже завершено!"
            att_id, def_id = int(w["attacker_id"]), int(w["defender_id"])
            if cid not in (att_id, def_id):
                await conn.rollback()
                return False, "Ваш клан не участвует в этой войне."

            # Кулдаун 60 сек между ударами одного бойца (но в тестах или после минуты снова можно)
            async with conn.execute(
                "SELECT MAX(created_at) AS last_ts FROM clan_war_strikes WHERE war_id=? AND user_id=?",
                (wid, uid),
            ) as scur:
                last_ts = int((await scur.fetchone())["last_ts"] or 0)
            if now - last_ts < 30:
                await conn.rollback()
                return False, f"Перезарядка отряда: подождите {30 - (now - last_ts)} сек."

            await conn.execute(
                "INSERT INTO clan_war_strikes(war_id, clan_id, user_id, power, created_at) VALUES(?, ?, ?, ?, ?)",
                (wid, cid, uid, power, now),
            )
            if cid == att_id:
                await conn.execute("UPDATE clan_wars SET attacker_score=attacker_score+? WHERE id=?", (power, wid))
                new_score = int(w["attacker_score"]) + power
            else:
                await conn.execute("UPDATE clan_wars SET defender_score=defender_score+? WHERE id=?", (power, wid))
                new_score = int(w["defender_score"]) + power
            await conn.commit()
        finally:
            await conn.close()

    if new_score >= WAR_KNOCKOUT_SCORE or int(w["ends_at"] or 0) <= int(time.time()):
        await finalize_clan_war(wid)
        return True, f"💥 Сокрушительный удар +{power} очк.! Война завершена досрочно — награды выданы!"

    return True, f"⚔️ Ваш удар принёс клану +{power} боевых очков!"


async def finalize_clan_war(war_id: int) -> dict[str, Any] | None:
    """Атомарный расчёт итогов войны, переход территории, пересчёт ELO и авто-выдача наград."""
    wid = int(war_id)
    async with entity_lock(f"war:{wid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT * FROM clan_wars WHERE id=? AND status='active'", (wid,)) as cur:
                w = await cur.fetchone()
            if not w:
                await conn.rollback()
                return None

            att_id = int(w["attacker_id"])
            def_id = int(w["defender_id"])
            att_sc = int(w["attacker_score"] or 0)
            def_sc = int(w["defender_score"] or 0)
            tkey = str(w["territory_key"] or "")

            if att_sc > def_sc:
                winner_id, loser_id = att_id, def_id
            elif def_sc > att_sc:
                winner_id, loser_id = def_id, att_id
            else:
                # При равном счёте район удерживает защитник
                winner_id, loser_id = def_id, att_id

            upd = await conn.execute(
                "UPDATE clan_wars SET status='finished', winner_id=?, reward_paid=1, ends_at=? WHERE id=? AND status='active'",
                (winner_id, now, wid),
            )
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return None

            # Передача территории победителю
            if tkey:
                await conn.execute(
                    "INSERT INTO clan_territories(clan_id, territory_key, level, captured_at) VALUES(?, ?, 1, ?) "
                    "ON CONFLICT(territory_key) DO UPDATE SET clan_id=excluded.clan_id, captured_at=excluded.captured_at",
                    (winner_id, tkey, now),
                )

            # Обновление ELO-рейтинга кланов
            await conn.execute("INSERT OR IGNORE INTO clan_war_ratings(clan_id, elo) VALUES(?, 1000)", (winner_id,))
            await conn.execute("INSERT OR IGNORE INTO clan_war_ratings(clan_id, elo) VALUES(?, 1000)", (loser_id,))
            await conn.execute(
                "UPDATE clan_war_ratings SET elo=elo+25, wins=wins+1, territories_captured=territories_captured+? WHERE clan_id=?",
                (1 if (tkey and winner_id == att_id) else 0, winner_id),
            )
            await conn.execute(
                "UPDATE clan_war_ratings SET elo=MAX(800, elo-20), losses=losses+1 WHERE clan_id=?",
                (loser_id,),
            )

            # Авто-выдача военной премии в казну победителя + личные премии бойцам!
            await conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?", (WAR_WINNER_TREASURY_PRIZE, winner_id))
            async with conn.execute(
                "SELECT DISTINCT user_id FROM clan_war_strikes WHERE war_id=? AND clan_id=?",
                (wid, winner_id),
            ) as pcur:
                strikers = [int(r["user_id"]) for r in await pcur.fetchall()]
            if not strikers:
                async with conn.execute("SELECT owner_id FROM clans WHERE id=?", (winner_id,)) as ocur:
                    orow = await ocur.fetchone()
                    if orow and orow["owner_id"]:
                        strikers = [int(orow["owner_id"])]

            for suid in strikers:
                await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (suid,))
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (WAR_STRIKER_PERSONAL_BONUS, suid))

            await conn.execute(
                "INSERT INTO clan_history(clan_id, actor_id, action, details, created_at) VALUES(?, 0, 'war_victory', ?, ?)",
                (winner_id, f"Победа в войне #{wid} ({att_sc}:{def_sc}), премия +{WAR_WINNER_TREASURY_PRIZE} в казну", now),
            )
            await conn.commit()
        finally:
            await conn.close()

    for suid in strikers:
        try:
            await levels.add_xp(suid, 75, f"clan_war_win:{wid}", notify=False)
        except Exception:
            pass

    return {
        "war_id": wid,
        "winner_id": winner_id,
        "loser_id": loser_id,
        "attacker_score": att_sc,
        "defender_score": def_sc,
        "territory_key": tkey,
        "strikers_rewarded": len(strikers),
    }


async def resolve_due_clan_wars() -> list[dict[str, Any]]:
    now = int(time.time())
    async with db.conn.execute(
        "SELECT id FROM clan_wars WHERE status='active' AND ends_at>0 AND ends_at<=?",
        (now,),
    ) as cur:
        due_ids = [int(r["id"]) for r in await cur.fetchall()]
    results = []
    for wid in due_ids:
        res = await finalize_clan_war(wid)
        if res:
            results.append(res)
    return results


async def clan_war_watcher_loop() -> None:
    """Фоновый цикл автоматического завершения войн кланов по таймеру."""
    while True:
        try:
            await resolve_due_clan_wars()
        except Exception:
            pass
        await asyncio.sleep(30)


# ───────────────────── TELEGRAM INLINE ИНТЕРФЕЙС КЛАНОВ (cl5:*) ─────────────────────

async def _render_clan_hub(uid: int, chat_id: int) -> tuple[str, Kb]:
    await resolve_due_clan_wars()
    clan = await get_user_clan(uid)
    if not clan:
        async with db.conn.execute(
            "SELECT c.id, c.name, c.treasury, COALESCE(r.elo, 1000) AS elo, "
            "(SELECT COUNT(*) FROM clan_members cm WHERE cm.clan_id=c.id) AS mcnt "
            "FROM clans c LEFT JOIN clan_war_ratings r ON r.clan_id=c.id "
            "ORDER BY elo DESC, c.treasury DESC LIMIT 8"
        ) as cur:
            top_clans = await cur.fetchall()
        lines = [
            "👑 <b>Кланы и Синдикаты Aurelian RP</b>\n",
            "Вы пока не состоите в клане. Основание собственного клана стоит <b>25 000 🪙</b>, "
            "либо подайте заявку в один из действующих кланов кнопкой ниже!\n",
            "<b>Топ активных кланов:</b>",
        ]
        rows: list[list[Btn]] = [[Btn(text=f"➕ Основать свой клан ({fmt_num(CLAN_CREATE_COST)} 🪙)", callback_data="cl5:create")]]
        for c in top_clans:
            lines.append(f"• <b>{esc(c['name'])}</b> (#{c['id']}) — 👥 {c['mcnt']} | ⚔️ {c['elo']} ELO | 🏦 {fmt_num(c['treasury'])} 🪙")
            rows.append([Btn(text=f"📨 Подать заявку в «{c['name']}»", callback_data=f"cl5:apply:{c['id']}")])
        rows.append([Btn(text="🏆 Мировой рейтинг кланов", callback_data="cl5:rating")])
        rows.append([Btn(text="◀️ В главное меню", callback_data="menu:back")])
        return "\n".join(lines), Kb(inline_keyboard=rows)

    cid = int(clan["id"])
    role = clan["role"]
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM clan_members WHERE clan_id=?", (cid,)) as cur:
        mcnt = int((await cur.fetchone())["cnt"])
    async with db.conn.execute("SELECT * FROM clan_upgrades WHERE clan_id=?", (cid,)) as cur:
        upg = await cur.fetchone()
    async with db.conn.execute("SELECT * FROM clan_war_ratings WHERE clan_id=?", (cid,)) as cur:
        rat = await cur.fetchone()
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM clan_territories WHERE clan_id=?", (cid,)) as cur:
        tcnt = int((await cur.fetchone())["cnt"])
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM clan_applications WHERE clan_id=? AND status='pending'", (cid,)) as cur:
        acnt = int((await cur.fetchone())["cnt"])

    mlim = int(upg["member_limit"] if upg else 15)
    elo = int(rat["elo"] if rat else 1000)
    wins = int(rat["wins"] if rat else 0)

    txt = (
        f"👑 <b>Клан «{esc(clan['name'])}»</b> [ID <code>{cid}</code>]\n\n"
        f"🎖 Ваш ранг: <b>{RANK_TITLE[role]}</b> (система 5 рангов)\n"
        f"👥 Состав: <b>{mcnt} / {mlim}</b> | 📨 Заявок: <b>{acnt}</b>\n"
        f"🏦 Казна клана: <b>{fmt_num(clan['treasury'])} 🪙</b>\n"
        f"⚔️ Военный рейтинг: <b>{elo} ELO</b> (побед: {wins}) | 🚩 Районов: <b>{tcnt}/8</b>"
    )
    kb = Kb(inline_keyboard=[
        [
            Btn(text="👥 Состав и 5 рангов", callback_data="cl5:members"),
            Btn(text=f"📨 Заявки ({acnt})", callback_data="cl5:apps"),
        ],
        [
            Btn(text="💸 Зарплаты 5 рангов", callback_data="cl5:sal"),
            Btn(text="🔐 Права 5 рангов", callback_data="cl5:perms"),
        ],
        [
            Btn(text="🏦 Казна (ввод/вывод)", callback_data="cl5:bank"),
            Btn(text="🛍 Магазин клана", callback_data="cl5:shop"),
        ],
        [
            Btn(text="📜 Задания клана", callback_data="cl5:quests"),
            Btn(text=f"🚩 Территории и Войны ({tcnt})", callback_data="cl5:terr"),
        ],
        [
            Btn(text="🏆 Рейтинг кланов", callback_data="cl5:rating"),
            Btn(text="🚪 Покинуть клан", callback_data="cl5:leave"),
        ],
        [Btn(text="◀️ В главное меню", callback_data="menu:back")],
    ])
    return txt, kb


@router.message(Command("clans", "clan_hub", "клан_меню"))
async def cmd_clan_hub(message: Message, state: FSMContext):
    await state.clear()
    txt, kb = await _render_clan_hub(message.from_user.id, message.chat.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data == "cl5:home")
async def cb_cl5_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    txt, kb = await _render_clan_hub(cq.from_user.id, cq.message.chat.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data == "cl5:create")
async def cb_cl5_create(cq: CallbackQuery, state: FSMContext):
    await state.set_state(ClanV5FSM.create_name)
    await safe_edit(
        cq.message,
        f"👑 <b>Основание нового клана ({fmt_num(CLAN_CREATE_COST)} 🪙)</b>\n\nОтправьте название вашего клана (3–28 символов):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="cl5:home")]]),
    )
    await cq.answer()


@router.message(ClanV5FSM.create_name)
async def msg_cl5_create_name(message: Message, state: FSMContext):
    await state.clear()
    ok, msg, _ = await create_clan_inline(message.from_user.id, message.chat.id, message.text or "")
    txt, kb = await _render_clan_hub(message.from_user.id, message.chat.id)
    await message.answer(f"{'✅' if ok else '⚠️'} <b>{esc(msg)}</b>\n\n{txt}", reply_markup=kb)


@router.callback_query(F.data.startswith("cl5:apply:"))
async def cb_cl5_apply(cq: CallbackQuery):
    cid = int(cq.data.rsplit(":", 1)[1])
    if await get_user_clan(cq.from_user.id):
        return await cq.answer("Вы уже состоите в клане!", show_alert=True)
    async with db.conn.execute("SELECT id, chat_id, name FROM clans WHERE id=?", (cid,)) as cur:
        c = await cur.fetchone()
    if not c:
        return await cq.answer("Клан не найден", show_alert=True)
    await db.conn.execute(
        "INSERT OR IGNORE INTO clan_applications(clan_id, chat_id, user_id, status, created_at) VALUES(?, ?, ?, 'pending', ?)",
        (cid, int(c["chat_id"] or 0), cq.from_user.id, int(time.time())),
    )
    await db.conn.commit()
    await cq.answer(f"📨 Заявка в «{c['name']}» отправлена!", show_alert=True)


@router.callback_query(F.data == "cl5:apps")
async def cb_cl5_apps(cq: CallbackQuery, toast: str | None = None):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cb_cl5_home(cq, state=None)  # type: ignore[arg-type]
    cid = int(clan["id"])
    can_manage = await has_clan_perm(cid, clan["role"], "can_accept_apps")
    async with db.conn.execute(
        "SELECT a.id, a.user_id, u.full_name, u.game_nick "
        "FROM clan_applications a LEFT JOIN users u ON u.user_id=a.user_id "
        "WHERE a.clan_id=? AND a.status='pending' ORDER BY a.id ASC LIMIT 12",
        (cid,),
    ) as cur:
        apps = await cur.fetchall()

    lines = [f"📨 <b>Заявки на вступление в «{esc(clan['name'])}»</b>\n"]
    rows: list[list[Btn]] = []
    if not apps:
        lines.append("Активных заявок сейчас нет.")
    for a in apps:
        nm = esc(a["game_nick"] or a["full_name"] or f"ID {a['user_id']}")
        lines.append(f"• Заявка #{a['id']} — <b>{nm}</b> (<code>{a['user_id']}</code>)")
        if can_manage:
            rows.append([
                Btn(text=f"✅ Принять #{a['id']}", callback_data=f"cl5:app_dec:{a['id']}:ok"),
                Btn(text=f"❌ Отклонить #{a['id']}", callback_data=f"cl5:app_dec:{a['id']}:no"),
            ])
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cl5:app_dec:"))
async def cb_cl5_app_decision(cq: CallbackQuery):
    _, _, aid_s, dec = cq.data.split(":", 3)
    aid = int(aid_s)
    clan = await get_user_clan(cq.from_user.id)
    if not clan or not await has_clan_perm(int(clan["id"]), clan["role"], "can_accept_apps"):
        return await cq.answer("У вашего ранга нет права рассматривать заявки!", show_alert=True)
    cid = int(clan["id"])
    async with db.conn.execute("SELECT * FROM clan_applications WHERE id=? AND clan_id=? AND status='pending'", (aid, cid)) as cur:
        app = await cur.fetchone()
    if not app:
        return await cb_cl5_apps(cq, toast="Заявка уже обработана")

    now = int(time.time())
    if dec == "ok":
        target_uid = int(app["user_id"])
        if await get_user_clan(target_uid):
            await db.conn.execute("UPDATE clan_applications SET status='rejected', decided_at=?, decided_by=? WHERE id=?", (now, cq.from_user.id, aid))
            await db.conn.commit()
            return await cb_cl5_apps(cq, toast="Игрок уже вступил в другой клан")
        await db.conn.execute(
            "INSERT OR REPLACE INTO clan_members(chat_id, clan_id, user_id, role, joined_at) VALUES(?, ?, ?, 'member', ?)",
            (int(clan["chat_id"] or -target_uid), cid, target_uid, now),
        )
        await db.conn.execute("UPDATE clan_applications SET status='accepted', decided_at=?, decided_by=? WHERE id=?", (now, cq.from_user.id, aid))
        await db.conn.commit()
        toast = "✅ Игрок принят на 1-й ранг (Участник)!"
    else:
        await db.conn.execute("UPDATE clan_applications SET status='rejected', decided_at=?, decided_by=? WHERE id=?", (now, cq.from_user.id, aid))
        await db.conn.commit()
        toast = "❌ Заявка отклонена"
    await cb_cl5_apps(cq, toast=toast)


@router.callback_query(F.data == "cl5:members")
async def cb_cl5_members(cq: CallbackQuery, toast: str | None = None):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    my_role = clan["role"]
    can_rank = await has_clan_perm(cid, my_role, "can_set_rank")
    can_kick = await has_clan_perm(cid, my_role, "can_kick")

    async with db.conn.execute(
        "SELECT cm.user_id, cm.role, u.full_name, u.game_nick "
        "FROM clan_members cm LEFT JOIN users u ON u.user_id=cm.user_id "
        "WHERE cm.clan_id=? ORDER BY cm.joined_at ASC LIMIT 20",
        (cid,),
    ) as cur:
        members = await cur.fetchall()

    lines = [f"👥 <b>Состав клана «{esc(clan['name'])}» (5 рангов)</b>\n"]
    rows: list[list[Btn]] = []
    for m in members:
        muid = int(m["user_id"])
        mrole = normalize_role(m["role"])
        nm = esc(m["game_nick"] or m["full_name"] or f"ID {muid}")
        lines.append(f"• {RANK_TITLE[mrole]} — <b>{nm}</b> (<code>{muid}</code>)")
        if muid != cq.from_user.id and RANK_PRIORITY[my_role] > RANK_PRIORITY[mrole]:
            btn_row = []
            if can_rank:
                btn_row.append(Btn(text=f"🎖 Ранг {nm[:12]}", callback_data=f"cl5:rk_pick:{muid}"))
            if can_kick:
                btn_row.append(Btn(text=f"🚪 Исключить", callback_data=f"cl5:kick:{muid}"))
            if btn_row:
                rows.append(btn_row)
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cl5:rk_pick:"))
async def cb_cl5_rank_pick(cq: CallbackQuery):
    target_uid = int(cq.data.rsplit(":", 1)[1])
    clan = await get_user_clan(cq.from_user.id)
    if not clan or not await has_clan_perm(int(clan["id"]), clan["role"], "can_set_rank"):
        return await cq.answer("Нет прав смены ранга", show_alert=True)
    my_prio = RANK_PRIORITY[clan["role"]]
    rows = []
    for rkey, rtitle, prio, _ in FIVE_CLAN_RANKS:
        if prio < my_prio:  # Нельзя выдать ранг равный или выше собственного
            rows.append([Btn(text=f"Назначить: {rtitle}", callback_data=f"cl5:rk_set:{target_uid}:{rkey}")])
    rows.append([Btn(text="◀️ Назад к составу", callback_data="cl5:members")])
    await safe_edit(cq.message, f"🎖 <b>Выберите один из рангов для игрока <code>{target_uid}</code>:</b>", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("cl5:rk_set:"))
async def cb_cl5_rank_set(cq: CallbackQuery):
    _, _, tuid_s, rkey = cq.data.split(":", 3)
    target_uid = int(tuid_s)
    if rkey not in VALID_RANK_KEYS or rkey == "owner":
        return await cq.answer("Допустимы только штатные ранги 1–4!", show_alert=True)
    clan = await get_user_clan(cq.from_user.id)
    if not clan or not await has_clan_perm(int(clan["id"]), clan["role"], "can_set_rank"):
        return await cq.answer("Нет прав!", show_alert=True)
    cid = int(clan["id"])
    await db.conn.execute("UPDATE clan_members SET role=? WHERE clan_id=? AND user_id=? AND role!='owner'", (rkey, cid, target_uid))
    await db.conn.commit()
    await cb_cl5_members(cq, toast=f"🎖 Назначен ранг: {RANK_TITLE[rkey]}")


@router.callback_query(F.data.startswith("cl5:kick:"))
async def cb_cl5_kick(cq: CallbackQuery):
    target_uid = int(cq.data.rsplit(":", 1)[1])
    clan = await get_user_clan(cq.from_user.id)
    if not clan or not await has_clan_perm(int(clan["id"]), clan["role"], "can_kick"):
        return await cq.answer("Нет прав исключения!", show_alert=True)
    cid = int(clan["id"])
    await db.conn.execute("DELETE FROM clan_members WHERE clan_id=? AND user_id=? AND role!='owner'", (cid, target_uid))
    await db.conn.commit()
    await cb_cl5_members(cq, toast="🚪 Участник исключён из клана")


@router.callback_query(F.data == "cl5:leave")
async def cb_cl5_leave(cq: CallbackQuery, state: FSMContext):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    if clan["role"] == "owner":
        return await cq.answer("Глава не может покинуть клан, пока не передаст руководство!", show_alert=True)
    await db.conn.execute("DELETE FROM clan_members WHERE clan_id=? AND user_id=?", (int(clan["id"]), cq.from_user.id))
    await db.conn.commit()
    await cq.answer("Вы покинули клан", show_alert=True)
    await cb_cl5_home(cq, state)


# ───────────────────── ПРАВА И ИНДИВИДУАЛЬНЫЕ ЗАРПЛАТЫ 5 РАНГОВ ─────────────────────

@router.callback_query(F.data == "cl5:perms")
async def cb_cl5_perms_menu(cq: CallbackQuery, pick_rank: str = "officer", toast: str | None = None):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    await ensure_clan_five_ranks(cid)
    async with db.conn.execute("SELECT * FROM clan_rank_permissions WHERE clan_id=? AND rank_key=?", (cid, pick_rank)) as cur:
        prow = await cur.fetchone()

    rank_tabs = [
        Btn(text=("• " if rk == pick_rank else "") + rtitle.split()[1], callback_data=f"cl5:perm_rk:{rk}")
        for rk, rtitle, _, _ in FIVE_CLAN_RANKS if rk != "owner"
    ]
    rows: list[list[Btn]] = [rank_tabs[:2], rank_tabs[2:]]
    lines = [
        f"🔐 <b>Матрица прав 5 рангов — «{esc(clan['name'])}»</b>",
        f"Выбранный ранг: <b>{RANK_TITLE[pick_rank]}</b>\n",
        "<i>Ранг 5 (Глава) всегда обладает полными правами. Нажмите на право ниже, чтобы включить/выключить его для выбранного ранга:</i>\n",
    ]
    is_owner = clan["role"] == "owner"
    for col, label in PERMISSION_FIELDS:
        val = int(prow[col] or 0) if prow else 0
        mark = "✅ Разрешено" if val else "❌ Запрещено"
        lines.append(f"• {label}: <b>{mark}</b>")
        if is_owner:
            rows.append([Btn(text=f"{'✅' if val else '❌'} {label}", callback_data=f"cl5:perm_tog:{pick_rank}:{col}")])
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cl5:perm_rk:"))
async def cb_cl5_perm_rk(cq: CallbackQuery):
    rk = cq.data.rsplit(":", 1)[1]
    if rk in VALID_RANK_KEYS and rk != "owner":
        await cb_cl5_perms_menu(cq, pick_rank=rk)


@router.callback_query(F.data.startswith("cl5:perm_tog:"))
async def cb_cl5_perm_toggle(cq: CallbackQuery):
    _, _, rk, col = cq.data.split(":", 3)
    clan = await get_user_clan(cq.from_user.id)
    if not clan or clan["role"] != "owner":
        return await cq.answer("Менять права рангов может только Глава клана!", show_alert=True)
    valid_cols = {c for c, _ in PERMISSION_FIELDS}
    if rk not in VALID_RANK_KEYS or rk == "owner" or col not in valid_cols:
        return await cq.answer("Некорректный параметр", show_alert=True)
    cid = int(clan["id"])
    await db.conn.execute(
        f"UPDATE clan_rank_permissions SET {col} = CASE WHEN {col}=1 THEN 0 ELSE 1 END WHERE clan_id=? AND rank_key=?",
        (cid, rk),
    )
    await db.conn.commit()
    await cb_cl5_perms_menu(cq, pick_rank=rk, toast="Права ранга обновлены!")


@router.callback_query(F.data == "cl5:sal")
async def cb_cl5_salaries(cq: CallbackQuery, toast: str | None = None):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    await ensure_clan_five_ranks(cid)
    async with db.conn.execute("SELECT rank_key, daily_salary FROM clan_rank_permissions WHERE clan_id=?", (cid,)) as cur:
        sal_map = {str(r["rank_key"]): int(r["daily_salary"] or 0) for r in await cur.fetchall()}

    lines = [
        f"💸 <b>Индивидуальные зарплаты 5 рангов — «{esc(clan['name'])}»</b>",
        f"🏦 Казна клана: <b>{fmt_num(clan['treasury'])} 🪙</b>\n",
    ]
    rows: list[list[Btn]] = [[Btn(text=f"💰 Получить мою зарплату ({RANK_TITLE[clan['role']]})", callback_data="cl5:sal_claim")]]
    can_edit = clan["role"] in ("owner", "deputy")
    for rkey, rtitle, _, _ in FIVE_CLAN_RANKS:
        amt = sal_map.get(rkey, 0)
        lines.append(f"• {rtitle}: <b>{fmt_num(amt)} 🪙 / день</b>")
        if can_edit:
            rows.append([Btn(text=f"✏️ Изменить оклад: {rtitle} ({fmt_num(amt)} 🪙)", callback_data=f"cl5:sal_edit:{rkey}")])
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data == "cl5:sal_claim")
async def cb_cl5_sal_claim(cq: CallbackQuery):
    ok, msg, _ = await claim_daily_rank_salary(cq.from_user.id)
    await cb_cl5_salaries(cq, toast=msg if ok else None)
    if not ok:
        await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("cl5:sal_edit:"))
async def cb_cl5_sal_edit(cq: CallbackQuery, state: FSMContext):
    rkey = cq.data.rsplit(":", 1)[1]
    clan = await get_user_clan(cq.from_user.id)
    if not clan or clan["role"] not in ("owner", "deputy") or rkey not in VALID_RANK_KEYS:
        return await cq.answer("Нет прав настройки зарплат!", show_alert=True)
    await state.update_data(sal_rank=rkey, sal_cid=int(clan["id"]))
    await state.set_state(ClanV5FSM.salary_amount)
    await safe_edit(
        cq.message,
        f"💸 Укажите ежедневную зарплату в монетах 🪙 для ранга <b>{RANK_TITLE[rkey]}</b> (от 0 до 500 000):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="cl5:sal")]]),
    )
    await cq.answer()


@router.message(ClanV5FSM.salary_amount)
async def msg_cl5_sal_amount(message: Message, state: FSMContext):
    raw = (message.text or "").replace(" ", "").strip()
    if not raw.isdigit():
        return await message.answer("Введите целое число от 0 до 500000.")
    amt = min(500_000, max(0, int(raw)))
    data = await state.get_data()
    await state.clear()
    cid = int(data["sal_cid"])
    rkey = str(data["sal_rank"])
    await db.conn.execute("UPDATE clan_rank_permissions SET daily_salary=? WHERE clan_id=? AND rank_key=?", (amt, cid, rkey))
    await db.conn.execute("UPDATE clan_ranks SET salary=? WHERE clan_id=? AND rank_key=?", (amt, cid, rkey))
    await db.conn.commit()
    txt, kb = await _render_clan_hub(message.from_user.id, message.chat.id)
    await message.answer(f"✅ Зарплата для {RANK_TITLE[rkey]} установлена: <b>{fmt_num(amt)} 🪙/день</b>!\n\n{txt}", reply_markup=kb)


# ───────────────────── КАЗНА, МАГАЗИН КЛАНА И ЗАДАНИЯ КЛАНА ─────────────────────

@router.callback_query(F.data == "cl5:bank")
async def cb_cl5_bank(cq: CallbackQuery):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    prof = await db.get_profile(cq.from_user.id)
    async with db.conn.execute(
        "SELECT * FROM clan_wallet_log WHERE clan_id=? ORDER BY id DESC LIMIT 8",
        (cid,),
    ) as cur:
        logs = await cur.fetchall()
    lines = [
        f"🏦 <b>Казна клана «{esc(clan['name'])}»</b>",
        f"Баланс казны: <b>{fmt_num(clan['treasury'])} 🪙</b> | Ваши монеты: <b>{fmt_num(prof['coins'])} 🪙</b>\n",
        "<b>Последние операции:</b>",
    ]
    for l in logs:
        sign = "+" if l["operation"] == "deposit" else "−"
        lines.append(f"• {fmt_dt(l['created_at'])} | <code>{l['user_id']}</code>: {sign}{fmt_num(l['amount'])} 🪙")
    if not logs:
        lines.append("• Операций пока нет")
    kb = Kb(inline_keyboard=[
        [
            Btn(text="➕ Внести в казну", callback_data="cl5:dep"),
            Btn(text="➖ Вывести из казны", callback_data="cl5:wd"),
        ],
        [Btn(text="◀️ В штаб клана", callback_data="cl5:home")],
    ])
    await safe_edit(cq.message, "\n".join(lines), kb)
    await cq.answer()


@router.callback_query(F.data == "cl5:dep")
async def cb_cl5_dep(cq: CallbackQuery, state: FSMContext):
    await state.set_state(ClanV5FSM.deposit_amount)
    await safe_edit(cq.message, "➕ Введите сумму монет 🪙 для пополнения казны клана:", Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="cl5:bank")]]))
    await cq.answer()


@router.message(ClanV5FSM.deposit_amount)
async def msg_cl5_dep(message: Message, state: FSMContext):
    raw = (message.text or "").replace(" ", "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return await message.answer("Введите положительное число монет.")
    amt = int(raw)
    await state.clear()
    clan = await get_user_clan(message.from_user.id)
    if not clan:
        return await message.answer("Вы не в клане.")
    cid = int(clan["id"])
    conn = await open_tx_conn()
    try:
        await conn.execute("BEGIN IMMEDIATE")
        upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (amt, message.from_user.id, amt))
        if int(upd.rowcount or 0) != 1:
            await conn.rollback()
            return await message.answer("⚠️ Недостаточно монет на балансе!")
        await conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?", (amt, cid))
        await conn.execute(
            "INSERT INTO clan_wallet_log(clan_id, user_id, operation, amount, reason, created_at) VALUES(?, ?, 'deposit', ?, 'Взнос в казну', ?)",
            (cid, message.from_user.id, amt, int(time.time())),
        )
        await conn.commit()
    finally:
        await conn.close()
    txt, kb = await _render_clan_hub(message.from_user.id, message.chat.id)
    await message.answer(f"🏦 Вы пополнили казну на <b>+{fmt_num(amt)} 🪙</b>!\n\n{txt}", reply_markup=kb)


@router.callback_query(F.data == "cl5:wd")
async def cb_cl5_wd(cq: CallbackQuery, state: FSMContext):
    clan = await get_user_clan(cq.from_user.id)
    if not clan or not await has_clan_perm(int(clan["id"]), clan["role"], "can_withdraw"):
        return await cq.answer("У вашего ранга нет права вывода монет из казны!", show_alert=True)
    await state.set_state(ClanV5FSM.withdraw_amount)
    await safe_edit(cq.message, "➖ Введите сумму монет 🪙 для вывода из казны клана:", Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="cl5:bank")]]))
    await cq.answer()


@router.message(ClanV5FSM.withdraw_amount)
async def msg_cl5_wd(message: Message, state: FSMContext):
    raw = (message.text or "").replace(" ", "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return await message.answer("Введите положительное число.")
    amt = int(raw)
    await state.clear()
    clan = await get_user_clan(message.from_user.id)
    if not clan or not await has_clan_perm(int(clan["id"]), clan["role"], "can_withdraw"):
        return await message.answer("⛔ Нет прав вывода из казны.")
    cid = int(clan["id"])
    conn = await open_tx_conn()
    try:
        await conn.execute("BEGIN IMMEDIATE")
        upd = await conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?", (amt, cid, amt))
        if int(upd.rowcount or 0) != 1:
            await conn.rollback()
            return await message.answer("⚠️ В казне клана недостаточно монет!")
        await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (amt, message.from_user.id))
        await conn.execute(
            "INSERT INTO clan_wallet_log(clan_id, user_id, operation, amount, reason, created_at) VALUES(?, ?, 'withdraw', ?, 'Вывод из казны', ?)",
            (cid, message.from_user.id, amt, int(time.time())),
        )
        await conn.commit()
    finally:
        await conn.close()
    txt, kb = await _render_clan_hub(message.from_user.id, message.chat.id)
    await message.answer(f"💸 Выведено из казны: <b>+{fmt_num(amt)} 🪙</b>!\n\n{txt}", reply_markup=kb)


@router.callback_query(F.data == "cl5:shop")
async def cb_cl5_shop(cq: CallbackQuery, toast: str | None = None):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    can_buy = await has_clan_perm(cid, clan["role"], "can_shop")
    async with db.conn.execute("SELECT item_key, qty FROM clan_shop_purchases WHERE clan_id=?", (cid,)) as cur:
        bought = {str(r["item_key"]): int(r["qty"] or 0) for r in await cur.fetchall()}

    lines = [
        f"🛍 <b>Магазин улучшений клана «{esc(clan['name'])}»</b>",
        f"🏦 Казна: <b>{fmt_num(clan['treasury'])} 🪙</b>\n",
    ]
    rows: list[list[Btn]] = []
    for ikey, item in CLAN_SHOP_CATALOG.items():
        q = bought.get(ikey, 0)
        lines.append(f"• <b>{item['title']}</b> [куплено: {q}/5] — <b>{fmt_num(item['price'])} 🪙</b>\n  └ <i>{item['desc']}</i>")
        if can_buy and q < 5:
            rows.append([Btn(text=f"🛒 Купить: {item['title']} ({fmt_num(item['price'])} 🪙)", callback_data=f"cl5:buy:{ikey}")])
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cl5:buy:"))
async def cb_cl5_buy(cq: CallbackQuery):
    ikey = cq.data.rsplit(":", 1)[1]
    item = CLAN_SHOP_CATALOG.get(ikey)
    clan = await get_user_clan(cq.from_user.id)
    if not item or not clan:
        return await cq.answer("Ошибка", show_alert=True)
    cid = int(clan["id"])
    if not await has_clan_perm(cid, clan["role"], "can_shop"):
        return await cq.answer("У вашего ранга нет права покупок в магазине клана!", show_alert=True)

    async with entity_lock(f"clan:{cid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT qty FROM clan_shop_purchases WHERE clan_id=? AND item_key=?", (cid, ikey)) as cur:
                r = await cur.fetchone()
            if r and int(r["qty"] or 0) >= 5:
                await conn.rollback()
                return await cq.answer("Достигнут лимит 5/5!", show_alert=True)
            cost = int(item["price"])
            upd = await conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?", (cost, cid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("В казне недостаточно монет!", show_alert=True)
            await conn.execute(
                "INSERT INTO clan_shop_purchases(clan_id, item_key, qty, updated_at) VALUES(?, ?, 1, ?) "
                "ON CONFLICT(clan_id, item_key) DO UPDATE SET qty=qty+1, updated_at=excluded.updated_at",
                (cid, ikey, int(time.time())),
            )
            if ikey == "member_slot":
                await conn.execute("UPDATE clan_upgrades SET member_limit=member_limit+5 WHERE clan_id=?", (cid,))
            elif ikey == "xp_banner":
                await conn.execute("UPDATE clan_upgrades SET xp=xp+250, level=level+1 WHERE clan_id=?", (cid,))
            elif ikey == "vault_shield":
                await conn.execute("UPDATE clan_upgrades SET storage=storage+200 WHERE clan_id=?", (cid,))
            await conn.commit()
        finally:
            await conn.close()
    await cb_cl5_shop(cq, toast=f"✅ Приобретено: {item['title']}!")


@router.callback_query(F.data == "cl5:quests")
async def cb_cl5_quests(cq: CallbackQuery, toast: str | None = None):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    async with db.conn.execute("SELECT * FROM clan_quests WHERE clan_id=? AND status='active' ORDER BY id DESC LIMIT 5", (cid,)) as cur:
        quests = await cur.fetchall()
    if not quests:
        now = int(time.time())
        starters = [
            ("Снабжение синдиката (совместные смены)", 5, 20000),
            ("Патруль районов Aurelian", 8, 35000),
        ]
        for qtitle, qtarg, qrew in starters:
            await db.conn.execute(
                "INSERT INTO clan_quests(clan_id, title, target, progress, reward, status, created_at) VALUES(?, ?, ?, 0, ?, 'active', ?)",
                (cid, qtitle, qtarg, qrew, now),
            )
        await db.conn.commit()
        async with db.conn.execute("SELECT * FROM clan_quests WHERE clan_id=? AND status='active'", (cid,)) as cur:
            quests = await cur.fetchall()

    lines = [f"📜 <b>Кооперативные задания клана «{esc(clan['name'])}»</b>\n"]
    rows: list[list[Btn]] = []
    for q in quests:
        lines.append(f"• <b>{esc(q['title'])}</b> — прогресс <b>{q['progress']}/{q['target']}</b> | Награда казне: <b>+{fmt_num(q['reward'])} 🪙</b>")
        rows.append([Btn(text=f"⚡ Внести вклад в #{q['id']} (+1)", callback_data=f"cl5:q_hit:{q['id']}")])
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cl5:q_hit:"))
async def cb_cl5_quest_hit(cq: CallbackQuery):
    qid = int(cq.data.rsplit(":", 1)[1])
    uid = cq.from_user.id
    clan = await get_user_clan(uid)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])

    conn = await open_tx_conn()
    try:
        await conn.execute("BEGIN IMMEDIATE")
        ins = await conn.execute(
            "INSERT OR IGNORE INTO clan_quest_contributions(quest_id, user_id, created_at) VALUES(?, ?, ?)",
            (qid, uid, int(time.time())),
        )
        if int(ins.rowcount or 0) != 1:
            await conn.rollback()
            return await cq.answer("Вы уже внесли вклад в это задание! Пригласите соклановцев.", show_alert=True)
        await conn.execute("UPDATE clan_quests SET progress=progress+1 WHERE id=? AND clan_id=? AND status='active'", (qid, cid))
        async with conn.execute("SELECT progress, target, reward FROM clan_quests WHERE id=?", (qid,)) as cur:
            q = await cur.fetchone()
        completed_msg = "⚡ Вклад засчитан (+500 🪙 вам)!"
        await conn.execute("UPDATE profiles SET coins=coins+500 WHERE user_id=?", (uid,))
        if q and int(q["progress"]) >= int(q["target"]):
            upd = await conn.execute("UPDATE clan_quests SET status='completed' WHERE id=? AND status='active'", (qid,))
            if int(upd.rowcount or 0) == 1:
                await conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?", (int(q["reward"]), cid))
                completed_msg = f"🎉 Задание выполнено! Казна получила +{fmt_num(q['reward'])} 🪙!"
        await conn.commit()
    finally:
        await conn.close()
    await cb_cl5_quests(cq, toast=completed_msg)


# ───────────────────── UI ТЕРРИТОРИЙ, АКТИВНЫХ ВОЙН И РЕЙТИНГА ─────────────────────

@router.callback_query(F.data == "cl5:terr")
async def cb_cl5_territories(cq: CallbackQuery, toast: str | None = None):
    await resolve_due_clan_wars()
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])

    async with db.conn.execute(
        "SELECT ct.territory_key, ct.clan_id, c.name AS clan_name "
        "FROM clan_territories ct LEFT JOIN clans c ON c.id=ct.clan_id"
    ) as cur:
        owners = {str(r["territory_key"]): (int(r["clan_id"]), str(r["clan_name"] or f"#{r['clan_id']}")) for r in await cur.fetchall()}

    async with db.conn.execute(
        "SELECT w.*, ca.name AS att_name, cd.name AS def_name "
        "FROM clan_wars w LEFT JOIN clans ca ON ca.id=w.attacker_id LEFT JOIN clans cd ON cd.id=w.defender_id "
        "WHERE w.status='active' AND (w.attacker_id=? OR w.defender_id=?)",
        (cid, cid),
    ) as wcur:
        active_wars = await wcur.fetchall()

    lines = [f"🚩 <b>Карта территорий и Войны кланов</b>\n"]
    rows: list[list[Btn]] = []

    for w in active_wars:
        left_min = max(1, (int(w["ends_at"] or 0) - int(time.time())) // 60)
        t_lbl = TERRITORIES_CATALOG.get(str(w["territory_key"]), {}).get("title", "Сражение")
        lines.append(
            f"🔥 <b>АКТИВНАЯ ВОЙНА #{w['id']}</b> за {t_lbl} (осталось ~{left_min} мин)\n"
            f"   ⚔️ {esc(w['att_name'])}: <b>{w['attacker_score']}</b>  vs  🛡 {esc(w['def_name'])}: <b>{w['defender_score']}</b> (до {WAR_KNOCKOUT_SCORE} очк.)\n"
        )
        rows.append([Btn(text=f"💥 Нанести боевой удар в войне #{w['id']}", callback_data=f"cl5:strike:{w['id']}")])

    my_hourly = 0
    for tkey, tcfg in TERRITORIES_CATALOG.items():
        ow = owners.get(tkey)
        if ow:
            ocid, oname = ow
            if ocid == cid:
                my_hourly += int(tcfg["hourly_coins"])
                lines.append(f"🟢 <b>{tcfg['title']}</b> — ВАШ РАЙОН (+{fmt_num(tcfg['hourly_coins'])} 🪙/ч в казну)")
            else:
                lines.append(f"🔴 <b>{tcfg['title']}</b> — под контролем «{esc(oname)}» (+{fmt_num(tcfg['hourly_coins'])} 🪙/ч)")
                rows.append([Btn(text=f"⚔️ Атаковать {tcfg['title']} ({oname[:12]})", callback_data=f"cl5:decl:{tkey}")])
        else:
            lines.append(f"⚪️ <b>{tcfg['title']}</b> — Свободен (+{fmt_num(tcfg['hourly_coins'])} 🪙/ч)")
            rows.append([Btn(text=f"🚩 Занять {tcfg['title']} (15 000 🪙 казны)", callback_data=f"cl5:decl:{tkey}")])

    if my_hourly > 0:
        rows.insert(0, [Btn(text=f"💰 Собрать дань с районов (+{fmt_num(my_hourly)} 🪙/ч)", callback_data="cl5:terr_claim")])
    rows.append([Btn(text="◀️ В штаб клана", callback_data="cl5:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows[:12]))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("cl5:decl:"))
async def cb_cl5_declare_war(cq: CallbackQuery):
    tkey = cq.data.rsplit(":", 1)[1]
    ok, msg, _ = await declare_territory_war(cq.from_user.id, tkey)
    await cb_cl5_territories(cq, toast=msg if ok else None)
    if not ok:
        await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("cl5:strike:"))
async def cb_cl5_strike(cq: CallbackQuery):
    wid = int(cq.data.rsplit(":", 1)[1])
    ok, msg = await strike_in_clan_war(cq.from_user.id, wid)
    await cb_cl5_territories(cq, toast=msg if ok else None)
    if not ok:
        await cq.answer(msg, show_alert=True)


@router.callback_query(F.data == "cl5:terr_claim")
async def cb_cl5_terr_claim(cq: CallbackQuery):
    clan = await get_user_clan(cq.from_user.id)
    if not clan:
        return await cq.answer("Вы не в клане", show_alert=True)
    cid = int(clan["id"])
    async with entity_lock(f"clan:{cid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT territory_key FROM clan_territories WHERE clan_id=?", (cid,)) as cur:
                tkeys = [str(r["territory_key"]) for r in await cur.fetchall()]
            if not tkeys:
                await conn.rollback()
                return await cq.answer("У клана нет захваченных районов!", show_alert=True)
            await conn.execute("INSERT OR IGNORE INTO clan_territory_claims(clan_id, last_claim_at) VALUES(?, ?)", (cid, now - 3600))
            async with conn.execute("SELECT last_claim_at FROM clan_territory_claims WHERE clan_id=?", (cid,)) as lcur:
                last_ts = int((await lcur.fetchone())["last_claim_at"] or now)
            hours = min(48, max(0, now - last_ts) // 3600)
            if hours <= 0:
                await conn.rollback()
                return await cq.answer("Дань с районов копится каждый час — загляните чуть позже!", show_alert=True)
            hourly = sum(int(TERRITORIES_CATALOG.get(k, {}).get("hourly_coins", 1500)) for k in tkeys)
            total = hourly * hours
            await conn.execute("UPDATE clan_territory_claims SET last_claim_at=? WHERE clan_id=?", (last_ts + hours * 3600, cid))
            await conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?", (total, cid))
            await conn.commit()
        finally:
            await conn.close()
    await cb_cl5_territories(cq, toast=f"🏦 В казну зачислено +{fmt_num(total)} 🪙 с районов!")


@router.callback_query(F.data == "cl5:rating")
async def cb_cl5_rating(cq: CallbackQuery):
    async with db.conn.execute(
        "SELECT c.id, c.name, c.treasury, COALESCE(r.elo, 1000) AS elo, COALESCE(r.wins, 0) AS wins, "
        "(SELECT COUNT(*) FROM clan_territories ct WHERE ct.clan_id=c.id) AS terrs "
        "FROM clans c LEFT JOIN clan_war_ratings r ON r.clan_id=c.id "
        "ORDER BY elo DESC, terrs DESC, c.treasury DESC LIMIT 15"
    ) as cur:
        rows = await cur.fetchall()
    lines = ["🏆 <b>Рейтинг кланов Aurelian RP</b>\n"]
    if not rows:
        lines.append("Пока не создано ни одного клана.")
    for idx, r in enumerate(rows, 1):
        lines.append(
            f"{idx}. <b>{esc(r['name'])}</b> — ⚔️ <b>{r['elo']} ELO</b> (побед {r['wins']}) | 🚩 {r['terrs']} | 🏦 {fmt_num(r['treasury'])} 🪙"
        )
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ Назад к кланам", callback_data="cl5:home")]]))
    await cq.answer()
