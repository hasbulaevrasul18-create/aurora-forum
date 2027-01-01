"""Полный интеграционный и нагрузочный набор тестов всех 10 разделов ТЗ Aurelian RP Bot."""
from __future__ import annotations

import asyncio
import gzip
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import config
from db import db
from final_systems import init_final_systems
from complete_systems import init_complete
from clan_expansion import init_clan_expansion
from aurelian_core import add_gems, get_gems, init_all_aurelian_extensions, kv_get
from aurelian_launcher import (
    build_launcher_api_payload,
    save_launcher_settings,
    register_http_routes,
    sync_launcher_to_github_sync,
)
from aurelian_economy import (
    buy_market_listing,
    claim_empire_income,
    confirm_and_execute_p2p_deal,
    create_market_listing,
    create_p2p_deal,
    ensure_car_stats_row,
    ensure_house_upgrade_row,
    get_catalogs,
    set_p2p_deal_offer,
)
from aurelian_vip_donate import (
    apply_saved_case_overrides,
    buy_special_offer,
    credit_verified_payment,
    purchase_vip_with_balance_or_coins,
    redeem_promo_v2,
)
from aurelian_clans_wars import (
    FIVE_CLAN_RANKS,
    claim_daily_rank_salary,
    create_clan_inline,
    declare_territory_war,
    finalize_clan_war,
    resolve_due_clan_wars,
    strike_in_clan_war,
)
from aurelian_pass_tourney import (
    add_season_pass_xp,
    autorun_current_round,
    claim_all_available_pass_rewards,
    claim_quest_reward,
    claim_season_pass_level,
    create_bracket_tournament,
    get_pass_reward,
    join_bracket_tournament,
    start_bracket_tournament,
    sync_and_claim_achievements,
)
from turso_manager import (
    check_turso_connection,
    check_turso_sql_compatibility,
    check_turso_transactions,
    migrate_sqlite_to_turso,
    reconcile_balances_assets_vip_payments,
    restore_sqlite_from_backup,
    safe_switch_to_turso,
)
import cases
import cases_data


class AurelianComplete10SectionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "aurelian_test.db")
        self.prev_db_path = config.DB_PATH
        self.prev_backend = os.environ.get("DATABASE_BACKEND", "sqlite")
        config.DB_PATH = self.db_path
        os.environ["DATABASE_BACKEND"] = "sqlite"

        if getattr(db, "conn", None) is not None:
            try:
                await db.conn.close()
            except Exception:
                pass
            db.conn = None

        await db.init()
        await init_final_systems()
        await init_complete()
        await init_clan_expansion()
        await init_all_aurelian_extensions()
        await get_catalogs()

    async def asyncTearDown(self):
        if getattr(db, "conn", None) is not None:
            try:
                await db.conn.close()
            except Exception:
                pass
            db.conn = None
        config.DB_PATH = self.prev_db_path
        os.environ["DATABASE_BACKEND"] = self.prev_backend
        self.tmpdir.cleanup()

    async def _seed_player(self, uid: int, coins: int = 500_000, rub: int = 1000, gems: int = 100):
        await db.conn.execute(
            "INSERT OR IGNORE INTO users(user_id, username, full_name, balance, created_at) VALUES(?, ?, ?, 0, ?)",
            (uid, f"user_{uid}", f"Player {uid}", int(time.time())),
        )
        await db.conn.execute("INSERT OR IGNORE INTO profiles(user_id, coins) VALUES(?, 0)", (uid,))
        await db.conn.commit()
        if rub > 0:
            await db.add_balance(uid, rub)
        if coins > 0:
            await db.add_coins(uid, coins)
        if gems > 0:
            await add_gems(uid, gems)

    async def test_00_launcher_api_and_emergency_toggle(self):
        payload = await build_launcher_api_payload()
        self.assertEqual(payload["project"], "Aurelian RP")
        self.assertEqual(payload["links"]["telegram"], "https://t.me/AurelianRP")
        self.assertEqual(payload["links"]["vk"], "https://vk.com/AurelianRP")
        self.assertEqual(payload["links"]["site"], "https://aurelian.layero.app")
        self.assertFalse(payload["emergency_update"])
        self.assertGreaterEqual(len(payload["news"]), 1)

        await save_launcher_settings({"emergency_update": True})
        payload2 = await build_launcher_api_payload()
        self.assertTrue(payload2["emergency_update"])
        self.assertIn("@AurelianRP", payload2["emergency_message"])
        await save_launcher_settings({"emergency_update": False})

    async def test_00b_restored_original_launcher_routes(self):
        """Восстановленные из оригинального bot.py возможности: превью, ассеты,
        демо-ручки, плоские ключи JSON для старых сборок и GitHub-синк."""
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        app = web.Application()
        register_http_routes(app)
        os.environ["LAUNCHER_DEMO_API"] = "1"
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            r = await client.get("/preview")
            self.assertEqual(r.status, 200)
            self.assertIn("Aurora", await r.text())  # оригинальный preview.html восстановлен

            r = await client.get("/assets/bg.png")
            self.assertEqual(r.status, 200)
            self.assertGreater(len(await r.read()), 100_000)

            r = await client.get("/assets/logo.png")
            self.assertEqual(r.status, 200)

            r = await client.post("/api/demo/toggle-emergency", json={})
            body = await r.json()
            self.assertTrue(body["ok"])
            self.assertTrue(body["data"]["emergency_update"])
            await client.post("/api/demo/toggle-emergency", json={"state": False})

            r = await client.post("/api/demo/add-news", json={
                "title": "Проверка восстановления", "text": "Демо-ручка add-news работает", "tag": "НОВОСТЬ"})
            body = await r.json()
            self.assertTrue(body["ok"])
            new_id = next(n["id"] for n in body["data"]["news"] if n["title"] == "Проверка восстановления")

            r = await client.post("/api/demo/delete-news", json={"id": str(new_id)})
            body = await r.json()
            self.assertTrue(body["ok"])
            self.assertNotIn(new_id, [n["id"] for n in body["data"]["news"]])

            r = await client.get("/api/launcher")
            payload = await r.json()
            # совместимость со старым APK / preview.html
            for key in ("emergency_url", "promo_code", "promo_text", "promo_desc",
                        "server_host", "server_port", "telegram_url", "vk_url", "site_url",
                        "telegram_handle"):
                self.assertIn(key, payload)
            for n in payload["news"]:
                self.assertIn("text", n)
                self.assertIn("body", n)
                self.assertIn("date_label", n)
        finally:
            os.environ.pop("LAUNCHER_DEMO_API", None)
            await client.close()

        # GitHub-синк без настроек молча выключен (не падает)
        self.assertFalse(sync_launcher_to_github_sync({"project": "Aurelian RP"}))

    async def test_00c_group_profile_separates_currencies_and_hides_other_rub_balance(self):
        import handlers_fun

        sender = SimpleNamespace(id=900, full_name="Игрок", is_bot=False)
        other = SimpleNamespace(id=901, full_name="Другой игрок", is_bot=False)
        msg = SimpleNamespace(
            from_user=sender,
            reply_to_message=None,
            chat=SimpleNamespace(id=-100900),
            reply=AsyncMock(),
        )
        user = {"full_name": "Игрок", "balance": 9876, "game_nick": "<Nick>"}
        profile = {"coins": 12345, "rep": 2, "wins": 4, "losses": 1}
        chat_stat = {"msgs": 20, "day_msgs": 3, "day": "2000-01-01"}

        with (
            patch.object(handlers_fun, "ensure", new_callable=AsyncMock, return_value=user),
            patch.object(handlers_fun.db, "get_profile", new_callable=AsyncMock, return_value=profile),
            patch.object(handlers_fun.db, "get_chat_stat", new_callable=AsyncMock, return_value=chat_stat),
            patch.object(handlers_fun.db, "chat_rank", new_callable=AsyncMock, return_value=1),
            patch.object(handlers_fun.db, "get_role", new_callable=AsyncMock, return_value=None),
            patch.object(handlers_fun.db, "get_spouse", new_callable=AsyncMock, return_value=None),
            patch.object(handlers_fun, "is_vip", new_callable=AsyncMock, return_value=False),
            patch.object(handlers_fun.levels, "short_line", new_callable=AsyncMock, return_value="⭐ Уровень 1"),
        ):
            await handlers_fun.cmd_me(msg)
            own_text = msg.reply.await_args.args[0]
            self.assertIn("9 876 ₽", own_text)
            self.assertIn("Игровые монеты", own_text)
            self.assertIn("12 345", own_text)
            self.assertIn("&lt;Nick&gt;", own_text)

            msg.reply.reset_mock()
            msg.reply_to_message = SimpleNamespace(from_user=other)
            await handlers_fun.cmd_me(msg)
            other_text = msg.reply.await_args.args[0]
            self.assertNotIn("Баланс:", other_text)
            self.assertNotIn("₽", other_text)
            self.assertIn("Игровые монеты", other_text)

    async def test_01_economy_expenses_house_car_collections_and_concurrency(self):
        uid = 1001
        await self._seed_player(uid, coins=1_000_000)
        biz_cat, house_cat, car_cat = await get_catalogs()

        # Покупка бизнеса и дома
        ok_b, _, _ = await db.purchase_economy_asset(uid, "business", "coffee", biz_cat["coffee"]["price"], 5)
        self.assertTrue(ok_b)
        ok_h, _, _ = await db.purchase_economy_asset(uid, "house", "villa", house_cat["villa"]["price"])
        self.assertTrue(ok_h)
        await ensure_house_upgrade_row(uid, "villa")
        await db.conn.execute("UPDATE house_upgrades_v2 SET solar_lvl=3, guest_lvl=2 WHERE user_id=? AND house_key='villa'", (uid,))

        # Сдвигаем last_claim на 3 часа назад
        past = int(time.time()) - 3 * 3600 - 30
        await db.conn.execute("UPDATE businesses SET last_claim=? WHERE user_id=?", (past, uid))
        await db.conn.execute("UPDATE house_upgrades_v2 SET last_rent_claim=? WHERE user_id=?", (past, uid))
        await db.conn.commit()

        # 15 параллельных нажатий «Собрать чистый доход» — строго 1 сбор!
        results = await asyncio.gather(*(claim_empire_income(uid) for _ in range(15)))
        positive = [r for r in results if r["claimed"] > 0]
        zeros = [r for r in results if r["claimed"] == 0]
        self.assertEqual(len(positive), 1)
        self.assertEqual(len(zeros), 14)
        self.assertGreater(positive[0]["expenses"], 0)
        self.assertGreater(positive[0]["house_bonus"], 0)

        # Проверяем запись в истории доходов
        async with db.conn.execute("SELECT COUNT(*) FROM business_income_history WHERE user_id=?", (uid,)) as cur:
            self.assertEqual(int((await cur.fetchone())[0]), 1)

    async def test_01b_catalog_businesses_are_visible_and_zero_last_claim_is_repaired(self):
        uid = 1002
        await self._seed_player(uid, coins=1_000_000)
        biz_cat, _, _ = await get_catalogs()

        # Дополнительные позиции из economy_catalog должны попасть в /empire.
        self.assertIn("foodtruck", biz_cat)
        self.assertIn("airline", biz_cat)
        self.assertEqual(biz_cat["foodtruck"]["income"], 9000)

        # Переключатель каталога скрывает новые неактивные позиции.
        await db.conn.execute(
            "UPDATE economy_catalog SET active=0 WHERE kind='business' AND key='airline'"
        )
        await db.conn.commit()
        biz_cat, _, _ = await get_catalogs()
        self.assertNotIn("airline", biz_cat)

        # Покупка нового бизнеса, у которого last_claim был сброшен/не заполнен.
        ok, _, price = await db.purchase_economy_asset(
            uid, "business", "foodtruck", biz_cat["foodtruck"]["price"], biz_cat["foodtruck"]["max"]
        )
        self.assertTrue(ok)
        past = int(time.time()) - 2 * 3600 - 30
        await db.conn.execute(
            "UPDATE businesses SET bought_at=?, last_claim=0 WHERE user_id=? AND business_key='foodtruck'",
            (past, uid),
        )
        await db.conn.commit()

        income = await claim_empire_income(uid)
        self.assertEqual(income["claimed"], 18_000)
        profile = await db.get_profile(uid)
        self.assertEqual(profile["coins"], 1_000_000 - price + 18_000)
        self.assertEqual((await claim_empire_income(uid))["claimed"], 0)

        # Старый /business-путь тоже должен восстановить нулевой last_claim.
        legacy_uid = 1003
        await self._seed_player(legacy_uid, coins=25_000)
        await db.conn.execute(
            "INSERT INTO businesses(user_id,business_key,level,bought_at,last_claim) VALUES(?,?,1,?,0)",
            (legacy_uid, "foodtruck", past),
        )
        await db.conn.commit()
        legacy_income = await db.claim_business_income(legacy_uid, {"foodtruck": 9000})
        self.assertEqual(legacy_income, 18_000)
        legacy_profile = await db.get_profile(legacy_uid)
        self.assertEqual(legacy_profile["coins"], 43_000)

    async def test_02_marketplace_parameter_preservation_and_p2p_deals(self):
        seller, buyer1, buyer2 = 2001, 2002, 2003
        await self._seed_player(seller, coins=500_000)
        await self._seed_player(buyer1, coins=500_000)
        await self._seed_player(buyer2, coins=500_000)

        # Продавец покупает спорткар и прокачивает двигатель=4, турбо=5
        await db.conn.execute("INSERT INTO owned_cars(user_id, car_key, bought_at) VALUES(?, 'sport', ?)", (seller, int(time.time())))
        await ensure_car_stats_row(seller, "sport")
        await db.conn.execute("UPDATE vehicle_stats SET engine_lvl=4, turbo_lvl=5 WHERE user_id=? AND car_key='sport'", (seller,))
        await db.conn.commit()

        ok, _, lid = await create_market_listing(seller, "car", "sport", price=100_000)
        self.assertTrue(ok)

        # Двойная одновременная покупка двумя покупателями — строго 1 успешна!
        res_pair = await asyncio.gather(buy_market_listing(buyer1, lid), buy_market_listing(buyer2, lid))
        successes = [r for r in res_pair if r[0]]
        self.assertEqual(len(successes), 1)
        winner_uid = successes[0][2]["buyer_id"]
        self.assertEqual(successes[0][2]["fee_coins"], 5000)
        self.assertEqual(successes[0][2]["net_seller"], 95000)

        # Проверяем 100% сохранение тюнинга у покупателя!
        st = await ensure_car_stats_row(winner_uid, "sport")
        self.assertEqual(int(st["engine_lvl"]), 4)
        self.assertEqual(int(st["turbo_lvl"]), 5)

        # P2P-сделка: обмен прокачанного автомобиля обратно на улучшенный дом + 20 кристаллов
        other_uid = seller
        await db.conn.execute("INSERT INTO owned_houses(user_id, house_key, bought_at) VALUES(?, 'mansion', ?)", (other_uid, int(time.time())))
        await ensure_house_upgrade_row(other_uid, "mansion")
        await db.conn.execute("UPDATE house_upgrades_v2 SET vault_lvl=5, prestige_points=2500 WHERE user_id=? AND house_key='mansion'", (other_uid,))
        await db.conn.commit()

        ok_d, _, did = await create_p2p_deal(winner_uid, other_uid)
        self.assertTrue(ok_d)
        await set_p2p_deal_offer(did, winner_uid, coins=10_000, asset_type="car", asset_key="sport")
        await set_p2p_deal_offer(did, other_uid, gems=20, asset_type="house", asset_key="mansion")

        c1_ok, _, done1 = await confirm_and_execute_p2p_deal(did, winner_uid)
        self.assertTrue(c1_ok)
        self.assertFalse(done1)
        c2_ok, _, done2 = await confirm_and_execute_p2p_deal(did, other_uid)
        self.assertTrue(c2_ok)
        self.assertTrue(done2)

        # Проверяем, что продавец получил обратно авто с тюнингом 4/5, а покупатель — особняк с сейфом 5!
        st_back = await ensure_car_stats_row(other_uid, "sport")
        self.assertEqual(int(st_back["engine_lvl"]), 4)
        self.assertEqual(int(st_back["turbo_lvl"]), 5)
        h_got = await ensure_house_upgrade_row(winner_uid, "mansion")
        self.assertEqual(int(h_got["vault_lvl"]), 5)

    async def test_03_vip_7_30_90_special_offers_promos_and_payment_idempotency(self):
        uid = 3001
        await self._seed_player(uid, coins=300_000, rub=500, gems=0)

        t0 = int(time.time())
        for d in (7, 30, 90):
            ok, _, until = await purchase_vip_with_balance_or_coins(uid, d, "coins")
            self.assertTrue(ok)
        # Суммарно 127 дней VIP
        async with db.conn.execute("SELECT vip_until FROM profiles WHERE user_id=?", (uid,)) as cur:
            vip_u = int((await cur.fetchone())[0])
        self.assertGreaterEqual(vip_u, t0 + 127 * 86400 - 5)

        # Одноразовый стартовый набор — 10 параллельных кликов -> строго 1 покупка!
        off_res = await asyncio.gather(*(buy_special_offer(uid, "starter_pack") for _ in range(10)))
        self.assertEqual(sum(1 for ok, _ in off_res if ok), 1)

        # Промокод #AURELIAN — 10 параллельных кликов -> строго 1 активация!
        pr_res = await asyncio.gather(*(redeem_promo_v2(uid, "#AURELIAN") for _ in range(10)))
        self.assertEqual(sum(1 for ok, _ in pr_res if ok), 1)

        # Авто-зачисление платежа — 20 параллельных вызовов с одним invoice_id -> строго 1 зачисление!
        rub_before = (await db.get_user(uid))["balance"]
        pay_res = await asyncio.gather(*(credit_verified_payment("crypto_inv_777", uid, rub_amount=250) for _ in range(20)))
        self.assertEqual(sum(1 for ok, _ in pay_res if ok), 1)
        rub_after = (await db.get_user(uid))["balance"]
        self.assertEqual(rub_after - rub_before, 250)

    async def test_04_cases_overrides_drop_history_and_anti_double_spend(self):
        uid = 4001
        await self._seed_player(uid, coins=10_000)
        ckey = cases_data.CASES[1]["key"]  # платный кейс
        await db.conn.execute(
            "INSERT OR REPLACE INTO case_admin_overrides(case_key, price_override, enabled, loot_weights_json) "
            "VALUES(?, 6000, 1, '{\"0\": 900}')",
            (ckey,),
        )
        await db.conn.commit()
        await apply_saved_case_overrides()
        self.assertEqual(cases_data.CASE_BY_KEY[ckey]["price"], 6000)

        # У игрока 10 000 монет, кейс стоит 6 000 — из 8 параллельных открытий пройти может максимум 1!
        opens = await asyncio.gather(*(cases.open_cases(uid, ckey, qty=1) for _ in range(8)))
        ok_opens = [r for r in opens if r.get("ok")]
        self.assertEqual(len(ok_opens), 1)
        prof = await db.get_profile(uid)
        self.assertGreaterEqual(prof["coins"], 0)

        async with db.conn.execute("SELECT COUNT(*) FROM case_drop_history WHERE user_id=?", (uid,)) as cur:
            self.assertGreaterEqual(int((await cur.fetchone())[0]), 1)

    async def test_05_clans_strictly_5_ranks_salaries_and_auto_wars(self):
        u1, u2 = 5001, 5002
        await self._seed_player(u1, coins=200_000)
        await self._seed_player(u2, coins=200_000)

        ok1, _, cid1 = await create_clan_inline(u1, -100501, "Aurelian Legion")
        ok2, _, cid2 = await create_clan_inline(u2, -100502, "Crimson Syndicate")
        self.assertTrue(ok1 and ok2)

        # Проверка СТРОГО 5 рангов
        self.assertEqual(len(FIVE_CLAN_RANKS), 5)
        async with db.conn.execute("SELECT COUNT(*) FROM clan_rank_permissions WHERE clan_id=?", (cid1,)) as cur:
            self.assertEqual(int((await cur.fetchone())[0]), 5)
        with self.assertRaises(Exception):
            await db.conn.execute(
                "INSERT INTO clan_rank_permissions(clan_id, rank_key) VALUES(?, 'sixth_illegal_rank')",
                (cid1,),
            )

        # Пополняем казну обоих кланов
        await db.conn.execute("UPDATE clans SET treasury=100000 WHERE id IN (?, ?)", (cid1, cid2))
        await db.conn.commit()

        # Ежедневная зарплата ранга — 10 параллельных кликов -> ровно 1 выплата!
        sal_res = await asyncio.gather(*(claim_daily_rank_salary(u1) for _ in range(10)))
        self.assertEqual(sum(1 for ok, _, _ in sal_res if ok), 1)

        # Клан 2 занимает район downtown, Клан 1 объявляет войну и побеждает!
        ok_cap, _, _ = await declare_territory_war(u2, "downtown")
        self.assertTrue(ok_cap)
        ok_war, _, wid = await declare_territory_war(u1, "downtown")
        self.assertTrue(ok_war)
        self.assertGreater(wid, 0)

        ok_hit, _ = await strike_in_clan_war(u1, wid)
        self.assertTrue(ok_hit)

        # Имитируем истечение таймера войны -> автоматический расчёт и выдача наград!
        await db.conn.execute("UPDATE clan_wars SET ends_at=? WHERE id=?", (int(time.time()) - 5, wid))
        await db.conn.commit()
        resolved = await resolve_due_clan_wars()
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["winner_id"], cid1)

        # Проверяем переход территории клану-победителю
        async with db.conn.execute("SELECT clan_id FROM clan_territories WHERE territory_key='downtown'") as tcur:
            self.assertEqual(int((await tcur.fetchone())[0]), cid1)

    async def test_06_season_pass_100_levels_quests_and_achievements(self):
        uid = 6001
        await self._seed_player(uid, coins=100_000)
        # Активируем VIP для теста обеих веток
        await purchase_vip_with_balance_or_coins(uid, 7, "coins")

        # Проверяем все 100 уровней
        for lv in range(1, 101):
            fr = await get_pass_reward(lv, "free")
            vr = await get_pass_reward(lv, "vip")
            self.assertGreater(fr["coins"], 0)
            self.assertGreater(vr["coins"], fr["coins"])

        # Поднимаем XP пропуска до 100 уровня
        _, new_lvl = await add_season_pass_xp(uid, 30_000)
        self.assertEqual(new_lvl, 100)

        # 15 параллельных попыток забрать 100-й VIP-уровень -> строго 1 выдача!
        cl_res = await asyncio.gather(*(claim_season_pass_level(uid, 100, "vip") for _ in range(15)))
        self.assertEqual(sum(1 for ok, _ in cl_res if ok), 1)

        # Собираем остальные 199 наград (100 Free + 99 оставшихся VIP)
        cnt, _ = await claim_all_available_pass_rewards(uid)
        self.assertEqual(cnt, 199)

        # Квест и достижения
        q_ok, _ = await claim_quest_reward(uid, "daily", "d_coins_5k")
        self.assertTrue(q_ok)
        unlocked = await sync_and_claim_achievements(uid)
        self.assertGreaterEqual(len(unlocked), 1)

    async def test_07_bracket_tournament_rounds_and_auto_prizes(self):
        players = [7001, 7002, 7003, 7004, 7005]
        for p in players:
            await self._seed_player(p, coins=50_000)

        tid = await create_bracket_tournament(players[0], "Aurelian Grand Prix", max_players=8, entry_fee=1000, sponsor_bonus=10000)
        for p in players:
            ok, _ = await join_bracket_tournament(p, tid)
            self.assertTrue(ok)

        ok_st, _ = await start_bracket_tournament(tid)
        self.assertTrue(ok_st)

        # Прогоняем все раунды сетки до финала включительно
        for _ in range(4):
            await autorun_current_round(tid)

        async with db.conn.execute("SELECT status, winner_id, runner_up_id, prize_pool FROM bracket_tournaments WHERE id=?", (tid,)) as cur:
            t = await cur.fetchone()
        self.assertEqual(t["status"], "finished")
        self.assertIn(int(t["winner_id"]), players)
        self.assertIn(int(t["runner_up_id"]), players)
        self.assertNotEqual(int(t["winner_id"]), int(t["runner_up_id"]))

    async def test_08_restart_persistence_and_live_backup_restore(self):
        uid = 8001
        await self._seed_player(uid, coins=77_777, rub=333, gems=88)

        # Создаём .db.gz резервную копию
        snap_raw = os.path.join(self.tmpdir.name, "snap.db")
        snap_gz = os.path.join(self.tmpdir.name, "snap.db.gz")
        await db.backup_to(snap_raw)
        with open(snap_raw, "rb") as f_in, gzip.open(snap_gz, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)

        # Меняем данные после бэкапа и проверяем переживание перезапуска
        await db.add_coins(uid, 22_223)  # теперь 100 000
        await db.conn.close()
        db.conn = None
        await db.init()
        await init_all_aurelian_extensions()
        self.assertEqual((await db.get_profile(uid))["coins"], 100_000)
        self.assertEqual(await get_gems(uid), 88)

        # Восстанавливаем базу из .db.gz бэкапа!
        res = await restore_sqlite_from_backup(db, snap_gz, target_db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertTrue(os.path.isfile(res["preserved_previous"]))
        # Данные обязаны вернуться к точному состоянию момента бэкапа (77 777 монет)!
        self.assertEqual((await db.get_profile(uid))["coins"], 77_777)
        self.assertEqual((await db.get_user(uid))["balance"], 333)
        self.assertEqual(await get_gems(uid), 88)

    async def test_09_turso_libsql_migration_reconciliation_transactions_switch_and_rollback(self):
        uid = 9001
        await self._seed_player(uid, coins=123_456, rub=750, gems=45)
        await purchase_vip_with_balance_or_coins(uid, 30, "coins")
        await db.purchase_economy_asset(uid, "business", "coffee", 15000, 5)

        turso_file_path = os.path.join(self.tmpdir.name, "turso_cloud_sim.db")
        turso_url = f"file://{turso_file_path}"
        env_file = os.path.join(self.tmpdir.name, ".env")

        # 1. Проверка подключения, SQL-диалекта и интерактивных транзакций (COMMIT + ROLLBACK)
        c1 = await check_turso_connection(turso_url, "")
        self.assertTrue(c1["ok"])
        c2 = await check_turso_sql_compatibility(turso_url, "")
        self.assertTrue(c2["ok"], f"SQL compat failed: {c2}")
        c3 = await check_turso_transactions(turso_url, "")
        self.assertTrue(c3["ok"], f"Tx check failed: {c3}")

        # 2. Реальная миграция схемы и всех строк из SQLite в libSQL/Turso с SHA-256 проверкой
        mig = await migrate_sqlite_to_turso(self.db_path, turso_url, "", allow_overwrite=True)
        self.assertTrue(mig["ok"])
        self.assertGreater(mig["tables_migrated"], 25)

        # 3. Полная сверка балансов, имущества, VIP и платежей
        rec = await reconcile_balances_assets_vip_payments(self.db_path, turso_url, "")
        self.assertTrue(rec["ok"], f"Reconcile diffs: {rec['differences']}")

        # 4. Безопасное горячее переключение работающего бота на Turso!
        sw = await safe_switch_to_turso(db, turso_url, "", env_path=env_file, auto_migrate_if_empty=False)
        self.assertTrue(sw["ok"])
        self.assertEqual(db.backend, "turso")

        # Проводим транзакционную операцию прямо на активном бэкенде Turso!
        ok_vip_turso, _, _ = await purchase_vip_with_balance_or_coins(uid, 7, "coins")
        self.assertTrue(ok_vip_turso)
        self.assertEqual(await get_gems(uid), 45)

        # 5. Экспорт снимка из Turso и проверенный откат обратно на SQLite без потери новых покупок!
        export_snap = os.path.join(self.tmpdir.name, "turso_export.db")
        await db.backup_to(export_snap)
        rb = await restore_sqlite_from_backup(db, export_snap, target_db_path=self.db_path, env_path=env_file)
        self.assertTrue(rb["ok"])
        self.assertEqual(db.backend, "sqlite")
        # Новые 7 дней VIP, купленные в Turso, сохранились и после отката на SQLite!
        prof_after = await db.get_profile(uid)
        self.assertGreater(prof_after["vip_until"], int(time.time()) + 35 * 86400)


if __name__ == "__main__":
    unittest.main()
