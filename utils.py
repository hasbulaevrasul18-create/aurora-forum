import datetime
import html

_MSK = datetime.timezone(datetime.timedelta(hours=3))


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""))


def mention(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{esc(name) or user_id}</a>'


def fmt_num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def fmt_wait(sec: int) -> str:
    """90 -> '1 мин 30 сек', 45 -> '45 сек'."""
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec} сек"
    m, r = divmod(sec, 60)
    return f"{m} мин {r} сек" if r else f"{m} мин"


async def safe_edit(message, text, reply_markup=None):
    """edit_text, который не падает на 'message is not modified' и т.п."""
    from aiogram.exceptions import TelegramBadRequest
    try:
        if getattr(message, "photo", None):
            await message.edit_caption(caption=text[:1024], reply_markup=reply_markup)
        else:
            await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest:
        pass


def fmt_dt(ts) -> str:
    return datetime.datetime.fromtimestamp(ts, _MSK).strftime("%d.%m.%Y %H:%M") if ts else "—"


def post_label(kind: str, title: str, level: int = 0) -> str:
    """'Админ • 2 ур.' / 'Полиция СФ'."""
    if kind == "admin" and level:
        return f"{title} • {level} ур."
    return title or "—"


_MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]


def msk_now() -> datetime.datetime:
    return datetime.datetime.now(_MSK)


def week_key(offset: int = 0) -> str:
    """Дата понедельника недели по МСК ('2026-11-30'). offset=-1 — прошлая неделя."""
    n = msk_now().date()
    monday = n - datetime.timedelta(days=n.weekday()) + datetime.timedelta(weeks=offset)
    return monday.isoformat()


def week_range_txt(key: str) -> str:
    d = datetime.date.fromisoformat(key)
    return f"{d:%d.%m} — {d + datetime.timedelta(days=6):%d.%m}"


def week_left_txt() -> str:
    """Сколько осталось до конца недели (понедельник 00:00 МСК)."""
    n = msk_now()
    end = (n + datetime.timedelta(days=7 - n.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    sec = int((end - n).total_seconds())
    d, r = divmod(sec, 86400)
    return f"{d} д {r // 3600} ч" if d else f"{r // 3600} ч {r % 3600 // 60} мин"


def until_midnight_txt() -> str:
    n = msk_now()
    end = (n + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    sec = int((end - n).total_seconds())
    return f"{sec // 3600} ч {sec % 3600 // 60} мин"


def month_start_ts() -> int:
    """Начало текущего календарного месяца по МСК (unix)."""
    n = datetime.datetime.now(_MSK)
    return int(n.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())


def month_title() -> str:
    n = datetime.datetime.now(_MSK)
    return f"{_MONTHS[n.month - 1].capitalize()} {n.year}"


def stars_txt(avg: float) -> str:
    """4.6 -> '4.6 ★'"""
    return f"{avg:.1f} ★"
