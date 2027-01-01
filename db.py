import json
import os
import sqlite3
import time

import aiosqlite

import config


class DB:
    conn: aiosqlite.Connection = None

    def __init__(self):
        self.backend: str = "sqlite"
        self.senior_ids: set[int] = set()   # ЗГА и выше: могут рассматривать часть заявок
        self.log_hook = None                # sync-функция (actor, action, details) — лог в закрытый чат
        # кеш id админов поддержки (чтобы sync-код, например клавиатуры, мог проверять права)
        self.staff_ids: set[int] = set()

    async def init(self):
        backend = os.getenv("DATABASE_BACKEND", "sqlite").strip().lower()
        if backend == "turso":
            from turso_backend import TursoCompatConnection
            self.conn = await TursoCompatConnection.connect()
            self.conn.row_factory = aiosqlite.Row  # compatibility marker; adapter returns mapping rows
            self.backend = "turso"
        else:
            self.conn = await aiosqlite.connect(config.DB_PATH)
            self.conn.row_factory = aiosqlite.Row
            await self.conn.execute("PRAGMA journal_mode=WAL")
            await self.conn.execute("PRAGMA synchronous=NORMAL")
            self.backend = "sqlite"
        await self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, seq_id INTEGER UNIQUE, username TEXT, full_name TEXT, balance INTEGER DEFAULT 0, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS seq_counter (id INTEGER PRIMARY KEY, val INTEGER);
        INSERT OR IGNORE INTO seq_counter (id, val) VALUES (1, -1);
        CREATE TABLE IF NOT EXISTS channels (chat_id INTEGER PRIMARY KEY, title TEXT, invite TEXT);
        CREATE TABLE IF NOT EXISTS payments (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, package_bonus INTEGER, price_rub INTEGER, method TEXT, status TEXT DEFAULT 'pending', bonus_code TEXT, photo_file_id TEXT, admin_msg_id INTEGER, created_at INTEGER, decided_at INTEGER, virts INTEGER DEFAULT 0, invoice_id TEXT);
        CREATE TABLE IF NOT EXISTS cooldowns (user_id INTEGER PRIMARY KEY, until_ts INTEGER);
        CREATE TABLE IF NOT EXISTS promo_codes (code TEXT PRIMARY KEY, user_id INTEGER, source TEXT, ref INTEGER, donate INTEGER, virts INTEGER DEFAULT 0, in_mysql INTEGER DEFAULT 1, notify INTEGER DEFAULT 1, created_at INTEGER, used_at INTEGER, used_pid INTEGER, used_nick TEXT);
        CREATE INDEX IF NOT EXISTS idx_promo_codes_used ON promo_codes(used_at);
        CREATE TABLE IF NOT EXISTS chat_roles (chat_id INTEGER, user_id INTEGER, role TEXT, PRIMARY KEY (chat_id, user_id));
        CREATE TABLE IF NOT EXISTS chat_bans (chat_id INTEGER, user_id INTEGER, until_ts INTEGER, reason TEXT, PRIMARY KEY (chat_id, user_id));
        CREATE TABLE IF NOT EXISTS chat_mutes (chat_id INTEGER, user_id INTEGER, until_ts INTEGER, reason TEXT, PRIMARY KEY (chat_id, user_id));
        CREATE TABLE IF NOT EXISTS known_chats (chat_id INTEGER PRIMARY KEY, title TEXT, type TEXT);
        CREATE TABLE IF NOT EXISTS bot_blacklist (user_id INTEGER PRIMARY KEY, reason TEXT, added_at INTEGER);
        CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER, action TEXT, details TEXT, ts INTEGER);

        CREATE TABLE IF NOT EXISTS profiles (user_id INTEGER PRIMARY KEY, coins INTEGER DEFAULT 0, last_daily INTEGER DEFAULT 0, streak INTEGER DEFAULT 0, rep INTEGER DEFAULT 0, last_rep INTEGER DEFAULT 0, wins INTEGER DEFAULT 0, losses INTEGER DEFAULT 0, vip_until INTEGER DEFAULT 0, vip_last_bonus INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS chat_stats (chat_id INTEGER, user_id INTEGER, msgs INTEGER DEFAULT 0, day TEXT DEFAULT '', day_msgs INTEGER DEFAULT 0, PRIMARY KEY (chat_id, user_id));
        CREATE TABLE IF NOT EXISTS marriages (chat_id INTEGER, user1 INTEGER, user2 INTEGER, since INTEGER, PRIMARY KEY (chat_id, user1));

        CREATE TABLE IF NOT EXISTS staff (user_id INTEGER PRIMARY KEY, added_by INTEGER, added_at INTEGER);
        CREATE TABLE IF NOT EXISTS tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, status TEXT DEFAULT 'open', created_at INTEGER, updated_at INTEGER, answered_by INTEGER, answered_at INTEGER, closed_at INTEGER, kind TEXT DEFAULT 'ticket', unread INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS ticket_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, sender TEXT, sender_id INTEGER, text TEXT, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS ticket_notifs (chat_id INTEGER, message_id INTEGER, ticket_id INTEGER, kind TEXT DEFAULT 'head', PRIMARY KEY (chat_id, message_id));
        CREATE TABLE IF NOT EXISTS feature_cooldowns (user_id INTEGER, key TEXT, until_ts INTEGER, PRIMARY KEY (user_id, key));
        CREATE TABLE IF NOT EXISTS starters (user_id INTEGER PRIMARY KEY, username TEXT, full_name TEXT, started_at INTEGER);
        CREATE TABLE IF NOT EXISTS game_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT, bet INTEGER, state TEXT, status TEXT DEFAULT 'active', created_at INTEGER, payout INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS app_positions (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, title TEXT, description TEXT DEFAULT '', is_open INTEGER DEFAULT 1, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS applications (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, position_id INTEGER, kind TEXT, position_title TEXT, answers TEXT, status TEXT DEFAULT 'pending', reviewer_id INTEGER, comment TEXT DEFAULT '', created_at INTEGER, decided_at INTEGER);
        CREATE TABLE IF NOT EXISTS promos (code TEXT PRIMARY KEY, kind TEXT, amount INTEGER, max_uses INTEGER DEFAULT 0, used INTEGER DEFAULT 0, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS promo_uses (code TEXT, user_id INTEGER, ts INTEGER, PRIMARY KEY (code, user_id));
        CREATE TABLE IF NOT EXISTS username_history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, old_username TEXT, new_username TEXT, ts INTEGER);
        CREATE TABLE IF NOT EXISTS leader_list (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS staff_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT, title TEXT, level INTEGER DEFAULT 0, status TEXT DEFAULT 'active', outcome TEXT DEFAULT '', started_at INTEGER, ended_at INTEGER DEFAULT 0, ended_by INTEGER DEFAULT 0, app_id INTEGER DEFAULT 0, reward_status TEXT DEFAULT 'none', reward_code TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS bot_mutes (user_id INTEGER PRIMARY KEY, until_ts INTEGER DEFAULT 0, reason TEXT DEFAULT '', by_id INTEGER, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS warns (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, post_id INTEGER, reason TEXT DEFAULT '', by_id INTEGER, created_at INTEGER, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS complaints (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, target_user_id INTEGER, post_id INTEGER, target_label TEXT DEFAULT '', text TEXT, photo_id TEXT DEFAULT '', status TEXT DEFAULT 'pending', reviewer_id INTEGER DEFAULT 0, created_at INTEGER, decided_at INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS ratings (id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER UNIQUE, user_id INTEGER, staff_id INTEGER, stars INTEGER, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS exam_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, score INTEGER DEFAULT 0, total INTEGER DEFAULT 0, passed INTEGER DEFAULT 0, status TEXT DEFAULT 'running', started_at INTEGER, finished_at INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS casino_week (week TEXT, user_id INTEGER, wagered INTEGER DEFAULT 0, won INTEGER DEFAULT 0, games INTEGER DEFAULT 0, PRIMARY KEY (week, user_id));
        CREATE TABLE IF NOT EXISTS chest (user_id INTEGER PRIMARY KEY, last_day TEXT DEFAULT '', streak INTEGER DEFAULT 0, best INTEGER DEFAULT 0, opened INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS mg_stats (user_id INTEGER, kind TEXT, n INTEGER DEFAULT 0, earned INTEGER DEFAULT 0, PRIMARY KEY (user_id, kind));
        CREATE TABLE IF NOT EXISTS jackpots (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, game TEXT, bet INTEGER, payout INTEGER, ts INTEGER);
        CREATE TABLE IF NOT EXISTS tournaments (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, msg_id INTEGER DEFAULT 0, creator INTEGER, fee INTEGER, status TEXT DEFAULT 'open', ends_at INTEGER, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS tournament_players (tid INTEGER, user_id INTEGER, name TEXT, joined_at INTEGER, PRIMARY KEY (tid, user_id));
        CREATE TABLE IF NOT EXISTS levels (user_id INTEGER PRIMARY KEY, xp INTEGER DEFAULT 0, level INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS case_stats (user_id INTEGER, case_key TEXT, opened INTEGER DEFAULT 0, spent INTEGER DEFAULT 0, earned INTEGER DEFAULT 0, PRIMARY KEY (user_id, case_key));
        CREATE TABLE IF NOT EXISTS case_tickets (user_id INTEGER, case_key TEXT, qty INTEGER DEFAULT 0, PRIMARY KEY (user_id, case_key));
        CREATE TABLE IF NOT EXISTS case_items (user_id INTEGER, item TEXT, qty INTEGER DEFAULT 0, PRIMARY KEY (user_id, item));
        CREATE TABLE IF NOT EXISTS businesses (user_id INTEGER, business_key TEXT, level INTEGER DEFAULT 1, bought_at INTEGER, last_claim INTEGER DEFAULT 0, PRIMARY KEY (user_id, business_key));
        CREATE TABLE IF NOT EXISTS owned_houses (user_id INTEGER PRIMARY KEY, house_key TEXT, bought_at INTEGER);
        CREATE TABLE IF NOT EXISTS owned_cars (user_id INTEGER, car_key TEXT, bought_at INTEGER, PRIMARY KEY (user_id, car_key));
        CREATE TABLE IF NOT EXISTS pending_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, offerer INTEGER, target INTEGER, coins INTEGER, status TEXT DEFAULT 'pending', created_at INTEGER);
        CREATE TABLE IF NOT EXISTS clans (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, name TEXT, owner_id INTEGER, treasury INTEGER DEFAULT 0, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS clan_members (chat_id INTEGER, clan_id INTEGER, user_id INTEGER, role TEXT DEFAULT 'member', joined_at INTEGER, PRIMARY KEY (chat_id, user_id));
        CREATE TABLE IF NOT EXISTS luxury (user_id INTEGER, item_key TEXT, bought_at INTEGER, PRIMARY KEY (user_id, item_key));
        CREATE TABLE IF NOT EXISTS achievements (user_id INTEGER, key TEXT, unlocked_at INTEGER, PRIMARY KEY (user_id, key));
        CREATE TABLE IF NOT EXISTS daily_tasks (user_id INTEGER, day TEXT, work INTEGER DEFAULT 0, crime INTEGER DEFAULT 0, done INTEGER DEFAULT 0, PRIMARY KEY (user_id, day));
        CREATE TABLE IF NOT EXISTS season_points (user_id INTEGER PRIMARY KEY, points INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS world_stats (user_id INTEGER, kind TEXT, count INTEGER DEFAULT 0, PRIMARY KEY (user_id, kind));
        CREATE TABLE IF NOT EXISTS vip_orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, days INTEGER NOT NULL, coins INTEGER NOT NULL, status TEXT DEFAULT 'pending', created_at INTEGER NOT NULL, completed_at INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS economy_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER DEFAULT 0, user_id INTEGER NOT NULL, operation TEXT NOT NULL, asset TEXT NOT NULL, amount INTEGER NOT NULL, before_value INTEGER, after_value INTEGER, reason TEXT DEFAULT '', reference TEXT UNIQUE, created_at INTEGER NOT NULL);
        -- Дополнительные системы Aurora v13: события, настройки защиты, обмен активами и антифрод.
        CREATE TABLE IF NOT EXISTS chat_guard_settings (
            chat_id INTEGER PRIMARY KEY, links INTEGER DEFAULT 0, flood_limit INTEGER DEFAULT 6,
            flood_window INTEGER DEFAULT 10, warn_limit INTEGER DEFAULT 3, enabled INTEGER DEFAULT 0,
            updated_by INTEGER DEFAULT 0, updated_at INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS suspicious_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
            details TEXT DEFAULT '', risk INTEGER DEFAULT 1, created_at INTEGER NOT NULL, reviewed INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_suspicious_user ON suspicious_activity(user_id, created_at);
        CREATE TABLE IF NOT EXISTS asset_trade_offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, sender_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
            asset_type TEXT NOT NULL, asset_key TEXT NOT NULL, status TEXT DEFAULT 'pending',
            created_at INTEGER NOT NULL, resolved_at INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_asset_trade_target ON asset_trade_offers(target_id, status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_asset_trade_pending_unique
            ON asset_trade_offers(sender_id, asset_type, asset_key) WHERE status='pending';
        CREATE TABLE IF NOT EXISTS live_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT DEFAULT '',
            reward INTEGER DEFAULT 0, starts_at INTEGER NOT NULL, ends_at INTEGER NOT NULL,
            status TEXT DEFAULT 'scheduled', created_by INTEGER DEFAULT 0, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS event_participants (
            event_id INTEGER NOT NULL, user_id INTEGER NOT NULL, joined_at INTEGER NOT NULL,
            progress INTEGER DEFAULT 0, claimed INTEGER DEFAULT 0, PRIMARY KEY(event_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS season_archive (
            id INTEGER PRIMARY KEY AUTOINCREMENT, season_key TEXT NOT NULL, user_id INTEGER NOT NULL,
            points INTEGER NOT NULL DEFAULT 0, place INTEGER NOT NULL DEFAULT 0, reward INTEGER NOT NULL DEFAULT 0,
            archived_at INTEGER NOT NULL, UNIQUE(season_key, user_id)
        );
        CREATE TABLE IF NOT EXISTS reward_claims (
            claim_key TEXT PRIMARY KEY, user_id INTEGER NOT NULL, amount INTEGER NOT NULL, created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_clans_chat ON clans(chat_id, treasury);
        CREATE INDEX IF NOT EXISTS idx_clan_members ON clan_members(clan_id);
        CREATE INDEX IF NOT EXISTS idx_levels_xp ON levels(xp);
        CREATE INDEX IF NOT EXISTS idx_casino_week ON casino_week(week, won);
        CREATE INDEX IF NOT EXISTS idx_tourney_status ON tournaments(status, ends_at);
        CREATE INDEX IF NOT EXISTS idx_warns_post ON warns(post_id, active);
        CREATE INDEX IF NOT EXISTS idx_complaints_status ON complaints(status, id);
        CREATE INDEX IF NOT EXISTS idx_posts_user ON staff_posts(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_posts_status ON staff_posts(status, kind);
        CREATE INDEX IF NOT EXISTS idx_apps_status ON applications(status, id);
        CREATE INDEX IF NOT EXISTS idx_apps_user ON applications(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON game_sessions(user_id, kind, status);
        CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status, updated_at);
        CREATE INDEX IF NOT EXISTS idx_ticket_msgs ON ticket_messages(ticket_id);
        CREATE INDEX IF NOT EXISTS idx_ratings_staff ON ratings(staff_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_exam_user ON exam_attempts(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_complaints_target ON complaints(target_user_id);
        CREATE INDEX IF NOT EXISTS idx_warns_user ON warns(user_id);
        """)
        # миграции для старых баз
        await self._add_column("payments", "virts", "INTEGER DEFAULT 0")
        await self._add_column("payments", "invoice_id", "TEXT")
        await self._add_column("tickets", "kind", "TEXT DEFAULT 'ticket'")
        await self._add_column("tickets", "unread", "INTEGER DEFAULT 0")
        await self._add_column("payments", "kind", "TEXT DEFAULT 'package'")   # package | topup
        await self._add_column("users", "referrer", "INTEGER")
        await self._add_column("users", "game_nick", "TEXT")
        await self._add_column("app_positions", "level", "INTEGER DEFAULT 0")
        await self._add_column("applications", "level", "INTEGER DEFAULT 0")
        await self._add_column("app_positions", "term_days", "INTEGER DEFAULT 0")
        await self._add_column("staff_posts", "term_days", "INTEGER DEFAULT 0")
        await self._add_column("staff_posts", "term_notified", "INTEGER DEFAULT 0")
        await self._add_column("profiles", "vip_until", "INTEGER DEFAULT 0")
        await self._add_column("profiles", "vip_last_bonus", "INTEGER DEFAULT 0")
        # После обновления сохраняем всех уже известных пользователей в реестре /start.
        # INSERT OR IGNORE делает миграцию безопасной и не сбрасывает уже записанную дату старта.
        await self.conn.execute(
            "INSERT OR IGNORE INTO starters (user_id, username, full_name, started_at) "
            "SELECT user_id, username, full_name, COALESCE(created_at, 0) FROM users")
        # коды, выданные до появления реестра: берём из платежей; notify=0 — чтобы не слать «код активирован» про давние покупки
        async with self.conn.execute("SELECT COUNT(*) FROM promo_codes") as cur:
            if (await cur.fetchone())[0] == 0:
                await self.conn.execute(
                    "INSERT OR IGNORE INTO promo_codes (code, user_id, source, ref, donate, virts, in_mysql, notify, created_at) "
                    "SELECT bonus_code, user_id, 'payment', id, package_bonus, COALESCE(virts,0), 1, 0, COALESCE(decided_at, created_at) "
                    "FROM payments WHERE bonus_code IS NOT NULL AND bonus_code<>'' AND status='approved'")
        await self.conn.commit()
        await self.load_staff()
        await self._seed_leaders()
        await self.ensure_owner_post()
        await self.refresh_seniors()

    async def _seed_leaders(self):
        """Один раз заполняем список лидерок стартовым набором (потом владелец правит его кнопками)."""
        async with self.conn.execute("SELECT v FROM kv WHERE k='leaders_seeded'") as cur:
            if await cur.fetchone():
                return
        now = int(time.time())
        for t in config.DEFAULT_LEADER_POSTS:
            await self.conn.execute("INSERT OR IGNORE INTO leader_list (title, created_at) VALUES (?,?)", (t, now))
        await self.conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('leaders_seeded', '1')")
        await self.conn.commit()

    async def ensure_owner_post(self):
        """Владельцу бота всегда выдан 6 уровень админки."""
        lvl = config.OWNER_ADMIN_LEVEL
        async with self.conn.execute(
                "SELECT id FROM staff_posts WHERE user_id=? AND kind='admin' AND status='active'", (config.OWNER_ID,)) as cur:
            row = await cur.fetchone()
        if row:
            await self.conn.execute("UPDATE staff_posts SET level=?, title=? WHERE id=?", (lvl, config.ADMIN_LEVELS[lvl], row[0]))
        else:
            await self.conn.execute(
                "INSERT INTO staff_posts (user_id, kind, title, level, started_at) VALUES (?, 'admin', ?, ?, ?)",
                (config.OWNER_ID, config.ADMIN_LEVELS[lvl], lvl, int(time.time())))
        await self.conn.commit()

    async def _add_column(self, table, col, decl):
        async with self.conn.execute(f"PRAGMA table_info({table})") as cur:
            cols = [r[1] for r in await cur.fetchall()]
        if col not in cols:
            await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    # ───────── users ─────────
    async def get_or_create_user(self, user_id, username, full_name):
        async with self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
        if row:
            if row["username"] != username or row["full_name"] != full_name:
                if (row["username"] or "") != (username or ""):
                    await self.conn.execute(
                        "INSERT INTO username_history (user_id, old_username, new_username, ts) VALUES (?,?,?,?)",
                        (user_id, row["username"], username, int(time.time())))
                await self.conn.execute("UPDATE users SET username=?, full_name=? WHERE user_id=?", (username, full_name, user_id))
                await self.conn.commit()
            d = dict(row)
            d["username"], d["full_name"] = username, full_name
            return d
        await self.conn.execute("UPDATE seq_counter SET val = val + 1 WHERE id=1")
        async with self.conn.execute("SELECT val FROM seq_counter WHERE id=1") as cur:
            (seq_id,) = await cur.fetchone()
        await self.conn.execute(
            "INSERT OR IGNORE INTO users (user_id, seq_id, username, full_name, created_at) VALUES (?,?,?,?,?)",
            (user_id, seq_id, username, full_name, int(time.time())))
        await self.conn.commit()
        async with self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)) as cur:
            return dict(await cur.fetchone())

    async def get_user(self, user_id):
        async with self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_user_by_username(self, username):
        async with self.conn.execute("SELECT * FROM users WHERE LOWER(username)=LOWER(?)", (username.lstrip("@"),)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def add_balance(self, user_id, amount):
        await self.conn.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, user_id))
        await self.conn.commit()

    async def take_balance(self, user_id, amount) -> bool:
        """Атомарное списание ₽ с баланса: False, если не хватает денег."""
        cur = await self.conn.execute("UPDATE users SET balance = balance - ? WHERE user_id=? AND balance >= ?", (amount, user_id, amount))
        await self.conn.commit()
        return cur.rowcount == 1

    async def set_nick(self, user_id, nick):
        await self.conn.execute("UPDATE users SET game_nick=? WHERE user_id=?", (nick, user_id))
        await self.conn.commit()

    async def get_user_by_nick(self, nick):
        async with self.conn.execute("SELECT * FROM users WHERE LOWER(game_nick)=LOWER(?)", (nick.strip(),)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_user_by_seq(self, seq_id):
        async with self.conn.execute("SELECT * FROM users WHERE seq_id=?", (seq_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def find_user(self, query: str):
        """Ищет человека: @username, Telegram ID, ID в боте (#12 или просто маленькое число)."""
        q = (query or "").strip()
        if not q:
            return None
        if q.startswith("#") and q[1:].isdigit():
            return await self.get_user_by_seq(int(q[1:]))
        if q.lstrip("@").isdigit():
            n = int(q.lstrip("@"))
            return await self.get_user(n) or await self.get_user_by_seq(n)
        return await self.get_user_by_username(q) or await self.get_user_by_nick(q)

    async def list_users(self, limit=15, offset=0):
        async with self.conn.execute("SELECT * FROM users ORDER BY seq_id LIMIT ? OFFSET ?", (limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def username_history(self, user_id, limit=5):
        async with self.conn.execute(
            "SELECT * FROM username_history WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ───────── рефералы ─────────
    async def is_starter(self, user_id) -> bool:
        async with self.conn.execute("SELECT 1 FROM starters WHERE user_id=?", (user_id,)) as cur:
            return await cur.fetchone() is not None

    async def set_referrer(self, user_id, referrer_id) -> bool:
        cur = await self.conn.execute("UPDATE users SET referrer=? WHERE user_id=? AND referrer IS NULL", (referrer_id, user_id))
        await self.conn.commit()
        return cur.rowcount == 1

    async def count_referrals(self, user_id) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM users WHERE referrer=?", (user_id,)) as cur:
            return (await cur.fetchone())[0]

    # ───────── промокоды бота (монеты / баланс) ─────────
    async def promo_create(self, code, kind, amount, max_uses) -> bool:
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO promos (code, kind, amount, max_uses, created_at) VALUES (?,?,?,?,?)",
            (code.upper(), kind, amount, max_uses, int(time.time())))
        await self.conn.commit()
        return cur.rowcount == 1

    async def promo_delete(self, code):
        await self.conn.execute("DELETE FROM promos WHERE code=?", (code.upper(),))
        await self.conn.commit()

    async def promo_list(self):
        async with self.conn.execute("SELECT * FROM promos ORDER BY created_at DESC LIMIT 40") as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def promo_redeem(self, code, user_id):
        """Возвращает (статус, промо): ok / nocode / used / exhausted. Награду выдаёт вызывающий."""
        code = code.upper()
        async with self.conn.execute("SELECT * FROM promos WHERE code=?", (code,)) as cur:
            promo = await cur.fetchone()
        if not promo:
            return "nocode", None
        cur = await self.conn.execute("INSERT OR IGNORE INTO promo_uses (code, user_id, ts) VALUES (?,?,?)", (code, user_id, int(time.time())))
        if cur.rowcount != 1:
            await self.conn.commit()
            return "used", dict(promo)
        cur = await self.conn.execute(
            "UPDATE promos SET used = used + 1 WHERE code=? AND (max_uses=0 OR used < max_uses)", (code,))
        if cur.rowcount != 1:
            await self.conn.execute("DELETE FROM promo_uses WHERE code=? AND user_id=?", (code, user_id))
            await self.conn.commit()
            return "exhausted", dict(promo)
        await self.conn.commit()
        return "ok", dict(promo)

    # ═════════════ АНКЕТЫ (заявки на админку / лидерку) ═════════════
    async def pos_add(self, kind, title, description="", level=0, term_days=None) -> int:
        if term_days is None:
            term_days = config.DEFAULT_TERM_DAYS
        cur = await self.conn.execute(
            "INSERT INTO app_positions (kind, title, description, created_at, level, term_days) VALUES (?,?,?,?,?,?)",
            (kind, title, description, int(time.time()), level, term_days))
        await self.conn.commit()
        return cur.lastrowid

    async def pos_find(self, kind, title):
        async with self.conn.execute("SELECT * FROM app_positions WHERE kind=? AND title=? LIMIT 1", (kind, title)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def pos_set_term(self, pid, days):
        await self.conn.execute("UPDATE app_positions SET term_days=? WHERE id=?", (days, pid))
        await self.conn.commit()

    async def pos_set_desc(self, pid, description, open_=None):
        if open_ is None:
            await self.conn.execute("UPDATE app_positions SET description=? WHERE id=?", (description, pid))
        else:
            await self.conn.execute("UPDATE app_positions SET description=?, is_open=? WHERE id=?", (description, 1 if open_ else 0, pid))
        await self.conn.commit()

    async def pos_get(self, pid):
        async with self.conn.execute("SELECT * FROM app_positions WHERE id=?", (pid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def pos_list(self, kind=None, only_open=False):
        q, args = "SELECT * FROM app_positions WHERE 1=1", []
        if kind:
            q += " AND kind=?"
            args.append(kind)
        if only_open:
            q += " AND is_open=1"
        async with self.conn.execute(q + " ORDER BY kind, id", args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def pos_toggle(self, pid):
        await self.conn.execute("UPDATE app_positions SET is_open = 1 - is_open WHERE id=?", (pid,))
        await self.conn.commit()

    async def pos_delete(self, pid):
        await self.conn.execute("DELETE FROM app_positions WHERE id=?", (pid,))
        await self.conn.commit()

    async def app_create(self, user_id, pos, answers) -> int:
        cur = await self.conn.execute(
            "INSERT INTO applications (user_id, position_id, kind, position_title, answers, created_at, level) VALUES (?,?,?,?,?,?,?)",
            (user_id, pos["id"], pos["kind"], pos["title"], json.dumps(answers, ensure_ascii=False), int(time.time()), pos.get("level") or 0))
        await self.conn.commit()
        return cur.lastrowid

    async def app_get(self, aid):
        async with self.conn.execute(
            "SELECT a.*, u.username, u.full_name, u.seq_id, u.game_nick FROM applications a LEFT JOIN users u ON u.user_id=a.user_id WHERE a.id=?", (aid,)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["answers"] = json.loads(d["answers"] or "[]")
        return d

    async def app_pending_for(self, user_id, position_id):
        async with self.conn.execute(
            "SELECT id FROM applications WHERE user_id=? AND position_id=? AND status='pending' LIMIT 1", (user_id, position_id)) as cur:
            return await cur.fetchone() is not None

    async def app_decide(self, aid, status, reviewer_id, comment="") -> bool:
        """Атомарно: решение по заявке принимает только первый, кто нажал."""
        cur = await self.conn.execute(
            "UPDATE applications SET status=?, reviewer_id=?, comment=?, decided_at=? WHERE id=? AND status='pending'",
            (status, reviewer_id, comment, int(time.time()), aid))
        await self.conn.commit()
        return cur.rowcount == 1

    @staticmethod
    def _scope(max_admin_level):
        """Фильтр для старших админов: только заявки на админку уровней 1..max. None — без ограничений (владелец)."""
        if max_admin_level is None:
            return "", ()
        return " AND a.kind='admin' AND a.level BETWEEN 1 AND ?", (max_admin_level,)

    async def app_counts(self, max_admin_level=None):
        f, args = self._scope(max_admin_level)
        async with self.conn.execute(f"SELECT a.status, COUNT(*) FROM applications a WHERE 1=1{f} GROUP BY a.status", args) as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def apps_by_status(self, status, limit=8, offset=0, max_admin_level=None):
        order = "ASC" if status == "pending" else "DESC"
        f, args = self._scope(max_admin_level)
        async with self.conn.execute(
            f"SELECT a.id, a.user_id, a.kind, a.position_title, a.status, a.created_at, u.username, u.full_name, u.seq_id "
            f"FROM applications a LEFT JOIN users u ON u.user_id=a.user_id WHERE a.status=?{f} ORDER BY a.id {order} LIMIT ? OFFSET ?",
            (status, *args, limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def user_apps(self, user_id, limit=10):
        async with self.conn.execute(
            "SELECT id, kind, position_title, status, comment, created_at FROM applications WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def count_users(self):
        async with self.conn.execute("SELECT COUNT(*) FROM users") as cur:
            return (await cur.fetchone())[0]

    async def all_user_ids(self):
        async with self.conn.execute("SELECT user_id FROM users") as cur:
            return [r[0] for r in await cur.fetchall()]

    async def group_chat_ids(self):
        async with self.conn.execute("SELECT chat_id FROM known_chats WHERE type IN ('group','supergroup')") as cur:
            return [r[0] for r in await cur.fetchall()]

    async def known_groups(self):
        async with self.conn.execute("SELECT chat_id, title FROM known_chats WHERE type IN ('group','supergroup') ORDER BY title") as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def remove_known_chat(self, chat_id):
        await self.conn.execute("DELETE FROM known_chats WHERE chat_id=?", (chat_id,))
        await self.conn.commit()

    async def migrate_chat(self, old_id: int, new_id: int):
        """Обычная группа стала супергруппой — у неё новый chat_id. Переносим чат, роли, баны, муты, статистику."""
        if not old_id or not new_id or old_id == new_id:
            return
        async with self.conn.execute("SELECT title FROM known_chats WHERE chat_id=?", (old_id,)) as cur:
            row = await cur.fetchone()
        title = row[0] if row else ""
        await self.conn.execute("DELETE FROM known_chats WHERE chat_id=?", (old_id,))
        await self.conn.execute("INSERT OR REPLACE INTO known_chats (chat_id, title, type) VALUES (?,?, 'supergroup')", (new_id, title))
        for table in ("chat_roles", "chat_bans", "chat_mutes", "chat_stats", "marriages"):
            await self.conn.execute(f"UPDATE OR REPLACE {table} SET chat_id=? WHERE chat_id=?", (new_id, old_id))
        await self.conn.commit()

    async def chat_mute_active(self, chat_id, user_id) -> bool:
        """Есть ли у человека действующий мут в чате (по базе бота — работает и в обычных группах)."""
        async with self.conn.execute(
                "SELECT 1 FROM chat_mutes WHERE chat_id=? AND user_id=? AND (until_ts=0 OR until_ts>?)",
                (chat_id, user_id, int(time.time()))) as cur:
            return await cur.fetchone() is not None

    # ───────── channels ─────────
    async def get_channels(self):
        async with self.conn.execute("SELECT * FROM channels") as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def add_channel(self, chat_id, title, invite=""):
        await self.conn.execute("INSERT OR REPLACE INTO channels (chat_id, title, invite) VALUES (?,?,?)", (chat_id, title, invite))
        await self.conn.commit()

    async def remove_channel(self, chat_id):
        await self.conn.execute("DELETE FROM channels WHERE chat_id=?", (chat_id,))
        await self.conn.commit()

    # ───────── payments ─────────
    async def create_payment(self, user_id, package_bonus, price_rub, method, virts=0):
        cur = await self.conn.execute(
            "INSERT INTO payments (user_id, package_bonus, price_rub, method, created_at, virts) VALUES (?,?,?,?,?,?)",
            (user_id, package_bonus, price_rub, method, int(time.time()), virts))
        pid = cur.lastrowid
        await self.conn.commit()
        return pid

    async def get_payment(self, pid):
        async with self.conn.execute("SELECT * FROM payments WHERE id=?", (pid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def update_payment(self, pid, **kw):
        keys = ", ".join(f"{k}=?" for k in kw)
        await self.conn.execute(f"UPDATE payments SET {keys} WHERE id=?", (*kw.values(), pid))
        await self.conn.commit()

    async def claim_payment(self, pid, new_status="processing") -> bool:
        """Атомарно забирает платёж из 'pending'. Защита от двойной выдачи кода."""
        cur = await self.conn.execute("UPDATE payments SET status=? WHERE id=? AND status='pending'", (new_status, pid))
        await self.conn.commit()
        return cur.rowcount == 1

    # ───────── реестр выданных бонус-кодов (fake_promo) ─────────
    async def add_promo_code(self, code, user_id, source, ref, donate, virts=0, in_mysql=True):
        await self.conn.execute(
            "INSERT OR IGNORE INTO promo_codes (code, user_id, source, ref, donate, virts, in_mysql, notify, created_at) VALUES (?,?,?,?,?,?,?,1,?)",
            (code, user_id, source, ref, donate, virts, 1 if in_mysql else 0, int(time.time())))
        await self.conn.commit()

    async def pending_promo_codes(self, limit=500):
        """Выданные и ещё не введённые в игре коды (только те, что реально записаны в MySQL)."""
        async with self.conn.execute(
            "SELECT * FROM promo_codes WHERE used_at IS NULL AND in_mysql=1 ORDER BY created_at LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def mark_promo_used(self, code, pid, nick):
        cur = await self.conn.execute(
            "UPDATE promo_codes SET used_at=?, used_pid=?, used_nick=? WHERE code=? AND used_at IS NULL", (int(time.time()), pid, nick, code))
        await self.conn.commit()
        return cur.rowcount == 1

    async def promo_stats(self):
        async with self.conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN used_at IS NOT NULL THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN used_at IS NULL AND in_mysql=1 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN in_mysql=0 THEN 1 ELSE 0 END) FROM promo_codes") as cur:
            r = await cur.fetchone()
        return {"total": r[0] or 0, "used": r[1] or 0, "waiting": r[2] or 0, "not_in_mysql": r[3] or 0}

    async def payment_stats(self):
        async with self.conn.execute("SELECT status, COUNT(*), COALESCE(SUM(price_rub),0) FROM payments WHERE method<>'balance' GROUP BY status") as cur:
            rows = await cur.fetchall()
        return {r[0]: {"count": r[1], "sum": r[2]} for r in rows}

    async def payments_list(self, status, limit=20):
        async with self.conn.execute("SELECT * FROM payments WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def user_payments(self, user_id, limit=10):
        async with self.conn.execute(
            "SELECT id, kind, price_rub, method, status, created_at FROM payments WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def user_payment_stats(self, user_id):
        async with self.conn.execute("SELECT status, COUNT(*) FROM payments WHERE user_id=? GROUP BY status", (user_id,)) as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def stats_by_period(self, days):
        since = int(time.time()) - days * 86400
        async with self.conn.execute("SELECT status, COUNT(*), COALESCE(SUM(price_rub),0) FROM payments WHERE created_at >= ? AND method<>'balance' GROUP BY status", (since,)) as cur:
            rows = await cur.fetchall()
        return {r[0]: {"count": r[1], "sum": r[2]} for r in rows}

    async def all_payments_export(self):
        async with self.conn.execute("SELECT id, user_id, package_bonus, price_rub, method, status, bonus_code, created_at, decided_at FROM payments ORDER BY id") as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ───────── cooldowns ─────────
    async def set_cooldown(self, user_id, seconds):
        await self.conn.execute("INSERT OR REPLACE INTO cooldowns (user_id, until_ts) VALUES (?,?)", (user_id, int(time.time()) + seconds))
        await self.conn.commit()

    async def get_cooldown(self, user_id):
        async with self.conn.execute("SELECT until_ts FROM cooldowns WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
        return max(0, row[0] - int(time.time())) if row else 0

    # ───────── chats / roles / bans / mutes ─────────
    async def add_known_chat(self, chat_id, title, ctype):
        await self.conn.execute("INSERT OR REPLACE INTO known_chats (chat_id, title, type) VALUES (?,?,?)", (chat_id, title, ctype))
        await self.conn.commit()

    async def set_role(self, chat_id, user_id, role):
        await self.conn.execute("INSERT OR REPLACE INTO chat_roles (chat_id, user_id, role) VALUES (?,?,?)", (chat_id, user_id, role))
        await self.conn.commit()

    async def get_roles(self, chat_id):
        async with self.conn.execute("SELECT * FROM chat_roles WHERE chat_id=?", (chat_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_roles_named(self, chat_id):
        """Роли чата вместе с именами (если человек уже встречался боту)."""
        async with self.conn.execute(
            "SELECT r.user_id, r.role, u.full_name, u.username FROM chat_roles r "
            "LEFT JOIN users u ON u.user_id=r.user_id WHERE r.chat_id=? ORDER BY r.role, u.full_name", (chat_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_role(self, chat_id, user_id):
        async with self.conn.execute("SELECT role FROM chat_roles WHERE chat_id=? AND user_id=?", (chat_id, user_id)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

    async def remove_role(self, chat_id, user_id):
        await self.conn.execute("DELETE FROM chat_roles WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        await self.conn.commit()

    async def add_ban(self, chat_id, user_id, until_ts, reason=""):
        await self.conn.execute("INSERT OR REPLACE INTO chat_bans (chat_id, user_id, until_ts, reason) VALUES (?,?,?,?)", (chat_id, user_id, until_ts, reason))
        await self.conn.commit()

    async def remove_ban(self, chat_id, user_id):
        await self.conn.execute("DELETE FROM chat_bans WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        await self.conn.commit()

    async def get_bans(self, chat_id):
        async with self.conn.execute("SELECT * FROM chat_bans WHERE chat_id=? AND (until_ts=0 OR until_ts>?)", (chat_id, int(time.time()))) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def add_mute(self, chat_id, user_id, until_ts, reason=""):
        await self.conn.execute("INSERT OR REPLACE INTO chat_mutes (chat_id, user_id, until_ts, reason) VALUES (?,?,?,?)", (chat_id, user_id, until_ts, reason))
        await self.conn.commit()

    async def remove_mute(self, chat_id, user_id):
        await self.conn.execute("DELETE FROM chat_mutes WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        await self.conn.commit()

    async def get_mutes(self, chat_id):
        async with self.conn.execute("SELECT * FROM chat_mutes WHERE chat_id=? AND (until_ts=0 OR until_ts>?)", (chat_id, int(time.time()))) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ───────── blacklist ─────────
    async def bl_add(self, user_id, reason=""):
        await self.conn.execute("INSERT OR REPLACE INTO bot_blacklist (user_id, reason, added_at) VALUES (?,?,?)", (user_id, reason, int(time.time())))
        await self.conn.commit()

    async def bl_remove(self, user_id):
        await self.conn.execute("DELETE FROM bot_blacklist WHERE user_id=?", (user_id,))
        await self.conn.commit()

    async def bl_check(self, user_id):
        async with self.conn.execute("SELECT 1 FROM bot_blacklist WHERE user_id=?", (user_id,)) as cur:
            return await cur.fetchone() is not None

    async def bl_list(self):
        async with self.conn.execute("SELECT * FROM bot_blacklist") as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ───────── logs ─────────
    async def log(self, actor_id, action, details=""):
        await self.conn.execute("INSERT INTO logs (actor_id, action, details, ts) VALUES (?,?,?,?)", (actor_id, action, details, int(time.time())))
        await self.conn.commit()
        if self.log_hook:
            try:
                self.log_hook(actor_id, action, details)
            except Exception:
                pass

    async def get_logs(self, limit=30):
        async with self.conn.execute("SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_logs_by_actor(self, actor_id, limit=15):
        async with self.conn.execute("SELECT * FROM logs WHERE actor_id=? ORDER BY id DESC LIMIT ?", (actor_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ═════════════ АДМИНЫ ПОДДЕРЖКИ ═════════════
    async def load_staff(self):
        async with self.conn.execute("SELECT user_id FROM staff") as cur:
            self.staff_ids = {r[0] for r in await cur.fetchall()}

    async def add_staff(self, user_id, added_by) -> bool:
        cur = await self.conn.execute("INSERT OR IGNORE INTO staff (user_id, added_by, added_at) VALUES (?,?,?)", (user_id, added_by, int(time.time())))
        await self.conn.commit()
        await self.load_staff()
        return cur.rowcount == 1

    async def remove_staff(self, user_id):
        await self.conn.execute("DELETE FROM staff WHERE user_id=?", (user_id,))
        await self.conn.commit()
        await self.load_staff()

    async def list_staff(self):
        async with self.conn.execute(
            "SELECT s.user_id, s.added_at, u.full_name, u.username FROM staff s LEFT JOIN users u ON u.user_id=s.user_id ORDER BY s.added_at") as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ═════════════ ТИКЕТЫ ПОДДЕРЖКИ ═════════════
    async def get_active_ticket(self, user_id):
        """Последний не закрытый тикет пользователя (open/answered)."""
        async with self.conn.execute(
            "SELECT * FROM tickets WHERE user_id=? AND kind='ticket' AND status IN ('open','answered') ORDER BY id DESC LIMIT 1", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def create_ticket(self, user_id) -> int:
        now = int(time.time())
        cur = await self.conn.execute("INSERT INTO tickets (user_id, status, created_at, updated_at) VALUES (?, 'open', ?, ?)", (user_id, now, now))
        await self.conn.commit()
        return cur.lastrowid

    async def reopen_ticket(self, tid):
        await self.conn.execute("UPDATE tickets SET status='open', updated_at=? WHERE id=?", (int(time.time()), tid))
        await self.conn.commit()

    async def mark_answered(self, tid, staff_id):
        now = int(time.time())
        await self.conn.execute(
            "UPDATE tickets SET status='answered', answered_by=?, answered_at=?, updated_at=?, unread=0 WHERE id=?", (staff_id, now, now, tid))
        await self.conn.commit()

    async def close_ticket(self, tid) -> bool:
        now = int(time.time())
        cur = await self.conn.execute("UPDATE tickets SET status='closed', closed_at=?, updated_at=? WHERE id=? AND status<>'closed'", (now, now, tid))
        await self.conn.commit()
        return cur.rowcount == 1

    async def get_ticket(self, tid):
        async with self.conn.execute(
            "SELECT t.*, u.full_name, u.username FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id WHERE t.id=?", (tid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def ticket_counts(self):
        async with self.conn.execute("SELECT status, COUNT(*) FROM tickets GROUP BY status") as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def tickets_by_status(self, status, limit=8, offset=0):
        order = "ASC" if status == "open" else "DESC"   # ждущие — самые старые сверху
        async with self.conn.execute(
            f"SELECT t.*, u.full_name, u.username FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id "
            f"WHERE t.status=? ORDER BY t.updated_at {order}, t.id {order} LIMIT ? OFFSET ?", (status, limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def user_tickets(self, user_id, limit=5):
        async with self.conn.execute("SELECT * FROM tickets WHERE user_id=? AND status<>'draft' ORDER BY id DESC LIMIT ?", (user_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def add_ticket_message(self, tid, sender, sender_id, text):
        await self.conn.execute(
            "INSERT INTO ticket_messages (ticket_id, sender, sender_id, text, created_at) VALUES (?,?,?,?,?)",
            (tid, sender, sender_id, text, int(time.time())))
        await self.conn.commit()

    async def ticket_messages(self, tid, limit=30):
        """Последние N сообщений тикета в хронологическом порядке."""
        async with self.conn.execute(
            "SELECT * FROM (SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY id DESC LIMIT ?) ORDER BY id", (tid, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def add_notif(self, chat_id, message_id, ticket_id, kind="head"):
        await self.conn.execute(
            "INSERT OR REPLACE INTO ticket_notifs (chat_id, message_id, ticket_id, kind) VALUES (?,?,?,?)", (chat_id, message_id, ticket_id, kind))
        await self.conn.commit()

    async def notif_ticket(self, chat_id, message_id):
        async with self.conn.execute("SELECT ticket_id FROM ticket_notifs WHERE chat_id=? AND message_id=?", (chat_id, message_id)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

    async def head_notifs(self, tid):
        async with self.conn.execute("SELECT chat_id, message_id FROM ticket_notifs WHERE ticket_id=? AND kind='head' ORDER BY rowid", (tid,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ═════════════ ЖИВОЙ ЧАТ С АДМИНОМ ═════════════
    # Чат — это тикет с kind='chat'. Статусы: draft (открыт, сообщений ещё нет) → open → answered → closed.
    async def create_chat(self, user_id) -> int:
        now = int(time.time())
        cur = await self.conn.execute(
            "INSERT INTO tickets (user_id, status, created_at, updated_at, kind) VALUES (?, 'draft', ?, ?, 'chat')", (user_id, now, now))
        await self.conn.commit()
        return cur.lastrowid

    async def get_active_chat(self, user_id):
        async with self.conn.execute(
            "SELECT * FROM tickets WHERE user_id=? AND kind='chat' AND status IN ('draft','open','answered') ORDER BY id DESC LIMIT 1", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def bump_chat_user_msg(self, tid):
        await self.conn.execute("UPDATE tickets SET status='open', updated_at=?, unread=unread+1 WHERE id=?", (int(time.time()), tid))
        await self.conn.commit()

    async def clear_unread(self, tid):
        await self.conn.execute("UPDATE tickets SET unread=0 WHERE id=?", (tid,))
        await self.conn.commit()

    async def stale_chats(self, cutoff_ts):
        async with self.conn.execute(
            "SELECT * FROM tickets WHERE kind='chat' AND status IN ('draft','open','answered') AND updated_at<?", (cutoff_ts,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # кулдауны функций (поддержка / чат): отдельно от кулдауна доната
    async def set_fcd(self, user_id, key, seconds):
        await self.conn.execute("INSERT OR REPLACE INTO feature_cooldowns (user_id, key, until_ts) VALUES (?,?,?)", (user_id, key, int(time.time()) + seconds))
        await self.conn.commit()

    async def get_fcd(self, user_id, key) -> int:
        async with self.conn.execute("SELECT until_ts FROM feature_cooldowns WHERE user_id=? AND key=?", (user_id, key)) as cur:
            row = await cur.fetchone()
        return max(0, row[0] - int(time.time())) if row else 0

    # ═════════════ ИГРОВАЯ ЧАСТЬ ═════════════
    async def get_profile(self, user_id):
        # Обычный SELECT не открывает незавершённую write-транзакцию на общем соединении.
        async with self.conn.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
        if row:
            return dict(row)

        # Создание нового профиля изолируем: отдельная транзакция не блокирует обработчики,
        # которые используют основное соединение db.conn.
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            await conn.execute("INSERT OR IGNORE INTO profiles (user_id) VALUES (?)", (user_id,))
            async with conn.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,)) as cur:
                row = await cur.fetchone()
            await conn.commit()
            return dict(row)
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def _vip_connection(self):
        """Изолированное соединение для атомарных финансовых транзакций (SQLite и Turso)."""
        backend = os.getenv("DATABASE_BACKEND", getattr(config, "DATABASE_BACKEND", "sqlite")).strip().lower()
        if backend == "turso":
            from turso_backend import TursoCompatConnection
            return await TursoCompatConnection.connect()
        conn = await aiosqlite.connect(config.DB_PATH, timeout=10)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA busy_timeout=10000")
        return conn

    async def claim_business_income(self, user_id: int, income_rates: dict[str, int]) -> int:
        """Атомарно начисляет накопленный доход бизнесов, не теряя его при открытии меню."""
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            async with conn.execute(
                "SELECT business_key, level, bought_at, last_claim FROM businesses WHERE user_id=?",
                (user_id,),
            ) as cur:
                rows = await cur.fetchall()

            base_total = 0
            for row in rows:
                key = str(row["business_key"])
                rate = int(income_rates.get(key, 0))
                if rate <= 0:
                    continue
                last_claim = int(row["last_claim"] or 0)
                if last_claim <= 0:
                    # Для старых и выданных через админку бизнесов last_claim
                    # мог остаться равен 0. Стартуем от времени покупки, а если
                    # оно отсутствует — фиксируем начало накопления сейчас.
                    bought_at = int(row["bought_at"] or 0)
                    last_claim = bought_at if bought_at > 0 else now
                    await conn.execute(
                        "UPDATE businesses SET last_claim=? WHERE user_id=? AND business_key=? "
                        "AND COALESCE(last_claim, 0)<=0",
                        (last_claim, user_id, key),
                    )
                hours = max(0, now - last_claim) // 3600
                if hours <= 0:
                    continue
                base_total += hours * rate * max(1, int(row["level"] or 1))
                # Сохраняем остаток неполного часа и не платим одни часы повторно.
                next_claim = last_claim + hours * 3600
                await conn.execute(
                    "UPDATE businesses SET last_claim=? WHERE user_id=? AND business_key=?",
                    (next_claim, user_id, key),
                )

            if base_total <= 0:
                await conn.commit()
                return 0

            async with conn.execute(
                "SELECT coins, vip_until FROM profiles WHERE user_id=?", (user_id,)
            ) as cur:
                profile = await cur.fetchone()
            if profile is None:
                await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (user_id,))
                before = 0
                vip_until = 0
            else:
                before = int(profile["coins"] or 0)
                vip_until = int(profile["vip_until"] or 0)

            amount = base_total
            if vip_until > now:
                amount = amount * (100 + int(config.VIP_INCOME_BONUS_PCT)) // 100

            await conn.execute(
                "UPDATE profiles SET coins=coins+? WHERE user_id=?", (amount, user_id)
            )
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (0, user_id, "business_income", "coins", amount, before, before + amount,
                 "Сбор накопленного дохода бизнеса", f"business_income:{user_id}:{time.time_ns()}", now),
            )
            await conn.commit()
            return amount
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def purchase_economy_asset(
        self, user_id: int, asset_type: str, asset_key: str, base_price: int, max_level: int = 1
    ) -> tuple[bool, str, int]:
        """Атомарная покупка бизнеса/дома/машины с VIP-скидкой и журналом экономики."""
        if asset_type not in {"business", "house", "car"}:
            return False, "Неизвестный тип покупки", 0
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (user_id,))
            async with conn.execute(
                "SELECT coins, vip_until FROM profiles WHERE user_id=?", (user_id,)
            ) as cur:
                profile = await cur.fetchone()
            balance = int(profile["coins"] or 0)
            vip_until = int(profile["vip_until"] or 0)

            if asset_type == "business":
                async with conn.execute(
                    "SELECT level FROM businesses WHERE user_id=? AND business_key=?",
                    (user_id, asset_key),
                ) as cur:
                    owned = await cur.fetchone()
                level = int(owned["level"]) if owned else 0
                if level >= int(max_level):
                    await conn.rollback()
                    return False, "Максимальный уровень уже достигнут", 0
                full_price = int(base_price) * (level + 1)
                operation = "business_upgrade" if owned else "business_purchase"
            elif asset_type == "house":
                async with conn.execute(
                    "SELECT 1 FROM owned_houses WHERE user_id=?", (user_id,)
                ) as cur:
                    owned = await cur.fetchone()
                if owned:
                    await conn.rollback()
                    return False, "Дом уже куплен", 0
                full_price = int(base_price)
                operation = "house_purchase"
            else:
                async with conn.execute(
                    "SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?",
                    (user_id, asset_key),
                ) as cur:
                    owned = await cur.fetchone()
                if owned:
                    await conn.rollback()
                    return False, "Эта машина уже есть", 0
                full_price = int(base_price)
                operation = "car_purchase"

            price = full_price
            if vip_until > now:
                price = max(1, (full_price * (100 - int(config.VIP_SHOP_DISCOUNT_PCT)) + 99) // 100)
            if balance < price:
                await conn.rollback()
                return False, f"Не хватает {price - balance:,} монет", price

            cur = await conn.execute(
                "UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?",
                (price, user_id, price),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, "Баланс изменился. Попробуй ещё раз", price

            if asset_type == "business":
                if owned:
                    await conn.execute(
                        "UPDATE businesses SET level=level+1 WHERE user_id=? AND business_key=?",
                        (user_id, asset_key),
                    )
                else:
                    await conn.execute(
                        "INSERT INTO businesses(user_id,business_key,level,bought_at,last_claim) VALUES(?,?,1,?,?)",
                        (user_id, asset_key, now, now),
                    )
                new_level = level + 1
            elif asset_type == "house":
                await conn.execute(
                    "INSERT INTO owned_houses(user_id,house_key,bought_at) VALUES(?,?,?)",
                    (user_id, asset_key, now),
                )
                new_level = 1
            else:
                await conn.execute(
                    "INSERT INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)",
                    (user_id, asset_key, now),
                )
                new_level = 1

            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (user_id, user_id, operation, asset_type, -price, balance, balance-price,
                 f"Покупка {asset_type}:{asset_key}", now),
            )
            await conn.commit()
            return True, "Покупка выполнена", price
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def create_trade_offer(self, offerer: int, target: int, amount: int) -> tuple[bool, int]:
        """Атомарно резервирует монеты и создаёт предложение обмена."""
        if amount <= 0:
            return False, 0
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (offerer,))
            async with conn.execute("SELECT coins FROM profiles WHERE user_id=?", (offerer,)) as cur:
                row = await cur.fetchone()
            before = int(row["coins"] or 0)
            if before < amount:
                await conn.rollback()
                return False, 0
            cur = await conn.execute(
                "UPDATE profiles SET coins=coins-? WHERE user_id=? AND coins>=?",
                (amount, offerer, amount),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, 0
            cur = await conn.execute(
                "INSERT INTO pending_trades(offerer,target,coins,created_at) VALUES(?,?,?,?)",
                (offerer, target, amount, int(time.time())),
            )
            trade_id = int(cur.lastrowid)
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (offerer, offerer, "trade_escrow", "coins", -amount, before, before-amount,
                 f"Резерв для обмена #{trade_id}", int(time.time())),
            )
            await conn.commit()
            return True, trade_id
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def resolve_trade_offer(self, trade_id: int, actor_id: int, action: str) -> tuple[bool, str, int]:
        """Однократно принимает/отклоняет/возвращает истёкшее предложение обмена."""
        if action not in {"accept", "reject"}:
            return False, "Некорректное действие", 0
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute(
                "SELECT offerer,target,coins,created_at,status FROM pending_trades WHERE id=?",
                (trade_id,),
            ) as cur:
                trade = await cur.fetchone()
            if not trade or trade["status"] != "pending":
                await conn.rollback()
                return False, "Предложение уже обработано", 0
            if int(trade["target"]) != int(actor_id):
                await conn.rollback()
                return False, "Это предложение не тебе", 0

            now = int(time.time())
            expired = now - int(trade["created_at"]) > 300
            status = "expired" if expired else ("accepted" if action == "accept" else "rejected")
            cur = await conn.execute(
                "UPDATE pending_trades SET status=? WHERE id=? AND status='pending'",
                (status, trade_id),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, "Предложение уже обработано", 0

            amount = int(trade["coins"])
            recipient = int(trade["offerer"]) if status in {"expired", "rejected"} else int(trade["target"])
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (recipient,))
            async with conn.execute("SELECT coins FROM profiles WHERE user_id=?", (recipient,)) as cur:
                row = await cur.fetchone()
            before = int(row["coins"] or 0)
            await conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (amount, recipient))
            operation = "trade_refund" if recipient == int(trade["offerer"]) else "trade_accept"
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (actor_id, recipient, operation, "coins", amount, before, before+amount,
                 f"Обмен #{trade_id}: {status}", now),
            )
            await conn.commit()
            return True, status, amount
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def vip_create_coin_order(self, user_id: int, days: int, coins: int) -> int:
        cur = await self.conn.execute(
            "INSERT INTO vip_orders(user_id,days,coins,created_at) VALUES(?,?,?,?)",
            (user_id, days, coins, int(time.time())),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def vip_complete_coin_order(self, order_id: int, user_id: int):
        """Однократно списывает монеты и активирует VIP в одной транзакции."""
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute(
                "SELECT * FROM vip_orders WHERE id=? AND user_id=?", (order_id, user_id)
            ) as cur:
                order = await cur.fetchone()
            if not order or order["status"] != "pending":
                await conn.rollback()
                return False, "Заказ уже обработан или не найден", 0
            now = int(time.time())
            if now - int(order["created_at"]) > 600:
                await conn.execute("UPDATE vip_orders SET status='expired' WHERE id=? AND status='pending'", (order_id,))
                await conn.commit()
                return False, "Время подтверждения заказа истекло. Открой VIP и создай новый заказ", 0

            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (user_id,))
            async with conn.execute("SELECT coins,vip_until FROM profiles WHERE user_id=?", (user_id,)) as cur:
                profile = await cur.fetchone()
            before_coins = int(profile["coins"] or 0)
            before_vip = int(profile["vip_until"] or 0)
            price = int(order["coins"])
            if before_coins < price:
                await conn.rollback()
                return False, f"Не хватает {price - before_coins:,} монет", 0

            new_until = max(now, before_vip) + int(order["days"]) * 86400
            cur = await conn.execute(
                "UPDATE profiles SET coins=coins-?,vip_until=? WHERE user_id=? AND coins>=?",
                (price, new_until, user_id, price),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, "Не удалось списать монеты. Попробуй ещё раз", 0
            cur = await conn.execute(
                "UPDATE vip_orders SET status='completed',completed_at=? WHERE id=? AND status='pending'",
                (now, order_id),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, "Заказ уже обработан", 0

            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (user_id, user_id, "vip_purchase", "coins", -price, before_coins, before_coins-price,
                 f"Покупка VIP на {order['days']} дн.", f"vip_order:{order_id}:coins", now),
            )
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (user_id, user_id, "vip_activate", "vip_days", int(order["days"]), before_vip, new_until,
                 "VIP за игровые монеты", f"vip_order:{order_id}:vip", now),
            )
            await conn.commit()
            return True, "VIP активирован", new_until
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def vip_activate_payment(self, payment_id: int, user_id: int, days: int):
        """Атомарно завершает VIP-платёж и продлевает статус. Повторный платёж не начислит VIP."""
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute(
                "SELECT status,kind,user_id,price_rub FROM payments WHERE id=?", (payment_id,)
            ) as cur:
                payment = await cur.fetchone()
            if (not payment or payment["status"] != "processing" or payment["kind"] != "vip"
                    or int(payment["user_id"]) != int(user_id)):
                await conn.rollback()
                return False, 0

            now = int(time.time())
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (user_id,))
            async with conn.execute("SELECT vip_until FROM profiles WHERE user_id=?", (user_id,)) as cur:
                row = await cur.fetchone()
            before_vip = int(row["vip_until"] or 0)
            new_until = max(now, before_vip) + int(days) * 86400
            await conn.execute("UPDATE profiles SET vip_until=? WHERE user_id=?", (new_until, user_id))
            cur = await conn.execute(
                "UPDATE payments SET status='approved',decided_at=? WHERE id=? AND status='processing'",
                (now, payment_id),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, 0
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (0, user_id, "vip_purchase_rub", "vip_days", int(days), before_vip, new_until,
                 f"Покупка VIP за {int(payment['price_rub'])} ₽", f"vip_payment:{payment_id}", now),
            )
            await conn.commit()
            return True, new_until
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def vip_admin_change(self, user_id: int, days: int, actor_id: int):
        """Выдать/продлить VIP администратором; days=0 снимает статус."""
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (user_id,))
            async with conn.execute("SELECT vip_until FROM profiles WHERE user_id=?", (user_id,)) as cur:
                row = await cur.fetchone()
            before_vip = int(row["vip_until"] or 0)
            new_until = 0 if days == 0 else max(now, before_vip) + int(days) * 86400
            await conn.execute("UPDATE profiles SET vip_until=? WHERE user_id=?", (new_until, user_id))
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (actor_id, user_id, "vip_admin_change", "vip_days", int(days), before_vip, new_until,
                 "VIP выдан администратором" if days else "VIP снят администратором", now),
            )
            await conn.commit()
            return new_until
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def vip_claim_daily(self, user_id: int, amount: int):
        """Ежедневный VIP-бонус — один раз в 24 часа, атомарно."""
        conn = await self._vip_connection()
        try:
            await conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            await conn.execute("INSERT OR IGNORE INTO profiles(user_id) VALUES(?)", (user_id,))
            async with conn.execute("SELECT coins,vip_until,vip_last_bonus FROM profiles WHERE user_id=?", (user_id,)) as cur:
                row = await cur.fetchone()
            if int(row["vip_until"] or 0) <= now:
                await conn.rollback()
                return False, "Активный VIP не найден", 0
            if now - int(row["vip_last_bonus"] or 0) < 86400:
                await conn.rollback()
                return False, "VIP-бонус уже получен. Возвращайся через 24 часа", int(row["coins"] or 0)
            before = int(row["coins"] or 0)
            cur = await conn.execute(
                "UPDATE profiles SET coins=coins+?,vip_last_bonus=? WHERE user_id=? AND vip_until>? AND vip_last_bonus=?",
                (amount, now, user_id, now, int(row["vip_last_bonus"] or 0)),
            )
            if cur.rowcount != 1:
                await conn.rollback()
                return False, "Бонус уже получен", before
            await conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (0, user_id, "vip_daily_bonus", "coins", amount, before, before+amount,
                 "Ежедневный VIP-бонус", f"vip_daily:{user_id}:{now // 86400}", now),
            )
            await conn.commit()
            return True, "VIP-бонус начислен", before + amount
        except Exception:
            await conn.rollback()
            raise
        finally:
            await conn.close()

    async def add_coins(self, user_id, amount):
        await self.get_profile(user_id)
        await self.conn.execute("UPDATE profiles SET coins = coins + ? WHERE user_id=?", (amount, user_id))
        await self.conn.commit()

    async def take_coins(self, user_id, amount) -> bool:
        """Атомарное списание: вернёт False, если не хватает монет."""
        await self.get_profile(user_id)
        cur = await self.conn.execute("UPDATE profiles SET coins = coins - ? WHERE user_id=? AND coins >= ?", (amount, user_id, amount))
        await self.conn.commit()
        return cur.rowcount == 1

    async def record_result(self, user_id, won: bool):
        col = "wins" if won else "losses"
        await self.conn.execute(f"UPDATE profiles SET {col} = {col} + 1 WHERE user_id=?", (user_id,))
        await self.conn.commit()

    async def update_profile(self, user_id, **kw):
        keys = ", ".join(f"{k}=?" for k in kw)
        await self.conn.execute(f"UPDATE profiles SET {keys} WHERE user_id=?", (*kw.values(), user_id))
        await self.conn.commit()

    async def add_rep(self, user_id, amount):
        await self.get_profile(user_id)
        await self.conn.execute("UPDATE profiles SET rep = rep + ? WHERE user_id=?", (amount, user_id))
        await self.conn.commit()

    async def claim_daily(self, user_id, old_last, now, streak, bonus) -> bool:
        """Атомарно выдаёт ежедневный бонус (защита от двойного клика)."""
        await self.get_profile(user_id)
        cur = await self.conn.execute(
            "UPDATE profiles SET last_daily=?, streak=?, coins=coins+? WHERE user_id=? AND last_daily=?",
            (now, streak, bonus, user_id, old_last))
        await self.conn.commit()
        return cur.rowcount == 1

    async def claim_rep_slot(self, user_id, old_last, now) -> bool:
        await self.get_profile(user_id)
        cur = await self.conn.execute("UPDATE profiles SET last_rep=? WHERE user_id=? AND last_rep=?", (now, user_id, old_last))
        await self.conn.commit()
        return cur.rowcount == 1

    async def top_coins(self, limit=10):
        async with self.conn.execute(
            "SELECT u.user_id, u.full_name, p.coins FROM profiles p JOIN users u ON u.user_id=p.user_id WHERE p.coins>0 ORDER BY p.coins DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def top_rep(self, limit=10):
        async with self.conn.execute(
            "SELECT u.user_id, u.full_name, p.rep FROM profiles p JOIN users u ON u.user_id=p.user_id WHERE p.rep<>0 ORDER BY p.rep DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # активность в чатах
    async def track_message(self, chat_id, user_id, day):
        await self.conn.execute(
            "INSERT INTO chat_stats (chat_id, user_id, msgs, day, day_msgs) VALUES (?,?,1,?,1) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET msgs = msgs + 1, "
            "day_msgs = CASE WHEN day = excluded.day THEN day_msgs + 1 ELSE 1 END, day = excluded.day",
            (chat_id, user_id, day))
        await self.conn.commit()

    async def get_chat_stat(self, chat_id, user_id):
        async with self.conn.execute("SELECT * FROM chat_stats WHERE chat_id=? AND user_id=?", (chat_id, user_id)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {"msgs": 0, "day_msgs": 0, "day": ""}

    async def chat_rank(self, chat_id, user_id):
        async with self.conn.execute(
            "SELECT COUNT(*)+1 FROM chat_stats WHERE chat_id=? AND msgs > COALESCE((SELECT msgs FROM chat_stats WHERE chat_id=? AND user_id=?),0)",
            (chat_id, chat_id, user_id)) as cur:
            return (await cur.fetchone())[0]

    async def top_chat(self, chat_id, day=None, limit=10):
        if day:
            q = ("SELECT u.user_id, u.full_name, s.day_msgs AS n FROM chat_stats s JOIN users u ON u.user_id=s.user_id "
                 "WHERE s.chat_id=? AND s.day=? AND s.day_msgs>0 ORDER BY s.day_msgs DESC LIMIT ?")
            args = (chat_id, day, limit)
        else:
            q = ("SELECT u.user_id, u.full_name, s.msgs AS n FROM chat_stats s JOIN users u ON u.user_id=s.user_id "
                 "WHERE s.chat_id=? AND s.msgs>0 ORDER BY s.msgs DESC LIMIT ?")
            args = (chat_id, limit)
        async with self.conn.execute(q, args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def random_chat_member(self, chat_id, exclude=None):
        async with self.conn.execute(
            "SELECT u.user_id, u.full_name FROM chat_stats s JOIN users u ON u.user_id=s.user_id WHERE s.chat_id=? AND u.user_id<>? ORDER BY RANDOM() LIMIT 1",
            (chat_id, exclude or 0)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    # браки
    async def get_spouse(self, chat_id, user_id):
        async with self.conn.execute(
            "SELECT * FROM marriages WHERE chat_id=? AND (user1=? OR user2=?)", (chat_id, user_id, user_id)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        return {"spouse": row["user2"] if row["user1"] == user_id else row["user1"], "since": row["since"]}

    async def marry(self, chat_id, a, b):
        await self.conn.execute("INSERT OR REPLACE INTO marriages (chat_id, user1, user2, since) VALUES (?,?,?,?)", (chat_id, a, b, int(time.time())))
        await self.conn.commit()

    async def divorce(self, chat_id, user_id):
        await self.conn.execute("DELETE FROM marriages WHERE chat_id=? AND (user1=? OR user2=?)", (chat_id, user_id, user_id))
        await self.conn.commit()

    async def list_marriages(self, chat_id, limit=20):
        async with self.conn.execute(
            "SELECT m.user1, m.user2, m.since, a.full_name AS n1, b.full_name AS n2 FROM marriages m "
            "LEFT JOIN users a ON a.user_id=m.user1 LEFT JOIN users b ON b.user_id=m.user2 "
            "WHERE m.chat_id=? ORDER BY m.since LIMIT ?", (chat_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]


    # ───────── кто нажал /start ─────────
    async def record_starter(self, user_id, username, full_name):
        await self.conn.execute(
            "INSERT INTO starters (user_id, username, full_name, started_at) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, full_name=excluded.full_name",
            (user_id, username, full_name, int(time.time())))
        await self.conn.commit()

    async def count_starters(self, since: int = 0):
        async with self.conn.execute("SELECT COUNT(*) FROM starters WHERE started_at>=?", (since,)) as cur:
            return (await cur.fetchone())[0]

    async def list_starters(self, limit=20, offset=0):
        async with self.conn.execute(
            "SELECT s.user_id, COALESCE(u.username, s.username) AS username, COALESCE(u.full_name, s.full_name) AS full_name, "
            "u.seq_id AS seq_id, s.started_at FROM starters s LEFT JOIN users u ON u.user_id=s.user_id "
            "ORDER BY s.started_at DESC, s.user_id DESC LIMIT ? OFFSET ?", (limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ───────── игровые сессии (сапёр, ракета) ─────────
    async def create_session(self, user_id, kind, bet, state) -> int:
        cur = await self.conn.execute(
            "INSERT INTO game_sessions (user_id, kind, bet, state, created_at) VALUES (?,?,?,?,?)",
            (user_id, kind, bet, json.dumps(state), int(time.time())))
        await self.conn.commit()
        return cur.lastrowid

    async def get_session(self, sid):
        async with self.conn.execute("SELECT * FROM game_sessions WHERE id=?", (sid,)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["state"] = json.loads(d["state"] or "{}")
        return d

    async def active_session(self, user_id, kind):
        async with self.conn.execute(
            "SELECT id FROM game_sessions WHERE user_id=? AND kind=? AND status='active' ORDER BY id DESC LIMIT 1",
            (user_id, kind)) as cur:
            row = await cur.fetchone()
        return await self.get_session(row[0]) if row else None

    async def save_session_state(self, sid, state):
        await self.conn.execute("UPDATE game_sessions SET state=? WHERE id=? AND status='active'", (json.dumps(state), sid))
        await self.conn.commit()

    async def finish_session(self, sid, state, payout) -> bool:
        """Атомарно закрывает игру: True только для того, кто закрыл первым (защита от двойной выплаты)."""
        cur = await self.conn.execute(
            "UPDATE game_sessions SET status='done', state=?, payout=? WHERE id=? AND status='active'",
            (json.dumps(state), payout, sid))
        await self.conn.commit()
        return cur.rowcount == 1

    async def refund_active(self, kind) -> int:
        """Возвращает ставки по незавершённым играм (например, ракета после перезапуска бота)."""
        async with self.conn.execute("SELECT id, user_id, bet FROM game_sessions WHERE kind=? AND status='active'", (kind,)) as cur:
            rows = [tuple(r) for r in await cur.fetchall()]
        n = 0
        for sid, uid, bet in rows:
            cur = await self.conn.execute("UPDATE game_sessions SET status='refunded' WHERE id=? AND status='active'", (sid,))
            if cur.rowcount == 1:
                await self.conn.execute("INSERT OR IGNORE INTO profiles (user_id) VALUES (?)", (uid,))
                await self.conn.execute("UPDATE profiles SET coins = coins + ? WHERE user_id=?", (bet, uid))
                n += 1
        await self.conn.commit()
        return n


    # ═════════════ 🏆 топ казино за неделю ═════════════
    async def week_add(self, week: str, user_id: int, wagered: int, won: int):
        await self.conn.execute(
            "INSERT INTO casino_week (week, user_id, wagered, won, games) VALUES (?,?,?,?,1) "
            "ON CONFLICT(week, user_id) DO UPDATE SET wagered = wagered + excluded.wagered, won = won + excluded.won, games = games + 1",
            (week, user_id, wagered, won))
        await self.conn.commit()

    async def week_board(self, week: str, min_wagered: int = 0, min_games: int = 0, limit: int = 10):
        """Топ недели по чистому выигрышу (выплаты − ставки)."""
        async with self.conn.execute(
            "SELECT w.user_id, COALESCE(u.full_name, '') AS full_name, w.wagered, w.won, w.games, (w.won - w.wagered) AS net "
            "FROM casino_week w LEFT JOIN users u ON u.user_id = w.user_id "
            "WHERE w.week=? AND w.wagered>=? AND w.games>=? ORDER BY net DESC, w.wagered DESC LIMIT ?",
            (week, min_wagered, min_games, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def week_rank(self, week: str, user_id: int, min_wagered: int = 0, min_games: int = 0):
        """(место, строка) игрока в топе недели или (None, строка/None), если не проходит по минимумам."""
        async with self.conn.execute("SELECT *, (won - wagered) AS net FROM casino_week WHERE week=? AND user_id=?", (week, user_id)) as cur:
            row = await cur.fetchone()
        if not row:
            return None, None
        row = dict(row)
        if row["wagered"] < min_wagered or row["games"] < min_games:
            return None, row
        async with self.conn.execute(
            "SELECT COUNT(*)+1 FROM casino_week WHERE week=? AND wagered>=? AND games>=? AND (won - wagered) > ?",
            (week, min_wagered, min_games, row["net"])) as cur:
            return (await cur.fetchone())[0], row

    # ═════════════ 🎁 сундук ═════════════
    async def chest_get(self, user_id: int) -> dict:
        await self.conn.execute("INSERT OR IGNORE INTO chest (user_id) VALUES (?)", (user_id,))
        async with self.conn.execute("SELECT * FROM chest WHERE user_id=?", (user_id,)) as cur:
            return dict(await cur.fetchone())

    async def chest_claim(self, user_id: int, today: str, yesterday: str) -> int | None:
        """Атомарно «открывает» сундук за сегодня. Возвращает новую длину серии или None, если сегодня уже открывали."""
        await self.conn.execute("INSERT OR IGNORE INTO chest (user_id) VALUES (?)", (user_id,))
        cur = await self.conn.execute(
            "UPDATE chest SET streak = CASE WHEN last_day=? THEN streak + 1 ELSE 1 END, last_day=?, opened = opened + 1 "
            "WHERE user_id=? AND last_day<>?", (yesterday, today, user_id, today))
        if cur.rowcount != 1:
            await self.conn.commit()
            return None
        await self.conn.execute("UPDATE chest SET best = MAX(best, streak) WHERE user_id=?", (user_id,))
        await self.conn.commit()
        async with self.conn.execute("SELECT streak FROM chest WHERE user_id=?", (user_id,)) as cur2:
            return (await cur2.fetchone())[0]

    # ═════════════ 🎣 мини-игры без ставок ═════════════
    async def mg_add(self, user_id: int, kind: str, earned: int):
        await self.conn.execute(
            "INSERT INTO mg_stats (user_id, kind, n, earned) VALUES (?,?,1,?) "
            "ON CONFLICT(user_id, kind) DO UPDATE SET n = n + 1, earned = earned + excluded.earned", (user_id, kind, earned))
        await self.conn.commit()

    async def mg_get(self, user_id: int, kind: str) -> dict:
        async with self.conn.execute("SELECT n, earned FROM mg_stats WHERE user_id=? AND kind=?", (user_id, kind)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else {"n": 0, "earned": 0}

    # ═════════════ 🔔 jackpot-лента ═════════════
    async def jackpot_add(self, user_id: int, name: str, game: str, bet: int, payout: int):
        await self.conn.execute("INSERT INTO jackpots (user_id, name, game, bet, payout, ts) VALUES (?,?,?,?,?,?)",
                                (user_id, name, game, bet, payout, int(time.time())))
        await self.conn.commit()

    async def jackpot_last(self, limit: int = 10):
        async with self.conn.execute("SELECT * FROM jackpots ORDER BY id DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ═════════════ ⚔️ турниры ═════════════
    async def tourney_create(self, chat_id: int, creator: int, fee: int, ends_at: int) -> int:
        cur = await self.conn.execute(
            "INSERT INTO tournaments (chat_id, creator, fee, ends_at, created_at) VALUES (?,?,?,?,?)",
            (chat_id, creator, fee, ends_at, int(time.time())))
        await self.conn.commit()
        return cur.lastrowid

    async def tourney_get(self, tid: int):
        async with self.conn.execute("SELECT * FROM tournaments WHERE id=?", (tid,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def tourney_open_in_chat(self, chat_id: int):
        async with self.conn.execute("SELECT * FROM tournaments WHERE chat_id=? AND status='open' ORDER BY id DESC LIMIT 1", (chat_id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def tourney_set_msg(self, tid: int, msg_id: int):
        await self.conn.execute("UPDATE tournaments SET msg_id=? WHERE id=?", (msg_id, tid))
        await self.conn.commit()

    async def tourney_players(self, tid: int):
        async with self.conn.execute("SELECT user_id, name FROM tournament_players WHERE tid=? ORDER BY joined_at, user_id", (tid,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def tourney_join(self, tid: int, user_id: int, name: str, max_players: int) -> bool:
        """Вставка игрока — только пока турнир открыт и есть места (проверка прямо в SQL, без гонок с закрытием регистрации)."""
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO tournament_players (tid, user_id, name, joined_at) "
            "SELECT ?,?,?,? WHERE EXISTS (SELECT 1 FROM tournaments WHERE id=? AND status='open') "
            "AND (SELECT COUNT(*) FROM tournament_players WHERE tid=?) < ?",
            (tid, user_id, name, int(time.time()), tid, tid, max_players))
        await self.conn.commit()
        return cur.rowcount == 1

    async def tourney_leave(self, tid: int, user_id: int) -> bool:
        cur = await self.conn.execute(
            "DELETE FROM tournament_players WHERE tid=? AND user_id=? AND EXISTS (SELECT 1 FROM tournaments WHERE id=? AND status='open')",
            (tid, user_id, tid))
        await self.conn.commit()
        return cur.rowcount == 1

    async def tourney_set_status(self, tid: int, old: str, new: str) -> bool:
        """Атомарный переход статуса: True только для того, кто перевёл первым."""
        cur = await self.conn.execute("UPDATE tournaments SET status=? WHERE id=? AND status=?", (new, tid, old))
        await self.conn.commit()
        return cur.rowcount == 1

    async def tourney_due(self, now: int):
        async with self.conn.execute("SELECT * FROM tournaments WHERE status='open' AND ends_at<=?", (now,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def tourney_by_status(self, status: str):
        async with self.conn.execute("SELECT * FROM tournaments WHERE status=?", (status,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ═════════════ ⭐ уровни и XP ═════════════
    async def level_get(self, user_id: int) -> dict:
        await self.conn.execute("INSERT OR IGNORE INTO levels (user_id) VALUES (?)", (user_id,))
        async with self.conn.execute("SELECT * FROM levels WHERE user_id=?", (user_id,)) as cur:
            return dict(await cur.fetchone())

    async def level_add_xp(self, user_id: int, amount: int) -> tuple[int, int]:
        """Атомарно прибавляет XP. Возвращает (xp_до, xp_после)."""
        await self.conn.execute("INSERT OR IGNORE INTO levels (user_id) VALUES (?)", (user_id,))
        async with self.conn.execute("SELECT xp FROM levels WHERE user_id=?", (user_id,)) as cur:
            before = (await cur.fetchone())[0]
        await self.conn.execute("UPDATE levels SET xp = xp + ? WHERE user_id=?", (amount, user_id))
        await self.conn.commit()
        return before, before + amount

    async def level_set_level(self, user_id: int, level: int):
        await self.conn.execute("UPDATE levels SET level=? WHERE user_id=?", (level, user_id))
        await self.conn.commit()

    async def level_top(self, limit: int = 10):
        async with self.conn.execute(
                "SELECT l.user_id, l.xp, l.level, u.full_name, u.game_nick FROM levels l LEFT JOIN users u ON u.user_id=l.user_id "
                "WHERE l.xp > 0 ORDER BY l.xp DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def level_rank(self, user_id: int) -> int:
        async with self.conn.execute(
                "SELECT COUNT(*)+1 FROM levels WHERE xp > (SELECT COALESCE(xp,0) FROM levels WHERE user_id=?)", (user_id,)) as cur:
            return (await cur.fetchone())[0]

    # ═════════════ 📦 кейсы, билеты, коллекция ═════════════
    async def case_stat_add(self, user_id: int, key: str, opened: int, spent: int, earned: int):
        await self.conn.execute(
            "INSERT INTO case_stats (user_id, case_key, opened, spent, earned) VALUES (?,?,?,?,?) "
            "ON CONFLICT(user_id, case_key) DO UPDATE SET opened = opened + excluded.opened, "
            "spent = spent + excluded.spent, earned = earned + excluded.earned", (user_id, key, opened, spent, earned))
        await self.conn.commit()

    async def case_stats_all(self, user_id: int) -> dict:
        async with self.conn.execute("SELECT case_key, opened, spent, earned FROM case_stats WHERE user_id=?", (user_id,)) as cur:
            return {r[0]: {"opened": r[1], "spent": r[2], "earned": r[3]} for r in await cur.fetchall()}

    async def ticket_add(self, user_id: int, key: str, qty: int = 1):
        await self.conn.execute(
            "INSERT INTO case_tickets (user_id, case_key, qty) VALUES (?,?,?) "
            "ON CONFLICT(user_id, case_key) DO UPDATE SET qty = qty + excluded.qty", (user_id, key, qty))
        await self.conn.commit()

    async def ticket_take(self, user_id: int, key: str, qty: int = 1) -> bool:
        cur = await self.conn.execute(
            "UPDATE case_tickets SET qty = qty - ? WHERE user_id=? AND case_key=? AND qty >= ?", (qty, user_id, key, qty))
        await self.conn.commit()
        return cur.rowcount == 1

    async def tickets_all(self, user_id: int) -> dict:
        async with self.conn.execute("SELECT case_key, qty FROM case_tickets WHERE user_id=? AND qty > 0", (user_id,)) as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def item_add(self, user_id: int, item: str, qty: int = 1) -> int:
        """Кладёт предмет в коллекцию, возвращает сколько их стало (1 = нашёл впервые)."""
        await self.conn.execute(
            "INSERT INTO case_items (user_id, item, qty) VALUES (?,?,?) "
            "ON CONFLICT(user_id, item) DO UPDATE SET qty = qty + excluded.qty", (user_id, item, qty))
        await self.conn.commit()
        async with self.conn.execute("SELECT qty FROM case_items WHERE user_id=? AND item=?", (user_id, item)) as cur:
            return (await cur.fetchone())[0]

    async def items_all(self, user_id: int) -> dict:
        async with self.conn.execute("SELECT item, qty FROM case_items WHERE user_id=? AND qty > 0", (user_id,)) as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    # ═════════════ ЛИДЕРКИ (список, на кого можно открывать набор) ═════════════
    async def leader_list(self):
        async with self.conn.execute("SELECT * FROM leader_list ORDER BY id") as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def leader_get(self, lid):
        async with self.conn.execute("SELECT * FROM leader_list WHERE id=?", (lid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def leader_add(self, title) -> bool:
        cur = await self.conn.execute("INSERT OR IGNORE INTO leader_list (title, created_at) VALUES (?,?)", (title, int(time.time())))
        await self.conn.commit()
        return cur.rowcount == 1

    async def leader_delete(self, lid):
        await self.conn.execute("DELETE FROM leader_list WHERE id=?", (lid,))
        await self.conn.commit()

    # ═════════════ СОСТАВ: кто стоит на админке / лидерке ═════════════
    _POST_SELECT = ("SELECT p.*, u.username, u.full_name, u.seq_id, u.game_nick, "
                    "(SELECT COUNT(*) FROM warns w WHERE w.post_id=p.id AND w.active=1) AS warn_n FROM staff_posts p "
                    "LEFT JOIN users u ON u.user_id=p.user_id ")

    async def post_grant(self, user_id, kind, title, level=0, app_id=0, term_days=0) -> int:
        """Выдаёт должность. Админка: одна активная на человека (повторная выдача меняет уровень).
        Лидерка: новая заменяет прежнюю."""
        now = int(time.time())
        async with self.conn.execute(
                "SELECT * FROM staff_posts WHERE user_id=? AND kind=? AND status='active'", (user_id, kind)) as cur:
            old = await cur.fetchone()
        if old:
            if kind == "admin":
                if old["level"] < config.OWNER_ADMIN_LEVEL:   # 6 уровень (владелец) не понижаем
                    await self.conn.execute("UPDATE staff_posts SET title=?, level=?, app_id=? WHERE id=?", (title, level, app_id, old["id"]))
                    await self.conn.commit()
                    await self.refresh_seniors()
                return old["id"]
            if old["title"] == title:
                return old["id"]
            await self.conn.execute("UPDATE staff_posts SET status='ended', outcome='replaced', ended_at=? WHERE id=?", (now, old["id"]))
        cur = await self.conn.execute(
            "INSERT INTO staff_posts (user_id, kind, title, level, started_at, app_id, term_days) VALUES (?,?,?,?,?,?,?)",
            (user_id, kind, title, level, now, app_id, term_days))
        await self.conn.commit()
        await self.refresh_seniors()
        return cur.lastrowid

    async def post_get(self, pid):
        async with self.conn.execute(self._POST_SELECT + "WHERE p.id=?", (pid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def post_count(self, kind=None, status="active", exclude_user=None) -> int:
        q, args = "SELECT COUNT(*) FROM staff_posts p WHERE p.status=?", [status]
        if kind:
            q += " AND p.kind=?"
            args.append(kind)
        if exclude_user is not None:
            q += " AND p.user_id<>?"
            args.append(exclude_user)
        async with self.conn.execute(q, args) as cur:
            return (await cur.fetchone())[0]

    async def post_list(self, kind=None, limit=8, offset=0, exclude_user=None):
        q, args = self._POST_SELECT + "WHERE p.status='active'", []
        if kind:
            q += " AND p.kind=?"
            args.append(kind)
        if exclude_user is not None:
            q += " AND p.user_id<>?"
            args.append(exclude_user)
        q += " ORDER BY p.kind, p.level DESC, p.title, p.started_at LIMIT ? OFFSET ?"
        async with self.conn.execute(q, (*args, limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def post_history_count(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM staff_posts WHERE status='ended' AND outcome<>'replaced'") as cur:
            return (await cur.fetchone())[0]

    async def post_history(self, limit=8, offset=0):
        async with self.conn.execute(
                self._POST_SELECT + "WHERE p.status='ended' AND p.outcome<>'replaced' ORDER BY p.ended_at DESC, p.id DESC LIMIT ? OFFSET ?",
                (limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def user_posts_active(self, user_id):
        async with self.conn.execute(
                "SELECT * FROM staff_posts WHERE user_id=? AND status='active' ORDER BY kind, level DESC", (user_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def post_finish(self, pid, outcome, by_id) -> bool:
        """Атомарно снимает с должности (outcome: left / failed / served). True — только первому, кто нажал."""
        cur = await self.conn.execute(
            "UPDATE staff_posts SET status='ended', outcome=?, ended_at=?, ended_by=? WHERE id=? AND status='active'",
            (outcome, int(time.time()), by_id, pid))
        await self.conn.commit()
        await self.refresh_seniors()
        return cur.rowcount == 1

    async def post_set_level(self, pid, level, title):
        await self.conn.execute("UPDATE staff_posts SET level=?, title=? WHERE id=? AND status='active'", (level, title, pid))
        await self.conn.commit()
        await self.refresh_seniors()

    async def reward_claim(self, pid) -> bool:
        """Атомарно «занимает» выдачу награды: один «отстоял» = одна награда."""
        cur = await self.conn.execute(
            "UPDATE staff_posts SET reward_status='processing' WHERE id=? AND outcome='served' AND reward_status IN ('none','failed')", (pid,))
        await self.conn.commit()
        return cur.rowcount == 1

    async def reward_set(self, pid, status, code=""):
        await self.conn.execute("UPDATE staff_posts SET reward_status=?, reward_code=? WHERE id=?", (status, code, pid))
        await self.conn.commit()

    # ═════════════ МУТ В БОТЕ ═════════════
    async def bot_mute_add(self, user_id, until_ts, reason, by_id):
        await self.conn.execute(
            "INSERT OR REPLACE INTO bot_mutes (user_id, until_ts, reason, by_id, created_at) VALUES (?,?,?,?,?)",
            (user_id, until_ts, reason, by_id, int(time.time())))
        await self.conn.commit()

    async def bot_mute_get(self, user_id):
        """Активный мут или None (истёкший удаляется)."""
        async with self.conn.execute("SELECT * FROM bot_mutes WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        if row["until_ts"] and row["until_ts"] <= int(time.time()):
            await self.bot_mute_remove(user_id)
            return None
        return dict(row)

    async def bot_mute_remove(self, user_id):
        await self.conn.execute("DELETE FROM bot_mutes WHERE user_id=?", (user_id,))
        await self.conn.commit()

    async def bot_mute_list(self, limit=20):
        async with self.conn.execute(
                "SELECT m.*, u.username, u.full_name, u.game_nick FROM bot_mutes m LEFT JOIN users u ON u.user_id=m.user_id "
                "WHERE m.until_ts=0 OR m.until_ts>? ORDER BY m.created_at DESC LIMIT ?", (int(time.time()), limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]


    # ═════════════ СТАРШИЕ АДМИНЫ ═════════════
    async def refresh_seniors(self):
        async with self.conn.execute(
                "SELECT DISTINCT user_id FROM staff_posts WHERE kind='admin' AND status='active' AND level>=? AND user_id<>?",
                (config.SENIOR_REVIEW_MIN_LEVEL, config.OWNER_ID)) as cur:
            self.senior_ids = {r[0] for r in await cur.fetchall()}

    # ═════════════ СРОК ОТСТОЯ ═════════════
    async def post_set_term(self, pid, days):
        await self.conn.execute("UPDATE staff_posts SET term_days=?, term_notified=0 WHERE id=?", (days, pid))
        await self.conn.commit()

    async def posts_term_due(self, now):
        """Активные должности, у которых срок вышел, а владельцу ещё не сообщали."""
        async with self.conn.execute(
                self._POST_SELECT + "WHERE p.status='active' AND p.term_days>0 AND p.term_notified=0 "
                "AND p.started_at + p.term_days*86400 <= ? AND p.level<?", (now, config.OWNER_ADMIN_LEVEL)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def post_mark_notified(self, pid):
        await self.conn.execute("UPDATE staff_posts SET term_notified=1 WHERE id=?", (pid,))
        await self.conn.commit()

    # ═════════════ ВЫГОВОРЫ ═════════════
    async def warn_add(self, user_id, post_id, reason, by_id) -> int:
        cur = await self.conn.execute(
            "INSERT INTO warns (user_id, post_id, reason, by_id, created_at) VALUES (?,?,?,?,?)",
            (user_id, post_id, reason, by_id, int(time.time())))
        await self.conn.commit()
        return cur.lastrowid

    async def warn_get(self, wid):
        async with self.conn.execute("SELECT * FROM warns WHERE id=?", (wid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def warn_list(self, post_id):
        async with self.conn.execute("SELECT * FROM warns WHERE post_id=? AND active=1 ORDER BY id", (post_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def warn_count(self, post_id) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM warns WHERE post_id=? AND active=1", (post_id,)) as cur:
            return (await cur.fetchone())[0]

    async def warn_remove(self, wid) -> bool:
        cur = await self.conn.execute("UPDATE warns SET active=0 WHERE id=? AND active=1", (wid,))
        await self.conn.commit()
        return cur.rowcount == 1

    async def warn_count_user(self, user_id) -> int:
        """Активные выговоры на текущих должностях человека."""
        async with self.conn.execute(
                "SELECT COUNT(*) FROM warns w JOIN staff_posts p ON p.id=w.post_id "
                "WHERE w.user_id=? AND w.active=1 AND p.status='active'", (user_id,)) as cur:
            return (await cur.fetchone())[0]

    # ═════════════ ЖАЛОБЫ ═════════════
    _CMP_SELECT = ("SELECT c.*, u.username AS u_username, u.full_name AS u_name, u.game_nick AS u_nick, "
                   "t.username AS t_username, t.full_name AS t_name, t.game_nick AS t_nick FROM complaints c "
                   "LEFT JOIN users u ON u.user_id=c.user_id LEFT JOIN users t ON t.user_id=c.target_user_id ")

    async def complaint_create(self, user_id, target_user_id, post_id, target_label, text, photo_id="") -> int:
        cur = await self.conn.execute(
            "INSERT INTO complaints (user_id, target_user_id, post_id, target_label, text, photo_id, created_at) VALUES (?,?,?,?,?,?,?)",
            (user_id, target_user_id, post_id, target_label, text, photo_id, int(time.time())))
        await self.conn.commit()
        return cur.lastrowid

    async def complaint_get(self, cid):
        async with self.conn.execute(self._CMP_SELECT + "WHERE c.id=?", (cid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def complaint_counts(self):
        async with self.conn.execute("SELECT status, COUNT(*) FROM complaints GROUP BY status") as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def complaints_by_status(self, status, limit=8, offset=0):
        order = "ASC" if status == "pending" else "DESC"
        async with self.conn.execute(
                self._CMP_SELECT + f"WHERE c.status=? ORDER BY c.id {order} LIMIT ? OFFSET ?", (status, limit, offset)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def complaint_decide(self, cid, status, reviewer_id) -> bool:
        cur = await self.conn.execute(
            "UPDATE complaints SET status=?, reviewer_id=?, decided_at=? WHERE id=? AND status='pending'",
            (status, reviewer_id, int(time.time()), cid))
        await self.conn.commit()
        return cur.rowcount == 1

    # ═════════════ СТАТИСТИКА ═════════════
    async def stats_apps(self, since=0):
        async with self.conn.execute("SELECT status, COUNT(*) FROM applications WHERE created_at>=? GROUP BY status", (since,)) as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def stats_reviewers(self, limit=5):
        async with self.conn.execute(
                "SELECT a.reviewer_id AS uid, u.full_name, u.game_nick, u.username, COUNT(*) AS n, "
                "SUM(CASE WHEN a.status='accepted' THEN 1 ELSE 0 END) AS ok FROM applications a "
                "LEFT JOIN users u ON u.user_id=a.reviewer_id WHERE a.status<>'pending' AND a.reviewer_id>0 "
                "GROUP BY a.reviewer_id ORDER BY n DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def stats_outcomes(self):
        async with self.conn.execute(
                "SELECT outcome, COUNT(*) AS n, AVG(ended_at - started_at) AS avg_sec FROM staff_posts "
                "WHERE status='ended' AND outcome<>'replaced' GROUP BY outcome") as cur:
            return {r[0]: {"n": r[1], "avg_days": int((r[2] or 0) // 86400)} for r in await cur.fetchall()}

    async def stats_warns_active(self) -> int:
        async with self.conn.execute(
                "SELECT COUNT(*) FROM warns w JOIN staff_posts p ON p.id=w.post_id WHERE w.active=1 AND p.status='active'") as cur:
            return (await cur.fetchone())[0]

    async def stats_mutes_active(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM bot_mutes WHERE until_ts=0 OR until_ts>?", (int(time.time()),)) as cur:
            return (await cur.fetchone())[0]

    # ═════════════ ⭐ ОЦЕНКА АДМИНОВ ═════════════
    async def rating_add(self, ticket_id, user_id, staff_id, stars) -> bool:
        """Одна оценка на тикет/чат. False — уже оценивали."""
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO ratings (ticket_id, user_id, staff_id, stars, created_at) VALUES (?,?,?,?,?)",
            (ticket_id, user_id, staff_id, stars, int(time.time())))
        await self.conn.commit()
        return cur.rowcount == 1

    async def rating_get(self, ticket_id):
        async with self.conn.execute("SELECT * FROM ratings WHERE ticket_id=?", (ticket_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def rating_board(self, since=0, limit=15):
        """Рейтинг админов: средняя оценка и число оценок с момента since (unix). Лучшие сверху."""
        async with self.conn.execute(
                "SELECT r.staff_id AS uid, u.full_name, u.game_nick, u.username, COUNT(*) AS n, AVG(r.stars) AS avg "
                "FROM ratings r LEFT JOIN users u ON u.user_id=r.staff_id WHERE r.created_at>=? "
                "GROUP BY r.staff_id ORDER BY avg DESC, n DESC LIMIT ?", (since, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def rating_of(self, staff_id, since=0) -> dict:
        """{'n': число оценок, 'avg': средняя, 'dist': {1: сколько, ..., 5: сколько}}"""
        async with self.conn.execute(
                "SELECT stars, COUNT(*) FROM ratings WHERE staff_id=? AND created_at>=? GROUP BY stars", (staff_id, since)) as cur:
            dist = {r[0]: r[1] for r in await cur.fetchall()}
        n = sum(dist.values())
        avg = (sum(k * v for k, v in dist.items()) / n) if n else 0.0
        return {"n": n, "avg": avg, "dist": {i: dist.get(i, 0) for i in range(1, 6)}}

    # ═════════════ 📚 ЭКЗАМЕН ПЕРЕД АНКЕТОЙ ═════════════
    async def exam_start(self, user_id, total) -> int:
        cur = await self.conn.execute(
            "INSERT INTO exam_attempts (user_id, total, started_at) VALUES (?,?,?)", (user_id, total, int(time.time())))
        await self.conn.commit()
        return cur.lastrowid

    async def exam_finish(self, attempt_id, score, passed, status="done"):
        await self.conn.execute(
            "UPDATE exam_attempts SET score=?, passed=?, status=?, finished_at=? WHERE id=? AND status='running'",
            (score, 1 if passed else 0, status, int(time.time()), attempt_id))
        await self.conn.commit()

    async def exam_passed_since(self, user_id, since) -> dict | None:
        """Последняя сданная попытка не раньше since (unix) — или None."""
        async with self.conn.execute(
                "SELECT * FROM exam_attempts WHERE user_id=? AND passed=1 AND finished_at>=? ORDER BY id DESC LIMIT 1",
                (user_id, since)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def exam_last(self, user_id) -> dict | None:
        """Последняя ЗАВЕРШЁННАЯ попытка (брошенные не считаем)."""
        async with self.conn.execute(
                "SELECT * FROM exam_attempts WHERE user_id=? AND status IN ('done','quit') ORDER BY id DESC LIMIT 1", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def exam_counts(self, user_id) -> dict:
        async with self.conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(passed),0) FROM exam_attempts WHERE user_id=? AND status IN ('done','quit')", (user_id,)) as cur:
            r = await cur.fetchone()
        return {"tries": r[0], "passed": r[1]}

    # ═════════════ 🗂 ДОСЬЕ ═════════════
    async def dossier_data(self, user_id, exclude_app=0) -> dict:
        """Всё про человека одним пакетом: заявки, должности, выговоры, жалобы на него, экзамен, рейтинг, мут/ЧС."""
        q = self.conn.execute
        async with q("SELECT id, kind, position_title, status, comment, created_at, decided_at, reviewer_id FROM applications "
                     "WHERE user_id=? AND id<>? ORDER BY id DESC", (user_id, exclude_app)) as cur:
            apps = [dict(r) for r in await cur.fetchall()]
        async with q("SELECT id, kind, title, level, status, outcome, started_at, ended_at FROM staff_posts "
                     "WHERE user_id=? ORDER BY id DESC", (user_id,)) as cur:
            posts = [dict(r) for r in await cur.fetchall()]
        async with q("SELECT w.id, w.reason, w.created_at, w.active, p.title AS post_title, p.kind AS post_kind, p.status AS post_status "
                     "FROM warns w LEFT JOIN staff_posts p ON p.id=w.post_id WHERE w.user_id=? ORDER BY w.id DESC", (user_id,)) as cur:
            warns = [dict(r) for r in await cur.fetchall()]
        async with q("SELECT id, status, text, created_at FROM complaints WHERE target_user_id=? ORDER BY id DESC", (user_id,)) as cur:
            complaints = [dict(r) for r in await cur.fetchall()]
        async with q("SELECT 1 FROM bot_blacklist WHERE user_id=?", (user_id,)) as cur:
            blacklisted = await cur.fetchone() is not None
        return {
            "apps": apps, "posts": posts, "warns": warns, "complaints": complaints, "blacklisted": blacklisted,
            "mute": await self.bot_mute_get(user_id),
            "exam": await self.exam_last(user_id), "exam_n": await self.exam_counts(user_id),
            "rating": await self.rating_of(user_id),
            "user": await self.get_user(user_id),
        }


    # ═════════════ Aurora v13: события, безопасность и обмен активами ═════════════
    async def suspicious_add(self, user_id: int, kind: str, details: str = "", risk: int = 1):
        await self.conn.execute(
            "INSERT INTO suspicious_activity(user_id,kind,details,risk,created_at) VALUES(?,?,?,?,?)",
            (int(user_id), str(kind)[:64], str(details)[:500], max(1, min(int(risk), 10)), int(time.time())))
        await self.conn.commit()

    async def suspicious_recent(self, limit: int = 30):
        async with self.conn.execute(
            "SELECT * FROM suspicious_activity WHERE reviewed=0 ORDER BY risk DESC,id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def chat_guard_get(self, chat_id: int):
        async with self.conn.execute("SELECT * FROM chat_guard_settings WHERE chat_id=?", (int(chat_id),)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else {
            "chat_id": int(chat_id), "links": 0, "flood_limit": 6,
            "flood_window": 10, "warn_limit": 3, "enabled": 0
        }

    async def chat_guard_set(self, chat_id: int, actor_id: int, **settings):
        allowed = {"links": (0, 1), "flood_limit": (2, 30), "flood_window": (3, 60),
                   "warn_limit": (2, 10), "enabled": (0, 1)}
        current = await self.chat_guard_get(chat_id)
        for key, value in settings.items():
            if key not in allowed:
                continue
            lo, hi = allowed[key]
            current[key] = max(lo, min(int(value), hi))
        await self.conn.execute(
            """INSERT INTO chat_guard_settings(chat_id,links,flood_limit,flood_window,warn_limit,enabled,updated_by,updated_at)
               VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET
               links=excluded.links,flood_limit=excluded.flood_limit,flood_window=excluded.flood_window,
               warn_limit=excluded.warn_limit,enabled=excluded.enabled,updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
            (int(chat_id), current["links"], current["flood_limit"], current["flood_window"],
             current["warn_limit"], current["enabled"], int(actor_id), int(time.time())))
        await self.conn.commit()
        return await self.chat_guard_get(chat_id)

    async def asset_trade_create(self, sender_id: int, target_id: int, asset_type: str, asset_key: str):
        sender_id, target_id = int(sender_id), int(target_id)
        asset_type, asset_key = str(asset_type), str(asset_key)
        if sender_id == target_id or target_id == 0 or asset_type not in {"house", "car"}:
            return False, "Некорректное предложение."
        table, keycol = ("owned_houses", "house_key") if asset_type == "house" else ("owned_cars", "car_key")
        async with self.conn.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND {keycol}=?", (sender_id, asset_key)) as cur:
            if not await cur.fetchone():
                return False, "У тебя нет такого актива."
        async with self.conn.execute(
            "SELECT 1 FROM asset_trade_offers WHERE sender_id=? AND asset_type=? AND asset_key=? AND status='pending'",
            (sender_id, asset_type, asset_key)) as cur:
            if await cur.fetchone():
                return False, "Для этого актива уже есть ожидающее предложение."
        try:
            cur = await self.conn.execute(
                "INSERT INTO asset_trade_offers(sender_id,target_id,asset_type,asset_key,created_at) VALUES(?,?,?,?,?)",
                (sender_id, target_id, asset_type, asset_key, int(time.time())))
            await self.conn.commit()
            return True, int(cur.lastrowid)
        except sqlite3.IntegrityError:
            await self.conn.rollback()
            return False, "Для этого актива уже есть ожидающее предложение."

    async def asset_trade_resolve(self, offer_id: int, target_id: int, accept: bool):
        now = int(time.time())
        try:
            await self.conn.execute("BEGIN IMMEDIATE")
            async with self.conn.execute("SELECT * FROM asset_trade_offers WHERE id=?", (int(offer_id),)) as cur:
                offer = await cur.fetchone()
            if not offer or offer["status"] != "pending" or int(offer["target_id"]) != int(target_id):
                await self.conn.rollback()
                return False, "Предложение не найдено или уже обработано."
            if now - int(offer["created_at"]) > 86400:
                await self.conn.execute("UPDATE asset_trade_offers SET status='expired',resolved_at=? WHERE id=?", (now, int(offer_id)))
                await self.conn.commit()
                return False, "Срок предложения истёк."
            if not accept:
                await self.conn.execute("UPDATE asset_trade_offers SET status='rejected',resolved_at=? WHERE id=?", (now, int(offer_id)))
                await self.conn.commit()
                return True, "Предложение отклонено."
            table, keycol = ("owned_houses", "house_key") if offer["asset_type"] == "house" else ("owned_cars", "car_key")
            async with self.conn.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND {keycol}=?",
                                         (int(offer["sender_id"]), offer["asset_key"])) as cur:
                if not await cur.fetchone():
                    await self.conn.execute("UPDATE asset_trade_offers SET status='cancelled',resolved_at=? WHERE id=?", (now, int(offer_id)))
                    await self.conn.commit()
                    return False, "Актив уже отсутствует у отправителя."
            if offer["asset_type"] == "house":
                async with self.conn.execute("SELECT 1 FROM owned_houses WHERE user_id=?", (int(target_id),)) as cur:
                    if await cur.fetchone():
                        await self.conn.rollback()
                        return False, "Получатель уже владеет домом. Сначала освободите слот."
                await self.conn.execute("UPDATE owned_houses SET user_id=? WHERE user_id=? AND house_key=?",
                                        (int(target_id), int(offer["sender_id"]), offer["asset_key"]))
                try:
                    await self.conn.execute("UPDATE property_units SET user_id=? WHERE user_id=? AND property_key=?",
                                            (int(target_id), int(offer["sender_id"]), offer["asset_key"]))
                except Exception:
                    pass
            else:
                await self.conn.execute("UPDATE owned_cars SET user_id=? WHERE user_id=? AND car_key=?",
                                        (int(target_id), int(offer["sender_id"]), offer["asset_key"]))
                try:
                    await self.conn.execute("UPDATE vehicle_stats SET user_id=? WHERE user_id=? AND car_key=?",
                                            (int(target_id), int(offer["sender_id"]), offer["asset_key"]))
                except Exception:
                    pass
            await self.conn.execute("UPDATE asset_trade_offers SET status='accepted',resolved_at=? WHERE id=?", (now, int(offer_id)))
            await self.conn.execute(
                "INSERT INTO logs(actor_id,action,details,ts) VALUES(?,?,?,?)",
                (int(target_id), "asset_trade", f"{offer['asset_type']}:{offer['asset_key']} #{offer_id}", now))
            await self.conn.commit()
            return True, "Обмен завершён. Актив передан."
        except Exception:
            await self.conn.rollback()
            raise

    async def asset_trade_cancel(self, offer_id: int, sender_id: int):
        cur = await self.conn.execute(
            "UPDATE asset_trade_offers SET status='cancelled',resolved_at=? "
            "WHERE id=? AND sender_id=? AND status='pending'",
            (int(time.time()), int(offer_id), int(sender_id)))
        await self.conn.commit()
        return cur.rowcount == 1

    async def asset_trade_get(self, offer_id: int):
        async with self.conn.execute("SELECT * FROM asset_trade_offers WHERE id=?", (int(offer_id),)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def event_create(self, title: str, description: str, reward: int, starts_at: int, ends_at: int, actor_id: int):
        title = str(title).strip()[:100]
        if not title or int(reward) < 0 or int(ends_at) <= int(starts_at):
            return 0
        cur = await self.conn.execute(
            "INSERT INTO live_events(title,description,reward,starts_at,ends_at,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
            (title, str(description)[:500], int(reward), int(starts_at), int(ends_at), int(actor_id), int(time.time())))
        await self.conn.commit()
        return int(cur.lastrowid)

    async def event_list(self, active_only: bool = True, limit: int = 20):
        now = int(time.time())
        where = "WHERE status IN ('scheduled','active') AND ends_at>?" if active_only else ""
        args = (now,) if active_only else ()
        async with self.conn.execute(f"SELECT * FROM live_events {where} ORDER BY starts_at LIMIT ?",
                                     (*args, max(1, min(int(limit), 50)))) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def event_join(self, event_id: int, user_id: int):
        now = int(time.time())
        async with self.conn.execute("SELECT 1 FROM live_events WHERE id=? AND starts_at<=? AND ends_at>? AND status IN ('scheduled','active')",
                                     (int(event_id), now, now)) as cur:
            if not await cur.fetchone():
                return False
        try:
            await self.conn.execute("INSERT INTO event_participants(event_id,user_id,joined_at) VALUES(?,?,?)",
                                    (int(event_id), int(user_id), now))
            await self.conn.commit()
            return True
        except Exception:
            await self.conn.rollback()
            return False

    async def event_participants_count(self, event_id: int):
        async with self.conn.execute("SELECT COUNT(*) FROM event_participants WHERE event_id=?", (int(event_id),)) as cur:
            return int((await cur.fetchone())[0])

    async def event_claim_reward(self, event_id: int, user_id: int):
        """Выдать награду участнику завершённого события ровно один раз."""
        now = int(time.time())
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            async with self.conn.execute(
                "SELECT e.reward,e.ends_at,p.claimed FROM live_events e "
                "JOIN event_participants p ON p.event_id=e.id WHERE e.id=? AND p.user_id=?",
                (int(event_id), int(user_id))) as cur:
                row = await cur.fetchone()
            if not row:
                await self.conn.rollback()
                return False, "Ты не зарегистрирован в этом событии."
            if now < int(row["ends_at"]):
                await self.conn.rollback()
                return False, "Событие ещё не завершилось."
            if int(row["claimed"]):
                await self.conn.rollback()
                return False, "Награда за это событие уже получена."
            reward = int(row["reward"])
            claim_key = f"event:{int(event_id)}:user:{int(user_id)}"
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO reward_claims(claim_key,user_id,amount,created_at) VALUES(?,?,?,?)",
                (claim_key, int(user_id), reward, now))
            if cur.rowcount != 1:
                await self.conn.rollback()
                return False, "Эта награда уже была обработана."
            await self.conn.execute("INSERT OR IGNORE INTO profiles(user_id,coins) VALUES(?,0)", (int(user_id),))
            if reward:
                await self.conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (reward, int(user_id)))
                await self.conn.execute(
                    "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,reason,reference,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (0, int(user_id), "event_reward", "coins", reward, f"Награда события #{event_id}", claim_key, now))
            await self.conn.execute("UPDATE event_participants SET claimed=1 WHERE event_id=? AND user_id=?",
                                    (int(event_id), int(user_id)))
            await self.conn.commit()
            return True, f"Получено: {reward:,} 🪙".replace(",", " ")
        except Exception:
            await self.conn.rollback()
            raise

    async def season_snapshot(self, season_key: str, limit: int = 100):
        now = int(time.time())
        async with self.conn.execute("SELECT user_id,points FROM season_points ORDER BY points DESC LIMIT ?",
                                     (max(1, min(int(limit), 500)),)) as cur:
            rows = await cur.fetchall()
        await self.conn.execute("BEGIN IMMEDIATE")
        for place, row in enumerate(rows, 1):
            await self.conn.execute(
                "INSERT OR IGNORE INTO season_archive(season_key,user_id,points,place,archived_at) VALUES(?,?,?,?,?)",
                (str(season_key)[:40], int(row["user_id"]), int(row["points"]), place, now))
        await self.conn.commit()
        return len(rows)

    async def reward_claim_once(self, claim_key: str, user_id: int, amount: int):
        """Идемпотентная выдача награды: повторный вызов не дублирует начисление."""
        if int(amount) <= 0 or not str(claim_key).strip():
            return False
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO reward_claims(claim_key,user_id,amount,created_at) VALUES(?,?,?,?)",
                (str(claim_key)[:128], int(user_id), int(amount), int(time.time())))
            if cur.rowcount != 1:
                await self.conn.rollback()
                return False
            await self.conn.execute("INSERT OR IGNORE INTO profiles(user_id,coins) VALUES(?,0)", (int(user_id),))
            await self.conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (int(amount), int(user_id)))
            await self.conn.execute(
                "INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,reason,reference,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (0, int(user_id), "reward_claim", "coins", int(amount), "Idempotent reward", str(claim_key)[:128], int(time.time())))
            await self.conn.commit()
            return True
        except Exception:
            await self.conn.rollback()
            raise


    # ═════════════ kv и бэкап ═════════════
    async def kv_get(self, k, default=""):
        async with self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else default

    async def kv_set(self, k, v):
        await self.conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?,?)", (k, str(v)))
        await self.conn.commit()

    async def backup_to(self, path):
        """Консистентная копия БД; SQLite использует VACUUM INTO, Turso — полный экспорт таблиц."""
        await self.conn.commit()
        if os.getenv("DATABASE_BACKEND", "sqlite").strip().lower() == "turso":
            await self.conn.backup_to(path)
            return
        if os.path.exists(path):
            os.remove(path)
        await self.conn.execute("VACUUM INTO ?", (path,))


# Единый экземпляр на весь проект (раньше в каждом модуле создавался свой DB() без подключения)
db = DB()
