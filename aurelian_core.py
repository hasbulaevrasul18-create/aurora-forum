"""Ядро расширений Aurelian RP Bot: схемы таблиц, блокировки конкурентности,
атомарные транзакции, идемпотентный реестр начислений и динамические настройки.

Строго сохраняет все существующие таблицы и данные (SQLite + Turso / libSQL).
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict
from typing import Any

import config
from db import db

_USER_LOCKS: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_ENTITY_LOCKS: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def user_lock(user_id: int) -> asyncio.Lock:
    return _USER_LOCKS[int(user_id)]


def entity_lock(key: str) -> asyncio.Lock:
    return _ENTITY_LOCKS[str(key)]


async def open_tx_conn():
    """Открывает изолированное транзакционное соединение (SQLite или Turso)."""
    if getattr(db, "conn", None) is not None and getattr(db, "backend", "sqlite") != "turso":
        try:
            await db.conn.commit()
        except Exception:
            pass
    return await db._vip_connection()


async def ensure_column(table: str, col: str, ddl_tail: str) -> None:
    try:
        async with db.conn.execute(f"PRAGMA table_info({table})") as cur:
            cols = {str(r["name"]) for r in await cur.fetchall()}
        if col not in cols:
            await db.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl_tail}")
            await db.conn.commit()
    except Exception:
        pass


AURELIAN_SCHEMA_SQL = """
-- Динамические настройки админ-панели (переживают перезапуск)
CREATE TABLE IF NOT EXISTS aurelian_kv (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL,
    updated_at INTEGER DEFAULT 0
);

-- Премиальная валюта (Кристаллы Aurelian 💠) и бонусные счётчики
CREATE TABLE IF NOT EXISTS aurelian_wallets (
    user_id INTEGER PRIMARY KEY,
    gems INTEGER NOT NULL DEFAULT 0,
    total_gems_earned INTEGER NOT NULL DEFAULT 0,
    total_gems_spent INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

-- Идемпотентный реестр выплат, платежей, наград и покупок (защита от двойного начисления)
CREATE TABLE IF NOT EXISTS aurelian_idempotency (
    idem_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);

-- Раздел 0: Управление Android-лаунчером Aurelian
CREATE TABLE IF NOT EXISTS launcher_news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tag TEXT NOT NULL DEFAULT 'НОВОСТЬ',
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    date_label TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL
);

-- Раздел 1: Расширенная экономика (расходы бизнесов, персонал, состояние, история дохода, дома, авто-коллекции)
CREATE TABLE IF NOT EXISTS economy_admin_overrides (
    entity_type TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    title TEXT,
    price INTEGER,
    income INTEGER,
    expenses INTEGER,
    max_level INTEGER,
    enabled INTEGER DEFAULT 1,
    PRIMARY KEY (entity_type, entity_key)
);

CREATE TABLE IF NOT EXISTS business_meta (
    user_id INTEGER NOT NULL,
    business_key TEXT NOT NULL,
    staff_level INTEGER NOT NULL DEFAULT 0,
    marketing_level INTEGER NOT NULL DEFAULT 0,
    condition_pct INTEGER NOT NULL DEFAULT 100,
    last_service_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, business_key)
);

CREATE TABLE IF NOT EXISTS business_income_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    gross_coins INTEGER NOT NULL,
    expenses_coins INTEGER NOT NULL,
    house_bonus_coins INTEGER NOT NULL DEFAULT 0,
    net_coins INTEGER NOT NULL,
    vip_bonus_pct INTEGER NOT NULL DEFAULT 0,
    car_col_bonus_pct INTEGER NOT NULL DEFAULT 0,
    clan_bonus_pct INTEGER NOT NULL DEFAULT 0,
    details TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_biz_inc_hist_user ON business_income_history(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS house_upgrades_v2 (
    user_id INTEGER NOT NULL,
    house_key TEXT NOT NULL,
    garage_lvl INTEGER NOT NULL DEFAULT 0,
    security_lvl INTEGER NOT NULL DEFAULT 0,
    vault_lvl INTEGER NOT NULL DEFAULT 0,
    interior_lvl INTEGER NOT NULL DEFAULT 0,
    solar_lvl INTEGER NOT NULL DEFAULT 0,
    guest_lvl INTEGER NOT NULL DEFAULT 0,
    last_rent_claim INTEGER NOT NULL DEFAULT 0,
    prestige_points INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, house_key)
);

CREATE TABLE IF NOT EXISTS car_collection_claims (
    user_id INTEGER NOT NULL,
    collection_key TEXT NOT NULL,
    reward_coins INTEGER NOT NULL DEFAULT 0,
    bonus_pct INTEGER NOT NULL DEFAULT 0,
    claimed_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, collection_key)
);

-- Раздел 2: Маркетплейс с сохранением всех параметров и P2P-сделки между игроками
CREATE TABLE IF NOT EXISTS market_snapshots (
    listing_id INTEGER PRIMARY KEY,
    seller_id INTEGER NOT NULL,
    item_type TEXT NOT NULL,
    item_key TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    price INTEGER NOT NULL,
    fee_pct INTEGER NOT NULL DEFAULT 5,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS market_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL,
    seller_id INTEGER NOT NULL,
    buyer_id INTEGER NOT NULL,
    item_type TEXT NOT NULL,
    item_key TEXT NOT NULL,
    item_title TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL DEFAULT 1,
    gross_price INTEGER NOT NULL DEFAULT 0,
    fee_coins INTEGER NOT NULL DEFAULT 0,
    net_seller INTEGER NOT NULL DEFAULT 0,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_hist_users ON market_history(seller_id, buyer_id, created_at DESC);

CREATE TABLE IF NOT EXISTS p2p_deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    initiator_id INTEGER NOT NULL,
    partner_id INTEGER NOT NULL,
    init_coins INTEGER NOT NULL DEFAULT 0,
    init_gems INTEGER NOT NULL DEFAULT 0,
    init_asset_type TEXT NOT NULL DEFAULT '',
    init_asset_key TEXT NOT NULL DEFAULT '',
    init_snapshot TEXT NOT NULL DEFAULT '{}',
    part_coins INTEGER NOT NULL DEFAULT 0,
    part_gems INTEGER NOT NULL DEFAULT 0,
    part_asset_type TEXT NOT NULL DEFAULT '',
    part_asset_key TEXT NOT NULL DEFAULT '',
    part_snapshot TEXT NOT NULL DEFAULT '{}',
    init_confirmed INTEGER NOT NULL DEFAULT 0,
    part_confirmed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft',
    created_at INTEGER NOT NULL,
    resolved_at INTEGER NOT NULL DEFAULT 0
);

-- Раздел 3: Наборы, спецпредложения, реферальные рубежи и расширенные промокоды
CREATE TABLE IF NOT EXISTS special_offers (
    offer_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    cost_currency TEXT NOT NULL DEFAULT 'rub',
    cost_amount INTEGER NOT NULL,
    coins_reward INTEGER NOT NULL DEFAULT 0,
    gems_reward INTEGER NOT NULL DEFAULT 0,
    vip_days INTEGER NOT NULL DEFAULT 0,
    tickets_reward INTEGER NOT NULL DEFAULT 0,
    one_time INTEGER NOT NULL DEFAULT 1,
    expires_at INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS special_offer_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    offer_key TEXT NOT NULL,
    currency TEXT NOT NULL,
    paid_amount INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offer_purch_user ON special_offer_purchases(user_id, offer_key);

CREATE TABLE IF NOT EXISTS promo_codes_v2 (
    code TEXT PRIMARY KEY,
    coins INTEGER NOT NULL DEFAULT 0,
    rub INTEGER NOT NULL DEFAULT 0,
    gems INTEGER NOT NULL DEFAULT 0,
    vip_days INTEGER NOT NULL DEFAULT 0,
    tickets INTEGER NOT NULL DEFAULT 0,
    xp INTEGER NOT NULL DEFAULT 0,
    max_uses INTEGER NOT NULL DEFAULT 100,
    used_count INTEGER NOT NULL DEFAULT 0,
    expires_at INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS promo_uses_v2 (
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    used_at INTEGER NOT NULL,
    PRIMARY KEY (code, user_id)
);

CREATE TABLE IF NOT EXISTS referral_milestone_claims (
    user_id INTEGER NOT NULL,
    milestone INTEGER NOT NULL,
    claimed_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, milestone)
);

-- Раздел 4: Настройки кейсов, шансов выпадения и бонусов коллекций
CREATE TABLE IF NOT EXISTS case_admin_overrides (
    case_key TEXT PRIMARY KEY,
    category TEXT NOT NULL DEFAULT 'classic',
    price_override INTEGER,
    cooldown_override INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    loot_weights_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS case_collection_claims (
    user_id INTEGER NOT NULL,
    collection_key TEXT NOT NULL,
    reward_coins INTEGER NOT NULL DEFAULT 0,
    reward_gems INTEGER NOT NULL DEFAULT 0,
    bonus_type TEXT NOT NULL DEFAULT '',
    bonus_val INTEGER NOT NULL DEFAULT 0,
    claimed_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, collection_key)
);

CREATE TABLE IF NOT EXISTS case_drop_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    case_key TEXT NOT NULL,
    reward_kind TEXT NOT NULL DEFAULT 'coins',
    reward_label TEXT NOT NULL DEFAULT '',
    reward_value INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_drop_hist_user ON case_drop_history(user_id, id DESC);

CREATE TABLE IF NOT EXISTS vehicle_stats (
    user_id INTEGER NOT NULL,
    car_key TEXT NOT NULL,
    mileage INTEGER DEFAULT 0,
    tuning TEXT DEFAULT '{}',
    insurance_until INTEGER DEFAULT 0,
    condition INTEGER DEFAULT 100,
    garage_slot INTEGER DEFAULT 0,
    engine_lvl INTEGER NOT NULL DEFAULT 0,
    turbo_lvl INTEGER NOT NULL DEFAULT 0,
    suspension_lvl INTEGER NOT NULL DEFAULT 0,
    armor_lvl INTEGER NOT NULL DEFAULT 0,
    nitro_lvl INTEGER NOT NULL DEFAULT 0,
    insurance_lvl INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(user_id, car_key)
);

-- Раздел 5: Кланы (ровно 5 рангов, права, индивидуальные зарплаты, авто-войны, рейтинг)
CREATE TABLE IF NOT EXISTS clan_rank_permissions (
    clan_id INTEGER NOT NULL,
    rank_key TEXT NOT NULL CHECK (rank_key IN ('member','veteran','officer','deputy','owner')),
    can_accept_apps INTEGER NOT NULL DEFAULT 0,
    can_kick INTEGER NOT NULL DEFAULT 0,
    can_set_rank INTEGER NOT NULL DEFAULT 0,
    can_withdraw INTEGER NOT NULL DEFAULT 0,
    can_shop INTEGER NOT NULL DEFAULT 0,
    can_war INTEGER NOT NULL DEFAULT 0,
    can_quests INTEGER NOT NULL DEFAULT 0,
    daily_salary INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (clan_id, rank_key)
);

CREATE TABLE IF NOT EXISTS clan_member_salary_claims (
    clan_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    day_key TEXT NOT NULL,
    rank_key TEXT NOT NULL,
    amount INTEGER NOT NULL,
    claimed_at INTEGER NOT NULL,
    PRIMARY KEY (clan_id, user_id, day_key)
);

CREATE TABLE IF NOT EXISTS clan_war_strikes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    war_id INTEGER NOT NULL,
    clan_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    power INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clan_war_strikes ON clan_war_strikes(war_id, user_id);

CREATE TABLE IF NOT EXISTS clan_war_ratings (
    clan_id INTEGER PRIMARY KEY,
    elo INTEGER NOT NULL DEFAULT 1000,
    wins INTEGER NOT NULL DEFAULT 0,
    losses INTEGER NOT NULL DEFAULT 0,
    draws INTEGER NOT NULL DEFAULT 0,
    territories_captured INTEGER NOT NULL DEFAULT 0
);

-- Раздел 6: Титулы, квесты (день/неделя/сезон) и Season Pass 1..100 с историей
CREATE TABLE IF NOT EXISTS player_titles (
    user_id INTEGER NOT NULL,
    title_key TEXT NOT NULL,
    title_label TEXT NOT NULL,
    unlocked_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, title_key)
);

CREATE TABLE IF NOT EXISTS player_active_title (
    user_id INTEGER PRIMARY KEY,
    title_key TEXT NOT NULL DEFAULT '',
    title_label TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aurelian_quests_progress (
    user_id INTEGER NOT NULL,
    period_scope TEXT NOT NULL,
    quest_key TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    claimed INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, period_scope, quest_key)
);

CREATE TABLE IF NOT EXISTS season_pass_state (
    user_id INTEGER NOT NULL,
    season_id INTEGER NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, season_id)
);

CREATE TABLE IF NOT EXISTS season_pass_claims_100 (
    user_id INTEGER NOT NULL,
    season_id INTEGER NOT NULL,
    level_num INTEGER NOT NULL CHECK (level_num BETWEEN 1 AND 100),
    branch TEXT NOT NULL CHECK (branch IN ('free','vip')),
    reward_summary TEXT NOT NULL,
    claimed_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, season_id, level_num, branch)
);

CREATE TABLE IF NOT EXISTS season_pass_overrides (
    level_num INTEGER NOT NULL,
    branch TEXT NOT NULL,
    coins INTEGER NOT NULL DEFAULT 0,
    gems INTEGER NOT NULL DEFAULT 0,
    tickets INTEGER NOT NULL DEFAULT 0,
    vip_days INTEGER NOT NULL DEFAULT 0,
    title_label TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (level_num, branch)
);

-- Раздел 7: Турнирная сетка (Single-Elimination), ELO рейтинг и сезонные события
CREATE TABLE IF NOT EXISTS bracket_tournaments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    discipline TEXT NOT NULL DEFAULT 'Арена Магнатов',
    max_players INTEGER NOT NULL DEFAULT 8,
    entry_fee INTEGER NOT NULL DEFAULT 500,
    prize_pool INTEGER NOT NULL DEFAULT 0,
    sponsor_bonus INTEGER NOT NULL DEFAULT 5000,
    status TEXT NOT NULL DEFAULT 'open',
    current_round INTEGER NOT NULL DEFAULT 0,
    total_rounds INTEGER NOT NULL DEFAULT 0,
    winner_id INTEGER NOT NULL DEFAULT 0,
    runner_up_id INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    finished_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bracket_participants (
    tourney_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    seed INTEGER NOT NULL DEFAULT 0,
    eliminated INTEGER NOT NULL DEFAULT 0,
    joined_at INTEGER NOT NULL,
    PRIMARY KEY (tourney_id, user_id)
);

CREATE TABLE IF NOT EXISTS bracket_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tourney_id INTEGER NOT NULL,
    round_num INTEGER NOT NULL,
    match_index INTEGER NOT NULL,
    p1_id INTEGER NOT NULL DEFAULT 0,
    p2_id INTEGER NOT NULL DEFAULT 0,
    p1_score INTEGER NOT NULL DEFAULT 0,
    p2_score INTEGER NOT NULL DEFAULT 0,
    p1_rolled INTEGER NOT NULL DEFAULT 0,
    p2_rolled INTEGER NOT NULL DEFAULT 0,
    winner_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    finished_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE (tourney_id, round_num, match_index)
);

CREATE TABLE IF NOT EXISTS bracket_ratings (
    user_id INTEGER PRIMARY KEY,
    elo INTEGER NOT NULL DEFAULT 1000,
    wins INTEGER NOT NULL DEFAULT 0,
    losses INTEGER NOT NULL DEFAULT 0,
    tournaments_won INTEGER NOT NULL DEFAULT 0,
    total_prize INTEGER NOT NULL DEFAULT 0
);
"""


async def kv_get(key: str, default: Any = None) -> Any:
    async with db.conn.execute("SELECT v FROM aurelian_kv WHERE k=?", (str(key),)) as cur:
        row = await cur.fetchone()
    if not row:
        return default
    try:
        return json.loads(row["v"])
    except Exception:
        return row["v"]


async def kv_set(key: str, value: Any) -> None:
    raw = json.dumps(value, ensure_ascii=False)
    now = int(time.time())
    await db.conn.execute(
        "INSERT INTO aurelian_kv(k, v, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
        (str(key), raw, now),
    )
    await db.conn.commit()


async def get_gems(user_id: int) -> int:
    async with db.conn.execute("SELECT gems FROM aurelian_wallets WHERE user_id=?", (int(user_id),)) as cur:
        row = await cur.fetchone()
    return int(row["gems"] or 0) if row else 0


async def add_gems(user_id: int, delta: int, conn=None) -> int:
    c = conn or db.conn
    uid = int(user_id)
    now = int(time.time())
    await c.execute(
        "INSERT INTO aurelian_wallets(user_id, gems, total_gems_earned, total_gems_spent, updated_at) "
        "VALUES(?, 0, 0, 0, ?) ON CONFLICT(user_id) DO NOTHING",
        (uid, now),
    )
    if delta >= 0:
        await c.execute(
            "UPDATE aurelian_wallets SET gems=gems+?, total_gems_earned=total_gems_earned+?, updated_at=? WHERE user_id=?",
            (int(delta), int(delta), now, uid),
        )
    else:
        need = abs(int(delta))
        cur = await c.execute(
            "UPDATE aurelian_wallets SET gems=gems-?, total_gems_spent=total_gems_spent+?, updated_at=? "
            "WHERE user_id=? AND gems>=?",
            (need, need, now, uid, need),
        )
        if int(cur.rowcount or 0) != 1:
            raise ValueError("Недостаточно кристаллов 💠")
    if conn is None:
        await c.commit()
    async with c.execute("SELECT gems FROM aurelian_wallets WHERE user_id=?", (uid,)) as rcur:
        row = await rcur.fetchone()
    return int(row["gems"] or 0) if row else 0


async def load_vip_plans_from_kv() -> dict[int, dict[str, int]]:
    saved = await kv_get("vip_days_plans")
    if isinstance(saved, dict) and saved:
        out: dict[int, dict[str, int]] = {}
        for k, v in saved.items():
            try:
                days = int(k)
                out[days] = {"coins": max(1, int(v["coins"])), "rub": max(1, int(v["rub"]))}
            except Exception:
                continue
        if out:
            config.VIP_DAYS_PLANS.clear()
            config.VIP_DAYS_PLANS.update(out)
    return config.VIP_DAYS_PLANS


async def seed_aurelian_defaults() -> None:
    now = int(time.time())

    # Начальные новости лаунчера Aurelian
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM launcher_news") as cur:
        news_cnt = int((await cur.fetchone())["cnt"])
    if news_cnt == 0:
        starter_news = [
            ("ОБНОВЛЕНИЕ", "Добро пожаловать на Aurelian RP!",
             "Официальный мобильный лаунчер Aurelian RP запущен: прямая интеграция с SAMP 188.127.241.8:7777, защита целостности кэша и 120 FPS.",
             "05.12.2026", 1),
            ("АКЦИЯ", "Стартовый промокод #AURELIAN",
             "Введите #AURELIAN на сервере или в официальном боте @AurelianRP и получите стартовый капитал, VIP-бонус и кристаллы!",
             "05.12.2026", 0),
            ("ВАЖНО", "Честная игра — без чит-лоадеров",
             "В лаунчере Aurelian полностью удалены CLEO, AML и MonetLoader для стабильной работы клиента и честной экономики.",
             "05.12.2026", 0),
        ]
        for tag, title, summary, dlabel, pinned in starter_news:
            await db.conn.execute(
                "INSERT INTO launcher_news(tag, title, summary, date_label, pinned, active, created_at) "
                "VALUES(?, ?, ?, ?, ?, 1, ?)",
                (tag, title, summary, dlabel, pinned, now),
            )

    # Начальные спецпредложения (Раздел 3)
    async with db.conn.execute("SELECT COUNT(*) AS cnt FROM special_offers") as cur:
        off_cnt = int((await cur.fetchone())["cnt"])
    if off_cnt == 0:
        offers = [
            ("starter_pack", "🚀 Стартовый набор Aurelian",
             "25 000 🪙 + 50 💠 + 7 дней VIP + 3 билета кейсов (1 раз на аккаунт)",
             "rub", 39, 25000, 50, 7, 3, 1, 0),
            ("tycoon_bundle", "💼 Пакет Магната",
             "120 000 🪙 + 200 💠 + 30 дней VIP + 10 билетов кейсов",
             "rub", 149, 120000, 200, 30, 10, 0, 0),
            ("royal_90", "👑 Имперский набор 90 дней",
             "350 000 🪙 + 600 💠 + 90 дней VIP + 25 билетов кейсов",
             "rub", 349, 350000, 600, 90, 25, 0, 0),
            ("coins_flash", "⚡ Кристальный буст за монеты",
             "Обмен 30 000 🪙 на 75 💠 + 2 билета кейсов",
             "coins", 30000, 0, 75, 0, 2, 0, 0),
        ]
        for row in offers:
            await db.conn.execute(
                "INSERT OR IGNORE INTO special_offers"
                "(offer_key, title, description, cost_currency, cost_amount, coins_reward, gems_reward, vip_days, tickets_reward, one_time, expires_at, enabled) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,1)",
                row,
            )

    # Начальный промокод #AURELIAN
    await db.conn.execute(
        "INSERT OR IGNORE INTO promo_codes_v2(code, coins, rub, gems, vip_days, tickets, xp, max_uses, used_count, expires_at, enabled, created_at) "
        "VALUES('AURELIAN', 15000, 0, 25, 3, 2, 150, 100000, 0, 0, 1, ?)",
        (now,),
    )

    await db.conn.commit()
    await load_vip_plans_from_kv()


async def init_all_aurelian_extensions() -> None:
    """Создаёт все таблицы расширений, проверяет индексы и загружает сохранённые настройки."""
    await db.conn.executescript(AURELIAN_SCHEMA_SQL)
    await ensure_column("clan_wars", "territory_key", "TEXT DEFAULT ''")
    await ensure_column("clan_wars", "ends_at", "INTEGER DEFAULT 0")
    await ensure_column("clan_wars", "reward_paid", "INTEGER DEFAULT 0")
    for col in ("engine_lvl", "turbo_lvl", "suspension_lvl", "armor_lvl", "nitro_lvl", "insurance_lvl"):
        await ensure_column("vehicle_stats", col, "INTEGER NOT NULL DEFAULT 0")
    try:
        from aurelian_clans_wars import init_clans_v5_schema
        await init_clans_v5_schema()
    except Exception:
        pass
    await seed_aurelian_defaults()
    # Загружаем сохранённые переопределения кейсов и экономики
    try:
        from aurelian_vip_donate import apply_saved_case_overrides
        await apply_saved_case_overrides()
    except Exception:
        pass
