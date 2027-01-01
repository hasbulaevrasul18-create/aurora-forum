"""Проверка подключения к MySQL без запуска бота:  python mysql_data/check_mysql.py
Читает mysql_data/settings.env, пробует подключиться и проверяет таблицы fake_promo, fake_promo_use, accounts.
Данные в таблицах НЕ меняет."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # папка бота — чтобы импортировать config и mysql_db

import config            # noqa: E402  (подхватывает mysql_data/settings.env)
from mysql_db import check_setup   # noqa: E402


async def main():
    rows = await check_setup()
    for ok, text in rows:
        print(("✅ " if ok else "❌ ") + text)
    sys.exit(0 if all(ok for ok, _ in rows) else 1)


asyncio.run(main())
