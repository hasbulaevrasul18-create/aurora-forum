"""Полный модуль управления Turso / libSQL для Aurelian Bot (Раздел 9 ТЗ).

Реализует:
1. Реальное подключение к Turso / libSQL
2. Проверку SQL-совместимости (диалект, индексы, ON CONFLICT, PRAGMA table_info)
3. Реальную миграцию схемы и данных из локальной SQLite с SHA-256 сверкой
4. Сверку балансов, имущества, VIP-статусов, платежей и сроков подписки
5. Проверку атомарных транзакций (COMMIT и ROLLBACK) в Turso
6. Безопасное переключение бота на Turso без потери данных
7. Проверенный откат на резервную копию SQLite
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import config
from turso_backend import TursoCompatConnection, TursoUnavailable, normalize_turso_url


def _qident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _normalize_val(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"blob_hex": bytes(v).hex()}
    if isinstance(v, float):
        return {"float": round(v, 8)}
    if v is None or isinstance(v, (str, int, bool)):
        return v
    return str(v)


def _update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    seen: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in updates:
            new_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            new_lines.append(line)
    for k, v in updates.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


async def check_turso_connection(url: str | None = None, token: str | None = None) -> dict[str, Any]:
    """1. Проверка реального подключения к Turso / libSQL."""
    t0 = time.perf_counter()
    conn = await TursoCompatConnection.connect(url=url, token=token)
    try:
        async with conn.execute("SELECT sqlite_version() AS ver, 1 AS ok") as cur:
            row = await cur.fetchone()
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "ok": bool(row and int(row["ok"]) == 1),
            "sqlite_version": str(row["ver"]) if row else "unknown",
            "latency_ms": latency_ms,
            "url": normalize_turso_url(url if url is not None else os.getenv("TURSO_DATABASE_URL", "")),
        }
    finally:
        await conn.close()


async def check_turso_sql_compatibility(url: str | None = None, token: str | None = None) -> dict[str, Any]:
    """2. Проверка SQL-совместимости (DDL, ON CONFLICT, rowcount, PRAGMA table_info, маппинг колонок)."""
    conn = await TursoCompatConnection.connect(url=url, token=token)
    probe = f"_aurelian_compat_probe_{int(time.time() * 1000)}"
    checks: dict[str, bool] = {}
    try:
        await conn.execute(
            f"CREATE TABLE {probe} (id INTEGER PRIMARY KEY, k TEXT UNIQUE, val INTEGER DEFAULT 0)"
        )
        checks["create_table"] = True

        await conn.execute(f"INSERT INTO {probe}(id, k, val) VALUES(?, ?, ?)", (1, "alpha", 100))
        await conn.execute(
            f"INSERT INTO {probe}(id, k, val) VALUES(?, ?, ?) "
            f"ON CONFLICT(k) DO UPDATE SET val=val+excluded.val",
            (2, "alpha", 50),
        )
        async with conn.execute(f"SELECT id, k, val FROM {probe} WHERE k=?", ("alpha",)) as cur:
            row = await cur.fetchone()
        checks["upsert_on_conflict"] = bool(row and int(row["val"]) == 150 and row[1] == "alpha")

        upd = await conn.execute(f"UPDATE {probe} SET val=val-25 WHERE k=? AND val>=25", ("alpha",))
        checks["conditional_update_rowcount"] = int(upd.rowcount or 0) == 1

        async with conn.execute(f"PRAGMA table_info({probe})") as cur:
            cols = await cur.fetchall()
        col_names = [str(c["name"]) for c in cols]
        checks["pragma_table_info"] = col_names == ["id", "k", "val"]

        return {
            "ok": all(checks.values()),
            "checks": checks,
        }
    finally:
        try:
            await conn.execute(f"DROP TABLE IF EXISTS {probe}")
        except Exception:
            pass
        await conn.close()


async def check_turso_transactions(url: str | None = None, token: str | None = None) -> dict[str, Any]:
    """5. Проверка интерактивных транзакций в Turso (атомарный COMMIT и полный ROLLBACK)."""
    conn = await TursoCompatConnection.connect(url=url, token=token)
    probe = f"_aurelian_tx_probe_{int(time.time() * 1000)}"
    try:
        await conn.execute(f"CREATE TABLE {probe} (user_id INTEGER PRIMARY KEY, coins INTEGER NOT NULL)")

        # Тест 1: BEGIN IMMEDIATE -> INSERT -> COMMIT
        await conn.execute("BEGIN IMMEDIATE")
        await conn.execute(f"INSERT INTO {probe}(user_id, coins) VALUES(?, ?)", (1, 5000))
        await conn.commit()

        async with conn.execute(f"SELECT coins FROM {probe} WHERE user_id=1") as cur:
            r1 = await cur.fetchone()
        commit_ok = bool(r1 and int(r1["coins"]) == 5000)

        # Тест 2: BEGIN IMMEDIATE -> UPDATE -> ROLLBACK (изменение обязано откатиться!)
        await conn.execute("BEGIN IMMEDIATE")
        await conn.execute(f"UPDATE {probe} SET coins=coins-4000 WHERE user_id=1")
        await conn.execute(f"INSERT INTO {probe}(user_id, coins) VALUES(?, ?)", (2, 9999))
        await conn.rollback()

        async with conn.execute(f"SELECT coins FROM {probe} WHERE user_id=1") as cur:
            r_after = await cur.fetchone()
        async with conn.execute(f"SELECT COUNT(*) AS cnt FROM {probe}") as cur:
            cnt_row = await cur.fetchone()
        rollback_ok = bool(r_after and int(r_after["coins"]) == 5000 and int(cnt_row["cnt"]) == 1)

        return {
            "ok": commit_ok and rollback_ok,
            "commit_persisted": commit_ok,
            "rollback_reverted": rollback_ok,
        }
    finally:
        try:
            await conn.execute(f"DROP TABLE IF EXISTS {probe}")
        except Exception:
            pass
        await conn.close()


def _table_digest_sqlite(local_conn: sqlite3.Connection, table: str, cols: list[str]) -> tuple[int, str]:
    if not cols:
        return 0, hashlib.sha256(b"").hexdigest()
    col_sql = ",".join(_qident(c) for c in cols)
    h = hashlib.sha256()
    count = 0
    for row in local_conn.execute(f"SELECT {col_sql} FROM {_qident(table)} ORDER BY {col_sql}"):
        payload = json.dumps([_normalize_val(v) for v in row], ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        h.update(payload.encode("utf-8") + b"\n")
        count += 1
    return count, h.hexdigest()


async def _table_digest_turso(remote_conn: TursoCompatConnection, table: str, cols: list[str]) -> tuple[int, str]:
    if not cols:
        return 0, hashlib.sha256(b"").hexdigest()
    col_sql = ",".join(_qident(c) for c in cols)
    h = hashlib.sha256()
    count = 0
    offset = 0
    while True:
        async with remote_conn.execute(
            f"SELECT {col_sql} FROM {_qident(table)} ORDER BY {col_sql} LIMIT 500 OFFSET ?",
            (offset,),
        ) as cur:
            batch = await cur.fetchall()
        if not batch:
            break
        for row in batch:
            vals = [_normalize_val(row[c]) for c in cols]
            payload = json.dumps(vals, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            h.update(payload.encode("utf-8") + b"\n")
            count += 1
        if len(batch) < 500:
            break
        offset += 500
    return count, h.hexdigest()


async def migrate_sqlite_to_turso(
    sqlite_path: str | None = None,
    url: str | None = None,
    token: str | None = None,
    backup_dir: str | None = None,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """3. Реальная миграция из локальной SQLite в Turso с резервной копией и SHA-256 проверкой."""
    src_path = Path(sqlite_path or config.DB_PATH).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Локальная БД не найдена: {src_path}")

    bdir = Path(backup_dir or os.path.join(os.path.dirname(str(src_path)) or ".", "backups")).resolve()
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snap_path = bdir / f"pre_turso_migration_{stamp}.db"

    with sqlite3.connect(str(src_path)) as src_live, sqlite3.connect(str(snap_path)) as snap_conn:
        src_live.backup(snap_conn)

    with sqlite3.connect(str(snap_path)) as check_conn:
        integrity = check_conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Целостность локальной SQLite нарушена: {integrity}")

    remote = await TursoCompatConnection.connect(url=url, token=token)
    try:
        async with remote.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_litestream_%'"
        ) as cur:
            existing_tables = [str(r["name"]) for r in await cur.fetchall()]

        if existing_tables and not allow_overwrite:
            raise RuntimeError(
                f"В целевой базе Turso уже есть таблицы ({len(existing_tables)} шт.). "
                "Используйте пустую базу или включите режим перезаписи."
            )

        if existing_tables and allow_overwrite:
            await remote.execute("BEGIN IMMEDIATE")
            try:
                for t in existing_tables:
                    await remote.execute(f"DROP TABLE IF EXISTS {_qident(t)}")
                await remote.commit()
            except Exception:
                await remote.rollback()
                raise

        with sqlite3.connect(str(snap_path)) as local:
            tables = local.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
            ).fetchall()
            indexes = local.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
            ).fetchall()

            await remote.execute("BEGIN IMMEDIATE")
            try:
                for t_name, t_sql in tables:
                    if t_sql:
                        await remote.execute(t_sql)

                total_rows = 0
                table_cols: dict[str, list[str]] = {}
                for t_name, _ in tables:
                    cols = [r[1] for r in local.execute(f"PRAGMA table_info({_qident(t_name)})").fetchall()]
                    table_cols[t_name] = cols
                    if not cols:
                        continue
                    col_list = ",".join(_qident(c) for c in cols)
                    placeholders = ",".join("?" for _ in cols)
                    ins_sql = f"INSERT INTO {_qident(t_name)} ({col_list}) VALUES ({placeholders})"
                    cur_rows = local.execute(f"SELECT {col_list} FROM {_qident(t_name)}")
                    while True:
                        chunk = cur_rows.fetchmany(250)
                        if not chunk:
                            break
                        for row in chunk:
                            await remote.execute(ins_sql, row)
                            total_rows += 1

                for _, idx_sql in indexes:
                    if idx_sql:
                        await remote.execute(idx_sql)

                await remote.commit()
            except Exception:
                await remote.rollback()
                raise

            # Строгая потабличная верификация SHA-256 + rowcount
            mismatches: list[str] = []
            for t_name, cols in table_cols.items():
                l_cnt, l_hash = _table_digest_sqlite(local, t_name, cols)
                r_cnt, r_hash = await _table_digest_turso(remote, t_name, cols)
                if l_cnt != r_cnt or l_hash != r_hash:
                    mismatches.append(f"{t_name}: local({l_cnt}) != turso({r_cnt})")

        if mismatches:
            raise RuntimeError("Несовпадение контрольных сумм после миграции: " + "; ".join(mismatches))

        return {
            "ok": True,
            "backup_path": str(snap_path),
            "tables_migrated": len(tables),
            "rows_migrated": total_rows,
            "indexes_migrated": len(indexes),
        }
    finally:
        await remote.close()


def _collect_sqlite_metrics(conn: sqlite3.Connection) -> dict[str, Any]:
    def has_tbl(name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None

    def scalar(sql: str, params=()) -> int:
        r = conn.execute(sql, params).fetchone()
        return int(r[0] or 0) if r and r[0] is not None else 0

    m: dict[str, Any] = {
        "users_count": scalar("SELECT COUNT(*) FROM users") if has_tbl("users") else 0,
        "rub_balance_sum": scalar("SELECT COALESCE(SUM(balance),0) FROM users") if has_tbl("users") else 0,
        "profiles_count": scalar("SELECT COUNT(*) FROM profiles") if has_tbl("profiles") else 0,
        "coins_sum": scalar("SELECT COALESCE(SUM(coins),0) FROM profiles") if has_tbl("profiles") else 0,
        "gems_sum": scalar("SELECT COALESCE(SUM(gems),0) FROM aurelian_wallets") if has_tbl("aurelian_wallets") else 0,
        "vip_users_count": scalar("SELECT COUNT(*) FROM profiles WHERE vip_until>0") if has_tbl("profiles") else 0,
        "vip_until_checksum": scalar("SELECT COALESCE(SUM(vip_until),0) FROM profiles WHERE vip_until>0") if has_tbl("profiles") else 0,
        "vip_orders_completed": scalar("SELECT COUNT(*) FROM vip_orders WHERE status='completed'") if has_tbl("vip_orders") else 0,
        "businesses_count": scalar("SELECT COUNT(*) FROM businesses") if has_tbl("businesses") else 0,
        "businesses_levels_sum": scalar("SELECT COALESCE(SUM(level),0) FROM businesses") if has_tbl("businesses") else 0,
        "houses_count": scalar("SELECT COUNT(*) FROM owned_houses") if has_tbl("owned_houses") else 0,
        "cars_count": scalar("SELECT COUNT(*) FROM owned_cars") if has_tbl("owned_cars") else 0,
        "case_items_sum": scalar("SELECT COALESCE(SUM(qty),0) FROM case_items") if has_tbl("case_items") else 0,
        "marketplace_active": scalar("SELECT COUNT(*) FROM marketplace WHERE status='active'") if has_tbl("marketplace") else 0,
        "payments_approved_count": scalar("SELECT COUNT(*) FROM payments WHERE status='approved'") if has_tbl("payments") else 0,
        "payments_approved_rub": scalar("SELECT COALESCE(SUM(price_rub),0) FROM payments WHERE status='approved'") if has_tbl("payments") else 0,
        "payments_pending_count": scalar("SELECT COUNT(*) FROM payments WHERE status='pending'") if has_tbl("payments") else 0,
    }
    return m


async def _collect_turso_metrics(conn: TursoCompatConnection) -> dict[str, Any]:
    async def has_tbl(name: str) -> bool:
        async with conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)) as cur:
            return (await cur.fetchone()) is not None

    async def scalar(sql: str, params=()) -> int:
        async with conn.execute(sql, params) as cur:
            r = await cur.fetchone()
        return int(r[0] or 0) if r and r[0] is not None else 0

    m: dict[str, Any] = {
        "users_count": await scalar("SELECT COUNT(*) FROM users") if await has_tbl("users") else 0,
        "rub_balance_sum": await scalar("SELECT COALESCE(SUM(balance),0) FROM users") if await has_tbl("users") else 0,
        "profiles_count": await scalar("SELECT COUNT(*) FROM profiles") if await has_tbl("profiles") else 0,
        "coins_sum": await scalar("SELECT COALESCE(SUM(coins),0) FROM profiles") if await has_tbl("profiles") else 0,
        "gems_sum": await scalar("SELECT COALESCE(SUM(gems),0) FROM aurelian_wallets") if await has_tbl("aurelian_wallets") else 0,
        "vip_users_count": await scalar("SELECT COUNT(*) FROM profiles WHERE vip_until>0") if await has_tbl("profiles") else 0,
        "vip_until_checksum": await scalar("SELECT COALESCE(SUM(vip_until),0) FROM profiles WHERE vip_until>0") if await has_tbl("profiles") else 0,
        "vip_orders_completed": await scalar("SELECT COUNT(*) FROM vip_orders WHERE status='completed'") if await has_tbl("vip_orders") else 0,
        "businesses_count": await scalar("SELECT COUNT(*) FROM businesses") if await has_tbl("businesses") else 0,
        "businesses_levels_sum": await scalar("SELECT COALESCE(SUM(level),0) FROM businesses") if await has_tbl("businesses") else 0,
        "houses_count": await scalar("SELECT COUNT(*) FROM owned_houses") if await has_tbl("owned_houses") else 0,
        "cars_count": await scalar("SELECT COUNT(*) FROM owned_cars") if await has_tbl("owned_cars") else 0,
        "case_items_sum": await scalar("SELECT COALESCE(SUM(qty),0) FROM case_items") if await has_tbl("case_items") else 0,
        "marketplace_active": await scalar("SELECT COUNT(*) FROM marketplace WHERE status='active'") if await has_tbl("marketplace") else 0,
        "payments_approved_count": await scalar("SELECT COUNT(*) FROM payments WHERE status='approved'") if await has_tbl("payments") else 0,
        "payments_approved_rub": await scalar("SELECT COALESCE(SUM(price_rub),0) FROM payments WHERE status='approved'") if await has_tbl("payments") else 0,
        "payments_pending_count": await scalar("SELECT COUNT(*) FROM payments WHERE status='pending'") if await has_tbl("payments") else 0,
    }
    return m


async def reconcile_balances_assets_vip_payments(
    sqlite_path: str | None = None,
    url: str | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """4. Детальная сверка балансов, имущества, VIP-сроков и платежей между SQLite и Turso."""
    src_path = Path(sqlite_path or config.DB_PATH).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"SQLite БД не найдена: {src_path}")

    with sqlite3.connect(str(src_path)) as local:
        sqlite_metrics = _collect_sqlite_metrics(local)

    remote = await TursoCompatConnection.connect(url=url, token=token)
    try:
        turso_metrics = await _collect_turso_metrics(remote)
    finally:
        await remote.close()

    diffs: dict[str, dict[str, int]] = {}
    for k, lval in sqlite_metrics.items():
        rval = turso_metrics.get(k, 0)
        if lval != rval:
            diffs[k] = {"sqlite": lval, "turso": rval}

    return {
        "ok": len(diffs) == 0,
        "sqlite": sqlite_metrics,
        "turso": turso_metrics,
        "differences": diffs,
    }


async def safe_switch_to_turso(
    db_instance,
    url: str | None = None,
    token: str | None = None,
    env_path: str | None = None,
    auto_migrate_if_empty: bool = True,
) -> dict[str, Any]:
    """6. Безопасное переключение работающего бота на Turso после всех проверок и сверки."""
    eff_url = normalize_turso_url(url if url is not None else os.getenv("TURSO_DATABASE_URL", ""))
    eff_tok = (token if token is not None else os.getenv("TURSO_AUTH_TOKEN", "")).strip()

    conn_check = await check_turso_connection(eff_url, eff_tok)
    if not conn_check["ok"]:
        raise RuntimeError("Подключение к Turso не прошло проверку")

    compat_check = await check_turso_sql_compatibility(eff_url, eff_tok)
    if not compat_check["ok"]:
        raise RuntimeError(f"SQL-совместимость Turso не пройдена: {compat_check}")

    tx_check = await check_turso_transactions(eff_url, eff_tok)
    if not tx_check["ok"]:
        raise RuntimeError(f"Транзакции Turso не прошли проверку: {tx_check}")

    # Применяем WAL checkpoint в локальной БД перед сверкой
    if getattr(db_instance, "conn", None) is not None:
        try:
            await db_instance.conn.commit()
            await db_instance.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass

    # Проверяем, пуста ли база Turso; если пуста и разрешено — мигрируем автоматически
    remote_probe = await TursoCompatConnection.connect(eff_url, eff_tok)
    try:
        async with remote_probe.execute(
            "SELECT COUNT(*) AS cnt FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ) as cur:
            tbl_cnt = int((await cur.fetchone())["cnt"])
    finally:
        await remote_probe.close()

    migration_info = None
    if tbl_cnt == 0 and auto_migrate_if_empty and os.path.isfile(config.DB_PATH):
        migration_info = await migrate_sqlite_to_turso(config.DB_PATH, eff_url, eff_tok)

    if os.path.isfile(config.DB_PATH):
        rec = await reconcile_balances_assets_vip_payments(config.DB_PATH, eff_url, eff_tok)
        if not rec["ok"]:
            raise RuntimeError(f"Сверка данных не сошлась, переключение отменено: {rec['differences']}")
    else:
        rec = {"ok": True, "differences": {}}

    # Создаём страховочный бэкап перед переключением
    bdir = Path(os.path.dirname(config.DB_PATH) or ".") / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    safety_backup = bdir / f"before_turso_switch_{int(time.time())}.db"
    if getattr(db_instance, "conn", None) is not None and os.path.isfile(config.DB_PATH):
        await db_instance.backup_to(str(safety_backup))

    os.environ["DATABASE_BACKEND"] = "turso"
    os.environ["TURSO_DATABASE_URL"] = eff_url
    if eff_tok:
        os.environ["TURSO_AUTH_TOKEN"] = eff_tok

    if env_path:
        updates = {"DATABASE_BACKEND": "turso", "TURSO_DATABASE_URL": eff_url}
        if eff_tok:
            updates["TURSO_AUTH_TOKEN"] = eff_tok
        _update_env_file(Path(env_path), updates)

    old_conn = getattr(db_instance, "conn", None)
    if old_conn is not None:
        await old_conn.close()
    await db_instance.init()
    from aurelian_core import init_all_aurelian_extensions
    await init_all_aurelian_extensions()

    return {
        "ok": True,
        "backend": "turso",
        "safety_backup": str(safety_backup),
        "migration": migration_info,
        "reconciliation_ok": rec["ok"],
    }


async def restore_sqlite_from_backup(
    db_instance,
    backup_path: str,
    target_db_path: str | None = None,
    env_path: str | None = None,
) -> dict[str, Any]:
    """7. Проверенный откат / горячее восстановление из локального .db или .db.gz бэкапа."""
    src = Path(backup_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Файл резервной копии не найден: {src}")

    dst = Path(target_db_path or config.DB_PATH).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = dst.with_name(f"{dst.name}.restore_tmp_{int(time.time() * 1000)}")

    if src.suffix.lower() == ".gz" or src.name.lower().endswith(".db.gz"):
        with gzip.open(src, "rb") as gz_in, open(tmp_file, "wb") as f_out:
            shutil.copyfileobj(gz_in, f_out)
    else:
        shutil.copy2(src, tmp_file)

    # Проверяем целостность распакованного бэкапа ДО замены рабочей базы!
    with sqlite3.connect(str(tmp_file)) as check_con:
        res = check_con.execute("PRAGMA integrity_check").fetchone()[0]
        if res != "ok":
            tmp_file.unlink(missing_ok=True)
            raise RuntimeError(f"Файл бэкапа повреждён (integrity_check={res}), восстановление отменено!")
        metrics_expected = _collect_sqlite_metrics(check_con)

    # Закрываем текущее соединение и сохраняем копию текущей базы
    old_conn = getattr(db_instance, "conn", None)
    bdir = dst.parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    preserved = bdir / f"before_restore_{int(time.time())}.db"

    if old_conn is not None:
        try:
            await db_instance.backup_to(str(preserved))
        except Exception:
            if dst.exists():
                shutil.copy2(dst, preserved)
        await old_conn.close()
        db_instance.conn = None
    elif dst.exists():
        shutil.copy2(dst, preserved)

    # Убираем старые WAL/SHM, чтобы они не перезаписали восстановленную БД
    for suffix in ("-wal", "-shm"):
        side = Path(str(dst) + suffix)
        if side.exists():
            side.replace(Path(str(preserved) + suffix))

    tmp_file.replace(dst)
    config.DB_PATH = str(dst)
    os.environ["DATABASE_BACKEND"] = "sqlite"
    if env_path:
        _update_env_file(Path(env_path), {"DATABASE_BACKEND": "sqlite"})

    await db_instance.init()
    from final_systems import init_final_systems
    from complete_systems import init_complete
    from clan_expansion import init_clan_expansion
    from aurelian_core import init_all_aurelian_extensions
    await init_final_systems()
    await init_complete()
    await init_clan_expansion()
    await init_all_aurelian_extensions()

    # Пост-проверка после подключения
    async with db_instance.conn.execute("SELECT COUNT(*) FROM users") as cur:
        live_users = int((await cur.fetchone())[0])

    return {
        "ok": True,
        "restored_from": str(src),
        "preserved_previous": str(preserved),
        "users_count": live_users,
        "metrics": metrics_expected,
    }
