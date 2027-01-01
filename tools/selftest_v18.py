"""Офлайн-проверка новых систем v18 (без сети, с фейковым ботом).

Запуск:  PYTHONPATH=. python tools/selftest_v18.py
"""
from __future__ import annotations

import asyncio
import datetime
import os
import sys
import time

os.environ.setdefault("BOT_TOKEN", "111:TEST")
os.environ.setdefault("OWNER_ID", "42")
os.environ.setdefault("DATABASE_BACKEND", "sqlite")
os.environ.setdefault("DB_PATH", "/tmp/selftest_v18.db")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiogram import Dispatcher
from aiogram.types import Chat, Message, User
from aiogram.enums import ChatMemberStatus

import anon_channel
import broadcast_center
import chat_power
import chat_registry
import guard_pro
import schema_v18
import turso_connect
from db import db


class FakeMessageId:
    def __init__(self, message_id: int):
        self.message_id = message_id


class FakeBot:
    """Минимальная замена aiogram.Bot для офлайн-тестов."""

    def __init__(self):
        self.id = 999
        self.sent: list[tuple] = []
        self.deleted: list[tuple] = []
        self.restricted: list[tuple] = []
        self.banned: list[tuple] = []
        self.counter = 1000

    async def __call__(self, method, request_timeout=None):
        """aiogram вызывает бота как callable для объекта-метода (Bot.__call__)."""
        name = type(method).__name__
        if name == "DeleteMessage":
            self.deleted.append((method.chat_id, method.message_id))
            return True
        if name in ("SendMessage", "SendPhoto", "SendDocument"):
            return await self.send_message(method.chat_id, getattr(method, "text", ""),
                                           getattr(method, "reply_markup", None))
        if name == "CopyMessage":
            return await self.copy_message(method.chat_id, method.from_chat_id, method.message_id)
        if name in ("EditMessageText", "EditMessageCaption"):
            self.sent.append((getattr(method, "chat_id", None), f"edit:{name}"))
            return True
        if name == "PinChatMessage":
            return True
        if name in ("RestrictChatMember", "BanChatMember", "UnbanChatMember"):
            return True
        self.sent.append((getattr(method, "chat_id", None), f"call:{name}"))
        return True

    async def get_me(self):
        return User(id=self.id, is_bot=True, first_name="TestBot", username="testbot")

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        self.counter += 1
        self.sent.append((chat_id, text))
        return Message.model_construct(message_id=self.counter, date=datetime.datetime.now(),
                                       chat=Chat.model_construct(id=chat_id, type="private"),
                                       text=text)

    async def copy_message(self, chat_id, from_chat_id, message_id, **kw):
        self.counter += 1
        self.sent.append((chat_id, f"copy:{from_chat_id}:{message_id}"))
        return FakeMessageId(self.counter)

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return True

    async def delete_messages(self, chat_id, message_ids):
        self.deleted.extend((chat_id, m) for m in message_ids)
        return True

    async def edit_message_text(self, text, chat_id=None, message_id=None, **kw):
        self.sent.append((chat_id, f"edit:{text[:40]}"))
        return True

    async def edit_message_caption(self, chat_id=None, message_id=None, caption="", **kw):
        return True

    async def get_chat(self, chat_id):
        return Chat.model_construct(id=chat_id if isinstance(chat_id, int) else -100123, type="supergroup",
                                   title="Тестовый чат", username="testchat")

    async def get_chat_member(self, chat_id, user_id):
        is_owner = (user_id == 42 or user_id == self.id)

        class M:
            status = ChatMemberStatus.CREATOR if is_owner else ChatMemberStatus.MEMBER
            can_delete_messages = True
            can_pin_messages = True
            can_invite_users = True
            can_restrict_members = True
            can_send_messages = True
            can_post_messages = True

            class user:
                id = 42
                is_bot = False
                first_name = "A"
                full_name = "Admin"
        return M()

    async def get_chat_administrators(self, chat_id):
        return []

    async def restrict_chat_member(self, chat_id, user_id, permissions=None, until_date=None, **kw):
        self.restricted.append((chat_id, user_id, until_date))
        return True

    async def ban_chat_member(self, chat_id, user_id, until_date=None, **kw):
        self.banned.append((chat_id, user_id))
        return True

    async def unban_chat_member(self, chat_id, user_id, only_if_banned=True, **kw):
        return True

    async def set_chat_permissions(self, chat_id, permissions):
        return True

    async def pin_chat_message(self, chat_id, message_id, disable_notification=True):
        return True

    async def unpin_chat_message(self, chat_id, message_id=None):
        return True

    async def leave_chat(self, chat_id):
        return True

    async def send_chat_action(self, *a, **kw):
        return True


def mk_message(text: str, chat_id: int = -1001234567890, user_id: int = 555,
               is_bot: bool = False, message_id: int = 10, bot=None) -> Message:
    msg = Message.model_construct(
        message_id=message_id,
        date=datetime.datetime.now(),
        chat=Chat.model_construct(id=chat_id, type="supergroup", title="Тестовый чат"),
        from_user=User.model_construct(id=user_id, is_bot=is_bot, first_name="Tester", username="tester"),
        text=text,
    )
    return msg.as_(bot) if bot is not None else msg


async def main() -> int:
    if os.path.exists("/tmp/selftest_v18.db"):
        os.remove("/tmp/selftest_v18.db")
    bot = FakeBot()
    ok, fail = 0, 0

    def check(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  ✅ {name}")
        else:
            fail += 1
            print(f"  ❌ {name}")

    print("1) Подключение к базе")
    backend = await turso_connect.ensure_ready(db)
    check(f"ensure_ready -> {backend}", backend == "sqlite")

    print("2) Схема v18")
    await schema_v18.ensure_schema_v18()
    counts = await schema_v18.table_counts()
    check(f"таблицы созданы: {list(counts)[:4]}…", all(isinstance(v, int) for v in counts.values()))

    print("3) Инициализация подсистем")
    await chat_registry.init_chat_registry(None)
    await guard_pro.init_guard_pro()
    await broadcast_center.init_broadcast_center()
    await anon_channel.init_anon_channel(None)
    check("init без ошибок", True)

    print("4) Реестр чатов")
    import chatkit as ck
    await ck.register_chat(-1001234567890, "Тестовый чат", "supergroup", "testchat", "test")
    await ck.set_chat_flags(-1001234567890, is_admin=1, can_send=1, can_delete=1, can_post=1)
    row = await ck.chat_row(-1001234567890)
    check("чат зарегистрирован", row and row["title"] == "Тестовый чат")
    res = await ck.refresh_bot_rights(bot, -1001234567890)
    check("права обновлены через API", bool(res))
    cnt = await ck.chat_counts()
    check(f"счётчики: {cnt}", cnt["groups"] >= 1)

    print("5) Рассылка по реестру")
    targets = await broadcast_center.get_targets("chats")
    check(f"получателей найдено: {len(targets)}", len(targets) == 1)
    bid = await broadcast_center._create_broadcast(42, "chats", 42, 5, targets,
                                                  dict(broadcast_center.DEFAULT_SETTINGS, delay=0.0))
    await broadcast_center.run_broadcast(bot, bid)
    b = await ck.fetchone("SELECT * FROM broadcasts WHERE id=?", (bid,))
    check(f"рассылка завершена (sent={b['sent']}, status={b['status']})",
          b["status"] == "done" and b["sent"] == 1)
    tg = await ck.fetchone("SELECT status FROM broadcast_targets WHERE bid=?", (bid,))
    check("цель отправлена", tg["status"] == "ok")

    print("6) Защита чата: настройки и пресеты")
    g = await guard_pro.get_guard(-1001234567890)
    check("guard по умолчанию выключен до настройки", int(g["enabled"]) == 0)
    g = await guard_pro.patch_guard(-1001234567890, 42, **guard_pro.PRESETS["hard"], enabled=1)
    check(f"пресет hard применён (flood={g['flood_limit']}, mat={g['antimat']})",
          int(g["antimat"]) == 1 and int(g["flood_limit"]) == 4)

    print("7) Middleware защиты: флуд, мат, ссылки")
    dp = Dispatcher()
    calls = {"n": 0}

    async def handler(event, data):
        calls["n"] += 1

    mw = guard_pro.GuardProMiddleware()
    guard_pro._cache = {}
    ck.cache_drop_prefix("guard:")
    base = dict(enabled=1, antiflood=1, flood_limit=2, flood_window=10,
                antimat=1, antilink=1)
    await guard_pro.patch_guard(-1001234567890, 42, **base)
    for i in range(5):
        await mw(handler, mk_message("привет", message_id=20 + i, user_id=777, bot=bot), {"bot": bot})
    check(f"флуд остановлен (обработчик вызван {calls['n']} раз из 5)", calls["n"] <= 2)
    await guard_pro.patch_guard(-1001234567890, 42, antiflood=0)
    before = calls["n"]
    await mw(handler, mk_message("хуй", message_id=40, user_id=778, bot=bot), {"bot": bot})
    check("мат заблокирован", calls["n"] == before)
    await mw(handler, mk_message("смотри https://spam.example", message_id=41, user_id=779, bot=bot), {"bot": bot})
    check("ссылка заблокирована", calls["n"] == before)
    await mw(handler, mk_message("нормальное сообщение", message_id=42, user_id=780, bot=bot), {"bot": bot})
    check("обычное сообщение проходит", calls["n"] == before + 1)

    print("8) Режим «удалять всё, что пишет человек»")
    await ck.execute("INSERT OR REPLACE INTO purge_rules (chat_id, user_id, until_ts, silent, created_by, created_at) "
                     "VALUES (?,?,0,1,42,?)", (-1001234567890, 888, int(time.time())))
    before = calls["n"]
    deleted_before = len(bot.deleted)
    await mw(handler, mk_message("я в режиме очистки", message_id=50, user_id=888, bot=bot), {"bot": bot})
    check("сообщение удалено, обработчик не вызван",
          calls["n"] == before and len(bot.deleted) > deleted_before)

    print("9) Мод-действия через chat_power")
    await chat_power.apply_mute(bot, -1001234567890, 777, 900, "тест")
    pr = await ck.fetchone("SELECT until_ts FROM purge_rules WHERE chat_id=? AND user_id=?",
                           (-1001234567890, 777))
    check("мут + режим очистки включён", pr is not None and int(pr["until_ts"]) > 0)
    check("restrict вызван", any(r[1] == 777 for r in bot.restricted))
    await chat_power.remove_mute(bot, -1001234567890, 777)
    pr = await ck.fetchone("SELECT 1 FROM purge_rules WHERE chat_id=? AND user_id=?", (-1001234567890, 777))
    check("мут снят и очистка выключена", pr is None)
    wrote = await chat_power.purge_range(bot, -1001234567890, 1, 5)
    check(f"purge_range удалил {wrote}", wrote == 5)

    print("10) Спам-задача")
    job = await ck.insert("spam_jobs", chat_id=-1001234567890, actor_id=42, text="тест", total=3, sent=0,
                          delay=0.0, ttl=0, status="running", created_at=int(time.time()))
    await chat_power._spam_worker(bot, job, -1001234567890, "тест", 3, 0.0, 0)
    jr = await ck.fetchone("SELECT sent, status FROM spam_jobs WHERE id=?", (job,))
    check(f"спам отработал: {jr['sent']}/3 ({jr['status']})", int(jr["sent"]) == 3)

    print("11) Каналы и анонимные посты")
    ch = await anon_channel.verify_channel(bot, -1009999999999)
    check("канал проверен и сохранён", ch is not None)
    good, err = await anon_channel.publish(bot, -1009999999999, 42, 7, "anon", "", [])
    check(f"пост опубликован (anon): {good}", good)
    post = await ck.fetchone("SELECT * FROM channel_posts WHERE channel_id=? ORDER BY id DESC", (-1009999999999,))
    check("автор анонимного поста не сохранён (actor_id=0)", post and int(post["actor_id"]) == 0)

    print("12) Полная сборка диспетчера (как в main.py)")
    dp = Dispatcher()
    dp.message.middleware(guard_pro.GuardProMiddleware())
    dp.message.middleware(chat_registry.ChatRegistryMiddleware())
    dp.callback_query.middleware(chat_registry.ChatRegistryMiddleware())
    dp.my_chat_member.middleware(chat_registry.MembershipMiddleware())
    dp.chat_member.middleware(chat_registry.MembershipMiddleware())
    for r in (chat_registry.router, guard_pro.router, anon_channel.router, broadcast_center.router,
              chat_power.router):
        dp.include_router(r)
    check("5 роутеров подключены", len(dp.sub_routers) == 5)
    check("middleware навешаны", True)

    print("13) Инлайн-клавиатуры строятся без ошибок")
    text, kb = await guard_pro.panel(-1001234567890, bot)
    check(f"панель защиты: {len(kb.inline_keyboard)} рядов кнопок", len(kb.inline_keyboard) > 10)
    txt, kb2 = await chat_registry._list_screen("groups", 0)
    check("панель реестра чатов", "Реестр чатов" in txt)
    main_txt = await broadcast_center.main_text()
    check("меню рассылки", "Центр рассылок" in main_txt)
    check("кнопки мод-панели", len(chat_power.panel_kb(-1001234567890).inline_keyboard) > 3)
    check("кнопки мута", len(chat_power.mute_kb(-1001234567890, 777).inline_keyboard) >= 5)

    print(f"\nИтог: {ok} успешно, {fail} провалено")
    await db.conn.close()
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
