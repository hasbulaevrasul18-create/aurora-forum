from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import config
from db import db


def main_menu_kb(user_id: int):
    rows = [
        [InlineKeyboardButton(text="👤 Профиль", callback_data="menu:profile"),
         InlineKeyboardButton(text="💳 Баланс", callback_data="menu:wallet")],
        [InlineKeyboardButton(text="🏙 Империя и Бизнес", callback_data="eco2:home"),
         InlineKeyboardButton(text="🏪 Маркетплейс", callback_data="mkt2:home")],
        [InlineKeyboardButton(text="👑 AURELIAN VIP и Наборы", callback_data="don2:home")],
        [InlineKeyboardButton(text="💎 Донат", callback_data="menu:donate"),
         InlineKeyboardButton(text="📝 Подать заявку", callback_data="app:menu")],
        [InlineKeyboardButton(text="📦 Кейсы Aurelian", callback_data="cs2:cat:all"),
         InlineKeyboardButton(text="🌟 Season Pass 100", callback_data="sp2:page:1")],
        [InlineKeyboardButton(text="👑 Кланы и Войны", callback_data="cl5:home"),
         InlineKeyboardButton(text="🏆 Турниры и События", callback_data="br2:home")],
        [InlineKeyboardButton(text="🎮 Игры и фишки", callback_data="menu:games"),
         InlineKeyboardButton(text="🏆 Топ богачей", callback_data="menu:rich")],
        [InlineKeyboardButton(text="🎁 Бонусы и заработок", callback_data="menu:extra"),
         InlineKeyboardButton(text="⭐ Уровень", callback_data="cs:lvl")],
        [InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="menu:daily"),
         InlineKeyboardButton(text="👥 Друзья", callback_data="menu:ref")],
        [InlineKeyboardButton(text="🆘 Поддержка", callback_data="support:menu"),
         InlineKeyboardButton(text="ℹ️ Помощь", callback_data="menu:help")],
        [InlineKeyboardButton(text="🎮 Сменить ник", callback_data="menu:nick"),
         InlineKeyboardButton(text="🚨 Жалоба на админа", callback_data="cmp:menu")],
        [InlineKeyboardButton(text="📱 Лаунчер Aurelian", url=config.OFFICIAL_SITE_URL),
         InlineKeyboardButton(text="✈️ TG @AurelianRP", url=config.OFFICIAL_TG_URL)],
        [InlineKeyboardButton(text=f"📢 Канал Гриши AI {config.GRISHA_CHANNEL_TAG}",
                              url=config.GRISHA_CHANNEL_URL),
         InlineKeyboardButton(text="💬 VK", url=config.OFFICIAL_VK_URL)],
    ]
    if user_id == config.OWNER_ID:
        rows.append([InlineKeyboardButton(text="🎛 Центр управления Aurelian", callback_data="hub:home")])
        rows.append([InlineKeyboardButton(text="📱 Управление Лаунчером", callback_data="lnch:menu"),
                     InlineKeyboardButton(text="🛠 Админ-панель", callback_data="admin:panel")])
        rows.append([InlineKeyboardButton(text="🧭 Расширенный центр", callback_data="ac:home")])
        # v18: центр чатов и рассылок
        rows.append([InlineKeyboardButton(text="📢 Рассылка", callback_data="bc2:main"),
                     InlineKeyboardButton(text="🛰 Реестр чатов", callback_data="crm:list:groups:0")])
        rows.append([InlineKeyboardButton(text="📣 Каналы и посты", callback_data="chn:home")])
    elif user_id in db.staff_ids:
        rows.append([InlineKeyboardButton(text="🛠 Панель поддержки", callback_data="staff:panel")])
    if user_id != config.OWNER_ID and user_id in db.senior_ids:
        rows.append([InlineKeyboardButton(text="📝 Заявки (старший админ)", callback_data="apps:panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


GAME_BUTTONS = [
    ("mines", "💣 Сапёр"), ("crash", "🚀 Ракета"),
    ("wheel", "🎡 Колесо"), ("scratch", "🎟 Скретч"),
    ("darts", "🎯 Дартс"), ("basket", "🏀 Баскетбол"),
    ("football", "⚽ Футбол"), ("bowling", "🎳 Боулинг"),
    ("dice2", "🎲 Два кубика"), ("slots", "🎰 Слоты"),
    ("blackjack", "🃏 Блэкджек"), ("tower", "🗼 Башня"),
    ("roulette", "🎰 Рулетка"), ("hilo", "🃏 Хай-Лоу"),
]


def games_menu_kb(back: bool = True):
    rows = []
    for i in range(0, len(GAME_BUTTONS), 2):
        rows.append([InlineKeyboardButton(text=t, callback_data=f"g:{k}") for k, t in GAME_BUTTONS[i:i + 2]])
    rows.append([InlineKeyboardButton(text="🎁 Бонусы и заработок", callback_data="menu:extra")])
    if back:
        rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="menu:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def donate_kb():
    """Статическая клавиатура без скидок — используй donate_kb_sale() там, где нужна актуальная цена."""
    rows = []
    for rub, pkg in config.DONATE_PACKAGES.items():
        extra = f" + {pkg['virts']} вирт" if pkg["virts"] else ""
        rows.append([InlineKeyboardButton(text=f"💎 {pkg['donate']} доната{extra} — {rub}₽", callback_data=f"buy:{rub}")])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="menu:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def method_kb(package_rub: int, charged_rub: int, usd: float, balance: int = 0):
    """Способы оплаты: package_rub — исходный пакет, charged_rub — цена с акцией/скидкой.
    В callback всегда передаём исходный пакет, иначе после скидки/акции бот получает
    например 450₽ вместо ключа 500₽ и отвечает «Пакет не найден»."""
    rows = [[InlineKeyboardButton(text=f"💳 С баланса (у тебя {balance}₽) — {charged_rub}₽", callback_data=f"method:bal:{package_rub}:{charged_rub}")]]
    if config.CRYPTO_TOKEN:
        rows.append([InlineKeyboardButton(text=f"🪙 CryptoBot (авто) — ~{usd}$", callback_data=f"method:crypto:{package_rub}:{charged_rub}")])
    rows.append([InlineKeyboardButton(text=f"📱 СБП (вручную) — {charged_rub}₽", callback_data=f"method:sbp:{package_rub}:{charged_rub}")])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="menu:donate")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_panel_kb(open_tickets: int = 0, new_apps: int = 0, complaints: int = 0):
    badge = f" ({open_tickets})" if open_tickets else ""
    abadge = f" ({new_apps})" if new_apps else ""
    cbadge = f" ({complaints})" if complaints else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎛 Единый Центр Управления Aurelian", callback_data="hub:home")],
        [InlineKeyboardButton(text="📱 Лаунчер Aurelian (Обновление / Новости)", callback_data="lnch:menu")],
        [InlineKeyboardButton(text="💾 Бэкап и Восстановление", callback_data="hub:backup"),
         InlineKeyboardButton(text="☁️ Turso / Миграция", callback_data="hub:turso")],
        [InlineKeyboardButton(text=f"📝 Заявки{abadge}", callback_data="apps:panel"),
         InlineKeyboardButton(text="📌 Должности", callback_data="pos:menu")],
        [InlineKeyboardButton(text="👥 Состав (админы / лидеры)", callback_data="st:menu")],
        [InlineKeyboardButton(text="🔇 Муты в боте", callback_data="mute:menu"),
         InlineKeyboardButton(text=f"🚨 Жалобы{cbadge}", callback_data="cmpa:panel")],
        [InlineKeyboardButton(text="⭐ Рейтинг админов", callback_data="rt:board"),
         InlineKeyboardButton(text="💾 Быстрый бэкап", callback_data="bk:now")],
        [InlineKeyboardButton(text=f"🎫 Тикеты и чаты{badge}", callback_data="tk:menu"),
         InlineKeyboardButton(text="✉️ Написать человеку", callback_data="dm:new")],
        [InlineKeyboardButton(text="👥 Пользователи", callback_data="admin:users"),
         InlineKeyboardButton(text="👮 Админы", callback_data="admin:staff")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin:stats"),
         InlineKeyboardButton(text="🎟 Промокоды", callback_data="promo:admin")],
        [InlineKeyboardButton(text="🔌 MySQL / бонус-коды", callback_data="admin:mysql")],
        [InlineKeyboardButton(text="⏳ Ожидают", callback_data="admin:pending")],
        [InlineKeyboardButton(text="✅ Одобренные", callback_data="admin:approved"),
         InlineKeyboardButton(text="❌ Отклонённые", callback_data="admin:rejected")],
        [InlineKeyboardButton(text="📅 По дням", callback_data="admin:byday")],
        [InlineKeyboardButton(text="📺 Каналы", callback_data="admin:channels")],
        [InlineKeyboardButton(text="📢 Рассылка", callback_data="admin:broadcast")],
        [InlineKeyboardButton(text="💰 Выдать баланс юзеру", callback_data="admin:give")],
        [InlineKeyboardButton(text="💰 Начислить себе", callback_data="admin:selfgive")],
        [InlineKeyboardButton(text="🪙 Выдать монеты для игр", callback_data="admin:coins")],
        [InlineKeyboardButton(text="🎁 Выдать XP / уровни / кейсы / имущество", callback_data="admin:rewards")],
        [InlineKeyboardButton(text="🛠 Финальные системы Aurelian", callback_data="admin:final")],
        [InlineKeyboardButton(text="🧭 Расширенный центр управления", callback_data="ac:home")],
        [InlineKeyboardButton(text="🏷 Скидка / Акции 🔥", callback_data="sale:menu")],
        [InlineKeyboardButton(text="🍀 Удача в играх", callback_data="luck:menu")],
        [InlineKeyboardButton(text="🚫 ЧС бота", callback_data="admin:bl")],
        [InlineKeyboardButton(text="📜 Логи", callback_data="admin:logs"),
         InlineKeyboardButton(text="📥 CSV", callback_data="admin:csv")],
        [InlineKeyboardButton(text="👤 Мои последние действия", callback_data="admin:mylogs")],
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:back")],
    ])


def payment_review_kb(pid):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"pay:approve:{pid}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"pay:reject:{pid}"),
    ]])


def back_kb(to="menu:back"):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад", callback_data=to)]])


def amount_kb(prefix: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="100", callback_data=f"{prefix}:100"),
         InlineKeyboardButton(text="500", callback_data=f"{prefix}:500"),
         InlineKeyboardButton(text="1000", callback_data=f"{prefix}:1000"),
         InlineKeyboardButton(text="5000", callback_data=f"{prefix}:5000")],
        [InlineKeyboardButton(text="✍️ Своя сумма", callback_data=f"{prefix}:custom")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="admin:panel")],
    ])
