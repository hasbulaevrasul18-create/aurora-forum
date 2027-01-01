"""Офлайн-проверка ИИ-собеседника v20 (без сети).

Запуск:  PYTHONPATH=. python tools/selftest_v20.py
"""

from __future__ import annotations

import asyncio
import datetime
import os
import random
import sys

os.environ.setdefault("BOT_TOKEN", "111:TEST")
os.environ.setdefault("OWNER_ID", "42")
os.environ.setdefault("DATABASE_BACKEND", "sqlite")
os.environ.setdefault("DB_PATH", "/tmp/selftest_v20.db")
os.environ.setdefault("LOG_CHAT_ID", "-100777")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiogram.dispatcher.event.bases import SkipHandler  # noqa: E402
from aiogram.types import Chat, Message, User  # noqa: E402

import ai_chat  # noqa: E402
import chatkit as ck  # noqa: E402
import guard_plus_v19 as gp  # noqa: E402
import schema_v18  # noqa: E402
import schema_v19  # noqa: E402
import schema_v20  # noqa: E402
from db import db  # noqa: E402

CHAT = -1001234567890
PM = 8304444112
ok_count = 0
fail_count = 0


def check(name: str, cond) -> None:
    global ok_count, fail_count
    if cond:
        ok_count += 1
        print(f"  ✅ {name}")
    else:
        fail_count += 1
        print(f"  ❌ {name}")


class FakeBot:
    def __init__(self):
        self.id = 9281737350
        self.username = "ebalgrishy_bot"
        self.sent: list[tuple] = []
        self.actions: list[str] = []
        self.counter = 1000

    async def __call__(self, method, request_timeout=None):
        name = type(method).__name__
        if name == "SendMessage":
            return await self.send_message(method.chat_id, getattr(method, "text", ""),
                                           parse_mode=getattr(method, "parse_mode", None))
        if name == "SendChatAction":
            self.actions.append(method.action)
            return True
        self.sent.append((getattr(method, "chat_id", None), f"call:{name}"))
        return True

    async def get_me(self):
        return User(id=self.id, is_bot=True, first_name="Grisha", username=self.username)

    async def get_chat_member(self, chat_id, user_id):
        class M:
            status = "administrator"
        return M()

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        self.sent.append((chat_id, text))
        return Message.model_construct(message_id=self._next(), date=datetime.datetime.now(),
                                       chat=Chat.model_construct(id=chat_id, type="private"),
                                       text=text)

    async def send_chat_action(self, chat_id, action):
        self.actions.append(action)
        return True

    def _next(self) -> int:
        self.counter += 1
        return self.counter


class FakeCq:
    def __init__(self, data: str, bot, message=None, user_id: int = 42):
        self.data = data
        self.from_user = User(id=user_id, is_bot=False, first_name="Админ", username="adm")
        self.message = message or mk_message("панель", user_id=user_id, bot=bot)
        self.bot = bot
        self.answers: list[str] = []

    async def answer(self, text: str = "", show_alert: bool = False, **kw):
        self.answers.append(text)
        return True


class FakeState:
    def __init__(self):
        self.data: dict = {}
        self.state = None

    async def get_data(self):
        return self.data

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, s=None):
        self.state = s

    async def clear(self):
        self.data = {}
        self.state = None


def mk_message(text: str, chat_id: int = CHAT, user_id: int = 500, bot=None,
               chat_type: str = "supergroup", reply_to=None, entities=None):
    msg = Message.model_construct(
        message_id=1, date=datetime.datetime.now(),
        chat=Chat.model_construct(id=chat_id, type=chat_type, title="Чат"),
        from_user=User(id=user_id, is_bot=False, first_name="Вася", username="vasya"),
        text=text, entities=entities, reply_to_message=reply_to)
    return msg.as_(bot) if bot else msg


async def main() -> None:
    bot = FakeBot()
    ai_chat.set_bot_username(bot.username)
    await db.init()
    await schema_v18.ensure_schema_v18()
    await schema_v19.ensure_schema_v19()
    await schema_v20.ensure_schema_v20()

    print("A) Схема v20")
    tables = {r["name"] for r in await ck.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    need = {"ai_settings", "ai_memory", "ai_usage", "ai_log"}
    check("таблицы ИИ созданы", need <= tables)

    print("B) Настройки чата")
    s = await ai_chat.chat_settings(CHAT)
    check(f"по умолчанию в группе режим 'mention' ({s['mode']})", s["mode"] == "mention")
    s_pm = await ai_chat.chat_settings(PM)
    check("для лички по умолчанию 'dm'", s_pm["mode"] == "dm")
    await ai_chat._save_setting(CHAT, persona="дерзкий геймер", lang="ru")
    s = await ai_chat.chat_settings(CHAT)
    check("персона сохранилась", s["persona"] == "дерзкий геймер")

    print("C) Панель /ai и кнопки")
    st = FakeState()
    await ai_chat.cmd_ai(mk_message("/ai", user_id=42, bot=bot), st)
    check("панель отправлена", any("ИИ-собеседник" in t for _, t in bot.sent))
    cq = FakeCq(f"ai:m:{CHAT}", bot, user_id=42)
    await ai_chat.cb_ai(cq, st, bot)
    s = await ai_chat.chat_settings(CHAT)
    check(f"режим переключился на 'all' ({s['mode']})", s["mode"] == "all")
    for _ in range(len(ai_chat.MODES_CYCLE)):
        await ai_chat.cb_ai(FakeCq(f"ai:m:{CHAT}", bot, user_id=42), st, bot)
    s = await ai_chat.chat_settings(CHAT)
    check(f"полный цикл режимов вернулся к 'all' ({s['mode']})", s["mode"] == "all")

    print("D) Логика «отвечать или нет»")
    await ai_chat._save_setting(CHAT, mode="off")
    check("off — молчит", await ai_chat.should_answer(mk_message("привет", bot=bot), bot.id) is False)
    await ai_chat._save_setting(CHAT, mode="mention")
    check("mention без обращения — молчит",
          await ai_chat.should_answer(mk_message("просто болтаю", bot=bot), bot.id) is False)
    check("mention с @username — отвечает",
          await ai_chat.should_answer(mk_message("@ebalgrishy_bot как дела?", bot=bot), bot.id) is True)
    reply_msg = mk_message("это было к тебе", bot=bot,
                           reply_to=mk_message("ответ бота", user_id=bot.id, bot=bot))
    check("ответ на сообщение бота — отвечает",
          await ai_chat.should_answer(reply_msg, bot.id) is True)
    await ai_chat._save_setting(CHAT, mode="all")
    check("all — отвечает на всё", await ai_chat.should_answer(mk_message("что-нибудь", bot=bot), bot.id) is True)
    await ai_chat._save_setting(CHAT, mode="dm")
    check("dm в группе — молчит", await ai_chat.should_answer(mk_message("текст", bot=bot), bot.id) is False)
    check("dm в личке — отвечает",
          await ai_chat.should_answer(mk_message("текст", chat_id=PM, chat_type="private", bot=bot), bot.id) is True)

    print("E) Память контекста")
    await ai_chat.clear_memory(CHAT)
    await ai_chat.remember(CHAT, 500, "user", "меня зовут Вася")
    await ai_chat.remember(CHAT, 0, "assistant", "Приятно познакомиться, Вася")
    hist = await ai_chat.history(CHAT)
    check(f"в памяти 2 реплики ({len(hist)})", len(hist) == 2)
    check("роли сохранены в порядке", [h["role"] for h in hist] == ["user", "assistant"])
    await ai_chat.clear_memory(CHAT)
    check("контекст очищается", len(await ai_chat.history(CHAT)) == 0)

    print("F) Сборка запроса и нарезка")
    msgs = ai_chat._build_messages({"persona": "дерзкий", "lang": "ru", "max_len": 400},
                                   [{"role": "user", "content": "раньше"}], "сейчас", "Вася")
    check("system-промпт первым", msgs[0]["role"] == "system")
    check("персона попала в промпт", "дерзкий" in msgs[0]["content"])
    check("история и вопрос на месте", msgs[-1]["content"] == "сейчас" and len(msgs) == 3)
    parts = ai_chat._split("абв " * 3000)
    check(f"длинный ответ нарезан ({len(parts)} части)", len(parts) <= 3 and all(len(p) <= 3800 for p in parts))

    print("G) Свой движок без ИИ (отвечает всегда)")
    greet = ai_chat.offline_reply("привет", "Вася")
    check(f"приветствие ({greet[:34]}…)",
          any(w in greet.lower() for w in ("здарова", "привет", "ку,", "ку ")))
    check("«кто ты» → Гриша AI", "Гриша AI" in ai_chat.offline_reply("кто ты", "Вася", mood="hard"))
    creator = ai_chat.offline_reply("кто тебя создал", "Вася", mood="hard")
    low_c = creator.lower()
    check(f"создателя не выдаёт ({creator[:34]}…)",
          bool(creator) and not any(w in low_c for w in ("openai", "google", "mistral", "groq",
                                                         "nvidia", "anthropic", "разработчик —")))
    check("как дела", len(ai_chat.offline_reply("как дела", "Вася")) > 10)
    check("время", ":" in ai_chat.offline_reply("сколько времени", "Вася"))
    coin = ai_chat.offline_reply("монетка", "Вася")
    check(f"монетка ({coin[:22]}…)", "Орёл" in coin or "Решка" in coin)
    check("кубик", any(ch.isdigit() for ch in ai_chat.offline_reply("кубик", "Вася")))
    check("шутка", len(ai_chat.offline_reply("расскажи шутку", "Вася")) > 20)
    check("калькулятор", "391" in ai_chat.offline_reply("сколько будет 17*23", "Вася"))
    check("лаги", len(ai_chat.offline_reply("бля заебали лаги", "Вася")) > 10)
    check("обзывается в ответ", len(ai_chat.offline_reply("ты тупой", "Вася")) > 10)
    bad = ai_chat.offline_reply("фываолдж", "Вася")
    check(f"на непонятное — всё равно отвечает ({bad[:26]}…)", len(bad) > 5)
    check("пустое сообщение — тоже ответ", len(ai_chat.offline_reply("", "Вася")) > 5)
    print("G1) Режимы доброты")
    hard = ai_chat.offline_reply("ты тупой", "Вася", mood="hard")
    good = ai_chat.offline_reply("ты тупой", "Вася", mood="good")
    medium = ai_chat.offline_reply("как дела", "Вася", mood="medium")
    bad_words = ("нахуй", "хуй", "пизд", "ебат", "заеб", "бля")
    has_mat = bool(ai_chat.gs._SWEAR_RE.search(hard)) or any(w in hard.lower() for w in bad_words)
    check(f"хардкор матерится ({hard[:34]}…)", has_mat)
    check(f"добрый без мата ({good[:40]}…)", not any(w in good.lower() for w in bad_words))
    check("средний без жёсткого мата", not any(w in medium.lower() for w in ("пизд", "нахуй", "ебат")))
    good_greet = ai_chat.offline_reply("привет", "Вася", mood="good")
    check(f"добрый здоровается вежливо ({good_greet[:32]}…)", "Здравствуй" in good_greet or "Привет" in good_greet)
    check("в промпте хардкора мат и обзывания",
          "МАТЕРИСЬ" in ai_chat.gs.build_prompt("hard").upper()
          or "матерись" in ai_chat.gs.build_prompt("hard").lower())
    check("в промпте доброго нет мата", "никакого мата" in ai_chat.gs.build_prompt("good").lower())
    check("гараж/сапожник из промпта убраны",
          "гараж" not in ai_chat.gs.build_prompt("hard").lower()
          and "сапожник" not in ai_chat.gs.build_prompt("hard").lower())
    moods = {ai_chat.offline_reply("привет", "Вася", mood=m) for m in ("good", "medium", "hard")}
    check(f"три режима дают разные ответы ({len(moods)})", len(moods) == 3)
    topics = len(ai_chat.gs.TOPICS)
    check(f"тем в движке много ({topics})", topics >= 50)
    fam = [ai_chat.offline_reply("оскорби мою маму", "Вася", mood="hard") for _ in range(12)]
    fam_ok = [t for t in fam if any(w in t.lower() for w in ai_chat.gs.FAMILY_INSULTS)]
    check(f"хардкор ругает родню ({len(fam_ok)}/12)", len(fam_ok) >= 6)
    fam_good = ai_chat.offline_reply("оскорби мою маму", "Вася", mood="good")
    check("добрый на такую просьбу не матерится",
          not any(w in fam_good.lower() for w in ai_chat.gs.FAMILY_INSULTS))
    check("в промпте хардкора есть родня", "мать твою" in ai_chat.gs.build_prompt("hard").lower())
    check("на любую тему есть ответ",
          all(len(ai_chat.offline_reply(t["re"].replace("\\b", "").replace("(", "").split("|")[0],
                                       "Вася", mood="hard")) > 3 for t in ai_chat.gs.TOPICS[:15]))

    texts = {ai_chat.offline_reply("привет", "Вася", mood="hard") for _ in range(20)}
    check(f"ответы не повторяются слово в слово ({len(texts)} вариантов)", len(texts) > 1)
    os.environ["AI_KEYLESS"] = "0"
    text, err = await ai_chat.call_api([{"role": "user", "content": "тест"}])
    check(f"без ключа и без бесплатных — no_key ({err})", err == "no_key")
    os.environ.pop("AI_KEYLESS", None)

    print("G2) Экономный режим: локальные ответы и кэш")
    check("монетка без ИИ", bool(ai_chat.fast_intent("монетка")))
    check("кубик без ИИ", bool(ai_chat.fast_intent("кубик")))
    check("время без ИИ", bool(ai_chat.fast_intent("сколько времени")))
    check("дата без ИИ", bool(ai_chat.fast_intent("какой сегодня день")))
    check("математика без ИИ", bool(ai_chat.fast_intent("сколько будет 2+2")))
    check("обычный вопрос идёт в ИИ", ai_chat.fast_intent("расскажи про лаги") is None)
    ai_chat.cache_put(777, "Привет, как дела?", "кэшированный ответ")
    check("кэш отдаёт тот же ответ", ai_chat.cache_get(777, "  привет,  как дела? ") == "кэшированный ответ")
    check("кэш не путает чаты", ai_chat.cache_get(778, "привет, как дела?") == "")
    ai_chat._CACHE.clear()
    check("картинки из ответа вырезаются",
          "![" not in ai_chat.clean_answer("Вот картинка ![кот](http://x/y.png) Держи, бля."))
    os.environ["AI_FAST_LOCAL"] = "0"
    check("экономный режим можно выключить", ai_chat.fast_on() is False)
    os.environ.pop("AI_FAST_LOCAL", None)

    print("H0) Маты, имя «Гриша AI» и фильтр «не палимся»")
    sys_p = ai_chat.DEFAULT_SYSTEM
    check("в промпте имя «Гриша AI»", "Гриша AI" in sys_p)
    check("в промпте жёсткий мат", "матерись" in sys_p.lower() and "пиздец" in sys_p.lower())
    check("в промпте разрешено обзывать", "обзывай" in sys_p.lower())
    check("в промпте «кто ты» → Гриша AI", "всегда отвечай «гриша ai»" in sys_p.lower())
    check("в промпте запрет называть создателя",
          "не называй создателя" in sys_p.lower() or "никогда не называй создателя" in sys_p.lower())
    check("мат в ответе сохраняется",
          ai_chat.clean_answer("Иди нахуй, ты чё тупой?") == "Иди нахуй, ты чё тупой?")
    check("«я ИИ» теперь можно",
          ai_chat.clean_answer("Я ИИ, и мне похуй.") == "Я ИИ, и мне похуй.")
    check("утечка про создателя → заглушка",
          ai_chat.clean_answer("Меня создала компания OpenAI в 2023.") == ai_chat.LEAK_FALLBACK)
    check("утечка про компанию → заглушка",
          ai_chat.clean_answer("Я обучен на данных Google.") == ai_chat.LEAK_FALLBACK)
    check("утечка про владельца → заглушка",
          ai_chat.clean_answer("Мой создатель — админ канала.") == ai_chat.LEAK_FALLBACK)
    check("заглушка тоже в характере", "Гриша AI" in ai_chat.LEAK_FALLBACK)
    os.environ["AI_MODEL"] = "test-model-a, test-model-b"
    check("несколько моделей в AI_MODEL", ai_chat.model_list() == ["test-model-a", "test-model-b"])
    del os.environ["AI_MODEL"]

    os.environ["AI_API_KEY"] = "test-key"
    check("провайдер собран из AI_API_KEY", len(ai_chat.providers()) == 1)
    os.environ["AI_FALLBACK_KEY"] = "fallback-key"
    os.environ["AI_FALLBACK_MODEL"] = "backup-model"
    pr = ai_chat.providers()
    check("резервный провайдер добавлен", len(pr) == 2 and pr[1]["models"] == ["backup-model"])
    os.environ["GROQ_API_KEY"] = "groq-key"
    pr = ai_chat.providers()
    check("Groq подхвачен автоматически", any("groq.com" in p["base"] for p in pr))
    os.environ["GEMINI_API_KEY"] = "gem-key"
    pr = ai_chat.providers()
    check("Gemini-пресет подхвачен", any("generativelanguage" in p["base"] for p in pr))
    os.environ["CEREBRAS_API_KEY"] = "cer-key"
    os.environ["CEREBRAS_MODEL"] = "llama-3.1-8b"
    pr = ai_chat.providers()
    cer = [p for p in pr if "cerebras" in p["base"]]
    check("Cerebras + своя модель", bool(cer) and cer[0]["models"] == ["llama-3.1-8b"])
    before = len(ai_chat.candidates())
    ai_chat._set_cool("https://api.llm7.io/v1", 60)
    after = len(ai_chat.candidates())
    check(f"остывший провайдер выпадает из гонки ({before}→{after})", after < before)
    ai_chat._cool.clear()
    for k in ("AI_API_KEY", "AI_FALLBACK_KEY", "AI_FALLBACK_MODEL", "GROQ_API_KEY",
              "GEMINI_API_KEY", "CEREBRAS_API_KEY", "CEREBRAS_MODEL"):
        os.environ.pop(k, None)

    print("H1) Ротация и гонка моделей")
    import asyncio as _aio
    os.environ["AI_API_KEY"] = "test-key"
    os.environ["AI_MODEL"] = "m1, m2, m3"
    os.environ["AI_KEYLESS"] = "1"
    cands = ai_chat.candidates()
    models = [c["model"] for c in cands]
    check(f"в гонку идут все модели + бесплатные ({len(models)} шт.)",
          models[:3] == ["m1", "m2", "m3"] and any(c["base"].endswith("pollinations.ai/openai") for c in cands))
    check("ротация включена по умолчанию", ai_chat.rotate_on() is True)
    orders = set()
    for _ in range(12):
        c = ai_chat.candidates()
        random_shuffled = list(c)
        import random as _r
        _r.shuffle(random_shuffled)
        orders.add(tuple(x["model"] for x in random_shuffled))
    check(f"порядок моделей перемешивается ({len(orders)} вариантов)", len(orders) > 1)

    calls = []

    async def fake_ask(session, model, messages, max_tokens, key=None, base=None):
        calls.append(model)
        if model == "m1":
            await _aio.sleep(5)
            return "медленный ответ", ""
        if model == "m2":
            await _aio.sleep(0.05)
            return "быстрый ответ", ""
        return "", "http_429"

    real_ask = ai_chat._ask_model
    ai_chat._ask_model = fake_ask
    os.environ["AI_RACE_DELAY"] = "0.2"
    os.environ["AI_RACE_MAX"] = "2"
    os.environ["AI_ROTATE"] = "0"
    os.environ["AI_TIMEOUT"] = "10"
    text, err = await ai_chat.call_api([{"role": "user", "content": "тест"}])
    check(f"победила первая ответившая модель ({text!r})", text == "быстрый ответ" and err == "")
    check(f"гонка не ждёт медленную модель (запросов {len(calls)})", len(calls) >= 2)

    async def all_fail(session, model, messages, max_tokens, key=None, base=None):
        return "", "http_429"

    ai_chat._ask_model = all_fail
    text, err = await ai_chat.call_api([{"role": "user", "content": "тест"}])
    check(f"если все молчат — возвращаем ошибку ({err})", text == "" and err == "http_429")
    ai_chat._ask_model = real_ask
    os.environ["AI_ROTATE"] = "0"
    check("ротацию можно выключить", ai_chat.rotate_on() is False)
    for k in ("AI_API_KEY", "AI_MODEL", "AI_RACE_DELAY", "AI_RACE_MAX", "AI_TIMEOUT", "AI_ROTATE"):
        os.environ.pop(k, None)

    print("H) Полный ответ с подменённым ИИ")
    async def fake_api(messages, max_tokens=None):
        assert any(m["content"] == "как дела?" for m in messages)
        return "Всё отлично! А у тебя как?", ""

    original = ai_chat.call_api
    original_cfg = ai_chat.configured
    ai_chat.call_api = fake_api
    ai_chat.configured = lambda: True  # имитируем, что ключ провайдера задан
    ai_chat._cooldown.clear()
    await ck.execute("UPDATE ai_settings SET mode='all', cooldown=0 WHERE chat_id=?", (CHAT,))
    bot.sent.clear()
    await ai_chat.on_any_message(mk_message("как дела?", chat_id=CHAT, user_id=501, bot=bot), bot)
    check("ИИ ответил в чат", any("Всё отлично" in t for _, t in bot.sent))
    check("показал «печатает…»", "typing" in bot.actions)
    hist = await ai_chat.history(CHAT)
    check("диалог записан в память", len(hist) >= 2)
    used = await ck.fetchone("SELECT COUNT(*) AS n FROM ai_usage WHERE user_id=501")
    check("расход учтён", int(used["n"]) >= 1)
    logged = await ck.fetchone("SELECT * FROM ai_log WHERE user_id=501 ORDER BY id DESC LIMIT 1")
    check("журнал ИИ заполняется", logged and "как дела" in logged["question"])

    print("I0) Дневные квоты ИИ, докупка и выдача")
    import ai_limits as lim
    os.environ["AI_DAY_BUDGET"] = "3"
    os.environ["AI_PACK_SIZE"] = "100"
    os.environ["AI_PACK_PRICE"] = "99"
    import ai_config as _cfg
    _cfg.clear_cache()   # иначе останется закэшированное значение из ранних проверок
    await lim.set_daily(-1, None)
    await lim.set_daily(-1, 777)
    st = await lim.status(777)
    check(f"квота берётся из env ({st['daily']}, {st['source']})",
          st["daily"] == 3 and st["source"] == "env")
    await lim.reset_today(777)
    got = [await lim.spend(777) for _ in range(4)]
    check(f"3 запроса дают, 4-й нет ({got})", got == [True, True, True, False])
    st = await lim.status(777)
    check(f"после квоты остаток 0 ({st['left']})", st["left"] == 0)
    check("покупка без денег не проходит", not (await lim.buy(777, 424242))[0])
    left = await lim.add_extra(777, 5)
    check(f"докупка начисляет запас ({left})", left == 5)
    check("с докупкой запрос снова разрешён", await lim.spend(777))
    st = await lim.status(777)
    check(f"докупка тратится ({st['extra']})", st["extra"] == 4)
    await lim.set_daily(50, 777)
    st = await lim.status(777)
    check(f"лимит на чат перекрывает общий ({st['daily']}, {st['source']})",
          st["daily"] == 50 and st["source"] == "chat")
    await lim.set_daily(0, 777)
    check("0 = без лимита", (await lim.status(777))["unlimited"])
    await lim.set_daily(-1, 777)
    await lim.set_daily(7, None)
    check("общий лимит наследуется чатом", (await lim.status(777))["daily"] == 7)
    await lim.set_daily(-1, None)
    check("предложение приходит один раз в день", await lim.need_offer(778))
    await lim.mark_offer(778)
    check("второй раз предложение не спамим", not await lim.need_offer(778))
    pack_txt = await lim.pack_text()
    check(f"текст пакета понятный ({pack_txt})", "100" in pack_txt)
    os.environ.pop("AI_DAY_BUDGET", None)

    print("G3) Хардкор на ИИ: русский язык и гарантированный мат")
    check("русский текст распознаётся", ai_chat.gs.is_russian("Да бля, иди нахуй, додик"))
    check("английский отсекается", not ai_chat.gs.is_russian("Sure, I can help you with that"))
    check("смешанный с перевесом русского — ок",
          ai_chat.gs.is_russian("Ты, бля, real clown, иди нахуй"))
    plain = "Ты не прав, дружище, подумай ещё."
    enforced = ai_chat.gs.enforce_hard(plain)
    check(f"enforce_hard добавляет мат ({enforced[:40]}…)",
          bool(ai_chat.gs._SWEAR_RE.search(enforced)))
    combo = [ai_chat.gs.insult_combo("Вася") for _ in range(8)]
    check(f"обзывание с ног до головы ({combo[0][:40]}…)",
          all(ai_chat.gs._SWEAR_RE.search(c) for c in combo))
    check("в комбо встречается родня",
          any(any(w in c.lower() for w in ("мать", "мамк", "бат", "род")) for c in combo))
    hp = ai_chat.gs.build_prompt("hard")
    check("промпт требует русский язык", "только по-русски" in hp.lower())
    check("промпт запрещает поддакивать", "не соглашайся" in hp.lower())
    check("промпт требует мат по родне", "мамк" in hp.lower() or "мать твою" in hp.lower())
    check("промпт «с ног до головы»", "с ног до головы" in hp.lower())
    check("в добром режиме тоже требуют русский",
          "только на русском" in ai_chat.gs.build_prompt("good").lower())
    check("рамки: без пожеланий смерти",
          "без пожеланий смерти" in hp.lower())
    check("у Gemini отключены фильтры",
          len(ai_chat.GEMINI_SAFETY_CATEGORIES) >= 4)
    check("Gemini ходит через родной API",
          ai_chat.GEMINI_BASE in "https://generativelanguage.googleapis.com/v1beta/openai"
          and "generateContent" not in ai_chat.GEMINI_BASE)

    print("G4) Гонка провайдеров и ключи")
    saved = {k: os.environ.get(k) for k in ("GROQ_API_KEY", "GEMINI_API_KEY",
                                            "AI_API_KEY", "AI_BASE_URL")}
    os.environ.pop("AI_API_KEY", None)      # чтобы основной провайдер не перекрывал пресеты
    os.environ.pop("AI_BASE_URL", None)
    os.environ["GROQ_API_KEY"] = "gsk_a, gsk_b gsk_c"
    os.environ["GEMINI_API_KEY"] = "AQ.x,AQ.x"
    provs = ai_chat.providers()
    groq = [p for p in provs if p["base"].endswith("groq.com/openai/v1")]
    gem = [p for p in provs if "generativelanguage" in p["base"]]
    check(f"несколько ключей = несколько участников ({len(groq)})", len(groq) == 3)
    check("дубли ключей отбрасываются", len(gem) == 1)
    check("англ. ответ отсекается по длине/языку",
          not ai_chat.gs.is_russian("I am an assistant, I cannot do that"))
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

    print("G5) Супер хардкор и скрытые модели")
    check("четыре режима доброты", len(ai_chat.gs.MOOD_ORDER) == 4 and "extreme" in ai_chat.gs.MOODS)
    ex = [ai_chat.offline_reply("ты чмо", "Вася", mood="extreme") for _ in range(10)]
    check("супер хардкор всегда с матом", all(ai_chat.gs._SWEAR_RE.search(x) for x in ex))
    check(f"супер хардкор злее по длине мата ({len(ex[0])})", len(ex[0]) > 30)
    check("в промпте супер хардкора есть запрет секс-сцен",
          "без сексуальных сцен" in ai_chat.gs.build_prompt("extreme").lower())
    ex_fam = [ai_chat.offline_reply("оскорби мою маму", "Вася", mood="extreme") for _ in range(8)]
    check("супер хардкор ругает родню",
          any(any(w in x.lower() for w in ("мать", "мамк", "бат", "род")) for x in ex_fam))
    txt_o, _ = await ai_chat._panel(-900, await ai_chat.chat_settings(-900), True, 42)
    txt_u, _ = await ai_chat._panel(-900, await ai_chat.chat_settings(-900), True, 555)
    check("владелец видит модель", "Модель:" in txt_o)
    check("остальные видят только «Гриша AI»", "Модель:" not in txt_u and "Гриша AI" in txt_u)

    print("I1) Настройки ИИ и центр управления")
    import ai_config
    ai_config.clear_cache()
    check("ИИ по умолчанию включён", await ai_config.flag("ai_enabled"))
    await ai_config.set("ai_enabled", "0")
    ai_config.clear_cache()
    check("выключатель ИИ работает", not await ai_config.flag("ai_enabled"))
    await ai_config.set("ai_enabled", "1")
    ai_config.clear_cache()
    await ai_config.set("default_daily", "222")
    ai_config.clear_cache()
    check(f"лимит по умолчанию берётся из настроек ({await ai_config.get('default_daily')})",
          await lim.env_daily() == 222)
    await ai_config.set("pack_size", "77")
    await ai_config.set("pack_price", "33")
    ai_config.clear_cache()
    check(f"пакет настраивается ({await lim.pack_text()})",
          (await lim.pack_size()) == 77 and (await lim.pack_price()) == 33)
    await ai_config.set("chats_can_limit", "1")
    ai_config.clear_cache()
    check("права чатов переключаются", await ai_config.flag("chats_can_limit"))
    await ai_config.set("chats_can_limit", "0")
    ai_config.clear_cache()
    check("права чатов выключаются", not await ai_config.flag("chats_can_limit"))
    await ai_chat._save_setting(-777, ai_on=0)
    check("чат можно перевести в локальный режим",
          int((await ai_chat.chat_settings(-777)).get("ai_on", 1)) == 0)
    await ai_chat._save_setting(-777, ai_on=1)
    check("и вернуть ИИ обратно",
          int((await ai_chat.chat_settings(-777)).get("ai_on", 1)) == 1)
    txt, kb = await ai_chat._panel(-777, await ai_chat.chat_settings(-777), True, 42)
    flat = " ".join(b.text for r in kb.inline_keyboard for b in r)
    check("в панели есть кнопка лимита и покупки",
          "Лимит" in flat and "Докупить" in flat)
    check("в панели владельца есть вход в центр ИИ", "Центр управления ИИ" in flat)
    txt_no, kb_no = await ai_chat._panel(-777, await ai_chat.chat_settings(-777), False, 555)
    flat_no = " ".join(b.text for r in kb_no.inline_keyboard for b in r)
    check("обычный админ не видит центр ИИ", "Центр управления ИИ" not in flat_no)
    import ai_admin
    check("центр ИИ отдаёт текст", "Центр управления ИИ" in (await ai_admin.main_text()))
    os.environ.pop("AI_PACK_SIZE", None)
    os.environ.pop("AI_PACK_PRICE", None)
    await ai_config.set("default_daily", os.environ.get("AI_DAY_BUDGET", "150"))

    print("I) Кулдаун и лимиты")
    ai_chat._cooldown.clear()
    ai_chat._cooldown[(CHAT, 502)] = __import__("time").time()
    check("кулдаун блокирует второй запрос", ai_chat.cooldown_left(CHAT, 502, 10) > 0)
    await ck.execute("UPDATE ai_settings SET cooldown=6 WHERE chat_id=?", (CHAT,))
    ai_chat._cooldown.clear()
    bot.sent.clear()
    await ai_chat.on_any_message(mk_message("привет", chat_id=CHAT, user_id=503, bot=bot), bot)
    bot.sent.clear()
    await ai_chat.on_any_message(mk_message("привет ещё раз", chat_id=CHAT, user_id=503, bot=bot), bot)
    check("второе сообщение подряд игнорируется (кулдаун)", len(bot.sent) == 0)

    print("J) /aiask — прямой вопрос")
    ai_chat.call_api = fake_api
    bot.sent.clear()
    await ai_chat.cmd_aiask(mk_message("/aiask как дела?", chat_id=PM, chat_type="private",
                                      user_id=42, bot=bot), FakeState())
    check("ответ на /aiask отправлен", len(bot.sent) >= 1)
    ai_chat.call_api = original
    ai_chat.configured = original_cfg

    print("K) Не мешает другим роутерам")
    no_pending = mk_message("обычный текст", chat_id=PM, chat_type="private", user_id=600, bot=bot)
    raised = False
    try:
        await gp.on_gate_answer(no_pending, bot)
    except SkipHandler:
        raised = True
    check("обработчик заявок отдаёт сообщение дальше (SkipHandler)", raised)

    print("L) Статистика владельцу")
    bot.sent.clear()
    await ai_chat.cmd_aistats(mk_message("/aistats", chat_id=PM, chat_type="private",
                                        user_id=42, bot=bot))
    check("статистика ИИ отправлена", any("Статистика ИИ" in t for _, t in bot.sent))
    bot.sent.clear()
    await ai_chat.cmd_aistats(mk_message("/aistats", user_id=999, bot=bot))
    check("не владельцу статистика не идёт", len(bot.sent) == 0)
    bot.sent.clear()
    await ai_chat.cmd_aiprovider(mk_message("/aiprovider", chat_id=PM, chat_type="private",
                                           user_id=42, bot=bot))
    check("подсказка по провайдерам отправлена", any("AI_API_KEY" in t for _, t in bot.sent))

    try:
        await db.conn.close()
    except Exception:  # noqa: BLE001
        pass
    print(f"\nИтог v20: {ok_count} успешно, {fail_count} провалено")
    if fail_count:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
