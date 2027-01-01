"""Нормальное подключение к базе: Turso (libSQL) с ретраями, healthcheck и защитой от падений.

Что делает модуль
─────────────────
1. Чистит и нормализует настройки из окружения:
   `libsql://…`, `wss://…`, `https://xxx.turso.io` → правильный URL,
   лишние кавычки/пробелы/переводы строк из .env убираются.
2. Подключается с ретраями (экспоненциальная пауза + джиттер), уважая
   TURSO_CONNECT_RETRIES / TURSO_CONNECT_TIMEOUT.
3. Проверяет связь настоящим `SELECT 1` и пишет понятный лог.
4. Оборачивает соединение в ResilientConnection: если сеть до Turso отвалилась,
   следующий запрос один раз переподключается, а не роняет бота.
5. Если Turso недоступен и разрешён откат (TURSO_FALLBACK_SQLITE=1, по умолчанию 1),
   бот поднимается на локальном SQLite и ГРОМКО пишет об этом в лог, чтобы данные
   не терялись молча. Строгий режим: TURSO_STRICT=1 — падать, но не подменять базу.
6. Фоновый ping (turso_health_loop) держит соединение живым и логирует состояние.

Использование в main.py (заменяет `await db.init()`):

    import turso_connect
    await turso_connect.init_with_retry(db)
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
from typing import Any

log = logging.getLogger("aurelian.turso")

_SQLITE_DEFAULTS = ("sqlite", "local", "", "none")


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip().strip('"').strip("'").strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_flag(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on", "y", "да")


def normalize_url(raw: str) -> str:
    """Приводит любой вариант адреса Turso к рабочему виду для libsql-client.

    * `https://db.turso.io`  → `libsql://db.turso.io` (адаптеру нужны websocket-транзакции)
    * `http://db.turso.io`   → `ws://db.turso.io`
    * `db.turso.io`          → `libsql://db.turso.io`
    * `file:local.db`        → остаётся как есть (локальный libSQL для тестов)
    """
    url = (raw or "").strip().strip('"').strip("'").replace("\n", "").replace("\r", "").strip()
    if not url:
        return ""
    low = url.lower()
    if low.startswith("file:"):
        return url
    if low.startswith("libsql://") or low.startswith("wss://") or low.startswith("ws://"):
        return url
    if low.startswith("https://"):
        return "libsql://" + url[len("https://"):]
    if low.startswith("http://"):
        return "ws://" + url[len("http://"):]
    if "." in url and " " not in url:
        return "libsql://" + url
    return url


def turso_configured() -> bool:
    backend = _env("DATABASE_BACKEND", "sqlite").lower()
    return backend == "turso" and bool(normalize_url(_env("TURSO_DATABASE_URL")))


def describe_target() -> str:
    """Безопасное описание цели подключения (без токена)."""
    backend = _env("DATABASE_BACKEND", "sqlite").lower() or "sqlite"
    if backend == "turso":
        url = normalize_url(_env("TURSO_DATABASE_URL"))
        host = url.split("://", 1)[-1] if url else "—"
        token = "есть" if _env("TURSO_AUTH_TOKEN") else "НЕТ"
        return f"turso • {host} • токен: {token}"
    return f"sqlite • {_env('DB_PATH', 'aurora.db')}"


def sanitize_env() -> None:
    """Чистит переменные окружения от типичных ошибок в .env / render.yaml."""
    url = normalize_url(_env("TURSO_DATABASE_URL"))
    if url:
        os.environ["TURSO_DATABASE_URL"] = url
    token = _env("TURSO_AUTH_TOKEN")
    if token:
        os.environ["TURSO_AUTH_TOKEN"] = token
    backend = _env("DATABASE_BACKEND", "").lower()
    if backend not in ("turso", "sqlite", "mysql", "postgres", "postgresql"):
        backend = "sqlite"
    os.environ["DATABASE_BACKEND"] = backend


class ResilientConnection:
    """Прозрачная обёртка над соединением: переподключается при сетевом сбое.

    Полностью повторяет интерфейс aiosqlite/TursoCompatConnection
    (`execute`, `executemany`, `executescript`, `commit`, `rollback`, `close`,
    `row_factory`, `backup_to`), поэтому подменять ею `db.conn` безопасно.
    """

    _NET_ERRORS = (
        "timeout", "timed out", "connection", "reset", "broken pipe", "network",
        "unreachable", "websocket", "eof", "closed", "ssl", "temporary failure",
        "server closed", "http2", "stream", "getaddrinfo",
    )

    def __init__(self, conn, factory, label: str = "turso"):
        self._conn = conn
        self._factory = factory
        self._label = label
        self.reconnects = 0
        self.last_error = ""

    # ── служебное ────────────────────────────────────────────────
    def _is_net_error(self, exc: Exception) -> bool:
        text = f"{type(exc).__name__} {exc}".lower()
        return any(k in text for k in self._NET_ERRORS)

    async def _reconnect(self) -> None:
        try:
            await self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        for attempt in range(1, 4):
            try:
                self._conn = await self._factory()
                self.reconnects += 1
                log.warning("🔄 Переподключение к базе (%s), попытка %s — успешно", self._label, attempt)
                return
            except Exception as exc:  # noqa: BLE001
                log.error("Переподключение (%s) не удалось (%s/3): %s", self._label, attempt, exc)
                await asyncio.sleep(min(8.0, 1.5 * attempt))
        raise RuntimeError(f"Не удалось переподключиться к базе ({self._label})")

    async def _call(self, method: str, *args, **kwargs):
        fn = getattr(self._conn, method)
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if not self._is_net_error(exc):
                raise
            self.last_error = str(exc)[:200]
            log.warning("Сетевой сбой базы в %s(): %s — переподключаюсь", method, self.last_error)
            await self._reconnect()
            fn = getattr(self._conn, method)
            return await fn(*args, **kwargs)

    # ── публичный API ────────────────────────────────────────────
    def execute(self, *args, **kwargs):
        # execute может быть и awaitable, и async-context-manager — возвращаем
        # «двойной» объект, который умеет и то, и другое (как у адаптеров).
        return _Dual(self._call("execute", *args, **kwargs))

    async def executemany(self, *args, **kwargs):
        return await self._call("executemany", *args, **kwargs)

    async def executescript(self, *args, **kwargs):
        return await self._call("executescript", *args, **kwargs)

    async def commit(self, *args, **kwargs):
        return await self._call("commit", *args, **kwargs)

    async def rollback(self, *args, **kwargs):
        return await self._call("rollback", *args, **kwargs)

    async def backup_to(self, *args, **kwargs):
        return await self._call("backup_to", *args, **kwargs)

    async def close(self):
        try:
            await self._conn.close()
        except Exception:  # noqa: BLE001
            pass

    @property
    def row_factory(self):
        return getattr(self._conn, "row_factory", None)

    @row_factory.setter
    def row_factory(self, value):
        try:
            self._conn.row_factory = value
        except Exception:  # noqa: BLE001
            pass

    def __getattr__(self, item):
        return getattr(self._conn, item)


class _Dual:
    """Одновременно awaitable и async-context-manager (совместимо с aiosqlite)."""

    __slots__ = ("_coro", "_cursor")

    def __init__(self, coro):
        self._coro = coro
        self._cursor = None

    def __await__(self):
        return self._coro.__await__()

    async def __aenter__(self):
        self._cursor = await self._coro
        return self._cursor

    async def __aexit__(self, exc_type, exc, tb):
        return False


async def connect_turso(url: str | None = None, token: str | None = None, retries: int | None = None):
    """Подключение к Turso с ретраями. Возвращает TursoCompatConnection."""
    from turso_backend import TursoCompatConnection  # локальный импорт: не тянем зависимость зря

    norm = normalize_url(url if url is not None else _env("TURSO_DATABASE_URL"))
    auth = (token if token is not None else _env("TURSO_AUTH_TOKEN")).strip()
    if not norm:
        raise RuntimeError("TURSO_DATABASE_URL не задан — некуда подключаться")
    attempts = max(1, retries if retries is not None else _env_int("TURSO_CONNECT_RETRIES", 4))
    delay = 1.0
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            conn = await TursoCompatConnection.connect(norm, auth)
            await ping(conn)
            log.info("✅ Turso подключён (%s), попытка %s", norm.split("://", 1)[-1], attempt)
            return conn
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("Turso: попытка %s/%s не удалась: %s", attempt, attempts, exc)
            if attempt < attempts:
                await asyncio.sleep(delay + random.uniform(0, 0.4))
                delay = min(delay * 2, 15.0)
    raise RuntimeError(f"Turso недоступен после {attempts} попыток: {last}")


async def ping(conn) -> bool:
    """Настоящая проверка связи: SELECT 1."""
    cur = conn.execute("SELECT 1 AS ok")
    if hasattr(cur, "__await__"):
        cur = await cur
    row = await cur.fetchone()
    if row is None:
        return False
    value = row["ok"] if isinstance(row, dict) else row[0]
    return int(value) == 1


async def _sqlite_connect():
    import aiosqlite

    import config

    conn = await aiosqlite.connect(config.DB_PATH)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA synchronous=NORMAL")
    return conn


async def init_with_retry(db_obj, *, allow_fallback: bool | None = None) -> str:
    """Открывает базу для `db` (drop-in замена `await db.init()`).

    Возвращает фактический бэкенд: "turso" или "sqlite".
    """
    sanitize_env()
    backend = _env("DATABASE_BACKEND", "sqlite").lower()
    if allow_fallback is None:
        allow_fallback = _env_flag("TURSO_FALLBACK_SQLITE", True)
    strict = _env_flag("TURSO_STRICT", False)
    log.info("База: %s", describe_target())

    if backend == "turso":
        try:
            conn = await connect_turso()
            db_obj.conn = conn
            db_obj.backend = "turso"
            return "turso"
        except Exception as exc:  # noqa: BLE001
            log.error("❌ Turso недоступен: %s", exc)
            if strict or not allow_fallback:
                raise
            log.error("⚠️  ВНИМАНИЕ: переключаюсь на локальный SQLite (%s). "
                      "Данные Turso останутся нетронутыми, но бот будет писать локально. "
                      "Проверь TURSO_DATABASE_URL / TURSO_AUTH_TOKEN. "
                      "Строгий режим включается TURSO_STRICT=1.", _env("DB_PATH", "aurora.db"))

    # sqlite (обычный режим или осознанный откат)
    for attempt in range(1, 4):
        try:
            db_obj.conn = await _sqlite_connect()
            db_obj.backend = "sqlite"
            return "sqlite"
        except Exception as exc:  # noqa: BLE001
            log.error("SQLite: попытка %s/3 не удалась: %s", attempt, exc)
            await asyncio.sleep(1.5 * attempt)
    raise RuntimeError("Не удалось открыть локальную базу SQLite")


async def harden(db_obj) -> None:
    """Оборачивает уже открытое соединение в ResilientConnection (только Turso)."""
    if getattr(db_obj, "backend", "") != "turso":
        return
    if isinstance(db_obj.conn, ResilientConnection):
        return
    url = normalize_url(_env("TURSO_DATABASE_URL"))
    token = _env("TURSO_AUTH_TOKEN")

    async def factory():
        return await connect_turso(url, token, retries=3)

    db_obj.conn = ResilientConnection(db_obj.conn, factory, label="turso")
    log.info("Соединение Turso обёрнуто в ResilientConnection (авто-переподключение включено)")


async def turso_health_loop(db_obj, interval: int | None = None) -> None:
    """Фоновая проверка базы. Ничего не пишет в базу — только SELECT 1."""
    every = interval or _env_int("TURSO_PING_INTERVAL", 600)
    while True:
        await asyncio.sleep(max(60, every))
        try:
            ok = await ping(db_obj.conn)
            if not ok:
                log.warning("Пинг базы вернул пустой ответ (backend=%s)", getattr(db_obj, "backend", "?"))
        except Exception as exc:  # noqa: BLE001
            log.error("Пинг базы не прошёл: %s", exc)


async def run_healthcheck(url: str | None = None, token: str | None = None) -> dict:
    """Для tools/turso_healthcheck / админ-панели: полная проверка без запуска бота."""
    result: dict[str, Any] = {"ok": False, "url": normalize_url(url or _env("TURSO_DATABASE_URL"))}
    try:
        conn = await connect_turso(url, token, retries=2)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    try:
        result["select_1"] = await ping(conn)
        cur = await conn.execute("SELECT sqlite_version() AS v")
        row = await cur.fetchone()
        result["sqlite_version"] = (row["v"] if isinstance(row, dict) else row[0]) if row else "?"
        cur = await conn.execute("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table'")
        row = await cur.fetchone()
        result["tables"] = int(row["n"] if isinstance(row, dict) else row[0])
        result["ok"] = bool(result["select_1"])
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    finally:
        try:
            await conn.close()
        except Exception:  # noqa: BLE001
            pass
    return result


async def ensure_ready(db_obj, *, allow_fallback: bool | None = None) -> str:
    """Drop-in замена `await db.init()`: открывает базу с ретраями и обёрткой.

    Возвращает фактический бэкенд ("turso" | "sqlite").
    """
    sanitize_env()
    backend = _env("DATABASE_BACKEND", "sqlite").lower()
    if allow_fallback is None:
        allow_fallback = _env_flag("TURSO_FALLBACK_SQLITE", True)
    strict = _env_flag("TURSO_STRICT", False)
    log.info("База: %s", describe_target())

    attempts = max(1, _env_int("TURSO_CONNECT_RETRIES", 3))
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            await db_obj.init()
            last_exc = None
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log.error("Не удалось открыть базу (попытка %s/%s): %s", attempt, attempts, exc)
            if backend != "turso":
                break
            await asyncio.sleep(min(10.0, 1.5 * attempt))
    if last_exc is not None:
        if backend == "turso" and allow_fallback and not strict:
            log.error("⚠️  Turso недоступен — работаю на локальном SQLite (%s). "
                      "Данные Turso не тронуты. Проверь TURSO_DATABASE_URL / TURSO_AUTH_TOKEN. "
                      "Строгий режим: TURSO_STRICT=1", _env("DB_PATH", "aurora.db"))
            os.environ["DATABASE_BACKEND"] = "sqlite"
            await db_obj.init()
        else:
            raise last_exc

    try:
        ok = await ping(db_obj.conn)
        if ok:
            log.info("✅ Связь с базой проверена (SELECT 1)")
        else:
            log.warning("Проверка SELECT 1 вернула пустой ответ")
    except Exception as exc:  # noqa: BLE001
        log.warning("Проверка базы не прошла: %s", exc)

    await harden(db_obj)
    return getattr(db_obj, "backend", "sqlite")
