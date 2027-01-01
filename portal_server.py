"""Aurelian RP — автономный веб-сервер Портала + Launcher API.

Поднимает ТОЛЬКО HTTP-часть бота (без Telegram long polling), поэтому его можно
запускать как отдельный процесс/предпросмотр:

    python portal_server.py            # слушает 0.0.0.0:${PORT:-8080}

Маршруты (те же, что и во встроенном сервере `main.py`):
- GET /                          — официальный веб-портал Aurelian RP + превью лаунчера
- GET /api/launcher, /launcher.json — живой конфиг для Aurelian_Launcher.apk
- GET /api/server-status         — UDP-статус SAMP-сервера 188.127.241.8:7777
- GET /download/Aurelian_Launcher.apk — скачивание актуального APK
- GET /health, /healthz          —проверка живости живости

Если задан BOT_TOKEN и aiogram/Telegram доступны — сервер всё равно НЕ запускает
бота: это изолированный портал. Для полного бота используйте `python main.py`.
"""
from __future__ import annotations

import asyncio
import logging
import os

from aiohttp import web

log = logging.getLogger("aurelian.portal")


async def healthcheck(request: web.Request) -> web.Response:
    return web.Response(text="OK", status=200)


def _build_app() -> web.Application:
    # Импорт внутри функции: config.py при импорте читает .env и определяет пути,
    # а aurelian_launcher тянет db/config только для чтения настроек.
    from aurelian_launcher import register_http_routes

    app = web.Application()
    register_http_routes(app)
    app.router.add_get("/health", healthcheck)
    app.router.add_get("/healthz", healthcheck)
    return app


async def _prepare_db() -> None:
    """Готовим SQLite-базу (kv, launcher_news, ...), чтобы API отдавал живые настройки."""
    from db import db

    try:
        await db.init()
    except Exception as exc:  # noqa: BLE001 — портал должен подниматься даже без БД
        log.warning("DB init failed (%s); запускаю портал в режиме только-чтение настроек по умолчанию", exc)
        return
    try:
        from aurelian_core import init_all_aurelian_extensions

        await init_all_aurelian_extensions()
    except Exception as exc:  # noqa: BLE001
        log.warning("Extension init failed: %s", exc)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    await _prepare_db()
    app = _build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    log.info("Aurelian RP Portal + Launcher API слушает http://0.0.0.0:%s", port)
    try:
        await asyncio.Event().wait()  # работаем вечно
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
