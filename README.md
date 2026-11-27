# Galene: самохостинг групових дзвінків

| Каталог / файл | Що це |
|---|---|
| `install-galene.sh` | встановлення Galène на Ubuntu (збірка, systemd, nginx, Let's Encrypt) |
| `recordings-web/` | сервіс записів дзвінків і адмін-панель (`install-recordings-web.sh`) |
| `galene-player/` | серверний плеєр із плейлистами та розкладом (`install-galene-player.sh`, `deploy-galene-player.sh`) |
| `livekit-k8s/` | альтернатива: LiveKit у Kubernetes (опис) |
| `package.sh` | збирає `dist/*.zip` для `deploy-galene-player.sh` |

Порядок на сервері: `install-galene.sh` → `recordings-web/install-recordings-web.sh` → `galene-player/install-galene-player.sh`.
Скрипти після копіювання з macOS можуть втратити біт виконання: `chmod +x *.sh */*.sh`.
