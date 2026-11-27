#!/usr/bin/env bash
# Копіює архів на сервер (scp) у /home/galene-date і запускає встановлення (ssh).
#
#   ./deploy-galene-player.sh                      # galene-player.zip з поточної теки
#   ./deploy-galene-player.sh recordings-web.zip   # інший архів (див. ARCHIVE_KIND нижче)
#
# Змінні (необов'язково):
#   SSH_HOST   адреса сервера              (за замовчуванням artgruden.duckdns.org)
#   SSH_USER   користувач ssh              (за замовчуванням ubuntu — змініть на свого!)
#   SSH_PORT   порт ssh                    (22)
#   SSH_KEY    приватний ключ              (~/.ssh/ssh-key-2026-10-15.key)
#   REMOTE_DIR каталог на сервері          (/home/galene-date)
set -euo pipefail

SSH_HOST="${SSH_HOST:-artgruden.duckdns.org}"
SSH_USER="${SSH_USER:-ubuntu}"
SSH_PORT="${SSH_PORT:-22}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/ssh-key-2026-10-15.key}"
REMOTE_DIR="${REMOTE_DIR:-/home/galene-date}"

ARCHIVE="${1:-galene-player.zip}"
[ -f "$ARCHIVE" ] || { echo "Помилка: немає файла $ARCHIVE (запустіть скрипт у теці з архівом)" >&2; exit 1; }
[ -f "$SSH_KEY" ] || { echo "Помилка: немає ключа $SSH_KEY" >&2; exit 1; }
chmod 600 "$SSH_KEY" 2>/dev/null || true

NAME="$(basename "$ARCHIVE" .zip)"                  # galene-player | recordings-web
case "$NAME" in
  galene-player)  INSTALLER="install-galene-player.sh" ;;
  recordings-web) INSTALLER="install-recordings-web.sh" ;;
  *) echo "Помилка: невідомий архів $ARCHIVE (очікую galene-player.zip або recordings-web.zip)" >&2; exit 1 ;;
esac

SSH_OPTS=(-i "$SSH_KEY" -p "$SSH_PORT" -o StrictHostKeyChecking=accept-new)
TARGET="$SSH_USER@$SSH_HOST"

echo "==> Каталог $REMOTE_DIR на сервері"
ssh "${SSH_OPTS[@]}" "$TARGET" "sudo mkdir -p '$REMOTE_DIR' && sudo chown '$SSH_USER' '$REMOTE_DIR'"

echo "==> Копіюю $ARCHIVE → $TARGET:$REMOTE_DIR/"
scp -i "$SSH_KEY" -P "$SSH_PORT" -o StrictHostKeyChecking=accept-new "$ARCHIVE" "$TARGET:$REMOTE_DIR/"

echo "==> Розпаковую та запускаю $INSTALLER"
# -t: sudo може просити пароль, тому команда передається аргументом (stdin лишається терміналом)
REMOTE_CMD="set -euo pipefail; cd '$REMOTE_DIR'; \
command -v unzip >/dev/null || sudo apt-get install -y unzip; \
rm -rf '$NAME.prev'; if [ -d '$NAME' ]; then mv '$NAME' '$NAME.prev'; fi; \
unzip -oq '$NAME.zip'; cd '$NAME'; chmod +x '$INSTALLER'; sudo ./'$INSTALLER'"
ssh -t "${SSH_OPTS[@]}" "$TARGET" "$REMOTE_CMD"

echo "==> Готово. Відкрийте сторінку і зробіть жорстке перезавантаження (Ctrl+Shift+R)."
