"""Async libSQL/Turso backend with serialized aiosqlite-compatible operations.

SQLite remains the default. Supports libsql://, wss://, ws://, https://*.turso.io
(normalized to libsql:// for interactive transactions), and file: URLs for local
libSQL staging and verification.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import sqlite3
from typing import Any

log = logging.getLogger("aurelian.turso")


class TursoUnavailable(RuntimeError):
    pass


def normalize_turso_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        return ""
    low = url.lower()
    if low.startswith("https://") and ".turso.io" in low:
        return "libsql://" + url[len("https://"):]
    if low.startswith("http://") and ".turso.io" in low:
        return "ws://" + url[len("http://"):]
    return url


class CompatRow(dict):
    """Mapping row that also supports SQLite positional row[index] access."""
    def __init__(self, names, values):
        super().__init__(zip(names, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class CompatCursor:
    def __init__(self, result=None, rows=None, columns=None, rowcount=-1, lastrowid=None):
        self.result = result
        self.columns = columns or []
        self._rows = list(rows if rows is not None else (getattr(result, "rows", []) or []))
        self.rows = self._rows
        self.rowcount = rowcount if rowcount is not None else -1
        self.lastrowid = lastrowid
        self._index = 0

    def _row(self, values):
        if isinstance(values, dict):
            names, vals = list(values.keys()), list(values.values())
        else:
            vals = list(values)
            names = self.columns or [str(i) for i in range(len(vals))]
        return CompatRow(names, vals)

    async def fetchone(self):
        if self._index >= len(self._rows):
            return None
        row = self._row(self._rows[self._index])
        self._index += 1
        return row

    async def fetchall(self):
        rows = [self._row(r) for r in self._rows[self._index:]]
        self._index = len(self._rows)
        return rows

    async def fetchmany(self, size=1):
        rows = [self._row(r) for r in self._rows[self._index:self._index + size]]
        self._index += len(rows)
        return rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class TursoCompatConnection:
    def __init__(self, client, url: str = ""):
        self.client = client
        self.url = url
        self._tx = None
        self._tx_owner = None
        self._row_factory = None
        self._lock = asyncio.Lock()
        self.timeout = max(1.0, float(os.getenv("TURSO_QUERY_TIMEOUT", "30")))

    @classmethod
    async def connect(cls, url: str | None = None, token: str | None = None):
        norm_url = (url if url is not None else os.getenv("TURSO_DATABASE_URL", "")).strip()
        auth_token = (token if token is not None else os.getenv("TURSO_AUTH_TOKEN", "")).strip()
        if not norm_url:
            raise TursoUnavailable("Для Turso укажите TURSO_DATABASE_URL в настройках (.env)")
        # v18.1: транспорт Turso. auto — пробуем WebSocket, при отказе уходим на HTTP;
        # http — сразу HTTP (для баз, где wss:// отвечает 400); ws — как было раньше.
        transport = (os.getenv("TURSO_TRANSPORT", "auto") or "auto").strip().lower()
        low = norm_url.lower()
        if low.startswith(("http://", "https://")) and transport != "http":
            raise TursoUnavailable(
                "Этот адаптер использует интерактивные транзакции. "
                "Используйте URL формата libsql:// (WebSocket) или file:."
            )
        is_local = low.startswith("file:") or low.startswith("ws://127.0.0.1") or low.startswith("ws://localhost")
        if not is_local and not auth_token:
            raise TursoUnavailable("Для удалённой базы Turso нужен TURSO_AUTH_TOKEN")
        try:
            from libsql_client import create_client
        except ImportError as exc:
            raise TursoUnavailable("Установите libsql-client из requirements.txt") from exc
        kwargs: dict[str, Any] = {}
        if auth_token:
            kwargs["auth_token"] = auth_token

        # v18.1: принудительно HTTP (базы без WebSocket)
        if transport == "http":
            from turso_http import make_client as _http_client

            log.info("Turso: транспорт HTTP (TURSO_TRANSPORT=http)")
            return cls(_http_client(norm_url, auth_token), url=norm_url)

        client = create_client(norm_url, **kwargs)

        # v18.1: авто-проверка WebSocket — если база его не принимает, работаем по HTTP
        if transport != "ws":
            try:
                probe = client.execute("SELECT 1 AS ok")
                if inspect.isawaitable(probe):
                    await probe
            except Exception as exc:  # noqa: BLE001 - любой отказ wss означает переход на HTTP
                log.warning(
                    "Turso: WebSocket недоступен (%s: %s) — переключаюсь на HTTP-транспорт",
                    type(exc).__name__,
                    str(exc)[:120],
                )
                try:
                    closer = client.close()
                    if inspect.isawaitable(closer):
                        await closer
                except Exception:  # noqa: BLE001 - закрытие best-effort
                    pass
                from turso_http import make_client as _http_client

                return cls(_http_client(norm_url, auth_token), url=norm_url)

        return cls(client, url=norm_url)

    @property
    def row_factory(self):
        return self._row_factory

    @row_factory.setter
    def row_factory(self, value):
        self._row_factory = value

    async def _timed(self, awaitable):
        return await asyncio.wait_for(awaitable, timeout=self.timeout)

    async def _run_unlocked(self, sql, params=()):
        target = self._tx or self.client
        return await self._timed(target.execute(sql, list(params) if isinstance(params, tuple) else (params or [])))

    async def _run_statement(self, sql, params=()):
        task = asyncio.current_task()
        if self._tx is not None and task is self._tx_owner:
            return await self._run_unlocked(sql, params)
        async with self._lock:
            return await self._run_unlocked(sql, params)

    def execute(self, sql, parameters=()):
        """Supports BOTH `await conn.execute(...)` AND `async with conn.execute(...) as cur:`!"""
        return _AsyncExecuteContext(self._execute_impl(sql, parameters))

    async def _execute_impl(self, sql, parameters=()):
        statement = (sql or "").strip()
        upper = statement.upper().rstrip(";").strip()

        if upper in ("BEGIN", "BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "BEGIN DEFERRED"):
            if self._tx is not None:
                if asyncio.current_task() is self._tx_owner:
                    return CompatCursor(rows=[], columns=[])
                raise RuntimeError("Nested Turso transactions are not supported")
            await self._lock.acquire()
            try:
                tx = self.client.transaction()
                self._tx = await self._timed(tx) if inspect.isawaitable(tx) else tx
                self._tx_owner = asyncio.current_task()
            except Exception:
                self._lock.release()
                raise
            return CompatCursor(rows=[], columns=[])

        if upper in ("COMMIT", "END"):
            await self.commit()
            return CompatCursor(rows=[], columns=[])

        if upper == "ROLLBACK":
            await self.rollback()
            return CompatCursor(rows=[], columns=[])

        if (upper.startswith("PRAGMA JOURNAL_MODE")
                or upper.startswith("PRAGMA SYNCHRONOUS")
                or upper.startswith("PRAGMA BUSY_TIMEOUT")
                or upper.startswith("PRAGMA WAL_CHECKPOINT")):
            return CompatCursor(rows=[], columns=[])

        match = re.match(r"PRAGMA\s+table_info\s*\(\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?\s*\)\s*;?$", statement, re.I)
        if match:
            table = match.group(1).replace("'", "''")
            result = await self._run_statement(
                f"SELECT cid,name,type,\"notnull\",dflt_value,pk FROM pragma_table_info('{table}')"
            )
            return self._cursor(result)

        result = await self._run_statement(statement, parameters)
        return self._cursor(result)

    def _cursor(self, result):
        raw_cols = getattr(result, "columns", []) or []
        cols = [getattr(c, "name", c if isinstance(c, str) else str(c)) for c in raw_cols]
        rows = getattr(result, "rows", []) or []
        affected = getattr(result, "rows_affected", -1)
        last = getattr(result, "last_insert_rowid", None)
        return CompatCursor(result, rows, cols, affected, last)

    async def executemany(self, sql, seq_of_parameters):
        count, last_id = 0, None
        for params in seq_of_parameters:
            cursor = await self.execute(sql, params)
            count += max(0, int(cursor.rowcount or 0))
            last_id = cursor.lastrowid
        return CompatCursor(rows=[], columns=[], rowcount=count, lastrowid=last_id)

    async def executescript(self, script):
        buf = ""
        for line in (script or "").splitlines(True):
            stripped = line.strip()
            if stripped.startswith("--") and not buf.strip():
                continue
            buf += line
            if sqlite3.complete_statement(buf):
                stmt, buf = buf.strip(), ""
                if stmt and not stmt.startswith("--"):
                    await self.execute(stmt)
        if buf.strip() and not buf.strip().startswith("--"):
            await self.execute(buf.strip())
        return CompatCursor(rows=[], columns=[])

    async def commit(self):
        if self._tx is None:
            return
        if asyncio.current_task() is not self._tx_owner:
            raise RuntimeError("Turso transaction must be committed by its owning task")
        tx, self._tx = self._tx, None
        self._tx_owner = None
        try:
            res = tx.commit()
            if inspect.isawaitable(res):
                await self._timed(res)
        finally:
            self._lock.release()

    async def rollback(self):
        if self._tx is None:
            return
        if asyncio.current_task() is not self._tx_owner:
            raise RuntimeError("Turso transaction must be rolled back by its owning task")
        tx, self._tx = self._tx, None
        self._tx_owner = None
        try:
            res = tx.rollback()
            if inspect.isawaitable(res):
                await self._timed(res)
        finally:
            self._lock.release()

    async def backup_to(self, path):
        """Export a transaction-consistent snapshot to a local SQLite file."""
        if os.path.exists(path):
            os.remove(path)
        local = sqlite3.connect(path)
        await self.execute("BEGIN")
        try:
            schema_cur = await self.execute(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE type IN ('table','index','view','trigger') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY CASE type "
                "WHEN 'table' THEN 0 WHEN 'view' THEN 1 WHEN 'index' THEN 2 ELSE 3 END"
            )
            schema = await schema_cur.fetchall()
            for row in schema:
                sql = row["sql"]
                if sql:
                    local.execute(sql)
            for row in schema:
                if row["type"] != "table":
                    continue
                table = row["name"]
                escaped = table.replace('"', '""')
                remote = await self.execute(f'SELECT * FROM "{escaped}"')
                data = await remote.fetchall()
                if not data:
                    continue
                cols = list(data[0].keys())
                col_sql = ",".join('"' + c.replace('"', '""') + '"' for c in cols)
                marks = ",".join("?" for _ in cols)
                local.executemany(
                    f'INSERT INTO "{escaped}" ({col_sql}) VALUES ({marks})',
                    [tuple(r[c] for c in cols) for r in data],
                )
            local.commit()
            await self.commit()
        except Exception:
            local.rollback()
            await self.rollback()
            raise
        finally:
            local.close()

    async def close(self):
        if self._tx is not None:
            try:
                await self.rollback()
            except Exception:
                log.exception("Turso transaction rollback on close failed")
        result = self.client.close()
        if inspect.isawaitable(result):
            await result


class _AsyncExecuteContext:
    """Dual awaitable + async context manager matching aiosqlite.Connection.execute()."""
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


async def connect(url: str | None = None, token: str | None = None):
    return await TursoCompatConnection.connect(url=url, token=token)


async def healthcheck(url: str | None = None, token: str | None = None):
    client = await connect(url=url, token=token)
    try:
        cur = await client.execute("SELECT 1 AS ok")
        row = await cur.fetchone()
        return bool(row and row["ok"] == 1)
    finally:
        await client.close()
