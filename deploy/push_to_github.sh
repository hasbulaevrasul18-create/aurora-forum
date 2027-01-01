#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  Aurelian Bot v18 — залить проект в свой GitHub-репозиторий
#
#  Использование:
#     bash deploy/push_to_github.sh https://github.com/ЛОГИН/aurelian-bot.git
#
#  Скрипт: создаёт git-репозиторий (если нужно), коммитит проект и пушит.
#  Если репозиторий GitHub уже содержит файлы — используется --force поверх
#  только при явном флаге --force (по умолчанию скрипт остановится и спросит).
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

REPO_URL="${1:-}"
BRANCH="${2:-main}"
FORCE="${3:-}"

if [ -z "$REPO_URL" ]; then
  echo "❌ Укажи адрес репозитория:"
  echo "   bash deploy/push_to_github.sh https://github.com/ЛОГИН/aurelian-bot.git"
  exit 1
fi

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
echo "📁 Проект: $ROOT"

command -v git >/dev/null || { echo "❌ git не установлен"; exit 1; }

# ── 1. Защита: .env не должен попасть в гит ────────────────────────────────
if [ -f .env ]; then
  echo "⚠️  Найден .env — он НЕ будет закоммичен (секреты остаются у тебя)."
  echo "   На Render значения вписываются в Environment, а не через файл."
fi
grep -qxF '.env' .gitignore 2>/dev/null || echo '.env' >> .gitignore || true

# ── 2. Инициализация ───────────────────────────────────────────────────────
if [ ! -d .git ]; then
  echo "🔧 git init…"
  git init -q
  git branch -M "$BRANCH" 2>/dev/null || true
fi

git add -A
if git diff --cached --quiet; then
  echo "ℹ️  Новых изменений нет — коммит не нужен."
else
  git -c user.name="${GIT_NAME:-Aurelian Deploy}" \
      -c user.email="${GIT_EMAIL:-deploy@localhost}" \
      commit -qm "Aurelian Bot v18 — chat center, rassylka, zashchita, Turso" || true
  echo "✅ Коммит создан."
fi

# ── 3. Remote ──────────────────────────────────────────────────────────────
if git remote get-url origin >/dev/null 2>&1; then
  git remote set-url origin "$REPO_URL"
else
  git remote add origin "$REPO_URL"
fi
echo "🔗 remote origin → $REPO_URL"

# ── 4. Push ────────────────────────────────────────────────────────────────
if [ "$FORCE" = "--force" ]; then
  echo "⚠️  Принудительный push (перезапишет историю в репозитории)…"
  git push -u -f origin "$BRANCH"
else
  echo "🚀 git push…"
  if ! git push -u origin "$BRANCH"; then
    echo
    echo "❌ Push не прошёл. Частые причины:"
    echo "   • нет авторизации → выполни:  git config --global credential.helper store"
    echo "     и введи логин + Personal Access Token (scope: repo) вместо пароля;"
    echo "   • в репозитории уже есть коммиты → запусти с третьим аргументом --force"
    echo "   • неверный адрес/ветка."
    exit 1
  fi
fi

echo
echo "✅ Готово. Открой https://github.com и проверь, что файлы на месте."
echo "   Дальше → Render: New + → Blueprint → выбрать этот репозиторий."
echo "   Подробности: DEPLOY_RENDER_v18.md"
