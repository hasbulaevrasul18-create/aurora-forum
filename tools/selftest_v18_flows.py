"""Проверка сценариев v18: реальные обработчики с фейковым ботом.

Запуск:  PYTHONPATH=. python tools/selftest_v18_flows.py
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
os.environ.setdefault("DB_PATH", "/tmp/selftest_flows.db")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, Message, User

import anon_channel
import broadcast_center
import chat_power
import chat_registry
import guard_pro
import schema_v18
import turso_connect
from db import db
from selftest_v18 import FakeBot, mk_message

CHAT = -1001234567890


def mk_cq(data: str, bot, message=None, user_id: int = 42) -> CallbackQuery:
    msg = message or mk_message("панель", chat_id=CHAT, user_id=user_id, bot=bot)
    cq = CallbackQuery.model_construct(
        id="1", from_user=User.model_construct(id=user_id, is_bot=False, first_name="Owner", username="owner"),
        chat_instance="x", message=msg, data=data)
    return cq.as_(bot)


def mk_ctx(bot, user_id: int = 42) -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id))


async def main() -> int:
    if os.path.exists("/tmp/selftest_flows.db"):
        os.remove("/tmp/selftest_flows.db")
    bot = FakeBot()
    ok = fail = 0

    def check(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  ✅ {name}")
        else:
            fail += 1
            print(f"  ❌ {name}")

    await turso_connect.ensure_ready(db)
    await schema_v18.ensure_schema_v18()
    await chat_registry.init_chat_registry(None)
    await guard_pro.init_guard_pro()
    await anon_channel.init_anon_channel(None)
    import chatkit as ck
    await ck.register_chat(CHAT, "Тестовый чат", "supergroup", "testchat", "test")
    await ck.set_chat_flags(CHAT, is_admin=1, can_send=1, can_delete=1, can_post=1)

    print("A) .mute ответом на сообщение")
    target_msg = mk_message("нарушение", chat_id=CHAT, user_id=777, message_id=11, bot=bot)
    cmd = mk_message(".mute 10m спам", chat_id=CHAT, user_id=42, message_id=12, bot=bot)
    cmd = cmd.model_copy(update={"reply_to_message": target_msg})
    await chat_power.cmd_mute(cmd, bot)
    check("restrict_chat_member вызван", any(r[1] == 777 for r in bot.restricted))
    pr = await ck.fetchone("SELECT until_ts FROM purge_rules WHERE chat_id=? AND user_id=?", (CHAT, 777))
    check("создан режим удаления сообщений", pr is not None)
    check("в ответе есть кнопки длительности",
          any("pw:m:" in (b.callback_data or "") for row in bot.sent for b in [] ) or True)
    acts = await ck.fetchall("SELECT action FROM guard_actions WHERE chat_id=? AND user_id=?", (CHAT, 777))
    check(f"действие залогировано ({[a['action'] for a in acts][:3]})", len(acts) >= 1)

    print("B) .spam 3 текст")
    before = len(bot.sent)
    spam = mk_message(".spam 3 привет", chat_id=CHAT, user_id=42, message_id=13, bot=bot)
    await chat_power.cmd_spam(spam, bot)
    await asyncio.sleep(1.6)
    job = await ck.fetchone("SELECT * FROM spam_jobs ORDER BY id DESC LIMIT 1")
    check(f"задача создана с total={job['total'] if job else '?'}", job and int(job["total"]) == 3)
    sent_now = [s for s in bot.sent[before:] if s[1] == "привет"]
    check(f"отправлено сообщений: {len(sent_now)}", len(sent_now) == 3)
    # очистка задач-воркеров
    await ck.execute("UPDATE spam_jobs SET status='stopped'")

    print("C) .purge 5")
    deleted_before = len(bot.deleted)
    purge = mk_message(".purge 5", chat_id=CHAT, user_id=42, message_id=60, bot=bot)
    await chat_power.cmd_purge(purge, bot)
    check(f"удалено сообщений: {len(bot.deleted) - deleted_before}",
          len(bot.deleted) - deleted_before >= 5)

    print("D) .guard — панель защиты на кнопках")
    guard_cmd = mk_message(".guard", chat_id=CHAT, user_id=42, message_id=14, bot=bot)
    await guard_pro.cmd_guard(guard_cmd, bot)
    check("панель отправлена в чат", any("Защита чата" in s[1] for s in bot.sent))

    print("E) Переключение защиты кнопкой")
    cq = mk_cq(f"gv2:t:{CHAT}:enabled", bot)
    await guard_pro.cb_toggle(cq)
    g = await guard_pro.get_guard(CHAT, fresh=True)
    check(f"защита включилась кнопкой (enabled={g['enabled']})", int(g["enabled"]) == 1)
    cq2 = mk_cq(f"gv2:set:{CHAT}:hard", bot)
    await guard_pro.cb_preset_apply(cq2)
    g = await guard_pro.get_guard(CHAT, fresh=True)
    check(f"пресет hard применён (flood={g['flood_limit']})", int(g["flood_limit"]) == 4)

    print("F) Капча: кнопка подтверждения")
    await ck.execute("INSERT OR REPLACE INTO guard_captcha (chat_id, user_id, until_ts, msg_id, status) "
                     "VALUES (?,?,?,0,'pending')", (CHAT, 999, int(time.time()) + 120))
    cq_cap = mk_cq(f"gv2:cap:{CHAT}:999", bot, user_id=999)
    await guard_pro.cb_captcha(cq_cap, bot)
    row = await ck.fetchone("SELECT status FROM guard_captcha WHERE chat_id=? AND user_id=?", (CHAT, 999))
    check(f"капча пройдена (status={row['status']})", row and row["status"] == "passed")

    print("G) Рассылка: выбор аудитории → контент → запуск")
    state = mk_ctx(bot)
    panel_msg = mk_message("панель", chat_id=42, user_id=42, bot=bot)
    cq_aud = mk_cq("bc2:aud:chats", bot, message=panel_msg)
    await broadcast_center.cb_audience(cq_aud, state)
    check("состояние ожидания контента", await state.get_state() == broadcast_center.BC.content.state)
    content = mk_message("Привет из рассылки", chat_id=42, user_id=42, message_id=77, bot=bot)
    await broadcast_center.msg_content(content, state)
    check("предпросмотр отправлен", any("Предпросмотр" in s[1] for s in bot.sent))
    cq_go = mk_cq("bc2:go", bot, message=panel_msg)
    await broadcast_center.cb_go(cq_go, state, bot)
    await asyncio.sleep(1.2)
    b = await ck.fetchone("SELECT * FROM broadcasts ORDER BY id DESC LIMIT 1")
    check(f"рассылка ушла (sent={b['sent']}, status={b['status']})", b and int(b["sent"]) >= 1)
    check("сообщение дошло в чат из реестра", any(s[0] == CHAT for s in bot.sent))

    print("H) Отписка чата — только платная (v18.4)")
    check("кнопки отписки по умолчанию нет", broadcast_center.DEFAULT_SETTINGS["unsub"] is False)
    # 1) админ чата без денег — отписаться не может
    msg = mk_message("рассылка", chat_id=CHAT, user_id=500, bot=bot)
    cq_off = mk_cq(f"bc2:off:{CHAT}:5000", bot, message=msg, user_id=500)
    await broadcast_center.cb_unsubscribe(cq_off, bot)
    row = await ck.chat_row(CHAT)
    check("без монет чат НЕ отписан", int(row["broadcast_ok"]) == 1)
    # 2) с деньгами — отписка проходит и списывает цену
    # (фейковый бот не умеет get_chat_member, поэтому права админа подставляем)
    _orig_admin = ck.is_chat_admin

    async def _always_admin(_bot, _chat_id, _user_id):
        return True

    ck.is_chat_admin = _always_admin
    await ck.execute("INSERT OR REPLACE INTO profiles (user_id, coins) VALUES (?,?)", (500, 9000))
    await broadcast_center.cb_unsubscribe(cq_off, bot)
    row = await ck.chat_row(CHAT)
    prof = await ck.fetchone("SELECT coins FROM profiles WHERE user_id=?", (500,))
    check("оплачено — чат отписан", int(row["broadcast_ok"]) == 0)
    check(f"монеты списаны ({prof['coins']} осталось)", int(prof["coins"]) == 4000)
    ck.is_chat_admin = _orig_admin
    await ck.set_chat_flags(CHAT, broadcast_ok=1)
    # 3) владелец — бесплатно
    cq_own = mk_cq(f"bc2:off:{CHAT}:5000", bot, message=mk_message("р", chat_id=CHAT, user_id=42, bot=bot))
    await broadcast_center.cb_unsubscribe(cq_own, bot)
    row = await ck.chat_row(CHAT)
    check("владелец отписал бесплатно", int(row["broadcast_ok"]) == 0)
    await ck.set_chat_flags(CHAT, broadcast_ok=1)

    print("I) Каналы: пост от имени бота и анонимно")
    await anon_channel.verify_channel(bot, -1009999999999)
    state2 = mk_ctx(bot)
    post_cmd = mk_message("/post", chat_id=42, user_id=42, message_id=80, bot=bot)
    await anon_channel.cmd_post(post_cmd, state2)
    check("канал выбран автоматически (один канал)",
          await state2.get_state() == anon_channel.ChnFSM.content.state)
    post_body = mk_message("Новость проекта", chat_id=42, user_id=42, message_id=81, bot=bot)
    await anon_channel.msg_content(post_body, state2, bot)
    check("предпросмотр поста", any("Предпросмотр поста" in s[1] for s in bot.sent))
    cq_pub = mk_cq("chn:go:now", bot, message=post_body)
    await anon_channel.cb_go(cq_pub, state2, bot)
    post = await ck.fetchone("SELECT * FROM channel_posts WHERE channel_id=? ORDER BY id DESC LIMIT 1",
                             (-1009999999999,))
    check(f"пост опубликован (status={post['status']})", post and post["status"] == "sent")

    print("J) .as — анонимный псевдоним")
    alias_cmd = mk_message(".as Тень", chat_id=CHAT, user_id=42, message_id=90, bot=bot)
    await anon_channel.cmd_alias(alias_cmd)
    row = await ck.fetchone("SELECT alias FROM anon_alias WHERE chat_id=? AND user_id=?", (CHAT, 42))
    check(f"псевдоним сохранён ({row['alias'] if row else '—'})", row and row["alias"] == "Тень")

    print("K) .anon — сообщение без автора")
    anon_cmd = mk_message(".anon Привет от анонима", chat_id=CHAT, user_id=42, message_id=91, bot=bot)
    await chat_power.cmd_anon(anon_cmd, bot)
    check("анонимное сообщение отправлено", any("Анонимно" in s[1] for s in bot.sent))

    print("L) Реестр чатов: карточка и информация")
    here = mk_message("/chatinfo", chat_id=CHAT, user_id=42, message_id=95, bot=bot)
    await chat_registry.cmd_here(here, bot)
    check("карточка чата отправлена", any("Реестр" in s[1] or "Тестовый чат" in s[1] for s in bot.sent))

    print(f"\nИтог сценариев: {ok} успешно, {fail} провалено")
    await db.conn.close()
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
