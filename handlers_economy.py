from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup
from db import db
from utils import fmt_num, esc, safe_edit
from media import send_media
router=Router()
BUSINESSES={"coffee":{"name":"☕ Кофейня","price":15000,"income":450,"max":5},"carwash":{"name":"🚗 Автомойка","price":35000,"income":1100,"max":5},"shop":{"name":"🏪 Магазин","price":90000,"income":3200,"max":5},"club":{"name":"🎉 Ночной клуб","price":250000,"income":10000,"max":5},"casino":{"name":"🎰 VIP-казино","price":750000,"income":32000,"max":5}}
HOUSES={"flat":{"name":"🏢 Премиум-квартира","price":50000},"villa":{"name":"🏡 Вилла","price":250000},"mansion":{"name":"🏰 Особняк","price":1000000}}
CARS={"sport":{"name":"🏎 Спорткар","price":120000},"suv":{"name":"🚙 Премиум SUV","price":220000},"super":{"name":"🚀 Суперкар","price":800000}}
async def claim(uid):
 return await db.claim_business_income(uid, {key: value["income"] for key, value in BUSINESSES.items()})
async def text(uid):
 earned=await claim(uid); bal=(await db.get_profile(uid))["coins"]; cur=await db.conn.execute("SELECT business_key,level FROM businesses WHERE user_id=?",(uid,)); bs=await cur.fetchall(); cur=await db.conn.execute("SELECT house_key FROM owned_houses WHERE user_id=?",(uid,)); h=await cur.fetchone(); cur=await db.conn.execute("SELECT car_key FROM owned_cars WHERE user_id=?",(uid,)); cars=await cur.fetchall()
 out=["🏙 <b>Империя</b>",f"🪙 Баланс: <b>{fmt_num(bal)}</b>"]
 if earned: out.append(f"💰 Доход: <b>+{fmt_num(earned)} 🪙</b>")
 out.append("\n<b>Бизнесы:</b>")
 out += [f"• {BUSINESSES[k]['name']} — ур. {lv} • {fmt_num(BUSINESSES[k]['income']*lv)} 🪙/ч" for k,lv in bs] or ["• пока нет"]
 out.append("\n<b>Дом:</b> "+(HOUSES[h[0]]["name"] if h else "нет")); out.append("<b>Машины:</b> "+(", ".join(CARS[x[0]]["name"] for x in cars) if cars else "нет")); return "\n".join(out)
def kb():
 rows=[[Btn(text=f"Купить {v['name']} — {fmt_num(v['price'])}🪙",callback_data=f"biz:buy:{k}")] for k,v in BUSINESSES.items()]; rows += [[Btn(text="🏡 Дома",callback_data="biz:houses"),Btn(text="🚗 Машины",callback_data="biz:cars")],[Btn(text="🔄 Забрать доход",callback_data="biz:claim")]]; return InlineKeyboardMarkup(inline_keyboard=rows)
@router.message(Command("business","бизнес","империя","economy","экономика"), F.chat.type.in_({"private","group","supergroup"}))
async def cmd_business(m:Message): await send_media(m, "business", await text(m.from_user.id), kb())
@router.callback_query(F.data=="biz:claim")
async def cb_claim(cq:CallbackQuery): await safe_edit(cq.message,await text(cq.from_user.id),kb()); await cq.answer("Доход обновлён")
@router.callback_query(F.data.startswith("biz:buy:"))
async def cb_buy(cq:CallbackQuery):
 key=cq.data.split(":")[2]
 v=BUSINESSES.get(key)
 if not v: return await cq.answer("Нет такого бизнеса",show_alert=True)
 ok, result, price=await db.purchase_economy_asset(cq.from_user.id,"business",key,v["price"],v["max"])
 if not ok: return await cq.answer(result,show_alert=True)
 await safe_edit(cq.message,await text(cq.from_user.id),kb())
 await cq.answer(f"Покупка выполнена: −{fmt_num(price)} 🪙")

@router.callback_query(F.data=="biz:houses")
async def cb_houses(cq:CallbackQuery):
 rows=[[Btn(text=f"{v['name']} — {fmt_num(v['price'])}🪙",callback_data=f"house:{k}")] for k,v in HOUSES.items()]+[[Btn(text="◀️ Назад",callback_data="biz:claim")]]
 await send_media(cq.message, "houses", "🏡 <b>Каталог домов</b>\nВыбери недвижимость. Для VIP действует скидка 10%.", InlineKeyboardMarkup(inline_keyboard=rows), replace=True)
 await cq.answer()
@router.callback_query(F.data.startswith("house:"))
async def cb_house(cq:CallbackQuery):
 key=cq.data.split(":")[1]
 v=HOUSES.get(key)
 if not v: return await cq.answer("Такого дома нет", show_alert=True)
 ok, result, price=await db.purchase_economy_asset(cq.from_user.id,"house",key,v["price"])
 if not ok: return await cq.answer(result,show_alert=True)
 await safe_edit(cq.message,await text(cq.from_user.id),kb())
 await cq.answer(f"🏡 Дом куплен: −{fmt_num(price)} 🪙")

@router.callback_query(F.data=="biz:cars")
async def cb_cars(cq:CallbackQuery):
 rows=[[Btn(text=f"{v['name']} — {fmt_num(v['price'])}🪙",callback_data=f"car:{k}")] for k,v in CARS.items()]+[[Btn(text="◀️ Назад",callback_data="biz:claim")]]
 await send_media(cq.message, "cars", "🚗 <b>Каталог автомобилей</b>\nВыбери машину. Для VIP действует скидка 10%.", InlineKeyboardMarkup(inline_keyboard=rows), replace=True)
 await cq.answer()
@router.callback_query(F.data.startswith("car:"))
async def cb_car(cq:CallbackQuery):
 key=cq.data.split(":")[1]
 v=CARS.get(key)
 if not v: return await cq.answer("Такой машины нет", show_alert=True)
 ok, result, price=await db.purchase_economy_asset(cq.from_user.id,"car",key,v["price"])
 if not ok: return await cq.answer(result,show_alert=True)
 await safe_edit(cq.message,await text(cq.from_user.id),kb())
 await cq.answer(f"🚗 Машина куплена: −{fmt_num(price)} 🪙")

# Удобные игровые команды в чатах: они используют то же меню, что и /business.
@router.message(Command("house", "дом", "дома"), F.chat.type.in_({"private", "group", "supergroup"}))
async def cmd_house(m: Message):
    await send_media(m, "houses", "🏠 <b>Каталог домов</b>\nОткрой /business и выбери «🏡 Дома». VIP получает скидку 10%.", kb())

@router.message(Command("cars", "car", "машина", "машины", "гараж"), F.chat.type.in_({"private", "group", "supergroup"}))
async def cmd_cars(m: Message):
    await send_media(m, "cars", "🚗 <b>Гараж</b>\nОткрой /business и выбери «🚗 Машины». VIP получает скидку 10%.", kb())
