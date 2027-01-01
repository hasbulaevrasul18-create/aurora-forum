"""Раздел 1 (Экономика: бизнесы, расходы, история дохода, дома с рейтингом и пассивным
доходом, тюнинг и коллекции машин) и Раздел 2 (Маркетплейс с комиссией, сохранением
всех улучшений/тюнинга, защитой от двойной покупки и интерактивными P2P-сделками).
"""
from __future__ import annotations

import json
import time
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

import config
import handlers_economy as legacy_eco
from aurelian_core import add_gems, entity_lock, get_gems, kv_get, kv_set, open_tx_conn, user_lock
from cases_data import ITEMS as CASE_ITEMS_CATALOG
from db import db
from utils import esc, fmt_dt, fmt_num, safe_edit
from vip_system import is_vip, shop_price

router = Router(name="aurelian_economy")

# ───────────────────── БАЗОВЫЕ КАТАЛОГИ (переопределяются из БД) ─────────────────────

BASE_BUSINESSES: dict[str, dict[str, Any]] = {
    "coffee": {"name": "☕ Кофейня Aurelian", "price": 15000, "income": 450, "expenses": 70, "max": 5},
    "carwash": {"name": "🚗 Детейлинг-центр", "price": 35000, "income": 1100, "expenses": 180, "max": 5},
    "shop": {"name": "🏪 Супермаркет 24/7", "price": 90000, "income": 3200, "expenses": 520, "max": 5},
    "club": {"name": "🎉 Ночной клуб Mirage", "price": 250000, "income": 10000, "expenses": 1600, "max": 5},
    "casino": {"name": "🎰 Гранд-Казино Aurelian", "price": 750000, "income": 32000, "expenses": 5000, "max": 5},
    "it_park": {"name": "💻 IT-Корпорация Layero", "price": 1500000, "income": 68000, "expenses": 10500, "max": 5},
}

BASE_HOUSES: dict[str, dict[str, Any]] = {
    "flat": {"name": "🏢 Премиум-квартира", "price": 50000, "base_rent": 180, "base_prestige": 100},
    "penthouse": {"name": "🌆 Пентхаус в Сити", "price": 140000, "base_rent": 520, "base_prestige": 260},
    "villa": {"name": "🏡 Прибрежная вилла", "price": 250000, "base_rent": 950, "base_prestige": 480},
    "mansion": {"name": "🏰 Резиденция Магната", "price": 1000000, "base_rent": 4200, "base_prestige": 1500},
    "island": {"name": "🏝 Частный остров Aurelian", "price": 2800000, "base_rent": 12500, "base_prestige": 4200},
}

HOUSE_MODULES: dict[str, dict[str, Any]] = {
    "garage_lvl": {"name": "🚘 Гаражный комплекс", "base_cost": 12000, "rent_add": 90, "prestige_add": 45},
    "security_lvl": {"name": "🛡 Охрана и ПВО", "base_cost": 15000, "rent_add": 110, "prestige_add": 60},
    "vault_lvl": {"name": "🔐 Банковское хранилище", "base_cost": 20000, "rent_add": 160, "prestige_add": 80},
    "interior_lvl": {"name": "🖼 Авторский интерьер", "base_cost": 18000, "rent_add": 140, "prestige_add": 95},
    "solar_lvl": {"name": "☀️ Солнечная станция", "base_cost": 25000, "rent_add": 260, "prestige_add": 70},
    "guest_lvl": {"name": "🏨 Гостевое крыло (аренда)", "base_cost": 30000, "rent_add": 340, "prestige_add": 110},
}

BASE_CARS: dict[str, dict[str, Any]] = {
    "sedan": {"name": "🚘 Бизнес-седан", "price": 45000, "base_power": 190},
    "coupe": {"name": "🏎 Спортивное купе", "price": 78000, "base_power": 260},
    "sport": {"name": "🏎 Спорткар GT", "price": 120000, "base_power": 340},
    "suv": {"name": "🚙 Бронированный SUV", "price": 220000, "base_power": 390},
    "super": {"name": "🚀 Суперкар Aurelian V12", "price": 800000, "base_power": 620},
    "hyper": {"name": "⚡ Гиперкар Империал", "price": 1950000, "base_power": 980},
}

CAR_TUNE_PARTS: dict[str, dict[str, Any]] = {
    "engine_lvl": {"name": "⚙️ Двигатель Stage", "base_cost": 10000, "power_add": 35},
    "turbo_lvl": {"name": "🌪 Би-Турбо наддув", "base_cost": 14000, "power_add": 50},
    "suspension_lvl": {"name": "🛞 Пневмоподвеска", "base_cost": 8000, "power_add": 20},
    "armor_lvl": {"name": "🛡 Кевларовая броня", "base_cost": 16000, "power_add": 25},
    "nitro_lvl": {"name": "🔥 Закись азота N2O", "base_cost": 12000, "power_add": 40},
    "insurance_lvl": {"name": "📄 КАСКО Премиум", "base_cost": 9000, "power_add": 15},
}

CAR_COLLECTIONS: dict[str, dict[str, Any]] = {
    "city_fleet": {
        "title": "🏙 Городской поток",
        "cars": ("sedan", "coupe"),
        "reward_coins": 12000,
        "income_bonus_pct": 3,
        "title_unlock": "",
    },
    "exec_fleet": {
        "title": "💼 Кортеж Предпринимателя",
        "cars": ("sport", "suv"),
        "reward_coins": 35000,
        "income_bonus_pct": 5,
        "title_unlock": "",
    },
    "imperial_fleet": {
        "title": "👑 Гараж Императора Aurelian",
        "cars": ("sport", "super", "hyper"),
        "reward_coins": 150000,
        "income_bonus_pct": 10,
        "title_unlock": "🏎 Автомагнат Aurelian",
    },
}


class MarketDealFSM(StatesGroup):
    market_price = State()
    deal_partner_id = State()
    deal_coins_input = State()
    deal_gems_input = State()


async def get_catalogs() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    biz = {k: dict(v) for k, v in BASE_BUSINESSES.items()}
    houses = {k: dict(v) for k, v in BASE_HOUSES.items()}
    cars = {k: dict(v) for k, v in BASE_CARS.items()}

    # Подмешиваем новые бизнесы из общего каталога, который заполняют
    # final_systems.py и complete_systems.py. Раньше /empire видел только
    # BASE_BUSINESSES, поэтому новые записи из economy_catalog не попадали
    # в меню покупки и не имели тарифа для начисления дохода.
    async with db.conn.execute(
        "SELECT key, name, price, stats, active FROM economy_catalog "
        "WHERE kind='business' ORDER BY price, key"
    ) as cur:
        catalog_businesses = await cur.fetchall()
    for r in catalog_businesses:
        ekey = str(r["key"] or "")
        # Для существующих ключей сохраняем уже используемый каталог BASE_BUSINESSES.
        if not ekey or ekey in biz:
            continue
        if int(r["active"] if r["active"] is not None else 1) == 0:
            continue
        try:
            stats = json.loads(r["stats"] or "{}")
        except (TypeError, ValueError):
            stats = {}
        if not isinstance(stats, dict):
            stats = {}
        try:
            income = max(1, int(stats.get("income", 1000)))
        except (TypeError, ValueError):
            income = 1000
        try:
            expenses = max(0, int(stats.get("expenses", 0)))
        except (TypeError, ValueError):
            expenses = 0
        try:
            max_level = max(1, int(stats.get("max_level", 5)))
        except (TypeError, ValueError):
            max_level = 5
        try:
            price = max(1, int(r["price"] if r["price"] is not None else 50000))
        except (TypeError, ValueError):
            price = 50000
        biz[ekey] = {
            "name": str(r["name"] or ekey),
            "price": price,
            "income": income,
            "expenses": expenses,
            "max": max_level,
        }

    async with db.conn.execute("SELECT * FROM economy_admin_overrides") as cur:
        rows = await cur.fetchall()
    for r in rows:
        etype = str(r["entity_type"])
        ekey = str(r["entity_key"])
        if int(r["enabled"] if r["enabled"] is not None else 1) == 0:
            if etype == "business":
                biz.pop(ekey, None)
            elif etype == "house":
                houses.pop(ekey, None)
            elif etype == "car":
                cars.pop(ekey, None)
            continue
        target = biz if etype == "business" else (houses if etype == "house" else cars)
        entry = target.setdefault(ekey, {"name": r["title"] or ekey, "price": 50000})
        if r["title"]:
            entry["name"] = str(r["title"])
        if r["price"] is not None:
            entry["price"] = max(1, int(r["price"]))
        if etype == "business":
            if r["income"] is not None:
                entry["income"] = max(1, int(r["income"]))
            if r["expenses"] is not None:
                entry["expenses"] = max(0, int(r["expenses"]))
            if r["max_level"] is not None:
                entry["max"] = max(1, int(r["max_level"]))
            entry.setdefault("income", 1000)
            entry.setdefault("expenses", 150)
            entry.setdefault("max", 5)
        elif etype == "house":
            if r["income"] is not None:
                entry["base_rent"] = max(0, int(r["income"]))
            entry.setdefault("base_rent", 200)
            entry.setdefault("base_prestige", 150)
        elif etype == "car":
            if r["income"] is not None:
                entry["base_power"] = max(50, int(r["income"]))
            entry.setdefault("base_power", 200)

    # Синхронизируем legacy-словари handlers_economy с актуальным каталогом,
    # включая удаление отключённых записей при повторном обновлении каталога.
    legacy_eco.BUSINESSES.clear()
    legacy_eco.HOUSES.clear()
    legacy_eco.CARS.clear()
    for k, v in biz.items():
        legacy_eco.BUSINESSES[k] = {"name": v["name"], "price": v["price"], "income": v["income"], "max": v["max"]}
    for k, v in houses.items():
        legacy_eco.HOUSES[k] = {"name": v["name"], "price": v["price"]}
    for k, v in cars.items():
        legacy_eco.CARS[k] = {"name": v["name"], "price": v["price"]}

    return biz, houses, cars


async def get_car_collection_bonus_pct(user_id: int, conn=None) -> int:
    c = conn or db.conn
    async with c.execute(
        "SELECT COALESCE(SUM(bonus_pct), 0) AS total_pct FROM car_collection_claims WHERE user_id=?",
        (int(user_id),),
    ) as cur:
        row = await cur.fetchone()
    return int(row["total_pct"] or 0) if row else 0


async def get_clan_income_bonus_pct(user_id: int, conn=None) -> int:
    c = conn or db.conn
    try:
        async with c.execute("SELECT clan_id FROM clan_members WHERE user_id=?", (int(user_id),)) as cur:
            m = await cur.fetchone()
        if not m:
            return 0
        cid = int(m["clan_id"])
        async with c.execute(
            "SELECT COALESCE(SUM(qty), 0) AS cnt FROM clan_shop_purchases WHERE clan_id=? AND item_key IN ('income_boost','biz_contract')",
            (cid,),
        ) as scur:
            srow = await scur.fetchone()
        cnt = int(srow["cnt"] or 0) if srow else 0
        return min(25, cnt * 5)
    except Exception:
        return 0


def _compute_house_stats(hcfg: dict[str, Any], up_row: Any) -> tuple[int, int]:
    """Возвращает (почасовой пассивный доход дома, рейтинг престижа дома)."""
    rent = int(hcfg.get("base_rent", 200))
    prestige = int(hcfg.get("base_prestige", 100))
    if up_row:
        for mod_col, mcfg in HOUSE_MODULES.items():
            lv = int(up_row[mod_col] or 0) if mod_col in up_row.keys() else 0
            rent += lv * int(mcfg["rent_add"])
            prestige += lv * int(mcfg["prestige_add"])
    return rent, prestige


def _compute_car_power(ccfg: dict[str, Any], st_row: Any) -> tuple[int, int]:
    """Возвращает (мощность Л.С., суммарный уровень тюнинга)."""
    power = int(ccfg.get("base_power", 200))
    total_lvl = 0
    if st_row:
        keys = set(st_row.keys())
        for col, pcfg in CAR_TUNE_PARTS.items():
            lv = int(st_row[col] or 0) if col in keys else 0
            total_lvl += lv
            power += lv * int(pcfg["power_add"])
    return power, total_lvl


async def ensure_house_upgrade_row(user_id: int, house_key: str, conn=None) -> dict[str, Any]:
    c = conn or db.conn
    _, houses, _ = await get_catalogs()
    hcfg = houses.get(house_key, {"base_rent": 200, "base_prestige": 100})
    now = int(time.time())
    await c.execute(
        "INSERT INTO house_upgrades_v2(user_id, house_key, last_rent_claim, prestige_points) "
        "VALUES(?, ?, ?, ?) ON CONFLICT(user_id, house_key) DO NOTHING",
        (int(user_id), str(house_key), now, int(hcfg.get("base_prestige", 100))),
    )
    if conn is None:
        await c.commit()
    async with c.execute(
        "SELECT * FROM house_upgrades_v2 WHERE user_id=? AND house_key=?",
        (int(user_id), str(house_key)),
    ) as cur:
        row = await cur.fetchone()
    return dict(row) if row else {}


async def ensure_car_stats_row(user_id: int, car_key: str, conn=None) -> dict[str, Any]:
    c = conn or db.conn
    await c.execute(
        "INSERT INTO vehicle_stats(user_id, car_key) VALUES(?, ?) ON CONFLICT(user_id, car_key) DO NOTHING",
        (int(user_id), str(car_key)),
    )
    if conn is None:
        await c.commit()
    async with c.execute(
        "SELECT * FROM vehicle_stats WHERE user_id=? AND car_key=?",
        (int(user_id), str(car_key)),
    ) as cur:
        row = await cur.fetchone()
    return dict(row) if row else {}


async def claim_empire_income(user_id: int) -> dict[str, Any]:
    """Атомарный сбор дохода бизнесов (с вычетом расходов, учётом персонала, состояния,
    VIP, коллекций машин и клана) + пассивного дохода недвижимости + запись истории дохода!
    Защищено от двойного клика через user_lock + изолированный BEGIN IMMEDIATE.
    """
    uid = int(user_id)
    biz_cat, house_cat, _ = await get_catalogs()

    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())

            async with conn.execute(
                "SELECT business_key, level, bought_at, last_claim FROM businesses WHERE user_id=?",
                (uid,),
            ) as cur:
                b_rows = await cur.fetchall()

            gross_total = 0
            expenses_total = 0
            biz_parts: list[str] = []

            for b in b_rows:
                bkey = str(b["business_key"])
                cfg = biz_cat.get(bkey)
                if not cfg:
                    continue
                last_claim = int(b["last_claim"] or 0)
                if last_claim <= 0:
                    # Старые/выданные админом бизнесы часто имеют last_claim=0.
                    # Используем время покупки, а если его тоже нет — ставим старт сейчас,
                    # иначе такой бизнес никогда не накопит первый полный час.
                    bought_at = int(b["bought_at"] or 0)
                    last_claim = bought_at if bought_at > 0 else now
                    await conn.execute(
                        "UPDATE businesses SET last_claim=? WHERE user_id=? AND business_key=? "
                        "AND COALESCE(last_claim, 0)<=0",
                        (last_claim, uid, bkey),
                    )
                hours = max(0, now - last_claim) // 3600
                if hours <= 0:
                    continue
                hours_capped = min(hours, 72)  # склад кассы до 72 часов

                await conn.execute(
                    "INSERT INTO business_meta(user_id, business_key, staff_level, marketing_level, condition_pct, last_service_at) "
                    "VALUES(?, ?, 0, 0, 100, ?) ON CONFLICT(user_id, business_key) DO NOTHING",
                    (uid, bkey, now),
                )
                async with conn.execute(
                    "SELECT staff_level, marketing_level, condition_pct FROM business_meta WHERE user_id=? AND business_key=?",
                    (uid, bkey),
                ) as mcur:
                    meta = await mcur.fetchone()

                lvl = max(1, int(b["level"] or 1))
                staff_lv = int(meta["staff_level"] or 0) if meta else 0
                mkt_lv = int(meta["marketing_level"] or 0) if meta else 0
                cond = int(meta["condition_pct"] if meta and meta["condition_pct"] is not None else 100)

                # Плавный износ оборудования (минимум 50% эффективности без ремонта)
                cond_mult = max(50, cond) / 100.0
                staff_mult = 1.0 + 0.08 * staff_lv + 0.10 * mkt_lv

                hourly_gross = int(round(int(cfg["income"]) * lvl * staff_mult * cond_mult))
                hourly_exp = int(cfg.get("expenses", 0)) * lvl + staff_lv * 40

                b_gross = hourly_gross * hours_capped
                b_exp = min(b_gross - hours_capped, hourly_exp * hours_capped) if b_gross > hours_capped else 0

                gross_total += b_gross
                expenses_total += max(0, b_exp)
                biz_parts.append(f"{cfg['name']} ({hours_capped}ч)")

                new_cond = max(50, cond - min(15, hours_capped // 4))
                next_claim = last_claim + hours * 3600
                await conn.execute(
                    "UPDATE businesses SET last_claim=? WHERE user_id=? AND business_key=?",
                    (next_claim, uid, bkey),
                )
                await conn.execute(
                    "UPDATE business_meta SET condition_pct=? WHERE user_id=? AND business_key=?",
                    (new_cond, uid, bkey),
                )

            # Пассивный арендный и солнечный доход от дома
            house_bonus = 0
            async with conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?", (uid,)) as hcur:
                h_rows = await hcur.fetchall()
            for hr in h_rows:
                hkey = str(hr["house_key"])
                hcfg = house_cat.get(hkey)
                if not hcfg:
                    continue
                await conn.execute(
                    "INSERT INTO house_upgrades_v2(user_id, house_key, last_rent_claim, prestige_points) "
                    "VALUES(?, ?, ?, ?) ON CONFLICT(user_id, house_key) DO NOTHING",
                    (uid, hkey, now, int(hcfg.get("base_prestige", 100))),
                )
                async with conn.execute(
                    "SELECT * FROM house_upgrades_v2 WHERE user_id=? AND house_key=?",
                    (uid, hkey),
                ) as ucur:
                    up = await ucur.fetchone()
                last_h = int(up["last_rent_claim"] or now) if up else now
                h_hours = max(0, now - last_h) // 3600
                if h_hours > 0:
                    rent_hr, prestige = _compute_house_stats(hcfg, up)
                    house_bonus += rent_hr * min(h_hours, 72)
                    await conn.execute(
                        "UPDATE house_upgrades_v2 SET last_rent_claim=?, prestige_points=? WHERE user_id=? AND house_key=?",
                        (last_h + h_hours * 3600, prestige, uid, hkey),
                    )
                    biz_parts.append(f"{hcfg['name']} ({min(h_hours, 72)}ч)")

            base_net = max(0, gross_total - expenses_total) + house_bonus
            if base_net <= 0:
                await conn.commit()
                return {
                    "claimed": 0,
                    "gross": 0,
                    "expenses": 0,
                    "house_bonus": 0,
                    "vip_pct": 0,
                    "car_pct": 0,
                    "clan_pct": 0,
                }

            async with conn.execute("SELECT coins, vip_until FROM profiles WHERE user_id=?", (uid,)) as pcur:
                prof = await pcur.fetchone()
            if prof is None:
                await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
                before_coins = 0
                vip_active = False
            else:
                before_coins = int(prof["coins"] or 0)
                vip_active = int(prof["vip_until"] or 0) > now

            vip_pct = int(config.VIP_INCOME_BONUS_PCT) if vip_active else 0
            car_pct = await get_car_collection_bonus_pct(uid, conn=conn)
            clan_pct = await get_clan_income_bonus_pct(uid, conn=conn)
            total_bonus_pct = vip_pct + car_pct + clan_pct

            final_net = base_net * (100 + total_bonus_pct) // 100

            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (final_net, uid))
            details_str = ", ".join(biz_parts)[:240]
            await conn.execute(
                "INSERT INTO business_income_history"
                "(user_id, gross_coins, expenses_coins, house_bonus_coins, net_coins, vip_bonus_pct, car_col_bonus_pct, clan_bonus_pct, details, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (uid, gross_total, expenses_total, house_bonus, final_net, vip_pct, car_pct, clan_pct, details_str, now),
            )
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (0, uid, "empire_income", "coins", final_net, before_coins, before_coins + final_net,
                 "Сбор чистого дохода империи", f"empire_income:{uid}:{time.time_ns()}", now),
            )
            await conn.commit()
            return {
                "claimed": final_net,
                "gross": gross_total,
                "expenses": expenses_total,
                "house_bonus": house_bonus,
                "vip_pct": vip_pct,
                "car_pct": car_pct,
                "clan_pct": clan_pct,
            }
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


# ───────────────────── UI РАЗДЕЛА 1: ИМПЕРИЯ (БИЗНЕСЫ / ДОМА / АВТО / КОЛЛЕКЦИИ) ─────────────────────

async def _empire_overview(uid: int, auto_claim: bool = False) -> tuple[str, Kb]:
    claim_res = await claim_empire_income(uid) if auto_claim else {"claimed": 0}
    biz_cat, house_cat, car_cat = await get_catalogs()
    prof = await db.get_profile(uid)
    gems = await get_gems(uid)
    car_pct = await get_car_collection_bonus_pct(uid)
    clan_pct = await get_clan_income_bonus_pct(uid)
    vip_on = await is_vip(uid)

    async with db.conn.execute("SELECT business_key, level FROM businesses WHERE user_id=?", (uid,)) as cur:
        b_rows = await cur.fetchall()
    async with db.conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?", (uid,)) as cur:
        h_rows = await cur.fetchall()
    async with db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (uid,)) as cur:
        c_rows = await cur.fetchall()

    gross_hr = 0
    exp_hr = 0
    b_lines: list[str] = []
    for r in b_rows:
        bk = str(r["business_key"])
        lv = int(r["level"] or 1)
        cfg = biz_cat.get(bk, {"name": bk, "income": 0, "expenses": 0})
        async with db.conn.execute(
            "SELECT staff_level, marketing_level, condition_pct FROM business_meta WHERE user_id=? AND business_key=?",
            (uid, bk),
        ) as mcur:
            meta = await mcur.fetchone()
        st_lv = int(meta["staff_level"] or 0) if meta else 0
        mk_lv = int(meta["marketing_level"] or 0) if meta else 0
        cond = int(meta["condition_pct"] if meta and meta["condition_pct"] is not None else 100)
        g = int(round(cfg["income"] * lv * (1 + 0.08 * st_lv + 0.10 * mk_lv) * (max(50, cond) / 100.0)))
        e = int(cfg.get("expenses", 0)) * lv + st_lv * 40
        gross_hr += g
        exp_hr += e
        b_lines.append(f"• {cfg['name']} (ур.{lv}, сост.{cond}%) — <b>+{fmt_num(g - e)}</b> 🪙/ч <i>(расход {fmt_num(e)})</i>")

    rent_hr_total = 0
    h_lines: list[str] = []
    for hr in h_rows:
        hk = str(hr["house_key"])
        hcfg = house_cat.get(hk, {"name": hk, "base_rent": 0, "base_prestige": 100})
        up = await ensure_house_upgrade_row(uid, hk)
        r_hr, prest = _compute_house_stats(hcfg, up)
        rent_hr_total += r_hr
        h_lines.append(f"• {hcfg['name']} — ⭐️ престиж <b>{fmt_num(prest)}</b> • <b>+{fmt_num(r_hr)}</b> 🪙/ч")

    c_lines: list[str] = []
    for cr in c_rows:
        ck = str(cr["car_key"])
        ccfg = car_cat.get(ck, {"name": ck, "base_power": 200})
        st = await ensure_car_stats_row(uid, ck)
        pwr, t_lvl = _compute_car_power(ccfg, st)
        c_lines.append(f"• {ccfg['name']} — ⚡ <b>{pwr} л.с.</b> (тюнинг +{t_lvl})")

    mult_pct = (config.VIP_INCOME_BONUS_PCT if vip_on else 0) + car_pct + clan_pct
    net_hr = ((max(0, gross_hr - exp_hr) + rent_hr_total) * (100 + mult_pct)) // 100

    out = [
        "🏙 <b>Империя Aurelian RP</b>",
        f"🪙 Монеты: <b>{fmt_num(prof['coins'])}</b>  |  💠 Кристаллы: <b>{fmt_num(gems)}</b>",
        f"📈 Чистый поток: <b>+{fmt_num(net_hr)} 🪙/ч</b> <i>(бонус +{mult_pct}%: VIP/Авто/Клан)</i>",
    ]
    if claim_res.get("claimed", 0) > 0:
        out.append(
            f"\n💰 <b>Собрано в кассу: +{fmt_num(claim_res['claimed'])} 🪙</b> "
            f"(валовой {fmt_num(claim_res['gross'])}, расходы −{fmt_num(claim_res['expenses'])}, дом +{fmt_num(claim_res['house_bonus'])})"
        )
    out.append("\n🏢 <b>Бизнесы:</b>")
    out.extend(b_lines or ["• Нет активных предприятий"])
    out.append("\n🏡 <b>Недвижимость:</b>")
    out.extend(h_lines or ["• Нет недвижимости"])
    out.append("\n🚗 <b>Автопарк:</b>")
    out.extend(c_lines[:6] or ["• Гараж пуст"])

    kb = Kb(inline_keyboard=[
        [
            Btn(text="💰 Собрать чистый доход", callback_data="eco2:claim"),
            Btn(text="📜 История доходов", callback_data="eco2:inc:hist"),
        ],
        [
            Btn(text="🏢 Управление бизнесами", callback_data="eco2:biz:menu"),
            Btn(text="🏡 Дома и улучшения", callback_data="eco2:house:menu"),
        ],
        [
            Btn(text="🚗 Гараж и тюнинг", callback_data="eco2:car:menu"),
            Btn(text="🏆 Коллекции авто", callback_data="eco2:car:cols"),
        ],
        [
            Btn(text="🏪 Маркетплейс", callback_data="mkt2:home"),
            Btn(text="🤝 Сделки игроков", callback_data="deal2:home"),
        ],
        [Btn(text="◀️ В главное меню", callback_data="menu:back")],
    ])
    return "\n".join(out), kb


@router.message(Command("empire", "империя_про"))
async def cmd_empire_pro(message: Message, state: FSMContext):
    await state.clear()
    txt, kb = await _empire_overview(message.from_user.id, auto_claim=True)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data == "eco2:home")
async def cb_eco2_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    txt, kb = await _empire_overview(cq.from_user.id, auto_claim=False)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data == "eco2:claim")
async def cb_eco2_claim(cq: CallbackQuery):
    res = await claim_empire_income(cq.from_user.id)
    txt, kb = await _empire_overview(cq.from_user.id, auto_claim=False)
    await safe_edit(cq.message, txt, kb)
    if res["claimed"] > 0:
        await cq.answer(f"💰 Зачислено +{fmt_num(res['claimed'])} 🪙!", show_alert=True)
    else:
        await cq.answer("Пока не накопился полный час дохода (касса копится каждый час).", show_alert=True)


@router.callback_query(F.data == "eco2:inc:hist")
async def cb_income_history(cq: CallbackQuery):
    uid = cq.from_user.id
    async with db.conn.execute(
        "SELECT * FROM business_income_history WHERE user_id=? ORDER BY id DESC LIMIT 12",
        (uid,),
    ) as cur:
        rows = await cur.fetchall()
    lines = ["📜 <b>История доходов и расходов вашей Империи</b>\n"]
    if not rows:
        lines.append("Записей о сборе дохода пока нет. Приобретите бизнес или дом и нажмите «Собрать чистый доход»!")
    for r in rows:
        bonus_sum = int(r["vip_bonus_pct"]) + int(r["car_col_bonus_pct"]) + int(r["clan_bonus_pct"])
        lines.append(
            f"• <b>{fmt_dt(r['created_at'])}</b>: <b>+{fmt_num(r['net_coins'])} 🪙</b>\n"
            f"  └ Валовой: {fmt_num(r['gross_coins'])} | Расходы: −{fmt_num(r['expenses_coins'])} | "
            f"Дом: +{fmt_num(r['house_bonus_coins'])} | Бонус: +{bonus_sum}%"
        )
    kb = Kb(inline_keyboard=[[Btn(text="◀️ К Империи", callback_data="eco2:home")]])
    await safe_edit(cq.message, "\n".join(lines), kb)
    await cq.answer()


# ───────────────────── БИЗНЕСЫ: ПОКУПКА, УЛУЧШЕНИЯ, ПЕРСОНАЛ, РЕМОНТ, ПРОДАЖА ─────────────────────

@router.callback_query(F.data == "eco2:biz:menu")
async def cb_biz_menu(cq: CallbackQuery):
    uid = cq.from_user.id
    biz_cat, _, _ = await get_catalogs()
    async with db.conn.execute("SELECT business_key, level FROM businesses WHERE user_id=?", (uid,)) as cur:
        owned = {str(r["business_key"]): int(r["level"] or 1) for r in await cur.fetchall()}

    lines = ["🏢 <b>Управление предприятиями и каталог бизнесов</b>\n"]
    rows: list[list[Btn]] = []
    for k, v in biz_cat.items():
        if k in owned:
            lv = owned[k]
            lines.append(
                f"✅ <b>{v['name']}</b> — Ур. {lv}/{v['max']} | Доход {fmt_num(v['income']*lv)}/ч | Расходы {fmt_num(v['expenses']*lv)}/ч"
            )
            rows.append([Btn(text=f"⚙️ Управлять: {v['name']} (Ур.{lv})", callback_data=f"eco2:biz:card:{k}")])
        else:
            eff_price = await shop_price(uid, int(v["price"]))
            lines.append(
                f"🆕 <b>{v['name']}</b> — Цена: <b>{fmt_num(eff_price)} 🪙</b> | +{fmt_num(v['income'] - v['expenses'])} 🪙/ч чистыми"
            )
            rows.append([Btn(text=f"🛒 Купить {v['name']} ({fmt_num(eff_price)} 🪙)", callback_data=f"eco2:biz:buy:{k}")])
    rows.append([Btn(text="◀️ К Империи", callback_data="eco2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("eco2:biz:buy:"))
async def cb_biz_buy(cq: CallbackQuery):
    uid = cq.from_user.id
    bkey = cq.data.rsplit(":", 1)[1]
    biz_cat, _, _ = await get_catalogs()
    cfg = biz_cat.get(bkey)
    if not cfg:
        return await cq.answer("Бизнес не найден", show_alert=True)
    async with user_lock(uid):
        ok, msg_or_lv, paid = await db.purchase_economy_asset(uid, "business", bkey, int(cfg["price"]), int(cfg["max"]))
        if not ok:
            return await cq.answer(str(msg_or_lv), show_alert=True)
        now = int(time.time())
        await db.conn.execute(
            "INSERT INTO business_meta(user_id, business_key, staff_level, marketing_level, condition_pct, last_service_at) "
            "VALUES(?, ?, 0, 0, 100, ?) ON CONFLICT(user_id, business_key) DO NOTHING",
            (uid, bkey, now),
        )
        await db.conn.commit()
    await cb_biz_card(cq, override_key=bkey, toast=f"✅ Куплено за {fmt_num(paid)} 🪙!")


async def cb_biz_card(cq: CallbackQuery, override_key: str | None = None, toast: str | None = None):
    uid = cq.from_user.id
    bkey = override_key or cq.data.rsplit(":", 1)[1]
    biz_cat, _, _ = await get_catalogs()
    cfg = biz_cat.get(bkey)
    if not cfg:
        return await cq.answer("Бизнес не найден", show_alert=True)
    async with db.conn.execute("SELECT level FROM businesses WHERE user_id=? AND business_key=?", (uid, bkey)) as cur:
        brow = await cur.fetchone()
    if not brow:
        return await cb_biz_menu(cq)
    lv = int(brow["level"] or 1)
    now = int(time.time())
    await db.conn.execute(
        "INSERT INTO business_meta(user_id, business_key, staff_level, marketing_level, condition_pct, last_service_at) "
        "VALUES(?, ?, 0, 0, 100, ?) ON CONFLICT(user_id, business_key) DO NOTHING",
        (uid, bkey, now),
    )
    await db.conn.commit()
    async with db.conn.execute("SELECT * FROM business_meta WHERE user_id=? AND business_key=?", (uid, bkey)) as mcur:
        meta = await mcur.fetchone()
    st_lv = int(meta["staff_level"] or 0)
    mk_lv = int(meta["marketing_level"] or 0)
    cond = int(meta["condition_pct"] if meta["condition_pct"] is not None else 100)

    up_cost = await shop_price(uid, int(cfg["price"]) * (lv + 1) // 2)
    staff_cost = await shop_price(uid, max(4000, int(cfg["price"]) // 4 * (st_lv + 1)))
    mkt_cost = await shop_price(uid, max(5000, int(cfg["price"]) // 3 * (mk_lv + 1)))
    fix_cost = max(500, (100 - cond) * 120)
    sell_refund = int(cfg["price"]) * lv * 65 // 100

    gross_hr = int(round(cfg["income"] * lv * (1 + 0.08 * st_lv + 0.10 * mk_lv) * (max(50, cond) / 100.0)))
    exp_hr = int(cfg.get("expenses", 0)) * lv + st_lv * 40

    txt = (
        f"🏢 <b>{cfg['name']}</b>\n\n"
        f"• Уровень филиала: <b>{lv} / {cfg['max']}</b>\n"
        f"• Персонал: <b>{st_lv}/5</b> (+{st_lv*8}% выручки) | Маркетинг: <b>{mk_lv}/5</b> (+{mk_lv*10}% выручки)\n"
        f"• Тех. состояние: <b>{cond}%</b>\n"
        f"• Валовая выручка: <b>{fmt_num(gross_hr)} 🪙/ч</b>\n"
        f"• Операционные расходы: <b>−{fmt_num(exp_hr)} 🪙/ч</b>\n"
        f"• Чистая прибыль (до VIP/бонусов): <b>+{fmt_num(max(0, gross_hr - exp_hr))} 🪙/ч</b>"
    )
    rows: list[list[Btn]] = []
    if lv < int(cfg["max"]):
        rows.append([Btn(text=f"⬆️ Повысить уровень ({fmt_num(up_cost)} 🪙)", callback_data=f"eco2:biz:up:{bkey}")])
    if st_lv < 5:
        rows.append([Btn(text=f"👨‍💼 Нанять персонал +8% ({fmt_num(staff_cost)} 🪙)", callback_data=f"eco2:biz:staff:{bkey}")])
    if mk_lv < 5:
        rows.append([Btn(text=f"📣 Маркетинг +10% ({fmt_num(mkt_cost)} 🪙)", callback_data=f"eco2:biz:mkt:{bkey}")])
    if cond < 100:
        rows.append([Btn(text=f"🔧 Обслуживание до 100% ({fmt_num(fix_cost)} 🪙)", callback_data=f"eco2:biz:fix:{bkey}")])
    rows.append([
        Btn(text=f"🏷 На маркетплейс", callback_data=f"mkt2:list_pick:business:{bkey}"),
        Btn(text=f"💸 Продать гос-ву (+{fmt_num(sell_refund)} 🪙)", callback_data=f"eco2:biz:sell:{bkey}"),
    ])
    rows.append([Btn(text="◀️ К списку бизнесов", callback_data="eco2:biz:menu")])
    await safe_edit(cq.message, txt, Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("eco2:biz:card:"))
async def _cb_biz_card_route(cq: CallbackQuery):
    await cb_biz_card(cq)


@router.callback_query(F.data.startswith("eco2:biz:up:"))
async def cb_biz_upgrade_level(cq: CallbackQuery):
    uid = cq.from_user.id
    bkey = cq.data.rsplit(":", 1)[1]
    biz_cat, _, _ = await get_catalogs()
    cfg = biz_cat.get(bkey)
    if not cfg:
        return await cq.answer("Бизнес не найден", show_alert=True)
    async with user_lock(uid):
        async with db.conn.execute("SELECT level FROM businesses WHERE user_id=? AND business_key=?", (uid, bkey)) as cur:
            row = await cur.fetchone()
        if not row:
            return await cq.answer("У вас нет этого бизнеса", show_alert=True)
        lv = int(row["level"] or 1)
        if lv >= int(cfg["max"]):
            return await cq.answer("Достигнут максимальный уровень!", show_alert=True)
        cost = await shop_price(uid, int(cfg["price"]) * (lv + 1) // 2)
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer(f"Недостаточно монет ({fmt_num(cost)} 🪙)", show_alert=True)
            await conn.execute("UPDATE businesses SET level=level+1 WHERE user_id=? AND business_key=?", (uid, bkey))
            await conn.commit()
        finally:
            await conn.close()
    await cb_biz_card(cq, override_key=bkey, toast=f"⬆️ Уровень повышен до {lv + 1}!")


@router.callback_query(F.data.startswith("eco2:biz:staff:"))
async def cb_biz_hire_staff(cq: CallbackQuery):
    uid = cq.from_user.id
    bkey = cq.data.rsplit(":", 1)[1]
    biz_cat, _, _ = await get_catalogs()
    cfg = biz_cat.get(bkey)
    if not cfg:
        return await cq.answer("Не найдено", show_alert=True)
    async with user_lock(uid):
        async with db.conn.execute("SELECT staff_level FROM business_meta WHERE user_id=? AND business_key=?", (uid, bkey)) as cur:
            row = await cur.fetchone()
        st_lv = int(row["staff_level"] or 0) if row else 0
        if st_lv >= 5:
            return await cq.answer("Штат уже максимальный (5/5)", show_alert=True)
        cost = await shop_price(uid, max(4000, int(cfg["price"]) // 4 * (st_lv + 1)))
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Недостаточно монет", show_alert=True)
            await conn.execute("UPDATE business_meta SET staff_level=staff_level+1 WHERE user_id=? AND business_key=?", (uid, bkey))
            await conn.commit()
        finally:
            await conn.close()
    await cb_biz_card(cq, override_key=bkey, toast="👨‍💼 Персонал расширен!")


@router.callback_query(F.data.startswith("eco2:biz:mkt:"))
async def cb_biz_marketing(cq: CallbackQuery):
    uid = cq.from_user.id
    bkey = cq.data.rsplit(":", 1)[1]
    biz_cat, _, _ = await get_catalogs()
    cfg = biz_cat.get(bkey)
    if not cfg:
        return await cq.answer("Не найдено", show_alert=True)
    async with user_lock(uid):
        async with db.conn.execute("SELECT marketing_level FROM business_meta WHERE user_id=? AND business_key=?", (uid, bkey)) as cur:
            row = await cur.fetchone()
        mk_lv = int(row["marketing_level"] or 0) if row else 0
        if mk_lv >= 5:
            return await cq.answer("Маркетинг максимальный (5/5)", show_alert=True)
        cost = await shop_price(uid, max(5000, int(cfg["price"]) // 3 * (mk_lv + 1)))
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Недостаточно монет", show_alert=True)
            await conn.execute("UPDATE business_meta SET marketing_level=marketing_level+1 WHERE user_id=? AND business_key=?", (uid, bkey))
            await conn.commit()
        finally:
            await conn.close()
    await cb_biz_card(cq, override_key=bkey, toast="📣 Рекламная кампания запущена!")


@router.callback_query(F.data.startswith("eco2:biz:fix:"))
async def cb_biz_repair(cq: CallbackQuery):
    uid = cq.from_user.id
    bkey = cq.data.rsplit(":", 1)[1]
    async with user_lock(uid):
        async with db.conn.execute("SELECT condition_pct FROM business_meta WHERE user_id=? AND business_key=?", (uid, bkey)) as cur:
            row = await cur.fetchone()
        cond = int(row["condition_pct"] if row and row["condition_pct"] is not None else 100)
        if cond >= 100:
            return await cq.answer("Состояние уже 100%!", show_alert=True)
        cost = max(500, (100 - cond) * 120)
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Недостаточно монет", show_alert=True)
            await conn.execute(
                "UPDATE business_meta SET condition_pct=100, last_service_at=? WHERE user_id=? AND business_key=?",
                (int(time.time()), uid, bkey),
            )
            await conn.commit()
        finally:
            await conn.close()
    await cb_biz_card(cq, override_key=bkey, toast="🔧 Оборудование обслужено до 100%!")


@router.callback_query(F.data.startswith("eco2:biz:sell:"))
async def cb_biz_sell_gov(cq: CallbackQuery):
    uid = cq.from_user.id
    bkey = cq.data.rsplit(":", 1)[1]
    biz_cat, _, _ = await get_catalogs()
    cfg = biz_cat.get(bkey)
    if not cfg:
        return await cq.answer("Бизнес не найден", show_alert=True)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT level FROM businesses WHERE user_id=? AND business_key=?", (uid, bkey)) as cur:
                row = await cur.fetchone()
            if not row:
                await conn.rollback()
                return await cq.answer("Бизнес уже продан", show_alert=True)
            lv = int(row["level"] or 1)
            refund = int(cfg["price"]) * lv * 65 // 100
            del_cur = await conn.execute("DELETE FROM businesses WHERE user_id=? AND business_key=?", (uid, bkey))
            if int(del_cur.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Бизнес уже продан", show_alert=True)
            await conn.execute("DELETE FROM business_meta WHERE user_id=? AND business_key=?", (uid, bkey))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (refund, uid))
            await conn.commit()
        finally:
            await conn.close()
    await cq.answer(f"💸 Бизнес продан: +{fmt_num(refund)} 🪙", show_alert=True)
    await cb_biz_menu(cq)


# ───────────────────── ДОМА: УЛУЧШЕНИЯ, РЕЙТИНГ ПРЕСТИЖА, ПАССИВНЫЙ ДОХОД ─────────────────────

@router.callback_query(F.data == "eco2:house:menu")
async def cb_house_menu(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    _, house_cat, _ = await get_catalogs()
    async with db.conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?", (uid,)) as cur:
        owned = [str(r["house_key"]) for r in await cur.fetchall()]

    lines = ["🏡 <b>Недвижимость Aurelian RP</b>\n"]
    rows: list[list[Btn]] = []

    if owned:
        hk = owned[0]
        hcfg = house_cat.get(hk, {"name": hk, "price": 50000, "base_rent": 200, "base_prestige": 100})
        up = await ensure_house_upgrade_row(uid, hk)
        rent_hr, prestige = _compute_house_stats(hcfg, up)
        lines.append(
            f"🔑 Ваш дом: <b>{hcfg['name']}</b>\n"
            f"⭐️ Рейтинг престижа: <b>{fmt_num(prestige)} очк.</b>\n"
            f"💵 Пассивный доход от недвижимости: <b>+{fmt_num(rent_hr)} 🪙/ч</b>\n\n"
            "<b>Модули резиденции:</b>"
        )
        for mod_col, mcfg in HOUSE_MODULES.items():
            lv = int(up.get(mod_col, 0))
            cost = await shop_price(uid, int(mcfg["base_cost"]) * (lv + 1))
            lines.append(f"• {mcfg['name']}: <b>{lv}/5</b> (+{lv * mcfg['rent_add']} 🪙/ч, +{lv * mcfg['prestige_add']}⭐️)")
            if lv < 5:
                rows.append([Btn(text=f"⬆️ {mcfg['name']} → {lv+1} ({fmt_num(cost)} 🪙)", callback_data=f"eco2:house:mod:{hk}:{mod_col}")])
        sell_ref = int(hcfg["price"]) * 70 // 100
        rows.append([
            Btn(text="🏷 Выставить на маркет", callback_data=f"mkt2:list_pick:house:{hk}"),
            Btn(text=f"💸 Продать (+{fmt_num(sell_ref)} 🪙)", callback_data=f"eco2:house:sell:{hk}"),
        ])
    else:
        lines.append("У вас пока нет недвижимости. Выберите резиденцию из каталога (для VIP скидка 10%):\n")
        for hk, hcfg in house_cat.items():
            p = await shop_price(uid, int(hcfg["price"]))
            lines.append(
                f"• <b>{hcfg['name']}</b> — {fmt_num(p)} 🪙 | Доход +{hcfg['base_rent']} 🪙/ч | ⭐️ {hcfg['base_prestige']}"
            )
            rows.append([Btn(text=f"🏠 Купить {hcfg['name']} ({fmt_num(p)} 🪙)", callback_data=f"eco2:house:buy:{hk}")])

    rows.append([Btn(text="🏆 Рейтинг лучших резиденций", callback_data="eco2:house:top")])
    rows.append([Btn(text="◀️ К Империи", callback_data="eco2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("eco2:house:buy:"))
async def cb_house_buy(cq: CallbackQuery):
    uid = cq.from_user.id
    hk = cq.data.rsplit(":", 1)[1]
    _, house_cat, _ = await get_catalogs()
    hcfg = house_cat.get(hk)
    if not hcfg:
        return await cq.answer("Дом не найден", show_alert=True)
    async with user_lock(uid):
        async with db.conn.execute("SELECT 1 FROM owned_houses WHERE user_id=?", (uid,)) as cur:
            if await cur.fetchone():
                return await cq.answer("Сначала продайте текущий дом или выставьте его на маркетплейс!", show_alert=True)
        ok, res, paid = await db.purchase_economy_asset(uid, "house", hk, int(hcfg["price"]))
        if not ok:
            return await cq.answer(str(res), show_alert=True)
        await ensure_house_upgrade_row(uid, hk)
    await cb_house_menu(cq, toast=f"🏡 Куплено за {fmt_num(paid)} 🪙!")


@router.callback_query(F.data.startswith("eco2:house:mod:"))
async def cb_house_upgrade_mod(cq: CallbackQuery):
    uid = cq.from_user.id
    _, _, _, hk, mod_col = cq.data.split(":", 4)
    mcfg = HOUSE_MODULES.get(mod_col)
    _, house_cat, _ = await get_catalogs()
    hcfg = house_cat.get(hk)
    if not mcfg or not hcfg:
        return await cq.answer("Модуль не найден", show_alert=True)
    async with user_lock(uid):
        up = await ensure_house_upgrade_row(uid, hk)
        lv = int(up.get(mod_col, 0))
        if lv >= 5:
            return await cq.answer("Максимальный уровень модуля (5/5)!", show_alert=True)
        cost = await shop_price(uid, int(mcfg["base_cost"]) * (lv + 1))
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer(f"Нужно {fmt_num(cost)} 🪙", show_alert=True)
            await conn.execute(f"UPDATE house_upgrades_v2 SET {mod_col}={mod_col}+1 WHERE user_id=? AND house_key=?", (uid, hk))
            async with conn.execute("SELECT * FROM house_upgrades_v2 WHERE user_id=? AND house_key=?", (uid, hk)) as rcur:
                new_up = await rcur.fetchone()
            _, prest = _compute_house_stats(hcfg, new_up)
            await conn.execute("UPDATE house_upgrades_v2 SET prestige_points=? WHERE user_id=? AND house_key=?", (prest, uid, hk))
            await conn.commit()
        finally:
            await conn.close()
    await cb_house_menu(cq, toast=f"⬆️ {mcfg['name']} улучшен до ур. {lv+1}!")


@router.callback_query(F.data.startswith("eco2:house:sell:"))
async def cb_house_sell(cq: CallbackQuery):
    uid = cq.from_user.id
    hk = cq.data.rsplit(":", 1)[1]
    _, house_cat, _ = await get_catalogs()
    hcfg = house_cat.get(hk, {"price": 50000})
    refund = int(hcfg["price"]) * 70 // 100
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            dcur = await conn.execute("DELETE FROM owned_houses WHERE user_id=? AND house_key=?", (uid, hk))
            if int(dcur.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Дом не найден", show_alert=True)
            await conn.execute("DELETE FROM house_upgrades_v2 WHERE user_id=? AND house_key=?", (uid, hk))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (refund, uid))
            await conn.commit()
        finally:
            await conn.close()
    await cb_house_menu(cq, toast=f"💸 Дом продан за {fmt_num(refund)} 🪙")


@router.callback_query(F.data == "eco2:house:top")
async def cb_house_top(cq: CallbackQuery):
    _, house_cat, _ = await get_catalogs()
    async with db.conn.execute(
        "SELECT h.user_id, h.house_key, h.prestige_points, u.full_name, u.game_nick "
        "FROM house_upgrades_v2 h LEFT JOIN users u ON u.user_id = h.user_id "
        "INNER JOIN owned_houses oh ON oh.user_id = h.user_id AND oh.house_key = h.house_key "
        "ORDER BY h.prestige_points DESC LIMIT 10"
    ) as cur:
        rows = await cur.fetchall()
    lines = ["🏆 <b>Топ-10 резиденций по рейтингу престижа</b>\n"]
    if not rows:
        lines.append("Пока ни один игрок не обустроил резиденцию.")
    for i, r in enumerate(rows, 1):
        name = esc(r["game_nick"] or r["full_name"] or f"ID {r['user_id']}")
        hname = house_cat.get(str(r["house_key"]), {}).get("name", r["house_key"])
        lines.append(f"{i}. <b>{name}</b> — {hname} • ⭐️ <b>{fmt_num(r['prestige_points'])}</b>")
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ К недвижимости", callback_data="eco2:house:menu")]]))
    await cq.answer()


# ───────────────────── АВТОПАРК, ТЮНИНГ И КОЛЛЕКЦИИ МАШИН ─────────────────────

@router.callback_query(F.data == "eco2:car:menu")
async def cb_car_menu(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    _, _, car_cat = await get_catalogs()
    async with db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (uid,)) as cur:
        owned = {str(r["car_key"]) for r in await cur.fetchall()}

    lines = ["🚗 <b>Автопарк и Тюнинг-ателье Aurelian</b>\n"]
    rows: list[list[Btn]] = []
    for ck, ccfg in car_cat.items():
        if ck in owned:
            st = await ensure_car_stats_row(uid, ck)
            pwr, tlvl = _compute_car_power(ccfg, st)
            lines.append(f"✅ <b>{ccfg['name']}</b> — ⚡ {pwr} л.с. (тюнинг +{tlvl}/30)")
            rows.append([Btn(text=f"🔧 Тюнинг: {ccfg['name']} ({pwr} л.с.)", callback_data=f"eco2:car:card:{ck}")])
        else:
            p = await shop_price(uid, int(ccfg["price"]))
            lines.append(f"🆕 <b>{ccfg['name']}</b> — {fmt_num(p)} 🪙 ({ccfg['base_power']} л.с.)")
            rows.append([Btn(text=f"🛒 Купить {ccfg['name']} ({fmt_num(p)} 🪙)", callback_data=f"eco2:car:buy:{ck}")])
    rows.append([Btn(text="🏆 Коллекции авто (бонусы к доходу)", callback_data="eco2:car:cols")])
    rows.append([Btn(text="◀️ К Империи", callback_data="eco2:home")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("eco2:car:buy:"))
async def cb_car_buy(cq: CallbackQuery):
    uid = cq.from_user.id
    ck = cq.data.rsplit(":", 1)[1]
    _, _, car_cat = await get_catalogs()
    ccfg = car_cat.get(ck)
    if not ccfg:
        return await cq.answer("Автомобиль не найден", show_alert=True)
    async with user_lock(uid):
        ok, res, paid = await db.purchase_economy_asset(uid, "car", ck, int(ccfg["price"]))
        if not ok:
            return await cq.answer(str(res), show_alert=True)
        await ensure_car_stats_row(uid, ck)
    await cb_car_card(cq, override_key=ck, toast=f"🚗 Автомобиль куплен за {fmt_num(paid)} 🪙!")


async def cb_car_card(cq: CallbackQuery, override_key: str | None = None, toast: str | None = None):
    uid = cq.from_user.id
    ck = override_key or cq.data.rsplit(":", 1)[1]
    _, _, car_cat = await get_catalogs()
    ccfg = car_cat.get(ck)
    if not ccfg:
        return await cq.answer("Машина не найдена", show_alert=True)
    async with db.conn.execute("SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?", (uid, ck)) as cur:
        if not await cur.fetchone():
            return await cb_car_menu(cq)
    st = await ensure_car_stats_row(uid, ck)
    pwr, tlvl = _compute_car_power(ccfg, st)
    lines = [
        f"🏎 <b>{ccfg['name']}</b>",
        f"⚡ Мощность: <b>{pwr} л.с.</b> | Суммарный тюнинг: <b>{tlvl}/30</b>\n",
        "<b>Узлы тюнинга:</b>",
    ]
    rows: list[list[Btn]] = []
    for col, pcfg in CAR_TUNE_PARTS.items():
        lv = int(st.get(col, 0))
        cost = await shop_price(uid, int(pcfg["base_cost"]) * (lv + 1))
        lines.append(f"• {pcfg['name']}: <b>{lv}/5</b> (+{lv * pcfg['power_add']} л.с.)")
        if lv < 5:
            rows.append([Btn(text=f"🔧 {pcfg['name']} → {lv+1} ({fmt_num(cost)} 🪙)", callback_data=f"eco2:car:tune:{ck}:{col}")])
    sell_ref = int(ccfg["price"]) * 65 // 100
    rows.append([
        Btn(text="🏷 Выставить на маркет", callback_data=f"mkt2:list_pick:car:{ck}"),
        Btn(text=f"💸 Продать (+{fmt_num(sell_ref)} 🪙)", callback_data=f"eco2:car:sell:{ck}"),
    ])
    rows.append([Btn(text="◀️ В гараж", callback_data="eco2:car:menu")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("eco2:car:card:"))
async def _cb_car_card_route(cq: CallbackQuery):
    await cb_car_card(cq)


@router.callback_query(F.data.startswith("eco2:car:tune:"))
async def cb_car_tune(cq: CallbackQuery):
    uid = cq.from_user.id
    _, _, _, ck, col = cq.data.split(":", 4)
    pcfg = CAR_TUNE_PARTS.get(col)
    if not pcfg:
        return await cq.answer("Деталь не найдена", show_alert=True)
    async with user_lock(uid):
        st = await ensure_car_stats_row(uid, ck)
        lv = int(st.get(col, 0))
        if lv >= 5:
            return await cq.answer("Деталь уже максимального уровня (5/5)!", show_alert=True)
        cost = await shop_price(uid, int(pcfg["base_cost"]) * (lv + 1))
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            upd = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, uid, cost))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer(f"Недостаточно монет ({fmt_num(cost)} 🪙)", show_alert=True)
            await conn.execute(f"UPDATE vehicle_stats SET {col}={col}+1 WHERE user_id=? AND car_key=?", (uid, ck))
            await conn.commit()
        finally:
            await conn.close()
    await cb_car_card(cq, override_key=ck, toast=f"🔧 {pcfg['name']} прокачан до ур. {lv+1}!")


@router.callback_query(F.data.startswith("eco2:car:sell:"))
async def cb_car_sell(cq: CallbackQuery):
    uid = cq.from_user.id
    ck = cq.data.rsplit(":", 1)[1]
    _, _, car_cat = await get_catalogs()
    ccfg = car_cat.get(ck, {"price": 50000})
    refund = int(ccfg["price"]) * 65 // 100
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            dcur = await conn.execute("DELETE FROM owned_cars WHERE user_id=? AND car_key=?", (uid, ck))
            if int(dcur.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Машина не найдена", show_alert=True)
            await conn.execute("DELETE FROM vehicle_stats WHERE user_id=? AND car_key=?", (uid, ck))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (refund, uid))
            await conn.commit()
        finally:
            await conn.close()
    await cb_car_menu(cq, toast=f"💸 Продано за {fmt_num(refund)} 🪙")


@router.callback_query(F.data == "eco2:car:cols")
async def cb_car_collections(cq: CallbackQuery, toast: str | None = None):
    uid = cq.from_user.id
    _, _, car_cat = await get_catalogs()
    async with db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (uid,)) as cur:
        owned = {str(r["car_key"]) for r in await cur.fetchall()}
    async with db.conn.execute("SELECT collection_key FROM car_collection_claims WHERE user_id=?", (uid,)) as cur:
        claimed = {str(r["collection_key"]) for r in await cur.fetchall()}

    lines = ["🏆 <b>Коллекции автомобилей Aurelian</b>\nСоберите сет машин и получите единоразовую премию + вечный бонус к доходу бизнесов!\n"]
    rows: list[list[Btn]] = []
    for col_key, col in CAR_COLLECTIONS.items():
        req = col["cars"]
        have_cnt = sum(1 for c in req if c in owned)
        car_names = ", ".join(car_cat.get(c, {}).get("name", c) for c in req)
        done = col_key in claimed
        status = "✅ Активирована" if done else f"Прогресс: {have_cnt}/{len(req)}"
        lines.append(
            f"• <b>{col['title']}</b> ({status})\n"
            f"  Состав: {car_names}\n"
            f"  Награда: <b>+{fmt_num(col['reward_coins'])} 🪙</b> и <b>+{col['income_bonus_pct']}% к доходу навсегда</b>"
        )
        if not done and have_cnt == len(req):
            rows.append([Btn(text=f"🎁 Забрать бонус: {col['title']}", callback_data=f"eco2:car:col_claim:{col_key}")])
    rows.append([Btn(text="◀️ В гараж", callback_data="eco2:car:menu")])
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=rows))
    await cq.answer(toast or "")


@router.callback_query(F.data.startswith("eco2:car:col_claim:"))
async def cb_car_collection_claim(cq: CallbackQuery):
    uid = cq.from_user.id
    col_key = cq.data.rsplit(":", 1)[1]
    col = CAR_COLLECTIONS.get(col_key)
    if not col:
        return await cq.answer("Коллекция не найдена", show_alert=True)
    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (uid,)) as cur:
                owned = {str(r["car_key"]) for r in await cur.fetchall()}
            if not all(c in owned for c in col["cars"]):
                await conn.rollback()
                return await cq.answer("Собраны не все автомобили коллекции!", show_alert=True)
            ins = await conn.execute(
                "INSERT OR IGNORE INTO car_collection_claims(user_id, collection_key, reward_coins, bonus_pct, claimed_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (uid, col_key, int(col["reward_coins"]), int(col["income_bonus_pct"]), int(time.time())),
            )
            if int(ins.rowcount or 0) != 1:
                await conn.rollback()
                return await cq.answer("Бонус этой коллекции уже получен!", show_alert=True)
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(col["reward_coins"]), uid))
            if col.get("title_unlock"):
                await conn.execute(
                    "INSERT OR IGNORE INTO player_titles(user_id, title_key, title_label, unlocked_at) VALUES(?, ?, ?, ?)",
                    (uid, f"col_{col_key}", str(col["title_unlock"]), int(time.time())),
                )
            await conn.commit()
        finally:
            await conn.close()
    await cb_car_collections(cq, toast=f"🏆 +{fmt_num(col['reward_coins'])} 🪙 и +{col['income_bonus_pct']}% к доходу!")


# ═════════════════════ РАЗДЕЛ 2: МАРКЕТПЛЕЙС И P2P-СДЕЛКИ ═════════════════════

async def get_market_fee_pct() -> int:
    val = await kv_get("market_fee_pct", 5)
    try:
        return max(0, min(30, int(val)))
    except Exception:
        return 5


async def _extract_and_remove_asset(conn, user_id: int, asset_type: str, asset_key: str, qty: int = 1) -> tuple[bool, str, dict[str, Any]]:
    """Атомарно изымает актив у владельца и возвращает полный JSON-слепок его улучшений/тюнинга!"""
    uid = int(user_id)
    biz_cat, house_cat, car_cat = await get_catalogs()

    if asset_type == "business":
        async with conn.execute("SELECT level, last_claim FROM businesses WHERE user_id=? AND business_key=?", (uid, asset_key)) as cur:
            brow = await cur.fetchone()
        if not brow:
            return False, "Бизнес не найден у владельца", {}
        async with conn.execute("SELECT staff_level, marketing_level, condition_pct FROM business_meta WHERE user_id=? AND business_key=?", (uid, asset_key)) as mcur:
            meta = await mcur.fetchone()
        snap = {
            "title": biz_cat.get(asset_key, {}).get("name", asset_key),
            "level": int(brow["level"] or 1),
            "staff_level": int(meta["staff_level"] or 0) if meta else 0,
            "marketing_level": int(meta["marketing_level"] or 0) if meta else 0,
            "condition_pct": int(meta["condition_pct"] if meta and meta["condition_pct"] is not None else 100),
        }
        dcur = await conn.execute("DELETE FROM businesses WHERE user_id=? AND business_key=?", (uid, asset_key))
        if int(dcur.rowcount or 0) != 1:
            return False, "Бизнес уже передан", {}
        await conn.execute("DELETE FROM business_meta WHERE user_id=? AND business_key=?", (uid, asset_key))
        return True, "OK", snap

    if asset_type == "house":
        async with conn.execute("SELECT 1 FROM owned_houses WHERE user_id=? AND house_key=?", (uid, asset_key)) as cur:
            if not await cur.fetchone():
                return False, "Дом не найден у владельца", {}
        async with conn.execute("SELECT * FROM house_upgrades_v2 WHERE user_id=? AND house_key=?", (uid, asset_key)) as ucur:
            up = await ucur.fetchone()
        mods = {col: (int(up[col] or 0) if up and col in up.keys() else 0) for col in HOUSE_MODULES}
        prestige = int(up["prestige_points"] or 100) if up else 100
        snap = {
            "title": house_cat.get(asset_key, {}).get("name", asset_key),
            "modules": mods,
            "prestige_points": prestige,
        }
        dcur = await conn.execute("DELETE FROM owned_houses WHERE user_id=? AND house_key=?", (uid, asset_key))
        if int(dcur.rowcount or 0) != 1:
            return False, "Дом уже передан", {}
        await conn.execute("DELETE FROM house_upgrades_v2 WHERE user_id=? AND house_key=?", (uid, asset_key))
        return True, "OK", snap

    if asset_type == "car":
        async with conn.execute("SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?", (uid, asset_key)) as cur:
            if not await cur.fetchone():
                return False, "Автомобиль не найден у владельца", {}
        async with conn.execute("SELECT * FROM vehicle_stats WHERE user_id=? AND car_key=?", (uid, asset_key)) as scur:
            st = await scur.fetchone()
        tune = {col: (int(st[col] or 0) if st and col in st.keys() else 0) for col in CAR_TUNE_PARTS}
        snap = {
            "title": car_cat.get(asset_key, {}).get("name", asset_key),
            "tuning": tune,
        }
        dcur = await conn.execute("DELETE FROM owned_cars WHERE user_id=? AND car_key=?", (uid, asset_key))
        if int(dcur.rowcount or 0) != 1:
            return False, "Автомобиль уже передан", {}
        await conn.execute("DELETE FROM vehicle_stats WHERE user_id=? AND car_key=?", (uid, asset_key))
        return True, "OK", snap

    if asset_type == "item":
        async with conn.execute("SELECT qty FROM case_items WHERE user_id=? AND item_id=?", (uid, asset_key)) as cur:
            irow = await cur.fetchone()
        if not irow or int(irow["qty"] or 0) < qty:
            return False, "Недостаточно предметов в инвентаре", {}
        await conn.execute("UPDATE case_items SET qty=qty-? WHERE user_id=? AND item_id=?", (qty, uid, asset_key))
        await conn.execute("DELETE FROM case_items WHERE user_id=? AND item_id=? AND qty<=0", (uid, asset_key))
        icfg = CASE_ITEMS_CATALOG.get(asset_key, {})
        snap = {"title": f"{icfg.get('icon','🏺')} {icfg.get('name', asset_key)}", "rarity": icfg.get("rarity", "common")}
        return True, "OK", snap

    if asset_type == "ticket":
        upd = await conn.execute("UPDATE profiles SET case_tickets=case_tickets-? WHERE user_id=? AND case_tickets>=?", (qty, uid, qty))
        if int(upd.rowcount or 0) != 1:
            return False, "Недостаточно билетов кейсов", {}
        return True, "OK", {"title": f"🎫 Билет кейсов ×{qty}"}

    return False, "Неизвестный тип актива", {}


async def _grant_asset_from_snapshot(conn, target_user_id: int, asset_type: str, asset_key: str, qty: int, snap: dict[str, Any]) -> tuple[bool, str]:
    """Атомарно выдаёт актив получателю со 100% сохранением всех его уровней, модулей и тюнинга!"""
    uid = int(target_user_id)
    now = int(time.time())

    if asset_type == "business":
        async with conn.execute("SELECT 1 FROM businesses WHERE user_id=? AND business_key=?", (uid, asset_key)) as cur:
            if await cur.fetchone():
                return False, "У покупателя уже есть такой же бизнес!"
        await conn.execute(
            "INSERT INTO businesses(user_id, business_key, level, last_claim) VALUES(?, ?, ?, ?)",
            (uid, asset_key, int(snap.get("level", 1)), now),
        )
        await conn.execute(
            "INSERT INTO business_meta(user_id, business_key, staff_level, marketing_level, condition_pct, last_service_at) "
            "VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, business_key) DO UPDATE SET "
            "staff_level=excluded.staff_level, marketing_level=excluded.marketing_level, condition_pct=excluded.condition_pct",
            (uid, asset_key, int(snap.get("staff_level", 0)), int(snap.get("marketing_level", 0)), int(snap.get("condition_pct", 100)), now),
        )
        return True, "OK"

    if asset_type == "house":
        async with conn.execute("SELECT 1 FROM owned_houses WHERE user_id=?", (uid,)) as cur:
            if await cur.fetchone():
                return False, "У получателя уже занят слот дома!"
        await conn.execute("INSERT INTO owned_houses(user_id, house_key, bought_at) VALUES(?, ?, ?)", (uid, asset_key, now))
        mods = snap.get("modules") or {}
        await conn.execute(
            "INSERT INTO house_upgrades_v2(user_id, house_key, garage_lvl, security_lvl, vault_lvl, interior_lvl, solar_lvl, guest_lvl, last_rent_claim, prestige_points) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, house_key) DO UPDATE SET "
            "garage_lvl=excluded.garage_lvl, security_lvl=excluded.security_lvl, vault_lvl=excluded.vault_lvl, "
            "interior_lvl=excluded.interior_lvl, solar_lvl=excluded.solar_lvl, guest_lvl=excluded.guest_lvl, prestige_points=excluded.prestige_points",
            (
                uid, asset_key,
                int(mods.get("garage_lvl", 0)), int(mods.get("security_lvl", 0)), int(mods.get("vault_lvl", 0)),
                int(mods.get("interior_lvl", 0)), int(mods.get("solar_lvl", 0)), int(mods.get("guest_lvl", 0)),
                now, int(snap.get("prestige_points", 100)),
            ),
        )
        return True, "OK"

    if asset_type == "car":
        async with conn.execute("SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?", (uid, asset_key)) as cur:
            if await cur.fetchone():
                return False, "У получателя уже есть такая модель авто!"
        await conn.execute("INSERT INTO owned_cars(user_id, car_key, bought_at) VALUES(?, ?, ?)", (uid, asset_key, now))
        tune = snap.get("tuning") or {}
        await conn.execute(
            "INSERT INTO vehicle_stats(user_id, car_key, engine_lvl, turbo_lvl, suspension_lvl, armor_lvl, nitro_lvl, insurance_lvl) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, car_key) DO UPDATE SET "
            "engine_lvl=excluded.engine_lvl, turbo_lvl=excluded.turbo_lvl, suspension_lvl=excluded.suspension_lvl, "
            "armor_lvl=excluded.armor_lvl, nitro_lvl=excluded.nitro_lvl, insurance_lvl=excluded.insurance_lvl",
            (
                uid, asset_key,
                int(tune.get("engine_lvl", 0)), int(tune.get("turbo_lvl", 0)), int(tune.get("suspension_lvl", 0)),
                int(tune.get("armor_lvl", 0)), int(tune.get("nitro_lvl", 0)), int(tune.get("insurance_lvl", 0)),
            ),
        )
        return True, "OK"

    if asset_type == "item":
        await conn.execute(
            "INSERT INTO case_items(user_id, item_id, qty, first_got) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(user_id, item_id) DO UPDATE SET qty=qty+excluded.qty",
            (uid, asset_key, max(1, int(qty)), now),
        )
        return True, "OK"

    if asset_type == "ticket":
        await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
        await conn.execute("UPDATE profiles SET case_tickets=case_tickets+? WHERE user_id=?", (max(1, int(qty)), uid))
        return True, "OK"

    return False, "Неизвестный тип актива"


def format_snapshot_short(item_type: str, snap: dict[str, Any], qty: int = 1) -> str:
    title = snap.get("title") or item_type
    if item_type == "business":
        return f"{title} [Ур.{snap.get('level',1)}, Перс.{snap.get('staff_level',0)}, Марк.{snap.get('marketing_level',0)}, Сост.{snap.get('condition_pct',100)}%]"
    if item_type == "house":
        mods = snap.get("modules") or {}
        tot = sum(int(v) for v in mods.values())
        return f"{title} [Модули +{tot}/30, ⭐️{snap.get('prestige_points',100)}]"
    if item_type == "car":
        tune = snap.get("tuning") or {}
        tot = sum(int(v) for v in tune.values())
        return f"{title} [Тюнинг +{tot}/30]"
    if qty > 1:
        return f"{title} ×{qty}"
    return str(title)


async def create_market_listing(seller_id: int, item_type: str, item_key: str, price: int, qty: int = 1) -> tuple[bool, str, int]:
    """Выставляет актив на маркетплейс с полным сохранением всех его параметров."""
    uid = int(seller_id)
    price = int(price)
    if price < 100 or price > 500_000_000:
        return False, "Цена должна быть от 100 до 500 000 000 🪙", 0
    fee_pct = await get_market_fee_pct()

    async with user_lock(uid):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            ok, msg, snap = await _extract_and_remove_asset(conn, uid, item_type, item_key, qty=qty)
            if not ok:
                await conn.rollback()
                return False, msg, 0
            now = int(time.time())
            cur = await conn.execute(
                "INSERT INTO marketplace(seller_id, asset_type, asset_key, qty, price, status, created_at) "
                "VALUES(?, ?, ?, ?, ?, 'active', ?)",
                (uid, item_type, item_key, int(qty), price, now),
            )
            listing_id = int(cur.lastrowid)
            await conn.execute(
                "INSERT INTO market_snapshots(listing_id, seller_id, item_type, item_key, qty, price, fee_pct, snapshot_json, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (listing_id, uid, item_type, item_key, int(qty), price, fee_pct, json.dumps(snap, ensure_ascii=False), now),
            )
            await conn.commit()
            return True, f"Лот #{listing_id} выставлен на маркетплейс!", listing_id
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def buy_market_listing(buyer_id: int, listing_id: int) -> tuple[bool, str, dict[str, Any]]:
    """Атомарная покупка лота с комиссией, защитой от двойной покупки и восстановлением всех улучшений!"""
    uid = int(buyer_id)
    lid = int(listing_id)

    async with entity_lock(f"mkt:{lid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute("SELECT * FROM marketplace WHERE id=?", (lid,)) as cur:
                lot = await cur.fetchone()
            if not lot or str(lot["status"]) != "active":
                await conn.rollback()
                return False, "Лот уже куплен другим игроком или снят с продажи!", {}
            seller_id = int(lot["seller_id"])
            if seller_id == uid:
                await conn.rollback()
                return False, "Нельзя купить собственный лот (используйте «Снять с продажи»).", {}

            price = int(lot["price"])
            item_type = str(lot["asset_type"])
            item_key = str(lot["asset_key"])
            qty = int(lot["qty"] or 1)

            async with conn.execute("SELECT fee_pct, snapshot_json FROM market_snapshots WHERE listing_id=?", (lid,)) as scur:
                srow = await scur.fetchone()
            fee_pct = int(srow["fee_pct"]) if srow else await get_market_fee_pct()
            snap = json.loads(srow["snapshot_json"]) if srow and srow["snapshot_json"] else {"title": item_key}

            # 1. Атомарно помечаем лот проданным (защита от гонки)
            m_upd = await conn.execute(
                "UPDATE marketplace SET status='sold', buyer_id=?, sold_at=? WHERE id=? AND status='active'",
                (uid, now, lid),
            )
            if int(m_upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Лот только что купили!", {}

            # 2. Списываем монеты у покупателя
            c_upd = await conn.execute(
                "UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?",
                (price, uid, price),
            )
            if int(c_upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, f"Недостаточно монет ({fmt_num(price)} 🪙)!", {}

            # 3. Передаём предмет со всеми улучшениями/тюнингом покупателю
            ok_grant, grant_msg = await _grant_asset_from_snapshot(conn, uid, item_type, item_key, qty, snap)
            if not ok_grant:
                await conn.rollback()
                return False, grant_msg, {}

            # 4. Удерживаем комиссию и начисляем чистую выручку продавцу
            fee_coins = (price * fee_pct) // 100
            net_seller = max(0, price - fee_coins)
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (seller_id,))
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (net_seller, seller_id))

            title_str = format_snapshot_short(item_type, snap, qty)
            await conn.execute(
                "INSERT INTO market_history(listing_id, kind, seller_id, buyer_id, item_type, item_key, item_title, qty, gross_price, fee_coins, net_seller, snapshot_json, created_at) "
                "VALUES(?, 'market_sale', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (lid, seller_id, uid, item_type, item_key, title_str, qty, price, fee_coins, net_seller, json.dumps(snap, ensure_ascii=False), now),
            )
            await conn.commit()
            return True, f"✅ Куплено: {title_str} за {fmt_num(price)} 🪙!", {
                "listing_id": lid,
                "seller_id": seller_id,
                "buyer_id": uid,
                "gross_price": price,
                "fee_coins": fee_coins,
                "net_seller": net_seller,
                "title": title_str,
            }
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def cancel_market_listing(user_id: int, listing_id: int) -> tuple[bool, str]:
    uid = int(user_id)
    lid = int(listing_id)
    async with entity_lock(f"mkt:{lid}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT * FROM marketplace WHERE id=? AND seller_id=? AND status='active'", (lid, uid)) as cur:
                lot = await cur.fetchone()
            if not lot:
                await conn.rollback()
                return False, "Лот не найден или уже продан."
            async with conn.execute("SELECT snapshot_json FROM market_snapshots WHERE listing_id=?", (lid,)) as scur:
                srow = await scur.fetchone()
            snap = json.loads(srow["snapshot_json"]) if srow and srow["snapshot_json"] else {"title": lot["asset_key"]}

            upd = await conn.execute("UPDATE marketplace SET status='cancelled' WHERE id=? AND status='active'", (lid,))
            if int(upd.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Лот уже не активен."
            ok_grant, gmsg = await _grant_asset_from_snapshot(
                conn, uid, str(lot["asset_type"]), str(lot["asset_key"]), int(lot["qty"] or 1), snap
            )
            if not ok_grant:
                await conn.rollback()
                return False, gmsg
            await conn.commit()
            return True, "Лот снят с продажи, имущество со всеми улучшениями возвращено вам!"
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


# ───────────────────── TELEGRAM-ИНТЕРФЕЙС МАРКЕТПЛЕЙСА ─────────────────────

async def _render_market_home(uid: int, filter_type: str = "all") -> tuple[str, Kb]:
    fee_pct = await get_market_fee_pct()
    where = "WHERE m.status='active'"
    params: list[Any] = []
    if filter_type != "all":
        where += " AND m.asset_type=?"
        params.append(filter_type)

    async with db.conn.execute(
        f"SELECT m.*, s.snapshot_json, u.full_name, u.game_nick "
        f"FROM marketplace m LEFT JOIN market_snapshots s ON s.listing_id = m.id "
        f"LEFT JOIN users u ON u.user_id = m.seller_id "
        f"{where} ORDER BY m.id DESC LIMIT 12",
        tuple(params),
    ) as cur:
        lots = await cur.fetchall()

    lines = [
        "🏪 <b>Маркетплейс Aurelian RP</b>",
        f"Комиссия площадки с продавца: <b>{fee_pct}%</b> | Все улучшения и тюнинг сохраняются 100%!\n",
    ]
    rows: list[list[Btn]] = [
        [
            Btn(text="Все", callback_data="mkt2:flt:all"),
            Btn(text="🚗 Авто", callback_data="mkt2:flt:car"),
            Btn(text="🏡 Дома", callback_data="mkt2:flt:house"),
            Btn(text="🏢 Бизнес", callback_data="mkt2:flt:business"),
            Btn(text="🏺 Вещи", callback_data="mkt2:flt:item"),
        ]
    ]

    if not lots:
        lines.append("<i>В этой категории сейчас нет активных лотов. Станьте первым продавцом!</i>")
    for l in lots:
        snap = json.loads(l["snapshot_json"]) if l["snapshot_json"] else {"title": l["asset_key"]}
        desc = format_snapshot_short(str(l["asset_type"]), snap, int(l["qty"] or 1))
        sname = esc(l["game_nick"] or l["full_name"] or f"ID {l['seller_id']}")
        lines.append(f"• <b>#{l['id']}</b> {esc(desc)} — <b>{fmt_num(l['price'])} 🪙</b> <i>({sname})</i>")
        if int(l["seller_id"]) == uid:
            rows.append([Btn(text=f"↩️ Снять мой лот #{l['id']} ({fmt_num(l['price'])} 🪙)", callback_data=f"mkt2:cancel:{l['id']}")])
        else:
            rows.append([Btn(text=f"🛒 Купить #{l['id']} за {fmt_num(l['price'])} 🪙", callback_data=f"mkt2:buy:{l['id']}")])

    rows.append([
        Btn(text="➕ Выставить на продажу", callback_data="mkt2:sell_menu"),
        Btn(text="📜 История сделок", callback_data="mkt2:hist"),
    ])
    rows.append([
        Btn(text="🤝 P2P-сделки игроков", callback_data="deal2:home"),
        Btn(text="◀️ К Империи", callback_data="eco2:home"),
    ])
    return "\n".join(lines), Kb(inline_keyboard=rows)


@router.message(Command("marketplace", "маркет"))
async def cmd_marketplace_v2(message: Message, state: FSMContext):
    await state.clear()
    txt, kb = await _render_market_home(message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data == "mkt2:home")
async def cb_mkt2_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    txt, kb = await _render_market_home(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("mkt2:flt:"))
async def cb_mkt2_filter(cq: CallbackQuery):
    flt = cq.data.rsplit(":", 1)[1]
    txt, kb = await _render_market_home(cq.from_user.id, filter_type=flt)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data == "mkt2:sell_menu")
async def cb_mkt2_sell_menu(cq: CallbackQuery):
    uid = cq.from_user.id
    biz_cat, house_cat, car_cat = await get_catalogs()
    rows: list[list[Btn]] = []

    async with db.conn.execute("SELECT business_key, level FROM businesses WHERE user_id=?", (uid,)) as cur:
        for r in await cur.fetchall():
            bk = str(r["business_key"])
            nm = biz_cat.get(bk, {}).get("name", bk)
            rows.append([Btn(text=f"🏢 {nm} (Ур.{r['level']})", callback_data=f"mkt2:list_pick:business:{bk}")])

    async with db.conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?", (uid,)) as cur:
        for r in await cur.fetchall():
            hk = str(r["house_key"])
            nm = house_cat.get(hk, {}).get("name", hk)
            rows.append([Btn(text=f"🏡 {nm}", callback_data=f"mkt2:list_pick:house:{hk}")])

    async with db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (uid,)) as cur:
        for r in await cur.fetchall():
            ck = str(r["car_key"])
            nm = car_cat.get(ck, {}).get("name", ck)
            rows.append([Btn(text=f"🚗 {nm}", callback_data=f"mkt2:list_pick:car:{ck}")])

    async with db.conn.execute("SELECT item_id, qty FROM case_items WHERE user_id=? AND qty>0 LIMIT 8", (uid,)) as cur:
        for r in await cur.fetchall():
            iid = str(r["item_id"])
            ic = CASE_ITEMS_CATALOG.get(iid, {})
            rows.append([Btn(text=f"{ic.get('icon','🏺')} {ic.get('name',iid)} (в наличии {r['qty']})", callback_data=f"mkt2:list_pick:item:{iid}")])

    rows.append([Btn(text="◀️ Назад в маркетплейс", callback_data="mkt2:home")])
    txt = (
        "🏷 <b>Выставление имущества на Маркетплейс</b>\n\n"
        "Выберите ваш бизнес, дом, автомобиль или коллекционный предмет. "
        "Все уровни улучшений и тюнинга будут сохранены и переданы покупателю!"
    )
    await safe_edit(cq.message, txt, Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("mkt2:list_pick:"))
async def cb_mkt2_list_pick(cq: CallbackQuery, state: FSMContext):
    _, _, itype, ikey = cq.data.split(":", 3)
    fee_pct = await get_market_fee_pct()
    await state.update_data(mkt_itype=itype, mkt_ikey=ikey)
    await state.set_state(MarketDealFSM.market_price)
    await safe_edit(
        cq.message,
        f"💰 <b>Укажите цену продажи в монетах 🪙</b>\n\n"
        f"Актив: <code>{esc(itype)}:{esc(ikey)}</code>\n"
        f"Комиссия маркетплейса при продаже: <b>{fee_pct}%</b>.\n\n"
        "Отправьте число (например: <code>150000</code>):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="mkt2:home")]]),
    )
    await cq.answer()


@router.message(MarketDealFSM.market_price)
async def msg_mkt2_price(message: Message, state: FSMContext):
    raw = (message.text or "").replace(" ", "").replace("_", "").strip()
    if not raw.isdigit():
        return await message.answer("Введите целое число монет (например: 150000).")
    price = int(raw)
    data = await state.get_data()
    await state.clear()
    ok, msg, _ = await create_market_listing(
        message.from_user.id, str(data.get("mkt_itype")), str(data.get("mkt_ikey")), price
    )
    txt, kb = await _render_market_home(message.from_user.id)
    await message.answer(f"{'✅' if ok else '⚠️'} <b>{esc(msg)}</b>\n\n{txt}", reply_markup=kb)


@router.callback_query(F.data.startswith("mkt2:buy:"))
async def cb_mkt2_buy(cq: CallbackQuery):
    lid = int(cq.data.rsplit(":", 1)[1])
    ok, msg, info = await buy_market_listing(cq.from_user.id, lid)
    if not ok:
        return await cq.answer(msg, show_alert=True)
    # Уведомляем продавца в ЛС
    try:
        await cq.bot.send_message(
            info["seller_id"],
            f"🏪 <b>Ваш лот #{lid} продан на Маркетплейсе!</b>\n"
            f"• Предмет: <b>{esc(info['title'])}</b>\n"
            f"• Цена сделки: {fmt_num(info['gross_price'])} 🪙\n"
            f"• Комиссия площадки: −{fmt_num(info['fee_coins'])} 🪙\n"
            f"• Чистыми зачислено: <b>+{fmt_num(info['net_seller'])} 🪙</b>",
        )
    except Exception:
        pass
    txt, kb = await _render_market_home(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("mkt2:cancel:"))
async def cb_mkt2_cancel(cq: CallbackQuery):
    lid = int(cq.data.rsplit(":", 1)[1])
    ok, msg = await cancel_market_listing(cq.from_user.id, lid)
    txt, kb = await _render_market_home(cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data == "mkt2:hist")
async def cb_mkt2_history(cq: CallbackQuery):
    uid = cq.from_user.id
    async with db.conn.execute(
        "SELECT * FROM market_history WHERE seller_id=? OR buyer_id=? ORDER BY id DESC LIMIT 15",
        (uid, uid),
    ) as cur:
        rows = await cur.fetchall()
    lines = ["📜 <b>История ваших рыночных и P2P-сделок</b>\n"]
    if not rows:
        lines.append("У вас пока нет завершённых сделок.")
    for r in rows:
        role = "Продажа" if int(r["seller_id"]) == uid else "Покупка"
        if str(r["kind"]) == "p2p_deal":
            lines.append(f"• 🤝 <b>P2P #{r['listing_id']}</b> ({fmt_dt(r['created_at'])}): {esc(r['item_title'])}")
        else:
            lines.append(
                f"• 🏪 <b>{role} #{r['listing_id']}</b> ({fmt_dt(r['created_at'])}): {esc(r['item_title'])} — "
                f"{fmt_num(r['gross_price'])} 🪙 (комиссия {fmt_num(r['fee_coins'])} 🪙)"
            )
    await safe_edit(cq.message, "\n".join(lines), Kb(inline_keyboard=[[Btn(text="◀️ В маркетплейс", callback_data="mkt2:home")]]))
    await cq.answer()


# ───────────────────── ЗАЩИЩЁННЫЕ P2P-СДЕЛКИ МЕЖДУ ИГРОКАМИ ─────────────────────

async def create_p2p_deal(initiator_id: int, partner_id: int) -> tuple[bool, str, int]:
    if int(initiator_id) == int(partner_id):
        return False, "Нельзя создать сделку с самим собой!", 0
    now = int(time.time())
    cur = await db.conn.execute(
        "INSERT INTO p2p_deals(initiator_id, partner_id, status, created_at) VALUES(?, ?, 'open', ?)",
        (int(initiator_id), int(partner_id), now),
    )
    await db.conn.commit()
    return True, "Сделка создана", int(cur.lastrowid)


async def set_p2p_deal_offer(
    deal_id: int,
    actor_id: int,
    coins: int | None = None,
    gems: int | None = None,
    asset_type: str | None = None,
    asset_key: str | None = None,
) -> tuple[bool, str]:
    """Обновляет вклад стороны в сделку и сбрасывает галочки подтверждения обеих сторон."""
    did = int(deal_id)
    uid = int(actor_id)
    async with entity_lock(f"deal:{did}"):
        async with db.conn.execute("SELECT * FROM p2p_deals WHERE id=?", (did,)) as cur:
            deal = await cur.fetchone()
        if not deal or str(deal["status"]) != "open":
            return False, "Сделка уже закрыта."
        if uid == int(deal["initiator_id"]):
            pref = "init"
        elif uid == int(deal["partner_id"]):
            pref = "part"
        else:
            return False, "Вы не участник этой сделки."

        updates: list[str] = ["init_confirmed=0", "part_confirmed=0"]
        params: list[Any] = []
        if coins is not None:
            updates.append(f"{pref}_coins=?")
            params.append(max(0, int(coins)))
        if gems is not None:
            updates.append(f"{pref}_gems=?")
            params.append(max(0, int(gems)))
        if asset_type is not None and asset_key is not None:
            updates.append(f"{pref}_asset_type=?")
            updates.append(f"{pref}_asset_key=?")
            params.extend([str(asset_type), str(asset_key)])
        params.append(did)
        await db.conn.execute(f"UPDATE p2p_deals SET {', '.join(updates)} WHERE id=?", tuple(params))
        await db.conn.commit()
        return True, "Условия сделки обновлены (подтверждения сброшены для защиты)."


async def confirm_and_execute_p2p_deal(deal_id: int, actor_id: int) -> tuple[bool, str, bool]:
    """Подтверждает сделку со стороны игрока. Когда оба подтвердили — атомарно обменивает активы и валюту!"""
    did = int(deal_id)
    uid = int(actor_id)

    async with entity_lock(f"deal:{did}"):
        conn = await open_tx_conn()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT * FROM p2p_deals WHERE id=?", (did,)) as cur:
                d = await cur.fetchone()
            if not d or str(d["status"]) != "open":
                await conn.rollback()
                return False, "Сделка уже завершена или отменена.", False

            init_id = int(d["initiator_id"])
            part_id = int(d["partner_id"])
            if uid not in (init_id, part_id):
                await conn.rollback()
                return False, "Вы не участник сделки.", False

            init_conf = 1 if uid == init_id else int(d["init_confirmed"])
            part_conf = 1 if uid == part_id else int(d["part_confirmed"])

            if not (init_conf == 1 and part_conf == 1):
                await conn.execute(
                    "UPDATE p2p_deals SET init_confirmed=?, part_confirmed=? WHERE id=?",
                    (init_conf, part_conf, did),
                )
                await conn.commit()
                return True, "✅ Ваше подтверждение принято! Ожидаем подтверждение второго игрока.", False

            # ОБЕ стороны подтвердили — проводим атомарный обмен!
            now = int(time.time())
            ic, ig = int(d["init_coins"]), int(d["init_gems"])
            pc, pg = int(d["part_coins"]), int(d["part_gems"])

            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (init_id,))
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (part_id,))

            if ic > 0:
                u1 = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (ic, init_id, ic))
                if int(u1.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, "У инициатора недостаточно монет для сделки!", False
            if pc > 0:
                u2 = await conn.execute("UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?", (pc, part_id, pc))
                if int(u2.rowcount or 0) != 1:
                    await conn.rollback()
                    return False, "У партнёра недостаточно монет для сделки!", False

            if ig > 0:
                await add_gems(init_id, -ig, conn=conn)
            if pg > 0:
                await add_gems(part_id, -pg, conn=conn)

            # Изымаем оба актива сначала (чтобы освободить слот при обмене дом-на-дом!)
            snap_init: dict[str, Any] = {}
            snap_part: dict[str, Any] = {}
            if d["init_asset_type"] and d["init_asset_key"]:
                ok_i, msg_i, snap_init = await _extract_and_remove_asset(conn, init_id, str(d["init_asset_type"]), str(d["init_asset_key"]))
                if not ok_i:
                    await conn.rollback()
                    return False, f"Инициатор: {msg_i}", False
            if d["part_asset_type"] and d["part_asset_key"]:
                ok_p, msg_p, snap_part = await _extract_and_remove_asset(conn, part_id, str(d["part_asset_type"]), str(d["part_asset_key"]))
                if not ok_p:
                    await conn.rollback()
                    return False, f"Партнёр: {msg_p}", False

            # Начисляем активы и валюту встречно
            if d["init_asset_type"] and d["init_asset_key"]:
                ok_gi, m_gi = await _grant_asset_from_snapshot(conn, part_id, str(d["init_asset_type"]), str(d["init_asset_key"]), 1, snap_init)
                if not ok_gi:
                    await conn.rollback()
                    return False, m_gi, False
            if d["part_asset_type"] and d["part_asset_key"]:
                ok_gp, m_gp = await _grant_asset_from_snapshot(conn, init_id, str(d["part_asset_type"]), str(d["part_asset_key"]), 1, snap_part)
                if not ok_gp:
                    await conn.rollback()
                    return False, m_gp, False

            if ic > 0:
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (ic, part_id))
            if pc > 0:
                await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (pc, init_id))
            if ig > 0:
                await add_gems(part_id, ig, conn=conn)
            if pg > 0:
                await add_gems(init_id, pg, conn=conn)

            upd_st = await conn.execute(
                "UPDATE p2p_deals SET status='completed', init_confirmed=1, part_confirmed=1, "
                "init_snapshot=?, part_snapshot=?, resolved_at=? WHERE id=? AND status='open'",
                (json.dumps(snap_init, ensure_ascii=False), json.dumps(snap_part, ensure_ascii=False), now, did),
            )
            if int(upd_st.rowcount or 0) != 1:
                await conn.rollback()
                return False, "Сделка уже обработана.", False

            summary = f"Игрок {init_id} ⇄ Игрок {part_id} ({ic}🪙/{ig}💠 ⇄ {pc}🪙/{pg}💠)"
            await conn.execute(
                "INSERT INTO market_history(listing_id, kind, seller_id, buyer_id, item_type, item_key, item_title, qty, gross_price, fee_coins, net_seller, snapshot_json, created_at) "
                "VALUES(?, 'p2p_deal', ?, ?, 'p2p', 'swap', ?, 1, ?, 0, ?, '{}', ?)",
                (did, init_id, part_id, summary, ic + pc, ic + pc, now),
            )
            await conn.commit()
            return True, "🤝 Сделка успешно завершена! Имущество и валюта переданы обеим сторонам.", True
        except ValueError as ve:
            await conn.rollback()
            return False, str(ve), False
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()


async def _render_deal_card(did: int, viewer_id: int) -> tuple[str, Kb]:
    async with db.conn.execute("SELECT * FROM p2p_deals WHERE id=?", (did,)) as cur:
        d = await cur.fetchone()
    if not d:
        return "Сделка не найдена.", Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="deal2:home")]])
    init_id, part_id = int(d["initiator_id"]), int(d["partner_id"])
    st = str(d["status"])

    def side_desc(c: int, g: int, at: str, ak: str) -> str:
        parts = []
        if c > 0:
            parts.append(f"{fmt_num(c)} 🪙")
        if g > 0:
            parts.append(f"{fmt_num(g)} 💠")
        if at and ak:
            parts.append(f"{at}:{ak}")
        return " + ".join(parts) if parts else "ничего не добавлено"

    txt = (
        f"🤝 <b>Защищённая P2P-сделка #{did}</b>\n"
        f"Статус: <b>{st.upper()}</b>\n\n"
        f"👤 Инициатор (<code>{init_id}</code>) [{'✅' if d['init_confirmed'] else '⏳'}]:\n"
        f"  └ {esc(side_desc(d['init_coins'], d['init_gems'], d['init_asset_type'], d['init_asset_key']))}\n\n"
        f"👤 Партнёр (<code>{part_id}</code>) [{'✅' if d['part_confirmed'] else '⏳'}]:\n"
        f"  └ {esc(side_desc(d['part_coins'], d['part_gems'], d['part_asset_type'], d['part_asset_key']))}\n\n"
        "<i>Все улучшения домов, уровни бизнесов и тюнинг авто сохраняются при обмене автоматически!</i>"
    )
    rows: list[list[Btn]] = []
    if st == "open" and viewer_id in (init_id, part_id):
        rows.append([
            Btn(text="🪙 Указать монеты", callback_data=f"deal2:coins:{did}"),
            Btn(text="💠 Указать кристаллы", callback_data=f"deal2:gems:{did}"),
        ])
        rows.append([Btn(text="🚗/🏡/🏢 Выбрать моё имущество", callback_data=f"deal2:asset_menu:{did}")])
        rows.append([
            Btn(text="✅ Подтвердить обмен", callback_data=f"deal2:confirm:{did}"),
            Btn(text="❌ Отменить", callback_data=f"deal2:cancel:{did}"),
        ])
    rows.append([Btn(text="🔄 Обновить карточку", callback_data=f"deal2:view:{did}")])
    rows.append([Btn(text="◀️ К списку сделок", callback_data="deal2:home")])
    return txt, Kb(inline_keyboard=rows)


@router.message(Command("deals", "сделки"))
async def cmd_deals_v2(message: Message, state: FSMContext):
    await state.clear()
    await _send_deals_home(message.from_user.id, message=message)


async def _send_deals_home(uid: int, message: Message | None = None, cq: CallbackQuery | None = None):
    async with db.conn.execute(
        "SELECT * FROM p2p_deals WHERE (initiator_id=? OR partner_id=?) ORDER BY id DESC LIMIT 10",
        (uid, uid),
    ) as cur:
        rows = await cur.fetchall()
    lines = [
        "🤝 <b>Центр P2P-сделок между игроками</b>\n",
        "Проводите прямой защищённый обмен автомобилями (с тюнингом), домами (с модулями), бизнесами, монетами и кристаллами без риска обмана!\n",
    ]
    kb_rows: list[list[Btn]] = [[Btn(text="➕ Создать новую сделку", callback_data="deal2:new")]]
    for r in rows:
        icon = "🟢" if r["status"] == "open" else ("✅" if r["status"] == "completed" else "🚫")
        other = r["partner_id"] if int(r["initiator_id"]) == uid else r["initiator_id"]
        lines.append(f"{icon} <b>Сделка #{r['id']}</b> с игроком <code>{other}</code> — {r['status']}")
        kb_rows.append([Btn(text=f"{icon} Открыть сделку #{r['id']}", callback_data=f"deal2:view:{r['id']}")])
    kb_rows.append([
        Btn(text="🏪 Маркетплейс", callback_data="mkt2:home"),
        Btn(text="◀️ К Империи", callback_data="eco2:home"),
    ])
    kb = Kb(inline_keyboard=kb_rows)
    if cq:
        await safe_edit(cq.message, "\n".join(lines), kb)
    elif message:
        await message.answer("\n".join(lines), reply_markup=kb)


@router.callback_query(F.data == "deal2:home")
async def cb_deal2_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await _send_deals_home(cq.from_user.id, cq=cq)
    await cq.answer()


@router.callback_query(F.data == "deal2:new")
async def cb_deal2_new(cq: CallbackQuery, state: FSMContext):
    await state.set_state(MarketDealFSM.deal_partner_id)
    await safe_edit(
        cq.message,
        "🤝 <b>Создание P2P-сделки</b>\n\nОтправьте Telegram ID второго игрока (числом):",
        Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="deal2:home")]]),
    )
    await cq.answer()


@router.message(MarketDealFSM.deal_partner_id)
async def msg_deal2_partner(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("Отправьте числовой Telegram ID игрока.")
    pid = int(raw)
    await state.clear()
    ok, msg, did = await create_p2p_deal(message.from_user.id, pid)
    if not ok:
        return await message.answer(f"⚠️ {esc(msg)}")
    try:
        await message.bot.send_message(
            pid,
            f"🤝 Игрок <code>{message.from_user.id}</code> пригласил вас в защищённую сделку <b>#{did}</b>!",
            reply_markup=Kb(inline_keyboard=[[Btn(text=f"🤝 Открыть сделку #{did}", callback_data=f"deal2:view:{did}")]]),
        )
    except Exception:
        pass
    txt, kb = await _render_deal_card(did, message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("deal2:view:"))
async def cb_deal2_view(cq: CallbackQuery):
    did = int(cq.data.rsplit(":", 1)[1])
    txt, kb = await _render_deal_card(did, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer()


@router.callback_query(F.data.startswith("deal2:coins:"))
async def cb_deal2_coins(cq: CallbackQuery, state: FSMContext):
    did = int(cq.data.rsplit(":", 1)[1])
    await state.update_data(deal_id=did)
    await state.set_state(MarketDealFSM.deal_coins_input)
    await safe_edit(
        cq.message,
        f"🪙 Введите сумму монет для добавления в сделку #{did} (0 — убрать монеты):",
        Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"deal2:view:{did}")]]),
    )
    await cq.answer()


@router.message(MarketDealFSM.deal_coins_input)
async def msg_deal2_coins(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("Введите неотрицательное число.")
    did = int((await state.get_data()).get("deal_id", 0))
    await state.clear()
    await set_p2p_deal_offer(did, message.from_user.id, coins=int(raw))
    txt, kb = await _render_deal_card(did, message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("deal2:gems:"))
async def cb_deal2_gems(cq: CallbackQuery, state: FSMContext):
    did = int(cq.data.rsplit(":", 1)[1])
    await state.update_data(deal_id=did)
    await state.set_state(MarketDealFSM.deal_gems_input)
    await safe_edit(
        cq.message,
        f"💠 Введите количество кристаллов для сделки #{did} (0 — убрать):",
        Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data=f"deal2:view:{did}")]]),
    )
    await cq.answer()


@router.message(MarketDealFSM.deal_gems_input)
async def msg_deal2_gems(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("Введите неотрицательное число.")
    did = int((await state.get_data()).get("deal_id", 0))
    await state.clear()
    await set_p2p_deal_offer(did, message.from_user.id, gems=int(raw))
    txt, kb = await _render_deal_card(did, message.from_user.id)
    await message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("deal2:asset_menu:"))
async def cb_deal2_asset_menu(cq: CallbackQuery):
    uid = cq.from_user.id
    did = int(cq.data.rsplit(":", 1)[1])
    biz_cat, house_cat, car_cat = await get_catalogs()
    rows: list[list[Btn]] = [[Btn(text="🚫 Без имущества", callback_data=f"deal2:set_asset:{did}::")]]
    async with db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (uid,)) as cur:
        for r in await cur.fetchall():
            ck = str(r["car_key"])
            rows.append([Btn(text=f"🚗 {car_cat.get(ck,{}).get('name',ck)}", callback_data=f"deal2:set_asset:{did}:car:{ck}")])
    async with db.conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?", (uid,)) as cur:
        for r in await cur.fetchall():
            hk = str(r["house_key"])
            rows.append([Btn(text=f"🏡 {house_cat.get(hk,{}).get('name',hk)}", callback_data=f"deal2:set_asset:{did}:house:{hk}")])
    async with db.conn.execute("SELECT business_key FROM businesses WHERE user_id=?", (uid,)) as cur:
        for r in await cur.fetchall():
            bk = str(r["business_key"])
            rows.append([Btn(text=f"🏢 {biz_cat.get(bk,{}).get('name',bk)}", callback_data=f"deal2:set_asset:{did}:business:{bk}")])
    rows.append([Btn(text="◀️ К сделке", callback_data=f"deal2:view:{did}")])
    await safe_edit(cq.message, f"📦 Выберите имущество для передачи в сделке #{did}:", Kb(inline_keyboard=rows))
    await cq.answer()


@router.callback_query(F.data.startswith("deal2:set_asset:"))
async def cb_deal2_set_asset(cq: CallbackQuery):
    _, _, did_s, atype, akey = cq.data.split(":", 4)
    did = int(did_s)
    await set_p2p_deal_offer(did, cq.from_user.id, asset_type=atype, asset_key=akey)
    txt, kb = await _render_deal_card(did, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer("Имущество обновлено")


@router.callback_query(F.data.startswith("deal2:confirm:"))
async def cb_deal2_confirm(cq: CallbackQuery):
    did = int(cq.data.rsplit(":", 1)[1])
    ok, msg, completed = await confirm_and_execute_p2p_deal(did, cq.from_user.id)
    txt, kb = await _render_deal_card(did, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer(msg, show_alert=True)


@router.callback_query(F.data.startswith("deal2:cancel:"))
async def cb_deal2_cancel(cq: CallbackQuery):
    did = int(cq.data.rsplit(":", 1)[1])
    await db.conn.execute(
        "UPDATE p2p_deals SET status='cancelled', resolved_at=? WHERE id=? AND status='open' AND (initiator_id=? OR partner_id=?)",
        (int(time.time()), did, cq.from_user.id, cq.from_user.id),
    )
    await db.conn.commit()
    txt, kb = await _render_deal_card(did, cq.from_user.id)
    await safe_edit(cq.message, txt, kb)
    await cq.answer("Сделка отменена")
