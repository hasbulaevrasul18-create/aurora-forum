"""Управление Android-лаунчером Aurelian RP из Inline-админки бота + HTTP API.

Маршруты (раздаются встроенным веб-сервером бота на aurelian.layero.app):
- GET /api/launcher и GET /launcher.json — живой конфиг для Aurelian_Launcher.apk
- GET /api/server-status — UDP-статус SAMP сервера 188.127.241.8:7777
- GET /download/Aurelian_Launcher.apk — скачивание актуального APK
- GET / — официальный веб-портал и интерактивное превью лаунчера Aurelian RP
- GET /preview — оригинальное живое демо лаунчера (preview.html)
- GET /assets/<file> — ассеты веб-превью (bg.png, logo.png, ...)
- POST /api/demo/toggle-emergency | add-news | delete-news — демо-ручки превью
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message
from aiohttp import web

import config
from aurelian_core import kv_get, kv_set
from db import db
from utils import esc

router = Router(name="aurelian_launcher")

_SAMP_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


class LauncherAdminFSM(StatesGroup):
    emergency_text = State()
    promo_input = State()
    links_input = State()
    news_title = State()
    news_summary = State()


def _is_launcher_admin(uid: int) -> bool:
    return int(uid) == int(config.OWNER_ID)


async def _can_manage_launcher(uid: int) -> bool:
    if int(uid) == int(config.OWNER_ID):
        return True
    try:
        lvl = await db.admin_level(int(uid))
        return int(lvl or 0) >= 5
    except Exception:
        return False


def _query_samp_sync(host: str, port: int, timeout: float = 1.8) -> dict[str, Any]:
    parts = [int(x) for x in host.split(".")]
    packet = (
        b"SAMP"
        + bytes(parts)
        + struct.pack("<H", int(port))
        + b"i"
    )
    t0 = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (host, port))
        data, _ = sock.recvfrom(2048)
        ping_ms = max(1, int((time.perf_counter() - t0) * 1000))
        if len(data) < 11 or data[:4] != b"SAMP":
            return {"online": False, "players": 0, "max_players": 500, "ping_ms": -1, "hostname": "Aurelian RP"}
        idx = 11
        passworded = data[idx]
        players = struct.unpack_from("<H", data, idx + 1)[0]
        max_players = struct.unpack_from("<H", data, idx + 3)[0]
        idx += 5
        hlen = struct.unpack_from("<I", data, idx)[0]
        idx += 4
        hostname = data[idx:idx + hlen].decode("cp1251", errors="replace")
        return {
            "online": True,
            "players": int(players),
            "max_players": int(max_players or 500),
            "ping_ms": ping_ms,
            "passworded": bool(passworded),
            "hostname": hostname or "Aurelian RolePlay",
        }
    except Exception:
        return {"online": False, "players": 0, "max_players": 500, "ping_ms": -1, "hostname": "Aurelian RolePlay"}
    finally:
        sock.close()


async def query_samp_server() -> dict[str, Any]:
    now = time.time()
    if _SAMP_CACHE["data"] is not None and (now - _SAMP_CACHE["ts"]) < 10.0:
        return _SAMP_CACHE["data"]
    cfg = await get_launcher_settings()
    host = str(cfg.get("server_ip") or config.SERVER_HOST)
    port = int(cfg.get("server_port") or config.SERVER_PORT)
    try:
        data = await asyncio.to_thread(_query_samp_sync, host, port)
    except Exception:
        data = {"online": False, "players": 0, "max_players": 500, "ping_ms": -1, "hostname": "Aurelian RolePlay"}
    data["ip"] = host
    data["port"] = port
    _SAMP_CACHE["ts"] = now
    _SAMP_CACHE["data"] = data
    return data


async def get_launcher_settings() -> dict[str, Any]:
    defaults = {
        "project": "Aurelian RP",
        "emergency_update": False,
        "emergency_title": "ТРЕБУЕТСЯ ОБНОВЛЕНИЕ ЛАУНЧЕРА",
        "emergency_message": "Обновите лаунчер в Телеграмме @AurelianRP",
        "emergency_telegram": config.OFFICIAL_TG_URL,
        "min_version_code": 1,
        "latest_version_name": "2.0",
        "server_name": "Aurelian RolePlay | Сервер #1",
        "server_ip": config.SERVER_HOST,
        "server_port": config.SERVER_PORT,
        "telegram_url": config.OFFICIAL_TG_URL,
        "vk_url": config.OFFICIAL_VK_URL,
        "site_url": config.OFFICIAL_SITE_URL,
        # восстановлено из оригинального bot.py (links.donate / links.forum / links.rules):
        "donate_url": config.OFFICIAL_TG_URL,
        "forum_url": config.OFFICIAL_TG_URL,
        "rules_url": config.OFFICIAL_SITE_URL,
        "promo_code": "#AURELIAN",
        "promo_reward": "Стартовый капитал, VIP-бонус и кристаллы!",
    }
    saved = await kv_get("launcher_settings")
    if isinstance(saved, dict):
        defaults.update(saved)
    return defaults


async def save_launcher_settings(updates: dict[str, Any]) -> dict[str, Any]:
    cur = await get_launcher_settings()
    cur.update(updates)
    await kv_set("launcher_settings", cur)
    # GitHub-синхронизация (восстановлена из оригинального bot.py): если включена —
    # после каждого сохранения выгружаем свежий launcher.json в репозиторий.
    if _github_sync_config().get("enabled"):
        try:
            await sync_launcher_to_github()
        except Exception:
            pass
    return cur


async def list_launcher_news(active_only: bool = True) -> list[dict[str, Any]]:
    where = "WHERE active=1" if active_only else ""
    async with db.conn.execute(
        f"SELECT id, tag, title, summary, date_label, pinned, active, created_at "
        f"FROM launcher_news {where} ORDER BY pinned DESC, id DESC LIMIT 25"
    ) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def build_launcher_api_payload() -> dict[str, Any]:
    cfg = await get_launcher_settings()
    news_rows = await list_launcher_news(active_only=True)
    samp = await query_samp_server()
    news_out = [
        {
            "id": int(n["id"]),
            "tag": ("📌 " + n["tag"]) if int(n["pinned"]) else n["tag"],
            "title": n["title"],
            "summary": n["summary"],
            # совместимость со старым preview.html и старыми сборками APK:
            "text": n["summary"],
            "body": n["summary"],
            "date": n["date_label"],
            "date_label": n["date_label"],
            "url": cfg["telegram_url"],
        }
        for n in news_rows
    ]
    return {
        "project": cfg["project"],
        "project_name": cfg["project"],
        "emergency_update": bool(cfg["emergency_update"]),
        "emergency_title": cfg["emergency_title"],
        "emergency_message": cfg["emergency_message"],
        "emergency_telegram": cfg["emergency_telegram"],
        # совместимость с оригинальным bot.py / preview.html / AurelianConfig.java:
        "emergency_url": cfg["emergency_telegram"],
        "min_version_code": int(cfg["min_version_code"]),
        "latest_version_name": str(cfg["latest_version_name"]),
        "server": {
            "name": cfg["server_name"],
            "ip": cfg["server_ip"],
            "port": int(cfg["server_port"]),
            "online": bool(samp["online"]),
            "players": int(samp["players"]),
            "max_players": int(samp["max_players"]),
            "ping_ms": int(samp["ping_ms"]),
        },
        "server_name": cfg["server_name"],
        "server_host": cfg["server_ip"],
        "server_port": int(cfg["server_port"]),
        "online": int(samp["players"]) if samp["online"] else -1,
        "max_players": int(samp["max_players"]),
        "links": {
            "telegram": cfg["telegram_url"],
            "telegram_handle": "@AurelianRP",
            "telegram_tag": "@AurelianRP",
            "vk": cfg["vk_url"],
            "vk_tag": "@AurelianRP",
            "site": cfg["site_url"],
            "website": cfg["site_url"],
            "rules": cfg.get("rules_url", cfg["site_url"]),
            "donate": cfg.get("donate_url", cfg["telegram_url"]),
            "forum": cfg.get("forum_url", cfg["telegram_url"]),
        },
        "telegram_url": cfg["telegram_url"],
        "telegram_handle": "@AurelianRP",
        "vk_url": cfg["vk_url"],
        "site_url": cfg["site_url"],
        "rules_url": cfg.get("rules_url", cfg["site_url"]),
        "donate_url": cfg.get("donate_url", cfg["telegram_url"]),
        "forum_url": cfg.get("forum_url", cfg["telegram_url"]),
        "promo": {
            "code": cfg["promo_code"],
            "reward": cfg["promo_reward"],
            "text": cfg["promo_reward"],
        },
        "promo_code": cfg["promo_code"],
        "promo_text": cfg["promo_reward"],
        "promo_desc": cfg["promo_reward"],
        "news": news_out,
    }


def _launcher_menu_kb(cfg: dict[str, Any]) -> Kb:
    em_on = bool(cfg.get("emergency_update"))
    em_btn = (
        "🔴 Экстренное обновление: ВКЛ (выключить)"
        if em_on else
        "🟢 Экстренное обновление: ВЫКЛ (включить)"
    )
    return Kb(inline_keyboard=[
        [Btn(text=em_btn, callback_data="lnch:emerg:toggle")],
        [Btn(text="✏️ Изменить текст уведомления", callback_data="lnch:emerg:msg")],
        [
            Btn(text="📰 Новости лаунчера", callback_data="lnch:news:list"),
            Btn(text="➕ Добавить новость", callback_data="lnch:news:add"),
        ],
        [
            Btn(text="🎁 Промокод на главной", callback_data="lnch:promo"),
            Btn(text="🔗 Ссылки и IP сервера", callback_data="lnch:links"),
        ],
        [Btn(text="📡 Проверить SAMP 188.127.241.8:7777", callback_data="lnch:ping")],
        [
            Btn(text="🎛 Центр управления", callback_data="hub:home"),
            Btn(text="◀️ Админ-панель", callback_data="admin:panel"),
        ],
    ])


async def _render_launcher_menu_text() -> tuple[str, Kb]:
    cfg = await get_launcher_settings()
    news = await list_launcher_news(active_only=True)
    samp = await query_samp_server()
    em_state = "🚨 <b>АКТИВНО — ИГРА ЗАБЛОКИРОВАНА ДО ОБНОВЛЕНИЯ</b>" if cfg["emergency_update"] else "✅ <b>Штатный режим (выключено)</b>"
    srv_state = (
        f"🟢 Онлайн: <b>{samp['players']} / {samp['max_players']}</b> ({samp['ping_ms']} мс)"
        if samp["online"] else
        "🟠 Нет UDP-ответа (в лаунчере покажется статус подключения)"
    )
    text = (
        "📱 <b>Управление лаунчером Aurelian RP</b>\n\n"
        f"• Режим обновления: {em_state}\n"
        f"• Сообщение при блокировке: <i>{esc(cfg['emergency_message'])}</i>\n"
        f"• Кнопка перехода: {esc(cfg['emergency_telegram'])}\n\n"
        f"🎮 <b>Сервер:</b> <code>{esc(cfg['server_ip'])}:{cfg['server_port']}</code>\n"
        f"📡 {srv_state}\n"
        f"🎁 <b>Промокод в лаунчере:</b> <code>{esc(cfg['promo_code'])}</code> — {esc(cfg['promo_reward'])}\n"
        f"📰 <b>Активных новостей:</b> {len(news)}\n"
        f"🌐 <b>API лаунчера:</b> <code>{esc(cfg['site_url'])}/api/launcher</code>"
    )
    return text, _launcher_menu_kb(cfg)


@router.message(Command("launcher_admin"))
async def cmd_launcher_admin(message: Message, state: FSMContext):
    if not await _can_manage_launcher(message.from_user.id):
        return await message.answer("⛔ Доступ только для владельца / ГА.")
    await state.clear()
    text, kb = await _render_launcher_menu_text()
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "lnch:menu")
async def cb_launcher_menu(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    text, kb = await _render_launcher_menu_text()
    try:
        await cq.message.edit_text(text, reply_markup=kb)
    except Exception:
        await cq.message.answer(text, reply_markup=kb)
    await cq.answer()


@router.callback_query(F.data == "lnch:emerg:toggle")
async def cb_emergency_toggle(cq: CallbackQuery):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    cfg = await get_launcher_settings()
    new_val = not bool(cfg.get("emergency_update"))
    await save_launcher_settings({"emergency_update": new_val})
    text, kb = await _render_launcher_menu_text()
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer(
        "🚨 Экстренное обновление ВКЛЮЧЕНО! Все игроки увидят плашку @AurelianRP."
        if new_val else
        "✅ Экстренное обновление ВЫКЛЮЧЕНО.",
        show_alert=True,
    )


@router.callback_query(F.data == "lnch:emerg:msg")
async def cb_emergency_msg_prompt(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(LauncherAdminFSM.emergency_text)
    kb = Kb(inline_keyboard=[
        [Btn(text="🔄 Сбросить на стандартный (@AurelianRP)", callback_data="lnch:emerg:reset")],
        [Btn(text="◀️ Назад", callback_data="lnch:menu")],
    ])
    await cq.message.edit_text(
        "✏️ <b>Текст экстренного уведомления в лаунчере</b>\n\n"
        "Отправьте новый текст одним сообщением.\n"
        "По умолчанию: <code>Обновите лаунчер в Телеграмме @AurelianRP</code>",
        reply_markup=kb,
    )
    await cq.answer()


@router.callback_query(F.data == "lnch:emerg:reset")
async def cb_emergency_reset(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    await save_launcher_settings({
        "emergency_message": "Обновите лаунчер в Телеграмме @AurelianRP",
        "emergency_telegram": "https://t.me/AurelianRP",
    })
    text, kb = await _render_launcher_menu_text()
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer("Стандартный текст восстановлен")


@router.message(LauncherAdminFSM.emergency_text)
async def msg_emergency_text(message: Message, state: FSMContext):
    if not await _can_manage_launcher(message.from_user.id):
        return
    val = (message.text or "").strip()
    if len(val) < 4:
        return await message.answer("Введите осмысленный текст уведомления (минимум 4 символа).")
    await state.clear()
    await save_launcher_settings({"emergency_message": val[:300]})
    text, kb = await _render_launcher_menu_text()
    await message.answer("✅ Текст экстренного уведомления обновлён!\n\n" + text, reply_markup=kb)


@router.callback_query(F.data == "lnch:promo")
async def cb_promo_prompt(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.set_state(LauncherAdminFSM.promo_input)
    await cq.message.edit_text(
        "🎁 <b>Промокод на главном экране лаунчера</b>\n\n"
        "Отправьте в формате: <code>#КОД | Описание бонуса</code>\n"
        "Пример: <code>#AURELIAN | 50 000$ + VIP 3 дня на старте!</code>",
        reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="lnch:menu")]]),
    )
    await cq.answer()


@router.message(LauncherAdminFSM.promo_input)
async def msg_promo_save(message: Message, state: FSMContext):
    if not await _can_manage_launcher(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if "|" in raw:
        code, reward = [x.strip() for x in raw.split("|", 1)]
    else:
        code, reward = raw.strip(), "Бонус при вводе на сервере и в @AurelianRP"
    await state.clear()
    await save_launcher_settings({"promo_code": code[:32], "promo_reward": reward[:160]})
    text, kb = await _render_launcher_menu_text()
    await message.answer("✅ Промокод лаунчера обновлён!\n\n" + text, reply_markup=kb)


@router.callback_query(F.data == "lnch:links")
async def cb_links_view(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    cfg = await get_launcher_settings()
    await state.set_state(LauncherAdminFSM.links_input)
    await cq.message.edit_text(
        "🔗 <b>Официальные ссылки и сервер лаунчера</b>\n\n"
        f"• Telegram: <code>{esc(cfg['telegram_url'])}</code>\n"
        f"• VK: <code>{esc(cfg['vk_url'])}</code>\n"
        f"• Сайт / Хост: <code>{esc(cfg['site_url'])}</code>\n"
        f"• Донат: <code>{esc(cfg.get('donate_url', ''))}</code>\n"
        f"• Форум: <code>{esc(cfg.get('forum_url', ''))}</code>\n"
        f"• Правила: <code>{esc(cfg.get('rules_url', ''))}</code>\n"
        f"• SAMP Сервер: <code>{esc(cfg['server_ip'])}:{cfg['server_port']}</code>\n\n"
        "Чтобы изменить, отправьте строку формата:\n"
        "<code>tg=https://t.me/AurelianRP vk=https://vk.com/AurelianRP site=https://aurelian.layero.app</code>\n"
        "<code>donate=https://t.me/AurelianRP forum=https://t.me/AurelianRP rules=https://aurelian.layero.app ip=188.127.241.8:7777</code>",
        reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Назад", callback_data="lnch:menu")]]),
    )
    await cq.answer()


@router.message(LauncherAdminFSM.links_input)
async def msg_links_save(message: Message, state: FSMContext):
    if not await _can_manage_launcher(message.from_user.id):
        return
    updates: dict[str, Any] = {}
    for token_part in (message.text or "").split():
        if "=" not in token_part:
            continue
        k, v = token_part.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "tg":
            updates["telegram_url"] = v
            updates["emergency_telegram"] = v
        elif k == "vk":
            updates["vk_url"] = v
        elif k == "site":
            updates["site_url"] = v
        elif k == "donate":
            updates["donate_url"] = v
        elif k == "forum":
            updates["forum_url"] = v
        elif k == "rules":
            updates["rules_url"] = v
        elif k == "ip" and ":" in v:
            ip_s, port_s = v.split(":", 1)
            updates["server_ip"] = ip_s
            try:
                updates["server_port"] = int(port_s)
            except ValueError:
                pass
    await state.clear()
    if updates:
        await save_launcher_settings(updates)
        _SAMP_CACHE["ts"] = 0.0
    text, kb = await _render_launcher_menu_text()
    await message.answer("✅ Параметры обновлены!\n\n" + text, reply_markup=kb)


@router.callback_query(F.data == "lnch:ping")
async def cb_ping_samp(cq: CallbackQuery):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    _SAMP_CACHE["ts"] = 0.0
    text, kb = await _render_launcher_menu_text()
    try:
        await cq.message.edit_text(text, reply_markup=kb)
    except Exception:
        pass
    samp = _SAMP_CACHE["data"] or {}
    if samp.get("online"):
        await cq.answer(f"🟢 Онлайн: {samp['players']}/{samp['max_players']} ({samp['ping_ms']} мс)", show_alert=True)
    else:
        await cq.answer(f"🟠 UDP {samp.get('ip')}:{samp.get('port')} сейчас не отвечает", show_alert=True)


@router.callback_query(F.data == "lnch:news:list")
async def cb_news_list(cq: CallbackQuery):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    rows = await list_launcher_news(active_only=False)
    lines = ["📰 <b>Новости лаунчера Aurelian RP</b>\n"]
    kb_rows = []
    for n in rows[:12]:
        pin = "📌 " if int(n["pinned"]) else ""
        act = "✅" if int(n["active"]) else "🚫"
        lines.append(f"{act} <b>#{n['id']}</b> {pin}[{esc(n['tag'])}] <b>{esc(n['title'])}</b> ({esc(n['date_label'])})")
        kb_rows.append([
            Btn(text=f"📌 #{n['id']}", callback_data=f"lnch:news:pin:{n['id']}"),
            Btn(text=f"{'Скрыть' if int(n['active']) else 'Показать'} #{n['id']}", callback_data=f"lnch:news:tog:{n['id']}"),
            Btn(text=f"🗑 #{n['id']}", callback_data=f"lnch:news:del:{n['id']}"),
        ])
    kb_rows.append([Btn(text="➕ Добавить новость", callback_data="lnch:news:add")])
    kb_rows.append([Btn(text="◀️ К лаунчеру", callback_data="lnch:menu")])
    await cq.message.edit_text("\n".join(lines), reply_markup=Kb(inline_keyboard=kb_rows))
    await cq.answer()


@router.callback_query(F.data == "lnch:news:add")
async def cb_news_add_tag(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    await state.clear()
    kb = Kb(inline_keyboard=[
        [
            Btn(text="🔥 ОБНОВЛЕНИЕ", callback_data="lnch:news:tag:ОБНОВЛЕНИЕ"),
            Btn(text="📰 НОВОСТЬ", callback_data="lnch:news:tag:НОВОСТЬ"),
        ],
        [
            Btn(text="🎁 АКЦИЯ", callback_data="lnch:news:tag:АКЦИЯ"),
            Btn(text="⚠️ ВАЖНО", callback_data="lnch:news:tag:ВАЖНО"),
        ],
        [Btn(text="◀️ Отмена", callback_data="lnch:news:list")],
    ])
    await cq.message.edit_text("🏷 <b>Выберите рубрику новой новости для лаунчера:</b>", reply_markup=kb)
    await cq.answer()


@router.callback_query(F.data.startswith("lnch:news:tag:"))
async def cb_news_tag_chosen(cq: CallbackQuery, state: FSMContext):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    tag = cq.data.split(":", 3)[3]
    await state.update_data(news_tag=tag)
    await state.set_state(LauncherAdminFSM.news_title)
    await cq.message.edit_text(
        f"🏷 Рубрика: <b>{esc(tag)}</b>\n\nОтправьте <b>заголовок</b> новости:",
        reply_markup=Kb(inline_keyboard=[[Btn(text="◀️ Отмена", callback_data="lnch:news:list")]]),
    )
    await cq.answer()


@router.message(LauncherAdminFSM.news_title)
async def msg_news_title(message: Message, state: FSMContext):
    if not await _can_manage_launcher(message.from_user.id):
        return
    title = (message.text or "").strip()
    if len(title) < 3:
        return await message.answer("Заголовок слишком короткий.")
    await state.update_data(news_title=title[:120])
    await state.set_state(LauncherAdminFSM.news_summary)
    await message.answer("📝 Теперь отправьте <b>текст (описание)</b> новости для вкладки «Новости» лаунчера:")


@router.message(LauncherAdminFSM.news_summary)
async def msg_news_summary(message: Message, state: FSMContext):
    if not await _can_manage_launcher(message.from_user.id):
        return
    summary = (message.text or "").strip()
    if len(summary) < 5:
        return await message.answer("Описание слишком короткое.")
    data = await state.get_data()
    await state.clear()
    tag = data.get("news_tag", "НОВОСТЬ")
    title = data.get("news_title", "Новость Aurelian RP")
    dlabel = dt.datetime.now().strftime("%d.%m.%Y")
    await db.conn.execute(
        "INSERT INTO launcher_news(tag, title, summary, date_label, pinned, active, created_at) "
        "VALUES(?, ?, ?, ?, 0, 1, ?)",
        (tag, title, summary[:800], dlabel, int(time.time())),
    )
    await db.conn.commit()
    text, kb = await _render_launcher_menu_text()
    await message.answer("✅ Новость опубликована и уже отображается в Android-лаунчере!\n\n" + text, reply_markup=kb)


@router.callback_query(F.data.startswith("lnch:news:pin:"))
async def cb_news_pin(cq: CallbackQuery):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    nid = int(cq.data.rsplit(":", 1)[1])
    await db.conn.execute("UPDATE launcher_news SET pinned = CASE WHEN pinned=1 THEN 0 ELSE 1 END WHERE id=?", (nid,))
    await db.conn.commit()
    await cb_news_list(cq)


@router.callback_query(F.data.startswith("lnch:news:tog:"))
async def cb_news_toggle(cq: CallbackQuery):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    nid = int(cq.data.rsplit(":", 1)[1])
    await db.conn.execute("UPDATE launcher_news SET active = CASE WHEN active=1 THEN 0 ELSE 1 END WHERE id=?", (nid,))
    await db.conn.commit()
    await cb_news_list(cq)


@router.callback_query(F.data.startswith("lnch:news:del:"))
async def cb_news_delete(cq: CallbackQuery):
    if not await _can_manage_launcher(cq.from_user.id):
        return await cq.answer("⛔ Нет доступа", show_alert=True)
    nid = int(cq.data.rsplit(":", 1)[1])
    await db.conn.execute("DELETE FROM launcher_news WHERE id=?", (nid,))
    await db.conn.commit()
    await cb_news_list(cq)


# ───────────────────── HTTP API + Веб-портал aurelian.layero.app ─────────────────────

def _cors_headers() -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "Cache-Control": "no-store",
    }


async def http_api_launcher(request: web.Request) -> web.Response:
    payload = await build_launcher_api_payload()
    return web.json_response(payload, headers=_cors_headers())


async def http_api_server_status(request: web.Request) -> web.Response:
    samp = await query_samp_server()
    return web.json_response(samp, headers=_cors_headers())


async def http_download_apk(request: web.Request) -> web.StreamResponse:
    candidates = [
        Path(__file__).parent / "Aurelian_Launcher.apk",
        Path("/home/user/Aurelian_Launcher.apk"),
    ]
    for p in candidates:
        if p.is_file():
            return web.FileResponse(
                path=p,
                headers={"Content-Disposition": 'attachment; filename="Aurelian_Launcher.apk"'},
            )
    return web.Response(status=404, text="APK file not placed on server yet. Download via @AurelianRP.")


PORTAL_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Aurelian RP — Официальный Лаунчер и Сервер</title>
<style>
  :root {
    --bg:#070B16; --card:#10192D; --card2:#15223C; --gold:#F5B82E; --gold2:#D97706;
    --cyan:#38BDF8; --green:#22C55E; --red:#EF4444; --text:#F8FAFC; --muted:#94A3B8;
  }
  * { box-sizing:border-box; margin:0; padding:0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; }
  body { background:radial-gradient(circle at 20% 0%,#162447 0%,var(--bg) 55%); color:var(--text); min-height:100vh; }
  .wrap { max-width:1120px; margin:0 auto; padding:28px 20px 60px; }
  header { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:14px; margin-bottom:32px; }
  .brand { display:flex; align-items:center; gap:12px; }
  .crest { width:46px; height:46px; border-radius:13px; background:linear-gradient(135deg,var(--gold),var(--gold2)); display:grid; place-items:center; font-weight:900; font-size:22px; color:#0B1020; box-shadow:0 8px 24px rgba(245,184,46,.3); }
  .brand h1 { font-size:22px; letter-spacing:.6px; font-weight:900; }
  .brand span { font-size:12px; color:var(--gold); font-weight:700; letter-spacing:1.2px; text-transform:uppercase; display:block; }
  .nav-links { display:flex; gap:10px; flex-wrap:wrap; }
  .chip { padding:9px 15px; border-radius:12px; background:var(--card); border:1px solid rgba(255,255,255,.08); color:var(--text); text-decoration:none; font-size:13px; font-weight:700; transition:.18s; }
  .chip:hover { border-color:var(--gold); transform:translateY(-1px); }
  .grid { display:grid; grid-template-columns:1.15fr .85fr; gap:28px; align-items:start; }
  @media(max-width:900px){ .grid { grid-template-columns:1fr; } }
  .hero { background:linear-gradient(165deg,rgba(21,34,60,.92),rgba(12,19,35,.96)); border:1px solid rgba(245,184,46,.22); border-radius:24px; padding:30px; box-shadow:0 20px 50px rgba(0,0,0,.45); }
  .badge { display:inline-block; padding:6px 12px; border-radius:999px; background:rgba(245,184,46,.14); color:var(--gold); font-size:12px; font-weight:800; margin-bottom:14px; }
  .hero h2 { font-size:34px; line-height:1.15; margin-bottom:14px; }
  .hero p { color:var(--muted); line-height:1.6; font-size:15px; margin-bottom:22px; }
  .cta-row { display:flex; gap:12px; flex-wrap:wrap; margin-bottom:24px; }
  .btn-gold { padding:14px 22px; border-radius:14px; background:linear-gradient(135deg,var(--gold),var(--gold2)); color:#090E1A; font-weight:900; text-decoration:none; font-size:15px; box-shadow:0 10px 26px rgba(245,184,46,.3); }
  .btn-sec { padding:14px 20px; border-radius:14px; background:var(--card2); color:var(--text); border:1px solid rgba(56,189,248,.3); font-weight:800; text-decoration:none; font-size:14px; }
  .features { display:grid; grid-template-columns:repeat(2,1fr); gap:12px; }
  @media(max-width:560px){ .features { grid-template-columns:1fr; } }
  .feat { background:rgba(8,13,26,.65); border:1px solid rgba(255,255,255,.06); border-radius:14px; padding:14px; }
  .feat b { display:block; font-size:14px; margin-bottom:4px; color:var(--gold); }
  .feat span { font-size:12.5px; color:var(--muted); }
  /* Android Phone Simulator */
  .phone { background:#060A13; border:3px solid #233253; border-radius:32px; padding:16px; box-shadow:0 24px 60px rgba(0,0,0,.6); max-width:410px; margin:0 auto; width:100%; }
  .phone-top { display:flex; justify-content:space-between; align-items:center; font-size:11px; color:var(--muted); padding:0 6px 10px; }
  .em-banner { display:none; background:linear-gradient(135deg,#7F1D1D,#B91C1C); border:1px solid #F87171; border-radius:14px; padding:12px; margin-bottom:12px; }
  .em-banner b { display:block; font-size:12.5px; margin-bottom:4px; color:#FEE2E2; }
  .em-banner p { font-size:12px; color:#FFF; margin-bottom:8px; }
  .em-banner a { display:inline-block; background:#FFF; color:#991B1B; font-weight:900; font-size:11.5px; padding:6px 11px; border-radius:8px; text-decoration:none; }
  .srv-card { background:var(--card); border:1px solid rgba(245,184,46,.25); border-radius:16px; padding:14px; margin-bottom:12px; }
  .srv-head { display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:var(--green); margin-right:6px; }
  .bar { height:7px; background:#090F1D; border-radius:99px; overflow:hidden; margin:8px 0; }
  .bar > i { display:block; height:100%; width:24%; background:linear-gradient(90deg,var(--gold),var(--cyan)); }
  .nick-box { width:100%; padding:10px 12px; border-radius:11px; border:1px solid #2B3C63; background:#090F1D; color:#FFF; font-size:13px; margin-bottom:10px; }
  .play-btn { width:100%; padding:12px; border:none; border-radius:12px; background:linear-gradient(135deg,var(--gold),var(--gold2)); color:#090E1A; font-weight:900; font-size:14px; cursor:pointer; }
  .tabs { display:grid; grid-template-columns:repeat(3,1fr); gap:6px; margin-top:12px; }
  .tab { padding:8px; border-radius:10px; background:var(--card); border:1px solid transparent; color:var(--muted); font-size:12px; font-weight:700; cursor:pointer; text-align:center; }
  .tab.active { border-color:var(--gold); color:var(--gold); }
  .pane { display:none; }
  .pane.active { display:block; }
  .news-item { background:var(--card); border-radius:12px; padding:11px; margin-bottom:8px; border:1px solid rgba(255,255,255,.06); }
  .news-item small { color:var(--gold); font-weight:800; font-size:10.5px; }
  .news-item h4 { font-size:13.5px; margin:3px 0; }
  .news-item p { font-size:12px; color:var(--muted); line-height:1.45; }
  .set-row { display:flex; justify-content:space-between; align-items:center; background:var(--card); padding:10px 12px; border-radius:11px; margin-bottom:7px; font-size:12.5px; }
  .pill-ok { font-size:11px; padding:3px 8px; border-radius:99px; background:rgba(34,197,94,.16); color:var(--green); font-weight:800; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="crest">A</div>
      <div>
        <h1>AURELIAN RP</h1>
        <span>Official Mobile SAMP Ecosystem</span>
      </div>
    </div>
    <div class="nav-links">
      <a class="chip" id="topTg" href="https://t.me/AurelianRP" target="_blank">✈️ Telegram @AurelianRP</a>
      <a class="chip" id="topVk" href="https://vk.com/AurelianRP" target="_blank">💬 VK @AurelianRP</a>
      <a class="chip" href="/api/launcher" target="_blank">⚙️ Live JSON API</a>
    </div>
  </header>

  <div class="grid">
    <section class="hero">
      <div class="badge">👑 AURELIAN LAUNCHER v2.0 • БЕЗ ЧИТ-МОДУЛЕЙ</div>
      <h2>Играй на Aurelian RolePlay в 120 FPS прямо со смартфона</h2>
      <p>Полностью обновлённый Android-лаунчер Aurelian RP: автоматическая проверка кэша, прямая синхронизация с Telegram-ботом <b>@AurelianRP</b>, живые новости и полное удаление сторонних чит-лоадеров (CLEO / AML / MonetLoader).</p>
      <div class="cta-row">
        <a class="btn-gold" href="/download/Aurelian_Launcher.apk">📲 Скачать Aurelian_Launcher.apk</a>
        <a class="btn-sec" id="heroTg" href="https://t.me/AurelianRP" target="_blank">Перейти в @AurelianRP</a>
      </div>
      <div class="features">
        <div class="feat"><b>🛡 Fair-Play Защита</b><span>Удалены libCLEO, libAML, MonetLoader и заблокирован ModLoader.</span></div>
        <div class="feat"><b>⚡ Живое управление из бота</b><span>Новости, промокод и экстренное обновление меняются кнопками в /admin.</span></div>
        <div class="feat"><b>📡 Сервер 188.127.241.8:7777</b><span>Прямой UDP-мониторинг онлайна и пинга в реальном времени.</span></div>
        <div class="feat"><b>🎁 Промокод <span id="heroPromo">#AURELIAN</span></b><span id="heroPromoDesc">Стартовый капитал, VIP-бонус и кристаллы!</span></div>
      </div>
    </section>

    <aside class="phone">
      <div class="phone-top"><span>AURELIAN LAUNCHER 2.0</span><span id="simPing">UDP LIVE</span></div>
      <div class="em-banner" id="emBanner">
        <b id="emTitle">🚨 ТРЕБУЕТСЯ ОБНОВЛЕНИЕ ЛАУНЧЕРА</b>
        <p id="emMsg">Обновите лаунчер в Телеграмме @AurelianRP</p>
        <a id="emLink" href="https://t.me/AurelianRP" target="_blank">Обновить в @AurelianRP</a>
      </div>

      <div id="pane-home" class="pane active">
        <div class="srv-card">
          <div class="srv-head">
            <strong id="srvName" style="font-size:13.5px">Aurelian RolePlay | Сервер #1</strong>
            <span style="font-size:12px"><i class="dot" id="srvDot"></i><b id="srvOnline">0 / 500</b></span>
          </div>
          <div style="font-size:11.5px;color:var(--muted)">IP: <code id="srvIp">188.127.241.8:7777</code></div>
          <div class="bar"><i id="srvBar"></i></div>
          <div style="font-size:11.5px;color:var(--gold)" id="promoLine">🎁 Промокод: #AURELIAN</div>
        </div>
        <input class="nick-box" value="Aurelian_Player" placeholder="Имя_Фамилия">
        <button class="play-btn" id="simPlayBtn" onclick="simLaunch()">▶ ИГРАТЬ НА AURELIAN RP</button>
      </div>

      <div id="pane-news" class="pane"><div id="newsBox"></div></div>

      <div id="pane-settings" class="pane">
        <div class="set-row"><span>Лимит FPS</span><b>60 / 90 / 120 FPS</b></div>
        <div class="set-row"><span>Голосовой чат и счётчик FPS</span><span class="pill-ok">ДОСТУПНО</span></div>
        <div class="set-row"><span>CLEO / AML / MonetLoader</span><span class="pill-ok">УДАЛЕНО (ANTI-CHEAT)</span></div>
        <div class="set-row"><span>Проверка кэша игры</span><span class="pill-ok">АКТИВНА</span></div>
      </div>

      <div class="tabs">
        <div class="tab active" onclick="swTab('home',this)">🏠 Главная</div>
        <div class="tab" onclick="swTab('news',this)">📰 Новости</div>
        <div class="tab" onclick="swTab('settings',this)">⚙️ Настройки</div>
      </div>
    </aside>
  </div>
</div>
<script>
let launcherState = null;
function swTab(name, el){
  document.querySelectorAll('.pane').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));
  document.getElementById('pane-'+name).classList.add('active');
  el.classList.add('active');
}
function simLaunch(){
  if(launcherState && launcherState.emergency_update){
    alert(launcherState.emergency_message || 'Обновите лаунчер в Телеграмме @AurelianRP');
    window.open(launcherState.emergency_telegram || 'https://t.me/AurelianRP', '_blank');
    return;
  }
  alert('В Android APK запускается проверка кэша и вход на ' + (launcherState?.server?.ip || '188.127.241.8') + ':' + (launcherState?.server?.port || 7777));
}
async function syncLauncher(){
  try {
    const r = await fetch('/api/launcher');
    const d = await r.json();
    launcherState = d;
    document.getElementById('srvName').textContent = d.server.name;
    document.getElementById('srvIp').textContent = d.server.ip + ':' + d.server.port;
    document.getElementById('srvOnline').textContent = d.server.players + ' / ' + d.server.max_players;
    document.getElementById('srvDot').style.background = d.server.online ? '#22C55E' : '#F59E0B';
    document.getElementById('simPing').textContent = d.server.online ? (d.server.ping_ms + ' ms') : 'SAMP 0.3.7';
    const pct = Math.max(4, Math.min(100, Math.round((d.server.players / Math.max(1, d.server.max_players)) * 100)));
    document.getElementById('srvBar').style.width = pct + '%';
    document.getElementById('promoLine').textContent = '🎁 ' + d.promo.code + ' — ' + d.promo.reward;
    document.getElementById('heroPromo').textContent = d.promo.code;
    document.getElementById('heroPromoDesc').textContent = d.promo.reward;
    const em = document.getElementById('emBanner');
    if(d.emergency_update){
      em.style.display = 'block';
      document.getElementById('emTitle').textContent = '🚨 ' + d.emergency_title;
      document.getElementById('emMsg').textContent = d.emergency_message;
      document.getElementById('emLink').href = d.emergency_telegram;
      document.getElementById('simPlayBtn').textContent = '🔒 ОБНОВИТЬ В @AurelianRP';
    } else {
      em.style.display = 'none';
      document.getElementById('simPlayBtn').textContent = '▶ ИГРАТЬ НА AURELIAN RP';
    }
    const nb = document.getElementById('newsBox');
    nb.innerHTML = (d.news || []).map(n =>
      `<div class="news-item"><small>${n.tag} • ${n.date}</small><h4>${n.title}</h4><p>${n.summary}</p></div>`
    ).join('') || '<p style="color:#94A3B8;font-size:12px">Новостей пока нет</p>';
  } catch(e){}
}
syncLauncher();
setInterval(syncLauncher, 10000);
</script>
</body>
</html>
"""


async def http_portal_index(request: web.Request) -> web.Response:
    return web.Response(text=PORTAL_HTML, content_type="text/html", charset="utf-8")


# ───────────────────── Восстановлено из оригинального bot.py (Aurora RP Launcher Bot) ─────────────────────
# 1) Интерактивное демо лаунчера (preview.html) с живыми кнопками вкл/выкл экстренного
#    обновления и добавления/удаления новостей прямо из браузера.
# 2) Раздача /assets/* (bg.png, logo.png) — без неё превью оставалось бы без фона и логотипа.
# 3) GitHub-синхронизация launcher.json в репозиторий (если включена в настройках),
#    ровно как в оригинале sync_to_github_if_enabled().

_LAUNCHER_DIR = Path(__file__).resolve().parent
_ASSETS_DIR = _LAUNCHER_DIR / "assets"
_PREVIEW_HTML_PATH = _LAUNCHER_DIR / "preview.html"
_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}


def _demo_enabled() -> bool:
    """Демо-ручки превью включаются явно (LAUNCHER_DEMO_API=1), чтобы не открывать
    запись настроек в интернет случайным прохожим."""
    return str(os.getenv("LAUNCHER_DEMO_API", "0")).strip().lower() in ("1", "true", "yes", "on")


async def http_preview_page(request: web.Request) -> web.Response:
    """Оригинальное живое демо лаунчера (preview.html)."""
    if _PREVIEW_HTML_PATH.is_file():
        return web.FileResponse(path=_PREVIEW_HTML_PATH, headers={"Cache-Control": "no-store"})
    return web.Response(
        text="preview.html не найден рядом с ботом. Откройте '/' — официальный портал Aurelian RP.",
        status=404,
    )


async def http_asset(request: web.Request) -> web.StreamResponse:
    """Раздача статики превью: /assets/bg.png, /assets/logo.png, ..."""
    fname = os.path.basename(request.match_info.get("fname", ""))
    if not fname:
        raise web.HTTPNotFound()
    fpath = _ASSETS_DIR / fname
    if not fpath.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(
        path=fpath,
        headers={"Content-Type": _CONTENT_TYPES.get(fpath.suffix.lower(), "application/octet-stream")},
    )


async def _read_json_body(request: web.Request) -> dict[str, Any]:
    try:
        raw = await request.text()
        body = json.loads(raw) if raw.strip() else {}
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


async def http_demo_toggle_emergency(request: web.Request) -> web.Response:
    if not _demo_enabled():
        return web.json_response({"ok": False, "error": "Демо-API отключено (LAUNCHER_DEMO_API=1)."}, status=403)
    body = await _read_json_body(request)
    cfg = await get_launcher_settings()
    if "state" in body:
        new_val = bool(body["state"])
    else:
        new_val = not bool(cfg.get("emergency_update"))
    updates: dict[str, Any] = {"emergency_update": new_val}
    if body.get("message"):
        updates["emergency_message"] = str(body["message"]).strip()[:300]
    await save_launcher_settings(updates)
    return web.json_response({"ok": True, "data": await build_launcher_api_payload()}, headers=_cors_headers())


async def http_demo_add_news(request: web.Request) -> web.Response:
    if not _demo_enabled():
        return web.json_response({"ok": False, "error": "Демо-API отключено (LAUNCHER_DEMO_API=1)."}, status=403)
    body = await _read_json_body(request)
    title = str(body.get("title", "")).strip()
    text = str(body.get("text", body.get("summary", ""))).strip()
    tag = str(body.get("tag", "НОВОСТЬ")).strip() or "НОВОСТЬ"
    if not title or not text:
        return web.json_response({"ok": False, "error": "Заполните заголовок и текст"}, status=400)
    dlabel = dt.datetime.now().strftime("%d.%m.%Y %H:%M")
    await db.conn.execute(
        "INSERT INTO launcher_news(tag, title, summary, date_label, pinned, active, created_at) "
        "VALUES(?, ?, ?, ?, 0, 1, ?)",
        (tag[:32], title[:120], text[:800], dlabel, int(time.time())),
    )
    await db.conn.commit()
    if _github_sync_config().get("enabled"):
        await sync_launcher_to_github()
    return web.json_response({"ok": True, "data": await build_launcher_api_payload()}, headers=_cors_headers())


async def http_demo_delete_news(request: web.Request) -> web.Response:
    if not _demo_enabled():
        return web.json_response({"ok": False, "error": "Демо-API отключено (LAUNCHER_DEMO_API=1)."}, status=403)
    body = await _read_json_body(request)
    nid = str(body.get("id", "")).strip()
    if nid.isdigit():
        await db.conn.execute("DELETE FROM launcher_news WHERE id=?", (int(nid),))
        await db.conn.commit()
    else:
        await db.conn.execute("UPDATE launcher_news SET active=0 WHERE CAST(id AS TEXT)=?", (nid,))
        await db.conn.commit()
    if _github_sync_config().get("enabled"):
        await sync_launcher_to_github()
    return web.json_response({"ok": True, "data": await build_launcher_api_payload()}, headers=_cors_headers())


# ── GitHub-синхронизация launcher.json (восстановлено из оригинального bot.py) ──

def _github_sync_config() -> dict[str, Any]:
    saved = config.GITHUB_SYNC if isinstance(getattr(config, "GITHUB_SYNC", None), dict) else {}
    return {
        "enabled": bool(saved.get("enabled")) or str(os.getenv("GITHUB_SYNC_ENABLED", "0")).lower() in ("1", "true", "yes"),
        "token": saved.get("token") or os.getenv("GITHUB_SYNC_TOKEN", ""),
        "repo": saved.get("repo") or os.getenv("GITHUB_SYNC_REPO", ""),
        "branch": saved.get("branch") or os.getenv("GITHUB_SYNC_BRANCH", "main"),
        "file_path": saved.get("file_path") or os.getenv("GITHUB_SYNC_PATH", "launcher.json"),
    }


def sync_launcher_to_github_sync(payload: dict[str, Any]) -> bool:
    """Синхронная выгрузка launcher.json в GitHub (как в оригинале). Вызывать через to_thread."""
    gh = _github_sync_config()
    if not gh.get("enabled") or not gh.get("token") or not gh.get("repo"):
        return False
    try:
        repo = str(gh["repo"]).strip("/")
        branch = gh.get("branch") or "main"
        path = str(gh.get("file_path") or "launcher.json").lstrip("/")
        api_url = f"https://api.github.com/repos/{repo}/contents/{path}"
        headers = {
            "Authorization": f"Bearer {gh['token']}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "AurelianRP-Bot",
        }
        sha = None
        try:
            get_req = urllib.request.Request(f"{api_url}?ref={branch}", headers=headers)
            with urllib.request.urlopen(get_req, timeout=8) as resp:
                sha = json.loads(resp.read().decode("utf-8")).get("sha")
        except Exception:
            pass
        raw_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        put_payload: dict[str, Any] = {
            "message": "Aurelian RP Launcher update via Telegram Bot",
            "content": base64.b64encode(raw_bytes).decode("ascii"),
            "branch": branch,
        }
        if sha:
            put_payload["sha"] = sha
        put_req = urllib.request.Request(
            api_url,
            data=json.dumps(put_payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(put_req, timeout=10) as _:
            return True
    except Exception:
        return False


async def sync_launcher_to_github() -> bool:
    """Асинхронная обёртка: собирает живой payload и выгружает его в GitHub."""
    try:
        payload = await build_launcher_api_payload()
        return await asyncio.to_thread(sync_launcher_to_github_sync, payload)
    except Exception:
        return False


def register_http_routes(app: web.Application) -> None:
    app.router.add_get("/", http_portal_index)
    app.router.add_get("/api/launcher", http_api_launcher)
    app.router.add_get("/launcher.json", http_api_launcher)
    app.router.add_get("/api/server-status", http_api_server_status)
    app.router.add_get("/download/Aurelian_Launcher.apk", http_download_apk)
    # восстановлено из оригинала:
    app.router.add_get("/preview", http_preview_page)
    app.router.add_get("/preview.html", http_preview_page)
    app.router.add_get("/assets/{fname}", http_asset)
    app.router.add_post("/api/demo/toggle-emergency", http_demo_toggle_emergency)
    app.router.add_post("/api/demo/add-news", http_demo_add_news)
    app.router.add_post("/api/demo/delete-news", http_demo_delete_news)
    app.router.add_options("/api/demo/{tail:.*}", _http_options_ok)


async def _http_options_ok(request: web.Request) -> web.Response:
    return web.json_response({"ok": True}, headers=_cors_headers())
