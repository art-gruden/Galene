#!/usr/bin/env bash
# Розгортання Galène (https://galene.org) на Ubuntu 26.04: збірка з джерел, systemd-сервіс,
# за наявності домену — nginx (reverse proxy) з сертифікатом Let's Encrypt через certbot.
#
# Запуск (від root або через sudo; можна повторювати для оновлення — дані не чіпаються):
#
#   sudo ./install-galene.sh
#     → домен artgruden.duckdns.org (nginx + Let's Encrypt), публічний IP 81.27.102.147
#
#   Інші значення:   sudo DOMAIN=meet.example.com PUBLIC_IP=203.0.113.10 ./install-galene.sh
#   Тестовий режим без домену (самопідписаний сертифікат на https://<IP>:8443):
#                    sudo DOMAIN= ./install-galene.sh
#
# Змінні:
#   DOMAIN       домен (лише ім'я хоста, без https://). A-запис має вказувати на сервер
#   PUBLIC_IP    публічна адреса, яку вбудований TURN повідомляє клієнтам (потрібна за NAT);
#                порожня (PUBLIC_IP=) — TURN визначить адресу сам
#   ACME_EMAIL   e-mail для Let's Encrypt (необов'язково)
#   GALENE_REF   тег або гілка репозиторію (за замовчуванням — найновіший стабільний тег)
#   UDP_RANGE    діапазон UDP-портів для медіа, за замовчуванням 30000-60000
#   CAMERA_DEFAULT   off (типово) — камера вимкнена, доки людина не вибере її сама; on — як в оригіналі
#   SINGLE_SESSION   on (типово) — одна активна кімната на браузер: нова вкладка від'єднує попередні; off — вимкнути
#   BACKGROUND_BLUR  1 (типово) — ставити MediaPipe для розмиття фону; 0 — не ставити
#   MEDIAPIPE_VER    версія @mediapipe/tasks-vision, типово 0.10.21 (та, з якою працює клієнт Galène)
set -euo pipefail

DOMAIN="${DOMAIN-artgruden.duckdns.org}"
PUBLIC_IP="${PUBLIC_IP-81.27.102.147}"
ACME_EMAIL="${ACME_EMAIL:-}"
GALENE_REF="${GALENE_REF:-origin/master}"   # auto — найновіший стабільний тег galene-X.Y (англійський інтерфейс)
UDP_RANGE="${UDP_RANGE:-30000-60000}"
KEEP_DAYS="${RECORDINGS_KEEP_DAYS:-14}"   # прибирати оригінали записів, старші за стільки днів (0 — не прибирати)
DOMAIN="${DOMAIN#http://}"; DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN%%/*}"   # на випадок повного URL

# Форк з українським інтерфейсом (переклад лежить у гілці master, а не в тегах).
# Щоб зібрати оригінальну англійську Galène: GALENE_REPO=https://github.com/jech/galene GALENE_REF=auto ./install-galene.sh
REPO_URL="${GALENE_REPO:-https://github.com/art-gruden/galene_ukr}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
GALENE_USER="galene"
GALENE_HOME="/home/galene"
SRC_DIR="/opt/galene-src"
HTTP_PORT=8443
TURN_PORT=1194
MP_VER="${MEDIAPIPE_VER:-0.10.21}"
MP_PKG_URL="https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-$MP_VER.tgz"
MP_MODEL_URL="${MEDIAPIPE_MODEL_URL:-https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/latest/selfie_segmenter.tflite}"

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!! \033[0m%s\n' "$*" >&2; }
die()  { printf '\033[1;31mXX \033[0m%s\n' "$*" >&2; exit 1; }

# --- 0. Перевірки -----------------------------------------------------------
[ "$(id -u)" -eq 0 ] || exec sudo -E bash "$0" "$@"

. /etc/os-release
[ "${ID:-}" = "ubuntu" ] || die "Скрипт розрахований на Ubuntu (знайдено: ${ID:-невідомо})."
case "${VERSION_ID:-}" in
  26.*) ;;
  *) warn "Очікувалась Ubuntu 26.x, знайдено ${VERSION_ID:-?}. Продовжую, але не перевірено." ;;
esac
command -v systemctl >/dev/null || die "Потрібен systemd."

export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=a   # не запитувати про перезапуск служб під час apt

# --- 1. Залежності ----------------------------------------------------------
log "Встановлюю залежності (git, golang, curl)"
apt-get -o DPkg::Lock::Timeout=600 update -y
PKGS=(git golang-go curl ca-certificates openssl python3)
[ -n "$DOMAIN" ] && PKGS+=(nginx certbot python3-certbot-nginx)
apt-get -o DPkg::Lock::Timeout=600 install -y --no-install-recommends "${PKGS[@]}" \
  || die "apt не зміг встановити пакети (${PKGS[*]})."
command -v go >/dev/null || die "go не знайдено після встановлення."
log "Go: $(go version)"

# --- 2. Користувач і каталоги -----------------------------------------------
if ! id "$GALENE_USER" >/dev/null 2>&1; then
  log "Створюю системного користувача $GALENE_USER"
  useradd --system --create-home --home-dir "$GALENE_HOME" --shell /usr/sbin/nologin "$GALENE_USER"
fi
install -d -o "$GALENE_USER" -g "$GALENE_USER" -m 0755 "$GALENE_HOME"
for d in data groups recordings; do
  install -d -o "$GALENE_USER" -g "$GALENE_USER" -m 0750 "$GALENE_HOME/$d"
done

# --- 3. Код і збірка --------------------------------------------------------
if [ -d "$SRC_DIR/.git" ]; then
  if [ "$(git -C "$SRC_DIR" remote get-url origin 2>/dev/null)" != "$REPO_URL" ]; then
    log "Джерела перемикаю на $REPO_URL"
    git -C "$SRC_DIR" remote set-url origin "$REPO_URL"
  fi
  log "Оновлюю джерела в $SRC_DIR"
  git -C "$SRC_DIR" fetch --tags --force --quiet origin
else
  log "Клоную $REPO_URL"
  git clone --quiet "$REPO_URL" "$SRC_DIR"
fi

cd "$SRC_DIR"
if [ "$GALENE_REF" = auto ]; then
  # найновіший стабільний тег виду galene-X.Y...; якщо таких немає — гілка за замовчуванням
  GALENE_REF="$(git tag --list 'galene-[0-9]*' --sort=-v:refname | grep -Eiv -- '(rc|pre|beta|alpha)' | head -n1 || true)"
  if [ -z "$GALENE_REF" ]; then
    GALENE_REF="$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null || echo origin/master)"
    warn "Стабільних тегів не знайдено, беру $GALENE_REF"
  fi
fi
log "Збираю Galène з $GALENE_REF"
git checkout --quiet --force "$GALENE_REF"

mkdir -p "$SRC_DIR/build"
CGO_ENABLED=0 go build -ldflags='-s -w' -o "$SRC_DIR/build/galene" . \
  || die "Збірка galene не вдалася (перевірте версію Go у go.mod: потрібен новіший Go?)."
if [ -d galenectl ]; then
  (cd galenectl && CGO_ENABLED=0 go build -ldflags='-s -w' -o "$SRC_DIR/build/galenectl" .) \
    || warn "galenectl не зібрався; групами доведеться керувати вручну."
fi

# --- 3a. Камера за замовчуванням вимкнена ------------------------------------
# В оригіналі клієнт на першому відкритті бере першу камеру зі списку, тому
# кнопка «Підключитися» одразу вмикає і мікрофон, і камеру. Нам потрібен лише
# мікрофон: камеру людина вмикає сама в налаштуваннях (вибирає її в списку).
# Патч міняє один рядок у reflectSettings(): замість «перша камера зі списку» —
# порожнє значення, тобто пункт «вимк.». Свідомий вибір людини не чіпається:
# якщо вона вибрала камеру, налаштування збережеться на час сеансу.
# Файл відстежується git, тому checkout вище щоразу повертає оригінал, а цей
# крок щоразу накладає патч наново.
GJS="$SRC_DIR/static/galene.js"
if [ "${CAMERA_DEFAULT:-off}" = on ]; then
  log "Камера за замовчуванням — як в оригіналі (CAMERA_DEFAULT=on)"
elif grep -q "камера вимкнена за замовчуванням" "$GJS" 2>/dev/null; then
  log "Камера за замовчуванням уже вимкнена"
elif grep -q 'settings\.video = selectOptionDefault(videoselect);' "$GJS" 2>/dev/null; then
  sed -i "s|settings\.video = selectOptionDefault(videoselect);|settings.video = '';   // камера вимкнена за замовчуванням (CAMERA_DEFAULT)|" "$GJS"
  grep -q "камера вимкнена за замовчуванням" "$GJS" \
    && log "Камера за замовчуванням вимкнена — на вході працює лише мікрофон" \
    || warn "Патч камери не наклався, лишаю як є"
else
  warn "У static/galene.js немає очікуваного рядка — камера лишається ввімкненою за замовчуванням."
fi

# --- 3c. Одна активна кімната на браузер -------------------------------------
# Люди лишають кімнати у фонових вкладках: ті тримають WebRTC, шлють мікрофон і
# множать «привидів» у кімнаті. Невеликий скрипт на сторінці Galène слухає
# BroadcastChannel: коли вкладка заходить у кімнату, решта вкладок цього браузера
# від'єднуються; сторінка входу /omnika/ може від'єднати всі. Сам скрипт — файл
# поза git (checkout його не чіпає), а рядок <script> у galene.html відновлюється
# щоразу, бо цей файл відстежується.
SESS_JS="$SRC_DIR/static/omnika-session.js"
GHTML="$SRC_DIR/static/galene.html"
SESS_TAG='    <script src="/omnika-session.js" defer></script>'
if [ "${SINGLE_SESSION:-on}" = off ]; then
  log "Одна-кімната-на-браузер вимкнено (SINGLE_SESSION=off)"
  rm -f "$SESS_JS"
elif [ ! -f "$HERE/galene-static/omnika-session.js" ]; then
  warn "Немає galene-static/omnika-session.js — пропускаю обмеження на одну кімнату."
else
  install -m 0644 "$HERE/galene-static/omnika-session.js" "$SESS_JS"
  if grep -q 'omnika-session.js' "$GHTML"; then
    log "Скрипт однієї кімнати вже підключений"
  elif grep -q '<script src="/galene.js" defer></script>' "$GHTML"; then
    # рядок має йти після galene.js: defer зберігає порядок виконання
    awk -v tag="$SESS_TAG" '{print} /<script src="\/galene.js" defer><\/script>/{print tag}' \
        "$GHTML" > "$GHTML.new" && mv "$GHTML.new" "$GHTML"
    grep -q 'omnika-session.js' "$GHTML" \
      && log "Одна активна кімната на браузер: скрипт підключено" \
      || warn "Не вдалося підключити omnika-session.js до galene.html"
  else
    warn "У galene.html немає рядка з galene.js — скрипт однієї кімнати не підключено."
  fi
fi

# --- 3b. MediaPipe: розмиття фону в клієнті ---------------------------------
# Клієнт шукає бібліотеку в static/third-party/tasks-vision (HEAD-запит на
# vision_bundle.mjs). Немає — пункт меню «Розмиття фону» просто не показується,
# а в логах nginx сипляться 404. Каталог є у .gitignore форку, тому git checkout
# його не чіпає, а крок 4 копіює його в $GALENE_HOME/static разом зі статикою —
# тобто після оновлення розмиття не відвалюється.
MP_DIR="$SRC_DIR/static/third-party/tasks-vision"
if [ "${BACKGROUND_BLUR:-1}" = 0 ]; then
  log "Розмиття фону вимкнено (BACKGROUND_BLUR=0)"
  rm -rf "$MP_DIR"
elif [ -f "$MP_DIR/vision_bundle.mjs" ] && [ -f "$MP_DIR/models/selfie_segmenter.tflite" ] \
     && [ "$(cat "$MP_DIR/.version" 2>/dev/null || true)" = "$MP_VER" ]; then
  log "MediaPipe $MP_VER уже на місці"
else
  log "Встановлюю MediaPipe $MP_VER (розмиття фону, ~25 МБ)"
  MP_TMP="$(mktemp -d)"
  if curl -fsSL --retry 2 -o "$MP_TMP/tasks-vision.tgz" "$MP_PKG_URL" \
     && tar xzf "$MP_TMP/tasks-vision.tgz" -C "$MP_TMP" \
     && [ -f "$MP_TMP/package/vision_bundle.mjs" ] \
     && mkdir -p "$MP_TMP/package/models" \
     && curl -fsSL --retry 2 -o "$MP_TMP/package/models/selfie_segmenter.tflite" "$MP_MODEL_URL"; then
    printf '%s\n' "$MP_VER" > "$MP_TMP/package/.version"
    rm -rf "$MP_DIR"
    mkdir -p "$(dirname "$MP_DIR")"
    mv "$MP_TMP/package" "$MP_DIR"
    log "MediaPipe встановлено: $MP_DIR"
  else
    warn "MediaPipe не встановився (немає інтернету чи змінилися адреси) — розмиття фону буде недоступне."
  fi
  rm -rf "$MP_TMP"
fi

# --- 4. Встановлення файлів -------------------------------------------------
log "Встановлюю бінарники та статику"
install -o "$GALENE_USER" -g "$GALENE_USER" -m 0755 "$SRC_DIR/build/galene" "$GALENE_HOME/galene.new"
mv -f "$GALENE_HOME/galene.new" "$GALENE_HOME/galene"      # атомарна заміна, навіть якщо сервіс запущено
rm -rf "$GALENE_HOME/static"
cp -a "$SRC_DIR/static" "$GALENE_HOME/static"
chown -R "$GALENE_USER:$GALENE_USER" "$GALENE_HOME/static"
[ -x "$SRC_DIR/build/galenectl" ] && install -m 0755 "$SRC_DIR/build/galenectl" /usr/local/bin/galenectl

# --- 4b. Адміністратор (galenectl initial-setup) -----------------------------
# initial-setup не перезаписує існуючі файли, тому виконується лише на першій установці.
ADMIN_PW=""
CTL_CFG="$GALENE_HOME/.config/galene/galenectl.json"
if [ ! -f "$GALENE_HOME/data/config.json" ]; then
  if [ -x /usr/local/bin/galenectl ]; then
    if [ -n "$DOMAIN" ]; then CTL_SERVER="https://${DOMAIN}"; else CTL_SERVER="https://localhost:${HTTP_PORT}"; fi
    rm -f "$CTL_CFG"   # залишок попереднього невдалого запуску
    ADMIN_PW="$(openssl rand -hex 16)"
    log "Створюю адміністратора Galène (galenectl initial-setup)"
    (cd "$GALENE_HOME" && sudo -H -u "$GALENE_USER" /usr/local/bin/galenectl \
        -server "$CTL_SERVER" -admin-username admin -admin-password "$ADMIN_PW" \
        initial-setup -config "$GALENE_HOME/data/config.json") >/dev/null \
      || die "galenectl initial-setup не вдався."
    if [ -n "$DOMAIN" ]; then
      # за reverse proxy Galène має знати свою публічну адресу
      python3 - "$GALENE_HOME/data/config.json" "https://${DOMAIN}/" <<'PY'
import json, sys
path, url = sys.argv[1], sys.argv[2]
with open(path) as f:
    cfg = json.load(f)
cfg["proxyURL"] = url
with open(path, "w") as f:
    json.dump(cfg, f, indent=4)
    f.write("\n")
PY
    fi
  else
    warn "galenectl не зібраний: адміністратора й групи створіть вручну (див. документацію Galène)."
  fi
fi

# --- 5. systemd -------------------------------------------------------------
ARGS=(-udp-range "$UDP_RANGE")
if [ -n "$DOMAIN" ]; then
  ARGS+=(-insecure -http "127.0.0.1:${HTTP_PORT}")   # TLS завершує nginx
fi
[ -n "$PUBLIC_IP" ] && ARGS+=(-turn "${PUBLIC_IP}:${TURN_PORT}")

log "Створюю systemd-юніт galene.service"
cat > /etc/systemd/system/galene.service <<EOF
[Unit]
Description=Galene videoconference server
After=network.target

[Service]
Type=simple
User=${GALENE_USER}
Group=${GALENE_USER}
WorkingDirectory=${GALENE_HOME}
ExecStart=${GALENE_HOME}/galene ${ARGS[*]}
LimitNOFILE=65536
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable galene >/dev/null
systemctl restart galene

# --- 5b. Прибирання старих оригіналів записів -------------------------------
CLEAN_BIN=/usr/local/sbin/galene-recordings-cleanup
CLEAN_CRON=/etc/cron.d/galene-recordings-cleanup
case "$KEEP_DAYS" in ''|*[!0-9]*) die "RECORDINGS_KEEP_DAYS має бути цілим числом днів (0 — вимкнути)";; esac
if [ "$KEEP_DAYS" -eq 0 ]; then
  rm -f "$CLEAN_CRON" "$CLEAN_BIN"
  log "Автоприбирання записів вимкнено (RECORDINGS_KEEP_DAYS=0)"
else
  log "Щоденне прибирання оригіналів записів, старших за $KEEP_DAYS днів"
  cat > "$CLEAN_BIN" <<CLEAN
#!/bin/sh
# galene-managed: створено install-galene.sh
# Видаляє оригінали (.webm/.mkv), які recordings-web уже обробив і переніс у <група>/converted/.
# Самі дзвінки (OGG, мікс, сонограми) лежать окремо в /var/lib/galene-recordings і не чіпаються.
# Необроблені записи в <група>/ не видаляються: їх ще треба конвертувати.
set -eu
DIR="\${1:-$GALENE_HOME/recordings}"
DAYS="\${2:-$KEEP_DAYS}"
[ -d "\$DIR" ] || exit 0
n=\$(find "\$DIR" -type f \\( -name '*.webm' -o -name '*.mkv' \\) -path '*/converted/*' -mtime "+\$DAYS" -print -delete 2>/dev/null | wc -l)
[ "\$n" -gt 0 ] && logger -t galene-cleanup "видалено оригіналів: \$n (старші за \$DAYS днів)" || true
exit 0
CLEAN
  chmod 0755 "$CLEAN_BIN"
  printf '%s\n' \
    '# galene-managed: створено install-galene.sh' \
    'SHELL=/bin/sh' \
    'PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin' \
    "17 4 * * * root $CLEAN_BIN" > "$CLEAN_CRON"
  chmod 0644 "$CLEAN_CRON"
fi

# --- 6. Файрвол (до nginx/certbot: порт 80 має бути відкритий для видачі сертифіката) ---
if [ -n "$DOMAIN" ]; then WEB_PORTS=("80/tcp" "443/tcp"); else WEB_PORTS=("${HTTP_PORT}/tcp"); fi
RULES=("${WEB_PORTS[@]}" "${TURN_PORT}/tcp" "${TURN_PORT}/udp" "${UDP_RANGE/-/:}/udp")
if command -v ufw >/dev/null && ufw status | grep -q '^Status: active'; then
  log "ufw активний — додаю правила"
  for r in "${RULES[@]}"; do ufw allow "$r" >/dev/null; done
else
  warn "ufw не активний: відкрийте на файрволі провайдера/сервера порти: ${RULES[*]}"
fi

# --- 7. nginx + Let's Encrypt (HTTPS) ---------------------------------------
# Використовуємо nginx, що вже стоїть на хості (раніше там був сайт MeTube), без Caddy.
if [ -n "$DOMAIN" ]; then
  EXPECT_IP="${PUBLIC_IP:-$(curl -fsS -m 5 https://api.ipify.org 2>/dev/null || true)}"
  DNS_IP="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1; exit}' || true)"
  if [ -n "$EXPECT_IP" ] && [ "$EXPECT_IP" != "$DNS_IP" ]; then
    warn "$DOMAIN вказує на '${DNS_IP:-нічого}', а очікується $EXPECT_IP. Без правильного A-запису сертифікат не видасться."
  fi

  log "Налаштовую nginx для $DOMAIN"
  NGX_SITE="/etc/nginx/sites-available/galene"
  NGX_MAP="/etc/nginx/conf.d/galene-ws-map.conf"

  if systemctl is-active --quiet caddy 2>/dev/null; then
    warn "Зупиняю caddy (порти 80/443 потрібні nginx)"
    systemctl disable --now caddy >/dev/null
  fi
  # Битий симлінк на видалений сайт (наприклад, metube) ламає 'nginx -t'
  find /etc/nginx/sites-enabled -xtype l -print -delete 2>/dev/null \
    | sed 's/^/   видалено битий симлінк: /' || true

  cat > "$NGX_MAP" <<'EOF'
# galene-managed
map $http_upgrade $galene_connection_upgrade {
    default upgrade;
    ''      close;
}
EOF

  IFS= read -r -d '' PROXY_LOCATION <<'EOF' || true
    location / {
        proxy_pass http://127.0.0.1:__PORT__;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # WebSocket (сигналізація Galène на /ws)
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $galene_connection_upgrade;

        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
EOF
  PROXY_LOCATION="${PROXY_LOCATION//__PORT__/$HTTP_PORT}"

  # Фаза 1: лише порт 80 (потрібен certbot для перевірки домену)
  cat > "$NGX_SITE" <<EOF
# galene-managed: створено install-galene.sh
server {
    listen 80;
    listen [::]:80;
    server_name ${DOMAIN};

${PROXY_LOCATION}
}
EOF
  ln -sf "$NGX_SITE" /etc/nginx/sites-enabled/galene
  nginx -t || die "nginx -t не пройшов. Перевірте інші конфіги в /etc/nginx/sites-enabled/ (старі сайти, зайняті порти 80/443)."
  systemctl enable --now nginx >/dev/null
  systemctl reload nginx

  CERTBOT_EMAIL_ARGS=(--register-unsafely-without-email)
  [ -n "$ACME_EMAIL" ] && CERTBOT_EMAIL_ARGS=(-m "$ACME_EMAIL")
  log "Отримую сертифікат Let's Encrypt для $DOMAIN"
  certbot certonly --nginx -d "$DOMAIN" --non-interactive --agree-tos "${CERTBOT_EMAIL_ARGS[@]}" \
      --keep-until-expiring --deploy-hook "systemctl reload nginx" \
    || die "certbot не зміг отримати сертифікат: перевірте A-запис ${DOMAIN} → ${EXPECT_IP:-IP сервера} та доступність порту 80 ззовні."

  # Фаза 2: HTTPS + редирект з 80
  cat > "$NGX_SITE" <<EOF
# galene-managed: створено install-galene.sh
server {
    listen 80;
    listen [::]:80;
    server_name ${DOMAIN};
    return 301 https://\$host\$request_uri;
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name ${DOMAIN};

    ssl_certificate     /etc/letsencrypt/live/${DOMAIN}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/${DOMAIN}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:galene_ssl:10m;
    ssl_session_timeout 1d;

    # Додаткові розділи (наприклад, /recordings/ від install-recordings-web.sh)
    include /etc/nginx/snippets/galene-*.conf;

${PROXY_LOCATION}
}
EOF
  nginx -t || die "nginx -t не пройшов після додавання HTTPS."
  systemctl reload nginx
fi

# --- 8. Перевірка запуску ---------------------------------------------------
log "Чекаю на відповідь сервісу"
if [ -n "$DOMAIN" ]; then URL="http://127.0.0.1:${HTTP_PORT}/"; CURL=(curl -fsS -o /dev/null -m 3)
else URL="https://127.0.0.1:${HTTP_PORT}/"; CURL=(curl -kfsS -o /dev/null -m 3); fi
ok=0
for _ in $(seq 1 20); do
  if "${CURL[@]}" "$URL"; then ok=1; break; fi
  sleep 1
done
if [ "$ok" -ne 1 ]; then
  journalctl -u galene -n 30 --no-pager || true
  die "Galène не відповідає на $URL. Дивіться journalctl -u galene."
fi
if [ -n "$DOMAIN" ]; then
  # наскрізна перевірка nginx → Galène локально (--resolve обходить DNS і NAT)
  code="$(curl -sk -o /dev/null -m 10 -w '%{http_code}' --resolve "${DOMAIN}:443:127.0.0.1" "https://${DOMAIN}/" || echo 000)"
  case "$code" in
    000) warn "https://${DOMAIN}/ не відповів локально: перегляньте 'nginx -t', /var/log/nginx/error.log" ;;
    401|403) log "HTTPS через nginx працює (сторінка за паролем, код $code)" ;;
    *) log "HTTPS через nginx працює (код $code)" ;;
  esac
  # той самий домен у кількох конфігах nginx: виграє перший, решта мовчки ігнорується
  dups="$(grep -rlE "server_name[[:space:]]+[^;]*\\b${DOMAIN}\\b" /etc/nginx/sites-enabled/ /etc/nginx/conf.d/ 2>/dev/null | sort -u)"
  if [ "$(printf '%s\n' "$dups" | grep -c .)" -gt 1 ]; then
    warn "Домен ${DOMAIN} описано в кількох конфігах nginx — працює лише перший:"
    printf '%s\n' "$dups" | sed 's/^/     /' >&2
  fi
fi

if [ -n "$DOMAIN" ]; then SITE="https://${DOMAIN}"; CTL="sudo -H -u ${GALENE_USER} galenectl"
else SITE="https://<IP-сервера>:${HTTP_PORT}"; CTL="sudo -H -u ${GALENE_USER} galenectl -insecure"; fi
cat <<EOF

Готово: Galène ($GALENE_REF) працює як сервіс galene.service.
Адреса: ${SITE}
EOF
if [ -n "$ADMIN_PW" ]; then
cat <<EOF

Адміністратор: admin / ${ADMIN_PW}
(збережіть пароль; він також лежить у відкритому вигляді в ${CTL_CFG}, доступ лише для ${GALENE_USER})
EOF
fi
cat <<EOF

Створіть першу кімнату (групу) з оператором і дозволом на запис:
  ${CTL} create-group -group room1
  echo '{"allow-recording": true}' | ${CTL} update-group -group room1 -json
  ${CTL} create-user -group room1 -user host -permissions op
  ${CTL} set-password -group room1 -user host
Кімната відкриється за адресою ${SITE}/group/room1/
Інші параметри: 'galenectl -help' та 'galenectl <команда> -help'.

Запис пишеться на диск сервера: ${GALENE_HOME}/recordings (за документацією Galène, для запису
на диск підходить лише аудіокодек Opus).
Старі оригінали (<група>/converted/) прибираються щодня о 4:17 через ${KEEP_DAYS} днів:
  $CLEAN_CRON (вимкнути: RECORDINGS_KEEP_DAYS=0 ./install-galene.sh)

Логи:       journalctl -u galene -f
Оновлення:  повторно запустіть цей скрипт (data/ і groups/ не змінюються)
EOF
