#!/usr/bin/env bash
# Установка и обновление сервер-плеера для Galène (Ubuntu 24.04 / 26.04).
#
#   sudo ./install-galene-player.sh
#
# Что ставится:
#   - сервис galene-player (Python + aiortc + ffmpeg): хранит файлы, заходит в комнаты Galène как участник «Плеер»
#     и сам проигрывает плейлисты и расписание; браузер только управляет им;
#   - страница управления https://<DOMAIN>/player/ (nginx проксирует её на сервис).
# Повторный запуск = обновление: файлы, библиотека, плейлисты и расписание сохраняются; если в момент
# перезапуска шёл эфир, сервис продолжит его сам (RESUME_SEC).
# Запускать после install-galene.sh, из папки проекта (рядом лежат server/ и www/), или задайте SRC.
#
# Переменные (необязательно; при повторном запуске берутся из /etc/galene-player.env):
#   DOMAIN             домен Galène (по умолчанию из nginx-конфига install-galene.sh)
#   AUTH_USER          логин страницы управления (по умолчанию как у recordings-web, иначе «player»)
#   AUTH_PASSWORD      пароль (иначе как у recordings-web, иначе генерируется и показывается один раз)
#   GALENE_ADMIN_USER / GALENE_ADMIN_PASSWORD
#                      админ Galène: с ним сервер сам создаёт токен входа в любую комнату и показывает список комнат
#                      (по умолчанию берётся из /etc/galene-recordings.env или galenectl.json)
#   RECORDINGS_URL     recordings-web для импорта записей звонков (по умолчанию http://127.0.0.1:<порт recordings-web>)
#   PORT               порт сервиса на 127.0.0.1 (8100)
#   MAX_UPLOAD_MB      лимит одного файла, МБ (4096)
#   DISPLAY_TZ         пояс расписания (Europe/Berlin)
#   RESUME_SEC         продолжать эфир после перезапуска, если он шёл не дольше стольких секунд назад (180; 0 = выкл.)
#   SERVICE_USER       пользователь сервиса (galene, если есть, иначе создаётся galene-player)
#   APP_DIR / DATA_DIR куда ставить программу (/opt/galene-player) и данные (/var/lib/galene-player)
set -euo pipefail

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mОшибка:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "запускайте через sudo/root"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${SRC:-$HERE}"
SERVER_FILES="playerd.py channel.py audio.py galene_ws.py library.py scheduler.py settings.py spectrogram.py requirements.txt"
WWW_FILES="index.html style.css app.js sonogram-view.js"
for f in $SERVER_FILES; do [ -f "$SRC/server/$f" ] || die "не найден $SRC/server/$f (запускайте скрипт из папки проекта galene-player или задайте SRC)"; done
for f in $WWW_FILES; do [ -f "$SRC/www/$f" ] || die "не найден $SRC/www/$f"; done

APP_DIR="${APP_DIR:-/opt/galene-player}"
DATA_DIR="${DATA_DIR:-/var/lib/galene-player}"
ENV_FILE="${ENV_FILE:-/etc/galene-player.env}"
UNIT_FILE="${UNIT_FILE:-/etc/systemd/system/galene-player.service}"
REC_ENV="${REC_ENV:-/etc/galene-recordings.env}"
NGX_SITE="${NGX_SITE:-/etc/nginx/sites-available/galene}"
NGX_SNIPPET="${NGX_SNIPPET:-/etc/nginx/snippets/galene-player.conf}"
GALENE_CTL_JSON="${GALENE_CTL_JSON:-/home/galene/.config/galene/galenectl.json}"
for v in "$APP_DIR" "$DATA_DIR"; do case "$v" in *[\ \"\'\\\$\`\;{}]*) die "пути не должны содержать пробелов и спецсимволов: $v";; esac; done

env_get() {  # env_get ФАЙЛ ИМЯ — значение переменной из env-файла (без выполнения кода)
  [ -f "$1" ] || return 0
  sed -n "s/^$2=//p" "$1" | tail -n1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}
bad_chars() { case "$1" in *[\ \"\'\\\$\`]*) return 0;; esac; return 1; }
gen_pass() { openssl rand -base64 24 | tr -d '/+=' | cut -c1-20; }

# --- 0. Настройки: приоритет — переменная окружения > прежний env-файл > recordings-web > значение по умолчанию
pick() { # pick ИМЯ ПО_УМОЛЧАНИЮ [ИМЯ_В_RECORDINGS]
  local cur="${!1:-}"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  cur="$(env_get "$ENV_FILE" "$1")"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }
  if [ -n "${3:-}" ]; then cur="$(env_get "$REC_ENV" "$3")"; [ -n "$cur" ] && { printf '%s' "$cur"; return; }; fi
  printf '%s' "$2"
}
# Єдиний пароль із recordings-web: логін/пароль /player/ синхронізуються з /etc/galene-recordings.env при кожному запуску
# (пріоритет: змінна оточення > recordings-web > прежній env-файл плеєра > за замовчуванням)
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
[ -n "$GALENE_ADMIN_PASSWORD" ] || warn "Админ-доступ Galène не найден: сервер не сможет сам создавать токены входа. Тогда для каждой комнаты в настройках канала нужен логин и пароль пользователя с ролью «Участник». Либо добавьте GALENE_ADMIN_PASSWORD в $ENV_FILE и перезапустите сервис."
for v in "$AUTH_USER" "$AUTH_PASSWORD" "$GALENE_ADMIN_PASSWORD" "$GALENE_ADMIN_USER"; do
  bad_chars "$v" && die "логины/пароли не должны содержать пробелов и символов \" ' \\ \$ \`"
done

# Где слушает Galène (из systemd-юнита install-galene.sh)
if [ -z "$GALENE_URL_ENV" ]; then
  GALENE_ARGS="$(grep -E '^ExecStart=' /etc/systemd/system/galene.service 2>/dev/null || true)"
  GALENE_ADDR="$(printf '%s' "$GALENE_ARGS" | sed -n 's/.*-http[ =]\([^ ]*\).*/\1/p')"
  GALENE_ADDR="${GALENE_ADDR:-:8443}"
  case "$GALENE_ADDR" in :*) GALENE_ADDR="127.0.0.1$GALENE_ADDR";; esac
  case "$GALENE_ARGS" in *-insecure*) GALENE_URL_ENV="http://$GALENE_ADDR";; *) GALENE_URL_ENV="https://$GALENE_ADDR";; esac
fi
# recordings-web: куда ходить за готовыми записями
REC_PORT="$(env_get "$REC_ENV" PORT)"
RECORDINGS_URL="$(pick RECORDINGS_URL '')"
if [ -z "$RECORDINGS_URL" ] && [ -f "$REC_ENV" ]; then RECORDINGS_URL="http://127.0.0.1:${REC_PORT:-8090}"; fi
RECORDINGS_USER="$(pick RECORDINGS_USER '' AUTH_USER)"
RECORDINGS_PASSWORD="$(pick RECORDINGS_PASSWORD '' AUTH_PASSWORD)"

if [ -z "${DOMAIN:-}" ] && [ -f "$NGX_SITE" ]; then
  DOMAIN="$(awk '/server_name/ {gsub(";","",$2); print $2; exit}' "$NGX_SITE")"
fi
DOMAIN="${DOMAIN:-$(env_get "$ENV_FILE" PUBLIC_URL | sed 's#^https\?://##')}"

# Пользователь сервиса
SERVICE_USER="${SERVICE_USER:-}"
if [ -z "$SERVICE_USER" ]; then
  if id galene >/dev/null 2>&1; then SERVICE_USER=galene; else SERVICE_USER=galene-player; fi
fi
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  log "Создаю системного пользователя $SERVICE_USER"
  useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
fi

# --- 1. Пакеты
log "Ставлю пакеты (ffmpeg, python3-venv)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ffmpeg python3 python3-venv python3-pip openssl curl >/dev/null

# --- 2. Программа
WAS_RUNNING=0
if systemctl is-active --quiet galene-player 2>/dev/null; then WAS_RUNNING=1; fi
log "Ставлю программу в $APP_DIR"
install -d -m 0755 "$APP_DIR/server" "$APP_DIR/www"
for f in $SERVER_FILES; do install -m 0644 "$SRC/server/$f" "$APP_DIR/server/$f"; done
rm -rf "$APP_DIR/www"; install -d -m 0755 "$APP_DIR/www"          # старая версия клиента (galene-client.js и др.) не нужна
for f in $WWW_FILES; do install -m 0644 "$SRC/www/$f" "$APP_DIR/www/$f"; done
[ -x "$APP_DIR/venv/bin/python" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null
if ! "$APP_DIR/venv/bin/pip" install -q --prefer-binary -r "$APP_DIR/server/requirements.txt" 2>/tmp/galene-player-pip.log; then
  warn "Не нашлись готовые сборки aiortc/av для этого Python — ставлю компилятор и заголовки и собираю из исходников (несколько минут)"
  apt-get install -y -qq build-essential pkg-config python3-dev libffi-dev libssl-dev libopus-dev libvpx-dev libsrtp2-dev \
    libavformat-dev libavcodec-dev libavdevice-dev libavutil-dev libswscale-dev libswresample-dev libavfilter-dev >/dev/null
  "$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/server/requirements.txt" || { cat /tmp/galene-player-pip.log >&2; die "pip install не удался (см. вывод выше)"; }
fi
"$APP_DIR/venv/bin/python" -c "import aiortc, av, fastapi, uvicorn, websockets, numpy" || die "Python-библиотеки не импортируются"

install -d -m 0750 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR" "$DATA_DIR/library" "$DATA_DIR/tmp"

# --- 3. Конфиг и systemd
log "Пишу $ENV_FILE и systemd-юнит"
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
if [ "$WAS_RUNNING" = 1 ]; then log "Перезапускаю сервис (идущий эфир продолжится сам, пауза несколько секунд)"; fi
systemctl restart galene-player

# --- 4. nginx
if [ -f "$NGX_SITE" ] && command -v nginx >/dev/null; then
  log "Настраиваю /player/ в nginx"
  install -d "$(dirname "$NGX_SNIPPET")"
  cat > "$NGX_SNIPPET" <<EOF
# galene-managed: создано install-galene-player.sh
location = /player { return 301 /player/; }
location /player/ {
    proxy_pass http://127.0.0.1:$PORT/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_set_header Connection "";
    # события в реальном времени (SSE) и загрузка больших файлов без буферизации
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
      warn "В $NGX_SITE нет HTTPS-блока: добавьте вручную 'include /etc/nginx/snippets/galene-*.conf;' внутрь server { listen 443 ... }"
    fi
  fi
  nginx -t || die "nginx -t не прошёл; проверьте $NGX_SITE и $NGX_SNIPPET"
  systemctl reload nginx
else
  warn "nginx-конфиг Galène не найден ($NGX_SITE): сервис слушает 127.0.0.1:$PORT, настройте проксирование вручную"
fi

# --- 5. Проверка
log "Проверяю сервис"
OK=0
for _ in $(seq 1 30); do
  if curl -fsS -m 3 -u "$AUTH_USER:$AUTH_PASSWORD" "http://127.0.0.1:$PORT/api/state" -o /dev/null 2>/dev/null; then OK=1; break; fi
  sleep 1
done
if [ "$OK" = 1 ]; then log "Сервис отвечает"; else
  warn "Сервис не ответил за 30 с. Смотрите: journalctl -u galene-player -n 50 --no-pager"
fi
if [ "$OK" = 1 ] && [ -n "${DOMAIN:-}" ] && command -v nginx >/dev/null && [ -f "$NGX_SITE" ]; then
  code="$(curl -sk -m 5 --resolve "$DOMAIN:443:127.0.0.1" -o /dev/null -w '%{http_code}' "https://$DOMAIN/player/" || true)"
  if [ "$code" = 401 ] || [ "$code" = 200 ]; then log "https://$DOMAIN/player/ отвечает ($code)"; else warn "https://$DOMAIN/player/ вернул $code: проверьте nginx (nginx -T | grep -A12 'location /player/')"; fi
fi

echo
log "Готово"
BASE="https://${DOMAIN:-<домен>}"
cat <<EOF
   Страница управления:  $BASE/player/
   Логин:                $AUTH_USER
EOF
if [ "$GENERATED" = 1 ]; then echo "   Пароль (показан один раз): $AUTH_PASSWORD"; else echo "   Пароль:               как в $ENV_FILE (AUTH_PASSWORD)"; fi
cat <<EOF

   Как пользоваться:
   1. Откройте страницу, нажмите «＋ Комната» и выберите комнату Galène.
   2. «＋ Загрузить файлы» — файлы хранятся на сервере, сонограмма строится один раз при загрузке.
   3. «＋» у файла — в плейлист; ▶ — играть. Закройте браузер: эфир идёт дальше.
   4. «Расписание» → «＋ Задание»: запись начнёт играть в комнате в заданное время (пояс $DISPLAY_TZ).

   Данные:   $DATA_DIR      Настройки: $ENV_FILE      Журнал: journalctl -u galene-player -f
   Обновить: запустите этот скрипт ещё раз (данные сохранятся).
EOF
