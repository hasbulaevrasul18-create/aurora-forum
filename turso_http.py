"""Turso HTTP-транспорт (Hrana v2 over HTTP pipeline) для Aurelian RP Bot.

Зачем модуль нужен
------------------
Часть баз Turso **не принимает WebSocket** (рукопожатие wss:// отвечает 400),
из-за чего штатный `libsql-client` не подключается вообще — бот падал на
локальный SQLite. При этом HTTP-эндпоинт (`POST /v2/pipeline`) у той же базы
работает. Этот модуль даёт такой же клиент, как у libsql-client, но поверх HTTP.

Модуль **только добавляет возможность**: если WebSocket работает, используется
прежний адаптер (`turso_backend.TursoCompatConnection`) и ничего не меняется.
Включение: `TURSO_TRANSPORT=http` (или авто-переключение при отказе wss).

Интерфейс совместим с тем, что ожидает `turso_backend`:
    client.execute(sql, params) -> результат с .columns/.rows/
                                    .rows_affected/.last_insert_rowid
    client.transaction()        -> (await) объект с execute/commit/rollback
    client.close()

Протокол: https://github.com/tursodatabase/libsql/blob/main/docs/HRANA_SPEC.md
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any, Iterable, Sequence

import aiohttp

log = logging.getLogger("aurelian.turso.http")

__all__ = ["HttpHranaClient", "HttpTransaction", "HttpResult", "HttpColumn", "make_client"]


# ───────────────────────────── типы результата ──────────────────────────────
class HttpColumn:
    """Колонка результата (аналог libsql_client.Column)."""

    __slots__ = ("name", "decltype")

    def __init__(self, name: str, decltype: str | None = None) -> None:
        self.name = name
        self.decltype = decltype

    def __repr__(self) -> str:  # pragma: no cover - диагностика
        return f"HttpColumn({self.name!r})"


class HttpResult:
    """Результат запроса: строки + метаданные (как у libsql-client)."""

    __slots__ = ("columns", "rows", "rows_affected", "last_insert_rowid")

    def __init__(
        self,
        columns: list[HttpColumn] | None = None,
        rows: list[tuple] | None = None,
        rows_affected: int = 0,
        last_insert_rowid: int | None = None,
    ) -> None:
        self.columns = columns or []
        self.rows = rows or []
        self.rows_affected = rows_affected
        self.last_insert_rowid = last_insert_rowid

    def __repr__(self) -> str:  # pragma: no cover - диагностика
        return f"HttpResult(cols={len(self.columns)}, rows={len(self.rows)})"


# ─────────────────────────── значения и параметры ───────────────────────────
def _decode_value(cell: Any) -> Any:
    """Значение из протокола Hrana → питоновский объект."""
    if cell is None:
        return None
    if not isinstance(cell, dict):
        return cell
    kind = cell.get("type")
    if kind == "null":
        return None
    if kind == "integer":
        try:
            return int(cell.get("value", "0"))
        except (TypeError, ValueError):
            return 0
    if kind == "float":
        try:
            return float(cell.get("value", "0"))
        except (TypeError, ValueError):
            return 0.0
    if kind == "text":
        return cell.get("value")
    if kind == "blob":
        try:
            return base64.b64decode(cell.get("base64") or "")
        except Exception:
            return b""
    return cell.get("value")


def _encode_param(value: Any) -> dict:
    """Питоновский объект → параметр Hrana."""
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": "1" if value else "0"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": repr(value)}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode()}
    return {"type": "text", "value": str(value)}


def _encode_args(params: Sequence[Any] | None) -> list[dict]:
    if not params:
        return []
    if isinstance(params, dict):
        return [{"type": "text", "value": str(k)} for k in params]  # не поддерживаем именованные
    return [_encode_param(p) for p in params]


def _parse_execute(result: dict) -> HttpResult:
    cols = [HttpColumn(c.get("name", ""), c.get("decltype")) for c in (result.get("cols") or [])]
    rows: list[tuple] = []
    for raw in result.get("rows") or []:
        rows.append(tuple(_decode_value(cell) for cell in raw))
    last = result.get("last_insert_rowid")
    try:
        last_id = int(last) if last is not None else None
    except (TypeError, ValueError):
        last_id = None
    return HttpResult(cols, rows, int(result.get("affected_row_count") or 0), last_id)


class HranaError(RuntimeError):
    """Ошибка, вернувшаяся от Turso в теле ответа."""


# ────────────────────────────────  клиент  ──────────────────────────────────
class HttpHranaClient:
    """Минимальный клиент Turso поверх HTTP pipeline (без WebSocket)."""

    def __init__(
        self,
        url: str,
        auth_token: str = "",
        timeout: float | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.base_url = self._to_https(url)
        self.auth_token = (auth_token or "").strip()
        self.timeout = float(timeout or os.getenv("TURSO_QUERY_TIMEOUT", "30") or 30)
        self._session = session
        self._own_session = session is None
        self._closed = False

    # ── служебное ──────────────────────────────────────────────────────────
    @staticmethod
    def _to_https(url: str) -> str:
        u = (url or "").strip().rstrip("/")
        for prefix, new in (("libsql://", "https://"), ("wss://", "https://"), ("ws://", "http://")):
            if u.lower().startswith(prefix):
                return new + u[len(prefix):]
        if not u.lower().startswith(("http://", "https://")):
            return "https://" + u
        return u

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        self._closed = True
        if self._own_session and self._session is not None and not self._session.closed:
            await self._session.close()

    # ── один запрос к pipeline ─────────────────────────────────────────────
    async def _pipeline(self, requests: list[dict], baton: str | None = None) -> tuple[list[dict], str | None]:
        session = await self._get_session()
        payload: dict[str, Any] = {"requests": requests}
        if baton:
            payload["baton"] = baton
        headers = {"Content-Type": "application/json"}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        url = f"{self.base_url}/v2/pipeline"
        try:
            async with session.post(url, json=payload, headers=headers) as resp:
                text = await resp.text()
                if resp.status != 200:
                    raise HranaError(f"HTTP {resp.status}: {text[:300]}")
        except aiohttp.ClientError as exc:
            raise HranaError(f"сеть недоступна ({type(exc).__name__}): {exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HranaError(f"некорректный ответ Turso: {text[:300]}") from exc
        results = data.get("results") or []
        for item in results:
            if item.get("type") == "error":
                message = (item.get("error") or {}).get("message", "неизвестная ошибка")
                raise HranaError(message)
        return results, data.get("baton")

    @staticmethod
    def _stmt(sql: str, params: Sequence[Any] | None) -> dict:
        return {"sql": sql, "args": _encode_args(params), "want_rows": True}

    # ── публичный API, как у libsql-client ─────────────────────────────────
    async def execute(self, sql: str, params: Sequence[Any] | None = None) -> HttpResult:
        results, _ = await self._pipeline([{"type": "execute", "stmt": self._stmt(sql, params)}])
        if not results:
            return HttpResult()
        body = (results[0].get("response") or {})
        return _parse_execute(body.get("result") or {})

    async def batch(self, statements: Iterable[Any]) -> list[HttpResult]:
        """Пакет запросов одним HTTP-вызовом: [(sql, params), …] или [sql, …]."""
        reqs, kinds = [], []
        for item in statements:
            if isinstance(item, (tuple, list)):
                sql, params, kind = item[0], (item[1] if len(item) > 1 else []), item[2] if len(item) > 2 else "execute"
            else:
                sql, params, kind = item, [], "execute"
            reqs.append({"type": kind, "stmt": self._stmt(sql, params)})
            kinds.append(kind)
        if not reqs:
            return []
        results, _ = await self._pipeline(reqs)
        out: list[HttpResult] = []
        for item in results:
            body = (item.get("response") or {})
            out.append(_parse_execute(body.get("result") or {}))
        return out

    def transaction(self) -> "asyncio.Future[HttpTransaction]":
        """Как у libsql-client: возвращает awaitable. Открывает поток с BEGIN."""
        return asyncio.ensure_future(self._open_transaction())

    async def _open_transaction(self) -> "HttpTransaction":
        results, baton = await self._pipeline(
            [{"type": "execute", "stmt": self._stmt("BEGIN IMMEDIATE", [])}]
        )
        if not baton:
            raise HranaError("Turso не выдал baton — транзакция невозможна")
        return HttpTransaction(self, baton)


class HttpTransaction:
    """Интерактивная транзакция поверх одного baton-потока."""

    def __init__(self, client: HttpHranaClient, baton: str) -> None:
        self._client = client
        self._baton: str | None = baton
        self._closed = False

    async def execute(self, sql: str, params: Sequence[Any] | None = None) -> HttpResult:
        if self._closed or not self._baton:
            raise HranaError("транзакция уже закрыта")
        results, baton = await self._client._pipeline(
            [{"type": "execute", "stmt": self._client._stmt(sql, params)}], baton=self._baton
        )
        self._baton = baton
        if not results:
            return HttpResult()
        body = (results[0].get("response") or {})
        return _parse_execute(body.get("result") or {})

    async def commit(self) -> None:
        await self._finish("COMMIT")

    async def rollback(self) -> None:
        await self._finish("ROLLBACK")

    async def _finish(self, sql: str) -> None:
        if self._closed:
            return
        baton = self._baton
        try:
            if baton:
                _, baton = await self._client._pipeline(
                    [{"type": "execute", "stmt": self._client._stmt(sql, [])}], baton=baton
                )
        finally:
            self._closed = True
            if baton:
                try:
                    await self._client._pipeline([{"type": "close"}], baton=baton)
                except HranaError:
                    pass
            self._baton = None

    def __repr__(self) -> str:  # pragma: no cover - диагностика
        return f"HttpTransaction(open={not self._closed})"


def make_client(url: str, auth_token: str = "", timeout: float | None = None) -> HttpHranaClient:
    """Удобная фабрика (по аналогии с libsql_client.create_client)."""
    return HttpHranaClient(url, auth_token=auth_token, timeout=timeout)
