# 🔑 Что мне нужно, чтобы задеплоить бота за тебя

Твой репозиторий я вижу: **github.com/hasbulaevrasul18-create/aurora-forum** (публичный,
ветка `main`, внутри сейчас только заглушки: `README.md`, `requirements.txt`,
`.python-version` и битый файл `Aurelian_Bot_Render.zip` размером 2 байта).

## ❌ Чего присылать НЕ надо

**Пароль от GitHub и от Render — не присылай никогда.** Я не вхожу в аккаунты через
браузер (у меня его нет), а пароль в переписке = потеря аккаунта.

Работаю через **токены с ограниченными правами** — их можно отозвать в любой момент.

---

## 1. GitHub-токен (нужен, чтобы залить код)

1. Открой: **https://github.com/settings/personal-access-tokens/new**
2. Заполни:
   - **Token name:** `aurelian-deploy`
   - **Expiration:** `7 days`
   - **Resource owner:** `hasbulaevrasul18-create`
   - **Repository access:** `Only select repositories` → выбрать **`aurora-forum`**
   - **Permissions → Repository permissions:**
     - `Contents` → **Read and write**  ← этого достаточно
     - `Metadata` → Read-only (включится сам)
3. **Generate token** → скопируй строку, начинающуюся с `github_pat_…`

Этого токена хватает только на файлы одного репозитория. Ни на что больше.

## 2. Render API-ключ (нужен, чтобы создать сервис)

1. Зайди на [dashboard.render.com](https://dashboard.render.com) → аватар справа вверху →
   **Account Settings** → **API Keys** → **Create API Key**.
2. Имя: `aurelian-deploy` → **Create** → скопируй `rnd_…` (показывается один раз).

## 3. Один клик в браузере, который я сделать не могу

Render должен «увидеть» твой GitHub. Один раз на аккаунт:

**Render → New + → Web Service → Connect GitHub → Authorize → выбрать `aurora-forum` → Save.**

Если этого не сделать, Render API ответит «репозиторий не найден».

## 4. Значения для бота

Либо пришли их в чат, либо (безопаснее) **не присылай** — тогда после моего деплоя
впишешь их сам в Render → Environment (4 поля, 2 минуты):

| Переменная | Где взять |
|---|---|
| `BOT_TOKEN` | @BotFather → `/mybots` → твой бот → **API Token** |
| `OWNER_ID` | @userinfobot → `/start` (число) |
| `TURSO_DATABASE_URL` | [turso.tech](https://turso.tech) → база → **URL** (`libsql://…`) |
| `TURSO_AUTH_TOKEN` | там же → **Tokens** → Create token |

---

## Что я сделаю, получив доступы

1. Соберу чистый репозиторий из проекта v18 (без `.env`, без мусора) и **заменю битый
   `Aurelian_Bot_Render.zip`** нормальным деревом файлов — Render собирает из файлов, zip ему не нужен.
2. `git push` в ветку `main`.
3. Через Render API создам **Web Service** (`python`, `python -u main.py`, `/health`,
   Free-план, регион Frankfurt) и пропишу все переменные.
4. Дождусь сборки, посмотрю логи и пришлю тебе прямую ссылку + отчёт, что бот поднялся.
5. Скажу, какие токены отозвать (GitHub PAT и Render key) — **сразу после деплоя**.

## Как отозвать доступы после деплоя

- GitHub: https://github.com/settings/personal-access-tokens → `aurelian-deploy` → **Delete**
- Render: Account Settings → API Keys → `aurelian-deploy` → **Revoke**
- Если присылал `BOT_TOKEN` в чат: @BotFather → `/revoke` → выбрать бота (старый токен
  умрёт, новый вписать в Render → Environment).

## ⚠️ Два замечания по репозиторию

- Он **публичный** — исходники бота видит любой. Секретов в коде нет (всё через переменные
  окружения), но лучше сделать приватным: **Settings → General → Danger zone →
  Change repository visibility → Private**. Render с приватным тоже работает.
- Free-тариф Render **засыпает через 15 минут** без запросов: бот не отвечает, пока его
  не «разбудят», а сообщения за время сна теряются. Для круглосуточной работы — Starter (~$7)
  либо внешний пинг `/health` каждые 5–10 минут (cron-job.org). Переключить можно позже в один клик.
