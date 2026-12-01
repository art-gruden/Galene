#!/usr/bin/env bash
# Встановлення й оновлення сервер-плеєра для Galène (Ubuntu 24.04 / 26.04).
#
#   sudo ./install-galene-player.sh
#
# Що встановлюється:
#   - сервіс galene-player (Python + aiortc + ffmpeg): зберігає файли, заходить у кімнати Galène як учасник «Плеєр»
#     і сам програє плейлисти та розклад; браузер лише керує ним;
#   - сторінка керування https://<DOMAIN>/player/ (nginx проксує її на сервіс).
# Повторний запуск = оновлення: файли, бібліотека, плейлисти й розклад зберігаються; якщо в момент
# перезапуску тривав ефір, сервіс продовжить його сам (RESUME_SEC).
# Запускати після install-galene.sh, із теки проєкту (поруч лежать server/ і www/), або задайте SRC.
#
# Змінні (необов'язково; при повторному запуску беруться з /etc/galene-player.env):
#   DOMAIN             домен Galène (за замовчуванням із nginx-конфіга install-galene.sh)
#   AUTH_USER          логін сторінки керування (за замовчуванням як у recordings-web, інакше «player»)
#   AUTH_PASSWORD      пароль (інакше як у recordings-web, інакше генерується й показується один раз)
#   GALENE_ADMIN_USER / GALENE_ADMIN_PASSWORD
#                      адмін Galène: з ним сервер сам створює токен входу в будь-яку кімнату й показує список кімнат
#                      (за замовчуванням береться з /etc/galene-recordings.env або galenectl.json)
#   RECORDINGS_URL     recordings-web для імпорту записів дзвінків (за замовчуванням http://127.0.0.1:<порт recordings-web>)
#   RECORDINGS_PATH    шлях сторінки записів для посилань у шапці плеєра (/recordings/)
#   PORT               порт сервісу на 127.0.0.1 (8100)
#   MAX_UPLOAD_MB      ліміт одного файла, МБ (4096)
#   DISPLAY_TZ         пояс розкладу (Europe/Berlin)
#   RESUME_SEC         продовжувати ефір після перезапуску, якщо він тривав не раніше ніж стільки секунд тому (180; 0 = вимк.)
#   SERVICE_USER       користувач сервісу (galene, якщо є, інакше створюється galene-player)
#   APP_DIR / DATA_DIR куди ставити програму (/opt/galene-player) і дані (/var/lib/galene-player)
set -euo pipefail

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mПомилка:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "запускайте через sudo/root"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${SRC:-$HERE}"
SERVER_FILES="playerd.py channel.py audio.py galene_ws.py library.py scheduler.py settings.py spectrogram.py requirements.txt"
WWW_FILES="index.html style.css app.js sonogram-view.js"
for f in $SERVER_FILES; do [ -f "$SRC/server/$f" ] || die "не знайдено $SRC/server/$f (запускайте скрипт із теки проєкту galene-player або задайте SRC)"; done
for f in $WWW_FILES; do [ -f "$SRC/www/$f" ] || die "не знайдено $SRC/www/$f"; done

APP_DIR="${APP_DIR:-/opt/galene-player}"
DATA_DIR="${DATA_DIR:-/var/lib/galene-player}"
ENV_FILE="${ENV_FILE:-/etc/galene-player.env}"
UNIT_FILE="${UNIT_FILE:-/etc/systemd/system/galene-player.service}"
REC_ENV="${REC_ENV:-/etc/galene-recordings.env}"
NGX_SITE="${NGX_SITE:-/etc/nginx/sites-available/galene}"
NGX_SNIPPET="${NGX_SNIPPET:-/etc/nginx/snippets/galene-player.conf}"
GALENE_CTL_JSON="${GALENE_CTL_JSON:-/home/galene/.config/galene/galenectl.json}"
for v in "$APP_DIR" "$DATA_DIR"; do case "$v" in *[\ \"\'\\\$\`\;{}]*) die "шляхи не повинні містити пробілів і спецсимволів: $v";; esac; done

env_get() {  # env_get ФАЙЛ ІМʼЯ — значення змінної з env-файла (без виконання коду)
  [ -f "$1" ] || return 0
  sed -n "s/^$2=//p" "$1" | tail -n1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}
bad_chars() { case "$1" in *[\ \"\'\\\$\`]*) return 0;; esac; return 1; }
gen_pass() { openssl rand -base64 24 | tr -d '/+=' | cut -c1-20; }

# --- 0. Налаштування: пріоритет — змінна оточення > попередній env-файл > recordings-web > значення за замовчуванням
pick() { # pick ІМʼЯ ЗА_ЗАМОВЧУВАННЯМ [ІМʼЯ_В_RECORDINGS]
  local cur="${!1:-}"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  cur="$(env_get "$ENV_FILE" "$1")"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  if [ -n "${3:-}" ]; then cur="$(env_get "$REC_ENV" "$3")"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }; fi
  printf '%s' "$2"
}
# Єдиний пароль із recordings-web: логін/пароль /player/ синхронізуються з /etc/galene-recordings.env при кожному запуску
# (пріоритет: змінна оточення > recordings-web > попередній env-файл плеєра > за замовчуванням)
pick_auth() { # pick_auth ІМʼЯ ЗА_ЗАМОВЧУВАННЯМ
  local cur="${!1:-}"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  cur="$(env_get "$REC_ENV" "$1")"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  cur="$(env_get "$ENV_FILE" "$1")"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  printf '%s' "$2"
}
AUTH_USER="$(pick_auth AUTH_USER player)"
PORT="$(pick PORT 8100)"
MAX_UPLOAD_MB="$(pick MAX_UPLOAD_MB 4096)"
DISPLAY_TZ="$(pick DISPLAY_TZ Europe/Berlin DISPLAY_TZ)"
RESUME_SEC="$(pick RESUME_SEC 180)"
GALENE_URL_ENV="$(pick GALENE_URL '' GALENE_URL)"
GALENE_ADMIN_USER="$(pick GALENE_ADMIN_USER '' GALENE_ADMIN_USER)"
GALENE_ADMIN_PASSWORD="$(pick GALENE_ADMIN_PASSWORD '' GALENE_ADMIN_PASSWORD)"
PLAYER_ICE="$(pick PLAYER_ICE '')"
GENERATED=0
AUTH_PASSWORD="$(pick_auth AUTH_PASSWORD '')"
if [ -z "$AUTH_PASSWORD" ]; then AUTH_PASSWORD="$(gen_pass)"; GENERATED=1; fi
if [ -z "$GALENE_ADMIN_PASSWORD" ] && [ -f "$GALENE_CTL_JSON" ]; then
  GALENE_ADMIN_USER="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("admin-username",""))' "$GALENE_CTL_JSON" 2>/dev/null || true)"
  GALENE_ADMIN_PASSWORD="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("admin-password",""))' "$GALENE_CTL_JSON" 2>/dev/null || true)"
fi
GALENE_ADMIN_USER="${GALENE_ADMIN_USER:-admin}"
[ -n "$GALENE_ADMIN_PASSWORD" ] || warn "Адмін-доступ Galène не знайдено: сервер не зможе сам створювати токени входу. Тоді для кожної кімнати в налаштуваннях каналу потрібні логін і пароль користувача з роллю «Учасник». Або додайте GALENE_ADMIN_PASSWORD у $ENV_FILE і перезапустіть сервіс."
for v in "$AUTH_USER" "$AUTH_PASSWORD" "$GALENE_ADMIN_PASSWORD" "$GALENE_ADMIN_USER"; do
  bad_chars "$v" && die "логіни/паролі не повинні містити пробілів і символів \" ' \\ \$ \`"
done

# Де слухає Galène (із systemd-юніта install-galene.sh)
if [ -z "$GALENE_URL_ENV" ]; then
  GALENE_ARGS="$(grep -E '^ExecStart=' /etc/systemd/system/galene.service 2>/dev/null || true)"
  GALENE_ADDR="$(printf '%s' "$GALENE_ARGS" | sed -n 's/.*-http[ =]\([^ ]*\).*/\1/p')"
  GALENE_ADDR="${GALENE_ADDR:-:8443}"
  case "$GALENE_ADDR" in :*) GALENE_ADDR="127.0.0.1$GALENE_ADDR";; esac
  case "$GALENE_ARGS" in *-insecure*) GALENE_URL_ENV="http://$GALENE_ADDR";; *) GALENE_URL_ENV="https://$GALENE_ADDR";; esac
fi
# recordings-web: куди ходити за готовими записами
REC_PORT="$(env_get "$REC_ENV" PORT)"
RECORDINGS_URL="$(pick RECORDINGS_URL '')"
RECORDINGS_PATH="$(pick RECORDINGS_PATH '/recordings/')"
if [ -z "$RECORDINGS_URL" ] && [ -f "$REC_ENV" ]; then RECORDINGS_URL="http://127.0.0.1:${REC_PORT:-8090}"; fi
RECORDINGS_USER="$(pick RECORDINGS_USER '' AUTH_USER)"
RECORDINGS_PASSWORD="$(pick RECORDINGS_PASSWORD '' AUTH_PASSWORD)"

if [ -z "${DOMAIN:-}" ] && [ -f "$NGX_SITE" ]; then
  DOMAIN="$(awk '/server_name/ {gsub(";","",$2); print $2; exit}' "$NGX_SITE")"
fi
DOMAIN="${DOMAIN:-$(env_get "$ENV_FILE" PUBLIC_URL | sed 's#^https\?://##')}"

# Користувач сервісу
SERVICE_USER="${SERVICE_USER:-}"
if [ -z "$SERVICE_USER" ]; then
  if id galene >/dev/null 2>&1; then SERVICE_USER=galene; else SERVICE_USER=galene-player; fi
fi
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  log "Створюю системного користувача $SERVICE_USER"
  useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
fi

# --- 1. Пакети
log "Ставлю пакети (ffmpeg, python3-venv)"
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=600 update -qq
apt-get -o DPkg::Lock::Timeout=600 install -y -qq ffmpeg python3 python3-venv python3-pip openssl curl >/dev/null

# --- 2. Програма
WAS_RUNNING=0
if systemctl is-active --quiet galene-player 2>/dev/null; then WAS_RUNNING=1; fi
log "Ставлю програму в $APP_DIR"
install -d -m 0755 "$APP_DIR/server" "$APP_DIR/www"
for f in $SERVER_FILES; do install -m 0644 "$SRC/server/$f" "$APP_DIR/server/$f"; done
rm -rf "$APP_DIR/www"; install -d -m 0755 "$APP_DIR/www"          # стара версія клієнта (galene-client.js та ін.) не потрібна
for f in $WWW_FILES; do install -m 0644 "$SRC/www/$f" "$APP_DIR/www/$f"; done
[ -x "$APP_DIR/venv/bin/python" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null
if ! "$APP_DIR/venv/bin/pip" install -q --prefer-binary -r "$APP_DIR/server/requirements.txt" 2>/tmp/galene-player-pip.log; then
  warn "Не знайшлося готових збірок aiortc/av для цього Python — ставлю компілятор і заголовки та збираю з вихідних кодів (кілька хвилин)"
  apt-get -o DPkg::Lock::Timeout=600 install -y -qq build-essential pkg-config python3-dev libffi-dev libssl-dev libopus-dev libvpx-dev libsrtp2-dev \
    libavformat-dev libavcodec-dev libavdevice-dev libavutil-dev libswscale-dev libswresample-dev libavfilter-dev >/dev/null
  "$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/server/requirements.txt" || { cat /tmp/galene-player-pip.log >&2; die "pip install не вдався (див. вивід вище)"; }
fi
"$APP_DIR/venv/bin/python" -c "import aiortc, av, fastapi, uvicorn, websockets, numpy" || die "Python-бібліотеки не імпортуються"

install -d -m 0750 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR" "$DATA_DIR/library" "$DATA_DIR/tmp"

# --- 3. Конфіг і systemd
log "Пишу $ENV_FILE і systemd-юніт"
umask 077
cat > "$ENV_FILE" <<EOF
DATA_DIR=$DATA_DIR
WWW_DIR=$APP_DIR/www
HOST=127.0.0.1
PORT=$PORT
AUTH_USER=$AUTH_USER
AUTH_PASSWORD=$AUTH_PASSWORD
GALENE_URL=$GALENE_URL_ENV
GALENE_ADMIN_USER=$GALENE_ADMIN_USER
GALENE_ADMIN_PASSWORD=$GALENE_ADMIN_PASSWORD
PUBLIC_URL=${DOMAIN:+https://$DOMAIN}
RECORDINGS_URL=$RECORDINGS_URL
RECORDINGS_USER=$RECORDINGS_USER
RECORDINGS_PASSWORD=$RECORDINGS_PASSWORD
RECORDINGS_PATH=$RECORDINGS_PATH
DISPLAY_TZ=$DISPLAY_TZ
MAX_UPLOAD_MB=$MAX_UPLOAD_MB
RESUME_SEC=$RESUME_SEC
PLAYER_ICE=$PLAYER_ICE
EOF
chmod 0640 "$ENV_FILE"; chown "root:$SERVICE_USER" "$ENV_FILE"
umask 022

cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Galene player (server-side playlist and schedule)
After=network.target galene.service

[Service]
User=$SERVICE_USER
Group=$SERVICE_USER
EnvironmentFile=$ENV_FILE
ExecStart=$APP_DIR/venv/bin/python -I $APP_DIR/server/playerd.py
Restart=always
RestartSec=3
TimeoutStopSec=15
LimitNOFILE=8192
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DATA_DIR

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable galene-player >/dev/null
if [ "$WAS_RUNNING" = 1 ]; then log "Перезапускаю сервіс (ефір, що триває, продовжиться сам, пауза кілька секунд)"; fi
systemctl restart galene-player

# --- 4. nginx
if [ -f "$NGX_SITE" ] && command -v nginx >/dev/null; then
  log "Налаштовую /player/ у nginx"
  install -d "$(dirname "$NGX_SNIPPET")"
  cat > "$NGX_SNIPPET" <<EOF
# galene-managed: створено install-galene-player.sh
location = /player { return 301 /player/; }
location /player/ {
    proxy_pass http://127.0.0.1:$PORT/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_set_header Connection "";
    # події в реальному часі (SSE) і завантаження великих файлів без буферизації
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    client_max_body_size ${MAX_UPLOAD_MB}m;
}
EOF
  if ! grep -q 'snippets/galene-\*\.conf' "$NGX_SITE"; then
    if grep -q 'ssl_session_timeout' "$NGX_SITE"; then
      cp -a "$NGX_SITE" "$NGX_SITE.bak.$(date +%s)"
      sed -i '/ssl_session_timeout/a\
\
    include /etc/nginx/snippets/galene-*.conf;' "$NGX_SITE"
    else
      warn "У $NGX_SITE немає HTTPS-блоку: додайте вручну 'include /etc/nginx/snippets/galene-*.conf;' усередину server { listen 443 ... }"
    fi
  fi
  nginx -t || die "nginx -t не пройшов; перевірте $NGX_SITE і $NGX_SNIPPET"
  systemctl reload nginx
else
  warn "nginx-конфіг Galène не знайдено ($NGX_SITE): сервіс слухає 127.0.0.1:$PORT, налаштуйте проксування вручну"
fi

# --- 5. Перевірка
log "Перевіряю сервіс"
OK=0
for _ in $(seq 1 30); do
  if curl -fsS -m 3 -u "$AUTH_USER:$AUTH_PASSWORD" "http://127.0.0.1:$PORT/api/state" -o /dev/null 2>/dev/null; then OK=1; break; fi
  sleep 1
done
if [ "$OK" = 1 ]; then log "Сервіс відповідає"; else
  warn "Сервіс не відповів за 30 с. Дивіться: journalctl -u galene-player -n 50 --no-pager"
fi
if [ "$OK" = 1 ] && [ -n "${DOMAIN:-}" ] && command -v nginx >/dev/null && [ -f "$NGX_SITE" ]; then
  code="$(curl -sk -m 5 --resolve "$DOMAIN:443:127.0.0.1" -o /dev/null -w '%{http_code}' "https://$DOMAIN/player/" || true)"
  if [ "$code" = 401 ] || [ "$code" = 200 ]; then log "https://$DOMAIN/player/ відповідає ($code)"; else warn "https://$DOMAIN/player/ повернув $code: перевірте nginx (nginx -T | grep -A12 'location /player/')"; fi
fi

echo
log "Готово"
BASE="https://${DOMAIN:-<домен>}"
cat <<EOF
   Сторінка керування:   $BASE/player/
   Логін:                $AUTH_USER
EOF
if [ "$GENERATED" = 1 ]; then echo "   Пароль (показано один раз): $AUTH_PASSWORD"; else echo "   Пароль:               як у $ENV_FILE (AUTH_PASSWORD)"; fi
cat <<EOF

   Як користуватися:
   1. Відкрийте сторінку, натисніть «＋ Кімната» і виберіть кімнату Galène.
   2. «＋ Завантажити файли» — файли зберігаються на сервері, сонограма будується один раз під час завантаження.
   3. «＋» біля файла — у плейлист; ▶ — грати. Закрийте браузер: ефір іде далі.
   4. «Розклад» → «＋ Завдання»: запис почне грати в кімнаті в заданий час (пояс $DISPLAY_TZ).

   Дані:     $DATA_DIR      Налаштування: $ENV_FILE      Журнал: journalctl -u galene-player -f
   Оновити:  запустіть цей скрипт ще раз (дані збережуться).
EOF
