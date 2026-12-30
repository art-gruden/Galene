# Galène stack: технічний опис конфігурації

Станом на 1 грудня 2026. Описує те, що лежить у репозиторії `art-gruden/Galene` і що з нього встановлюється на сервер.

---

## 1. Призначення

Самостійно розміщені групові голосові дзвінки з автоматичним записом, веб-доступом до записів і серверним плеєром, який транслює аудіо в кімнату за плейлистом або розкладом.

Три сервіси на одній машині за спільним nginx:

| Адреса | Сервіс | Для кого |
|---|---|---|
| `https://artgruden.duckdns.org/group/<кімната>/` | Galène | учасники дзвінка |
| `https://artgruden.duckdns.org/recordings/` | recordings-web | адміністратори |
| `https://artgruden.duckdns.org/recordings/admin` | адмінпанель кімнат і користувачів | адміністратори |
| `https://artgruden.duckdns.org/player/` | galene-player | адміністратори |
| `https://artgruden.duckdns.org/omnika/<токен>` | публічна сторінка учасників | усі, хто має посилання |

---

## 2. Сервер

| Параметр | Значення |
|---|---|
| Хост | `ubuntu-dma`, Ubuntu 26.04.1 LTS |
| Домен | `artgruden.duckdns.org` |
| Публічний IP | `81.27.102.147` |
| Диск | 30 ГБ (`/dev/vda2`), ext4 |
| Системний час | **UTC** (у журналах час на годину менший за берлінський) |
| Доступ | `ssh -i ~/.ssh/ssh-key-2026-10-15.key root@81.27.102.147` |
| Сторонні сервіси на тій же машині | Docker: `omnikabot-bot`, `enchanted-companions` (бот + Postgres + бекап); у `/opt`: `waldgeist`, `metube` |

Відкриті порти: 80/tcp, 443/tcp (nginx), 1194/tcp+udp (TURN), 30000–60000/udp (медіа).

---

## 3. Репозиторій

`https://github.com/art-gruden/Galene`, на сервері клонований у `/home/Galene`, на Mac — `~/Documents/GitHub/Galene`.

```
Galene/
├── install-galene.sh              встановлення Galène + nginx + TLS + cron очищення
├── package.sh                     збирає dist/*.zip для deploy-galene-player.sh
├── galene-loss-check.py           діагностика втрат звуку (запуск на сервері)
├── README.md
├── recordings-web/
│   ├── app.py                     сервіс записів + адмін-API (FastAPI)
│   ├── galene.py                  клієнт адмін-API Galène (кімнати, користувачі, токени)
│   ├── spectrogram.py             побудова сонограм (ffmpeg → numpy → PNG)
│   ├── admin.html                 сторінка адмінпанелі
│   ├── requirements.txt
│   ├── install-recordings-web.sh
│   └── README.md
├── galene-player/
│   ├── server/                    playerd.py, channel.py, audio.py, galene_ws.py,
│   │                              library.py, scheduler.py, spectrogram.py, settings.py
│   ├── www/                       index.html, app.js, sonogram-view.js, style.css
│   ├── tests/                     інтеграційні тести (потрібні Galène + Chromium)
│   ├── install-galene-player.sh
│   ├── deploy-galene-player.sh    scp + ssh з Mac
│   └── README.md
└── livekit-k8s/README.md          альтернатива на Kubernetes (лише опис)
```

Порядок встановлення на чистій машині: `install-galene.sh` → `recordings-web/install-recordings-web.sh` → `galene-player/install-galene-player.sh`.

Усі сторінки — українською; службові позначення (HTTP, OGG, Opus, ICE, SSE, RTT) англійською.

---

## 4. Galène (ядро)

Збирається з **форку `art-gruden/galene_ukr`, гілка `master`** — там український інтерфейс. Теги `galene-*` у форку успадковані від upstream і вказують на англійську версію, тому за замовчуванням береться `master`, а не тег.

| Параметр | Значення |
|---|---|
| Вихідні коди | `/opt/galene-src` |
| Бінарники й статика | `/home/galene/` (`galene`, `galenectl`, `static/`) |
| Конфігурація груп | `/home/galene/groups/*.json` |
| Дані | `/home/galene/data/` |
| Записи | `/home/galene/recordings/<група>/` |
| systemd | `galene.service`, користувач `galene` |
| Запуск | `galene -udp-range 30000-60000 -insecure -http 127.0.0.1:8443 -turn 81.27.102.147:1194` |
| Адмін-доступ | `/home/galene/.config/galene/galenectl.json` |

TLS завершує nginx, тому Galène працює з `-insecure` на loopback.

Змінні інсталятора: `DOMAIN`, `PUBLIC_IP`, `ACME_EMAIL`, `GALENE_REPO`, `GALENE_REF` (`origin/master` або `auto`), `UDP_RANGE`, `RECORDINGS_KEEP_DAYS`, `CAMERA_DEFAULT`, `SINGLE_SESSION`, `BACKGROUND_BLUR`, `MEDIAPIPE_VER`.

**Камера вимкнена за замовчуванням.** В оригіналі `reflectSettings()` у `static/galene.js` підставляє першу камеру зі списку (`selectOptionDefault`), тому «Підключитися» одразу вмикає мікрофон і камеру. Крок 3a інсталятора міняє цей рядок на `settings.video = ''` — на вході працює лише мікрофон, камеру людина вмикає сама в налаштуваннях (бічна панель → «Камера»). Свідомий вибір не ламається: вибрана камера зберігається в `sessionStorage` до кінця сеансу вкладки, а наступного разу знову стартує вимкненою. Якщо збережена камера зникла (інший пристрій), раніше підставлялася перша наявна — тепер теж «вимк.». Файл відстежується git, тому `git checkout --force` щоразу повертає оригінал, а крок 3a щоразу накладає патч наново; `CAMERA_DEFAULT=on` лишає оригінальну поведінку.

**Одна активна кімната на браузер.** Крок 3c інсталятора кладе `galene-static/omnika-session.js` у `static/` (файл поза git, тому `checkout --force` його не чіпає) і дописує `<script src="/omnika-session.js" defer>` після `galene.js` у `galene.html` (файл відстежується, тому рядок відновлюється щоразу). Скрипт раз на секунду дивиться на `serverConnection.group`; у момент входу в кімнату шле `{type:'claim'}` у `BroadcastChannel('galene-sessions')`, і всі інші вкладки цього браузера, що сидять у кімнаті, виконують те саме, що кнопка «Від'єднатися» (`serverConnection.close()` → закриття сокета і потоків → `stopStream()` гасить камеру й мікрофон), і показують смугу з кнопкою «Повернутися в кімнату». Так само реагують на `{type:'close'}` зі сторінки входу й відповідають на `{type:'ping'}`. Просто відкритий екран входу нікого не виганяє — лише реальний вхід у кімнату. Працює тільки між вкладками одного браузера й одного домену (жодних запитів на сервер), дубль тієї ж кімнати теж витісняється. Вимикається через `SINGLE_SESSION=off`.

**Розмиття фону (MediaPipe).** Клієнт перед показом пункту меню «Розмиття фону» робить `HEAD /third-party/tasks-vision/vision_bundle.mjs`; якщо 404 — пункт просто ховається (звідси 404-и в логах nginx). Інсталятор (крок 3b) кладе `@mediapipe/tasks-vision` (пін `MEDIAPIPE_VER`, типово `0.10.21` — версія, під яку написаний `static/filter.js`; у 1.x API інший) і модель `selfie_segmenter.tflite` у `/opt/galene-src/static/third-party/tasks-vision`. Цей каталог є у `.gitignore` форку, тому `git checkout --force` його не стирає, а крок 4 копіює його разом зі статикою — після оновлення розмиття лишається. Близько 20 МБ, у двох копіях (`/opt/galene-src` і `/home/galene/static`). `BACKGROUND_BLUR=0` — не ставити й видалити. Перезапуск сервісу не потрібен: статика читається з диска при кожному запиті, достатньо перезавантажити сторінку.

Зібрати англійську версію: `GALENE_REPO=https://github.com/jech/galene GALENE_REF=auto sudo ./install-galene.sh`.

### Права й ролі

Galène має іменовані набори прав (`group/description.go`):

| Набір | Права |
|---|---|
| `op` | `op, present, message, caption, token` |
| `present` | `present, message` |
| `message` | `message` |
| `observe` | — |

Право **`record`** (команди `/record` і `/unrecord`) окремим набором не задається:

- оператор отримує його автоматично **лише якщо в кімнати увімкнено `allow-recording`**;
- будь-кому його можна дати явним списком прав — цим користується роль «Учасник із записом», див. розділ 5.

Сервер для `/record` перевіряє тільки наявність `record` у правах клієнта (`rtpconn/webclient.go`), а `diskwriter` галочку `allow-recording` не перевіряє.

### Токени-посилання

`POST /galene-api/v0/.groups/<g>/.tokens/` → токен у заголовку `Location`; посилання має вигляд `https://<домен>/group/<кімната>/?token=<токен>`.

Важливо: у `token/stateful.go` перевірка `if token.Expires == nil || now.After(*token.Expires)` вважає токен **без дати закінчення простроченим**. Тому «безстрокове» посилання реалізоване як дата через 100 років (`FOREVER_DAYS = 36500`).

---

## 5. recordings-web

Сервіс записів дзвінків і адмінпанель кімнат.

| Параметр | Значення |
|---|---|
| Програма | `/opt/galene-recordings/` (venv усередині) |
| Дані | `/var/lib/galene-recordings/sessions/<id дзвінка>/` |
| Налаштування | `/etc/galene-recordings.env` |
| systemd | `galene-recordings.service`, користувач `galene`, `ProtectHome=read-only`, `ReadWritePaths=$DATA_DIR $RECORDINGS_DIR` |
| Порт | `127.0.0.1:8090` |

> `ReadWritePaths` обов'язково має містити `RECORDINGS_DIR`, інакше перенесення оригіналів у `converted/` падає з `[Errno 30] Read-only file system`.

### Змінні

| Змінна | За замовчуванням | Призначення |
|---|---|---|
| `AUTH_USER` / `AUTH_PASSWORD` | `recordings` / — | доступ до `/recordings/` **і** до `/recordings/admin` (єдиний пароль) |
| `ADMIN_WEB_USER` / `ADMIN_WEB_PASSWORD` | не задані | окремий пароль адмінки, якщо потрібен |
| `GALENE_URL` | `http://127.0.0.1:8443` | адреса Galène |
| `GALENE_ADMIN_USER` / `GALENE_ADMIN_PASSWORD` | `admin` / — | адмін-API Galène |
| `GALENE_TLS_VERIFY` | `0` | перевірка TLS при зверненні до Galène |
| `PUBLIC_URL` | з конфіга nginx | базова адреса для посилань |
| `RECORDINGS_DIR` | `/home/galene/recordings` | де Galène пише `.webm` |
| `DATA_DIR` | `/var/lib/galene-recordings` | результати обробки |
| `PORT` / `HOST` | `8090` / `127.0.0.1` | |
| `DISPLAY_TZ` / `SOURCE_TZ` | `Europe/Berlin` / — | пояс показу та пояс імен файлів |
| `SCAN_INTERVAL_SEC` | `60` | період сканування |
| `QUIET_MINUTES` | `5` | скільки файл має «мовчати», щоб вважатися готовим |
| `SESSION_GAP_MINUTES` | `10` | пауза, що розділяє дзвінки |
| `RETRY_MINUTES` | `30` | повтор після помилки |
| `MOVE_CONVERTED` | `1` | переносити оригінали в `converted/` |
| `DELETE_MUTE_ORIGINALS` | `1` | видаляти оригінали без звукової доріжки |
| `MIX_DIRECT` | `200` | до скількох доріжок мікс робиться одним викликом ffmpeg |
| `MIX_CHUNK` | `16` | розмір групи, якщо доріжок більше |
| `MIX_BITRATE` / `PART_BITRATE` | `64k` / `48k` | бітрейти міксу й окремих доріжок |
| `SHORT_TRACK_SEC` | `10` | коротші доріжки ховаються у згортку |
| `SPECTROGRAMS`, `SPEC_HEIGHT`, `SPEC_PX_PER_SEC` | `1`, `44`, `6` | сонограми |
| `FFMPEG`, `FFPROBE`, `FFMPEG_NICE`, `FFMPEG_TIMEOUT_SEC` | `ffmpeg`, `ffprobe`, `15`, `7200` | |
| `MAX_BULK_USERS` | `50` | скільки користувачів створюється одним списком |
| `TOKEN_DAYS` | `0` | строк дії посилань; `0` — без обмеження |
| `PLAYER_PATH` | `/player/` | шлях до плеєра |
| `PUBLIC_TOKEN` | `omnika` | токен публічної сторінки учасників; порожньо — вимкнена |
| `PUBLIC_TITLE` | `Омніка · учні` | заголовок публічної сторінки |
| `PUBLIC_ROOMS` | порожньо | через кому: показувати лише ці кімнати |
| `PUBLIC_PAGE`, `PUBLIC_CACHE_SEC`, `PUBLIC_PAGE_PATH` | `1`, `60`, `/omnika/` | вимикач, кеш списку, адреса для посилання в адмінпанелі |

### Як обробляється дзвінок

1. Сканування `RECORDINGS_DIR` раз на `SCAN_INTERVAL_SEC`.
2. Файли групуються в сеанс: усе, між чим пауза менша за `SESSION_GAP_MINUTES`.
3. Кожен `.webm` → `.ogg` (Opus). Файли без звукових даних пропускаються з попередженням.
4. Мікс усіх доріжок із зсувом за часом входу; до `MIX_DIRECT` доріжок — одним викликом ffmpeg, далі — групами по `MIX_CHUNK` через проміжні OGG 128k.
5. Сонограми для міксу й доріжок.
6. `meta.json` зі статусом `ready` / `processing` / `error`.
7. Оригінали: зі звуком → `<група>/converted/`, без звуку → видаляються.

Сторінка показує доріжки зі звуком; короткі (менше `SHORT_TRACK_SEC`) і файли без звуку згорнуті в окремі рядки з лічильниками по учасниках. Клік по сонограмі перемотує.

### Ролі в адмінпанелі

| Ключ | Назва | Що надсилається Galène |
|---|---|---|
| `op` | Оператор (керує кімнатою, запис) | назва набору `op` |
| `present-record` | Учасник із записом (камера, мікрофон, /record) | явний список `["present","message","record"]` |
| `present` | Учасник (камера, мікрофон) | назва набору `present` |
| `observe` | Глядач (лише перегляд) | назва набору `observe` |

`present-record` — типова роль у формі нової кімнати й у формі додавання користувачів.

### Адмінпанель уміє

- створити кімнату (назва, показувана назва, ліміт учасників, `allow-recording`, публічність) і **одразу список учасників через кому** (до `MAX_BULK_USERS`): кожному користувач, пароль і особисте посилання;
- показати попередження, якщо запис у кімнаті вимкнено;
- додати користувачів у наявну кімнату тим самим списком;
- видати **особисте посилання для входу** (кнопка «Посилання»): вхід під своїм іменем і зі своїми правами без пароля, безстроково;
- змінити пароль, видалити користувача, увімкнути гостьовий доступ (будь-яке ім'я, з паролем або без);
- старт/стоп запису в кімнаті з головної сторінки (службовий користувач `_recorder`).

### HTTP API

Basic-авторизація; для не-GET потрібен заголовок `X-Requested-With: recordings-ui`.

```
GET    /                                    сторінка записів
GET    /admin                               адмінпанель
GET    /healthz
GET    /api/sessions                        список дзвінків
DELETE /api/sessions/{sid}
GET    /files/{sid}/{fname}                 аудіо та сонограми
GET    /api/rooms                           кімнати + стан запису
POST   /api/rooms/{name}/record             старт запису
POST   /api/rooms/{name}/unrecord           стоп запису
GET    /api/admin/rooms                     кімнати, користувачі, ролі, maxUsers, tokenDays
POST   /api/admin/rooms                     створити кімнату
PATCH  /api/admin/rooms/{name}              змінити кімнату
DELETE /api/admin/rooms/{name}
POST   /api/admin/rooms/{name}/users        створити кількох користувачів списком
PUT    /api/admin/rooms/{name}/users/{user} роль і пароль
POST   /api/admin/rooms/{name}/users/{user}/link   посилання для входу
DELETE /api/admin/rooms/{name}/users/{user}
PUT    /api/admin/rooms/{name}/wildcard     гостьовий доступ
DELETE /api/admin/rooms/{name}/wildcard
```

---

### Публічна сторінка учасників (`/omnika/`)

Окрема сторінка без пароля браузера: доступ дає постійний токен у посиланні. Файл `public.html`, ендпоїнти сервісу — `/u/`, `/u/{токен}`, `/u/api/rooms`, `/u/api/users?room=`, `/u/api/me?user=`.

- `/u/{токен}` і `/u/?t={токен}` віддають сторінку одразу (200) і додатково кладуть токен у cookie `omnika_access` (400 днів, HttpOnly, SameSite=Lax), завдяки якому працює коротка адреса `/u/` (`/omnika/`). Клієнтський JS бере токен із власної адреси (останній сегмент шляху або `?t=`) і додає `?t=` до кожного запиту до `/u/api/*`, тому cookie не обов'язкове. Без cookie й без токена — 403 зі сторінкою-поясненням, паузою 0,4 с (гальмує перебір) і рядком `публічна сторінка: відмова (…)` в журналі.
- Раніше `/u/{токен}` робив 303 на `./`, щоб прибрати токен з адресного рядка. Це ламалося в браузерах, які не зберігають cookie (вбудовані браузери застосунків, інкогніто): у логах це видно як 303 на `/omnika/<токен>` і відразу 403 на `/omnika/`. Редирект прибрано.
- Сторінка: блок вибору (кімната → учасник) і блок із кімнатами цього учасника, у кожної кнопка «Увійти».
- Вибір зберігається в `localStorage` (`omnika.pick`: `{fp, user, room, ts, auto}`) разом із відбитком браузера (SHA-256 від UA, мови, розміру екрана, поясу, кількості ядер); при збігу відбитка сторінка одразу показує кімнати, інакше просить вибрати знову. Кнопка «Це не я / змінити користувача» повертає пошук і підставляє в нього минулу кімнату з уже завантаженим списком учасників.
- **Повернення в останню кімнату.** `room` оновлюється при виборі й при кожному натисканні «Увійти». Ця кімната виноситься в банер над списком (і зі списку прибирається), у банері — кнопка «Увійти», перехід у тій самій вкладці. Автоматичного переходу за таймером немає (був, прибрано на прохання: сторінка не повинна кудись вести сама).
- **Фонові кімнати.** Сторінка шле в `BroadcastChannel('galene-sessions')` повідомлення `{type:'ping'}` і 800 мс збирає `pong` від вкладок, які реально сидять у кімнаті. Якщо такі є — попереджувальна смуга з переліком кімнат і кнопкою «Від'єднати їх» (`{type:'close'}`), після чого повторний `ping` перевіряє результат.
- Посилання входу — токени Galène з **реальними правами** користувача в кімнаті (включно з `record`). Створюються один раз і лежать у `DATA_DIR/public_links.json` (`{"<кімната>\0<користувач>": {perms, url, token, expires}}`); якщо права змінилися — токен перевипускається.
- Список кімнат і учасників кешується на `PUBLIC_CACHE_SEC` (60 с), бо сторінку можуть відкрити багато людей одночасно. Службовий `_recorder` і кімнати без учасників у список не потрапляють.
- Хто має токен, бачить усі кімнати, їхніх учасників і може увійти під будь-ким. Це сторінка для спільноти, а не захист облікових записів; «відкликати» її можна зміною `PUBLIC_TOKEN`.

---

## 6. galene-player

Серверний плеєр: заходить у кімнату як учасник «Плеєр» і транслює аудіо. Сторінка лише керує, тож браузер можна закрити.

```
браузер ──HTTPS── nginx /player/ ──► galene-player (127.0.0.1:8100)
                                        │ бібліотека + сонограми, плейлисти, розклад
                                        │ ffmpeg → Opus → WebRTC (aiortc)
                                        ▼
                                  Galène (учасник «Плеєр») → слухачі
```

| Параметр | Значення |
|---|---|
| Програма | `/opt/galene-player/` (venv, `server/`, `www/`) |
| Дані | `/var/lib/galene-player/library/<id>/` (`orig.<ext>`, `meta.json`, `spec.png`), `state.json` |
| Налаштування | `/etc/galene-player.env` |
| systemd | `galene-player.service`, `Restart=always`, `ProtectSystem=strict`, `ReadWritePaths=$DATA_DIR` |
| Порт | `127.0.0.1:8100` |
| Версія | `2.0.0` |

### Змінні

| Змінна | За замовчуванням |
|---|---|
| `AUTH_USER` / `AUTH_PASSWORD` | синхронізуються з `/etc/galene-recordings.env` при кожному запуску інсталятора |
| `GALENE_URL` | `http://127.0.0.1:8443` |
| `GALENE_ADMIN_USER` / `GALENE_ADMIN_PASSWORD` | `admin` / — |
| `PUBLIC_URL`, `RECORDINGS_URL`, `RECORDINGS_USER`, `RECORDINGS_PASSWORD` | з конфіга та env recordings-web |
| `DATA_DIR`, `WWW_DIR`, `HOST`, `PORT` | `/var/lib/galene-player`, `…/www`, `127.0.0.1`, `8100` |
| `DISPLAY_TZ` | `Europe/Berlin` |
| `MAX_UPLOAD_MB` | `4096` |
| `OPUS_BITRATE` | `96000` |
| `PLAYER_ICE` | `none` для Galène на loopback, інакше `auto` |
| `SPEC_HEIGHT` / `SPEC_MAX_WIDTH` | `96` / `14000` |
| `SCHEDULE_GRACE_SEC` | `120` |
| `IDLE_UNPUBLISH_SEC` / `IDLE_LEAVE_SEC` / `PAUSE_KEEP_SEC` | `5` / `60` / `900` |
| `RESUME_SEC` | `180` |
| `RECORDINGS_PATH` | `/recordings/` (шлях для посилань у шапці) |

### Можливості

- **Канали**: один канал на кімнату, свій плейлист, гучність і стан. У списку вгорі видно і канали, і решту кімнат Galène — вибір кімнати одразу створює канал. Канали повністю незалежні: кілька адміністраторів можуть одночасно вести ефір у різних кімнатах (перевірено на трьох), кожен зі своїм плейлистом, позицією й гучністю.
- **Бібліотека по кімнатах**: кожен файл належить кімнаті, у якій його завантажили, і видно його лише там. Файл без кімнати — «спільний», видно в усіх кімнатах; кнопка «⇄» у рядку перемикає файл між «тільки ця кімната» і «спільний». У заголовку видно, скільки файлів лежить в інших кімнатах. Завантаження (перетягування), імпорт за URL та імпорт записів дзвінків із recordings-web прив'язуються до вибраної кімнати. Сонограма будується один раз у фоні. Файли, завантажені до оновлення, залишаються спільними.
- **Перехресні посилання**: у шапці кожної зі сторінок (записи, адмінпанель, плеєр) — посилання на дві інші.
- **Плейлист**: початок/кінець фрагмента, повтор позиції й плейлиста, гучність 0–200 %, перемотування кліком по сонограмі.
- **Розклад**: кімната, записи, час, повтор (раз / щодня / за днями тижня), поведінка, якщо в кімнаті вже грає (пропустити чи перервати). Пропущені під час простою довше `SCHEDULE_GRACE_SEC` не виконуються заднім числом.
- **Якість зв'язку**: таблиця по кожному учаснику з `/galene-api/v0/.stats` — «до учасника» (RTT, втрати, бітрейт) і «від учасника». Жовтий від 1 % втрат або 200 мс, червоний від 5 % або 400 мс. Оновлення раз на 5 с.
- **Журнал** подій в окремому полі з кнопками «Копіювати» і «Очистити».
- Після перезапуску сервісу ефір, що йшов, продовжується сам (у межах `RESUME_SEC`).

### HTTP API

Basic-авторизація; для не-GET потрібен `X-Requested-With: player-ui`.

```
GET    /api/state                      повний стан
GET    /api/events                     SSE (info, state, library, schedules, logs)
GET    /api/rooms                      {rooms, error, admin}
GET    /api/quality/{room}             якість зв'язку учасників
POST   /api/channels                   створити канал
DELETE /api/channels/{room}
PUT    /api/playlist/{room}            замінити плейлист
POST   /api/playlist/{room}/append     додати (атомарно)
POST   /api/cmd/{room}                 play pause stop seek next prev volume loop leave
GET    /api/library                    список (?room= — файли кімнати та спільні)
POST   /api/library                    завантаження (?name=&room=)
POST   /api/library/import             {url|recording, name, room}
GET    /api/recordings                 записи з recordings-web
PATCH  /api/library/{id}               перейменувати
POST   /api/library/{id}/room          {room} — закріпити за кімнатою ("" = спільний)
DELETE /api/library/{id}
GET    /api/library/{id}/spec.png
GET    /api/library/{id}/audio
GET    /api/schedules
POST   /api/schedules
PUT    /api/schedules/{id}
DELETE /api/schedules/{id}
POST   /api/schedules/{id}/run
```

### Як плеєр входить у кімнату

Якщо є `GALENE_ADMIN_PASSWORD` — створює собі токен через адмін-API. Інакше потрібні логін і пароль учасника кімнати, задані в налаштуваннях каналу. Протокол: WebSocket, handshake → join → offer/answer/ICE, публікація доріжки з міткою `video` у режимі `sendonly`.

---

## 7. nginx

Конфіг сайту: `/etc/nginx/sites-available/galene`, підключені розділи: `include /etc/nginx/snippets/galene-*.conf;` всередині блоку `server { listen 443 ssl; }`.

| Шлях | Куди |
|---|---|
| `/` | Galène, `127.0.0.1:8443` |
| `/recordings/` | recordings-web, `127.0.0.1:8090` |
| `/player/` | galene-player, `127.0.0.1:8100`, `proxy_buffering off`, `proxy_request_buffering off`, `client_max_body_size 4096m`, таймаути 3600 с |
| `/omnika/` | та сама recordings-web, але `proxy_pass …:8090/u/` — публічна сторінка учасників без Basic Auth |

Сертифікат — Let's Encrypt через certbot.

**Відоме попередження:** `conflicting server name "artgruden.duckdns.org"` — домен описано більш ніж в одному конфігу, nginx використовує перший. Інсталятор тепер сам друкує список файлів. Знайти: `grep -rlE 'server_name[[:space:]]+[^;]*artgruden\.duckdns\.org' /etc/nginx/sites-enabled/ /etc/nginx/conf.d/`.

---

## 8. Прибирання старих записів

`install-galene.sh` ставить:

- `/usr/local/sbin/galene-recordings-cleanup` — видаляє `.webm`/`.mkv` у `<група>/converted/`, старші за `RECORDINGS_KEEP_DAYS` (типово 14) днів;
- `/etc/cron.d/galene-recordings-cleanup` — щодня о 4:17 від root.

Не чіпає готові дзвінки в `/var/lib/galene-recordings` і необроблені записи в `<група>/`. Звіт: `journalctl -t galene-cleanup`. Вимкнути: `RECORDINGS_KEEP_DAYS=0 sudo ./install-galene.sh`. Вручну: `sudo galene-recordings-cleanup /home/galene/recordings 30`.

---

## 9. Оновлення

```bash
cd /home/Galene && git pull
sudo ./install-galene.sh                              # лише коли треба перезібрати ядро
cd recordings-web && sudo ./install-recordings-web.sh
cd ../galene-player && sudo ./install-galene-player.sh
```

Або з Mac архівом: `./package.sh && cd galene-player && ./deploy-galene-player.sh ../dist/galene-player.zip`.

Повторний запуск інсталяторів = оновлення: дані, бібліотека, плейлисти, розклад і вручну дописані змінні в env зберігаються. Після оновлення — Ctrl+Shift+R у браузері.

---

## 10. Діагностика

```bash
systemctl status galene galene-recordings galene-player
journalctl -u galene-recordings -f
journalctl -u galene-player -f
journalctl -t galene-cleanup -n 20

grep -H '"status"' /var/lib/galene-recordings/sessions/*/meta.json   # стан дзвінків
ls /home/galene/recordings/*/                                        # необроблені
df -h /                                                              # місце

nginx -t && grep -rl artgruden /etc/nginx/sites-enabled/ /etc/nginx/conf.d/
grep -E '^AUTH_|^GALENE_ADMIN' /etc/galene-recordings.env /etc/galene-player.env
```

Дзвінок зі статусом `error` повторюється через `RETRY_MINUTES`; щоб швидше — видалити його `meta.json` і перезапустити сервіс.

### Втрати звуку

```bash
sudo apt install -y tcpdump                               # один раз
cd /home/Galene
sudo python3 galene-loss-check.py 60                      # під час дзвінка, коли хтось говорить
sudo python3 galene-loss-check.py 60 --iface eth0         # якщо інтерфейс визначився неправильно
```

Скрипт порівнює пакети на вході й виході сервера з тим, що отримують слухачі (`/galene-api/v0/.stats`), і читає лічильники CPU та UDP. Нічого не змінює; пише лише заголовки пакетів у тимчасовий файл і видаляє його. Адмін-доступ бере з `/etc/galene-recordings.env`. У виводі є IP-адреси мовців.

| Висновок | Що означає | Що робити |
|---|---|---|
| `ДЖЕРЕЛО` | звук мовця приходить уже з втратами | перевірити його Wi-Fi, VPN |
| `СЕРВЕР` | на вході ціле, на виході пропуски | CPU, Galène; `steal` понад 3 % — писати в UpCloud |
| `ПІСЛЯ СЕРВЕРА` | сервер відправив усе, до слухачів не дійшло | `iperf3` з двох різних мереж, потім тікет в UpCloud |

Перевірка мережі без Galène (тимчасово відкрити 5201/tcp+udp):

```bash
iperf3 -s                                                  # на сервері
iperf3 -c 81.27.102.147 -u -b 1600k -l 160 -t 60 -R        # на Mac
```

---

## 11. Відомі особливості й граблі

1. **Час сервера — UTC.** У журналах час на годину менший за берлінський. У самих сервісах показ за `DISPLAY_TZ`.
2. **Galène не приймає пароль із URL.** Посилання для входу — це токени; пароль лишається для звичайної форми.
3. **Токен без дати закінчення вважається простроченим.** «Безстроково» = дата через 100 років.
4. **`record` для оператора залежить від `allow-recording`.** Без галочки `/record` відповідає «Вам не дозволено записувати». Явне право `record` (роль «Учасник із записом») працює незалежно.
5. **`ProtectHome=read-only`** у юніті recordings-web: каталог записів обов'язково має бути в `ReadWritePaths`.
6. **Ліміт довжини аргументів ffmpeg.** Мікс із понад ~400 доріжок одним викликом падав з `Argument list too long`; тепер групами.
7. **Порожні відеофайли.** Учасник із нестабільним зв'язком породжує тисячі коротких файлів без звуку (одного разу 1838 із 1929). Вони пропускаються й видаляються. Радикально прибрати відео: `echo '{"codecs": ["opus"]}' | sudo -H -u galene galenectl update-group -group room1 -json`.
8. **`unattended-upgrades` тримає блокування dpkg.** Інсталятори чекають до 10 хвилин (`DPkg::Lock::Timeout=600`).
9. **Дублікат `server_name` у nginx** — див. розділ 7.
10. **Місце на диску.** Оригінали `.webm` у `converted/` важать у кілька разів більше за готові OGG.

---

## 12. Що змінювалося (хронологія правок)

| Правка | Де |
|---|---|
| Мікс великих дзвінків групами замість одного виклику ffmpeg | `recordings-web/app.py` |
| Пропуск файлів без звукових даних замість падіння обробки | `recordings-web/app.py` |
| Прямий мікс до `MIX_DIRECT` доріжок, проміжні файли OGG замість FLAC | `recordings-web/app.py` |
| Видалення відеофайлів без звуку (`DELETE_MUTE_ORIGINALS`) | `recordings-web/app.py` |
| Згортання коротких і беззвучних доріжок на сторінці | `recordings-web/app.py` |
| Публічна сторінка учасників `/omnika/` з постійним токеном, пам'яттю за відбитком браузера й особистими посиланнями | `public.html`, `app.py`, `galene.py`, `admin.html`, `install-recordings-web.sh` |
| Єдиний пароль для `/recordings/`, `/recordings/admin` і `/player/` | `app.py`, обидва інсталятори |
| Збереження вручну дописаних змінних env при оновленні; адмін-доступ Galène із `galenectl.json` | `install-recordings-web.sh` |
| `ReadWritePaths` із каталогом записів | `install-recordings-web.sh` |
| Масове створення користувачів списком | `app.py`, `admin.html` |
| Особисті посилання для входу (токени), безстрокові | `galene.py`, `app.py`, `admin.html` |
| Роль «Учасник із записом» і типовий вибір цієї ролі | `galene.py`, `admin.html` |
| Переклад усіх сторінок і повідомлень українською | усі компоненти |
| Ядро з форку `galene_ukr`, перемикання наявного клону на новий origin | `install-galene.sh` |
| Очікування блокування dpkg, перевірка 401/403 як відповіді, пошук дублікатів `server_name` | усі інсталятори |
| cron прибирання оригіналів | `install-galene.sh` |
| Список усіх кімнат у плеєрі й створення каналу вибором кімнати | `galene-player/www` |
| Моніторинг якості зв'язку учасників | `playerd.py`, `galene_ws.py`, `channel.py`, `www` |
| Журнал плеєра в окремому полі | `galene-player/www` |
| Скрипт діагностики втрат звуку | `galene-loss-check.py` |

---

## 13. Що не перевірено

- Збірка форку `galene_ukr` безпосередньо на сервері (локально перевірено лише логіку перемикання origin на тестових репозиторіях).
- Таблиця якості зв'язку на реальних учасниках (перевірено на підробленому адмін-API Galène).
- `galene-loss-check.py`: перевірено на штучному трафіку з відомими втратами, не на живому дзвінку.
- Посилання-токени на живій Galène (перевірено на підробленому API; формат узгоджено з вихідними кодами).
- Тести `galene-player/tests/` потребують справжньої Galène і Chromium; на сервері не запускалися.
- Публічна сторінка `/omnika/`: перевірена на підробленому адмін-API Galène (вибір кімнати й учасника, пам'ять за відбитком браузера, видача посилань, робота за префіксом `/omnika/`), але не на живій Galène.
