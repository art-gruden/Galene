# LiveKit у Kubernetes: онлайн-дзвінки із записом

Самохостинг LiveKit (SFU) із веб-інтерфейсом LiveKit Meet і записом кімнат у S3-сумісне сховище (UpCloud Object Storage або інше).

## Архітектура

```
Браузер ──wss──▶ Ingress (nginx) ──▶ livekit-server :7880 (signaling)
Браузер ──UDP 7882 / TCP 7881 / TURN 3478, 5349──▶ публічний IP вузла (hostNetwork) ──▶ livekit-server
Браузер ──https──▶ Ingress ──▶ meet (Next.js, basic-auth) ── API кімнат/запису ──▶ livekit-server
livekit-server ◀──Redis──▶ egress (Chrome + ffmpeg) ──▶ S3: <кімната>-<час>.mp4
```

- **livekit-server** — SFU. Працює у `hostNetwork`, бо медіатрафік (UDP) має йти напряму на публічний IP вузла. За документацією UpCloud, Managed Load Balancer підтримує TCP та HTTP(S); підтримки UDP я не знайшов, тому через LB медіа не пускаємо. Через Ingress ходить лише signaling (WebSocket).
- **egress** — запис. Підключається до кімнати як прихований учасник, рендерить її в Chrome, кодує ffmpeg і вивантажує файл у S3.
- **redis** — зв'язок між сервером і Egress (без персистентності).
- **meet** — веб-інтерфейс із кнопкою запису (Settings → Record). Образ збираєте самі (`meet/Dockerfile`), готового офіційного образу немає.

## Що потрібно підготувати

1. **Вузол(и) із публічним IP** у UKS (не private node group) і мітка:
   ```bash
   kubectl label node <ім'я-вузла> livekit/role=media
   ```
   Кількість реплік `livekit-server` = кількість позначених вузлів (один под на вузол). Краще виділити окрему node group під SFU, а Egress тримати на інших вузлах: він сильно навантажує CPU.
2. **Firewall** (якщо у вузлів є файрвол): відкрити **7881/tcp, 7882/udp, 3478/udp**, а для TURN/TLS ще **5349/tcp**. Порт 7880 назовні не потрібен (signaling іде через Ingress).
3. **DNS:** `livekit.example.com` і `meet.example.com` → Ingress (LB); `turn.example.com` (лише для TURN/TLS) → публічні IP вузлів `livekit/role=media`.
4. **cert-manager** з ClusterIssuer (у файлах `letsencrypt-prod`) і **ingress-nginx**.
5. **Бакет S3** + ключі доступу.

## Розгортання

1. Замініть домени у `k8s/base/ingress.yaml` та за потреби назву ClusterIssuer.
2. Зберіть і запушіть образ Meet:
   ```bash
   docker build -t docker.io/artgruden/livekit-meet:1.0.0 meet
   docker push docker.io/artgruden/livekit-meet:1.0.0
   ```
3. Створіть Secret'и (ключі LiveKit генеруються автоматично):
   ```bash
   export LIVEKIT_URL=wss://livekit.example.com
   export S3_ENDPOINT=https://<id>.upcloudobjects.com
   export S3_BUCKET=livekit-recordings S3_REGION=<регіон> S3_ACCESS_KEY=... S3_SECRET_KEY=...
   ./scripts/create-secrets.sh
   ```
4. Застосуйте:
   ```bash
   kubectl apply -k k8s/base               # без TURN/TLS
   kubectl apply -k k8s/overlays/turn-tls  # з TURN/TLS (див. нижче)
   kubectl -n livekit get pods -o wide
   ```
5. Відкрийте `https://meet.example.com`, створіть кімнату, зайдіть із двох пристроїв, увімкніть запис у налаштуваннях. Готовий MP4 з'явиться в бакеті.

## TURN/TLS (опційно)

Для учасників за суворими корпоративними мережами. У `k8s/overlays/turn-tls/` замініть `turn.example.com` у `livekit-tls.yaml` і `certificate.yaml`. Сертифікат для домену, який вказує на вузли (не на Ingress), потребує DNS-01 (або створіть Secret вручну, команда в `certificate.yaml`). LiveKit читає сертифікат при старті, тож після оновлення сертифіката потрібен рестарт: `kubectl -n livekit rollout restart deploy/livekit-server`.

## Важливо знати

- **Версії не зафіксовані.** У `kustomization.yaml` стоїть `latest` для livekit-server та egress: перед продакшеном вкажіть конкретні теги. Маніфести я не міг застосувати на кластері, тому першу перевірку робіть на тестовому розгортанні.
- **Образ Meet не збирався й не тестувався.** `Dockerfile` клонує репозиторій `livekit-examples/meet` і збирає його; якщо збірка впаде, спершу перевірте `MEET_REF` (краще зафіксувати коміт).
- **Авторизація.** Meet без авторизації: будь-хто з URL може створювати кімнати й запускати запис у ваш S3. Тому на Ingress Meet увімкнено basic-auth, що блокує й гостей. Для входу за посиланням приберіть три `auth-*` анотації в `ingress.yaml` (і розумійте ризик) або напишіть свій фронтенд, який видає токени потрібним людям.
- **Оновлення = розрив дзвінків.** Із `hostNetwork` на кожному вузлі один под, тому при оновленні старий под зупиняється першим (`maxSurge: 0`). Сервер на SIGTERM чекає завершення активних кімнат (до 1 години).
- **Egress потребує `SYS_ADMIN`** (sandbox Chrome) і ресурсів: орієнтир ~4 vCPU / 4 ГБ на один композитний запис 1080p. Для кількох паралельних записів збільшуйте `replicas` і ресурси.
- **Egress → сервер.** Egress з'єднується із сервером по `ws://livekit-server:7880`, а медіа — на публічний IP вузла, тож вихідний UDP до 7882 з Egress-пода має бути дозволений.
- **IP вузла може змінитися** при заміні вузла: оновіть A-запис `turn.` (і перевірте файрвол).
- **Redis без пароля**, доступний лише всередині кластера. NetworkPolicy не додано навмисно: для hostNetwork-подів політики по podSelector не спрацьовують, і доступ сервера до Redis зламався б.
- **Запис окремими треками** (замість композиту) і власні вихідні шляхи налаштовуються запитами до Egress API, див. документацію LiveKit Egress.
