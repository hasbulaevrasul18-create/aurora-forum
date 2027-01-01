# Aurelian Bot — Render

1. Распакуйте архив. Загрузите содержимое папки Aurelian_Bot_v17_fixed в корень репозитория GitHub (не сам ZIP).
2. Render → New → Web Service → подключите репозиторий. Runtime: Python.
3. Build Command: pip install -r requirements.txt
4. Start Command: python -u main.py
5. Environment: BOT_TOKEN (токен от BotFather), OWNER_ID (ваш числовой Telegram ID), USE_POLLING=1. PORT задаёт Render. Health Check Path: /health.
6. Для постоянной работы и SQLite: платный Web Service с диском /var/data; DB_PATH=/var/data/aurora.db. Без диска локальная SQLite теряется при перезапуске/деплое. Для внешней Turso задайте DATABASE_BACKEND=turso, TURSO_DATABASE_URL и TURSO_AUTH_TOKEN (при наличии базы).
7. На бесплатном Render сервис засыпает после 15 минут без входящего HTTP-трафика; это не круглосуточный бот. Для постоянной работы используйте платный сервис.
8. Не запускайте одновременно другой экземпляр с тем же токеном в режиме polling. Не публикуйте токены в GitHub. Секреты задавайте в Environment Render.
9. Если нужен webhook, задайте WEBHOOK_URL=https://имя.onrender.com, USE_POLLING=0 и WEBHOOK_SECRET (случайная строка из букв, цифр, _ и -). Используйте только один экземпляр.
