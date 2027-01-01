"""Additional explicit clan management commands. Does not install chat automation."""
import time
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from db import db
from utils import esc, fmt_num

router = Router()

class ClanSalaryFSM(StatesGroup):
    amount = State()

RANKS = {
    "owner": "Глава",
    "deputy": "Заместитель",
    "officer": "Офицер",
    "veteran": "Ветеран",
    "member": "Участник",
}
GROUPS = F.chat.type.in_({"group", "supergroup"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS clan_applications (
 id INTEGER PRIMARY KEY AUTOINCREMENT, clan_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
 user_id INTEGER NOT NULL, status TEXT DEFAULT 'pending', created_at INTEGER NOT NULL,
 decided_at INTEGER DEFAULT 0, decided_by INTEGER DEFAULT 0, UNIQUE(clan_id,user_id,status)
);
CREATE TABLE IF NOT EXISTS clan_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT, clan_id INTEGER NOT NULL, actor_id INTEGER NOT NULL,
 action TEXT NOT NULL, details TEXT DEFAULT '', created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS clan_shop (
 item_key TEXT PRIMARY KEY, title TEXT NOT NULL, price INTEGER NOT NULL, effect TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS clan_war_contributions (
 war_id INTEGER NOT NULL, user_id INTEGER NOT NULL, clan_id INTEGER NOT NULL, created_at INTEGER NOT NULL,
 PRIMARY KEY(war_id,user_id)
);
CREATE TABLE IF NOT EXISTS clan_quest_contributions (
 quest_id INTEGER NOT NULL, user_id INTEGER NOT NULL, created_at INTEGER NOT NULL,
 PRIMARY KEY(quest_id,user_id)
);
CREATE TABLE IF NOT EXISTS clan_payroll_runs (
 clan_id INTEGER NOT NULL, period_key TEXT NOT NULL, total INTEGER NOT NULL,
 actor_id INTEGER NOT NULL, paid_at INTEGER NOT NULL, PRIMARY KEY(clan_id,period_key)
);
"""

async def init_clan_expansion():
    await db.conn.executescript(SCHEMA)
    # Exactly five configurable payroll ranks per clan. Existing role values remain intact.
    async with db.conn.execute("SELECT id FROM clans") as cur:
        clan_rows = await cur.fetchall()
    for clan_row in clan_rows:
        cid = int(clan_row["id"])
        for priority, (rank_key, title) in enumerate(RANKS.items(), start=1):
            await db.conn.execute(
                "INSERT OR IGNORE INTO clan_ranks(clan_id,rank_key,title,salary,permissions,priority) VALUES(?,?,?,0,'[]',?)",
                (cid, rank_key, title, priority))
    seeds = [
        ("member_slot", "Дополнительное место", 25000, "member_limit+2"),
        ("war_bonus", "Военное усиление", 75000, "war_bonus+1"),
    ]
    for row in seeds:
        await db.conn.execute("INSERT OR IGNORE INTO clan_shop(item_key,title,price,effect) VALUES(?,?,?,?)", row)
    await db.conn.commit()

async def _my_clan(chat_id: int, uid: int):
    async with db.conn.execute(
        "SELECT c.*,cm.role FROM clans c JOIN clan_members cm ON cm.clan_id=c.id "
        "WHERE c.chat_id=? AND cm.user_id=? LIMIT 1", (chat_id, uid)
    ) as cur:
        return await cur.fetchone()

async def _history(cid: int, uid: int, action: str, details: str = ""):
    await db.conn.execute("INSERT INTO clan_history(clan_id,actor_id,action,details,created_at) VALUES(?,?,?,?,?)",
                          (cid, uid, action, details[:500], int(time.time())))

@router.message(Command("clanpanel"), GROUPS)
async def clan_panel(m: Message):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Ты не состоишь в клане. Создай клан через /clan create Название или подай заявку через /clan_apply ID.")
    buttons=[
        [Btn(text="📨 Заявки",callback_data="clanx:panel:apps"),Btn(text="🏦 Казна",callback_data="clanx:panel:treasury")],
        [Btn(text="⚔️ Войны",callback_data="clanx:panel:wars"),Btn(text="🛍 Магазин",callback_data="clanx:panel:shop")],
        [Btn(text="💸 Зарплаты 5 рангов",callback_data="clanx:salary:menu")],
        [Btn(text="📜 История",callback_data="clanx:panel:history")],
    ]
    await m.answer(f"👑 <b>{esc(clan['name'])}</b>\nID: <code>{clan['id']}</code> · Роль: <b>{esc(clan['role'])}</b>\nКазна: <b>{fmt_num(clan['treasury'])} 🪙</b>",reply_markup=Kb(inline_keyboard=buttons))

@router.message(Command("clan_apply"), GROUPS)
async def clan_apply(m: Message, command: CommandObject):
    try: cid = int((command.args or "").strip())
    except ValueError: return await m.reply("Использование: <code>/clan_apply ID_клана</code>")
    if await _my_clan(m.chat.id, m.from_user.id): return await m.reply("Ты уже состоишь в клане.")
    async with db.conn.execute("SELECT id,name FROM clans WHERE id=? AND chat_id=?", (cid, m.chat.id)) as cur: clan = await cur.fetchone()
    if not clan: return await m.reply("Клан не найден в этом чате.")
    await db.conn.execute("INSERT OR IGNORE INTO clan_applications(clan_id,chat_id,user_id,status,created_at) VALUES(?,?,?,'pending',?)",
                          (cid, m.chat.id, m.from_user.id, int(time.time())))
    await db.conn.commit()
    await m.reply(f"📨 Заявка в клан <b>{esc(clan['name'])}</b> отправлена. Лидер может посмотреть её командой /clan_apps.")

@router.message(Command("clan_apps"), GROUPS)
async def clan_apps(m: Message):
    clan = await _my_clan(m.chat.id, m.from_user.id)
    if not clan or clan["role"] not in ("owner", "leader", "deputy"):
        return await m.reply("Только лидер и заместитель могут рассматривать заявки.")
    async with db.conn.execute("SELECT id,user_id,created_at FROM clan_applications WHERE clan_id=? AND status='pending' ORDER BY id LIMIT 15", (clan['id'],)) as cur: rows = await cur.fetchall()
    if not rows: return await m.reply("Новых заявок нет.")
    buttons=[]; lines=[f"📨 <b>Заявки в {esc(clan['name'])}</b>"]
    for r in rows:
        lines.append(f"\n#{r['id']} · игрок <code>{r['user_id']}</code>")
        buttons.append([Btn(text=f"✅ Принять {r['user_id']}", callback_data=f"clanx:accept:{r['id']}"), Btn(text=f"❌ Отклонить {r['user_id']}", callback_data=f"clanx:reject:{r['id']}")])
    await m.answer("\n".join(lines), reply_markup=Kb(inline_keyboard=buttons))

@router.callback_query(F.data.startswith("clanx:"))
async def clan_application_decision(cq, state: FSMContext):
    parts=cq.data.split(":"); action=parts[1]
    if action == "salary" and len(parts) >= 3 and parts[2] == "menu":
        clan = await _my_clan(cq.message.chat.id, cq.from_user.id)
        if not clan or clan["role"] not in ("owner", "leader"):
            return await cq.answer("Настраивать зарплаты может только глава клана.", show_alert=True)
        async with db.conn.execute("SELECT rank_key,title,salary FROM clan_ranks WHERE clan_id=? ORDER BY priority", (clan["id"],)) as cur:
            ranks = await cur.fetchall()
        rows = [[Btn(text=f"{r['title']}: {fmt_num(r['salary'])} 🪙", callback_data=f"clanx:salary:edit:{r['rank_key']}")] for r in ranks]
        rows.append([Btn(text="💸 Выплатить всем", callback_data="clanx:salary:pay")])
        return await cq.message.answer("💸 <b>Зарплаты клана</b>\nВыбери один из пяти рангов, чтобы изменить его зарплату:", reply_markup=Kb(inline_keyboard=rows))
    if action == "salary" and len(parts) >= 4 and parts[2] == "edit":
        clan = await _my_clan(cq.message.chat.id, cq.from_user.id)
        rank_key = parts[3]
        if not clan or clan["role"] not in ("owner", "leader") or rank_key not in RANKS:
            return await cq.answer("Недоступно", show_alert=True)
        await state.update_data(clan_id=int(clan["id"]), rank_key=rank_key)
        await state.set_state(ClanSalaryFSM.amount)
        await cq.message.answer(f"Введи новую зарплату для ранга «{RANKS[rank_key]}» целым числом от 0 до 1 000 000:")
        await cq.answer()
        return
    if action == "salary" and len(parts) >= 3 and parts[2] == "pay":
        return await _payroll_callback(cq)
    if action == "panel":
        section=parts[2] if len(parts)>2 else "home"
        clan=await _my_clan(cq.message.chat.id,cq.from_user.id)
        if not clan: return await cq.answer("Ты не состоишь в клане",show_alert=True)
        if section == "home":
            return await cq.answer()
        if section == "apps":
            if clan['role'] not in ('owner','leader','deputy'): return await cq.answer("Нет прав",show_alert=True)
            async with db.conn.execute("SELECT id,user_id FROM clan_applications WHERE clan_id=? AND status='pending' ORDER BY id LIMIT 10",(clan['id'],)) as cur: rows=await cur.fetchall()
            buttons=[[Btn(text=f"✅ {r['user_id']}",callback_data=f"clanx:accept:{r['id']}"),Btn(text=f"❌ {r['user_id']}",callback_data=f"clanx:reject:{r['id']}")] for r in rows]
            return await cq.message.answer("📨 Заявки: " + (", ".join(str(r['user_id']) for r in rows) if rows else "нет"),reply_markup=Kb(inline_keyboard=buttons) if buttons else None)
        if section == "treasury":
            async with db.conn.execute("SELECT operation,amount,reason,created_at FROM clan_wallet_log WHERE clan_id=? ORDER BY id DESC LIMIT 10",(clan['id'],)) as cur: rows=await cur.fetchall()
            text=f"🏦 Казна: <b>{fmt_num(clan['treasury'])} 🪙</b>\n"+"\n".join(f"{r['operation']} · {fmt_num(r['amount'])}" for r in rows)
            return await cq.message.answer(text)
        if section == "wars":
            async with db.conn.execute("SELECT id,attacker_id,defender_id,status,attacker_score,defender_score FROM clan_wars WHERE attacker_id=? OR defender_id=? ORDER BY id DESC LIMIT 10",(clan['id'],clan['id'])) as cur: rows=await cur.fetchall()
            text="⚔️ Войны:\n"+"\n".join(f"#{r['id']} {r['attacker_id']}:{r['defender_id']} · {r['status']} · {r['attacker_score']}:{r['defender_score']}" for r in rows)
            return await cq.message.answer(text if rows else "Войн пока нет.")
        if section == "shop":
            async with db.conn.execute("SELECT item_key,title,price FROM clan_shop ORDER BY price") as cur: rows=await cur.fetchall()
            text="🛍 Магазин:\n"+"\n".join(f"{r['item_key']} — {r['title']}: {fmt_num(r['price'])}" for r in rows)
            buttons=[[Btn(text=f"Купить: {r['title']} · {fmt_num(r['price'])}",callback_data=f"clanx:buy:{r['item_key']}")] for r in rows] if clan['role'] in ('owner','leader') else []
            return await cq.message.answer(text,reply_markup=Kb(inline_keyboard=buttons) if buttons else None)
        if section == "history":
            async with db.conn.execute("SELECT actor_id,action,details FROM clan_history WHERE clan_id=? ORDER BY id DESC LIMIT 10",(clan['id'],)) as cur: rows=await cur.fetchall()
            text="📜 История:\n"+"\n".join(f"{r['actor_id']} · {esc(r['action'])} · {esc(r['details'])}" for r in rows)
            return await cq.message.answer(text if rows else "История пока пуста.")
        return await cq.answer("Раздел не найден",show_alert=True)
    if action == 'buy':
        key=parts[2] if len(parts)>2 else ''
        clan=await _my_clan(cq.message.chat.id,cq.from_user.id)
        if not clan or clan['role'] not in ('owner','leader'):
            return await cq.answer("Покупать улучшения может лидер",show_alert=True)
        async with db.conn.execute("SELECT * FROM clan_shop WHERE item_key=?",(key,)) as cur: item=await cur.fetchone()
        if not item: return await cq.answer("Товар не найден",show_alert=True)
        await db.conn.execute("BEGIN IMMEDIATE")
        try:
            cur=await db.conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?",(item['price'],clan['id'],item['price']))
            if cur.rowcount!=1:
                await db.conn.rollback(); return await cq.answer("В казне недостаточно средств",show_alert=True)
            if key=='member_slot':
                await db.conn.execute("INSERT INTO clan_upgrades(clan_id,level,member_limit) VALUES(?,1,12) ON CONFLICT(clan_id) DO UPDATE SET member_limit=member_limit+2",(clan['id'],))
            elif key=='war_bonus':
                await db.conn.execute("INSERT INTO clan_upgrades(clan_id,level,war_bonus) VALUES(?,1,1) ON CONFLICT(clan_id) DO UPDATE SET war_bonus=war_bonus+1",(clan['id'],))
            await _history(clan['id'],cq.from_user.id,'shop_purchase',key)
            await db.conn.commit()
        except Exception:
            await db.conn.rollback(); raise
        await cq.answer("Улучшение куплено")
        return await cq.message.answer(f"✅ Куплено: {esc(item['title'])}")
    if action not in ('accept','reject'):
        return await cq.answer("Неизвестное действие",show_alert=True)
    try: aid=int(parts[2])
    except (ValueError,IndexError): return await cq.answer("Некорректная заявка", show_alert=True)
    async with db.conn.execute("SELECT * FROM clan_applications WHERE id=? AND status='pending'", (aid,)) as cur: app=await cur.fetchone()
    if not app: return await cq.answer("Заявка уже обработана", show_alert=True)
    clan=await _my_clan(int(app['chat_id']), cq.from_user.id)
    if not clan or clan['id']!=app['clan_id'] or clan['role'] not in ('owner','leader','deputy'):
        return await cq.answer("Нет прав", show_alert=True)
    now=int(time.time())
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        async with db.conn.execute("SELECT status FROM clan_applications WHERE id=?", (aid,)) as cur: fresh=await cur.fetchone()
        if not fresh or fresh['status']!='pending':
            await db.conn.rollback(); return await cq.answer("Заявка уже обработана", show_alert=True)
        status='accepted' if action=='accept' else 'rejected'
        await db.conn.execute("UPDATE clan_applications SET status=?,decided_at=?,decided_by=? WHERE id=?", (status,now,cq.from_user.id,aid))
        if action=='accept':
            async with db.conn.execute("SELECT COUNT(*) n FROM clan_members WHERE clan_id=?", (app['clan_id'],)) as cur: count=(await cur.fetchone())['n']
            async with db.conn.execute("SELECT member_limit FROM clan_upgrades WHERE clan_id=?", (app['clan_id'],)) as cur: up=await cur.fetchone()
            limit=int(up['member_limit']) if up else 10
            if count>=limit:
                await db.conn.rollback(); return await cq.answer("В клане нет свободных мест", show_alert=True)
            await db.conn.execute("INSERT OR IGNORE INTO clan_members(chat_id,clan_id,user_id,role,joined_at) VALUES(?,?,?,'member',?)", (app['chat_id'],app['clan_id'],app['user_id'],now))
        await _history(app['clan_id'],cq.from_user.id,f"application_{status}",f"user={app['user_id']}")
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await cq.answer("Заявка принята" if action=='accept' else "Заявка отклонена")
    try: await cq.bot.send_message(app['user_id'], "✅ Твою заявку в клан приняли." if action=='accept' else "Заявку в клан отклонили.")
    except Exception: pass
    try: await cq.message.edit_reply_markup(reply_markup=None)
    except Exception: pass

@router.message(Command("clan_withdraw"), GROUPS)
async def clan_withdraw(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader','deputy'): return await m.reply("Нет прав на снятие средств.")
    try: amount=int((command.args or '').strip())
    except ValueError: return await m.reply("Использование: <code>/clan_withdraw 1000</code>")
    if amount<=0: return await m.reply("Сумма должна быть положительной.")
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        cur=await db.conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?",(amount,clan['id'],amount))
        if cur.rowcount!=1:
            await db.conn.rollback(); return await m.reply("В казне недостаточно средств.")
        await db.conn.execute("INSERT OR IGNORE INTO profiles(user_id,coins) VALUES(?,0)",(m.from_user.id,))
        await db.conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?",(amount,m.from_user.id))
        await db.conn.execute("INSERT INTO clan_wallet_log(clan_id,user_id,operation,amount,reason,created_at) VALUES(?,?,?,?,?,?)",(clan['id'],m.from_user.id,'withdraw',amount,'withdrawal by authorized officer',int(time.time())))
        await _history(clan['id'],m.from_user.id,'treasury_withdraw',str(amount))
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await m.reply(f"🏦 Из казны выдано {fmt_num(amount)} 🪙")

@router.message(Command("clan_upgrade"), GROUPS)
async def clan_upgrade(m: Message):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Улучшать клан может только лидер.")
    cost=100000
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        async with db.conn.execute("SELECT level FROM clan_upgrades WHERE clan_id=?",(clan['id'],)) as cur: up=await cur.fetchone()
        level=int(up['level']) if up else 1
        if level>=10: await db.conn.rollback(); return await m.reply("Максимальный уровень клана — 10.")
        cur=await db.conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?",(cost,clan['id'],cost))
        if cur.rowcount!=1: await db.conn.rollback(); return await m.reply(f"Нужно {fmt_num(cost)} 🪙 в казне.")
        await db.conn.execute("INSERT INTO clan_upgrades(clan_id,level,xp,member_limit) VALUES(?,?,0,?) ON CONFLICT(clan_id) DO UPDATE SET level=level+1,member_limit=member_limit+2",(clan['id'],level+1,12))
        await _history(clan['id'],m.from_user.id,'upgrade',f'level={level+1};cost={cost}')
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await m.reply(f"⬆️ Клан улучшен до уровня {level+1}. Лимит участников увеличен на 2.")

@router.message(Command("clan_history"), GROUPS)
async def clan_history(m: Message):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Ты не состоишь в клане.")
    async with db.conn.execute("SELECT actor_id,action,details,created_at FROM clan_history WHERE clan_id=? ORDER BY id DESC LIMIT 15",(clan['id'],)) as cur: rows=await cur.fetchall()
    if not rows: return await m.reply("История пока пуста.")
    lines=[f"📜 <b>История клана {esc(clan['name'])}</b>"]
    for r in rows: lines.append(f"\n{time.strftime('%d.%m %H:%M',time.localtime(r['created_at']))} · <code>{r['actor_id']}</code> · {esc(r['action'])} · {esc(r['details'])}")
    await m.answer("\n".join(lines))


@router.message(ClanSalaryFSM.amount, GROUPS)
async def clan_salary_amount(m: Message, state: FSMContext):
    data = await state.get_data()
    clan_id = int(data.get("clan_id", 0))
    rank_key = str(data.get("rank_key", ""))
    if rank_key not in RANKS:
        await state.clear()
        return await m.reply("Настройка зарплаты устарела. Открой /clan_salary заново.")
    async with db.conn.execute("SELECT owner_id FROM clans WHERE id=? AND chat_id=?", (clan_id, m.chat.id)) as cur:
        clan = await cur.fetchone()
    if not clan or int(clan["owner_id"]) != int(m.from_user.id):
        await state.clear()
        return await m.reply("Изменять зарплаты может только глава этого клана.")
    try:
        amount = int((m.text or "").strip())
    except ValueError:
        return await m.reply("Введи целое число от 0 до 1 000 000.")
    if not 0 <= amount <= 1_000_000:
        return await m.reply("Сумма должна быть от 0 до 1 000 000.")
    await db.conn.execute(
        "INSERT INTO clan_ranks(clan_id,rank_key,title,salary,permissions,priority) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(clan_id,rank_key) DO UPDATE SET title=excluded.title,salary=excluded.salary",
        (clan_id, rank_key, RANKS[rank_key], amount, "[]", list(RANKS).index(rank_key)+1))
    await _history(clan_id, m.from_user.id, "salary_set", f"rank={rank_key};amount={amount}")
    await db.conn.commit()
    await state.clear()
    await m.reply(f"✅ Зарплата ранга «{RANKS[rank_key]}» установлена: <b>{fmt_num(amount)} 🪙</b>.\nНастроить остальные: /clan_salary")

@router.message(Command("clan_salary"), GROUPS)
async def clan_salary(m: Message, command: CommandObject):
    clan = await _my_clan(m.chat.id, m.from_user.id)
    if not clan or clan['role'] not in ('owner', 'leader'):
        return await m.reply("Настраивать зарплаты может только глава клана.")
    parts = (command.args or '').split()
    if len(parts) == 0:
        async with db.conn.execute("SELECT rank_key,title,salary FROM clan_ranks WHERE clan_id=? ORDER BY priority", (clan['id'],)) as cur:
            rows = await cur.fetchall()
        buttons = [[Btn(text=f"{r['title']}: {fmt_num(r['salary'])} 🪙", callback_data=f"clanx:salary:edit:{r['rank_key']}")] for r in rows]
        buttons.append([Btn(text="💸 Выплатить зарплаты", callback_data="clanx:salary:pay")])
        return await m.reply("💸 <b>Зарплаты клана</b>\nВсего пять рангов. Для настройки нажми на нужный ранг или используй /clan_salary rank сумма.", reply_markup=Kb(inline_keyboard=buttons))
    if len(parts) != 2 or parts[0] not in RANKS:
        return await m.reply("Использование: <code>/clan_salary owner 1000</code>\nРанги: owner, deputy, officer, veteran, member.")
    try:
        amount = int(parts[1])
    except ValueError:
        return await m.reply("Сумма должна быть целым числом.")
    if not 0 <= amount <= 1_000_000:
        return await m.reply("Сумма должна быть от 0 до 1 000 000.")
    rank = parts[0]
    await db.conn.execute(
        "INSERT INTO clan_ranks(clan_id,rank_key,title,salary,permissions,priority) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(clan_id,rank_key) DO UPDATE SET title=excluded.title,salary=excluded.salary",
        (clan['id'], rank, RANKS[rank], amount, '[]', list(RANKS).index(rank)+1))
    await _history(clan['id'], m.from_user.id, 'salary_set', f"rank={rank};amount={amount}")
    await db.conn.commit()
    await m.reply(f"✅ Зарплата ранга «{RANKS[rank]}» установлена: <b>{fmt_num(amount)} 🪙</b>.")

async def _payroll_for_clan(clan_id: int, actor_id: int):
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        async with db.conn.execute(
            "SELECT cm.user_id,cm.role,COALESCE(cr.salary,0) salary FROM clan_members cm "
            "LEFT JOIN clan_ranks cr ON cr.clan_id=cm.clan_id AND cr.rank_key=CASE WHEN cm.role='leader' THEN 'owner' ELSE cm.role END "
            "WHERE cm.clan_id=?", (clan_id,)) as cur:
            members = await cur.fetchall()
        total = sum(int(r['salary'] or 0) for r in members)
        if total <= 0:
            await db.conn.rollback()
            return False, "Зарплаты не настроены. Используй /clan_salary."
        cur = await db.conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?", (total, clan_id, total))
        if cur.rowcount != 1:
            await db.conn.rollback()
            return False, "В казне недостаточно средств для всей ведомости."
        now = int(time.time())
        period_key = time.strftime("%Y-%m", time.gmtime(now))
        run = await db.conn.execute("INSERT OR IGNORE INTO clan_payroll_runs(clan_id,period_key,total,actor_id,paid_at) VALUES(?,?,?,?,?)", (clan_id, period_key, total, actor_id, now))
        if run.rowcount != 1:
            await db.conn.rollback()
            return False, f"Зарплаты за {period_key} уже выплачены. Следующая ведомость будет в новом месяце."
        for r in members:
            amount = int(r['salary'] or 0)
            if amount <= 0:
                continue
            uid = int(r['user_id'])
            await db.conn.execute("INSERT OR IGNORE INTO profiles(user_id,coins) VALUES(?,0)", (uid,))
            await db.conn.execute("UPDATE profiles SET coins=coins+? WHERE user_id=?", (amount, uid))
            await db.conn.execute("INSERT INTO clan_salary_log(clan_id,user_id,rank_key,amount,paid_at) VALUES(?,?,?,?,?)",
                                  (clan_id, uid, r['role'], amount, now))
        await db.conn.execute("INSERT INTO clan_wallet_log(clan_id,user_id,operation,amount,reason,created_at) VALUES(?,?,?,?,?,?)",
                              (clan_id, actor_id, 'payroll', total, 'clan payroll five ranks', now))
        await _history(clan_id, actor_id, 'payroll', f'total={total};members={len(members)}')
        await db.conn.commit()
        return True, f"Зарплаты за {period_key} выплачены: {fmt_num(total)} 🪙 ({len(members)} участников)."
    except Exception:
        await db.conn.rollback()
        raise

async def _payroll_callback(cq: CallbackQuery):
    clan = await _my_clan(cq.message.chat.id, cq.from_user.id)
    if not clan or clan['role'] not in ('owner', 'leader'):
        return await cq.answer("Выплачивать зарплаты может только глава клана.", show_alert=True)
    ok, detail = await _payroll_for_clan(int(clan['id']), int(cq.from_user.id))
    await cq.answer(detail if ok else detail, show_alert=not ok)
    if ok:
        await cq.message.answer("💸 " + esc(detail))

@router.message(Command("clan_payroll"), GROUPS)
async def clan_payroll(m: Message):
    clan = await _my_clan(m.chat.id, m.from_user.id)
    if not clan or clan['role'] not in ('owner', 'leader'):
        return await m.reply("Выплачивать зарплаты может только глава клана.")
    ok, detail = await _payroll_for_clan(int(clan['id']), int(m.from_user.id))
    await m.reply(("💸 " if ok else "❌ ") + esc(detail))

@router.message(Command("clan_war"), GROUPS)
async def clan_war(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Объявлять войну может лидер.")
    try: target=int((command.args or '').strip())
    except ValueError: return await m.reply("Использование: <code>/clan_war ID_клана</code>")
    if target==int(clan['id']): return await m.reply("Нельзя объявить войну своему клану.")
    async with db.conn.execute("SELECT id,name FROM clans WHERE id=? AND chat_id=?",(target,m.chat.id)) as cur: enemy=await cur.fetchone()
    if not enemy: return await m.reply("Клан-соперник не найден в этом чате.")
    now=int(time.time())
    cur=await db.conn.execute("INSERT INTO clan_wars(attacker_id,defender_id,status,started_at,ends_at) VALUES(?,?, 'pending',?,?)",(clan['id'],target,now,now+86400))
    wid=cur.lastrowid
    await _history(clan['id'],m.from_user.id,'war_declared',f'war={wid};target={target}')
    await db.conn.commit()
    await m.reply(f"⚔️ Вызов клану <b>{esc(enemy['name'])}</b> отправлен. Вызов действует 24 часа. ID войны: <code>{wid}</code>.")

@router.message(Command("clan_wars"), GROUPS)
async def clan_wars(m: Message):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Ты не состоишь в клане.")
    async with db.conn.execute("SELECT id,attacker_id,defender_id,status,attacker_score,defender_score,ends_at FROM clan_wars WHERE attacker_id=? OR defender_id=? ORDER BY id DESC LIMIT 10",(clan['id'],clan['id'])) as cur: rows=await cur.fetchall()
    if not rows: return await m.reply("У клана пока нет войн.")
    lines=["⚔️ <b>Войны клана</b>"]
    for r in rows: lines.append(f"\n#{r['id']} · {r['attacker_id']} : {r['defender_id']} · {esc(r['status'])} · {r['attacker_score']}:{r['defender_score']}")
    await m.answer("\n".join(lines))

@router.message(Command("clan_territory"), GROUPS)
async def clan_territory(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Захватывать территории может лидер.")
    key=(command.args or '').strip().lower()
    if not key or len(key)>32 or not key.replace('_','').isalnum(): return await m.reply("Использование: <code>/clan_territory central</code>")
    cost=200000; now=int(time.time())
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        cur=await db.conn.execute("INSERT OR IGNORE INTO clan_territories(clan_id,territory_key,level,captured_at) VALUES(?,?,1,?)",(clan['id'],key,now))
        if cur.rowcount!=1: await db.conn.rollback(); return await m.reply("Эта территория уже занята.")
        cur=await db.conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?",(cost,clan['id'],cost))
        if cur.rowcount!=1:
            await db.conn.rollback(); return await m.reply(f"Для захвата нужно {fmt_num(cost)} 🪙 в казне.")
        await _history(clan['id'],m.from_user.id,'territory_captured',key)
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await m.reply(f"🗺 Территория <b>{esc(key)}</b> закреплена за кланом.")

@router.message(Command("clan_shop"), GROUPS)
async def clan_shop(m: Message):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Сначала вступи в клан.")
    async with db.conn.execute("SELECT item_key,title,price FROM clan_shop ORDER BY price") as cur: rows=await cur.fetchall()
    lines=["🛍 <b>Магазин клана</b>"]
    for r in rows: lines.append(f"\n<code>{r['item_key']}</code> — {esc(r['title'])}: {fmt_num(r['price'])} 🪙")
    lines.append("\nПокупка улучшений лидером: <code>/clan_buy member_slot</code>")
    await m.answer("\n".join(lines))

@router.message(Command("clan_buy"), GROUPS)
async def clan_buy(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Покупать улучшения может лидер.")
    key=(command.args or '').strip()
    async with db.conn.execute("SELECT * FROM clan_shop WHERE item_key=?",(key,)) as cur: item=await cur.fetchone()
    if not item: return await m.reply("Предмет магазина не найден. /clan_shop")
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        cur=await db.conn.execute("UPDATE clans SET treasury=treasury-? WHERE id=? AND treasury>=?",(item['price'],clan['id'],item['price']))
        if cur.rowcount!=1: await db.conn.rollback(); return await m.reply("В казне недостаточно средств.")
        if key=='member_slot':
            await db.conn.execute("INSERT INTO clan_upgrades(clan_id,level,member_limit) VALUES(?,1,12) ON CONFLICT(clan_id) DO UPDATE SET member_limit=member_limit+2",(clan['id'],))
        elif key=='war_bonus':
            await db.conn.execute("INSERT INTO clan_upgrades(clan_id,level,war_bonus) VALUES(?,1,1) ON CONFLICT(clan_id) DO UPDATE SET war_bonus=war_bonus+1",(clan['id'],))
        await _history(clan['id'],m.from_user.id,'shop_purchase',key)
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await m.reply(f"✅ Куплено: {esc(item['title'])}")


@router.message(Command("clan_role"), GROUPS)
async def clan_role(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Назначать заместителей может только лидер.")
    parts=(command.args or '').split()
    if len(parts)!=1 or parts[0] not in ('deputy','officer','veteran','member'):
        return await m.reply("Использование: ответь на сообщение игрока и напиши <code>/clan_role deputy|officer|veteran|member</code>. Всего в клане 5 рангов вместе с главой.")
    target=m.reply_to_message.from_user if m.reply_to_message and m.reply_to_message.from_user else None
    if not target or target.id==m.from_user.id: return await m.reply("Ответь на сообщение участника своего клана.")
    async with db.conn.execute("SELECT 1 FROM clan_members WHERE clan_id=? AND user_id=?",(clan['id'],target.id)) as cur:
        if not await cur.fetchone(): return await m.reply("Игрок не состоит в твоём клане.")
    await db.conn.execute("UPDATE clan_members SET role=? WHERE clan_id=? AND user_id=?",(parts[0],clan['id'],target.id))
    await _history(clan['id'],m.from_user.id,'role_changed',f'user={target.id};role={parts[0]}')
    await db.conn.commit()
    await m.reply(f"✅ Игроку назначен ранг «{RANKS[parts[0]]}».")

@router.message(Command("clan_war_accept"), GROUPS)
async def clan_war_accept(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Принимать вызовы может лидер.")
    try: wid=int((command.args or '').strip())
    except ValueError: return await m.reply("Использование: <code>/clan_war_accept ID_войны</code>")
    now=int(time.time())
    cur=await db.conn.execute("UPDATE clan_wars SET status='active',started_at=?,ends_at=? WHERE id=? AND defender_id=? AND status='pending' AND ends_at>=?",(now,now+86400,wid,clan['id'],now))
    if cur.rowcount!=1: return await m.reply("Вызов не найден, уже обработан или истёк.")
    await _history(clan['id'],m.from_user.id,'war_accepted',str(wid))
    await db.conn.commit()
    await m.reply(f"⚔️ Война #{wid} принята. Она продлится 24 часа.")

@router.message(Command("clan_war_score"), GROUPS)
async def clan_war_score(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Ты не состоишь в клане.")
    try: wid=int((command.args or '').strip())
    except ValueError: return await m.reply("Использование: <code>/clan_war_score ID_войны</code>")
    async with db.conn.execute("SELECT * FROM clan_wars WHERE id=? AND status='active' AND (attacker_id=? OR defender_id=?)",(wid,clan['id'],clan['id'])) as cur: war=await cur.fetchone()
    if not war: return await m.reply("Активная война не найдена.")
    col='attacker_score' if int(war['attacker_id'])==int(clan['id']) else 'defender_score'
    cur=await db.conn.execute("INSERT OR IGNORE INTO clan_war_contributions(war_id,user_id,clan_id,created_at) VALUES(?,?,?,?)",(wid,m.from_user.id,clan['id'],int(time.time())))
    if cur.rowcount!=1:
        await db.conn.rollback(); return await m.reply("Ты уже внёс вклад в эту войну.")
    async with db.conn.execute("SELECT war_bonus FROM clan_upgrades WHERE clan_id=?",(clan['id'],)) as cur: upgrade=await cur.fetchone()
    score_add=1+(int(upgrade['war_bonus']) if upgrade else 0)
    await db.conn.execute(f"UPDATE clan_wars SET {col}={col}+? WHERE id=? AND status='active'",(score_add,wid))
    await db.conn.commit()
    await m.reply("⚔️ Очко клана засчитано. Один участник может внести одно очко за войну.")

@router.message(Command("clan_war_finish"), GROUPS)
async def clan_war_finish(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Завершить войну может лидер.")
    try: wid=int((command.args or '').strip())
    except ValueError: return await m.reply("Использование: <code>/clan_war_finish ID_войны</code>")
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        async with db.conn.execute("SELECT * FROM clan_wars WHERE id=? AND status='active' AND (attacker_id=? OR defender_id=?)",(wid,clan['id'],clan['id'])) as cur: war=await cur.fetchone()
        if not war: await db.conn.rollback(); return await m.reply("Активная война не найдена.")
        if int(war['ends_at']) > int(time.time()):
            await db.conn.rollback(); return await m.reply("Война ещё идёт. Завершить её можно после окончания 24-часового срока.")
        winner=int(war['attacker_id']) if int(war['attacker_score'])>int(war['defender_score']) else int(war['defender_id']) if int(war['defender_score'])>int(war['attacker_score']) else 0
        await db.conn.execute("UPDATE clan_wars SET status='finished',winner_id=? WHERE id=?",(winner,wid))
        if winner:
            reward=50000
            await db.conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?",(reward,winner))
            await db.conn.execute("INSERT INTO clan_wallet_log(clan_id,user_id,operation,amount,reason,created_at) VALUES(?,?,?,?,?,?)",(winner,m.from_user.id,'war_reward',reward,f'war #{wid}',int(time.time())))
        await _history(clan['id'],m.from_user.id,'war_finished',f'war={wid};winner={winner}')
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await m.reply("⚔️ Война завершена. " + (f"Победитель: клан #{winner}, награда 50 000 🪙." if winner else "Ничья, награда не выдана."))


@router.message(Command("clan_quest_create"), GROUPS)
async def clan_quest_create(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan or clan['role'] not in ('owner','leader'): return await m.reply("Создавать задания может лидер.")
    raw=(command.args or '').split('|')
    if len(raw)!=3: return await m.reply("Формат: <code>/clan_quest_create Название | цель | награда</code>")
    title=raw[0].strip()[:80]
    try: target=int(raw[1].strip()); reward=int(raw[2].strip())
    except ValueError: return await m.reply("Цель и награда должны быть числами.")
    if not title or not 1<=target<=10000 or not 0<=reward<=10_000_000: return await m.reply("Проверь название, цель (1–10000) и награду (0–10000000).")
    cur=await db.conn.execute("INSERT INTO clan_quests(clan_id,title,target,progress,reward,status,created_at) VALUES(?,?,?,0,?,'active',?)",(clan['id'],title,target,reward,int(time.time())))
    await _history(clan['id'],m.from_user.id,'quest_created',f'id={cur.lastrowid};target={target};reward={reward}')
    await db.conn.commit()
    await m.reply(f"📜 Задание #{cur.lastrowid} создано: <b>{esc(title)}</b>. Участники могут выполнить его через /clan_quest_do {cur.lastrowid}.")

@router.message(Command("clan_quests"), GROUPS)
async def clan_quests(m: Message):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Ты не состоишь в клане.")
    async with db.conn.execute("SELECT id,title,target,progress,reward,status FROM clan_quests WHERE clan_id=? ORDER BY id DESC LIMIT 15",(clan['id'],)) as cur: rows=await cur.fetchall()
    if not rows: return await m.reply("Клановых заданий пока нет.")
    lines=[f"📜 <b>Задания {esc(clan['name'])}</b>"]
    for r in rows: lines.append(f"\n#{r['id']} · {esc(r['title'])} · {r['progress']}/{r['target']} · награда {fmt_num(r['reward'])} · {esc(r['status'])}")
    await m.answer("\n".join(lines))

@router.message(Command("clan_quest_do"), GROUPS)
async def clan_quest_do(m: Message, command: CommandObject):
    clan=await _my_clan(m.chat.id,m.from_user.id)
    if not clan: return await m.reply("Ты не состоишь в клане.")
    try: qid=int((command.args or '').strip())
    except ValueError: return await m.reply("Использование: <code>/clan_quest_do ID</code>")
    await db.conn.execute("BEGIN IMMEDIATE")
    try:
        async with db.conn.execute("SELECT * FROM clan_quests WHERE id=? AND clan_id=? AND status='active'",(qid,clan['id'])) as cur: quest=await cur.fetchone()
        if not quest: await db.conn.rollback(); return await m.reply("Активное задание не найдено.")
        cur=await db.conn.execute("INSERT OR IGNORE INTO clan_quest_contributions(quest_id,user_id,created_at) VALUES(?,?,?)",(qid,m.from_user.id,int(time.time())))
        if cur.rowcount!=1: await db.conn.rollback(); return await m.reply("Ты уже участвовал в этом задании.")
        new_progress=int(quest['progress'])+1
        await db.conn.execute("UPDATE clan_quests SET progress=? WHERE id=?",(new_progress,qid))
        completed=new_progress>=int(quest['target'])
        if completed:
            await db.conn.execute("UPDATE clan_quests SET status='completed' WHERE id=? AND status='active'",(qid,))
            await db.conn.execute("UPDATE clans SET treasury=treasury+? WHERE id=?",(int(quest['reward']),clan['id']))
            await db.conn.execute("INSERT INTO clan_wallet_log(clan_id,user_id,operation,amount,reason,created_at) VALUES(?,?,?,?,?,?)",(clan['id'],m.from_user.id,'quest_reward',int(quest['reward']),f'quest #{qid}',int(time.time())))
        await _history(clan['id'],m.from_user.id,'quest_progress',f'id={qid};progress={new_progress}')
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await m.reply(f"✅ Вклад засчитан: {new_progress}/{quest['target']}" + (f". Задание завершено, в казну начислено {fmt_num(quest['reward'])} 🪙." if completed else "."))
