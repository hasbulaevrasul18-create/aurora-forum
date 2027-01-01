# 🚀 Гриша AI v18 — деплой на Render

Короткая инструкция «с нуля до работающего бота». Проект уже подготовлен под Render:
в `render.yaml` прописаны build/start-команды, `/health`, `PYTHON_VERSION=3.11.11`,
порт читается из `$PORT`, сервер слушает `0.0.0.0` — ничего дописывать в код не нужно.

---

## 0. Что должно быть готово ДО деплоя

| Что | Зачем |
|---|---|
| Аккаунт [render.com](https://render.com) (через GitHub) | сам хостинг |
| Проект в **приватном** репозитории GitHub | Render собирает из гита, а не из zip |
| База **Turso**: `TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN` | на Render диск стирается — SQLite там жить не может |
| `BOT_TOKEN` и `OWNER_ID` | понятно из названия |

> ⚠️ **Файл `.env` на Render не нужен и не должен попадать в гит.** Все значения вписываются
> в панели Render → Environment. `.env` в `.gitignore` уже есть, `.env.example` — исключение.

Как залить проект в GitHub (если репозитория ещё нет):

```bash
cd /home/user/Aurelian_Bot_v17_fixed
git init
git add .
git commit -m "Гриши AI v18 chat center"
git branch -M main
git remote add origin https://github.com/hasbulaevrasul18-create/aurora-forum.git
git push -u origin main
```

---

## 1. Способ А (быстрый) — Blueprint по `render.yaml`

1. Render → **New +** → **Blueprint**.
2. Выбрать свой репозиторий → **Connect**.
3. Render сам прочитает `render.yaml` и покажет сервис `grisha-ai`.
4. Ввести значения для полей со `sync: false`:
   `BOT_TOKEN`, `OWNER_ID`, `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`.
5. **Apply** → ждать сборку ≈2–4 минуты.

## 1.5. Автоматизация: два готовых скрипта в папке `deploy/`

**A) Залить проект в GitHub одной командой**

```bash
bash deploy/push_to_github.sh https://github.com/hasbulaevrasul18-create/aurora-forum.git
```
Скрипт сам делает `git init` / коммит / `remote add` / `push`, гарантированно не
коммитит `.env`. Если в репозитории уже есть файлы — третий аргумент `--force`.

**Б) Создать сервис на Render через API (без кликов в браузере)**

```bash
export RENDER_API_KEY=rnd_xxxxxxxx      # Render → Account Settings → API Keys
python deploy/render_api_setup.py --repo https://github.com/hasbulaevrasul18-create/aurora-forum.git --plan starter --region frankfurt
```

- секреты берутся из локального `.env` — **никуда не пересылаются**;
- `--dry-run` показывает тело запроса (значения секретов скрыты) и ничего не создаёт;
- скрипт сам подставит build/start-команды, `/health`, `PYTHON_VERSION` и все `TURSO_*`;
- если репозиторий не связан с Render, он скажет об этом прямым текстом (нужно один
  раз в браузере: **New + → Web Service → Connect GitHub**).

**В) Проверить, что все значения на месте, до деплоя**

```bash
python setup_check.py
```

## 2. Способ Б (вручную) — Web Service

Если Blueprint не подхватился:

Render → **New +** → **Web Service** → репозиторий → и заполнить:

| Поле | Значение |
|---|---|
| Name | `grisha-ai` |
| Region | **Frankfurt** |
| Runtime | **Python 3** |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `python -u main.py` |
| Health Check Path | `/health` |
| Instance Type | Starter (или Free — см. п. 5) |

Затем **Environment** → добавить переменные из таблицы ниже.

---

## 3. Переменные окружения (Render → Environment)

**Обязательные:**

| Ключ | Значение |
|---|---|
| `BOT_TOKEN` | токен от @BotFather (тип: Secret) |
| `OWNER_ID` | твой Telegram ID числом |
| `DATABASE_BACKEND` | `turso` |
| `TURSO_DATABASE_URL` | `libsql://имя-базы.turso.io` (можно и `https://…` — приведётся сам) |
| `TURSO_AUTH_TOKEN` | токен Turso (тип: Secret) |
| `USE_POLLING` | `1` |

**Уже прописаны в `render.yaml` (менять не нужно):**
`PYTHON_VERSION=3.11.11`, `TURSO_CONNECT_RETRIES=4`, `TURSO_QUERY_TIMEOUT=30`,
`TURSO_FALLBACK_SQLITE=1`, `TURSO_STRICT=0`.

**Необязательные (по желанию):**

| Ключ | Что даёт |
|---|---|
| `LOG_CHAT_ID` | закрытый чат/канал для журнала решений бота (`-100…`) |
| `JACKPOT_CHAT_ID` | куда слать ленту крупных выигрышей |
| `CRYPTO_TOKEN`, `SBP_PHONE` | приём оплаты криптой / по СБП |
| `MYSQL_*` | запись бонус-кодов в игровой сервер (без них всё работает, кроме этого) |
| `OFFICIAL_TG_URL`, `OFFICIAL_VK_URL`, `OFFICIAL_SITE_URL` | ссылки в меню |
| `GITHUB_SYNC_*` | автовыгрузка `launcher.json`, если нет своего домена |

**`PORT` задавать НЕ надо** — Render подставляет его сам, код читает `$PORT`.

---

## 4. Если нужен режим webhook (вместо polling)

Polling проще и работает всегда. Webhook имеет смысл, если хостинг «душит» долгие соединения:

| Ключ | Значение |
|---|---|
| `USE_POLLING` | `0` |
| `WEBHOOK_URL` | `https://aurelian56.onrender.com` — точный адрес сервиса из Render, **https**, без слэша на конце |
| `WEBHOOK_PATH` | `/telegram/webhook` (по умолчанию) |
| `WEBHOOK_SECRET` | любая случайная строка (необязательно, но полезно) |

Бот сам вызовет `set_webhook` при старте. В polling-режиме он, наоборот, сам снимает webhook
(`drop_pending_updates`) — переключаться можно в любой момент, ничего руками чистить не нужно.

---

## 5. Free или платный тариф — важный момент

| | Free | Starter (~$7/мес) |
|---|---|---|
| Засыпает | **да, через 15 мин без HTTP-запросов** | нет, работает 24/7 |
| Часы | 750 ч/мес на аккаунт | без лимита |
| Холодный старт | 30–60 сек | нет |
| Вывод | бот «умирает» и не отвечает, пока его не пнёт запрос | нормальная работа |

На Free бот при засыпании **не отвечает в Telegram**, а при пробуждении старые апдейты
отбрасываются — сообщения пользователей теряются. Варианты:

- **Starter** — самый предсказуемый вариант, рекомендую.
- **Free + внешний пинг**: создать на [cron-job.org](https://cron-job.org) (или UptimeRobot)
  задачу `GET https://твой-сервис.onrender.com/health` каждые **5–10 минут**. Это держит
  сервис живым, но 750 ч/мес ≈ 31 день без запаса: второй бесплатный сервис уже не влезет.
- **Background Worker** (тоже ~$7) — не засыпает и не требует порта, но тогда недоступны
  `/health`, портал и API лаунчера. Для бота с порталом лучше Web Service.

---

## 6. Проверка после деплоя

1. **Logs** в Render — должны появиться строки:
   ```
   Порт 8080 открыт — Layero видит приложение
   HTTP-сервер Гриша AI (Портал + API лаунчера) запущен на порту 8080
   🛰 Реестр чатов v18 запущен / 🛡 Защита v18 готова
   Start polling
   ```
   Ошибок `libsql`, `BOT_TOKEN не задан`, `Unauthorized` быть не должно.
2. Открыть `https://твой-сервис.onrender.com/health` → должно быть `OK`.
3. В Telegram: `/start` → меню; `/chats` → реестр чатов; `/shield` → панель защиты;
   `/broadcast` → рассылка; `/post` → пост в канал.
4. **Shell** (вкладка в Render, на платном тарифе) — проверка базы одной командой:
   ```bash
   python tools/turso_check_v18.py
   ```
   Ждём `backend: turso`, `✅ Таблиц: 81+`.

---

## 7. Типичные ошибки и что делать

| Симптом в логах | Причина / решение |
|---|---|
| `TelegramUnauthorizedError: Unauthorized` | неверный `BOT_TOKEN` (перевыпусти в @BotFather → `/token`) |
| `Не удалось зарегистрировать webhook` | `WEBHOOK_URL` без `https://` или сервис недоступен; проще поставить `USE_POLLING=1` |
| `libsql` / `SQLITE_CANTOPEN` / таймауты базы | неверный `TURSO_DATABASE_URL` или токен; проверь `tools/turso_check_v18.py`, временно `TURSO_STRICT=1` |
| Бот молчит после 15 минут | Free-тариф заснул → п. 5 |
| Данные пропали после рестарта | работал `TURSO_FALLBACK_SQLITE` на эфемерном диске → задай Turso и `DATABASE_BACKEND=turso` |
| Сборка падает на `libsql-client` | оставить `PYTHON_VERSION=3.11.11`, не менять на 3.13 |
| `Cannot modify frozen list` | кто-то правил `main.py` и добавил роут после `runner.setup()` — вернуть `main.py.bak_v18` |

---

## 8. Обновление кода

`autoDeploy: true` в `render.yaml` → достаточно:

```bash
git add . && git commit -m "update" && git push
```

Render пересоберёт сам. Если `autoDeploy` выключен — кнопка **Manual Deploy → Deploy latest commit**.

База Turso при этом не затрагивается: все таблицы v18 создаются через
`CREATE TABLE IF NOT EXISTS`, старые данные остаются на месте.

---

## 9. Откат

1. `cp main.py.bak_v18 main.py` (в репозитории), удалить новые модули v18 (`schema_v18.py`,
   `turso_connect.py`, `chatkit.py`, `chat_registry.py`, `guard_pro.py`, `chat_power.py`,
   `broadcast_center.py`, `anon_channel.py`).
2. `git push` → Render пересоберёт.
3. Таблицы v18 в Turso останутся «висеть» — они не мешают старым обработчикам.
