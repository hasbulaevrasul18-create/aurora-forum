#!/usr/bin/env python3
# ─────────────────────────────────────────────────────────────────────────────
#  Aurelian Bot v18 — создать сервис на Render через API, БЕЗ браузера.
#
#  Запускается У ТЕБЯ (или в любой машине с интернетом), секреты берёт из
#  локального .env, поэтому токены не нужно никому пересылать.
#
#  Что нужно:
#    1) Render → Account Settings → API Keys → Create API Key
#    2) В репозитории уже установлено приложение Render (Render → New + →
#       Web Service → Connect GitHub, один раз на аккаунт)
#    3) Заполненный .env с BOT_TOKEN, OWNER_ID, TURSO_DATABASE_URL, TURSO_AUTH_TOKEN
#
#  Запуск:
#    RENDER_API_KEY=rnd_xxx python deploy/render_api_setup.py \
#        --repo https://github.com/ЛОГИН/aurelian-bot.git [--dry-run]
#
#  Опции:
#    --repo URL        репозиторий с проектом (обязательно)
#    --branch NAME     ветка (по умолчанию main)
#    --name NAME       имя сервиса (по умолчанию aurelian-bot)
#    --plan PLAN       free | starter | standard … (по умолчанию starter)
#    --region REGION   frankfurt (по умолчанию) | oregon | ohio | virginia | singapore
#    --dry-run         только показать, что будет отправлено, ничего не создавать
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.render.com/v1"

SECRET_KEYS = ("BOT_TOKEN", "OWNER_ID", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN")


def load_dotenv(path: str = ".env") -> dict[str, str]:
    """Читает .env без внешних зависимостей. Уже заданные env-переменные главнее."""
    data: dict[str, str] = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                val = val.split(" #")[0].strip().strip('"').strip("'")
                if val:
                    data[key.strip()] = val
    for key in SECRET_KEYS:
        if os.getenv(key):
            data[key] = os.environ[key]
    return data


def call(method: str, path: str, token: str, payload: dict | None = None):
    url = API + path
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    if body:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"message": raw[:500]}
    except urllib.error.URLError as exc:
        return 0, {"message": f"сеть недоступна: {exc}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--branch", default="main")
    ap.add_argument("--name", default="aurelian-bot")
    ap.add_argument("--plan", default="starter")
    ap.add_argument("--region", default="frankfurt")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    token = os.getenv("RENDER_API_KEY", "").strip()
    if not token:
        print("❌ Нет RENDER_API_KEY. Получи ключ: Render → Account Settings → API Keys")
        return 1

    env_file = load_dotenv()
    missing = [k for k in SECRET_KEYS if not env_file.get(k)]
    if missing:
        print(f"❌ В .env не заполнено: {', '.join(missing)}")
        print("   Заполни .env (шаблон — .env.example) и запусти снова.")
        return 1

    # ── владелец аккаунта ──────────────────────────────────────────────────
    status, owners = call("GET", "/owners?limit=1", token)
    if status != 200:
        print(f"❌ API Render: HTTP {status} — {owners.get('message')}")
        print("   Проверь, что ключ действителен и не отозван.")
        return 1
    owner = owners[0]["owner"] if isinstance(owners, list) else owners.get("owner", {})
    owner_id = owner.get("id")
    owner_name = owner.get("name") or owner.get("email") or owner_id
    print(f"👤 Аккаунт Render: {owner_name} ({owner_id})")

    env_vars = [
        {"key": "PYTHON_VERSION", "value": "3.11.11"},
        {"key": "BOT_TOKEN", "value": env_file["BOT_TOKEN"]},
        {"key": "OWNER_ID", "value": env_file["OWNER_ID"]},
        {"key": "USE_POLLING", "value": "1"},
        {"key": "DATABASE_BACKEND", "value": "turso"},
        {"key": "TURSO_DATABASE_URL", "value": env_file["TURSO_DATABASE_URL"]},
        {"key": "TURSO_AUTH_TOKEN", "value": env_file["TURSO_AUTH_TOKEN"]},
        {"key": "TURSO_CONNECT_RETRIES", "value": "4"},
        {"key": "TURSO_QUERY_TIMEOUT", "value": "30"},
        {"key": "TURSO_FALLBACK_SQLITE", "value": "1"},
        {"key": "TURSO_STRICT", "value": "0"},
    ]

    payload = {
        "type": "web_service",
        "name": args.name,
        "ownerId": owner_id,
        "repo": args.repo,
        "branch": args.branch,
        "autoDeploy": "yes",
        "serviceDetails": {
            "env": "python",
            "plan": args.plan,
            "region": args.region,
            "healthCheckPath": "/health",
            "envSpecificDetails": {
                "buildCommand": "pip install -r requirements.txt",
                "startCommand": "python -u main.py",
            },
            "envVars": env_vars,
        },
    }

    if args.dry_run:
        safe = json.loads(json.dumps(payload))
        for item in safe["serviceDetails"]["envVars"]:
            if item["key"] in SECRET_KEYS:
                item["value"] = "***скрыто***"
        print("🧪 DRY-RUN, ничего не создано. Тело запроса:")
        print(json.dumps(safe, ensure_ascii=False, indent=2))
        return 0

    print(f"🚀 Создаю сервис «{args.name}» ({args.plan}, {args.region})…")
    status, res = call("POST", "/services", token, payload)

    if status in (200, 201):
        svc = res.get("service", res)
        svc_id = svc.get("id")
        print("✅ Сервис создан:", svc.get("name"), svc_id)
        print("   Деплой начнётся автоматически (2–4 минуты).")
        print(f"   Панель: https://dashboard.render.com/web/{svc_id}")
        print(f"   Адрес:  https://{svc.get('serviceDetails', {}).get('url') or args.name + '.onrender.com'}")
        return 0

    if status == 402:
        print("❌ Нужен платёжный метод на аккаунте Render (для платного плана).")
        print("   Либо повтори с --plan free.")
        return 1

    msg = str(res.get("message") or res)
    print(f"❌ HTTP {status}: {msg[:400]}")
    if "repo" in msg.lower() or "github" in msg.lower():
        print()
        print("   Похоже, репозиторий не связан с Render. Сделай один раз в браузере:")
        print("   Render → New + → Web Service → Connect GitHub → выдать доступ к репозиторию.")
    if status == 409:
        print("   Сервис с таким именем уже есть — открой панель Render и обнови его,")
        print("   либо запусти с другим --name.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
