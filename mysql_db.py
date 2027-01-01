"""Работа с MySQL игрового сервера: бонус-коды (fake_promo / fake_promo_use) и ники из таблицы аккаунтов.

Схема сервера (как в phpMyAdmin):
  fake_promo      (Code, Money, Donate, UseCode)   — бонус-коды; бот создаёт код на купленный донат, UseCode = 1 (один раз)
  fake_promo_use  (ID, Code)                       — кто ввёл код в игре; ID = pID игрока из таблицы аккаунтов
  accounts        (pID, Name, ..., donatemoney)    — аккаунты: ник и донат
Данные подключения — в папке mysql_data/ (settings.env).
"""
import logging
import re

import aiomysql

import config

log = logging.getLogger("aurora.mysql")

_IDENT = re.compile(r"^[A-Za-z0-9_]{1,64}$")


def _ok_ident(*names) -> bool:
    return all(_IDENT.match(n or "") for n in names)


async def _connect():
    return await aiomysql.connect(
        host=config.MYSQL_HOST, port=config.MYSQL_PORT, user=config.MYSQL_USER,
        password=config.MYSQL_PASS, db=config.MYSQL_NAME, connect_timeout=10,
    )


# ═══════════════════════ БОНУС-КОДЫ ═══════════════════════
async def create_promo_code_ex(code: str, donate: int, money: int) -> str:
    """Создаёт бонус-код в fake_promo. Возвращает:
       'ok'      — записан;
       'skipped' — MySQL не настроен (код в игре НЕ создан);
       'dup'     — такой код уже есть (нужно сгенерировать другой);
       'error'   — ошибка MySQL."""
    if not config.mysql_enabled():
        return "skipped"
    conn = None
    try:
        conn = await _connect()
        async with conn.cursor() as cur:
            await cur.execute(
                f"INSERT INTO `{config.PROMO_TABLE}` (`Code`, `Money`, `Donate`, `UseCode`) VALUES (%s, %s, %s, 1)",
                (code, money, donate),
            )
        await conn.commit()
        return "ok"
    except aiomysql.IntegrityError:
        return "dup"
    except Exception as e:
        if getattr(e, "args", None) and e.args and e.args[0] == 1062:   # Duplicate entry
            return "dup"
        log.error("Ошибка записи в %s: %s", config.PROMO_TABLE, e)
        return "error"
    finally:
        if conn is not None:
            conn.close()


async def create_promo_code(code: str, donate: int, money: int) -> bool:
    """Совместимость: True, если код записан (или MySQL не настроен)."""
    return await create_promo_code_ex(code, donate, money) in ("ok", "skipped")


def _chunks(items, n=100):
    for i in range(0, len(items), n):
        yield items[i:i + n]


async def pop_used_promos(codes: list[str]) -> dict[str, dict]:
    """Среди ПЕРЕДАННЫХ кодов находит те, что уже введены в игре (есть в fake_promo_use), удаляет их из fake_promo
    и возвращает {КОД_В_ВЕРХНЕМ_РЕГИСТРЕ: {"pid": id игрока, "nick": ник или None}}.
    Чужие коды (например, постоянные промо вроде RED) НЕ затрагиваются — трогаем только то, что выдал бот."""
    if not codes or not config.mysql_enabled():
        return {}
    use_t, promo_t = config.PROMO_USE_TABLE, config.PROMO_TABLE
    acc_t, acc_id, acc_nick = config.MYSQL_DONATE_TABLE, config.MYSQL_ACCOUNTS_ID_COL, config.MYSQL_DONATE_NICK_COL
    with_nick = bool(acc_t and acc_nick) and _ok_ident(acc_t, acc_id, acc_nick)
    found: dict[str, dict] = {}
    conn = None
    try:
        conn = await _connect()
        for chunk in _chunks(codes):
            ph = ",".join(["%s"] * len(chunk))
            rows = None
            async with conn.cursor() as cur:
                if with_nick:
                    try:
                        await cur.execute(
                            f"SELECT u.`Code`, u.`ID`, a.`{acc_nick}` FROM `{use_t}` u "
                            f"LEFT JOIN `{acc_t}` a ON a.`{acc_id}` = u.`ID` WHERE u.`Code` IN ({ph})", chunk)
                        rows = await cur.fetchall()
                    except Exception as e:   # нет таблицы/колонки аккаунтов — работаем без ника
                        log.warning("Ник по аккаунту не получен (%s) — продолжаю без него", e)
                if rows is None:
                    await cur.execute(f"SELECT `Code`, `ID`, NULL FROM `{use_t}` WHERE `Code` IN ({ph})", chunk)
                    rows = await cur.fetchall()
            for code, pid, nick in rows:
                found.setdefault(str(code).upper(), {"pid": pid, "nick": nick})
        if found:
            real = [c for c in codes if c.upper() in found]
            for chunk in _chunks(real):
                ph = ",".join(["%s"] * len(chunk))
                async with conn.cursor() as cur:
                    await cur.execute(f"DELETE FROM `{promo_t}` WHERE `Code` IN ({ph})", chunk)
            await conn.commit()
            log.info("Использованных бонус-кодов удалено из %s: %s", promo_t, len(real))
        return found
    except Exception as e:
        log.error("Ошибка проверки использованных кодов: %s", e)
        return {}     # ничего не помечаем — повторим на следующем проходе
    finally:
        if conn is not None:
            conn.close()


# ═══════════════════════ АВТОВЫДАЧА ДОНАТА ПО НИКУ ═══════════════════════
async def add_donate_by_nick(nick: str, amount: int) -> tuple[bool, str]:
    """Зачисляет донат прямо на аккаунт по нику (таблица/колонки — из MYSQL_DONATE_*).
    Срабатывает только если затронута РОВНО одна строка: ник не найден или не уникален — откат, ничего не меняется."""
    if not config.direct_donate_enabled():
        return False, "автовыдача не настроена"
    t, nc, dc = config.MYSQL_DONATE_TABLE, config.MYSQL_DONATE_NICK_COL, config.MYSQL_DONATE_COL
    if not _ok_ident(t, nc, dc):
        return False, "некорректные имена таблицы/колонок в MYSQL_DONATE_*"
    conn = None
    try:
        conn = await _connect()
        async with conn.cursor() as cur:
            await cur.execute(f"UPDATE `{t}` SET `{dc}` = `{dc}` + %s WHERE `{nc}` = %s", (int(amount), nick))
            n = cur.rowcount
        if n != 1:
            await conn.rollback()
            return False, "ник не найден в базе сервера" if n == 0 else f"ник найден в {n} строках — отменено"
        await conn.commit()
        return True, ""
    except Exception as e:
        log.error("Ошибка автовыдачи доната: %s", e)
        return False, "ошибка MySQL"
    finally:
        if conn is not None:
            conn.close()


# ═══════════════════════ ПРОВЕРКА НАСТРОЙКИ ═══════════════════════
async def _columns(cur, table: str) -> list[str]:
    await cur.execute(f"SELECT * FROM `{table}` LIMIT 0")
    return [d[0] for d in cur.description]


async def check_setup() -> list[tuple[bool, str]]:
    """Диагностика для /mysql и mysql_data/check_mysql.py. Возвращает [(ок?, строка)]. Данные таблиц не меняет."""
    out: list[tuple[bool, str]] = []
    if not config.mysql_enabled():
        return [(False, "MySQL не настроен: заполни MYSQL_HOST, MYSQL_USER и MYSQL_NAME в mysql_data/settings.env")]
    conn = None
    try:
        conn = await _connect()
    except Exception as e:
        return [(False, f"Не удалось подключиться к {config.MYSQL_HOST}:{config.MYSQL_PORT} (база {config.MYSQL_NAME}): {type(e).__name__}: {e}")]
    try:
        out.append((True, f"Подключение к базе {config.MYSQL_NAME} ({config.MYSQL_HOST}:{config.MYSQL_PORT}) — есть"))
        checks = [
            (config.PROMO_TABLE, ["Code", "Money", "Donate", "UseCode"], "бонус-коды"),
            (config.PROMO_USE_TABLE, ["ID", "Code"], "кто ввёл код"),
        ]
        if config.MYSQL_DONATE_TABLE:
            checks.append((config.MYSQL_DONATE_TABLE,
                           [c for c in (config.MYSQL_ACCOUNTS_ID_COL, config.MYSQL_DONATE_NICK_COL, config.MYSQL_DONATE_COL) if c],
                           "аккаунты: ник и донат"))
        for table, need, what in checks:
            if not _ok_ident(table, *need):
                out.append((False, f"{table}: некорректное имя таблицы/колонки в настройках"))
                continue
            try:
                async with conn.cursor() as cur:
                    cols = await _columns(cur, table)
                    await cur.execute(f"SELECT COUNT(*) FROM `{table}`")
                    n = (await cur.fetchone())[0]
                low = {c.lower() for c in cols}
                miss = [c for c in need if c.lower() not in low]
                if miss:
                    out.append((False, f"{table} ({what}): нет колонок {', '.join(miss)}"))
                else:
                    out.append((True, f"{table} ({what}): строк {n}, нужные колонки на месте"))
            except Exception as e:
                out.append((False, f"{table} ({what}): {type(e).__name__}: {e}"))
        if not config.MYSQL_DONATE_TABLE:
            out.append((True, "Автовыдача доната и ники игроков отключены (MYSQL_DONATE_* пусты) — будут только бонус-коды"))
        return out
    finally:
        conn.close()
