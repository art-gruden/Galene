# Galene: самохостинг групових дзвінків

| Каталог / файл | Що це |
|---|---|
| `install-galene.sh` | встановлення Galène на Ubuntu (збірка, systemd, nginx, Let's Encrypt). Ядро береться з форку [art-gruden/galene_ukr](https://github.com/art-gruden/galene_ukr) з українським інтерфейсом, гілка `master`; англійська версія: `GALENE_REPO=https://github.com/jech/galene GALENE_REF=auto ./install-galene.sh`. Підключає `galene-static/omnika-session.js` — одна активна кімната на браузер (`SINGLE_SESSION=off` вимикає). Камера за замовчуванням вимкнена — на вході працює лише мікрофон (`CAMERA_DEFAULT=on` повертає оригінальну поведінку). Ставить також MediaPipe для розмиття фону (`BACKGROUND_BLUR=0` — без нього) |
| `recordings-web/` | сервіс записів дзвінків і адмін-панель (`install-recordings-web.sh`) |
| `galene-player/` | серверний плеєр із плейлистами та розкладом (`install-galene-player.sh`, `deploy-galene-player.sh`) |
| `livekit-k8s/` | альтернатива: LiveKit у Kubernetes (опис) |
| `package.sh` | збирає `dist/*.zip` для `deploy-galene-player.sh` |
| `galene-loss-check.py` | діагностика втрат звуку: показує, де губляться пакети — у мовця, на сервері чи після нього |

Оригінали записів (`.webm`), які recordings-web уже обробив і переніс у `<група>/converted/`, щодня о 4:17 прибирає
`/etc/cron.d/galene-recordings-cleanup` (його ставить `install-galene.sh`): старші за 14 днів. Змінити або вимкнути:
`RECORDINGS_KEEP_DAYS=30 sudo ./install-galene.sh`, `RECORDINGS_KEEP_DAYS=0 sudo ./install-galene.sh`.
Готові дзвінки в `/var/lib/galene-recordings` і необроблені записи не чіпаються.

## Перевірка втрат звуку

Запускати на сервері **під час дзвінка, коли хтось говорить**. Скрипт нічого не змінює.

```bash
sudo apt install -y tcpdump                               # один раз
cd /home/Galene && git pull
sudo python3 galene-loss-check.py                         # 30 секунд
sudo python3 galene-loss-check.py 60                      # 60 секунд
sudo python3 galene-loss-check.py 60 | tee /root/loss-$(date +%F-%H%M).txt   # і зберегти вивід
```

Як читати висновок — у `TECHNICAL.md`, розділ 10.

## Встановлення

Порядок на сервері: `install-galene.sh` → `recordings-web/install-recordings-web.sh` → `galene-player/install-galene-player.sh`.
Скрипти після копіювання з macOS можуть втратити біт виконання: `chmod +x *.sh */*.sh`.

Усі сторінки (`/`, `/recordings/`, `/recordings/admin`, `/player/`) — українською; службові позначення (HTTP, OGG, Opus, ICE, SSE, RTT) лишаються англійськими.
