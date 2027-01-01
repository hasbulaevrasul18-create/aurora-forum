import asyncio
import logging
import secrets
import string
import time

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import config
from db import db
from mysql_db import create_promo_code_ex, pop_used_promos
from utils import esc, fmt_num

log = logging.getLogger("aurora.pay")
_tasks: set = set()  # сильные ссылки, чтобы задачи не собрал GC


def spawn(coro):
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


def gen_bonus_code() -> str:
    """Формат AURORA-ABCD123-123ABC: в первом блоке 4 буквы + 3 цифры, во втором 3 цифры + 3 буквы (все случайные).
    Код равен деньгам, поэтому берём криптостойкий secrets, а не random."""
    letters, digits = string.ascii_uppercase, string.digits
    pick = lambda alphabet, n: "".join(secrets.choice(alphabet) for _ in range(n))
    return f"AURELIAN-{pick(letters, 4)}{pick(digits, 3)}-{pick(digits, 3)}{pick(letters, 3)}"


async def issue_promo(user_id: int, donate: int, virts: int, source: str, ref: int) -> tuple[str | None, str]:
    """Создаёт бонус-код в fake_promo (Donate = донат, Money = вирты, UseCode = 1) и записывает его в реестр бота,
    чтобы потом следить: введён ли он в игре. Возвращает (код | None, предупреждение/причина ошибки)."""
    for _ in range(5):               # при совпадении кода (практически невозможно) берём другой
        code = gen_bonus_code()
        res = await create_promo_code_ex(code, donate, virts)
        if res == "dup":
            continue
        if res == "error":
            return None, "ошибка записи в MySQL"
        try:
            await db.add_promo_code(code, user_id, source, ref, donate, virts, in_mysql=(res == "ok"))
        except Exception:
            log.exception("не удалось записать код %s в реестр (код в игре создан)", code)
        return code, ("" if res == "ok" else "MySQL не настроен — код в игре НЕ создан")
    return None, "не удалось подобрать уникальный код"


async def process_used_promos(bot: Bot) -> int:
    """Один проход слежения: выданные ботом коды, которые уже есть в fake_promo_use, удаляются из fake_promo,
    помечаются использованными, а владельцу кода приходит «активирован игроком <ник>». Возвращает, сколько обработано."""
    if not config.mysql_enabled():
        return 0
    rows = await db.pending_promo_codes(500)
    if not rows:
        return 0
    used = await pop_used_promos([r["code"] for r in rows])
    done = 0
    for r in rows:
        u = used.get(r["code"].upper())
        if not u or not await db.mark_promo_used(r["code"], u["pid"], u["nick"]):
            continue
        done += 1
        who = u["nick"] or f"ID {u['pid']}"
        await db.log(0, "promo_used", f"{r['code']} by={who} owner={r['user_id']}")
        if r.get("notify"):
            try:
                await bot.send_message(
                    r["user_id"],
                    f"✅ <b>Бонус-код активирован</b>\n\n🎫 <code>{esc(r['code'])}</code>\n👤 Игрок: <b>{esc(who)}</b>\n"
                    f"💎 Получено: <b>{fmt_num(r['donate'])}</b> доната")
            except Exception:
                pass
    return done


async def schedule_cooldown_reminder(user_id, seconds, bot: Bot):
    if not config.COOLDOWN_REMINDER:
        return

    async def _w():
        await asyncio.sleep(seconds + 1)
        try:
            await bot.send_message(user_id, "⏰ Кулдаун закончился — можешь снова купить!\n/donate")
        except Exception:
            pass
    spawn(_w())


async def approve_payment(pid: int, bot: Bot):
    """Возвращает (ok, сообщение). Атомарно: один платёж = один код."""
    if not await db.claim_payment(pid):
        return False, "Платёж уже обработан"
    p = await db.get_payment(pid)
    if p.get("kind") == "topup":
        return await _approve_topup(pid, p, bot)
    if p.get("kind") == "vip":
        ok, until = await db.vip_activate_payment(pid, p["user_id"], int(p["package_bonus"]))
        if not ok:
            await db.update_payment(pid, status="pending")
            return False, "Не удалось активировать VIP. Платёж оставлен в ожидании — попробуй ещё раз."
        await db.set_cooldown(p["user_id"], config.COOLDOWN_APPROVED)
        await db.log(0, "vip_payment_approve", f"#{pid} user={p['user_id']} days={p['package_bonus']} rub={p['price_rub']}")
        try:
            from vip_system import status_line
            await bot.send_message(
                p["user_id"],
                f"👑 <b>Оплата подтверждена! AURELIAN VIP активирован.</b>\n\n"
                f"Срок: <b>{int(p['package_bonus'])} дней</b>\n{await status_line(p['user_id'])}\n\n"
                "Все VIP-преимущества уже доступны. Открой /vip, чтобы посмотреть их.",
            )
        except Exception:
            log.exception("Не удалось отправить уведомление об активации VIP пользователю %s", p["user_id"])
        return True, "VIP активирован"
    donate, virts = p["package_bonus"], p.get("virts") or 0
    code, warn = await issue_promo(p["user_id"], donate, virts, "payment", pid)

    if not code:
        await db.update_payment(pid, status="pending")  # откат, можно повторить
        return False, f"⚠️ Не удалось создать бонус-код ({warn}). Платёж оставлен в ожидании — попробуй ещё раз."

    await db.update_payment(pid, status="approved", bonus_code=code, decided_at=int(time.time()))
    # Баланс ₽ — это кошелёк: его пополняют отдельно (kind='topup'), а покупка пакета баланс не увеличивает.
    await db.set_cooldown(p["user_id"], config.COOLDOWN_APPROVED)
    spawn(schedule_cooldown_reminder(p["user_id"], config.COOLDOWN_APPROVED, bot))
    await db.log(0, "payment_approve", f"#{pid} user={p['user_id']} code={code}")

    virt_line = f"🎁 Вирты: <b>{virts}</b>\n" if virts else ""
    try:
        await bot.send_message(
            p["user_id"],
            f"✅ <b>Оплата подтверждена!</b>\n\n💎 Донат: <b>{fmt_num(donate)}</b>\n{virt_line}\n🎫 Твой бонус-код:\n<code>{esc(code)}</code>",
            parse_mode="HTML",
        )
        await bot.send_message(
            p["user_id"], f"<code>{esc(code)}</code>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📋 Скопировать", callback_data=f"copy:{code}")]]),
        )
    except Exception:
        log.warning("Не удалось отправить код пользователю %s", p["user_id"])

    return True, "Одобрено" + (f" ⚠️ {warn}" if warn else "")


async def _approve_topup(pid: int, p: dict, bot: Bot):
    """Пополнение баланса: деньги пришли — начисляем ₽ на баланс (claim_payment уже сделан)."""
    amount = p["price_rub"]
    await db.update_payment(pid, status="approved", decided_at=int(time.time()))
    await db.add_balance(p["user_id"], amount)
    await db.log(0, "topup_approve", f"#{pid} user={p['user_id']} +{amount}")
    user = await db.get_user(p["user_id"])
    try:
        await bot.send_message(p["user_id"], f"✅ <b>Баланс пополнен на {amount}₽</b>\n💰 Теперь на балансе: <b>{user['balance']}₽</b>")
    except Exception:
        log.warning("Не удалось уведомить %s о пополнении", p["user_id"])
    return True, "Одобрено"


async def pay_with_balance(user_id: int, rub: int, bot: Bot, charged_rub: int | None = None):
    """Покупка пакета доната с баланса с учётом активной акции/скидки."""
    pkg = config.DONATE_PACKAGES.get(rub)
    if not pkg:
        return False, "Пакет не найден"
    from handlers_sales import effective_package
    effective_rub, donate, _bonus_coins, virts = await effective_package(rub)
    charged_rub = effective_rub if charged_rub is None else int(charged_rub)
    if not await db.take_balance(user_id, charged_rub):
        return False, "Недостаточно средств на балансе"
    pid = await db.create_payment(user_id, donate, charged_rub, "balance", virts)
    ok, msg = await approve_payment(pid, bot)
    if not ok:  # например, MySQL недоступен — возвращаем деньги
        await db.add_balance(user_id, charged_rub)
        await db.update_payment(pid, status="failed")
        return False, msg
    await db.log(user_id, "pay_balance", f"#{pid} package={rub}₽ charged={charged_rub}₽ donate={donate}")
    return True, ""


async def reject_payment(pid: int, bot: Bot):
    if not await db.claim_payment(pid, "rejected"):
        return False
    p = await db.get_payment(pid)
    await db.update_payment(pid, decided_at=int(time.time()))
    await db.set_cooldown(p["user_id"], config.COOLDOWN_REJECTED)
    await db.log(0, "payment_reject", f"#{pid} user={p['user_id']}")
    try:
        await bot.send_message(p["user_id"], "❌ <b>Оплата отклонена</b>")
    except Exception:
        pass
    return True
