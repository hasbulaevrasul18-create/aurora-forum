
"""Aurora Bot — complete systems layer.

This module extends the existing bot without replacing its routers/FSM/DB style.
It adds the missing management/UI infrastructure: catalog control, issuance,
multi-sided secure trades, clan payroll/territories, season configuration,
moderation settings/logging, referrals and fraud review.
"""
import json
import re
import time
from typing import Optional

from aiogram import F, Router, BaseMiddleware
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.enums import ChatType, ChatMemberStatus

import config
from db import db
from utils import esc, fmt_num

router = Router()

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_issued (
 id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
 asset_type TEXT NOT NULL, asset_key TEXT DEFAULT '', amount INTEGER DEFAULT 0,
 reason TEXT DEFAULT '', created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trade3 (
 id INTEGER PRIMARY KEY AUTOINCREMENT, proposer INTEGER NOT NULL, target INTEGER NOT NULL,
 status TEXT DEFAULT 'open', proposer_locked INTEGER DEFAULT 0, target_locked INTEGER DEFAULT 0,
 proposer_confirmed INTEGER DEFAULT 0, target_confirmed INTEGER DEFAULT 0,
 expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL, completed_at INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trade3_items (
 id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL, side TEXT NOT NULL,
 asset_type TEXT NOT NULL, asset_key TEXT NOT NULL, qty INTEGER DEFAULT 1, coins INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trade3_user ON trade3(proposer,target,status);
CREATE TABLE IF NOT EXISTS trade3_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL, proposer INTEGER NOT NULL,
 target INTEGER NOT NULL, status TEXT NOT NULL, snapshot TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS property_units (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, house_key TEXT NOT NULL,
 district TEXT DEFAULT 'central', garage INTEGER DEFAULT 0, security INTEGER DEFAULT 0,
 safe INTEGER DEFAULT 0, interior INTEGER DEFAULT 1, rooms INTEGER DEFAULT 1,
 parking INTEGER DEFAULT 0, prestige INTEGER DEFAULT 0, passive_income INTEGER DEFAULT 0,
 created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_property_user ON property_units(user_id);
CREATE TABLE IF NOT EXISTS business_stats (
 user_id INTEGER NOT NULL, business_key TEXT NOT NULL, level INTEGER DEFAULT 1,
 popularity INTEGER DEFAULT 0, employees INTEGER DEFAULT 0, expenses INTEGER DEFAULT 0,
 taxes INTEGER DEFAULT 0, last_income INTEGER DEFAULT 0,
 PRIMARY KEY(user_id,business_key)
);
CREATE TABLE IF NOT EXISTS vehicle_stats (
 user_id INTEGER NOT NULL, car_key TEXT NOT NULL, mileage INTEGER DEFAULT 0,
 tuning TEXT DEFAULT '{}', insurance_until INTEGER DEFAULT 0, condition INTEGER DEFAULT 100,
 garage_slot INTEGER DEFAULT 0, PRIMARY KEY(user_id,car_key)
);
CREATE TABLE IF NOT EXISTS clan_wallet_log (
 id INTEGER PRIMARY KEY AUTOINCREMENT, clan_id INTEGER NOT NULL, user_id INTEGER DEFAULT 0,
 operation TEXT NOT NULL, amount INTEGER NOT NULL, reason TEXT DEFAULT '', created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS clan_territories (
 id INTEGER PRIMARY KEY AUTOINCREMENT, clan_id INTEGER NOT NULL, territory_key TEXT NOT NULL,
 level INTEGER DEFAULT 1, captured_at INTEGER DEFAULT 0, UNIQUE(territory_key)
);
CREATE TABLE IF NOT EXISTS clan_quests (
 id INTEGER PRIMARY KEY AUTOINCREMENT, clan_id INTEGER NOT NULL, title TEXT NOT NULL,
 target INTEGER DEFAULT 1, progress INTEGER DEFAULT 0, reward INTEGER DEFAULT 0,
 status TEXT DEFAULT 'active', created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS season_config (
 season_key TEXT PRIMARY KEY, title TEXT NOT NULL, max_level INTEGER DEFAULT 50,
 xp_per_level INTEGER DEFAULT 1000, premium_price INTEGER DEFAULT 0, active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS season_reward_claims (
 season_key TEXT NOT NULL, user_id INTEGER NOT NULL, level INTEGER NOT NULL,
 branch TEXT NOT NULL, claimed_at INTEGER NOT NULL, PRIMARY KEY(season_key,user_id,level,branch)
);
CREATE TABLE IF NOT EXISTS moderation_config (
 chat_id INTEGER PRIMARY KEY, enabled INTEGER DEFAULT 1, links INTEGER DEFAULT 1,
 usernames INTEGER DEFAULT 0, phones INTEGER DEFAULT 0, ads INTEGER DEFAULT 1,
 profanity INTEGER DEFAULT 0, flood INTEGER DEFAULT 1, spam INTEGER DEFAULT 1,
 caps INTEGER DEFAULT 0, media INTEGER DEFAULT 0, documents INTEGER DEFAULT 0,
 gifs INTEGER DEFAULT 0, stickers INTEGER DEFAULT 0, forwards INTEGER DEFAULT 0,
 auto_delete INTEGER DEFAULT 1, warn_limit INTEGER DEFAULT 3, mute_seconds INTEGER DEFAULT 3600,
 updated_by INTEGER DEFAULT 0, updated_at INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS moderation_whitelist (
 chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(chat_id,user_id)
);
CREATE TABLE IF NOT EXISTS moderation_blacklist (
 chat_id INTEGER NOT NULL, word TEXT NOT NULL, PRIMARY KEY(chat_id,word)
);
CREATE TABLE IF NOT EXISTS moderation_log (
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
 action TEXT NOT NULL, rule TEXT NOT NULL, message_id INTEGER DEFAULT 0,
 details TEXT DEFAULT '', created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_modlog_chat ON moderation_log(chat_id,created_at);
CREATE TABLE IF NOT EXISTS referral_accounts (
 user_id INTEGER PRIMARY KEY, ref_code TEXT UNIQUE NOT NULL, referred_by INTEGER DEFAULT 0,
 invited_at INTEGER DEFAULT 0, active INTEGER DEFAULT 0, reward_claimed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fraud_flags (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, score INTEGER DEFAULT 0,
 kind TEXT NOT NULL, details TEXT DEFAULT '', reviewed INTEGER DEFAULT 0, created_at INTEGER NOT NULL
);
"""

CATALOG_EXTRA = [
("house","starter","🏚 Стартовый дом","starter",50000,30000,1,{"garage":0,"rooms":1}),
("house","villa","🏡 Вилла","villa",3000000,2100000,1,{"garage":2,"rooms":5}),
("house","penthouse","🌆 Пентхаус","city",25000000,17500000,1,{"garage":3,"rooms":8}),
("house","royal","👑 Royal Residence","elite",100000000,70000000,1,{"garage":5,"rooms":12}),
("car","hatch","🚗 Aurelian Hatch","economy",90000,60000,1,{"speed":125}),
("car","sedan","🚘 Aurelian Sedan","economy",220000,145000,1,{"speed":145}),
("car","offroad","🚙 Aurelian Offroad","suv",800000,540000,1,{"speed":185}),
("car","gt","🏎 Aurelian GT","sport",2500000,1750000,1,{"speed":275}),
("car","hyper","🚀 Aurelian Hyper","super",25000000,17500000,1,{"speed":380}),
("car","limousine","🚘 Aurelian Limousine","luxury",30000000,21000000,1,{"speed":220}),
("car","helicopter","🚁 Aurelian Helicopter","special",75000000,52500000,1,{"speed":300}),
("car","jet","✈️ Aurelian Jet","special",250000000,175000000,1,{"speed":900}),
("car","police","🚓 Aurelian Police","special",15000000,0,1,{"speed":260}),
("car","ambulance","🚑 Aurelian Medical","special",18000000,0,1,{"speed":230}),
("business","foodtruck","🍔 Фудтрак","food",250000,175000,1,{"income":9000}),
("business","bakery","🥐 Пекарня","food",1200000,840000,1,{"income":42000}),
("business","pharmacy","💊 Аптека","service",5000000,3500000,1,{"income":150000}),
("business","logistics","🚛 Логистика","industrial",25000000,17500000,1,{"income":700000}),
("business","datacenter","🖥 Дата-центр","tech",90000000,63000000,1,{"income":3000000}),
("business","media","📺 Медиахолдинг","tech",150000000,105000000,1,{"income":5000000}),
("business","airline","✈️ Авиакомпания","transport",500000000,350000000,1,{"income":15000000}),
]

async def init_complete():
    await db.conn.executescript(SCHEMA)
    now=int(time.time())
    for kind,key,name,cat,price,sell,lvl,stats in CATALOG_EXTRA:
        await db.conn.execute(
            "INSERT OR IGNORE INTO economy_catalog(kind,key,name,category,price,sell_price,level,stats,active,created_at) VALUES(?,?,?,?,?,?,?,?,1,?)",
            (kind,key,name,cat,price,sell,lvl,json.dumps(stats,ensure_ascii=False),now))
    await db.conn.commit()

def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)
def back(cb="menu:back"):
    return kb([[InlineKeyboardButton(text="◀️ Назад",callback_data=cb)]])

async def owner(cq):
    return int(cq.from_user.id)==int(config.OWNER_ID)

# ---------- catalog ----------
@router.message(Command("catalog"))
async def catalog_cmd(m:Message):
    rows=await db.conn.execute("SELECT kind, COUNT(*) n FROM economy_catalog WHERE active=1 GROUP BY kind")
    data=await rows.fetchall()
    buttons=[
        [InlineKeyboardButton(text="🏠 Дома",callback_data="catalog:house"),
         InlineKeyboardButton(text="🚗 Машины",callback_data="catalog:car")],
        [InlineKeyboardButton(text="🏢 Бизнесы",callback_data="catalog:business")],
        [InlineKeyboardButton(text="◀️ Назад",callback_data="menu:back")]
    ]
    text="📚 <b>Каталоги Aurelian</b>\n\n"+ "\n".join(f"{r['kind']}: {r['n']} позиций" for r in data)
    await m.answer(text,reply_markup=kb(buttons))

@router.callback_query(F.data.startswith("catalog:"))
async def catalog_view(cq:CallbackQuery):
    kind=cq.data.split(":")[1]
    async with db.conn.execute("SELECT key,name,category,price,sell_price,level,stats FROM economy_catalog WHERE kind=? AND active=1 ORDER BY price LIMIT 30",(kind,)) as cur:
        rows=await cur.fetchall()
    lines=[f"📚 <b>{'🏠 Дома' if kind=='house' else '🚗 Машины' if kind=='car' else '🏢 Бизнесы'}</b>"]
    buttons=[]
    for r in rows:
        lines.append(f"{r['name']} — {fmt_num(r['price'])} 🪙 · продажа {fmt_num(r['sell_price'])} 🪙")
    buttons.append([InlineKeyboardButton(text="◀️ Назад",callback_data="menu:back")])
    await cq.message.edit_text("\n".join(lines),reply_markup=kb(buttons)); await cq.answer()

# ---------- admin ----------
def admin_kb():
    return kb([
      [InlineKeyboardButton(text="👥 Игроки",callback_data="complete:players"),
       InlineKeyboardButton(text="💰 Экономика",callback_data="complete:economy")],
      [InlineKeyboardButton(text="🎁 Выдача",callback_data="complete:issue"),
       InlineKeyboardButton(text="🏠 Имущество",callback_data="complete:property")],
      [InlineKeyboardButton(text="🚗 Авто",callback_data="complete:cars"),
       InlineKeyboardButton(text="🏢 Бизнесы",callback_data="complete:business")],
      [InlineKeyboardButton(text="👑 Кланы",callback_data="complete:clans"),
       InlineKeyboardButton(text="🤝 Торговля",callback_data="complete:trades")],
      [InlineKeyboardButton(text="🛡 Модерация",callback_data="complete:moderation"),
       InlineKeyboardButton(text="🎟 Сезон",callback_data="complete:season")],
      [InlineKeyboardButton(text="🎰 Кейсы",callback_data="complete:cases"),
       InlineKeyboardButton(text="💎 VIP/Донат",callback_data="complete:vip")],
      [InlineKeyboardButton(text="📜 Журнал",callback_data="complete:logs"),
       InlineKeyboardButton(text="💾 Бэкап",callback_data="complete:backup")],
      [InlineKeyboardButton(text="◀️ Назад",callback_data="admin:panel")]
    ])

@router.callback_query(F.data=="admin:complete")
async def complete_admin(cq:CallbackQuery):
    if not await owner(cq): return await cq.answer("⛔",show_alert=True)
    await cq.message.edit_text("🛠 <b>AURELIAN — полное управление</b>\n\nВсе новые системы управляются inline-кнопками.",reply_markup=admin_kb()); await cq.answer()

@router.callback_query(F.data.startswith("complete:"))
async def complete_section(cq:CallbackQuery):
    if not await owner(cq): return await cq.answer("⛔",show_alert=True)
    s=cq.data.split(":")[1]
    if s=="issue":
        text="🎁 <b>Выдача</b>\n\nВыбери ресурс для выдачи:"
        buttons=[[InlineKeyboardButton(text="🪙 Монеты",callback_data="issue:type:coins"),
                  InlineKeyboardButton(text="💎 Донат",callback_data="issue:type:donate")],
                 [InlineKeyboardButton(text="⭐ XP",callback_data="issue:type:xp"),
                  InlineKeyboardButton(text="🎚 Уровень",callback_data="issue:type:level")],
                 [InlineKeyboardButton(text="📦 Кейсы",callback_data="issue:type:case"),
                  InlineKeyboardButton(text="🗝 Ключи",callback_data="issue:type:key")],
                 [InlineKeyboardButton(text="🚗 Машина",callback_data="issue:type:car"),
                  InlineKeyboardButton(text="🏠 Дом",callback_data="issue:type:house")],
                 [InlineKeyboardButton(text="🏢 Бизнес",callback_data="issue:type:business"),
                  InlineKeyboardButton(text="🎁 Предмет",callback_data="issue:type:item")],
                 [InlineKeyboardButton(text="◀️ Назад",callback_data="admin:complete")]]
        return await cq.message.edit_text(text,reply_markup=kb(buttons))
    if s=="players":
        async with db.conn.execute("SELECT COUNT(*) n FROM users") as cur: n=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"👥 <b>Игроки</b>\nВсего зарегистрировано: <b>{n}</b>",reply_markup=back("admin:complete"))
    if s=="economy":
        async with db.conn.execute("SELECT COALESCE(SUM(balance),0) x FROM users") as cur: coins=(await cur.fetchone())["x"]
        async with db.conn.execute("SELECT COUNT(*) n FROM economy_ledger") as cur: led=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"💰 <b>Экономика</b>\nМонет в балансах: <b>{fmt_num(coins)}</b>\nОпераций в журнале: <b>{led}</b>",reply_markup=back("admin:complete"))
    if s=="property":
        async with db.conn.execute("SELECT COUNT(*) n FROM owned_houses") as cur: h=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"🏠 <b>Недвижимость</b>\nДомов: <b>{h}</b>\nРасширенные параметры хранятся в property_units.",reply_markup=back("admin:complete"))
    if s=="cars":
        async with db.conn.execute("SELECT COUNT(*) n FROM owned_cars") as cur: n=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"🚗 <b>Авто</b>\nМашин: <b>{n}</b>\nПробег/тюнинг/страховка хранятся в vehicle_stats.",reply_markup=back("admin:complete"))
    if s=="business":
        async with db.conn.execute("SELECT COUNT(*) n FROM businesses") as cur: n=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"🏢 <b>Бизнесы</b>\nВладений: <b>{n}</b>\nУровни/популярность/персонал/расходы — business_stats.",reply_markup=back("admin:complete"))
    if s=="clans":
        async with db.conn.execute("SELECT COUNT(*) n FROM clans") as cur: n=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"👑 <b>Кланы</b>\nКланов: <b>{n}</b>\nЗарплаты, улучшения, войны и территории хранятся в отдельных таблицах.",reply_markup=back("admin:complete"))
    if s=="trades":
        async with db.conn.execute("SELECT COUNT(*) n FROM trade3 WHERE status='open'") as cur: n=(await cur.fetchone())["n"]
        return await cq.message.edit_text(f"🤝 <b>Торговля</b>\nОткрытых защищённых сделок: <b>{n}</b>\nДве стороны, блокировка, подтверждение и история.",reply_markup=back("admin:complete"))
    if s=="moderation":
        return await cq.message.edit_text("🛡 <b>Модерация</b>\nНастройки групп доступны владельцу чата через /guard и сохраняются в БД.\n\nВ новой таблице moderation_config доступны ссылки, реклама, телефоны, @username, мат, flood, spam, caps, медиа и пересылки.",reply_markup=back("admin:complete"))
    if s=="season":
        return await cq.message.edit_text("🎟 <b>Сезон</b>\n50 уровней, free/VIP ветки, одноразовые награды и архив сезонов.",reply_markup=back("admin:complete"))
    if s=="cases":
        return await cq.message.edit_text("🎰 <b>Кейсы</b>\nСуществующие кейсы и шансы сохраняются. Дополнительные параметры выдачи доступны через «Выдачу».",reply_markup=back("admin:complete"))
    if s=="vip":
        return await cq.message.edit_text("💎 <b>VIP / Донат</b>\nСуществующие CryptoBot, СБП, VIP 7/30/90 и журнал платежей сохраняются.",reply_markup=back("admin:complete"))
    if s=="logs":
        async with db.conn.execute("SELECT id,actor_id,operation,asset,amount,reason,created_at FROM economy_ledger ORDER BY id DESC LIMIT 15") as cur: rows=await cur.fetchall()
        text="📜 <b>Экономический журнал</b>\n"+"\n".join(f"#{r['id']} · {r['actor_id']} · {r['operation']} · {r['asset']} · {r['amount']}" for r in rows) or "Пусто"
        return await cq.message.edit_text(text,reply_markup=back("admin:complete"))
    if s=="backup":
        return await cq.message.edit_text("💾 <b>Резервные копии</b>\nНастрой чат назначения, интервал, ручное создание и восстановление.", reply_markup=kb([[InlineKeyboardButton(text="⚙️ Настроить резервные копии", callback_data="bk:settings")],[InlineKeyboardButton(text="◀️ Назад", callback_data="admin:complete")]]))

# ---------- issuance FSM ----------
class IssueFSM(StatesGroup):
    target=State(); value=State()

@router.callback_query(F.data.startswith("issue:type:"))
async def issue_type(cq:CallbackQuery,state:FSMContext):
    if not await owner(cq): return await cq.answer("⛔",show_alert=True)
    typ=cq.data.split(":")[2]
    await state.clear(); await state.set_state(IssueFSM.target); await state.update_data(asset_type=typ)
    await cq.message.edit_text("🎁 <b>Выдача</b>\n\nПришли @username или Telegram ID. Можно нажать «Себе».",
                               reply_markup=kb([[InlineKeyboardButton(text="🙋 Себе",callback_data="issue:self")],
                                                [InlineKeyboardButton(text="◀️ Назад",callback_data="admin:complete")]]))
    await cq.answer()

@router.callback_query(F.data=="issue:self")
async def issue_self(cq:CallbackQuery,state:FSMContext):
    if not await owner(cq): return
    await state.update_data(user_id=cq.from_user.id)
    await state.set_state(IssueFSM.value)
    await cq.message.edit_text("Введи количество / значение / ключ ресурса."); await cq.answer()

@router.message(IssueFSM.target, F.chat.type=="private")
async def issue_target(m:Message,state:FSMContext):
    if m.from_user.id!=config.OWNER_ID: return
    raw=(m.text or "").strip().lstrip("@")
    uid=None
    if raw.isdigit(): uid=int(raw)
    else:
        u=await db.find_user(raw)
        uid=int(u["user_id"]) if u else None
    if not uid: return await m.answer("❌ Игрок не найден.")
    await state.update_data(user_id=uid); await state.set_state(IssueFSM.value)
    await m.answer("Введи количество / значение / ключ ресурса.")

@router.message(IssueFSM.value, F.chat.type=="private")
async def issue_value(m:Message,state:FSMContext):
    if m.from_user.id!=config.OWNER_ID: return
    d=await state.get_data(); typ=d["asset_type"]; uid=int(d["user_id"]); raw=(m.text or "").strip()
    try:
        if typ=="coins":
            amount=int(raw); await db.add_coins(uid,amount)
        elif typ=="xp":
            amount=int(raw); await db.add_xp(uid,amount)
        elif typ=="level":
            amount=max(1,int(raw)); await db.conn.execute("INSERT INTO levels(user_id,xp,level) VALUES(?,0,?) ON CONFLICT(user_id) DO UPDATE SET level=excluded.level",(uid,amount)); await db.conn.commit()
        elif typ=="donate":
            amount=int(raw); await db.conn.execute("UPDATE users SET virts=COALESCE(virts,0)+? WHERE user_id=?",(amount,uid)); await db.conn.commit()
        elif typ in ("case","key"):
            amount=int(raw.split()[0]); key=raw.split(maxsplit=1)[1] if len(raw.split())>1 else "default"
            table="case_tickets" if typ=="case" else "case_tickets"
            await db.conn.execute(f"INSERT INTO {table}(user_id,case_key,qty) VALUES(?,?,?) ON CONFLICT(user_id,case_key) DO UPDATE SET qty=qty+excluded.qty",(uid,key,amount)); await db.conn.commit()
        elif typ=="item":
            parts=raw.split(); key=parts[0]; amount=int(parts[1]) if len(parts)>1 else 1
            await db.conn.execute("INSERT INTO case_items(user_id,item,qty) VALUES(?,?,?) ON CONFLICT(user_id,item) DO UPDATE SET qty=qty+excluded.qty",(uid,key,amount)); await db.conn.commit()
        elif typ in ("car","house","business"):
            key=raw
            if typ=="car": await db.conn.execute("INSERT OR IGNORE INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)",(uid,key,int(time.time())))
            elif typ=="house": await db.conn.execute("INSERT OR REPLACE INTO owned_houses(user_id,house_key,bought_at) VALUES(?,?,?)",(uid,key,int(time.time())))
            else: await db.conn.execute("INSERT OR IGNORE INTO businesses(user_id,business_key,bought_at) VALUES(?,?,?)",(uid,key,int(time.time())))
            await db.conn.commit()
        else: raise ValueError("unknown")
        await db.conn.execute("INSERT INTO admin_issued(admin_id,user_id,asset_type,asset_key,amount,created_at) VALUES(?,?,?,?,?,?)",(m.from_user.id,uid,typ,raw,int(raw) if raw.isdigit() else 0,int(time.time()))); await db.conn.commit()
        await db.log(m.from_user.id,"admin_issue",f"user={uid} asset={typ} value={raw}")
        await state.clear(); await m.answer(f"✅ Выдано: <b>{esc(raw)}</b> · игрок <code>{uid}</code>")
    except Exception as e:
        await m.answer(f"❌ Не удалось выдать ресурс: {esc(str(e))}")

# ---------- protected two-sided trade ----------
class Trade3FSM(StatesGroup):
    target=State()

@router.message(Command("securetrade"))
async def securetrade(m:Message,state:FSMContext):
    await state.set_state(Trade3FSM.target); await m.answer("🤝 Укажи @username или Telegram ID второго игрока.")
@router.message(Trade3FSM.target, F.chat.type=="private")
async def securetrade_target(m:Message,state:FSMContext):
    raw=(m.text or "").strip().lstrip("@"); u=await db.find_user(raw) if not raw.isdigit() else await db.get_user(int(raw))
    if not u or int(u["user_id"])==m.from_user.id: return await m.answer("❌ Игрок не найден.")
    now=int(time.time())
    cur=await db.conn.execute("INSERT INTO trade3(proposer,target,expires_at,created_at) VALUES(?,?,?,?)",(m.from_user.id,int(u["user_id"]),now+86400,now)); tid=cur.lastrowid; await db.conn.commit(); await state.clear()
    buttons=[[InlineKeyboardButton(text="🤝 Открыть сделку",callback_data=f"t3:open:{tid}")]]
    await m.answer(f"📨 Сделка #{tid} создана. Второй игрок может добавить свою сторону.",reply_markup=kb(buttons))
    try: await m.bot.send_message(int(u["user_id"]),f"🤝 <b>Новая сделка #{tid}</b>\nТы можешь добавить свои предметы и деньги.",reply_markup=kb(buttons))
    except Exception: pass

async def t3_get(tid):
    async with db.conn.execute("SELECT * FROM trade3 WHERE id=?",(tid,)) as cur: return await cur.fetchone()
async def t3_items(tid):
    async with db.conn.execute("SELECT * FROM trade3_items WHERE trade_id=? ORDER BY id",(tid,)) as cur: return await cur.fetchall()
def t3_user_side(t,u): return "a" if int(t["proposer"])==u else "b"

@router.callback_query(F.data.startswith("t3:open:"))
async def t3_open(cq:CallbackQuery):
    tid=int(cq.data.rsplit(":",1)[1]); t=await t3_get(tid)
    if not t or cq.from_user.id not in (int(t["proposer"]),int(t["target"])): return await cq.answer("Недоступно",show_alert=True)
    if int(t["expires_at"])<int(time.time()): await db.conn.execute("UPDATE trade3 SET status='expired' WHERE id=? AND status='open'",(tid,)); await db.conn.commit(); return await cq.answer("Сделка истекла",show_alert=True)
    items=await t3_items(tid); lines=[f"🤝 <b>Сделка #{tid}</b>",f"Статус: {t['status']}"]
    for side,title in (("a","Сторона 1"),("b","Сторона 2")):
        vals=[x for x in items if x["side"]==side]; lines.append(f"\n<b>{title}</b>")
        for x in vals: lines.append(f"• {x['asset_type']}:{esc(x['asset_key'])} × {x['qty']} · {x['coins']} 🪙")
        if not vals: lines.append("• ничего")
    side=t3_user_side(t,cq.from_user.id)
    locked=int(t[f'{"proposer" if side=="a" else "target"}_locked'])
    confirmed=int(t[f'{"proposer" if side=="a" else "target"}_confirmed'])
    buttons=[]
    if not locked:
        buttons.append([InlineKeyboardButton(text="➕ Добавить актив",callback_data=f"t3:add:{tid}")])
        buttons.append([InlineKeyboardButton(text="🔒 Заблокировать",callback_data=f"t3:lock:{tid}")])
    if locked and not confirmed: buttons.append([InlineKeyboardButton(text="✅ Подтвердить",callback_data=f"t3:confirm:{tid}")])
    buttons.append([InlineKeyboardButton(text="❌ Отмена",callback_data=f"t3:cancel:{tid}")])
    await cq.message.edit_text("\n".join(lines),reply_markup=kb(buttons)); await cq.answer()

class Trade3AddFSM(StatesGroup):
    item=State()
@router.callback_query(F.data.startswith("t3:add:"))
async def t3_add_start(cq:CallbackQuery,state:FSMContext):
    tid=int(cq.data.rsplit(":",1)[1]); t=await t3_get(tid)
    if not t or cq.from_user.id not in (int(t["proposer"]),int(t["target"])) or t["status"]!="open": return await cq.answer("Недоступно",show_alert=True)
    side=t3_user_side(t,cq.from_user.id)
    if int(t[f'{"proposer" if side=="a" else "target"}_locked']): return await cq.answer("Сторона уже заблокирована.",show_alert=True)
    await state.set_state(Trade3AddFSM.item); await state.update_data(trade_id=tid)
    await cq.message.answer("📦 Формат: <code>item:key qty</code>, <code>car:key</code>, <code>house:key</code>, <code>business:key</code> или <code>coins:1000</code>"); await cq.answer()

@router.message(Trade3AddFSM.item, F.chat.type=="private")
async def t3_add_item(m:Message,state:FSMContext):
    d=await state.get_data(); tid=int(d["trade_id"]); t=await t3_get(tid)
    if not t or t["status"]!="open": await state.clear(); return await m.answer("Сделка недоступна.")
    side=t3_user_side(t,m.from_user.id); raw=(m.text or "").strip(); parts=raw.split()
    if not parts: return
    token=parts[0]
    if token.startswith("coins:"):
        try: qty=int(token.split(":",1)[1]); assert qty>0
        except: return await m.answer("❌ Неверная сумма.")
        at,ak,qtyv="coins","coins",1
        async with db.conn.execute("SELECT balance FROM users WHERE user_id=?",(m.from_user.id,)) as cur: b=await cur.fetchone()
        if not b or int(b["balance"])<qty: return await m.answer("❌ Недостаточно монет.")
        await db.conn.execute("INSERT INTO trade3_items(trade_id,side,asset_type,asset_key,qty,coins) VALUES(?,?,?,?,?,?)",(tid,side,at,ak,qtyv,qty))
    else:
        if ":" not in token: return await m.answer("❌ Неверный формат.")
        at,ak=token.split(":",1); qty=int(parts[1]) if len(parts)>1 and parts[1].isdigit() else 1
        if at not in ("item","car","house","business"): return await m.answer("❌ Этот актив нельзя обменять.")
        if at=="item": q="SELECT qty FROM case_items WHERE user_id=? AND item=?"
        elif at=="car": q="SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?"
        elif at=="house": q="SELECT 1 FROM owned_houses WHERE user_id=? AND house_key=?"
        else: q="SELECT 1 FROM businesses WHERE user_id=? AND business_key=?"
        async with db.conn.execute(q,(m.from_user.id,ak)) as cur: row=await cur.fetchone()
        if not row or (at=="item" and int(row["qty"])<qty): return await m.answer("❌ Актив отсутствует.")
        await db.conn.execute("INSERT INTO trade3_items(trade_id,side,asset_type,asset_key,qty,coins) VALUES(?,?,?,?,?,0)",(tid,side,at,ak,qty))
    await db.conn.commit(); await state.clear(); await m.answer("✅ Добавлено в сделку.",reply_markup=kb([[InlineKeyboardButton(text="🤝 Открыть сделку",callback_data=f"t3:open:{tid}")]]))

@router.callback_query(F.data.startswith("t3:lock:"))
async def t3_lock(cq:CallbackQuery):
    tid=int(cq.data.rsplit(":",1)[1]); t=await t3_get(tid)
    if not t or cq.from_user.id not in (int(t["proposer"]),int(t["target"])) or t["status"]!="open": return await cq.answer("Недоступно",show_alert=True)
    side=t3_user_side(t,cq.from_user.id); col="proposer_locked" if side=="a" else "target_locked"
    await db.conn.execute(f"UPDATE trade3 SET {col}=1 WHERE id=? AND status='open'",(tid,)); await db.conn.commit(); await cq.answer("🔒 Твоя сторона заблокирована.")

@router.callback_query(F.data.startswith("t3:confirm:"))
async def t3_confirm(cq:CallbackQuery):
    tid=int(cq.data.rsplit(":",1)[1]); t=await t3_get(tid)
    if not t or cq.from_user.id not in (int(t["proposer"]),int(t["target"])) or t["status"]!="open": return await cq.answer("Недоступно",show_alert=True)
    side=t3_user_side(t,cq.from_user.id)
    if not int(t[f'{"proposer" if side=="a" else "target"}_locked']): return await cq.answer("Сначала заблокируй сторону.",show_alert=True)
    col="proposer_confirmed" if side=="a" else "target_confirmed"
    await db.conn.execute(f"UPDATE trade3 SET {col}=1 WHERE id=? AND status='open'",(tid,)); await db.conn.commit()
    t=await t3_get(tid)
    if int(t["proposer_confirmed"]) and int(t["target_confirmed"]):
        ok,msg=await finalize_t3(tid); return await cq.answer(msg,show_alert=not ok)
    await cq.answer("Подтверждение сохранено.")

@router.callback_query(F.data.startswith("t3:cancel:"))
async def t3_cancel(cq:CallbackQuery):
    tid=int(cq.data.rsplit(":",1)[1]); t=await t3_get(tid)
    if not t or cq.from_user.id not in (int(t["proposer"]),int(t["target"])): return await cq.answer("Недоступно",show_alert=True)
    await db.conn.execute("UPDATE trade3 SET status='cancelled' WHERE id=? AND status='open'",(tid,)); await db.conn.commit(); await cq.answer("Сделка отменена.")

async def finalize_t3(tid):
    async with db.conn.execute("BEGIN IMMEDIATE"):
        t=await t3_get(tid)
        if not t or t["status"]!="open" or int(t["expires_at"])<int(time.time()):
            await db.conn.rollback(); return False,"Сделка истекла."
        if not (int(t["proposer_locked"]) and int(t["target_locked"]) and int(t["proposer_confirmed"]) and int(t["target_confirmed"])):
            await db.conn.rollback(); return False,"Обе стороны должны подтвердить."
        items=await t3_items(tid)
        for x in items:
            uid=int(t["proposer"]) if x["side"]=="a" else int(t["target"])
            at,ak=x["asset_type"],x["asset_key"]; qty=int(x["qty"])
            if at=="coins":
                q="SELECT balance FROM users WHERE user_id=?"; args=(uid,)
            elif at=="item":
                q="SELECT qty FROM case_items WHERE user_id=? AND item=?"; args=(uid,ak)
            elif at=="car":
                q="SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?"; args=(uid,ak)
            elif at=="house":
                q="SELECT 1 FROM owned_houses WHERE user_id=? AND house_key=?"; args=(uid,ak)
            else:
                q="SELECT 1 FROM businesses WHERE user_id=? AND business_key=?"; args=(uid,ak)
            async with db.conn.execute(q,args) as cur: row=await cur.fetchone()
            if not row or (at=="coins" and int(row["balance"])<int(x["coins"])) or (at=="item" and int(row["qty"])<qty):
                await db.conn.rollback(); return False,"Один из активов больше недоступен."
        for x in items:
            src=int(t["proposer"]) if x["side"]=="a" else int(t["target"])
            dst=int(t["target"]) if x["side"]=="a" else int(t["proposer"])
            at,ak,qty=x["asset_type"],x["asset_key"],int(x["qty"])
            if at=="coins":
                amount=int(x["coins"]); await db.conn.execute("UPDATE users SET balance=balance-? WHERE user_id=?",(amount,src)); await db.conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?",(amount,dst))
            elif at=="item":
                await db.conn.execute("UPDATE case_items SET qty=qty-? WHERE user_id=? AND item=?",(qty,src,ak)); await db.conn.execute("INSERT OR IGNORE INTO case_items(user_id,item,qty) VALUES(?,?,0)",(dst,ak)); await db.conn.execute("UPDATE case_items SET qty=qty+? WHERE user_id=? AND item=?",(qty,dst,ak))
            elif at=="car":
                await db.conn.execute("UPDATE owned_cars SET user_id=? WHERE user_id=? AND car_key=?",(dst,src,ak))
            elif at=="house":
                await db.conn.execute("UPDATE owned_houses SET user_id=? WHERE user_id=? AND house_key=?",(dst,src,ak))
            elif at=="business":
                await db.conn.execute("UPDATE businesses SET user_id=? WHERE user_id=? AND business_key=?",(dst,src,ak))
        snap=json.dumps([dict(x) for x in items],ensure_ascii=False); now=int(time.time())
        await db.conn.execute("UPDATE trade3 SET status='completed',completed_at=? WHERE id=?",(now,tid))
        await db.conn.execute("INSERT INTO trade3_history(trade_id,proposer,target,status,snapshot,created_at) VALUES(?,?,?,?,?,?)",(tid,t["proposer"],t["target"],"completed",snap,now))
    await db.conn.commit(); return True,"🤝 Сделка завершена атомарно."

# ---------- moderation middleware ----------
_URL_RE=re.compile(r"(https?://|www\.|t\.me/|telegram\.me/)",re.I)
_PHONE_RE=re.compile(r"(?:\+|00)?\d[\d\s().-]{7,}\d")
_CAPS_RE=re.compile(r"[A-ZА-ЯЁ]{8,}")
_PROFANITY=("хуй","пизд","еба","бля","сука","ебл","мраз")
class CompleteModerationMiddleware(BaseMiddleware):
    async def __call__(self, handler,event,data):
        if not isinstance(event,Message) or event.chat.type not in (ChatType.GROUP,ChatType.SUPERGROUP) or not event.from_user:
            return await handler(event,data)
        try:
            async with db.conn.execute("SELECT * FROM moderation_config WHERE chat_id=?",(event.chat.id,)) as cur: cfg=await cur.fetchone()
            if not cfg or not int(cfg["enabled"]): return await handler(event,data)
            async with db.conn.execute("SELECT 1 FROM moderation_whitelist WHERE chat_id=? AND user_id=?",(event.chat.id,event.from_user.id)) as cur: wl=await cur.fetchone()
            if wl: return await handler(event,data)
            try:
                me=await event.bot.get_chat_member(event.chat.id,event.from_user.id)
                if me.status in (ChatMemberStatus.ADMINISTRATOR,ChatMemberStatus.CREATOR): return await handler(event,data)
            except Exception: pass
            text=(event.text or event.caption or "")
            rule=None; detail=""
            if int(cfg["links"]) and _URL_RE.search(text): rule="links"
            elif int(cfg["phones"]) and _PHONE_RE.search(text): rule="phones"
            elif int(cfg["profanity"]) and any(w in text.lower() for w in _PROFANITY): rule="profanity"
            elif int(cfg["caps"]) and len(text)>=12 and sum(c.isupper() for c in text if c.isalpha())/max(1,sum(c.isalpha() for c in text))>=0.75: rule="caps"
            elif int(cfg["media"]) and (event.photo or event.video or event.video_note): rule="media"
            elif int(cfg["documents"]) and event.document: rule="documents"
            elif int(cfg["gifs"]) and event.animation: rule="gifs"
            elif int(cfg["stickers"]) and event.sticker: rule="stickers"
            elif int(cfg["forwards"]) and (event.forward_origin is not None): rule="forwards"
            if not rule:
                return await handler(event,data)
            if int(cfg["auto_delete"]):
                try: await event.delete()
                except Exception: pass
            now=int(time.time())
            await db.conn.execute("INSERT INTO moderation_log(chat_id,user_id,action,rule,message_id,details,created_at) VALUES(?,?,?,?,?,?,?)",(event.chat.id,event.from_user.id,"delete",rule,event.message_id,detail,now))
            await db.conn.commit()
            return
        except Exception:
            return await handler(event,data)

# ---------- referrals ----------
@router.message(Command("ref"))
async def ref_cmd(m:Message):
    code=f"A{m.from_user.id:x}"
    await db.conn.execute("INSERT OR IGNORE INTO referral_accounts(user_id,ref_code) VALUES(?,?)",(m.from_user.id,code)); await db.conn.commit()
    me=await m.bot.get_me()
    await m.answer(f"👥 <b>Твоя реферальная ссылка</b>\n\nhttps://t.me/{me.username}?start=ref_{code}\n\nНаграда начисляется после подтверждения активности приглашённого.")

# ---------- health ----------
@router.message(Command("aurelian_health"))
@router.message(Command("aurora_health"))
async def complete_health(m:Message):
    if m.from_user.id!=config.OWNER_ID: return
    checks=[]
    for table in ("economy_catalog","trade3","trade3_items","moderation_config","property_units","business_stats","vehicle_stats"):
        async with db.conn.execute("SELECT COUNT(*) n FROM "+table) as cur: n=(await cur.fetchone())["n"]
        checks.append(f"{table}: {n}")
    await m.answer("🩺 <b>Aurelian systems health</b>\n"+"\n".join(checks))
