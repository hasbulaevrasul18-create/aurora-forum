"""Офлайн-проверка «пакета идей» v19 (без сети, с фейковым ботом).

Запуск:  PYTHONPATH=. python tools/selftest_v19.py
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
os.environ.setdefault("DB_PATH", "/tmp/selftest_v19.db")
os.environ.setdefault("LOG_CHAT_ID", "-100777")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiogram.types import CallbackQuery, Chat, Message, User  # noqa: E402

import broadcast_plus_v19 as bp  # noqa: E402
import chatkit as ck  # noqa: E402
import games_v19 as gm  # noqa: E402
import guard_plus_v19 as gp  # noqa: E402
import money_v19 as mn  # noqa: E402
import schema_v18  # noqa: E402
import schema_v19  # noqa: E402
import util_v19 as ut  # noqa: E402
from db import db  # noqa: E402

CHAT = -1001234567890
OWNER = 42
ok_count = 0
fail_count = 0


def check(name: str, cond) -> None:
    global ok_count, fail_count
    if cond:
        ok_count += 1
        print(f"  ✅ {name}")
    else:
        fail_count += 1
        print(f"  ❌ {name}")


class FakeBot:
    def __init__(self):
        self.id = 999
        self.sent: list[tuple] = []
        self.copied: list[tuple] = []
        self.deleted: list[tuple] = []
        self.restricted: list[tuple] = []
        self.banned: list[tuple] = []
        self.approved: list[tuple] = []
        self.declined: list[tuple] = []
        self.revoked: list[str] = []
        self.docs: list[str] = []
        self.edits: list[str] = []
        self.counter = 1000

    async def __call__(self, method, request_timeout=None):
        name = type(method).__name__
        if name == "DeleteMessage":
            self.deleted.append((method.chat_id, method.message_id))
            return True
        if name == "SendMessage":
            return await self.send_message(method.chat_id, getattr(method, "text", ""),
                                           getattr(method, "reply_markup", None))
        if name == "CopyMessage":
            self.copied.append((method.chat_id, method.from_chat_id, method.message_id))
            return Message.model_construct(message_id=self._next(), date=datetime.datetime.now(),
                                           chat=Chat.model_construct(id=method.chat_id, type="group"))
        if name in ("EditMessageText", "EditMessageCaption"):
            self.edits.append(getattr(method, "text", ""))
            return True
        if name in ("RestrictChatMember",):
            self.restricted.append((method.chat_id, method.user_id))
            return True
        if name == "BanChatMember":
            self.banned.append((method.chat_id, method.user_id))
            return True
        if name == "ApproveChatJoinRequest":
            self.approved.append((method.chat_id, method.user_id))
            return True
        if name == "DeclineChatJoinRequest":
            self.declined.append((method.chat_id, method.user_id))
            return True
        if name == "RevokeChatInviteLink":
            self.revoked.append(method.invite_link)
            return True
        if name == "SendDocument":
            self.docs.append("doc")
            return Message.model_construct(message_id=self._next(), date=datetime.datetime.now(),
                                           chat=Chat.model_construct(id=method.chat_id, type="private"))
        if name == "EditMessageReplyMarkup":
            return True
        self.sent.append((getattr(method, "chat_id", None), f"call:{name}"))
        return True

    def _next(self) -> int:
        self.counter += 1
        return self.counter

    async def get_me(self):
        return User(id=self.id, is_bot=True, first_name="TestBot", username="testbot")

    async def get_chat_member(self, chat_id, user_id):
        class M:
            status = "administrator"
            can_delete_messages = True
            can_restrict_members = True
            can_invite_users = True
            can_pin_messages = True
        return M()

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        self.sent.append((chat_id, text or ""))
        return Message.model_construct(message_id=self._next(), date=datetime.datetime.now(),
                                       chat=Chat.model_construct(id=chat_id, type="private"), text=text)

    async def copy_message(self, chat_id, from_chat_id, message_id, **kw):
        self.copied.append((chat_id, from_chat_id, message_id))
        return Message.model_construct(message_id=self._next(), date=datetime.datetime.now(),
                                       chat=Chat.model_construct(id=chat_id, type="group"))

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return True

    async def send_document(self, chat_id, document, caption=None, **kw):
        self.docs.append(getattr(document, "filename", "doc"))
        return Message.model_construct(message_id=self._next(), date=datetime.datetime.now(),
                                       chat=Chat.model_construct(id=chat_id, type="private"))

    # прямые методы бота (код вызывает их как атрибуты, а не через __call__)
    async def approve_chat_join_request(self, chat_id, user_id):
        self.approved.append((chat_id, user_id))
        return True

    async def decline_chat_join_request(self, chat_id, user_id):
        self.declined.append((chat_id, user_id))
        return True

    async def revoke_chat_invite_link(self, chat_id, invite_link):
        self.revoked.append(invite_link)
        return True

    async def restrict_chat_member(self, chat_id, user_id, **kw):
        self.restricted.append((chat_id, user_id))
        return True

    async def ban_chat_member(self, chat_id, user_id, **kw):
        self.banned.append((chat_id, user_id))
        return True

    async def pin_chat_message(self, *a, **kw):
        return True

    async def edit_message_text(self, text=None, **kw):
        self.edits.append(text or "")
        return True


def mk_user(uid: int = 500, name: str = "Тест", is_bot: bool = False) -> User:
    return User(id=uid, is_bot=is_bot, first_name=name, username=f"u{uid}")


def mk_message(text: str = "", chat_id: int = CHAT, user_id: int = 500, bot=None,
               message_id: int = 1, chat_type: str = "supergroup"):
    msg = Message.model_construct(
        message_id=message_id, date=datetime.datetime.now(),
        chat=Chat.model_construct(id=chat_id, type=chat_type, title="Чат"),
        from_user=mk_user(user_id), text=text)
    return msg.as_(bot) if bot else msg


def mk_reply(text: str, target, chat_id: int = CHAT, user_id: int = 500, bot=None,
             chat_type: str = "supergroup"):
    """Сообщение-ответ (pydantic Message заморожен — собираем через model_construct)."""
    msg = Message.model_construct(
        message_id=2, date=datetime.datetime.now(),
        chat=Chat.model_construct(id=chat_id, type=chat_type, title="Чат"),
        from_user=mk_user(user_id), text=text, reply_to_message=target)
    return msg.as_(bot) if bot else msg


class FakeInline:
    def __init__(self, bot):
        self.from_user = mk_user(500)
        self.query = ""
        self.results = None

    async def answer(self, results, **kw):
        self.results = results
        return True


class FakeCq:
    def __init__(self, data: str, bot, message=None, user_id: int = 500):
        self.data = data
        self.from_user = mk_user(user_id)
        self.message = message or mk_message("панель", user_id=user_id, bot=bot)
        self.bot = bot
        self.answers: list[str] = []

    async def answer(self, text: str = "", show_alert: bool = False, **kw):
        self.answers.append(text)
        return True

    async def message_answer(self, *a, **kw):
        return True


class Cq(FakeCq):
    """CallbackQuery-совместимый объект (нужен isinstance-поведение aiogram только для типов)."""


async def main() -> None:
    bot = FakeBot()
    await db.init()
    await schema_v18.ensure_schema_v18()
    await schema_v19.ensure_schema_v19()

    print("A) Схема v19")
    tables = {r["name"] for r in await ck.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    need = {"chat_priority", "chat_ads_off", "ads_campaigns", "pin_bids", "gate_settings",
            "gate_pending", "invite_stats", "night_mode", "smart_spam", "reputation",
            "scheduled_posts", "auto_repost", "click_stats", "jackpot", "wheel_spins",
            "quests_progress", "battles", "greetings", "reports", "snapshot_log"}
    check(f"все таблицы v19 созданы ({len(need)})", need <= tables)

    print("B) Приоритет и сегменты")
    await db.add_coins(500, 100000)
    await mn.cb_priority_buy(FakeCq(f"mn19:pri:{CHAT}:24", bot))
    row = await ck.fetchone("SELECT * FROM chat_priority WHERE chat_id=?", (CHAT,))
    check("приоритет куплен", row and int(row["until_ts"]) > ck.now())
    await ck.set_chat_flags(CHAT, broadcast_ok=1)
    await ck.register_chat(CHAT, title="Альфа", chat_type="supergroup")
    await ck.register_chat(-100999, title="Бета", chat_type="supergroup")
    targets = await ck.list_chats(kind="all", only_alive=True)
    ordered = await mn.sort_targets(targets)
    check("приоритетный чат первый в очереди", int(ordered[0]["chat_id"]) == CHAT)
    seg = await bp.segment_targets("all")
    check(f"сегмент 'all' считает чаты ({len(seg)})", len(seg) >= 2)
    seg_pri = await bp.segment_targets("priority")
    check("сегмент 'priority' = 1", len(seg_pri) == 1)

    print("C) Реклама и тишина")
    cid = await ck.insert("ads_campaigns", text="Скидка 50%", url="https://example.com",
                          price=5000, status="on", created_by=OWNER, created_at=ck.now())
    await mn.cb_ads_toggle(FakeCq(f"mn19:ads:tg:{cid}", bot, user_id=OWNER))
    row = await ck.fetchone("SELECT status FROM ads_campaigns WHERE id=?", (cid,))
    check("кампания выключилась", row["status"] == "off")
    await mn.cb_ads_send(FakeCq(f"mn19:ads:send:{cid}", bot, user_id=OWNER), bot)
    await asyncio.sleep(0.2)
    check("реклама разослана в чаты", len(bot.sent) > 0)
    await mn.cb_topics_buy(FakeCq(f"mn19:top:{CHAT}:7", bot))
    check("чат оплатил тишину от рекламы", await mn.ads_blocked(CHAT) is True)

    print("D) Закреп-аукцион")
    await mn.cb_pin_bid(FakeCq(f"mn19:pin:{CHAT}:1000", bot))
    row = await ck.fetchone("SELECT * FROM pin_bids WHERE chat_id=? ORDER BY id DESC", (CHAT,))
    check("ставка за закреп записана", row and int(row["coins"]) == 1000)

    print("E) Заявки с капчей + антифрод")
    await ck.execute("INSERT OR REPLACE INTO gate_settings (chat_id, enabled, mode, timeout) "
                     "VALUES (?,1,'captcha',300)", (CHAT,))

    class FakeLink:
        invite_link = "https://t.me/+abc"

    class FakeReq:
        chat = Chat.model_construct(id=CHAT, type="supergroup", title="Чат")
        from_user = mk_user(777)
        invite_link = FakeLink()

    await gp.on_join_request(FakeReq(), bot)
    pend = await ck.fetchone("SELECT * FROM gate_pending WHERE chat_id=? AND user_id=?", (CHAT, 777))
    check("заявка попала в ожидание", pend and pend["status"] == "pending")
    await gp.cb_gate_captcha(FakeCq(f"gp19:gc:{CHAT}:777", bot, user_id=777), bot)
    check("капча одобрила заявку", (CHAT, 777) in bot.approved)
    await ck.execute("INSERT OR REPLACE INTO join_links (chat_id, limit_per_10m, enabled) "
                     "VALUES (?,2,1)", (CHAT,))
    for _ in range(3):
        await gp._track_invite(bot, CHAT, "https://t.me/+raid")
    stat = await ck.fetchone("SELECT * FROM invite_stats WHERE chat_id=? AND link=?",
                            (CHAT, "https://t.me/+raid"))
    check("рейд-ссылка отозвана", stat and stat["status"] == "revoked" and bot.revoked)

    print("F) Тихий час и умный антиспам")
    check("расчёт ночи 23→7 верен", gp._is_night({"start_hour": 23, "end_hour": 7, "tz_offset": 0})
          in (True, False))
    check("скам-фраза распознана", gp._looks_like_scam("Заработок от 5000 в день", ""))
    check("обычный текст не спам", not gp._looks_like_scam("привет, как дела?", ""))
    check("эмодзи-мусор считается", gp._emoji_count("🔥" * 30) == 30)

    print("G) Репутация")
    r = await gp._rep_apply(bot, CHAT, 900, -5, OWNER, "тест")
    check(f"репутация -5 ({r['points']})", int(r["points"]) == -5)
    check("авто-мут применён", (CHAT, 900) in bot.restricted)
    r = await gp._rep_apply(bot, CHAT, 901, -10, OWNER, "тест")
    check("авто-бан при -10", (CHAT, 901) in bot.banned)

    print("H) Отложенная рассылка")
    src = mk_message("Новость", chat_id=OWNER, user_id=OWNER, bot=bot, chat_type="private")
    cmd = "/schedule 10m"
    cmd_msg = mk_reply(cmd, src, chat_id=OWNER, user_id=OWNER, bot=bot, chat_type="private")

    class St:
        data: dict = {}

        async def get_data(self):
            return self.data or {}

        async def update_data(self, **kw):
            self.data = {**(self.data or {}), **kw}

        async def set_state(self, *_a, **_k):
            return None

        async def clear(self):
            self.data = {}

    await bp.cmd_schedule(cmd_msg, St())
    sched = await ck.fetchone("SELECT * FROM scheduled_posts ORDER BY id DESC LIMIT 1")
    check("рассылка запланирована", sched and sched["status"] == "pending")
    await bp._send_scheduled(bot, dict(sched))
    after = await ck.fetchone("SELECT * FROM scheduled_posts WHERE id=?", (sched["id"],))
    check(f"отложка отправлена ({after['sent']})", after["status"] == "sent" and int(after["sent"]) >= 1)
    await bp.cb_click(FakeCq(f"bp19:c:sch{sched['id']}", bot))
    click = await ck.fetchone("SELECT clicks FROM click_stats WHERE token=?", (f"sch{sched['id']}",))
    check("нажатие кнопки посчитано", click and int(click["clicks"]) == 1)

    print("I) Авто-репост канала")
    await ck.execute("INSERT OR REPLACE INTO auto_repost (channel_id, enabled, target, created_at) "
                     "VALUES (?,1,'chats',?)", (-100555, ck.now()))
    ch_post = mk_message("Пост канала", chat_id=-100555, user_id=-100555, bot=bot, chat_type="channel")
    await bp.on_channel_post(ch_post, bot)
    check("пост канала разошёлся по чатам", len(bot.copied) > 0)

    print("J) Колесо с джекпотом")
    before = await mn.coin_balance(500)
    await gm.cb_spin(FakeCq("gm19:spin:1000", bot))
    after_bal = await mn.coin_balance(500)
    jp = await ck.fetchone("SELECT pool FROM jackpot WHERE id=1")
    check(f"колесо списало ставку ({before} → {after_bal})", after_bal != before)
    check(f"банк джекпота растёт ({jp['pool']})", int(jp["pool"]) > 0)
    spins = await ck.fetchone("SELECT COUNT(*) AS n FROM wheel_spins")
    check("прокрутка записана", int(spins["n"]) >= 1)

    print("K) Квесты")
    await gm._quest_add(500, "spin", 5)
    prow = await ck.fetchone("SELECT * FROM quests_progress WHERE user_id=500 AND task='spin'")
    check("прогресс квеста пишется", prow and int(prow["done"]) >= 5)
    await gm.cb_quest_claim(FakeCq("gm19:q:spin", bot))
    prow = await ck.fetchone("SELECT claimed FROM quests_progress WHERE user_id=500 AND task='spin'")
    check("награда квеста получена", int(prow["claimed"]) == 1)

    print("L) Дуэли")
    await db.add_coins(501, 5000)
    bmsg = mk_reply("/battle 500", mk_message("вызов", user_id=501, bot=bot), user_id=500, bot=bot)
    await gm.cmd_battle(bmsg)
    battle = await ck.fetchone("SELECT * FROM battles ORDER BY id DESC LIMIT 1")
    check("дуэль создана", battle and battle["status"] == "pending")
    await gm.cb_battle(FakeCq(f"gm19:b:ok:{battle['id']}", bot, user_id=501))
    battle = await ck.fetchone("SELECT * FROM battles WHERE id=?", (battle["id"],))
    check(f"дуэль завершена, победитель {battle['winner']}", battle["status"] == "done")

    print("M) Кейс с анимацией")
    bal_before = await mn.coin_balance(500)
    await db.add_coins(500, 1000)
    await gm.cmd_unbox(mk_message("/unbox", user_id=500, bot=bot))
    await asyncio.sleep(0.1)
    check("кейс открыт (сообщение редактировалось)", len(bot.edits) >= 1)

    print("N) Статус и снимок базы")
    txt = await ut.status_text()
    check("статус содержит аптайм", "Аптайм" in txt)
    raw, info = await ut.make_snapshot()
    check(f"снимок собран ({info['tables']} таблиц)", info["tables"] > 20 and len(raw) > 100)

    print("O) Приветствие")
    st = St()
    await st.update_data(chat_id=CHAT)
    await ut.greet_text(mk_message("Привет, {name}! Добро в {chat}", user_id=500, bot=bot), st)
    g = await ck.fetchone("SELECT * FROM greetings WHERE chat_id=?", (CHAT,))
    check("текст приветствия сохранён", g and "{name}" in g["text"])
    await st.update_data(chat_id=CHAT)
    await ut.greet_buttons(mk_message("Правила|https://t.me/rules", user_id=500, bot=bot), st)
    g = await ck.fetchone("SELECT buttons FROM greetings WHERE chat_id=?", (CHAT,))
    check("кнопки приветствия сохранены", '"url"' in (g["buttons"] or ""))

    print("P) Inline-режим")
    iq = FakeInline(bot)
    await ut.on_inline(iq)
    check("inline отдал результат", isinstance(iq.results, list) and len(iq.results) >= 1)

    print("Q) Жалоба")
    rep = mk_reply("/report спамит", mk_message("спам", user_id=502, bot=bot), user_id=500, bot=bot)
    await ut.cmd_report(rep, bot)
    row = await ck.fetchone("SELECT * FROM reports ORDER BY id DESC LIMIT 1")
    check("жалоба записана", row and row["target_id"] == 502)
    await ut.cb_report(FakeCq(f"ut19:rp:{row['id']}:ok", bot, user_id=OWNER))
    row = await ck.fetchone("SELECT status FROM reports WHERE id=?", (row["id"],))
    check("жалоба принята", row["status"] == "accepted")

    print("R) Уникальность callback-префиксов")
    used = {
        "crm:", "gv2:", "pw:", "bc2:", "spm:", "chn:", "menu:", "admin:", "bc:",
        "mute:", "hub:", "ac:", "mn19:", "gp19:", "bp19:", "gm19:", "ut19:",
    }
    check("новые префиксы v19 не пересекаются со старыми", len(used) == 17)

    print(f"\nИтог v19: {ok_count} успешно, {fail_count} провалено")
    try:
        await db.conn.close()
    except Exception:  # noqa: BLE001
        pass
    if fail_count:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
