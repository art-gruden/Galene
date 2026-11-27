# recordings-web: записи дзвінків Galène

Сервіс сканує записи Galène, конвертує їх в OGG (Opus), робить спільний мікс і сонограми, має панель керування кімнатами `/admin` та кнопки старт/стоп запису. Докладніше — у докстрінгу `app.py`.

Файли: `app.py` (сервіс), `galene.py` (адмін-API Galène), `spectrogram.py`, `admin.html`, `requirements.txt`.
Встановлення/оновлення на сервері: `sudo ./install-recordings-web.sh` (після `install-galene.sh`). Налаштування — `/etc/galene-recordings.env`.

Мікс великих дзвінків: доріжки мікшуються групами по `MIX_CHUNK` (16) у проміжні FLAC — це обходить ліміт ОС на довжину аргументів ffmpeg (помилка `Argument list too long: 'nice'` при сотнях файлів в одному дзвінку).

Автентифікація: `/recordings/` і `/recordings/admin` використовують один логін і пароль (`AUTH_USER`/`AUTH_PASSWORD` у `/etc/galene-recordings.env`). Окремий пароль адмінки можливий лише через `ADMIN_WEB_USER`/`ADMIN_WEB_PASSWORD`.

Юніт `galene-recordings.service` має `ProtectHome=read-only`, тому каталог записів Galène (`RECORDINGS_DIR`) додано в `ReadWritePaths` — без цього перенесення оригіналів у `converted/` падає з `[Errno 30] Read-only file system`.

Сторінка дзвінка показує доріжки зі звуком; короткі (менше `SHORT_TRACK_SEC`, 10 с) і файли без звуку (відео чи демонстрація екрана) згорнуті в окремі рядки з лічильниками по учасниках.

`DELETE_MUTE_ORIGINALS=1` (за замовчуванням): після успішної обробки оригінали без звукової доріжки (відео, демонстрація екрана) видаляються замість перенесення в `converted/` — при нестабільному з'єднанні учасника їх бувають тисячі. `DELETE_MUTE_ORIGINALS=0` повертає старе поводження.
