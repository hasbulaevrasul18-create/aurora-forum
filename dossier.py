"""🗂 Досье человека: всё о кандидате / админе одним взглядом.

Показывается:
  • коротким блоком прямо в карточке заявки и в карточке состава (решение — за десять секунд);
  • полностью — по кнопке «🗂 Полное досье» (см. handlers_dossier.py).
Здесь только сборка текста из базы, без роутера — модуль безопасно импортируют и заявки, и состав.
"""
import time

import config
from db import db
from utils import esc, fmt_dt, post_label

OUTCOME = {"left": "🚪 ушёл сам", "failed": "❌ не отстоял", "served": "✅ отстоял", "replaced": "🔄 перевод"}
APP_ICON = {"pending": "⏳", "accepted": "✅", "rejected": "❌"}
CMP_ICON = {"pending": "⏳", "accepted": "✅", "rejected": "❌"}


def _days(p: dict) -> int:
    end = p.get("ended_at") or int(time.time())
    return max(0, (end - (p.get("started_at") or end)) // 86400)


def _short(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _post_name(p: dict) -> str:
    return post_label(p["kind"], p["title"], p.get("level") or 0)


def _cnt(items: list, key: str, val: str) -> int:
    return sum(1 for i in items if i.get(key) == val)


async def compact(user_id: int, exclude_app: int = 0) -> str:
    """Короткий блок (4–7 строк) для карточки. Пустые разделы не показываются, кроме «чистой» репутации."""
    d = await db.dossier_data(user_id, exclude_app)
    lines = ["🗂 <b>Досье</b>"]
    flags = []
    if d["blacklisted"]:
        flags.append("🚫 в ЧС бота")
    if d["mute"]:
        flags.append("🔇 в муте")
    if flags:
        lines.append(" • ".join(flags))

    # прошлые заявки
    apps = d["apps"]
    if apps:
        lines.append(f"📝 Прошлые заявки: <b>{len(apps)}</b> (✅ {_cnt(apps, 'status', 'accepted')} • ❌ {_cnt(apps, 'status', 'rejected')}"
                     + (f" • ⏳ {_cnt(apps, 'status', 'pending')}" if _cnt(apps, 'status', 'pending') else "") + ")")
        last_no = next((a for a in apps if a["status"] == "rejected"), None)
        if last_no:
            why = f" — «{esc(_short(last_no['comment'], 60))}»" if last_no.get("comment") else ""
            lines.append(f"   └ последний отказ: {esc(_short(last_no['position_title'], 30))}, {fmt_dt(last_no.get('decided_at') or last_no['created_at'])[:10]}{why}")
    else:
        lines.append("📝 Прошлых заявок нет (первая)")

    # где стоял раньше и чем закончил
    ended = [p for p in d["posts"] if p["status"] == "ended" and p["outcome"] != "replaced"]
    active = [p for p in d["posts"] if p["status"] == "active"]
    if active:
        lines.append("🏷 Сейчас: " + ", ".join(f"<b>{esc(_post_name(p))}</b> ({_days(p)} дн.)" for p in active[:3]))
    if ended:
        served, failed, left = (_cnt(ended, "outcome", "served"), _cnt(ended, "outcome", "failed"), _cnt(ended, "outcome", "left"))
        lines.append(f"📜 Раньше стоял: <b>{len(ended)}</b> (✅ отстоял {served} • ❌ не отстоял {failed} • 🚪 ушёл {left})")
        p0 = ended[0]
        lines.append(f"   └ последняя: {esc(_post_name(p0))} — {OUTCOME.get(p0['outcome'], p0['outcome'])}, {_days(p0)} дн.")
    elif not active:
        lines.append("📜 Должностей раньше не было")

    # выговоры и жалобы
    warns = d["warns"]
    w_act = sum(1 for w in warns if w["active"] and w.get("post_status") == "active")
    lines.append(f"⚠️ Выговоры: <b>{len(warns)}</b> за всё время" + (f" • сейчас активных <b>{w_act}</b>" if w_act else ""))
    cmp_ = d["complaints"]
    if cmp_:
        lines.append(f"🚨 Жалобы на него: <b>{len(cmp_)}</b> (✅ принято {_cnt(cmp_, 'status', 'accepted')} • "
                     f"❌ отклонено {_cnt(cmp_, 'status', 'rejected')} • ⏳ {_cnt(cmp_, 'status', 'pending')})")
    else:
        lines.append("🚨 Жалоб на него нет")

    # экзамен и оценки игроков
    ex = d["exam"]
    if config.EXAM_ENABLED and ex:
        lines.append(f"📚 Экзамен: последний <b>{ex['score']}/{ex['total']}</b> {'✅ сдан' if ex['passed'] else '❌ не сдан'} (попыток: {d['exam_n']['tries']})")
    r = d["rating"]
    if r["n"]:
        lines.append(f"⭐ Оценка игроков (как админа): <b>{r['avg']:.1f}</b> из 5 (оценок: {r['n']})")
    return "\n".join(lines)


async def full(user_id: int, exclude_app: int = 0, show_complaint_text: bool = False) -> str:
    """Полное досье. Тексты жалоб показываем только владельцу (show_complaint_text)."""
    d = await db.dossier_data(user_id, exclude_app)
    u = d["user"] or {}
    who = u.get("full_name") or str(user_id)
    if u.get("username"):
        who += f" (@{u['username']})"
    out = [f"🗂 <b>Полное досье</b>\n👤 {esc(who)} • <code>{user_id}</code>"]
    if u.get("game_nick"):
        out.append(f"🎮 Ник: <code>{esc(u['game_nick'])}</code>")
    if u.get("created_at"):
        out.append(f"📅 В боте с: {fmt_dt(u['created_at'])[:10]}")
    if d["blacklisted"]:
        out.append("🚫 <b>В чёрном списке бота</b>")
    if d["mute"]:
        m = d["mute"]
        out.append(f"🔇 <b>В муте</b> {'навсегда' if not m['until_ts'] else 'до ' + fmt_dt(m['until_ts'])}"
                   + (f" — {esc(m['reason'])}" if m.get("reason") else ""))

    out.append("\n<b>📝 Заявки</b>" + ("" if d["apps"] else "\nпрошлых нет"))
    for a in d["apps"][:10]:
        line = f"{APP_ICON.get(a['status'], '•')} #{a['id']} {esc(_short(a['position_title'], 32))} — {fmt_dt(a['created_at'])[:10]}"
        if a["status"] != "pending" and a.get("comment"):
            line += f"\n   💬 {esc(_short(a['comment'], 120))}"
        out.append(line)
    if len(d["apps"]) > 10:
        out.append(f"…и ещё {len(d['apps']) - 10}")

    out.append("\n<b>🏷 Должности</b>" + ("" if d["posts"] else "\nникогда не стоял"))
    for p in d["posts"][:10]:
        if p["status"] == "active":
            res = f"🟢 стоит {_days(p)} дн."
        else:
            res = f"{OUTCOME.get(p['outcome'], p['outcome'])}, {_days(p)} дн. ({fmt_dt(p['started_at'])[:10]} → {fmt_dt(p['ended_at'])[:10]})"
        out.append(f"• {esc(_post_name(p))} — {res}")

    out.append("\n<b>⚠️ Выговоры</b>" + ("" if d["warns"] else "\nнет"))
    for w in d["warns"][:10]:
        mark = "🔴" if w["active"] and w.get("post_status") == "active" else "⚪️"
        out.append(f"{mark} {fmt_dt(w['created_at'])[:10]} • {esc(_short(w.get('post_title') or '—', 24))}"
                   + (f" — {esc(_short(w['reason'], 100))}" if w.get("reason") else ""))

    out.append("\n<b>🚨 Жалобы на него</b>" + ("" if d["complaints"] else "\nнет"))
    for c in d["complaints"][:8]:
        line = f"{CMP_ICON.get(c['status'], '•')} #{c['id']} {fmt_dt(c['created_at'])[:10]}"
        if show_complaint_text:
            line += f" — {esc(_short(c['text'], 140))}"
        out.append(line)
    if d["complaints"] and not show_complaint_text:
        out.append("<i>Тексты жалоб видит только владелец.</i>")

    if config.EXAM_ENABLED:
        ex = d["exam"]
        out.append("\n<b>📚 Экзамен</b>")
        out.append(f"последний: {ex['score']}/{ex['total']} {'✅ сдан' if ex['passed'] else '❌ не сдан'} • {fmt_dt(ex['finished_at'])[:10]} • всего попыток {d['exam_n']['tries']}"
                   if ex else "не сдавал")
    r = d["rating"]
    if r["n"]:
        dist = " ".join(f"{k}★×{v}" for k, v in r["dist"].items() if v)
        out.append(f"\n<b>⭐ Оценка игроков</b>\n{r['avg']:.1f} из 5 • оценок: {r['n']} ({dist})")
    return "\n".join(out)
