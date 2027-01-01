"""Сервис VIP: срок действия, бонусы к доходу/XP и скидки каталога."""
import time

import config
from db import db
from utils import fmt_dt, fmt_num


async def vip_until(user_id: int) -> int:
    async with db.conn.execute("SELECT vip_until FROM profiles WHERE user_id=?", (user_id,)) as cur:
        row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


async def is_vip(user_id: int) -> bool:
    return await vip_until(user_id) > int(time.time())


async def income_bonus(user_id: int, amount: int) -> int:
    amount = max(0, int(amount))
    if amount and await is_vip(user_id):
        return amount * (100 + config.VIP_INCOME_BONUS_PCT) // 100
    return amount


async def shop_price(user_id: int, amount: int) -> int:
    amount = max(1, int(amount))
    if await is_vip(user_id):
        return max(1, (amount * (100 - config.VIP_SHOP_DISCOUNT_PCT) + 99) // 100)
    return amount


async def status_line(user_id: int) -> str:
    until = await vip_until(user_id)
    if until <= int(time.time()):
        return "💎 VIP: <b>не активен</b>"
    return f"💎 <b>ГРИША AI VIP</b> активен до <b>{fmt_dt(until)} МСК</b>"


async def perks_text(user_id: int) -> str:
    until = await vip_until(user_id)
    if until > int(time.time()):
        status = f"<b>Активен до {fmt_dt(until)} МСК</b>"
    else:
        status = "<b>Не активен</b>"
    return (
        f"💎 <b>ГРИША AI VIP</b>\n{status}\n\n"
        f"💰 +{config.VIP_INCOME_BONUS_PCT}% к заработку на работе, бизнесах, ежедневных бонусах, сундуках, рыбалке и шахте\n"
        f"⭐ +{config.VIP_XP_BONUS_PCT}% к получаемому XP\n"
        f"🏷 −{config.VIP_SHOP_DISCOUNT_PCT}% на игровые покупки домов, машин и бизнесов\n"
        f"🎁 Ежедневный VIP-бонус: +{fmt_num(config.VIP_DAILY_BONUS)} 🪙\n"
        "👑 VIP-значок в профиле и особый статус\n"
        "✨ Продление VIP прибавляется к текущему сроку, если статус ещё действует."
    )
