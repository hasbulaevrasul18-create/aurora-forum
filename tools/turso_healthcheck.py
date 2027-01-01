"""Check Turso connectivity and minimal SQL compatibility without changing data."""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config  # noqa: F401 - loads .env
from turso_backend import connect


async def main():
    client = await connect()
    try:
        version = await client.execute("SELECT sqlite_version() AS version")
        version_row = await version.fetchone()
        integrity = await client.execute("PRAGMA integrity_check")
        integrity_row = await integrity.fetchone()
        result = {
            "connected": True,
            "sqlite_compat_version": version_row["version"] if version_row else None,
            "integrity_check": integrity_row[0] if integrity_row else None,
            "backend_switch_performed": False,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["integrity_check"] != "ok":
            raise SystemExit("Turso integrity_check did not return 'ok'")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
