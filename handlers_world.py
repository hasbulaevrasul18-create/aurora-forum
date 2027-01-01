"""Дополнительный игровой слой Aurora: работа, криминал, ограбления, гонки,
кланы, достижения, задания, сезон и предметы роскоши.
Все функции используют существующую экономику profiles/levels и работают в ЛС и группах.
"""
import random
import time
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup
import config
import levels
from db import db
from utils import fmt_num, esc, mention, safe_edit, msk_now
from vip_system import income_bonus
from media import send_media

router = Router()
GROUPS = F.chat.type.in_({"group", "supergroup"})

WORKS = {
    "taxi": ("🚕 Таксист", 220, 420, 120),
    "developer": ("💻 Разработчик", 350, 700, 180),
    "trader": ("📈 Трейдер", 450, 900, 240),
    "security": ("🛡 Охранник", 300, 620, 160),
}
LUXURY = {
    "yacht": ("🛥 Яхта", 2_500_000),
    "jet": ("✈️ Частный самолёт", 5_000_000),
    "jewelry": ("💎 Коллекция украшений", 1_200_000),
    "penthouse": ("🏙 Пентхаус", 3_500_000),
}


def _clan_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="👑 Мой клан", callback_data="clan:me"), Btn(text="🏆 Топ кланов", callback_data="clan:top")],
        [Btn(text="📜 Задания", callback_data="world:tasks"), Btn(text="🏅 Достижения", callback_data="world:ach")],
        [Btn(text="🌟 Сезон", callback_data="world:season")],
    ])


def _reply_target(m: Message):
    r = m.reply_to_message
    if r and r.from_user and r.from_user.id != m.from_user.id:
        return r.from_user
    return None


async def _record_world_action(uid: int, kind: str) -> None:
    await db.conn.execute(
        "INSERT INTO world_stats(user_id,kind,count) VALUES(?,?,1) "
        "ON CONFLICT(user_id,kind) DO UPDATE SET count=count+1",
        (uid, kind),
    )
    await db.conn.commit()


async def _add_season_points(uid: int, points: int) -> None:
    await db.conn.execute(
        "INSERT INTO season_points(user_id,points) VALUES(?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET points=points+excluded.points",
        (uid, points),
    )
    await db.conn.commit()


@router.message(Command("work", "работа", "заработать"), GROUPS | F.chat.type == "private")
async def cmd_work(m: Message, command: CommandObject):
    uid = m.from_user.id
    key = (command.args or "").strip().lower()
    if key in ("", "help", "помощь"):
        rows = [f"• <code>{k}</code> — {n}: {lo}-{hi} 🪙, откат {cd}с" for k,(n,lo,hi,cd) in WORKS.items()]
        return await m.answer("💼 <b>Работа</b>\n\n" + "\n".join(rows) + "\n\nПример: <code>/work taxi</code>")
    if key not in WORKS:
        return await m.answer("❌ Такой работы нет. Напиши /work для списка.")
    now = int(time.time())
    cur = await db.conn.execute("SELECT until_ts FROM feature_cooldowns WHERE user_id=? AND key=?", (uid, f"work:{key}"))
    row = await cur.fetchone()
    if row and row[0] > now:
        return await m.answer(f"⏳ До следующей смены: <b>{row[0]-now}с</b>")
    name, lo, hi, cd = WORKS[key]
    reward = await income_bonus(uid, random.randint(lo, hi))
    await db.add_coins(uid, reward)
    await levels.add_xp(uid, 8, "work")
    await db.conn.execute("INSERT INTO feature_cooldowns(user_id,key,until_ts) VALUES(?,?,?) ON CONFLICT(user_id,key) DO UPDATE SET until_ts=excluded.until_ts", (uid, f"work:{key}", now+cd))
    await db.conn.commit()
    await _record_world_action(uid, "work")
    bonus = await _progress(uid, "work", 15)
    await m.answer(f"{name}: смена закончена.\n💰 +<b>{fmt_num(reward)} 🪙</b>\n⭐ +8 XP" + (f"\n🎁 Задание дня выполнено: +{fmt_num(bonus)} 🪙" if bonus else ""))


@router.message(Command("crime", "преступление", "ограбить"), GROUPS | F.chat.type == "private")
async def cmd_crime(m: Message, command: CommandObject):
    uid = m.from_user.id
    now = int(time.time())
    cur = await db.conn.execute("SELECT until_ts FROM feature_cooldowns WHERE user_id=? AND key='crime'", (uid,))
    row = await cur.fetchone()
    if row and row[0] > now:
        return await m.answer(f"🚓 Слишком рано. Осталось <b>{row[0]-now}с</b>.")
    risk = random.random()
    if risk < .60:
        reward = random.randint(250, 1500)
        await db.add_coins(uid, reward)
        text = f"🕶 Удачное дело! +<b>{fmt_num(reward)} 🪙</b>"
    elif risk < .85:
        fine = random.randint(100, 700)
        await db.take_coins(uid, fine)
        text = f"🚨 Тебя поймали. Штраф <b>{fmt_num(fine)} 🪙</b>"
    else:
        text = "🕵️ Дело прошло идеально — ты ничего не получил, но и не попался."
    await db.conn.execute("INSERT INTO feature_cooldowns(user_id,key,until_ts) VALUES(?,?,?) ON CONFLICT(user_id,key) DO UPDATE SET until_ts=excluded.until_ts", (uid, "crime", now+900))
    await db.conn.commit()
    await levels.add_xp(uid, 12, "crime")
    await _record_world_action(uid, "crime")
    bonus = await _progress(uid, "crime", 15)
    await m.answer(text + "\n⭐ +12 XP" + (f"\n🎁 Задание дня выполнено: +{fmt_num(bonus)} 🪙" if bonus else ""))


@router.message(Command("rob", "грабить", "налёт"), GROUPS)
async def cmd_rob(m: Message, command: CommandObject):
    target = _reply_target(m)
    if not target:
        return await m.reply("🎯 Ответь на сообщение игрока: <code>/rob</code>")
    if target.id == m.from_user.id:
        return await m.reply("🤨 Себя ограбить нельзя.")
    now = int(time.time())
    cur = await db.conn.execute("SELECT until_ts FROM feature_cooldowns WHERE user_id=? AND key='rob'", (m.from_user.id,))
    row = await cur.fetchone()
    if row and row[0] > now:
        return await m.reply(f"⏳ Следующий налёт через <b>{row[0]-now}с</b>.")
    prof = await db.get_profile(target.id)
    if prof["coins"] < 100:
        return await m.reply("💸 У цели слишком мало монет для ограбления.")
    await db.conn.execute("INSERT INTO feature_cooldowns(user_id,key,until_ts) VALUES(?,?,?) ON CONFLICT(user_id,key) DO UPDATE SET until_ts=excluded.until_ts", (m.from_user.id, "rob", now+1800))
    if random.random() < .35:
        amount = max(1, min(prof["coins"]//4, random.randint(100, 2500)))
        if await db.take_coins(target.id, amount):
            await db.add_coins(m.from_user.id, amount)
            await db.conn.commit()
            return await m.reply(f"🥷 {mention(m.from_user.id,m.from_user.full_name)} ограбил {mention(target.id,target.full_name)} на <b>{fmt_num(amount)} 🪙</b>!")
    await db.conn.commit()
    await db.add_coins(m.from_user.id, 0)
    await m.reply(f"🚔 {mention(m.from_user.id,m.from_user.full_name)} провалил налёт на {mention(target.id,target.full_name)}.")


@router.message(Command("race", "гонка", "гонки"), GROUPS)
async def cmd_race(m: Message):
    target = _reply_target(m)
    if not target:
        return await m.reply("🏎 Ответь на сообщение соперника: <code>/race</code>")
    if target.id == m.from_user.id:
        return await m.reply("❌ Нужен соперник.")
    a = await db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (m.from_user.id,)); cars_a = await a.fetchall()
    b = await db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?", (target.id,)); cars_b = await b.fetchall()
    if not cars_a or not cars_b:
        return await m.reply("🚗 Для гонки обоим игрокам нужна хотя бы одна машина. /cars")
    score_a = random.randint(1, 100) + len(cars_a)*3
    score_b = random.randint(1, 100) + len(cars_b)*3
    winner, loser = (m.from_user, target) if score_a >= score_b else (target, m.from_user)
    prize = random.randint(300, 1500)
    await db.add_coins(winner.id, prize)
    await levels.add_xp(winner.id, 20, "race")
    await _add_season_points(winner.id, 10)
    await m.reply(f"🏁 <b>Гонка окончена!</b>\n🏆 Победитель: {mention(winner.id,winner.full_name)}\n💰 +{fmt_num(prize)} 🪙\n⭐ +20 XP\n🚘 Бонус за гараж учитывался.")


@router.message(Command("trade", "обмен", "торг"), GROUPS)
async def cmd_trade(m: Message, command: CommandObject):
    target = _reply_target(m)
    if not target:
        return await m.reply("🤝 Ответь на сообщение игрока и напиши <code>/trade 500</code> — предложить ему 500 🪙")
    try:
        amount = int((command.args or "").strip())
    except ValueError:
        amount = 0
    if amount <= 0 or amount > 1_000_000_000:
        return await m.reply("❌ Укажи сумму, например <code>/trade 500</code>.")
    ok, trade_id = await db.create_trade_offer(m.from_user.id, target.id, amount)
    if not ok:
        return await m.reply("❌ У тебя недостаточно монет.")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="✅ Принять", callback_data=f"trade:y:{trade_id}"),
         Btn(text="❌ Отказаться", callback_data=f"trade:n:{trade_id}")]
    ])
    await send_media(
        m, "trade",
        f"🤝 {mention(m.from_user.id,m.from_user.full_name)} предлагает "
        f"{mention(target.id,target.full_name)} <b>{fmt_num(amount)} 🪙</b>. "
        "Предложение действует 5 минут.",
        kb,
    )


@router.callback_query(F.data.startswith("trade:"))
async def cb_trade(cq: CallbackQuery):
    try:
        _, act, raw_id = cq.data.split(":")
        trade_id = int(raw_id)
    except (ValueError, TypeError):
        return await cq.answer("Некорректное предложение", show_alert=True)
    if act not in {"y", "n"}:
        return await cq.answer("Неизвестное действие", show_alert=True)
    ok, status, amount = await db.resolve_trade_offer(
        trade_id, cq.from_user.id, "accept" if act == "y" else "reject"
    )
    if not ok:
        return await cq.answer(status, show_alert=True)
    if status == "accepted":
        await safe_edit(cq.message, f"✅ Обмен принят. Получено <b>{fmt_num(amount)} 🪙</b>")
        await cq.answer("Готово")
    elif status == "rejected":
        await safe_edit(cq.message, "❌ Обмен отклонён. Монеты возвращены отправителю.")
        await cq.answer("Монеты возвращены отправителю")
    else:
        await safe_edit(cq.message, "⌛ Предложение истекло. Монеты возвращены отправителю.")
        await cq.answer("Срок истёк")


@router.message(Command("clan", "клан", "гильдия"), GROUPS)
async def cmd_clan(m: Message, command: CommandObject):
    args=(command.args or "").strip().split()
    uid=m.from_user.id
    if not args:
        return await send_media(m, "clans", "👑 <b>Кланы</b>\n\n<code>/clan create Название</code> — создать\n<code>/clan join ID</code> — вступить\n<code>/clan leave</code> — выйти\n<code>/clan info</code> — мой клан\n<code>/clan top</code> — рейтинг\n<code>/clan deposit 1000</code> — пополнить казну",_clan_kb())
    sub=args[0].lower()
    cur=await db.conn.execute("SELECT * FROM clans WHERE chat_id=? AND (owner_id=? OR id IN (SELECT clan_id FROM clan_members WHERE chat_id=? AND user_id=?)) ORDER BY id LIMIT 1",(m.chat.id,uid,m.chat.id,uid)); mine=await cur.fetchone()
    if sub=="create":
        name=" ".join(args[1:]).strip()[:32]
        if not name:return await m.reply("❌ Укажи название.")
        if mine:return await m.reply("❌ Ты уже в клане.")
        if not await db.take_coins(uid,50000):return await m.reply("❌ Создание клана стоит 50 000 🪙")
        await db.conn.execute("INSERT INTO clans(chat_id,name,owner_id,treasury,created_at) VALUES(?,?,?,?,?)",(m.chat.id,name,uid,0,int(time.time())))
        cur=await db.conn.execute("SELECT last_insert_rowid()"); cid=(await cur.fetchone())[0]
        await db.conn.execute("INSERT INTO clan_members(chat_id,clan_id,user_id,role,joined_at) VALUES(?,?,?,?,?)",(m.chat.id,cid,uid,"owner",int(time.time())))
        for priority, (rank_key, title) in enumerate((("owner","Глава"),("deputy","Заместитель"),("officer","Офицер"),("veteran","Ветеран"),("member","Участник")), start=1):
            await db.conn.execute("INSERT OR IGNORE INTO clan_ranks(clan_id,rank_key,title,salary,permissions,priority) VALUES(?,?,?,0,'[]',?)",(cid,rank_key,title,priority))
        await db.conn.commit(); return await m.reply(f"👑 Клан <b>{esc(name)}</b> создан. ID: <code>{cid}</code>\nВ клане доступны 5 рангов и отдельная зарплата для каждого: /clan_salary")
    if sub=="join":
        if mine:return await m.reply("❌ Ты уже в клане.")
        try: cid=int(args[1])
        except: return await m.reply("❌ Укажи ID клана.")
        cur=await db.conn.execute("SELECT 1 FROM clans WHERE id=? AND chat_id=?",(cid,m.chat.id));
        if not await cur.fetchone():return await m.reply("❌ Клан не найден в этом чате.")
        await db.conn.execute("INSERT OR IGNORE INTO clan_members(chat_id,clan_id,user_id,role,joined_at) VALUES(?,?,?,?,?)",(m.chat.id,cid,uid,"member",int(time.time()))); await db.conn.commit(); return await m.reply("✅ Ты вступил в клан.")
    if sub=="leave":
        if not mine:return await m.reply("❌ Ты не состоишь в клане.")
        if mine["owner_id"]==uid:return await m.reply("❌ Владелец должен передать клан или удалить его.")
        await db.conn.execute("DELETE FROM clan_members WHERE chat_id=? AND user_id=?",(m.chat.id,uid)); await db.conn.commit(); return await m.reply("👋 Ты вышел из клана.")
    if sub in ("info","me"):
        if not mine:return await m.reply("❌ Ты не в клане.")
        cur=await db.conn.execute("SELECT COUNT(*) n FROM clan_members WHERE clan_id=?",(mine["id"],)); n=(await cur.fetchone())[0]
        return await m.reply(f"👑 <b>{esc(mine['name'])}</b>\nID: <code>{mine['id']}</code>\n👥 Участников: <b>{n}</b>\n🏦 Казна: <b>{fmt_num(mine['treasury'])}</b> 🪙")
    if sub=="top":
        cur=await db.conn.execute("SELECT name,treasury,(SELECT COUNT(*) FROM clan_members cm WHERE cm.clan_id=c.id) members FROM clans c WHERE chat_id=? ORDER BY treasury DESC LIMIT 10",(m.chat.id,)); rows=await cur.fetchall()
        return await m.answer("🏆 <b>Топ кланов</b>\n\n"+"\n".join(f"{i+1}. {esc(r['name'])} — {fmt_num(r['treasury'])} 🪙 • {r['members']} 👥" for i,r in enumerate(rows)) if rows else "Пока кланов нет.")
    if sub=="deposit":
        if not mine:return await m.reply("❌ Ты не в клане.")
        try: amount=int(args[1])
        except: return await m.reply("❌ Укажи сумму.")
        if amount<=0 or not await db.take_coins(uid,amount):return await m.reply("❌ Недостаточно монет.")
        await db.conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?",(amount,mine['id'])); await db.conn.commit(); return await m.reply(f"🏦 В казну внесено <b>{fmt_num(amount)} 🪙</b>")
    return await m.reply("❌ Неизвестная команда клана. /clan")


@router.callback_query(F.data=="clan:me")
async def cb_clan_me(cq:CallbackQuery):
    await cq.message.answer("👑 Используй <code>/clan info</code> или <code>/clan top</code> в этом чате."); await cq.answer()

@router.callback_query(F.data=="clan:top")
async def cb_clan_top(cq:CallbackQuery):
    await cq.message.answer("🏆 Топ кланов: <code>/clan top</code>"); await cq.answer()


@router.message(Command("luxury", "роскошь", "богатство"), F.chat.type.in_({"private","group","supergroup"}))
async def cmd_luxury(m:Message, command:CommandObject):
    args=(command.args or "").strip().lower()
    if not args:
        return await send_media(m, "house_luxury", "💎 <b>Роскошь</b>\n\n"+"\n".join(f"<code>{k}</code> — {n}: {fmt_num(p)} 🪙" for k,(n,p) in LUXURY.items())+"\n\nКупить: <code>/luxury yacht</code>")
    if args not in LUXURY:return await m.answer("❌ Такого предмета нет.")
    n,p=LUXURY[args]
    cur=await db.conn.execute("SELECT 1 FROM luxury WHERE user_id=? AND item_key=?",(m.from_user.id,args))
    if await cur.fetchone():return await m.answer("ℹ️ Это уже есть у тебя.")
    if not await db.take_coins(m.from_user.id,p):return await m.answer(f"❌ Нужно {fmt_num(p)} 🪙")
    await db.conn.execute("INSERT INTO luxury(user_id,item_key,bought_at) VALUES(?,?,?)",(m.from_user.id,args,int(time.time()))); await db.conn.commit(); await m.answer(f"💎 Куплено: <b>{n}</b>")


@router.message(Command("achievements", "ach", "достижения"), F.chat.type.in_({"private","group","supergroup"}))
async def cmd_ach(m:Message):
    uid=m.from_user.id
    cur=await db.conn.execute("SELECT key FROM achievements WHERE user_id=?",(uid,)); done={r[0] for r in await cur.fetchall()}
    prof=await db.get_profile(uid)
    checks=[("rich","💰 Миллионер",prof['coins']>=1_000_000),("work10","💼 Десять смен",await _count(uid,'work')>=10),("crime10","🕶 Десять дел",await _count(uid,'crime')>=10)]
    new=[]
    for key,name,ok in checks:
        if ok and key not in done:
            await db.conn.execute("INSERT OR IGNORE INTO achievements(user_id,key,unlocked_at) VALUES(?,?,?)",(uid,key,int(time.time()))); new.append(name)
    if new: await db.conn.commit()
    cur=await db.conn.execute("SELECT key FROM achievements WHERE user_id=?",(uid,)); unlocked={r[0] for r in await cur.fetchall()}
    return await send_media(m, "achievements", "🏅 <b>Достижения</b>\n\n"+"\n".join(("✅ " if k in unlocked else "⬜ ")+name for k,name,_ in checks)+(f"\n\n🎉 Новые: {', '.join(new)}" if new else ""))


async def _count(uid,key):
    cur = await db.conn.execute(
        "SELECT count FROM world_stats WHERE user_id=? AND kind=?", (uid, key)
    )
    row = await cur.fetchone()
    return int(row["count"] or 0) if row else 0

async def _progress(uid, kind, points=10):
    day=msk_now().date().isoformat()
    await db.conn.execute("INSERT OR IGNORE INTO daily_tasks(user_id,day) VALUES(?,?)",(uid,day))
    await db.conn.execute(f"UPDATE daily_tasks SET {kind}=1 WHERE user_id=? AND day=?",(uid,day))
    await db.conn.execute("INSERT OR IGNORE INTO season_points(user_id,points) VALUES(?,0)",(uid,))
    await db.conn.execute("UPDATE season_points SET points=points+? WHERE user_id=?",(points,uid))
    cur=await db.conn.execute("SELECT work,crime,done FROM daily_tasks WHERE user_id=? AND day=?",(uid,day)); r=await cur.fetchone()
    bonus=0
    if r and r["work"] and r["crime"] and not r["done"]:
        await db.conn.execute("UPDATE daily_tasks SET done=1 WHERE user_id=? AND day=?",(uid,day))
        await db.conn.execute("UPDATE season_points SET points=points+10 WHERE user_id=?",(uid,))
        bonus=await income_bonus(uid,1200)
        await db.add_coins(uid,bonus)
    await db.conn.commit()
    return bonus

@router.message(Command("tasks", "задания", "квесты"), F.chat.type.in_({"private","group","supergroup"}))
async def cmd_tasks(m:Message):
    today=msk_now().date().isoformat()
    cur=await db.conn.execute("SELECT work,crime,done FROM daily_tasks WHERE user_id=? AND day=?",(m.from_user.id,today)); r=await cur.fetchone()
    if not r:
        return await send_media(m, "events", "📜 <b>Задания дня</b>\n\n💼 Выполни 1 работу\n🕶 Соверши 1 дело\n\n🎁 За выполнение обоих заданий: базовая награда <b>+1 200 🪙</b>; VIP получает +25%.")
    return await send_media(m, "events", f"📜 <b>Задания дня</b>\n\n💼 Работа: {'✅' if r['work'] else '⬜'}\n🕶 Дело: {'✅' if r['crime'] else '⬜'}\n🎁 Награда: {'получена' if r['done'] else 'ожидает выполнения'}")

@router.message(Command("season", "сезон", "pass"), F.chat.type.in_({"private","group","supergroup"}))
async def cmd_season(m:Message):
    cur=await db.conn.execute("SELECT points FROM season_points WHERE user_id=?",(m.from_user.id,)); r=await cur.fetchone(); pts=r[0] if r else 0
    lvl=pts//100+1
    return await send_media(m, "events", f"🌟 <b>Сезон Гриши AI</b>\n\nОчки: <b>{pts}</b>\nУровень сезона: <b>{lvl}</b>\n\nРабота, преступления, гонки и задания дают сезонные очки.")


@router.callback_query(F.data=="world:tasks")
async def cb_tasks(cq:CallbackQuery): await cq.message.answer("📜 Открыть задания: <code>/tasks</code>"); await cq.answer()
@router.callback_query(F.data=="world:ach")
async def cb_ach(cq:CallbackQuery): await cq.message.answer("🏅 Открыть достижения: <code>/achievements</code>"); await cq.answer()
@router.callback_query(F.data=="world:season")
async def cb_season(cq:CallbackQuery): await cq.message.answer("🌟 Открыть сезон: <code>/season</code>"); await cq.answer()
