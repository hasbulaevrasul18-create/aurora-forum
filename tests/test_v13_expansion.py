import os
import tempfile
import time
import unittest

import config
from db import DB


class AuroraExpansionDBTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".sqlite")
        os.close(fd)
        config.DB_PATH = self.path
        self.db = DB()
        await self.db.init()

    async def asyncTearDown(self):
        await self.db.conn.close()
        if os.path.exists(self.path):
            os.remove(self.path)

    async def test_chat_guard_settings_persist(self):
        saved = await self.db.chat_guard_set(-100123, 42, links=1, flood_limit=8)
        self.assertEqual(saved["links"], 1)
        self.assertEqual(saved["flood_limit"], 8)
        loaded = await self.db.chat_guard_get(-100123)
        self.assertEqual(loaded["flood_limit"], 8)

    async def test_asset_trade_requires_recipient_and_transfers(self):
        await self.db.conn.execute(
            "INSERT INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)",
            (101, "sport", int(time.time())))
        await self.db.conn.commit()
        ok, offer_id = await self.db.asset_trade_create(101, 202, "car", "sport")
        self.assertTrue(ok)
        wrong, _ = await self.db.asset_trade_resolve(offer_id, 303, True)
        self.assertFalse(wrong)
        accepted, _ = await self.db.asset_trade_resolve(offer_id, 202, True)
        self.assertTrue(accepted)
        async with self.db.conn.execute(
            "SELECT user_id FROM owned_cars WHERE car_key='sport'") as cur:
            self.assertEqual((await cur.fetchone())[0], 202)

    async def test_event_reward_is_one_time(self):
        now = int(time.time())
        event_id = await self.db.event_create("Test", "Test event", 75, now - 1, now + 3600, 1)
        self.assertTrue(await self.db.event_join(event_id, 555))
        await self.db.conn.execute("UPDATE live_events SET ends_at=? WHERE id=?", (now - 1, event_id))
        await self.db.conn.commit()
        ok, _ = await self.db.event_claim_reward(event_id, 555)
        self.assertTrue(ok)
        duplicate, _ = await self.db.event_claim_reward(event_id, 555)
        self.assertFalse(duplicate)
        async with self.db.conn.execute("SELECT coins FROM profiles WHERE user_id=555") as cur:
            self.assertEqual((await cur.fetchone())[0], 75)


if __name__ == "__main__":
    unittest.main()
