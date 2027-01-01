#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aurelian RP — валидатор конфигурации и базы для хостинга.

Запуск ДО деплоя и при старте:

    python setup_check.py

Проверяет:
- обязательные переменные окружения (BOT_TOKEN, OWNER_ID),
- выбранный бэкенд базы и доступность записи,
- источник Secret-URL (WEBHOOK_URL) и его формат,
- режим работы (webhook/polling),
- предупреждения по Layero (эфемерный диск → SQLite).

Возвращает код 0, если всё хорошо, и 1, если есть блокирующие ошибки.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

OK, WARN, ERR = "✅", "⚠️ ", "❌"


def line(icon: str, text: str) -> None:
    print(f"{icon} {text}")


def mask(value: str) -> str:
    if not value:
        return "(пусто)"
    if len(value) <= 10:
        return value[0] + "***"
    return value[:6] + "…" + value[-4:]


def main() -> int:
    errors = 0
    here = Path(__file__).resolve().parent

    print("═" * 62)
    print("  AURELIAN RP — проверка конфигурации")
    print("═" * 62)

    # ── .env читаем так же, как config.py ──
    try:
        import config  # noqa: F401  (побочный эффект: читает .env)
        bot_token = config.BOT_TOKEN
        owner_id = config.OWNER_ID
        db_backend = getattr(config, "DATABASE_BACKEND", os.getenv("DATABASE_BACKEND", "sqlite"))
    except SystemExit:
        line(ERR, "config.py не смог загрузиться")
        return 1
    except Exception as exc:  # noqa: BLE001
        line(ERR, f"ошибка загрузки config.py: {exc}")
        return 1

    print(f"\n── Файл .env ──")
    env_path = here / ".env"
    if env_path.is_file():
        line(OK, f".env найден: {env_path} ({env_path.stat().st_size} байт)")
        line(OK, f"BOT_TOKEN: {mask(bot_token)}")
        line(OK, f"OWNER_ID: {owner_id or '(пусто)'}")
    else:
        line(WARN, f".env не найден ({env_path}) — беру только переменные хостинга")

    # ── Обязательные ──
    print("\n── Обязательные переменные ──")
    if not bot_token:
        line(ERR, "BOT_TOKEN не задан — бот не запустится")
        errors += 1
    elif ":" not in bot_token:
        line(WARN, "BOT_TOKEN странного формата (ожидается 123456789:AAH...)")
    else:
        line(OK, "BOT_TOKEN задан")

    if not owner_id:
        line(ERR, "OWNER_ID не задан — бот не запустится (нужно ваше числовое ID)")
        errors += 1
    elif not str(owner_id).isdigit():
        line(ERR, f"OWNER_ID должен быть числом, а не {owner_id!r}")
        errors += 1
    else:
        line(OK, f"OWNER_ID задан: {owner_id}")

    # ── База ──
    print("\n── База данных ──")
    line(OK, f"DATABASE_BACKEND = {db_backend}")
    if db_backend == "turso":
        url = os.getenv("TURSO_DATABASE_URL", "")
        token = os.getenv("TURSO_AUTH_TOKEN", "")
        if not url:
            line(ERR, "TURSO_DATABASE_URL пуст при DATABASE_BACKEND=turso")
            errors += 1
        elif url.startswith(("https://", "http://")):
            line(ERR, "TURSO_DATABASE_URL должен быть libsql:// (https:// не поддерживается)")
            errors += 1
        else:
            line(OK, f"TURSO_DATABASE_URL: {mask(url)}")
        if not token:
            line(ERR, "TURSO_AUTH_TOKEN пуст — удалённая база не пустит")
            errors += 1
        else:
            line(OK, f"TURSO_AUTH_TOKEN: {mask(token)}")
    else:
        db_path = Path(getattr(config, "DB_PATH", "aurora.db"))
        if not db_path.is_absolute():
            db_path = here / db_path
        line(OK, f"SQLite: {db_path}")
        if db_path.exists():
            size = db_path.stat().st_size
            line(OK, f"файл существует: {size:,} байт".replace(",", " "))
            try:
                con = sqlite3.connect(db_path)
                integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
                tables = con.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
                con.close()
                if integrity == "ok":
                    line(OK, f"integrity_check: ok, таблиц: {tables}")
                else:
                    line(ERR, f"integrity_check: {integrity}")
                    errors += 1
            except Exception as exc:  # noqa: BLE001
                line(ERR, f"не читается как SQLite: {exc}")
                errors += 1
        else:
            line(OK, "файла нет — создастся при первом запуске")
            # проверяем, можно ли писать в каталог
        try:
            probe = db_path.parent / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            line(OK, f"каталог доступен для записи: {db_path.parent}")
        except Exception as exc:  # noqa: BLE001
            line(ERR, f"нет прав на запись в {db_path.parent}: {exc}")
            errors += 1

        # ── предупреждение про Layero ──
        on_layero = (os.getenv("LAYERO") or os.getenv("LAYERO_PROJECT")
                     or os.getenv("LAYERO_DATABASE_URL")
                     or "layero" in os.getenv("HOSTNAME", "").lower())
        # эвристика: WEBHOOK_URL на .layero.app
        if "layero.app" in os.getenv("WEBHOOK_URL", ""):
            on_layero = True
        if on_layero or os.getenv("WEBHOOK_URL"):
            line(WARN, "Диск Layero ЭФЕМЕРНЫЙ: SQLite обнулится при рестарте/сборке!")
            line(WARN, "  → DATABASE_BACKEND=turso + TURSO_DATABASE_URL + TURSO_AUTH_TOKEN")
            line(WARN, "  → Turso бесплатен: https://turso.tech (см. .env, раздел 3)")
            line(WARN, "  → PostgreSQL от Layero НЕ подходит: бот работает на SQLite/libSQL")

    # ── Режим работы ──
    print("\n── Режим Telegram ──")
    webhook_url = os.getenv("WEBHOOK_URL", "").strip()
    use_polling = os.getenv("USE_POLLING", "0").strip().lower() in ("1", "true", "yes")
    if use_polling:
        line(OK, "USE_POLLING=1 → long polling (нужен VPS/постоянный процесс)")
    elif webhook_url:
        if not webhook_url.startswith("https://"):
            line(ERR, "WEBHOOK_URL должен начинаться с https:// — Telegram не примет http")
            errors += 1
        else:
            line(OK, f"WEBHOOK_URL: {webhook_url}")
        secret = os.getenv("WEBHOOK_SECRET", "")
        line(OK if secret else WARN, f"WEBHOOK_SECRET: {mask(secret) if secret else 'не задан (не критично)'}")
    else:
        line(WARN, "WEBHOOK_URL пуст → будет long polling")
        line(WARN, "  на Layero polling засыпает; укажите WEBHOOK_URL=https://<проект>.layero.app")

    # ── Прочее ──
    print("\n── Прочее ──")
    port = os.getenv("PORT", "")
    line(OK, f"PORT = {port or '8080 (по умолчанию)'}")
    for name in ("CRYPTO_TOKEN", "SBP_PHONE"):
        line(OK if os.getenv(name) else WARN,
             f"{name}: {'задан' if os.getenv(name) else 'пуст — оплата этим способом выключена'}")
    for name in ("LOG_CHAT_ID", "JACKPOT_CHAT_ID"):
        line(OK if os.getenv(name) else WARN,
             f"{name}: {os.getenv(name) or 'пуст'}")
    demo = os.getenv("LAUNCHER_DEMO_API", "0")
    line(OK if demo in ("0", "", "false") else WARN,
         f"LAUNCHER_DEMO_API={demo}" + (" (открыта запись настроек из браузера!)" if demo not in ("0", "", "false") else ""))

    print("\n" + "═" * 62)
    if errors:
        line(ERR, f"Найдено блокирующих ошибок: {errors}. Исправьте и запустите снова.")
        print("═" * 62)
        return 1
    line(OK, "Конфигурация в порядке — можно запускать бота.")
    print("═" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
