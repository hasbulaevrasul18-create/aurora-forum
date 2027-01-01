import time
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramConflictError
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from aiohttp import web

import casino_stats
import config
import levels
import luck
from db import db
from handlers_admin import router as admin_router
from handlers_apps import router as apps_router
from handlers_botmute import router as botmute_router
from handlers_casino import router as casino_router
from handlers_cases import router as cases_router
from handlers_economy import router as economy_router
from handlers_complaints import router as complaints_router
from handlers_dossier import router as dossier_router
from handlers_extra import router as extra_router, weektop_loop
from handlers_exam import router as exam_router
from handlers_fun import router as fun_router
from handlers_games import router as games_router
from handlers_luck import router as luck_router
from handlers_mod import router as mod_router
from handlers_people import router as people_router
from handlers_rating import router as rating_router
from handlers_staff import router as staff_router
from handlers_support import chat_janitor, router as support_router
from handlers_tourney import router as tourney_router, tourney_loop
from handlers_user import router as user_router
from handlers_wallet import router as wallet_router
from handlers_world import router as world_router
from handlers_sales import router as sales_router
from handlers_vip import router as vip_router
from handlers_expansion import router as expansion_router
from final_systems import router as final_router, init_final_systems
from complete_systems import router as complete_router, init_complete, CompleteModerationMiddleware
from jobs import backup_loop, install_log_hook, promo_watcher, term_watcher
from middlewares import Tracker
from payments import spawn
from clan_expansion import router as clan_expansion_router, init_clan_expansion
from backup_admin import router as backup_admin_router
from admin_control_center import router as admin_control_router
from aurelian_core import init_all_aurelian_extensions
from aurelian_launcher import router as aurelian_launcher_router, register_http_routes
from aurelian_economy import router as aurelian_economy_router, get_catalogs
from aurelian_vip_donate import router as aurelian_vip_donate_router
from aurelian_clans_wars import router as aurelian_clans_wars_router, clan_war_watcher_loop
from aurelian_pass_tourney import router as aurelian_pass_tourney_router
from aurelian_admin_hub import router as aurelian_admin_hub_router

# ───────── v18 «Центр чатов»: реестр чатов, рассылки, защита, каналы, Turso ─────────
import anon_channel
import broadcast_center
import chat_power
import chat_registry
import guard_pro
import db_fix_v18
import schema_v18
import schema_v19
import money_v19
import guard_plus_v19
import broadcast_plus_v19
import games_v19
import util_v19
import ai_admin
import ai_chat
import schema_v20
import turso_connect

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("aurelian")


async def healthcheck(request: web.Request) -> web.Response:
    return web.Response(text="OK", status=200)


async def ai_probe(request: web.Request) -> web.Response:
    """Служебная проверка ИИ-провайдеров с самого сервера: /ai_probe?token=...
    Доступ только по токену (env AI_PROBE_TOKEN или OWNER_ID). Ничего не меняет."""
    import os as _os
    need = _os.getenv("AI_PROBE_TOKEN") or str(config.OWNER_ID)
    if request.query.get("token") != need:
        raise web.HTTPForbidden(text="forbidden")
    try:
        rows = await ai_chat.probe_providers(request.query.get("q", ""),
                                            request.query.get("mood", ""))
    except Exception as exc:  # noqa: BLE001 — диагностика не должна ронять сервер
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    ok = [r for r in rows if r["ok"]]
    return web.json_response({"ok": True, "alive": len(ok), "total": len(rows), "rows": rows})


async def ai_models(request: web.Request) -> web.Response:
    """Какие модели отдают провайдеры: /ai_models?token=... (только чтение)."""
    import os as _os
    need = _os.getenv("AI_PROBE_TOKEN") or str(config.OWNER_ID)
    if request.query.get("token") != need:
        raise web.HTTPForbidden(text="forbidden")
    try:
        rows = await ai_chat.list_provider_models()
    except Exception as exc:  # noqa: BLE001
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response({"ok": True, "providers": rows})


def build_web_app() -> web.Application:
    """Единое aiohttp-приложение: портал, Launcher API и healthcheck."""
    app = web.Application()
    register_http_routes(app)
    app.router.add_get("/health", healthcheck)
    app.router.add_get("/healthz", healthcheck)
    app.router.add_get("/ai_probe", ai_probe)
    app.router.add_get("/ai_models", ai_models)
    return app


async def start_http_server(app: web.Application | None = None) -> web.AppRunner:
    app = app if app is not None else build_web_app()
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("HTTP-сервер Aurelian RP (Портал + API лаунчера) запущен на порту %s", port)
    return runner


COMMANDS = [

    BotCommand(command="start", description="Запуск / меню"),

    BotCommand(command="help", description="Все команды"),

    BotCommand(command="me", description="Профиль в чате"),

    BotCommand(command="nick", description="Указать игровой ник 🎮"),

    BotCommand(command="complaint", description="Жалоба на админа 🚨"),

    BotCommand(command="daily", description="Ежедневный бонус 🎁"),

    BotCommand(command="slots", description="Слоты 🎰"),

    BotCommand(command="coin", description="Монетка 🪙"),

    BotCommand(command="duel", description="Дуэль ⚔️"),

    BotCommand(command="games", description="Все игры 🎮"),

    BotCommand(command="mines", description="Сапёр 💣"),

    BotCommand(command="crash", description="Ракета 🚀"),

    BotCommand(command="wheel", description="Колесо удачи 🎡"),

    BotCommand(command="scratch", description="Скретч-карта 🎟"),

    BotCommand(command="darts", description="Дартс 🎯"),

    BotCommand(command="basket", description="Баскетбол 🏀"),

    BotCommand(command="football", description="Футбол ⚽"),

    BotCommand(command="bowling", description="Боулинг 🎳"),

    BotCommand(command="twodice", description="Два кубика 🎲"),

    BotCommand(command="blackjack", description="Блэкджек 🃏"),

    BotCommand(command="tower", description="Башня 🗼"),

    BotCommand(command="roulette", description="Рулетка 🎰"),

    BotCommand(command="hilo", description="Хай-Лоу 🃏"),

    BotCommand(command="chest", description="Ежедневный сундук 🎁"),

    BotCommand(command="fish", description="Рыбалка 🎣"),

    BotCommand(command="dig", description="Шахта ⛏"),

    BotCommand(command="cases", description="Кейсы 📦"),

    BotCommand(command="level", description="Мой уровень ⭐"),

    BotCommand(command="collection", description="Коллекция предметов 🏺"),

    BotCommand(command="weektop", description="Топ казино за неделю 🏆"),

    BotCommand(command="tourney", description="Турнир в чате ⚔️"),

    BotCommand(command="jackpots", description="Большие выигрыши 🔔"),

    BotCommand(command="transfer", description="Перевод монет / ₽ 💸"),

    BotCommand(command="marry", description="Предложить брак 💍"),

    BotCommand(command="top", description="Топ чата 🏆"),

    BotCommand(command="rich", description="Топ богачей 💰"),

    BotCommand(command="business", description="Бизнесы, дома и машины 🏙"),

    BotCommand(command="house", description="Мои дома 🏠"),

    BotCommand(command="cars", description="Мой гараж 🚗"),

    BotCommand(command="work", description="Работа 💼"),

    BotCommand(command="crime", description="Преступление 🕶"),

    BotCommand(command="rob", description="Ограбить игрока 🥷"),

    BotCommand(command="race", description="Гонка 🚘"),

    BotCommand(command="trade", description="Обмен монетами 🤝"),

    BotCommand(command="clan", description="Кланы 👑"),

    BotCommand(command="luxury", description="Роскошь 💎"),

    BotCommand(command="tasks", description="Задания 📜"),

    BotCommand(command="achievements", description="Достижения 🏅"),

    BotCommand(command="season", description="Сезон 🌟"),

    BotCommand(command="events", description="Игровые события 🎉"),

    BotCommand(command="event_claim", description="Забрать награду события 🎁"),

    BotCommand(command="guard", description="Настройки защиты чата 🛡"),

    BotCommand(command="event_create", description="Создать событие (владелец)"),

    BotCommand(command="security_report", description="Отчёт защиты (владелец)"),

    BotCommand(command="aurelian_health", description="Диагностика базы (владелец)"),

    BotCommand(command="tradeasset", description="Обмен домами и машинами 🤝"),

    BotCommand(command="market", description="Торговая площадка 🏷"),

    BotCommand(command="tradeoffer", description="Защищённая сделка 🤝"),

    BotCommand(command="seasonpass", description="Сезонный пропуск 🌟"),

    BotCommand(command="goals", description="Личные цели 🎯"),


    BotCommand(command="clan_apply", description="Заявка в клан"),

    BotCommand(command="clan_apps", description="Заявки клана"),

    BotCommand(command="clan_withdraw", description="Снять из казны"),

    BotCommand(command="clan_upgrade", description="Улучшить клан"),

    BotCommand(command="clan_salary", description="Настроить зарплаты пяти рангов"),

    BotCommand(command="clan_payroll", description="Выплатить зарплаты клана"),

    BotCommand(command="clan_role", description="Назначить ранг участнику"),

    BotCommand(command="clan_war", description="Вызвать клан на войну"),

    BotCommand(command="clan_wars", description="Войны клана"),

    BotCommand(command="clan_territory", description="Захватить территорию"),

    BotCommand(command="clan_shop", description="Магазин клана"),

    BotCommand(command="clan_buy", description="Купить улучшение клана"),

    BotCommand(command="clan_history", description="История клана"),

    BotCommand(command="clan_quest_create", description="Создать клановое задание"),

    BotCommand(command="clan_quests", description="Задания клана"),

    BotCommand(command="clan_quest_do", description="Внести вклад в задание"),

    BotCommand(command="clan_war_accept", description="Принять вызов клана"),

    BotCommand(command="clan_war_score", description="Засчитать очко войны"),

    BotCommand(command="clan_war_finish", description="Завершить войну"),

    BotCommand(command="backup_settings", description="Настройки резервных копий"),

    BotCommand(command="adminplus", description="Расширенный центр управления (владелец)"),


    BotCommand(command="donate", description="Донат 💎"),

    BotCommand(command="vip", description="AURELIAN VIP 👑"),

    BotCommand(command="empire", description="Империя: бизнесы, дома, авто 🏙"),

    BotCommand(command="marketplace", description="Маркетплейс с тюнингом 🏪"),

    BotCommand(command="deals", description="P2P-сделки игроков 🤝"),

    BotCommand(command="clans", description="Кланы (5 рангов) и войны 👑"),

    BotCommand(command="pass100", description="Season Pass 1–100 и квесты 🌟"),

    BotCommand(command="bracket", description="Турнирная сетка и события 🏆"),

    BotCommand(command="hub", description="Центр управления Aurelian 🎛"),

    # /launcher_admin убран из меню (лимит 100, доступен через /hub), сама команда работает

    BotCommand(command="apply", description="Подать заявку на лидера / админа 📝"),

    BotCommand(command="balance", description="Баланс и пополнение 💳"),

    BotCommand(command="promo", description="Ввести промокод 🎟"),

    BotCommand(command="ref", description="Пригласить друга 👥"),

    BotCommand(command="support", description="Поддержка 🆘"),

    BotCommand(command="chat", description="Чат с админом 💬"),

    BotCommand(command="roles", description="Роли в чате 🎭"),

    # v20: ИИ-собеседник (показываем вместо двух дублей клана — команды /claninfo и /clanpanel работают)
    BotCommand(command="ai", description="ИИ-собеседник: режим и персона 🤖"),

    BotCommand(command="aiask", description="Спросить ИИ напрямую 💬"),

    BotCommand(command="mood", description="Режим доброты: добрый/средний/хардкор 😇🙂💀"),
]
# ⚠️ Telegram принимает максимум 100 команд в setMyCommands.
# При 101+ бот падает с TelegramBadRequest: BOT_COMMANDS_TOO_MUCH.
# Все команды при этом продолжают работать — просто не все видны в меню «/».
if len(COMMANDS) > 100:  # не роняем бота: лишние просто не показываем в меню
    logging.getLogger("aurelian.main").warning(
        "Команд %s > 100 — в меню попали первые 100", len(COMMANDS))
    COMMANDS = COMMANDS[:100]


async def main():
    config.validate()

    # ───────── 1. СНАЧАЛА открываем порт ─────────
    # Проверка запуска на Layero ждёт ответа платформы 30 секунд. Полная
    # инициализация (138 таблиц + каталоги) на 0.25 vCPU может не уложиться,
    # поэтому порт поднимаем ПЕРВЫМ, а тяжёлое — после. До готовности
    # отвечаем 503, дальше — обычная работа.
    app = build_web_app()

    # ── Webhook-роут регистрируем ЗАРАНЕЕ: после runner.setup() приложение
    #    «замораживается» и add_route падает с Cannot modify frozen list.
    public_url = os.getenv("WEBHOOK_URL", "").strip().rstrip("/")
    use_webhook = bool(public_url) and os.getenv("USE_POLLING", "0").strip().lower() not in ("1", "true", "yes")
    wh_secret = os.getenv("WEBHOOK_SECRET", "").strip() or None
    wh_path = os.getenv("WEBHOOK_PATH", "/telegram/webhook").strip() or "/telegram/webhook"
    if not wh_path.startswith("/"):
        wh_path = "/" + wh_path

    # Обработчик webhook цепляем к приложению ДО setup(): aiohttp замораживает
    # роутер после запуска. Диспетчер создаём здесь же — роутеры в него добавятся
    # позже (aiohttp-хендлер обращается к dp в момент запроса, а не сейчас).
    from aiogram import Dispatcher as _DP

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = _DP(storage=MemoryStorage())
    if use_webhook:
        from aiogram.webhook.aiohttp_server import SimpleRequestHandler

        SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=wh_secret).register(app, path=wh_path)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    log.info("Порт %s открыт — Layero видит приложение", port)

    # ───────── 2. Теперь инициализация ─────────
    # v18: подключение с ретраями, нормализацией URL и понятными ошибками (Turso/SQLite)
    try:  # v20: ИИ должен знать @username бота
        _me = await bot.get_me()
        ai_chat.set_bot_username(_me.username or "")
    except Exception as _exc:  # noqa: BLE001
        log.debug("getMe для ИИ не удался: %s", _exc)

    # v28: база может «залипнуть» на медленном Turso — не даём этому держать бота мёртвым
    _db_timeout = int(os.getenv("DB_BOOT_TIMEOUT", "150"))
    _t0 = time.time()
    try:
        backend_now = await asyncio.wait_for(turso_connect.ensure_ready(db), timeout=_db_timeout)
    except asyncio.TimeoutError:
        log.error("База не ответила за %s c — продолжаю запуск, работаем на том, что есть", _db_timeout)
        try:
            backend_now = await asyncio.wait_for(db.init(), timeout=60)
        except Exception as _exc:  # noqa: BLE001
            log.error("Повторная инициализация базы не удалась: %s", _exc)
            backend_now = "unknown"
    log.info("База готова за %.1f c (бэкенд: %s)", time.time() - _t0, backend_now)
    log.info("Активный бэкенд базы: %s", backend_now)
    # v18: новые таблицы (реестр чатов, рассылки, защита, каналы) — только CREATE IF NOT EXISTS
    try:
        await asyncio.wait_for(schema_v18.ensure_schema_v18(), timeout=180)
    except asyncio.TimeoutError:
        log.error("Схема v18 не успела за 180 c — иду дальше, чтобы бот поднялся")
    # v18.2: безопасное создание пользователей + лечение users.seq_id.
    # Без этого новый человек, написавший боту, падал в middleware и не получал ответа.
    db_fix_v18.install(db)
    await db_fix_v18.heal(db)
    # v19: таблицы «пакета идей» (приоритет, реклама, заявки, репутация, квесты, снимки)
    await schema_v19.ensure_schema_v19()
    # v20: таблицы ИИ-собеседника (настройки чатов, память диалога, расход)
    await schema_v20.ensure_schema_v20()
    await init_final_systems()
    await init_complete()
    await init_clan_expansion()
    await init_all_aurelian_extensions()
    await get_catalogs()
    # v18: инициализация новых подсистем (ничего не перезаписывает)
    await chat_registry.init_chat_registry(bot)
    await guard_pro.init_guard_pro()
    await broadcast_center.init_broadcast_center()
    await anon_channel.init_anon_channel(bot)
    await luck.load()  # 🍀 настройки удачи из базы в память
    refunded = await db.refund_active("crash")  # ракета не переживает перезапуск — возвращаем ставки
    if refunded:
        log.info("Возвращены ставки незавершённых игр «Ракета»: %s", refunded)
    log.info("Инициализация завершена")

    # bot и dp уже созданы выше (нужны для webhook-роута до заморозки приложения)
    # v18: защита чатов + реестр чатов (регистрируются первыми — успевают удалить мусор)
    dp.message.middleware(guard_pro.GuardProMiddleware())
    dp.message.middleware(chat_registry.ChatRegistryMiddleware())
    dp.channel_post.middleware(chat_registry.ChatRegistryMiddleware())
    dp.callback_query.middleware(chat_registry.ChatRegistryMiddleware())
    dp.my_chat_member.middleware(chat_registry.MembershipMiddleware())
    dp.chat_member.middleware(chat_registry.MembershipMiddleware())
    dp.message.middleware(Tracker())
    dp.message.middleware(CompleteModerationMiddleware())
    # v19: тихий час + умный антиспам + счётчик квестов
    dp.message.middleware(guard_plus_v19.GuardPlusMiddleware())
    dp.message.middleware(games_v19.QuestMiddleware())
    dp.callback_query.middleware(Tracker())

    # порядок важен: fun — последним (там текстовые триггеры)
    dp.include_router(support_router)  # первым: reply на тикеты и состояния поддержки
    dp.include_router(chat_registry.router)   # 🛰 реестр чатов: /chats, /chatinfo
    dp.include_router(guard_pro.router)       # 🛡 защита на кнопках: /shield, .guard, капча, рейд-щит
    dp.include_router(anon_channel.router)    # 📣 каналы и анонимные посты: /post, /channels, .as
    dp.include_router(broadcast_center.router)  # 📢 рабочая рассылка по всем чатам: /broadcast
    dp.include_router(aurelian_launcher_router)     # 📱 управление лаунчером Aurelian
    dp.include_router(aurelian_admin_hub_router)    # 🎛 единый центр управления + бэкапы + Turso
    dp.include_router(aurelian_economy_router)      # 🏙 расширенная экономика + маркет + P2P
    dp.include_router(aurelian_vip_donate_router)   # 👑 VIP 7/30/90 + наборы + кристаллы + кейсы v2
    dp.include_router(aurelian_clans_wars_router)   # ⚔️ кланы (ровно 5 рангов) + авто-войны
    dp.include_router(aurelian_pass_tourney_router) # 🌟 Season Pass 1–100 + турнирная сетка
    dp.include_router(user_router)
    dp.include_router(vip_router)     # 👑 VIP: монеты, СБП и CryptoBot
    dp.include_router(expansion_router)  # 🛡 события, обмен активами, отчёт безопасности
    dp.include_router(final_router)      # 🏁 финальное расширение: торговля, каталоги, сезоны, цели
    dp.include_router(complete_router)    # 🧩 полные системы: выдача, trade, moderation, каталоги, кланы
    dp.include_router(clan_expansion_router)  # 👑 заявки, пять рангов, зарплаты, войны и территории
    dp.include_router(backup_admin_router)    # 💾 настраиваемые резервные копии
    dp.include_router(wallet_router)  # баланс, пополнение, промокоды, рефералы
    dp.include_router(exam_router)    # экзамен перед анкетой (раньше apps: у него свои состояния)
    dp.include_router(apps_router)    # анкеты на лидера / админа
    dp.include_router(dossier_router) # 🗂 полное досье кандидата
    dp.include_router(rating_router)  # ⭐ оценка админов игроками
    dp.include_router(people_router)  # список людей, карточка, личные сообщения
    dp.include_router(staff_router)   # состав: админы / лидеры, снятие, награда 15к
    dp.include_router(botmute_router) # муты в боте
    dp.include_router(complaints_router)  # жалобы на админов
    dp.include_router(admin_router)
    dp.include_router(admin_control_router)
    dp.include_router(sales_router)   # 🏷 скидки и акции
    dp.include_router(luck_router)    # 🍀 /luck — удача в играх (только владелец)
    dp.include_router(mod_router)
    dp.include_router(games_router)
    dp.include_router(casino_router)  # 🃏 блэкджек, 🗼 башня, 🎰 рулетка, 🃏 хай-лоу
    dp.include_router(extra_router)   # 🎁 сундук, 🎣 рыбалка, ⛏ шахта, 🏆 топ недели, 🔔 jackpot-лента
    dp.include_router(cases_router)   # 📦 кейсы, ⭐ уровни, 🏺 коллекция, 🎫 билеты
    dp.include_router(economy_router)  # 🏙 бизнесы, дома и машины
    dp.include_router(tourney_router) # ⚔️ турниры в чате
    dp.include_router(chat_power.router)  # 🧰 .mute/.spam/.purge/.ro и фишки чата
    dp.include_router(fun_router)
    dp.include_router(world_router)
    # ─── v19 «пакет идей» ───
    dp.include_router(money_v19.router)            # ⚡ приоритет, 🤝 реклама, 📌 закреп, 🎛 темы
    dp.include_router(guard_plus_v19.router)        # 🚪 заявки, 🚨 антифрод, 🌙 тихий час, 🧠 антиспам, ⭐ репутация
    dp.include_router(broadcast_plus_v19.router)    # 🕒 отложка, 🎯 сегменты, 📣 авто-репост, 📊 статистика
    dp.include_router(games_v19.router)             # 🎡 колесо с джекпотом, 🗓 квесты, ⚔️ дуэли, 📦 кейсы
    dp.include_router(util_v19.router)              # 🩺 статус, 📸 снимки, 👋 приветствия, 🔎 inline, 🚩 жалобы
    # ВАЖНО: последним — роутер с «ловящим всё» обработчиком ответов на заявки
    dp.include_router(guard_plus_v19.router_last)
    # 🤖 v20: ИИ-собеседник — ПОСЛЕДНИМ, ловит обычные сообщения и отвечает
    dp.include_router(ai_admin.router)   # ⚙️ центр управления ИИ (кнопки, только владелец)
    dp.include_router(ai_chat.router)
    dp.include_router(ai_chat.router_any)

    # setMyCommands: Telegram принимает ≤100 команд. Ошибку НЕ считаем фатальной —
    # команды всё равно работают, а падение здесь не даёт открыть порт.
    OWNER_COMMANDS = [
        BotCommand(command="broadcast", description="📢 Центр рассылок"),
        BotCommand(command="chats", description="🛰 Реестр чатов"),
        BotCommand(command="chatinfo", description="🛰 Инфо о текущем чате"),
        BotCommand(command="shield", description="🛡 Защита чата (кнопки)"),
        BotCommand(command="mod", description="🧰 Мод-панель"),
        BotCommand(command="modhelp", description="🧰 Все команды чата"),
        BotCommand(command="post", description="📣 Пост в канал"),
        BotCommand(command="channels", description="📣 Мои каналы"),
        BotCommand(command="alias", description="🕶 Анонимный псевдоним"),
        BotCommand(command="purge", description="🧹 Очистить сообщения"),
        BotCommand(command="wipe", description="🧹 Удалять всё, что пишет человек"),
        BotCommand(command="spam", description="📣 Спам N сообщений"),
        BotCommand(command="slow", description="🐢 Медленный режим"),
        BotCommand(command="ro", description="🔒 Только чтение"),
        BotCommand(command="rw", description="🔓 Открыть чат"),
        BotCommand(command="ai", description="🤖 ИИ-собеседник: режим и персона"),
        BotCommand(command="aiask", description="💬 Спросить ИИ напрямую"),
        BotCommand(command="aistats", description="📊 Статистика ИИ"),
        BotCommand(command="aiadmin", description="⚙️ Центр управления ИИ (кнопки)"),
        BotCommand(command="ailimit", description="🎫 Дневной лимит ИИ (выдать)"),
        BotCommand(command="aigrant", description="🎁 Начислить ИИ-запросы чату"),
        BotCommand(command="aibuy", description="💳 Купить пакет ИИ-запросов"),
        BotCommand(command="aiprovider", description="🔌 Подключение провайдера ИИ"),
    ]
    try:
        from aiogram.types import BotCommandScopeChat
        await bot.set_my_commands(OWNER_COMMANDS, scope=BotCommandScopeChat(chat_id=config.OWNER_ID))
        log.info("Меню владельца: %s команд v18", len(OWNER_COMMANDS))
    except Exception as exc:  # noqa: BLE001
        log.debug("Меню владельца не обновилось: %s", exc)

    try:
        await bot.set_my_commands(COMMANDS[:100])
        log.info("Меню команд зарегистрировано (%s шт.)", len(COMMANDS[:100]))
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось обновить меню команд (%s) — команды работают и без него", exc)

    try:
        me = await bot.get_me()
    except Exception as exc:  # noqa: BLE001
        log.error("Не удалось получить данные бота у Telegram: %s", exc)
        log.error("Проверь BOT_TOKEN в .env — возможно, он неверный или отозван")
        raise

    spawn(chat_janitor(bot))  # автозакрытие неактивных чатов
    casino_stats.install(bot) # jackpot-лента и недельный топ шлют сообщения через бота
    levels.install(bot)       # ⭐ уведомления «новый уровень!» в личку
    install_log_hook(bot)     # лог решений в закрытый чат (если задан LOG_CHAT_ID)
    spawn(term_watcher(bot))  # уведомления о выходе срока отстоя
    spawn(promo_watcher(bot)) # бонус-коды: введён ли в игре → удалить из fake_promo, уведомить покупателя
    spawn(backup_loop(bot))   # ежедневный бэкап базы владельцу
    spawn(weektop_loop(bot))  # в понедельник выдаёт призы топа казино за прошлую неделю
    spawn(tourney_loop(bot))  # турниры: закрытие регистрации в срок, розыгрыш, возврат взносов при сбоях
    spawn(clan_war_watcher_loop())  # клановые войны: авто-расчёт итогов, территорий и наград по таймеру
    spawn(chat_registry.registry_watcher(bot))  # реестр: проверка прав бота в чатах каждые 6 часов
    spawn(anon_channel.scheduler_loop(bot))     # отложенные посты в каналы
    spawn(broadcast_center.resume_pending(bot))  # докатка незавершённых рассылок
    spawn(turso_connect.turso_health_loop(db))   # пинг базы (Turso/SQLite)
    # v19: отложенные рассылки, просроченные заявки, ежедневный снимок базы
    spawn(broadcast_plus_v19.scheduler_loop(bot))
    spawn(guard_plus_v19.gate_cleanup_loop(bot))
    spawn(util_v19.snapshot_loop(bot))
    allowed_updates = dp.resolve_used_update_types()

    # ───────── Режим работы: webhook (хостинг) или polling (VPS) ─────────
    if use_webhook:
        full_url = public_url + wh_path
        secret, path = wh_secret, wh_path
        try:
            await bot.set_webhook(full_url, allowed_updates=allowed_updates,
                                  secret_token=secret, drop_pending_updates=True)
            log.info("Webhook зарегистрирован в Telegram: %s", full_url)
        except Exception as exc:  # noqa: BLE001
            log.error("Не удалось зарегистрировать webhook (%s).", exc)
            log.error("Проверь, что WEBHOOK_URL — это https-адрес Layero и токен верный.")
            raise
        log.info("Бот @%s запущен в режиме WEBHOOK: %s (порт %s)", me.username, full_url, port)
        try:
            await asyncio.Event().wait()      # держим aiohttp-сервер живым
        finally:
            await runner.cleanup()
            await bot.session.close()
            await db.conn.close()
        return

    # polling: локальный запуск / VPS / платформа без усыпления
    try:
        # v18.3: на «спящих» хостингах (Render Free) сообщения, пришедшие во время сна,
        # раньше выбрасывались. Теперь это настраивается: DROP_PENDING_UPDATES=0 —
        # разобрать накопившееся после простоя. По умолчанию поведение прежнее (1).
        _drop = os.getenv("DROP_PENDING_UPDATES", "1").strip().lower() in ("1", "true", "yes")
        await bot.delete_webhook(drop_pending_updates=_drop)
        log.info("Накопленные апдейты при старте: %s", "отбрасываются" if _drop else "обрабатываются")
    except Exception as exc:  # noqa: BLE001
        log.warning("deleteWebhook не удался (%s) — продолжаю в polling", exc)
    http_runner = runner
    log.info("Бот @%s запущен в режиме POLLING!", me.username)
    asyncio.create_task(_poll_watchdog(bot))
    try:
        await dp.start_polling(bot, allowed_updates=allowed_updates)
    finally:
        await http_runner.cleanup()
        await bot.session.close()
        await db.conn.close()


async def _poll_watchdog(bot: Bot) -> None:
    """v28: если поллинг «залип» (сеть, Render, Telegram) — сами перезапускаем его.

    Раз в 90 секунд пробуем getUpdates коротким запросом: 200 — связь есть,
    409 Conflict — поллинг живой (это норма), любая ошибка сети подряд 3 раза — рестарт.
    """
    fails = 0
    while True:
        await asyncio.sleep(90)
        try:
            ok = await bot.get_updates(offset=-1, timeout=0, limit=1)
            fails = 0
            log.debug("Сторож: связь с Telegram есть (%s апдейтов)", len(ok))
        except TelegramConflictError:
            fails = 0  # 409 = наш же поллинг работает, всё в порядке
        except Exception as exc:  # noqa: BLE001
            fails += 1
            log.warning("Сторож: Telegram не ответил (%s/3): %s", fails, exc)
            if fails >= 3:
                log.error("Сторож: поллинг похоже встал — выхожу, чтобы Render поднял процесс заново")
                os._exit(3)  # noqa: SLF001


if __name__ == "__main__":
    asyncio.run(main())
