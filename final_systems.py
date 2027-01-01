"""Aurora final expansion: persistent catalogs, marketplace, secure trades, clans, season pass, goals and moderation config."""
import asyncio, json, re, time
from dataclasses import dataclass
from typing import Optional
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from db import db
import config
from utils import esc, fmt_num, safe_edit

router = Router()

FINAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS economy_catalog (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL, category TEXT DEFAULT '', price INTEGER DEFAULT 0, sell_price INTEGER DEFAULT 0, level INTEGER DEFAULT 1, stats TEXT DEFAULT '{}', active INTEGER DEFAULT 1, created_at INTEGER NOT NULL, UNIQUE(kind,key));
CREATE TABLE IF NOT EXISTS marketplace (id INTEGER PRIMARY KEY AUTOINCREMENT, seller_id INTEGER NOT NULL, asset_type TEXT NOT NULL, asset_key TEXT NOT NULL, qty INTEGER DEFAULT 1, price INTEGER NOT NULL, status TEXT DEFAULT 'active', created_at INTEGER NOT NULL, sold_at INTEGER DEFAULT 0, buyer_id INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_market_status ON marketplace(status, created_at);
CREATE TABLE IF NOT EXISTS secure_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, offerer INTEGER NOT NULL, target INTEGER NOT NULL, status TEXT DEFAULT 'pending', locked INTEGER DEFAULT 0, offerer_confirmed INTEGER DEFAULT 0, target_confirmed INTEGER DEFAULT 0, expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL, finalized_at INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS secure_trade_items (trade_id INTEGER NOT NULL, side TEXT NOT NULL, asset_type TEXT NOT NULL, asset_key TEXT NOT NULL, qty INTEGER DEFAULT 1, amount INTEGER DEFAULT 0, PRIMARY KEY(trade_id,side,asset_type,asset_key));
CREATE TABLE IF NOT EXISTS secure_trade_history (id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL, offerer INTEGER NOT NULL, target INTEGER NOT NULL, status TEXT NOT NULL, snapshot TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS clan_ranks (clan_id INTEGER NOT NULL, rank_key TEXT NOT NULL, title TEXT NOT NULL, salary INTEGER DEFAULT 0, permissions TEXT DEFAULT '[]', priority INTEGER DEFAULT 0, PRIMARY KEY(clan_id,rank_key));
CREATE TABLE IF NOT EXISTS clan_salary_log (id INTEGER PRIMARY KEY AUTOINCREMENT, clan_id INTEGER NOT NULL, user_id INTEGER NOT NULL, rank_key TEXT NOT NULL, amount INTEGER NOT NULL, paid_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS clan_upgrades (clan_id INTEGER PRIMARY KEY, level INTEGER DEFAULT 1, xp INTEGER DEFAULT 0, member_limit INTEGER DEFAULT 10, income_bonus INTEGER DEFAULT 0, war_bonus INTEGER DEFAULT 0, storage INTEGER DEFAULT 100);
CREATE TABLE IF NOT EXISTS clan_wars (id INTEGER PRIMARY KEY AUTOINCREMENT, attacker_id INTEGER NOT NULL, defender_id INTEGER NOT NULL, status TEXT DEFAULT 'pending', attacker_score INTEGER DEFAULT 0, defender_score INTEGER DEFAULT 0, started_at INTEGER DEFAULT 0, ends_at INTEGER DEFAULT 0, winner_id INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS season_pass (season_key TEXT NOT NULL, user_id INTEGER NOT NULL, xp INTEGER DEFAULT 0, premium INTEGER DEFAULT 0, PRIMARY KEY(season_key,user_id));
CREATE TABLE IF NOT EXISTS season_rewards (season_key TEXT NOT NULL, level INTEGER NOT NULL, branch TEXT NOT NULL, reward_type TEXT NOT NULL, reward_value TEXT NOT NULL, PRIMARY KEY(season_key,level,branch));
CREATE TABLE IF NOT EXISTS season_claims (season_key TEXT NOT NULL, user_id INTEGER NOT NULL, level INTEGER NOT NULL, branch TEXT NOT NULL, claimed_at INTEGER NOT NULL, PRIMARY KEY(season_key,user_id,level,branch));
CREATE TABLE IF NOT EXISTS player_goals (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL, description TEXT DEFAULT '', target INTEGER DEFAULT 1, progress INTEGER DEFAULT 0, reward INTEGER DEFAULT 0, status TEXT DEFAULT 'active', created_at INTEGER NOT NULL, completed_at INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS notification_settings (user_id INTEGER PRIMARY KEY, economy INTEGER DEFAULT 1, clan INTEGER DEFAULT 1, events INTEGER DEFAULT 1, moderation INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS moderation_words (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, word TEXT NOT NULL, action TEXT DEFAULT 'delete', UNIQUE(chat_id,word));
CREATE TABLE IF NOT EXISTS moderation_events (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, message_id INTEGER DEFAULT 0, kind TEXT NOT NULL, text_hash TEXT DEFAULT '', action TEXT DEFAULT 'delete', created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS chat_moderation (chat_id INTEGER PRIMARY KEY, enabled INTEGER DEFAULT 0, links INTEGER DEFAULT 1, mentions INTEGER DEFAULT 1, phones INTEGER DEFAULT 1, ads INTEGER DEFAULT 1, profanity INTEGER DEFAULT 1, flood INTEGER DEFAULT 1, spam INTEGER DEFAULT 1, caps INTEGER DEFAULT 0, media INTEGER DEFAULT 0, forwards INTEGER DEFAULT 0, auto_mute INTEGER DEFAULT 1, warn_limit INTEGER DEFAULT 3, mute_seconds INTEGER DEFAULT 600, updated_by INTEGER DEFAULT 0, updated_at INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS player_assets (user_id INTEGER NOT NULL, asset_type TEXT NOT NULL, asset_key TEXT NOT NULL, qty INTEGER DEFAULT 1, meta TEXT DEFAULT '{}', PRIMARY KEY(user_id,asset_type,asset_key));
CREATE TABLE IF NOT EXISTS player_stats_ext (user_id INTEGER PRIMARY KEY, wealth_score INTEGER DEFAULT 0, activity_score INTEGER DEFAULT 0, goals_completed INTEGER DEFAULT 0, trades_completed INTEGER DEFAULT 0, market_sales INTEGER DEFAULT 0);
"""

async def init_final_systems():
    await db.conn.executescript(FINAL_SCHEMA)
    await _market_column_ensure()
    await db.conn.commit()
    # Default catalog. Existing keys are preserved and never overwritten.
    now = int(time.time())
    catalogs = [
        ('house','economy','🏚 Эконом-дом','economy',50000,35000,1,'{}'),('house','standard','🏠 Стандартный дом','standard',150000,100000,1,'{}'),
        ('house','comfort','🏡 Комфортный дом','comfort',400000,280000,1,'{}'),('house','premium','🏘 Премиум-дом','premium',1000000,700000,1,'{}'),
        ('house','luxury','🏰 Luxury Mansion','luxury',5000000,3500000,1,'{}'),('house','elite','💎 Elite Residence','elite',15000000,10500000,1,'{}'),
        ('car','economy','🚗 Aurelian Compact','economy',120000,80000,1,'{"speed":120}'),('car','suv','🚙 Aurelian SUV','suv',450000,300000,1,'{"speed":170}'),
        ('car','sport','🏎 Aurelian Sport','sport',1500000,1050000,1,'{"speed":240}'),('car','super','🏁 Aurelian Super','super',6000000,4200000,1,'{"speed":320}'),
        ('car','luxury','👑 Aurelian Luxury','luxury',12000000,8400000,1,'{"speed":280}'),('car','moto','🏍 Aurelian Bike','moto',300000,210000,1,'{"speed":190}'),
        ('business','kiosk','🛒 Киоск','economy',100000,70000,1,'{"income":5000}'),('business','shop','🏪 Магазин','shop',500000,350000,1,'{"income":18000}'),
        ('business','supermarket','🛍 Супермаркет','super',2500000,1750000,1,'{"income":70000}'),('business','cafe','☕ Кафе','food',900000,630000,1,'{"income":30000}'),
        ('business','restaurant','🍽 Ресторан','food',3000000,2100000,1,'{"income":100000}'),('business','carwash','🚿 Автомойка','auto',700000,490000,1,'{"income":24000}'),
        ('business','service','🔧 СТО','auto',2000000,1400000,1,'{"income":65000}'),('business','dealership','🚘 Автосалон','auto',10000000,7000000,1,'{"income":250000}'),
        ('business','hotel','🏨 Отель','luxury',20000000,14000000,1,'{"income":500000}'),('business','casino','🎰 Казино','luxury',50000000,35000000,1,'{"income":1200000}'),
        ('business','club','🎵 Клуб','entertainment',8000000,5600000,1,'{"income":220000}'),('business','cinema','🎬 Кинотеатр','entertainment',5000000,3500000,1,'{"income":150000}'),
        ('business','gym','🏋️ Спортзал','service',2500000,1750000,1,'{"income":70000}'),('business','clinic','🏥 Клиника','service',12000000,8400000,1,'{"income":300000}'),
        ('business','bank','🏦 Банк','finance',80000000,56000000,1,'{"income":2500000}'),('business','gas','⛽ Заправка','auto',7000000,4900000,1,'{"income":180000}'),
        ('business','construction','🏗 Стройкомпания','industrial',15000000,10500000,1,'{"income":450000}'),('business','transport','🚚 Транспортная компания','industrial',12000000,8400000,1,'{"income":350000}'),
        ('business','warehouse','📦 Склад','industrial',5000000,3500000,1,'{"income":140000}'),('business','factory','🏭 Завод','industrial',40000000,28000000,1,'{"income":1000000}'),
        ('business','it','💻 IT-компания','tech',30000000,21000000,1,'{"income":900000}')]
    for kind,key,name,cat,price,sell,lvl,stats in catalogs:
        await db.conn.execute("INSERT OR IGNORE INTO economy_catalog(kind,key,name,category,price,sell_price,level,stats,created_at) VALUES(?,?,?,?,?,?,?,?,?)",(kind,key,name,cat,price,sell,lvl,stats,now))
    await db.conn.commit()


def kb(rows): return InlineKeyboardMarkup(inline_keyboard=rows)

def back(cb='menu:back'): return kb([[InlineKeyboardButton(text='◀️ Назад',callback_data=cb)]])


async def _market_column_ensure():
    async with db.conn.execute("PRAGMA table_info(marketplace)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    if 'escrowed' not in cols:
        await db.conn.execute("ALTER TABLE marketplace ADD COLUMN escrowed INTEGER DEFAULT 0")
    if 'asset_snapshot' not in cols:
        await db.conn.execute("ALTER TABLE marketplace ADD COLUMN asset_snapshot TEXT DEFAULT ''")
    await db.conn.commit()

async def _market_has_asset(uid: int, asset_type: str, asset_key: str, qty: int = 1):
    if asset_type == 'car':
        q, args = 'SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?', (uid, asset_key)
    elif asset_type == 'house':
        q, args = 'SELECT 1 FROM owned_houses WHERE user_id=? AND house_key=?', (uid, asset_key)
    elif asset_type == 'business':
        q, args = 'SELECT 1 FROM businesses WHERE user_id=? AND business_key=?', (uid, asset_key)
    elif asset_type == 'item':
        q, args = 'SELECT qty FROM case_items WHERE user_id=? AND item=?', (uid, asset_key)
    elif asset_type == 'ticket':
        q, args = 'SELECT qty FROM case_tickets WHERE user_id=? AND case_key=?', (uid, asset_key)
    elif asset_type == 'premium':
        q, args = 'SELECT 1 FROM luxury WHERE user_id=? AND item_key=?', (uid, asset_key)
    else:
        return False
    async with db.conn.execute(q, args) as cur:
        row = await cur.fetchone()
    return bool(row) and (asset_type not in {'item', 'ticket'} or int(row['qty']) >= qty)

async def _market_asset_snapshot(uid: int, asset_type: str, asset_key: str):
    queries = {
        'car': ('SELECT car_key,bought_at FROM owned_cars WHERE user_id=? AND car_key=?', (uid, asset_key)),
        'house': ('SELECT house_key,bought_at FROM owned_houses WHERE user_id=? AND house_key=?', (uid, asset_key)),
        'business': ('SELECT business_key,level,bought_at,last_claim FROM businesses WHERE user_id=? AND business_key=?', (uid, asset_key)),
        'premium': ('SELECT item_key,bought_at FROM luxury WHERE user_id=? AND item_key=?', (uid, asset_key)),
    }
    if asset_type not in queries:
        return {}
    q, args = queries[asset_type]
    async with db.conn.execute(q, args) as cur:
        row = await cur.fetchone()
    return dict(row) if row else {}

async def _market_escrow_asset(uid: int, asset_type: str, asset_key: str, qty: int):
    if asset_type == 'car':
        cur = await db.conn.execute('DELETE FROM owned_cars WHERE user_id=? AND car_key=?', (uid, asset_key))
    elif asset_type == 'house':
        cur = await db.conn.execute('DELETE FROM owned_houses WHERE user_id=? AND house_key=?', (uid, asset_key))
    elif asset_type == 'business':
        cur = await db.conn.execute('DELETE FROM businesses WHERE user_id=? AND business_key=?', (uid, asset_key))
    elif asset_type == 'item':
        cur = await db.conn.execute('UPDATE case_items SET qty=qty-? WHERE user_id=? AND item=? AND qty>=?', (qty, uid, asset_key, qty))
        await db.conn.execute('DELETE FROM case_items WHERE user_id=? AND item=? AND qty<=0', (uid, asset_key))
    elif asset_type == 'ticket':
        cur = await db.conn.execute('UPDATE case_tickets SET qty=qty-? WHERE user_id=? AND case_key=? AND qty>=?', (qty, uid, asset_key, qty))
        await db.conn.execute('DELETE FROM case_tickets WHERE user_id=? AND case_key=? AND qty<=0', (uid, asset_key))
    else:
        cur = await db.conn.execute('DELETE FROM luxury WHERE user_id=? AND item_key=?', (uid, asset_key))
    return cur.rowcount == 1

async def _market_release_asset(uid: int, asset_type: str, asset_key: str, qty: int, snapshot=None):
    now = int(time.time())
    snapshot = snapshot or {}
    if asset_type == 'car':
        await db.conn.execute('INSERT INTO owned_cars(user_id,car_key,bought_at) VALUES(?,?,?)', (uid, asset_key, int(snapshot.get('bought_at') or now)))
    elif asset_type == 'house':
        async with db.conn.execute('SELECT 1 FROM owned_houses WHERE user_id=?', (uid,)) as cur:
            if await cur.fetchone():
                raise ValueError('У владельца уже есть дом; сначала освободите слот недвижимости.')
        await db.conn.execute('INSERT INTO owned_houses(user_id,house_key,bought_at) VALUES(?,?,?)', (uid, asset_key, int(snapshot.get('bought_at') or now)))
    elif asset_type == 'business':
        await db.conn.execute('INSERT INTO businesses(user_id,business_key,level,bought_at,last_claim) VALUES(?,?,?,?,?)', (uid, asset_key, int(snapshot.get('level') or 1), int(snapshot.get('bought_at') or now), int(snapshot.get('last_claim') or 0)))
    elif asset_type == 'item':
        await db.conn.execute('INSERT OR IGNORE INTO case_items(user_id,item,qty) VALUES(?,?,0)', (uid, asset_key))
        await db.conn.execute('UPDATE case_items SET qty=qty+? WHERE user_id=? AND item=?', (qty, uid, asset_key))
    elif asset_type == 'ticket':
        await db.conn.execute('INSERT OR IGNORE INTO case_tickets(user_id,case_key,qty) VALUES(?,?,0)', (uid, asset_key))
        await db.conn.execute('UPDATE case_tickets SET qty=qty+? WHERE user_id=? AND case_key=?', (qty, uid, asset_key))
    elif asset_type == 'premium':
        await db.conn.execute('INSERT INTO luxury(user_id,item_key,bought_at) VALUES(?,?,?)', (uid, asset_key, int(snapshot.get('bought_at') or now)))

async def _market_restore_escrow(row):
    try:
        snapshot = json.loads(row['asset_snapshot'] or '{}')
    except (TypeError, ValueError, KeyError):
        snapshot = {}
    await _market_release_asset(int(row['seller_id']), str(row['asset_type']), str(row['asset_key']), int(row['qty']), snapshot)

@router.message(Command('market_sell'))
async def market_sell_cmd(m: Message):
    # Usage: /market_sell car sport 100000 [qty]
    parts = (m.text or '').split()
    if len(parts) not in (4, 5):
        return await m.answer('Формат: <code>/market_sell car|house|business|item|ticket|premium ключ цена [количество]</code>')
    at, ak = parts[1].lower(), parts[2]
    try:
        price = int(parts[3]); qty = int(parts[4]) if len(parts) == 5 else 1
    except ValueError:
        return await m.answer('Цена и количество должны быть целыми числами.')
    if at not in {'car', 'house', 'business', 'item', 'ticket', 'premium'} or not re.fullmatch(r'[A-Za-z0-9_\-]{1,64}', ak):
        return await m.answer('Недопустимый тип или ключ актива.')
    if price <= 0 or price > 2_000_000_000 or qty < 1 or qty > 10000 or (at not in {'item', 'ticket'} and qty != 1):
        return await m.answer('Проверь цену и количество. Для машин, домов, бизнесов и premium-предметов количество всегда 1.')
    uid, now = m.from_user.id, int(time.time())
    try:
        await db.conn.execute('BEGIN IMMEDIATE')
        if not await _market_has_asset(uid, at, ak, qty):
            await db.conn.rollback()
            return await m.answer('У тебя нет такого актива или его количества недостаточно.')
        async with db.conn.execute("SELECT 1 FROM marketplace WHERE seller_id=? AND asset_type=? AND asset_key=? AND status='active'", (uid, at, ak)) as cur:
            if await cur.fetchone():
                await db.conn.rollback()
                return await m.answer('Этот актив уже выставлен на продажу.')
        snapshot = await _market_asset_snapshot(uid, at, ak)
        if not await _market_escrow_asset(uid, at, ak, qty):
            await db.conn.rollback()
            return await m.answer('Не удалось зарезервировать актив. Попробуй ещё раз.')
        await db.conn.execute("INSERT INTO marketplace(seller_id,asset_type,asset_key,qty,price,status,created_at,escrowed,asset_snapshot) VALUES(?,?,?,?,?,'active',?,1,?)", (uid, at, ak, qty, price, now, json.dumps(snapshot, ensure_ascii=False)))
        await db.conn.commit()
    except Exception:
        await db.conn.rollback()
        raise
    await m.answer(f'✅ Актив выставлен на площадку и зарезервирован.\n{at}: <code>{esc(ak)}</code> × {qty}\nЦена: <b>{fmt_num(price)} 🪙</b>')

@router.message(Command('market'), F.chat.type.in_({'private','group','supergroup'}))
async def market_cmd(m: Message):
    async with db.conn.execute("SELECT id,seller_id,asset_type,asset_key,qty,price FROM marketplace WHERE status='active' ORDER BY id DESC LIMIT 10") as cur: rows=await cur.fetchall()
    if not rows: return await m.answer('🏷 <b>Торговая площадка</b>\n\nПока нет активных объявлений.')
    text=['🏷 <b>Торговая площадка</b>']
    buttons=[]
    for r in rows:
        text.append(f"\n#{r['id']} · {r['asset_type']} <code>{esc(r['asset_key'])}</code> · <b>{fmt_num(r['price'])} 🪙</b>")
        if r['seller_id'] != m.from_user.id: buttons.append([InlineKeyboardButton(text=f"🛒 Купить #{r['id']}",callback_data=f'market:buy:{r["id"]}')])
    buttons.append([InlineKeyboardButton(text='📦 Мои объявления',callback_data='market:mine')])
    await m.answer('\n'.join(text),reply_markup=kb(buttons))

@router.callback_query(F.data.startswith('market:buy:'))
async def market_buy(cq: CallbackQuery):
    try:
        lid = int(cq.data.rsplit(':', 1)[1])
    except (ValueError, IndexError):
        return await cq.answer('Некорректное объявление.', show_alert=True)
    now, buyer = int(time.time()), int(cq.from_user.id)
    try:
        await db.conn.execute('BEGIN IMMEDIATE')
        async with db.conn.execute("SELECT * FROM marketplace WHERE id=? AND status='active'", (lid,)) as cur:
            r = await cur.fetchone()
        if not r:
            await db.conn.rollback(); return await cq.answer('Объявление уже продано или снято.', show_alert=True)
        seller, price = int(r['seller_id']), int(r['price'])
        if seller == buyer:
            await db.conn.rollback(); return await cq.answer('Нельзя купить собственное объявление.', show_alert=True)
        async with db.conn.execute('SELECT balance FROM users WHERE user_id=?', (buyer,)) as cur:
            b = await cur.fetchone()
        async with db.conn.execute('SELECT 1 FROM users WHERE user_id=?', (seller,)) as cur:
            seller_exists = await cur.fetchone()
        if not seller_exists:
            await db.conn.rollback(); return await cq.answer('Аккаунт продавца не найден. Обратись к администрации.', show_alert=True)
        if not b or int(b['balance']) < price:
            await db.conn.rollback(); return await cq.answer('Недостаточно денег.', show_alert=True)
        at, ak, qty = str(r['asset_type']), str(r['asset_key']), int(r['qty'])
        try:
            asset_snapshot = json.loads(r['asset_snapshot'] or '{}')
        except (TypeError, ValueError):
            asset_snapshot = {}
        if int(r['escrowed'] or 0) == 0:
            if not await _market_has_asset(seller, at, ak, qty):
                await db.conn.rollback(); return await cq.answer('Актив продавца уже недоступен. Объявление не куплено.', show_alert=True)
            asset_snapshot = await _market_asset_snapshot(seller, at, ak)
            if not await _market_escrow_asset(seller, at, ak, qty):
                await db.conn.rollback(); return await cq.answer('Не удалось зарезервировать актив.', show_alert=True)
        # Claim listing with a conditional update; duplicate callbacks cannot pay twice.
        claim = await db.conn.execute("UPDATE marketplace SET status='sold',sold_at=?,buyer_id=? WHERE id=? AND status='active'", (now, buyer, lid))
        if claim.rowcount != 1:
            await db.conn.rollback(); return await cq.answer('Объявление уже куплено.', show_alert=True)
        await _market_release_asset(buyer, at, ak, qty, asset_snapshot)
        await db.conn.execute('UPDATE users SET balance=balance-? WHERE user_id=? AND balance>=?', (price, buyer, price))
        debit = await db.conn.execute('SELECT changes()')
        if (await debit.fetchone())[0] != 1:
            await db.conn.rollback(); return await cq.answer('Баланс изменился. Повтори покупку.', show_alert=True)
        credit = await db.conn.execute('UPDATE users SET balance=balance+? WHERE user_id=?', (price, seller))
        if credit.rowcount != 1:
            await db.conn.rollback(); return await cq.answer('Не удалось зачислить оплату продавцу.', show_alert=True)
        await db.conn.execute("INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (buyer, buyer, 'market_buy', 'coins', -price, int(b['balance']), int(b['balance'])-price, f'market #{lid}', f'market:{lid}:buyer', now))
        await db.conn.execute("INSERT INTO economy_ledger(actor_id,user_id,operation,asset,amount,before_value,after_value,reason,reference,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (buyer, seller, 'market_sale', 'coins', price, None, None, f'market #{lid}', f'market:{lid}:seller', now))
        await db.conn.commit()
    except Exception:
        await db.conn.rollback()
        raise
    await cq.answer('Покупка выполнена!')
    try:
        await cq.message.edit_text((cq.message.text or '') + f'\n\n✅ Объявление #{lid} куплено.')
    except Exception:
        pass

@router.callback_query(F.data=='market:mine')
async def market_mine(cq: CallbackQuery):
    async with db.conn.execute("SELECT id,asset_type,asset_key,price,status FROM marketplace WHERE seller_id=? ORDER BY id DESC LIMIT 15",(cq.from_user.id,)) as cur: rows=await cur.fetchall()
    if not rows: return await cq.answer('У тебя нет объявлений.',show_alert=True)
    text=['📦 <b>Мои объявления</b>']; buttons=[]
    for r in rows:
        text.append(f"#{r['id']} · {r['asset_type']} {r['asset_key']} · {r['price']} 🪙 · {r['status']}")
        if r['status']=='active': buttons.append([InlineKeyboardButton(text=f'❌ Снять #{r["id"]}',callback_data=f'market:cancel:{r["id"]}')])
    await cq.message.edit_text('\n'.join(text),reply_markup=kb(buttons+[[InlineKeyboardButton(text='◀️ Назад',callback_data='menu:back')]])); await cq.answer()

@router.callback_query(F.data.startswith('market:cancel:'))
async def market_cancel(cq: CallbackQuery):
    try:
        lid = int(cq.data.rsplit(':', 1)[1])
    except (ValueError, IndexError):
        return await cq.answer('Некорректное объявление.', show_alert=True)
    try:
        await db.conn.execute('BEGIN IMMEDIATE')
        async with db.conn.execute("SELECT * FROM marketplace WHERE id=? AND seller_id=? AND status='active'", (lid, cq.from_user.id)) as cur:
            row = await cur.fetchone()
        if not row:
            await db.conn.rollback(); return await cq.answer('Объявление уже неактивно.', show_alert=True)
        if int(row['escrowed'] or 0):
            await _market_restore_escrow(row)
        cur = await db.conn.execute("UPDATE marketplace SET status='cancelled' WHERE id=? AND seller_id=? AND status='active'", (lid, cq.from_user.id))
        if cur.rowcount != 1:
            await db.conn.rollback(); return await cq.answer('Не удалось снять объявление.', show_alert=True)
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await cq.answer('Объявление снято, актив возвращён.')

class TradeFSM(StatesGroup):
    target=State(); price=State(); asset=State()

@router.message(Command('tradeoffer'))
async def trade_offer(m:Message,state:FSMContext):
    await state.set_state(TradeFSM.target); await m.answer('🤝 Напиши @username или Telegram ID получателя.')

@router.message(TradeFSM.target)
async def trade_target(m:Message,state:FSMContext):
    u=await db.find_user((m.text or '').strip())
    if not u or u['user_id']==m.from_user.id: return await m.answer('❌ Получатель не найден или это ты.')
    await state.update_data(target=int(u['user_id'])); await state.set_state(TradeFSM.price); await m.answer('🪙 Сколько монет добавить в твою сторону? Напиши 0, если без монет.')

@router.message(TradeFSM.price)
async def trade_price(m:Message,state:FSMContext):
    try: amount=max(0,int(m.text))
    except: return await m.answer('Нужно целое число.')
    await state.update_data(amount=amount); await state.set_state(TradeFSM.asset); await m.answer('📦 Введи актив в формате: <code>item:key</code>, <code>car:key</code>, <code>house:key</code> или <code>business:key</code>.')

@router.message(TradeFSM.asset)
async def trade_asset(m:Message,state:FSMContext):
    data=await state.get_data(); raw=(m.text or '').split(':',1)
    if len(raw)!=2 or raw[0] not in {'item','car','house','business'}: return await m.answer('Формат: item:key / car:key / house:key / business:key')
    target=int(data['target']); amount=int(data['amount']); at,ak=raw
    trade_id=await secure_trade_create(m.from_user.id,target,amount,at,ak)
    await state.clear()
    if not trade_id: return await m.answer('❌ Не удалось создать сделку: актив отсутствует или денег недостаточно.')
    kb2=kb([[InlineKeyboardButton(text='🤝 Открыть сделку',callback_data=f'trade2:open:{trade_id}')]])
    await m.answer(f'📨 Сделка #{trade_id} создана и ожидает второго игрока.',reply_markup=kb2)
    try: await m.bot.send_message(target,f'🤝 <b>Тебе предложена сделка #{trade_id}</b>\nОткрой её для просмотра и подтверждения.',reply_markup=kb2)
    except Exception: pass

async def secure_trade_create(offerer,target,coins,at,ak):
    if offerer==target: return None
    async with db.conn.execute('BEGIN IMMEDIATE'):
        if at=='car': q='SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?'
        elif at=='house': q='SELECT 1 FROM owned_houses WHERE user_id=? AND house_key=?'
        elif at=='business': q='SELECT 1 FROM businesses WHERE user_id=? AND business_key=?'
        else: q='SELECT qty FROM case_items WHERE user_id=? AND item=?'
        async with db.conn.execute(q,(offerer,ak)) as cur: r=await cur.fetchone()
        if not r or (at=='item' and int(r['qty'])<1): await db.conn.rollback(); return None
        if coins:
            async with db.conn.execute('SELECT balance FROM users WHERE user_id=?',(offerer,)) as cur: b=await cur.fetchone()
            if not b or int(b['balance'])<coins: await db.conn.rollback(); return None
        now=int(time.time()); exp=now+86400
        cur=await db.conn.execute('INSERT INTO secure_trades(offerer,target,expires_at,created_at) VALUES(?,?,?,?)',(offerer,target,exp,now)); tid=cur.lastrowid
        await db.conn.execute('INSERT INTO secure_trade_items(trade_id,side,asset_type,asset_key,qty,amount) VALUES(?,?,?,?,?,?)',(tid,'offer',at,ak,1,coins))
    await db.conn.commit(); return tid

@router.callback_query(F.data.startswith('trade2:open:'))
async def trade_open(cq:CallbackQuery):
    tid=int(cq.data.rsplit(':',1)[1]); r=await trade_get(tid)
    if not r or cq.from_user.id not in (int(r['offerer']),int(r['target'])): return await cq.answer('Сделка недоступна.',show_alert=True)
    if int(r['expires_at'])<int(time.time()): await trade_expire(tid); return await cq.answer('Сделка истекла.',show_alert=True)
    async with db.conn.execute('SELECT * FROM secure_trade_items WHERE trade_id=?',(tid,)) as cur: items=await cur.fetchall()
    text=[f'🤝 <b>Сделка #{tid}</b>',f"Статус: {r['status']}"]
    for i in items: text.append(f"• {i['asset_type']}: <code>{esc(i['asset_key'])}</code> × {i['qty']}\n• Монеты: {fmt_num(i['amount'])} 🪙")
    if r['locked']: text.append('🔒 Содержимое заблокировано.')
    buttons=[]
    if not r['locked']: buttons.append([InlineKeyboardButton(text='🔒 Заблокировать мою сторону',callback_data=f'trade2:lock:{tid}')])
    buttons.append([InlineKeyboardButton(text='✅ Подтвердить',callback_data=f'trade2:confirm:{tid}'),InlineKeyboardButton(text='❌ Отмена',callback_data=f'trade2:cancel:{tid}')])
    await cq.message.edit_text('\n'.join(text),reply_markup=kb(buttons)); await cq.answer()

async def trade_get(tid):
    async with db.conn.execute('SELECT * FROM secure_trades WHERE id=?',(tid,)) as cur: return await cur.fetchone()
async def trade_expire(tid):
    await db.conn.execute("UPDATE secure_trades SET status='expired' WHERE id=? AND status='pending'",(tid,)); await db.conn.commit()

@router.callback_query(F.data.startswith('trade2:lock:'))
async def trade_lock(cq:CallbackQuery):
    tid=int(cq.data.rsplit(':',1)[1]); r=await trade_get(tid)
    if not r or cq.from_user.id not in (r['offerer'],r['target']) or r['status']!='pending': return await cq.answer('Сделка недоступна.',show_alert=True)
    await db.conn.execute('UPDATE secure_trades SET locked=1 WHERE id=? AND status="pending"',(tid,)); await db.conn.commit(); await cq.answer('Сделка заблокирована.')

@router.callback_query(F.data.startswith('trade2:confirm:'))
async def trade_confirm(cq:CallbackQuery):
    tid=int(cq.data.rsplit(':',1)[1]); r=await trade_get(tid)
    if not r or cq.from_user.id not in (r['offerer'],r['target']) or r['status']!='pending': return await cq.answer('Сделка недоступна.',show_alert=True)
    field='offerer_confirmed' if cq.from_user.id==r['offerer'] else 'target_confirmed'
    await db.conn.execute(f'UPDATE secure_trades SET {field}=1 WHERE id=?',(tid,)); await db.conn.commit()
    r=await trade_get(tid)
    if int(r['offerer_confirmed']) and int(r['target_confirmed']):
        ok,msg=await finalize_trade(tid)
        return await cq.answer(msg,show_alert=not ok)
    await cq.answer('Подтверждение сохранено. Ждём второго игрока.')

@router.callback_query(F.data.startswith('trade2:cancel:'))
async def trade_cancel(cq:CallbackQuery):
    tid=int(cq.data.rsplit(':',1)[1]); r=await trade_get(tid)
    if not r or cq.from_user.id not in (r['offerer'],r['target']): return await cq.answer('Недоступно.',show_alert=True)
    await db.conn.execute("UPDATE secure_trades SET status='cancelled' WHERE id=? AND status='pending'",(tid,)); await db.conn.commit(); await cq.answer('Сделка отменена.')

async def finalize_trade(tid):
    async with db.conn.execute('BEGIN IMMEDIATE'):
        async with db.conn.execute('SELECT * FROM secure_trades WHERE id=? AND status="pending"',(tid,)) as cur: t=await cur.fetchone()
        if not t or int(t['expires_at'])<int(time.time()): await db.conn.rollback(); return False,'Сделка истекла.'
        async with db.conn.execute('SELECT * FROM secure_trade_items WHERE trade_id=?',(tid,)) as cur: items=await cur.fetchall()
        if not items: await db.conn.rollback(); return False,'Пустая сделка.'
        for i in items:
            uid=t['offerer'] if i['side']=='offer' else t['target']
            at,ak=i['asset_type'],i['asset_key']
            if at=='car': q='SELECT 1 FROM owned_cars WHERE user_id=? AND car_key=?'
            elif at=='house': q='SELECT 1 FROM owned_houses WHERE user_id=? AND house_key=?'
            elif at=='business': q='SELECT 1 FROM businesses WHERE user_id=? AND business_key=?'
            else: q='SELECT qty FROM case_items WHERE user_id=? AND item=?'
            async with db.conn.execute(q,(uid,ak)) as cur: row=await cur.fetchone()
            if not row or (at=='item' and int(row['qty'])<1): await db.conn.rollback(); return False,'Один из активов уже недоступен.'
        for i in items:
            src=t['offerer'] if i['side']=='offer' else t['target']; dst=t['target'] if i['side']=='offer' else t['offerer']; at,ak=i['asset_type'],i['asset_key']
            if at=='car':
                await db.conn.execute('UPDATE owned_cars SET user_id=? WHERE user_id=? AND car_key=?',(dst,src,ak))
            elif at=='house':
                # one-house legacy schema: move only if destination has no house
                async with db.conn.execute('SELECT 1 FROM owned_houses WHERE user_id=?',(dst,)) as cur: occupied=await cur.fetchone()
                if occupied: await db.conn.rollback(); return False,'Получатель уже владеет домом.'
                await db.conn.execute('UPDATE owned_houses SET user_id=? WHERE user_id=? AND house_key=?',(dst,src,ak))
            elif at=='business':
                await db.conn.execute('UPDATE businesses SET user_id=? WHERE user_id=? AND business_key=?',(dst,src,ak))
            else:
                await db.conn.execute('UPDATE case_items SET qty=qty-1 WHERE user_id=? AND item=?',(src,ak)); await db.conn.execute('INSERT OR IGNORE INTO case_items(user_id,item,qty) VALUES(?,?,0)',(dst,ak)); await db.conn.execute('UPDATE case_items SET qty=qty+1 WHERE user_id=? AND item=?',(dst,ak))
            if int(i['amount']):
                async with db.conn.execute('SELECT balance FROM users WHERE user_id=?',(src,)) as cur: b=await cur.fetchone()
                if not b or int(b['balance'])<int(i['amount']): await db.conn.rollback(); return False,'Недостаточно монет для сделки.'
                await db.conn.execute('UPDATE users SET balance=balance-? WHERE user_id=?',(i['amount'],src)); await db.conn.execute('UPDATE users SET balance=balance+? WHERE user_id=?',(i['amount'],dst))
        snap=json.dumps([dict(x) for x in items],ensure_ascii=False); now=int(time.time())
        await db.conn.execute("UPDATE secure_trades SET status='completed',finalized_at=? WHERE id=?",(now,tid)); await db.conn.execute('INSERT INTO secure_trade_history(trade_id,offerer,target,status,snapshot,created_at) VALUES(?,?,?,?,?,?)',(tid,t['offerer'],t['target'],'completed',snap,now))
    await db.conn.commit(); return True,'Сделка завершена атомарно.'

@router.message(Command('seasonpass'))
async def seasonpass(m:Message):
    key=await current_season(); row=await season_get(key,m.from_user.id)
    level=min(100,int(row['xp'])//1000+1); progress=int(row['xp'])%1000
    await m.answer(f'🌟 <b>Сезонный пропуск {key}</b>\nУровень: <b>{level}/100</b>\nXP: <b>{progress}/1000</b>\nВетка: {"VIP + бесплатная" if row["premium"] else "Бесплатная"}',reply_markup=kb([[InlineKeyboardButton(text='🎁 Награды',callback_data='season:page:1')],[InlineKeyboardButton(text='◀️ Назад',callback_data='menu:back')]]))

async def current_season(): return time.strftime('%Y-%m',time.gmtime())
async def season_get(key,uid):
    async with db.conn.execute('SELECT * FROM season_pass WHERE season_key=? AND user_id=?',(key,uid)) as cur: r=await cur.fetchone()
    if not r:
        await db.conn.execute('INSERT OR IGNORE INTO season_pass(season_key,user_id) VALUES(?,?)',(key,uid)); await db.conn.commit()
        async with db.conn.execute('SELECT * FROM season_pass WHERE season_key=? AND user_id=?',(key,uid)) as cur: r=await cur.fetchone()
    async with db.conn.execute('SELECT vip_until FROM profiles WHERE user_id=?',(uid,)) as cur: profile=await cur.fetchone()
    premium=bool(profile and int(profile['vip_until'] or 0)>int(time.time()))
    if int(r['premium'] or 0)!=int(premium):
        await db.conn.execute('UPDATE season_pass SET premium=? WHERE season_key=? AND user_id=?',(int(premium),key,uid)); await db.conn.commit()
        async with db.conn.execute('SELECT * FROM season_pass WHERE season_key=? AND user_id=?',(key,uid)) as cur: r=await cur.fetchone()
    return r

@router.callback_query(F.data=='season:rewards')
async def season_rewards_legacy(cq:CallbackQuery):
    await show_season_rewards(cq,1)

@router.callback_query(F.data.startswith('season:page:'))
async def season_rewards_page(cq:CallbackQuery):
    try: page=max(1,min(10,int(cq.data.rsplit(':',1)[1])))
    except ValueError: page=1
    await show_season_rewards(cq,page)

async def show_season_rewards(cq:CallbackQuery,page:int):
    key=await current_season(); row=await season_get(key,cq.from_user.id)
    level=min(100,int(row['xp'])//1000+1); first=(page-1)*10+1; last=min(100,page*10)
    lines=[f'🎁 <b>Награды сезона · {first}–{last}/100</b>',f'Текущий уровень: <b>{level}/100</b>']
    buttons=[]
    for n in range(first,last+1):
        free_claimed=False; vip_claimed=False
        async with db.conn.execute('SELECT branch FROM season_claims WHERE season_key=? AND user_id=? AND level=?',(key,cq.from_user.id,n)) as cur: claims={x['branch'] for x in await cur.fetchall()}
        free_reward=100+n*25; vip_reward=250+n*50
        lines.append(f'\n<b>{n} уровень</b> · {"🔓" if n<=level else "🔒"}\nБесплатно: {free_reward} 🪙 {"✅" if "free" in claims else ""}')
        if n<=level and 'free' not in claims:
            buttons.append([InlineKeyboardButton(text=f'🎁 Забрать бесплатную · {n}',callback_data=f'season:claim:{n}:free')])
        if row['premium']:
            lines.append(f'VIP: {vip_reward} 🪙 {"✅" if "vip" in claims else ""}')
            if n<=level and 'vip' not in claims:
                buttons.append([InlineKeyboardButton(text=f'💎 Забрать VIP · {n}',callback_data=f'season:claim:{n}:vip')])
    nav=[]
    if page>1: nav.append(InlineKeyboardButton(text='◀️ Назад',callback_data=f'season:page:{page-1}'))
    if page<10: nav.append(InlineKeyboardButton(text='Вперёд ▶️',callback_data=f'season:page:{page+1}'))
    if nav: buttons.append(nav)
    buttons.append([InlineKeyboardButton(text='◀️ В меню',callback_data='menu:back')])
    await cq.message.edit_text('\n'.join(lines),reply_markup=kb(buttons)); await cq.answer()

@router.callback_query(F.data.startswith('season:claim:'))
async def season_claim(cq:CallbackQuery):
    key=await current_season(); parts=cq.data.split(':')
    try: level=int(parts[2])
    except (ValueError,IndexError): return await cq.answer('Некорректный уровень.',show_alert=True)
    branch=parts[3] if len(parts)>3 else 'free'
    if branch not in ('free','vip') or not 1<=level<=100: return await cq.answer('Некорректная награда.',show_alert=True)
    row=await season_get(key,cq.from_user.id)
    if int(row['xp']) < (level-1)*1000: return await cq.answer('Уровень ещё не достигнут.',show_alert=True)
    if branch=='vip' and not int(row['premium']): return await cq.answer('VIP-ветка доступна только при активном VIP.',show_alert=True)
    reward=(100+level*25) if branch=='free' else (250+level*50)
    await db.get_profile(cq.from_user.id)
    try:
        await db.conn.execute('BEGIN IMMEDIATE')
        cur=await db.conn.execute('INSERT OR IGNORE INTO season_claims(season_key,user_id,level,branch,claimed_at) VALUES(?,?,?,?,?)',(key,cq.from_user.id,level,branch,int(time.time())))
        if not cur.rowcount:
            await db.conn.rollback(); return await cq.answer('Эта награда уже получена.',show_alert=True)
        await db.conn.execute('UPDATE profiles SET coins=coins+? WHERE user_id=?',(reward,cq.from_user.id))
        await db.conn.commit()
    except Exception:
        await db.conn.rollback(); raise
    await cq.answer(f'+{reward} 🪙')
    await show_season_rewards(cq,(level-1)//10+1)

@router.message(Command('goals'))
async def goals(m:Message):
    async with db.conn.execute("SELECT * FROM player_goals WHERE user_id=? AND status='active' ORDER BY id DESC LIMIT 10",(m.from_user.id,)) as cur: rows=await cur.fetchall()
    if not rows:
        await db.conn.execute("INSERT INTO player_goals(user_id,title,description,target,reward,created_at) VALUES(?,?,?,?,?,?)",(m.from_user.id,'Активность','Набери 10 единиц прогресса.',10,250,int(time.time()))); await db.conn.commit(); rows=[]
    if not rows:
        async with db.conn.execute("SELECT * FROM player_goals WHERE user_id=? AND status='active' ORDER BY id DESC LIMIT 10",(m.from_user.id,)) as cur: rows=await cur.fetchall()
    text=['🎯 <b>Личные цели</b>'];
    for r in rows: text.append(f'#{r["id"]} {esc(r["title"])} — {r["progress"]}/{r["target"]} · награда {r["reward"]} 🪙')
    await m.answer('\n'.join(text))

@router.message(Command('claninfo'))
async def claninfo(m:Message):
    async with db.conn.execute('SELECT cm.*,c.name,c.treasury FROM clan_members cm JOIN clans c ON c.id=cm.clan_id WHERE cm.user_id=? ORDER BY cm.joined_at DESC LIMIT 1',(m.from_user.id,)) as cur: r=await cur.fetchone()
    if not r: return await m.answer('👑 Ты не состоишь в клане.')
    async with db.conn.execute('SELECT * FROM clan_upgrades WHERE clan_id=?',(r['clan_id'],)) as cur: u=await cur.fetchone()
    await m.answer(f'👑 <b>{esc(r["name"])}</b>\nРоль: {esc(r["role"])}\nКазна: {fmt_num(r["treasury"])} 🪙\nУровень: {u["level"] if u else 1}\nЛимит: {u["member_limit"] if u else 10}')

@router.callback_query(F.data=='admin:final')
async def admin_final(cq:CallbackQuery):
    if cq.from_user.id!=config.OWNER_ID: return
    await cq.message.edit_text('🛠 <b>AURELIAN — управление системами</b>\n\nВыбери категорию:',reply_markup=kb([
        [InlineKeyboardButton(text='💰 Экономика',callback_data='adminfinal:economy'),InlineKeyboardButton(text='🎁 Выдача',callback_data='adminfinal:give')],
        [InlineKeyboardButton(text='🏠 Недвижимость',callback_data='adminfinal:houses'),InlineKeyboardButton(text='🚗 Машины',callback_data='adminfinal:cars')],
        [InlineKeyboardButton(text='🏢 Бизнесы',callback_data='adminfinal:business'),InlineKeyboardButton(text='👑 Кланы',callback_data='adminfinal:clans')],
        [InlineKeyboardButton(text='🤝 Торговля',callback_data='adminfinal:trade'),InlineKeyboardButton(text='🎟 Сезон',callback_data='adminfinal:season')],
        [InlineKeyboardButton(text='🛡 Модерация',callback_data='adminfinal:mod'),InlineKeyboardButton(text='📊 Статистика',callback_data='adminfinal:stats')],
        [InlineKeyboardButton(text='📚 Каталоги',callback_data='adminfinal:catalog'),InlineKeyboardButton(text='📜 Журнал',callback_data='adminfinal:logs')],
        [InlineKeyboardButton(text='🧩 Полное управление',callback_data='admin:complete')],
        [InlineKeyboardButton(text='◀️ В старую админку',callback_data='admin:panel')]
    ])); await cq.answer()

@router.callback_query(F.data.startswith('adminfinal:'))
async def admin_final_section(cq:CallbackQuery):
    if cq.from_user.id!=config.OWNER_ID: return
    s=cq.data.split(':',1)[1]
    if s=='stats':
        vals={}
        for t in ('users','marketplace','secure_trades','clans','businesses','owned_cars','owned_houses'):
            async with db.conn.execute(f'SELECT COUNT(*) FROM {t}') as cur: vals[t]=(await cur.fetchone())[0]
        text='📊 <b>Финальная статистика</b>\n'+'\n'.join(f'{k}: <b>{v}</b>' for k,v in vals.items())
    elif s=='logs':
        async with db.conn.execute('SELECT id,actor_id,action,details,ts FROM logs ORDER BY id DESC LIMIT 15') as cur: rows=await cur.fetchall()
        text='📜 <b>Журнал</b>\n'+'\n'.join(f'#{r["id"]} · {r["actor_id"]} · {esc(r["action"])}' for r in rows) or 'Пусто'
    elif s=='catalog':
        async with db.conn.execute("SELECT kind,COUNT(*) n FROM economy_catalog WHERE active=1 GROUP BY kind") as cur: rows=await cur.fetchall()
        text='📚 <b>Каталоги</b>\n'+'\n'.join(f'{r["kind"]}: {r["n"]}' for r in rows)+'\n\nКаталоги хранятся в БД и могут расширяться без изменения Python.'
    elif s=='mod': text='🛡 <b>Модерация</b>\nНастройки групп хранятся отдельно. Используй /guard в группе; финальные параметры сохраняются в chat_moderation.'
    elif s=='season': text='🎟 <b>Сезон</b>\nТекущий сезон: '+await current_season()+'\n100 уровней, 1000 XP за уровень.'
    elif s=='trade': text='🤝 <b>Торговля</b>\nЕсть защищённые двухсторонние сделки и отдельная торговая площадка.'
    else: text=f'Раздел <b>{esc(s)}</b> подготовлен. Управление существующими сущностями остаётся в их штатных inline-меню.'
    await cq.message.edit_text(text,reply_markup=back('admin:final')); await cq.answer()
