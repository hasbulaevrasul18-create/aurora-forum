"""v18.2 — починка создания пользователей (Turso/HTTP и «Seq»-счётчик).

Что было не так
---------------
В `db.py` при создании нового пользователя номер брался так::

    (seq_id,) = await cur.fetchone()

С адаптером Turso строка — это словарь (`CompatRow(dict)`), поэтому распаковка
давала **ключи**, а не значения: `seq_id = 'val'`. Дальше `INSERT OR IGNORE`
молча конфликтовал по уникальному `seq_id` и ничего не вставлял, а следующий
`SELECT` возвращал `None` → `TypeError: 'NoneType' object is not iterable`
в middleware. Итог: **любой новый человек, написавший боту, не получал ответа**
(«бот молчит»), а в таблице `users` появлялись строки с `seq_id='val'`.

Что делает модуль
-----------------
1. `heal()` — лечит данные: выдаёт испорченным строкам нормальные целые номера,
   убирает дубли по `seq_id`, синхронизирует `seq_counter`.
2. `install()` — подменяет у `Database` только один метод,
   `get_or_create_user`, безопасной реализацией (номер через
   `MAX(CAST(seq_id AS INTEGER))`, без распаковки строки в кортеж).
   Остальные методы не трогаются, старый код остаётся на месте.

Модуль аддитивный: если его не вызвать, поведение прежнее.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("aurelian.dbfix")

__all__ = ["install", "heal", "stats"]

_ORIGINAL_CREATE_USER = None


async def _fetch(conn, sql: str, params: tuple | list = ()) -> list[Any]:
    cur = await conn.execute(sql, params)
    rows = await cur.fetchall()
    return list(rows or [])


async def _first(conn, sql: str, params: tuple | list = ()) -> Any | None:
    cur = await conn.execute(sql, params)
    return await cur.fetchone()


def _value(row: Any, index: int = 0) -> Any:
    """Достаёт значение из строки, будь она tuple/list/dict/CompatRow."""
    if row is None:
        return None
    if isinstance(row, dict):
        try:
            return list(row.values())[index]
        except (IndexError, TypeError):
            return None
    try:
        return row[index]
    except (IndexError, TypeError, KeyError):
        return None


# ─────────────────────────────── лечение данных ─────────────────────────────
async def heal(conn=None) -> dict[str, int]:
    """Приводит `users.seq_id` и `seq_counter` в согласованный вид."""
    if conn is None:
        from db import db as conn  # локальный импорт: модуль можно вызывать и с явным conn
    # можно передавать как Database, так и само соединение (db.conn)
    conn = getattr(conn, "conn", conn)

    result = {"broken": 0, "duplicates": 0, "counter": 0}
    try:
        # 1. Строки с нечисловым/пустым seq_id (тот самый 'val')
        bad = await _fetch(
            conn,
            "SELECT user_id FROM users "
            "WHERE seq_id IS NULL OR typeof(seq_id) <> 'integer' OR CAST(seq_id AS INTEGER) <= 0",
        )
        if bad:
            top = _value(await _first(conn, "SELECT COALESCE(MAX(CAST(seq_id AS INTEGER)), 0) FROM users"), 0) or 0
            next_id = int(top) + 1
            for row in bad:
                user_id = _value(row, 0)
                await conn.execute("UPDATE users SET seq_id=? WHERE user_id=?", (next_id, user_id))
                next_id += 1
                result["broken"] += 1
            await conn.commit()

        # 2. Дубли по seq_id (оставляем первый, остальным выдаём новые номера)
        rows = await _fetch(
            conn,
            "SELECT seq_id, COUNT(*) FROM users GROUP BY seq_id HAVING COUNT(*) > 1",
        )
        for row in rows:
            dup_seq = _value(row, 0)
            user_ids = await _fetch(
                conn, "SELECT user_id FROM users WHERE seq_id=? ORDER BY user_id", (dup_seq,)
            )
            for extra in user_ids[1:]:
                top = _value(
                    await _first(conn, "SELECT COALESCE(MAX(CAST(seq_id AS INTEGER)), 0) FROM users"), 0
                ) or 0
                await conn.execute(
                    "UPDATE users SET seq_id=? WHERE user_id=?", (int(top) + 1, _value(extra, 0))
                )
                result["duplicates"] += 1
            await conn.commit()

        # 3. Счётчик = максимум по таблице
        top = _value(await _first(conn, "SELECT COALESCE(MAX(CAST(seq_id AS INTEGER)), 0) FROM users"), 0) or 0
        try:
            await conn.execute("UPDATE seq_counter SET val=? WHERE id=1", (int(top),))
            if not await _first(conn, "SELECT val FROM seq_counter WHERE id=1"):
                await conn.execute("INSERT INTO seq_counter (id, val) VALUES (1, ?)", (int(top),))
            await conn.commit()
            result["counter"] = int(top)
        except Exception as exc:  # noqa: BLE001 - таблицы может не быть в очень старой базе
            log.debug("seq_counter не обновлён: %s", exc)

        if result["broken"] or result["duplicates"]:
            log.warning(
                "Лечение users.seq_id: исправлено %s, дублей %s, счётчик %s",
                result["broken"], result["duplicates"], result["counter"],
            )
        else:
            log.info("users.seq_id в порядке (счётчик %s)", result["counter"])
    except Exception as exc:  # noqa: BLE001 - лечение не должно ронять запуск
        log.warning("Лечение users.seq_id не удалось: %s", exc)
    return result


# ─────────────────────────── безопасное создание юзера ──────────────────────
async def _next_seq(conn) -> int:
    row = await _first(conn, "SELECT COALESCE(MAX(CAST(seq_id AS INTEGER)), 0) FROM users")
    return int(_value(row, 0) or 0) + 1


async def _safe_get_or_create_user(self, user_id, username, full_name):
    """Копия логики db.get_or_create_user без опасной распаковки строки."""
    import time as _time

    conn = self.conn
    row = await _first(conn, "SELECT * FROM users WHERE user_id=?", (user_id,))
    if row:
        d = dict(row)
        if d.get("username") != username or d.get("full_name") != full_name:
            if (d.get("username") or "") != (username or ""):
                await conn.execute(
                    "INSERT INTO username_history (user_id, old_username, new_username, ts) VALUES (?,?,?,?)",
                    (user_id, d.get("username"), username, int(_time.time())),
                )
            await conn.execute(
                "UPDATE users SET username=?, full_name=? WHERE user_id=?",
                (username, full_name, user_id),
            )
            await conn.commit()
            d["username"], d["full_name"] = username, full_name
        return d

    last_exc: Exception | None = None
    for attempt in range(6):
        seq = await _next_seq(conn) + attempt
        try:
            await conn.execute(
                "INSERT OR IGNORE INTO users (user_id, seq_id, username, full_name, created_at) VALUES (?,?,?,?,?)",
                (user_id, seq, username, full_name, int(_time.time())),
            )
            await conn.commit()
        except Exception as exc:  # noqa: BLE001 - конфликт уникальности и т.п.
            last_exc = exc
            continue
        created = await _first(conn, "SELECT * FROM users WHERE user_id=?", (user_id,))
        if created:
            return dict(created)

    # Последняя попытка: без seq_id (если колонка это позволяет)
    try:
        await conn.execute(
            "INSERT OR IGNORE INTO users (user_id, username, full_name, created_at) VALUES (?,?,?,?)",
            (user_id, username, full_name, int(_time.time())),
        )
        await conn.commit()
        created = await _first(conn, "SELECT * FROM users WHERE user_id=?", (user_id,))
        if created:
            return dict(created)
    except Exception as exc:  # noqa: BLE001
        last_exc = exc

    log.error("Не удалось создать пользователя %s: %s", user_id, last_exc)
    raise RuntimeError(f"get_or_create_user: не удалось создать {user_id}") from last_exc


def install(database=None) -> bool:
    """Подменяет Database.get_or_create_user безопасной версией (один раз)."""
    global _ORIGINAL_CREATE_USER
    if database is None:
        from db import db as database
    if getattr(database, "_v18_safe_users", False):
        return True
    try:
        _ORIGINAL_CREATE_USER = database.get_or_create_user
        bound = _safe_get_or_create_user.__get__(database, type(database))
        database.get_or_create_user = bound
        database._v18_safe_users = True
        log.info("Создание пользователей: включён безопасный режим v18.2")
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось включить безопасное создание пользователей: %s", exc)
        return False


def stats() -> dict[str, Any]:
    """Диагностика для /aurelian_health."""
    return {"safe_users": bool(_ORIGINAL_CREATE_USER is not None), "module": "db_fix_v18"}
