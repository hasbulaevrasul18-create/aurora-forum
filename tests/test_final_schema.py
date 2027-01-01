import sqlite3, unittest, time
from pathlib import Path

class FinalSchemaTests(unittest.TestCase):
    def test_schema_creates(self):
        src=Path(__file__).parents[1]/'final_systems.py'
        text=src.read_text(encoding='utf-8')
        schema=text.split('FINAL_SCHEMA = """',1)[1].split('"""',1)[0]
        conn=sqlite3.connect(':memory:')
        conn.executescript(schema)
        for name in ('economy_catalog','marketplace','secure_trades','secure_trade_items','secure_trade_history','clan_ranks','clan_salary_log','clan_upgrades','clan_wars','season_pass','season_rewards','season_claims','player_goals','notification_settings','moderation_words','moderation_events','chat_moderation','player_assets','player_stats_ext'):
            self.assertIsNotNone(conn.execute('SELECT 1 FROM sqlite_master WHERE type="table" AND name=?',(name,)).fetchone())

if __name__=='__main__': unittest.main()
