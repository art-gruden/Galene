#!/usr/bin/env bash
# Встановлення веб-сервісу записів Galène (Ubuntu 24.04/26.04).
#
#   sudo ./install-recordings-web.sh
#
# Результат: https://<DOMAIN>/recordings/  (Basic Auth) — таблиця «дата й час дзвінка | файли»,
# OGG кожного учасника та спільний мікс. Запускати після install-galene.sh, з теки,
# де лежить app.py (або вкажіть APP_SRC).
#
# Змінні (необов'язково):
#   DOMAIN         домен Galène (за замовчуванням з nginx-конфіга install-galene.sh)
#   AUTH_USER      логін для сторінки (recordings)
#   AUTH_PASSWORD  пароль (якщо не задано — генерується й показується один раз;
#                  при повторному запуску береться з /etc/galene-recordings.env)
#   DISPLAY_TZ     пояс для відображення (Europe/Berlin)
#   SOURCE_TZ      пояс, у якому Galène пише імена файлів (порожньо = пояс сервера)
#   QUIET_MINUTES  скільки хвилин без змін файлів вважати дзвінок завершеним (5)
#   SESSION_GAP_MINUTES  розрив між файлами, після якого починається новий дзвінок (10)
#   MAX_KEEP_DAYS  не використовується сервісом: оригінали не видаляються (див. README)
#   PUBLIC_TOKEN   токен публічної сторінки учасників https://<DOMAIN>/omnika/ (omnika; порожньо = вимкнути)
#   PUBLIC_TITLE   заголовок тієї сторінки (Омніка · учні)
set -euo pipefail

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mПомилка:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "запускайте через sudo/root"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_SRC="${APP_SRC:-$HERE}"
[ -f "$APP_SRC/app.py" ] || die "не знайдено $APP_SRC/app.py (поклаьте install-recordings-web.sh поруч з app.py)"

APP_DIR=/opt/galene-recordings
DATA_DIR=/var/lib/galene-recordings
ENV_FILE=/etc/galene-recordings.env
RECORDINGS_DIR="${RECORDINGS_DIR:-/home/galene/recordings}"
PORT="${PORT:-8090}"
NGX_SITE=/etc/nginx/sites-available/galene
NGX_SNIPPET=/etc/nginx/snippets/galene-recordings.conf

id galene >/dev/null 2>&1 || die "користувача galene немає: спочатку запустіть install-galene.sh"

# Повторний запуск: зберігаємо наявні налаштування
if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  OLD_PASS="$(. "$ENV_FILE"; printf '%s' "${AUTH_PASSWORD:-}")"
  OLD_USER="$(. "$ENV_FILE"; printf '%s' "${AUTH_USER:-}")"
fi
# Публічна сторінка учасників: токен і заголовок переживають оновлення (порожній токен = сторінка вимкнена)
if [ -z "${PUBLIC_TOKEN+x}" ] && [ -f "$ENV_FILE" ] && grep -q '^PUBLIC_TOKEN=' "$ENV_FILE"; then
  PUBLIC_TOKEN="$(. "$ENV_FILE"; printf '%s' "${PUBLIC_TOKEN:-}")"
fi
if [ -z "${PUBLIC_TITLE+x}" ] && [ -f "$ENV_FILE" ] && grep -q '^PUBLIC_TITLE=' "$ENV_FILE"; then
  PUBLIC_TITLE="$(. "$ENV_FILE"; printf '%s' "${PUBLIC_TITLE:-}")"
fi
PUBLIC_TOKEN="${PUBLIC_TOKEN-omnika}"
PUBLIC_TITLE="${PUBLIC_TITLE:-Омніка · учні}"
case "$PUBLIC_TOKEN" in *[!A-Za-z0-9_-]*) die "PUBLIC_TOKEN: лише латиниця, цифри, - і _";; esac

# Усе, що в env-файлі додано вручну (GALENE_ADMIN_*, ADMIN_WEB_*, GALENE_URL, MIX_CHUNK тощо), зберігаємо при оновленні
EXTRA_ENV=""
if [ -f "$ENV_FILE" ]; then
  EXTRA_ENV="$(grep -Ev '^(RECORDINGS_DIR|DATA_DIR|HOST|PORT|AUTH_USER|AUTH_PASSWORD|DISPLAY_TZ|PUBLIC_URL|PUBLIC_TOKEN|PUBLIC_TITLE|SOURCE_TZ|QUIET_MINUTES|SESSION_GAP_MINUTES|SCAN_INTERVAL_SEC)=|^[[:space:]]*(#.*)?$' "$ENV_FILE" || true)"
fi
# Єдиний пароль для /recordings/ і /recordings/admin: окремі ADMIN_WEB_* прибираємо (щоб лишити їх, запустіть з KEEP_ADMIN_WEB=1)
if [ "${KEEP_ADMIN_WEB:-0}" != 1 ] && printf '%s\n' "$EXTRA_ENV" | grep -q '^ADMIN_WEB_'; then
  EXTRA_ENV="$(printf '%s\n' "$EXTRA_ENV" | grep -v '^ADMIN_WEB_' || true)"
  log "Окремий пароль адмінки (ADMIN_WEB_*) прибрано: /recordings/ і /recordings/admin тепер із єдиним AUTH_USER/AUTH_PASSWORD"
fi
AUTH_USER="${AUTH_USER:-${OLD_USER:-recordings}}"
GENERATED=0
if [ -z "${AUTH_PASSWORD:-}" ]; then
  if [ -n "${OLD_PASS:-}" ]; then AUTH_PASSWORD="$OLD_PASS"
  else AUTH_PASSWORD="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-20)"; GENERATED=1; fi
fi
case "$AUTH_PASSWORD$AUTH_USER" in *[\ \"\'\\\$\`]*) die "логін/пароль не повинні містити пробілів і символів \" ' \\ \$ \`";; esac

if [ -z "${DOMAIN:-}" ] && [ -f "$NGX_SITE" ]; then
  DOMAIN="$(awk '/server_name/ {gsub(";","",$2); print $2; exit}' "$NGX_SITE")"
fi
DISPLAY_TZ="${DISPLAY_TZ:-Europe/Berlin}"

# --- 1. Пакети --------------------------------------------------------------
log "Встановлюю пакети (ffmpeg, python3-venv)"
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=600 update -qq
apt-get -o DPkg::Lock::Timeout=600 install -y -qq ffmpeg python3 python3-venv openssl >/dev/null

# --- 2. Додаток і venv ------------------------------------------------------
log "Ставлю сервіс у $APP_DIR"
install -d -m 0755 "$APP_DIR"
for f in app.py galene.py spectrogram.py admin.html public.html requirements.txt; do
  [ -f "$APP_SRC/$f" ] || die "не знайдено $APP_SRC/$f"
  install -m 0644 "$APP_SRC/$f" "$APP_DIR/$f"
done
[ -x "$APP_DIR/venv/bin/python" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

install -d -m 0750 -o galene -g galene "$DATA_DIR"

# --- 3. Конфіг і systemd ----------------------------------------------------
log "Пишу $ENV_FILE та systemd-юніт"
umask 077
cat > "$ENV_FILE" <<EOF
RECORDINGS_DIR=$RECORDINGS_DIR
DATA_DIR=$DATA_DIR
HOST=127.0.0.1
PORT=$PORT
AUTH_USER=$AUTH_USER
AUTH_PASSWORD=$AUTH_PASSWORD
DISPLAY_TZ=$DISPLAY_TZ
PUBLIC_URL=${DOMAIN:+https://$DOMAIN}
SOURCE_TZ=${SOURCE_TZ:-}
QUIET_MINUTES=${QUIET_MINUTES:-5}
SESSION_GAP_MINUTES=${SESSION_GAP_MINUTES:-10}
SCAN_INTERVAL_SEC=${SCAN_INTERVAL_SEC:-60}
PUBLIC_TOKEN=$PUBLIC_TOKEN
PUBLIC_TITLE="$PUBLIC_TITLE"
EOF
[ -z "$EXTRA_ENV" ] || printf '%s\n' "$EXTRA_ENV" >> "$ENV_FILE"
# Адмін-доступ до Galène (кімнати, старт/стоп запису): якщо його ще немає в env, беремо з galenectl.json
if ! grep -q '^GALENE_ADMIN_PASSWORD=.' "$ENV_FILE"; then
  CTL_JSON=/home/galene/.config/galene/galenectl.json
  if [ -f "$CTL_JSON" ] && python3 - "$CTL_JSON" "$ENV_FILE" <<'PY'
import json, re, sys
cfg = json.load(open(sys.argv[1]))
user, pw = cfg.get("admin-username", ""), cfg.get("admin-password", "")
if not pw or re.search(r"[\s\"'\\$`]", user + pw):
    sys.exit(1)
lines = [l for l in open(sys.argv[2]).read().splitlines() if not re.match(r"GALENE_ADMIN_(USER|PASSWORD)=", l)]
lines += [f"GALENE_ADMIN_USER={user or 'admin'}", f"GALENE_ADMIN_PASSWORD={pw}"]
open(sys.argv[2], "w").write("\n".join(lines) + "\n")
PY
  then log "Адмін-доступ Galène взято з $CTL_JSON"
  else warn "GALENE_ADMIN_PASSWORD не задано: сторінка кімнат не працюватиме. Додайте GALENE_ADMIN_USER/GALENE_ADMIN_PASSWORD у $ENV_FILE"; fi
fi
chmod 0640 "$ENV_FILE"; chown root:galene "$ENV_FILE"
umask 022

cat > /etc/systemd/system/galene-recordings.service <<EOF
[Unit]
Description=Galene recordings web service
After=network.target galene.service

[Service]
User=galene
Group=galene
EnvironmentFile=$ENV_FILE
ExecStart=$APP_DIR/venv/bin/python -I $APP_DIR/app.py
Restart=on-failure
RestartSec=5
Nice=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
# RECORDINGS_DIR теж на запис: інакше оригінали не переносяться в converted/ (EROFS)
ReadWritePaths=$DATA_DIR $RECORDINGS_DIR

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable galene-recordings >/dev/null
systemctl restart galene-recordings

# --- 4. nginx ---------------------------------------------------------------
PUB_NGX=""
if [ -n "$PUBLIC_TOKEN" ]; then
  PUB_NGX="$(cat <<EOF
# публічна сторінка учасників (доступ за токеном у посиланні, без Basic Auth)
location = /omnika { return 301 /omnika/; }
location /omnika/ {
    proxy_pass http://127.0.0.1:$PORT/u/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
}
EOF
)"
fi
if [ -f "$NGX_SITE" ] && command -v nginx >/dev/null; then
  log "Додаю /recordings/ в nginx"
  install -d /etc/nginx/snippets
  cat > "$NGX_SNIPPET" <<EOF
# galene-managed: створено install-recordings-web.sh
location = /recordings { return 301 /recordings/; }
location /recordings/ {
    proxy_pass http://127.0.0.1:$PORT/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_buffering off;
    proxy_read_timeout 300s;
}
$PUB_NGX
EOF
  if ! grep -q 'snippets/galene-\*\.conf' "$NGX_SITE"; then
    # Старий конфіг без include: вставляємо його в HTTPS-блок (після ssl_session_timeout)
    if grep -q 'ssl_session_timeout' "$NGX_SITE"; then
      cp -a "$NGX_SITE" "$NGX_SITE.bak.$(date +%s)"
      sed -i '/ssl_session_timeout/a\
\
    include /etc/nginx/snippets/galene-*.conf;' "$NGX_SITE"
    else
      warn "У $NGX_SITE немає HTTPS-блоку: додайте вручну 'include /etc/nginx/snippets/galene-*.conf;' всередину server { listen 443 ... }"
    fi
  fi
  nginx -t || die "nginx -t не пройшов; перевірте $NGX_SITE (резервна копія *.bak.*)"
  systemctl reload nginx
else
  warn "nginx-конфіг Galène не знайдено: сервіс слухає лише 127.0.0.1:$PORT"
fi

# --- 5. Перевірка -----------------------------------------------------------
for _ in $(seq 1 15); do
  curl -fsS -m 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 1
done
curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null \
  || { journalctl -u galene-recordings -n 20 --no-pager >&2; die "сервіс не відповідає"; }
curl -fsS -m 3 -u "$AUTH_USER:$AUTH_PASSWORD" -o /dev/null "http://127.0.0.1:$PORT/" \
  || die "авторизація на сторінці не працює"

echo
log "Готово"
if [ -n "${DOMAIN:-}" ]; then echo "   Адреса:  https://$DOMAIN/recordings/"; else echo "   Адреса:  http://127.0.0.1:$PORT/"; fi
echo "   Логін:   $AUTH_USER"
if [ "$GENERATED" = 1 ]; then echo "   Пароль:  $AUTH_PASSWORD   (показано один раз; зберігається в $ENV_FILE)"
else echo "   Пароль:  із $ENV_FILE"; fi
cat <<EOF

   Як це працює:
   - у кімнаті оператор вводить /record (старт) і /unrecord (стоп);
   - через ~${QUIET_MINUTES:-5} хв після останньої зміни файлів дзвінок з'являється в таблиці
     з OGG кожного учасника та спільним записом;
   - оригінали Galène ($RECORDINGS_DIR) не видаляються.

   Логи:        journalctl -u galene-recordings -f
   Дані (OGG):  $DATA_DIR
EOF
if [ -n "$PUBLIC_TOKEN" ]; then
  echo
  log "Публічна сторінка учасників"
  if [ -n "${DOMAIN:-}" ]; then echo "   Посилання:  https://$DOMAIN/omnika/$PUBLIC_TOKEN"
  else echo "   Посилання:  http://127.0.0.1:$PORT/u/$PUBLIC_TOKEN"; fi
  echo "   Без пароля браузера: хто перейде, вибирає кімнату й своє ім'я та отримує"
  echo "   особисті посилання на свої кімнати. Токен змінюється через PUBLIC_TOKEN у $ENV_FILE"
  echo "   (PUBLIC_TOKEN= порожнє — сторінка вимикається)."
fi
