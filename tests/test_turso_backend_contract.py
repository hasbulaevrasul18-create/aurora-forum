"""Offline contract tests for the Aurora Turso adapter (no credentials required)."""
import asyncio
import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("aurora_turso_backend_test", ROOT / "turso_backend.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FakeResult:
    def __init__(self, rows=None, columns=None, rows_affected=0, last_insert_rowid=None):
        self.rows = rows or []
        self.columns = columns or []
        self.rows_affected = rows_affected
        self.last_insert_rowid = last_insert_rowid


class FakeTransaction:
    def __init__(self, client):
        self.client = client
        self.pending = []

    async def execute(self, sql, params=()):
        await asyncio.sleep(0)
        self.pending.append((sql, params))
        return FakeResult(rows_affected=1)

    async def commit(self):
        self.client.committed.extend(self.pending)

    async def rollback(self):
        self.pending.clear()


class FakeClient:
    def __init__(self):
        self.direct = []
        self.committed = []

    def transaction(self):
        return FakeTransaction(self)

    async def execute(self, sql, params=()):
        await asyncio.sleep(0)
        self.direct.append((sql, params))
        if sql.startswith("SELECT"):
            return FakeResult(rows=[(1,)], columns=["ok"])
        return FakeResult(rows_affected=1)

    async def close(self):
        return None


class TursoAdapterContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_other_task_cannot_enter_open_transaction(self):
        raw = FakeClient()
        conn = MODULE.TursoCompatConnection(raw)
        await conn.execute("BEGIN IMMEDIATE")
        await conn.execute("INSERT INTO sample(value) VALUES(?)", (10,))

        async def outside_query():
            await conn.execute("SELECT 1")

        task = asyncio.create_task(outside_query())
        await asyncio.sleep(0.02)
        self.assertEqual(raw.direct, [])
        await conn.commit()
        await task
        self.assertEqual(len(raw.committed), 1)
        self.assertEqual(len(raw.direct), 1)
        await conn.close()

    async def test_rollback_discards_transaction_changes(self):
        raw = FakeClient()
        conn = MODULE.TursoCompatConnection(raw)
        await conn.execute("BEGIN")
        await conn.execute("INSERT INTO sample(value) VALUES(?)", (20,))
        await conn.rollback()
        self.assertEqual(raw.committed, [])
        await conn.close()

    async def test_row_supports_mapping_and_numeric_access(self):
        row = MODULE.CompatRow(["id", "name"], [7, "Aurora"])
        self.assertEqual(row["id"], 7)
        self.assertEqual(row[0], 7)
        self.assertEqual(row["name"], "Aurora")
        self.assertEqual(row[1], "Aurora")

    async def test_remote_pragma_table_info_is_rewritten(self):
        raw = FakeClient()
        conn = MODULE.TursoCompatConnection(raw)
        await conn.execute("PRAGMA table_info(users)")
        self.assertIn("pragma_table_info('users')", raw.direct[0][0])
        await conn.close()

    async def test_http_transport_is_rejected_for_transactional_adapter(self):
        import os
        old_url = os.environ.get("TURSO_DATABASE_URL")
        old_token = os.environ.get("TURSO_AUTH_TOKEN")
        os.environ["TURSO_DATABASE_URL"] = "https://example.turso.io"
        os.environ["TURSO_AUTH_TOKEN"] = "test-token"
        try:
            with self.assertRaises(MODULE.TursoUnavailable):
                await MODULE.TursoCompatConnection.connect()
        finally:
            if old_url is None:
                os.environ.pop("TURSO_DATABASE_URL", None)
            else:
                os.environ["TURSO_DATABASE_URL"] = old_url
            if old_token is None:
                os.environ.pop("TURSO_AUTH_TOKEN", None)
            else:
                os.environ["TURSO_AUTH_TOKEN"] = old_token


if __name__ == "__main__":
    unittest.main()
