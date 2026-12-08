#!/usr/bin/env python3
"""Сервіс записів Galène.

Що робить:
  1. Раз на SCAN_INTERVAL_SEC переглядає каталог записів Galène
     (<RECORDINGS_DIR>/<група>/ГГГГ-ММ-ДДTГГ:ХХ:СС.ммм-<ім'я>.webm|mkv).
  2. Групує файли в дзвінки: файли однієї групи, що перетинаються в часі (розрив між ними
     не більший за SESSION_GAP_MINUTES), належать одному дзвінку.
  3. Коли в дзвінка не було змін QUIET_MINUTES хвилин, вважає його завершеним і робить:
       - OGG (Opus) кожного учасника, що мав звук;
       - спільний OGG: змікшований звук усіх учасників із урахуванням часу входу.
  4. Після успішної конвертації переносить оригінали в <група>/converted/.
  5. Віддає веб-сторінку-таблицю: дата й час дзвінка | група | загальний запис | записи учасників,
     а над нею кнопки «Старт запису / Стоп запису» для кожної кімнати.
     Сторінка /admin: створення кімнат і користувачів (через адмін-API Galène).
     Доступ за HTTP Basic: AUTH_USER/AUTH_PASSWORD (записи й адмінка: єдиний пароль; окремий для адмінки — лише якщо задано ADMIN_WEB_USER/ADMIN_WEB_PASSWORD).
     Відео в OGG не потрапляє.

Запуск:  python app.py          (веб-сервіс + фоновий сканер)
         python app.py --once   (один цикл сканування й конвертації, без веб-сервера)
"""

import glob
import hashlib
import html
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I не додає теку скрипта сам

# ---------------------------------------------------------------------------
# Налаштування (змінні середовища)
# ---------------------------------------------------------------------------
RECORDINGS_DIR = Path(os.environ.get("RECORDINGS_DIR", "/home/galene/recordings"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/var/lib/galene-recordings"))
SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL_SEC", "60"))
QUIET_SEC = int(float(os.environ.get("QUIET_MINUTES", "5")) * 60)
SESSION_GAP_SEC = int(float(os.environ.get("SESSION_GAP_MINUTES", "10")) * 60)
RETRY_SEC = int(os.environ.get("RETRY_MINUTES", "30")) * 60
DISPLAY_TZ = ZoneInfo(os.environ.get("DISPLAY_TZ", "Europe/Berlin"))
# Де лежить веб-клієнт galene-player (шлях на цьому ж домені або повний URL): посилання в адмінпанелі
# та посилання автоматичного входу. Неприпустиме значення замінюється значенням за замовчуванням.
PLAYER_PATH = os.environ.get("PLAYER_PATH", "/player/").strip()
if not re.fullmatch(r"(/[^\s\"'<>\\]*|https?://[^\s\"'<>\\]+)", PLAYER_PATH):
    PLAYER_PATH = "/player/"
SOURCE_TZ = os.environ.get("SOURCE_TZ", "")        # пояс, у якому Galène пише імена файлів; порожньо = локальний
AUTH_USER = os.environ.get("AUTH_USER", "recordings")
AUTH_PASSWORD = os.environ.get("AUTH_PASSWORD", "")
# Єдиний пароль: якщо ADMIN_WEB_* не задані, адмінка використовує AUTH_USER/AUTH_PASSWORD
ADMIN_WEB_USER = os.environ.get("ADMIN_WEB_USER") or AUTH_USER
ADMIN_WEB_PASSWORD = os.environ.get("ADMIN_WEB_PASSWORD") or AUTH_PASSWORD
# Публічна сторінка для учасників: вибір кімнати й користувача, далі — особисті посилання на кімнати.
# Доступ не за паролем браузера, а за постійним токеном у посиланні (?t=... або /u/<токен>).
PUBLIC_PAGE = os.environ.get("PUBLIC_PAGE", "1") != "0"
PUBLIC_TOKEN = os.environ.get("PUBLIC_TOKEN", "omnika").strip()
if PUBLIC_TOKEN and not re.fullmatch(r"[A-Za-z0-9_-]{3,64}", PUBLIC_TOKEN):
    PUBLIC_TOKEN = ""   # токен має бути придатний для адреси й достатньо довгий
PUBLIC_TITLE = os.environ.get("PUBLIC_TITLE", "Омніка · учні").strip() or "Омніка · учні"
PUBLIC_COOKIE = "omnika_access"
# Коротка адреса публічної сторінки (її робить nginx: /omnika/ → сервіс /u/) — для посилання в адмінпанелі
PUBLIC_PAGE_PATH = os.environ.get("PUBLIC_PAGE_PATH", "/omnika/").strip()
if not re.fullmatch(r"/[^\s\"'<>\\]*", PUBLIC_PAGE_PATH):
    PUBLIC_PAGE_PATH = "/omnika/"
PUBLIC_CACHE_SEC = int(os.environ.get("PUBLIC_CACHE_SEC", "60"))   # кеш списку кімнат і учасників
# Які кімнати показувати на публічній сторінці; порожньо — усі
PUBLIC_ROOMS = [x.strip() for x in os.environ.get("PUBLIC_ROOMS", "").split(",") if x.strip()]
MOVE_CONVERTED = os.environ.get("MOVE_CONVERTED", "1") != "0"
# Відеофайли без звуку (камера, демонстрація екрана) нам не потрібні: їх можна видаляти замість перенесення
DELETE_MUTE = os.environ.get("DELETE_MUTE_ORIGINALS", "1") != "0"
CONVERTED_DIRNAME = "converted"
ACTIVE_SEC = int(os.environ.get("ACTIVE_SEC", "30"))   # файл змінювався менше N с тому → «йде запис»
SPEC_ENABLED = os.environ.get("SPECTROGRAMS", "1") != "0"
SPEC_PX_PER_SEC = float(os.environ.get("SPEC_PX_PER_SEC", "6"))   # щільність картинки, пікселів на секунду звуку
SPEC_HEIGHT = int(os.environ.get("SPEC_HEIGHT", "44"))
MAX_BULK_USERS = max(1, int(os.environ.get("MAX_BULK_USERS", "50")))   # скільки користувачів можна створити одним списком
SHORT_TRACK_SEC = float(os.environ.get("SHORT_TRACK_SEC", "10"))   # коротші доріжки ховаються у згортку на сторінці
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8090"))
MIX_BITRATE = os.environ.get("MIX_BITRATE", "64k")
MIX_DIRECT = max(2, int(os.environ.get("MIX_DIRECT", "200")))   # до стількох доріжок мікшуємо одним викликом ffmpeg (без проміжних файлів)
MIX_CHUNK = max(2, int(os.environ.get("MIX_CHUNK", "16")))      # якщо доріжок більше: спершу групами по стільки
PART_BITRATE = os.environ.get("PART_BITRATE", "48k")  # лише якщо copy у OGG не вдався
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
FFMPEG_NICE = int(os.environ.get("FFMPEG_NICE", "15"))
FFMPEG_TIMEOUT = int(os.environ.get("FFMPEG_TIMEOUT_SEC", "7200"))

SESSIONS_DIR = DATA_DIR / "sessions"
NAME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3})(?:-(.+?))?(?:-(\d{2}))?\.(webm|mkv)$"
)
SAFE_RE = re.compile(r"^[A-Za-z0-9._-]+$")

log = logging.getLogger("recordings")
STATE = {"last_scan": 0.0}
SCAN_LOCK = threading.Lock()   # сканер і видалення дзвінків не працюють одночасно


# ---------------------------------------------------------------------------
# Пошук файлів і групування в дзвінки
# ---------------------------------------------------------------------------
@dataclass
class Rec:
    path: Path
    group: str
    name: str
    participant: str
    start: float
    mtime: float
    mtime_ns: int
    size: int

    @property
    def end(self) -> float:
        return max(self.mtime, self.start)


@dataclass
class Session:
    id: str
    group: str
    recs: list
    start: float
    end: float
    signature: str


def parse_start(ts: str) -> float:
    dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%f")
    if SOURCE_TZ:
        return dt.replace(tzinfo=ZoneInfo(SOURCE_TZ)).timestamp()
    return dt.astimezone().timestamp()  # наївний час трактується як локальний час сервера


def ascii_slug(s: str, default: str = "x", limit: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9.-]+", "_", s).strip("._-")
    return s[:limit] or default


def discover() -> list[Rec]:
    recs: list[Rec] = []
    if not RECORDINGS_DIR.is_dir():
        return recs
    for dirpath, dirs, files in os.walk(RECORDINGS_DIR):
        dirs[:] = [d for d in dirs if d != CONVERTED_DIRNAME]
        rel = os.path.relpath(dirpath, RECORDINGS_DIR)
        if rel == ".":
            continue
        for fn in files:
            m = NAME_RE.match(fn)
            if not m:
                continue
            p = Path(dirpath) / fn
            try:
                st = p.stat()
                start = parse_start(m.group(1))
            except (OSError, ValueError):
                continue
            if st.st_size == 0:
                continue
            recs.append(Rec(p, rel.replace(os.sep, "/"), fn, m.group(2) or "(без імені)",
                            start, st.st_mtime, st.st_mtime_ns, st.st_size))
    return recs


def sessionize(recs: list[Rec]) -> list[Session]:
    by_group: dict[str, list[Rec]] = {}
    for r in recs:
        by_group.setdefault(r.group, []).append(r)
    sessions: list[Session] = []

    def close(group: str, cur: list[Rec]) -> None:
        cur.sort(key=lambda r: (r.start, r.name))
        start = min(r.start for r in cur)
        sig = hashlib.sha1(
            "|".join(f"{r.name}:{r.size}:{r.mtime_ns}" for r in cur).encode()
        ).hexdigest()
        sid = f"{ascii_slug(group, 'group')}_{datetime.fromtimestamp(start, timezone.utc):%Y%m%dT%H%M%S}"
        sessions.append(Session(sid, group, cur, start, max(r.end for r in cur), sig))

    for group, items in by_group.items():
        items.sort(key=lambda r: r.start)
        cur: list[Rec] = []
        cur_end = 0.0
        for r in items:
            if cur and r.start > cur_end + SESSION_GAP_SEC:
                close(group, cur)
                cur, cur_end = [], 0.0
            cur.append(r)
            cur_end = max(cur_end, r.end)
        if cur:
            close(group, cur)
    return sessions


# ---------------------------------------------------------------------------
# Метадані дзвінків (JSON-файли, без БД)
# ---------------------------------------------------------------------------
def meta_path(sid: str) -> Path:
    return SESSIONS_DIR / sid / "meta.json"


def read_meta(sid: str) -> dict | None:
    try:
        return json.loads(meta_path(sid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_meta(sid: str, meta: dict) -> None:
    p = meta_path(sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def all_metas() -> list[dict]:
    out = []
    if SESSIONS_DIR.is_dir():
        for d in SESSIONS_DIR.iterdir():
            m = read_meta(d.name)
            if m:
                out.append(m)
    return out


# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------
def run(cmd: list[str]) -> tuple[int, str]:
    if shutil.which("nice"):
        cmd = ["nice", "-n", str(FFMPEG_NICE)] + cmd
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, timeout=FFMPEG_TIMEOUT)
    return p.returncode, (p.stderr or "").strip()


def has_audio(src: Path) -> bool:
    p = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=codec_name", "-of", "csv=p=0", str(src)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=300)
    return p.returncode == 0 and bool(p.stdout.strip())


def duration_of(path: Path) -> float:
    p = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=300)
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def make_spectrogram(src: Path, dst: Path, duration: float) -> bool:
    """PNG-сонограма 80 Гц–8 кГц (див. spectrogram.py). Ширина ∝ тривалості, тож на сторінці
    картинки різних файлів накладаються на спільну часову шкалу дзвінка."""
    import spectrogram  # numpy потрібен лише для цієї функції

    width = int(min(max(duration * SPEC_PX_PER_SEC, 40), 3000))
    ok = spectrogram.make_spectrogram(src, dst, duration, width, SPEC_HEIGHT, ffmpeg=FFMPEG)
    if not ok:
        log.warning("сонограма %s: не вдалося побудувати", src.name)
    return ok


def to_ogg(src: Path, dst: Path) -> None:
    """Звукова доріжка → OGG. Спершу без перекодування (Opus уже є), інакше перекодуємо."""
    part = dst.with_name(dst.name + ".part")
    base = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src), "-map", "0:a:0", "-vn"]
    rc, err = run(base + ["-c:a", "copy", "-f", "ogg", str(part)])
    if rc != 0 or not part.exists() or part.stat().st_size == 0:
        part.unlink(missing_ok=True)
        rc, err = run(base + ["-c:a", "libopus", "-b:a", PART_BITRATE,
                              "-ar", "48000", "-ac", "1", "-f", "ogg", str(part)])
        if rc != 0:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"ffmpeg: {err[-300:]}")
    os.replace(part, dst)


def _mix_once(inputs: list[tuple[Path, int]], dst: Path, codec: list[str], label: str) -> None:
    """Один виклик ffmpeg: мікс <= MIX_CHUNK входів, кожен зсувається на свій час входу (мс)."""
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-threads", "1"]
    chains = []
    for i, (path, off_ms) in enumerate(inputs):
        cmd += ["-i", str(path)]
        ch = (f"[{i}:a:0]aresample=osr=48000:async=1:first_pts=0,"
              f"aformat=channel_layouts=mono")
        if off_ms > 0:
            ch += f",adelay={off_ms}:all=1"
        chains.append(ch + f"[a{i}]")
    n = len(inputs)
    if n == 1:
        graph = chains[0].replace("[a0]", "[mix]")
    else:
        labels = "".join(f"[a{i}]" for i in range(n))
        graph = (";".join(chains) +
                 f";{labels}amix=inputs={n}:duration=longest:dropout_transition=0:normalize=0,"
                 f"alimiter=limit=0.95[mix]")
    cmd += ["-filter_complex", graph, "-map", "[mix]"] + codec + ["-ac", "1", str(dst)]
    rc, err = run(cmd)
    if rc != 0:
        dst.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg {label}: {err[-300:]}")


def mix_ogg(inputs: list[tuple[Path, int]], dst: Path) -> None:
    """Мікс звуку учасників: кожен вхід зсувається на свій час входу (мс від початку дзвінка).

    Усі входи в один виклик ffmpeg не вкладаються: при сотнях файлів (учасники, що багато разів
    перезаходили) команда перевищує ліміт ОС на довжину аргументів (OSError E2BIG). Тому
    входи (якщо їх понад MIX_DIRECT) мікшуються групами по MIX_CHUNK у проміжні OGG 128k (вони в ~3 рази
    менші за FLAC, дисковий простір на сервері обмежений), потім групи — між собою.
    """
    part = dst.with_name(dst.name + ".part")
    tmp = dst.with_name(dst.name + ".mix")
    level = sorted(inputs, key=lambda x: x[1])      # групи близькі в часі
    try:
        if len(level) > MIX_DIRECT:
            tmp.mkdir(exist_ok=True)
            stage = 0
            while len(level) > MIX_DIRECT:
                nxt: list[tuple[Path, int]] = []
                for k in range(0, len(level), MIX_CHUNK):
                    grp = level[k:k + MIX_CHUNK]
                    if len(grp) == 1:
                        nxt.append(grp[0])
                        continue
                    base = grp[0][1]                    # група мікшується від власного початку, зсув додається на наступному рівні
                    out = tmp / f"s{stage}_{k // MIX_CHUNK:04d}.ogg"
                    _mix_once([(pp, off - base) for pp, off in grp], out,
                              ["-c:a", "libopus", "-b:a", "128k", "-f", "ogg"], "mix(частина)")
                    nxt.append((out, base))
                    for pp, _ in grp:                   # проміжні файли попереднього кроку вже не потрібні
                        if pp.parent == tmp:
                            pp.unlink(missing_ok=True)
                level = nxt
                stage += 1
            log.info("%s: мікс зібрано з проміжних частин (%d)", dst.parent.name, len(level))
        _mix_once(level, part, ["-c:a", "libopus", "-b:a", MIX_BITRATE, "-f", "ogg"], "mix")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if not part.exists() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
    os.replace(part, dst)


# ---------------------------------------------------------------------------
# Обробка дзвінка
# ---------------------------------------------------------------------------
def fmt_local(ts: float, fmt: str) -> str:
    return datetime.fromtimestamp(ts, DISPLAY_TZ).strftime(fmt)


def download_name(sess: Session, who: str) -> str:
    base = f"{fmt_local(sess.start, '%Y-%m-%d_%H-%M')}_{sess.group.replace('/', '-')}_{who}"
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", base) + ".ogg"


def base_meta(sess: Session, status: str, old: dict | None) -> dict:
    return {
        "id": sess.id, "group": sess.group, "start": sess.start, "end": sess.end,
        "signature": sess.signature, "status": status, "error": None,
        "files": (old or {}).get("files", []), "mixed": (old or {}).get("mixed"),
        "participants_count": len({r.participant for r in sess.recs}),
        "updated": time.time(),
    }


def ensure_spec(out_dir: Path, ogg: str, duration: float, force: bool = False) -> str | None:
    """Створює <ogg>.png поруч з файлом (якщо ще немає). Збій сонограми не ламає обробку дзвінка."""
    if not SPEC_ENABLED:
        return None
    png = Path(ogg).with_suffix(".png").name
    if not force and (out_dir / png).exists():
        return png
    try:
        return png if make_spectrogram(out_dir / ogg, out_dir / png, duration) else None
    except Exception:  # noqa: BLE001
        log.exception("сонограма %s", ogg)
        return None


def process(sess: Session, old: dict | None) -> dict:
    out_dir = SESSIONS_DIR / sess.id
    out_dir.mkdir(parents=True, exist_ok=True)
    old_files = {f["source"]: f for f in (old or {}).get("files", [])}
    files: list[dict] = []

    for idx, rec in enumerate(sess.recs, 1):
        prev = old_files.get(rec.name)
        if (prev and prev.get("src_size") == rec.size and prev.get("src_mtime_ns") == rec.mtime_ns
                and (not prev.get("has_audio") or (out_dir / prev["ogg"]).exists())):
            if prev.get("has_audio") and SPEC_ENABLED and not (prev.get("spec") and (out_dir / prev["spec"]).exists()):
                prev["spec"] = ensure_spec(out_dir, prev["ogg"], prev["duration"])   # мета від старішої версії
            files.append(prev)
            continue
        entry = {
            "source": rec.name, "participant": rec.participant, "start": rec.start,
            "src_size": rec.size, "src_mtime_ns": rec.mtime_ns,
            "has_audio": False, "ogg": None, "size": 0, "duration": 0.0,
            "download_name": None,
        }
        if has_audio(rec.path):
            ogg = f"p{idx:02d}_{ascii_slug(rec.participant)}_{hashlib.sha1(rec.name.encode()).hexdigest()[:6]}.ogg"
            log.info("%s: конвертую %s → %s", sess.id, rec.name, ogg)
            dur = 0.0
            try:
                to_ogg(rec.path, out_dir / ogg)
                dur = duration_of(out_dir / ogg)
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                log.warning("%s: %s не конвертується (%s), пропускаю", sess.id, rec.name, str(exc)[-120:])
            if dur <= 0:
                # заголовок без звукових даних (дуже короткий шматок запису): такий OGG не відкривається і ламає мікс
                (out_dir / ogg).unlink(missing_ok=True)
                log.warning("%s: %s — немає звукових даних, пропускаю", sess.id, rec.name)
            else:
                entry.update(has_audio=True, ogg=ogg, size=(out_dir / ogg).stat().st_size, duration=dur,
                             download_name=download_name(sess, rec.participant))
                entry["spec"] = ensure_spec(out_dir, ogg, entry["duration"])
        files.append(entry)

    audio = [f for f in files if f["has_audio"]]
    mixed = None
    if audio:
        t0 = min(f["start"] for f in audio)
        inputs = [(out_dir / f["ogg"], int(round((f["start"] - t0) * 1000))) for f in audio]
        log.info("%s: мікс %d доріжок", sess.id, len(inputs))
        mix_ogg(inputs, out_dir / "mixed.ogg")
        mixed = {"ogg": "mixed.ogg", "size": (out_dir / "mixed.ogg").stat().st_size,
                 "duration": duration_of(out_dir / "mixed.ogg"),
                 "download_name": download_name(sess, "загальний-запис")}
        mixed["spec"] = ensure_spec(out_dir, "mixed.ogg", mixed["duration"], force=True)

    keep = ({f["ogg"] for f in audio} | {f["spec"] for f in audio if f.get("spec")}
            | ({"mixed.ogg"} | ({mixed["spec"]} if mixed.get("spec") else set()) if mixed else set()) | {"meta.json"})
    for p in out_dir.iterdir():
        if p.name not in keep:
            p.unlink(missing_ok=True)

    meta = base_meta(sess, "ready", None)
    meta.update(files=files, mixed=mixed)
    return meta


def move_sources(sess: Session, meta: dict | None = None) -> None:
    """Переносить оброблені оригінали в <група>/converted/ (та сама файлова система → атомарний rename).

    За DELETE_MUTE_ORIGINALS=1 файли без звукової доріжки (відео й демонстрація екрана) видаляються:
    у звук вони не потрапляють, а при нестабільному з'єднанні учасника їх бувають тисячі.
    """
    mute = {f["source"] for f in (meta or {}).get("files", []) if not f.get("has_audio")} if DELETE_MUTE else set()
    moved = removed = 0
    conv = sess.recs[0].path.parent / CONVERTED_DIRNAME if sess.recs else None
    for rec in sess.recs:
        if rec.name in mute:
            for p in (rec.path, (conv / rec.name) if conv else None):   # і той, що вже лежить у converted/
                if p is not None and p.exists():
                    p.unlink()
                    removed += 1
            continue
        if not rec.path.exists():
            continue
        dest_dir = rec.path.parent / CONVERTED_DIRNAME
        dest_dir.mkdir(mode=0o700, exist_ok=True)
        dest = dest_dir / rec.name
        n = 0
        while dest.exists():
            n += 1
            dest = dest_dir / f"{rec.name}.{n}"
        os.rename(rec.path, dest)
        moved += 1
    if moved:
        log.info("%s: %d оригіналів → %s/", sess.id, moved, CONVERTED_DIRNAME)
    if removed:
        log.info("%s: видалено %d файлів без звуку (відео/демонстрація екрана)", sess.id, removed)


def safe_move(sess: Session, meta: dict | None = None) -> None:
    try:
        move_sources(sess, meta)
    except OSError as exc:
        log.error("%s: не вдалося прибрати оригінали (%s/): %s", sess.id, CONVERTED_DIRNAME, exc)


def scan_once() -> None:
    with SCAN_LOCK:
        _scan_once()


def _scan_once() -> None:
    now = time.time()
    sessions = sessionize(discover())
    current = {s.id for s in sessions}
    for s in sessions:
        old = read_meta(s.id)
        quiet = now - max(r.mtime for r in s.recs) >= QUIET_SEC
        try:
            if not quiet:
                write_meta(s.id, base_meta(s, "recording", old))
                continue
            if old and old.get("signature") == s.signature:
                if old.get("status") == "ready":
                    if MOVE_CONVERTED:
                        safe_move(s, old)  # повтор, якщо минулого разу перенести не вдалося
                    continue
                if old.get("status") == "error" and now - old.get("updated", 0) < RETRY_SEC:
                    continue
            write_meta(s.id, base_meta(s, "processing", old))
            meta = process(s, old)
            write_meta(s.id, meta)
            if MOVE_CONVERTED:
                safe_move(s, meta)
        except Exception as exc:  # noqa: BLE001 — один збій не повинен зупиняти сканер
            log.exception("%s: помилка обробки", s.id)
            meta = base_meta(s, "error", old)
            meta["error"] = str(exc)[:300]
            write_meta(s.id, meta)

    # Дзвінки, що змінили склад (пізній учасник), замінюються новим записом метаданих.
    if SESSIONS_DIR.is_dir():
        for d in SESSIONS_DIR.iterdir():
            if d.name in current:
                continue
            m = read_meta(d.name)
            if m and any((RECORDINGS_DIR / m["group"] / f["source"]).exists() for f in m.get("files", [])):
                log.info("Видаляю застарілий запис %s", d.name)
                shutil.rmtree(d, ignore_errors=True)
    STATE["last_scan"] = time.time()


def delete_session(sid: str) -> dict:
    """Видаляє дзвінок: OGG, сонограми, метадані й оригінали (.webm/.mkv) у <група>/ та <група>/converted/.

    Оригінали в самій теці групи теж видаляємо, інакше сканер збере цей дзвінок наново.
    """
    if not SAFE_RE.match(sid):
        raise ValueError("Некоректний ідентифікатор")
    with SCAN_LOCK:
        meta = read_meta(sid)
        if not meta:
            raise LookupError("Звонок не найден")
        if meta.get("status") in ("recording", "processing"):
            raise ValueError("Дзвінок ще записується або обробляється")
        group = meta["group"]
        names = {f["source"] for f in meta.get("files", [])}
        for sess in sessionize(discover()):          # оригінали, які ще лежать у теці групи
            if sess.id == sid:
                names |= {r.name for r in sess.recs}
        base = RECORDINGS_DIR / group
        removed = 0
        for name in names:
            for d in (base, base / CONVERTED_DIRNAME):
                for p in [d / name, *d.glob(glob.escape(name) + ".[0-9]*")]:
                    if p.is_file():
                        p.unlink()
                        removed += 1
        shutil.rmtree(SESSIONS_DIR / sid, ignore_errors=True)
        log.info("Видалено дзвінок %s (оригіналів: %d)", sid, removed)
        return {"originals": removed}


def scanner_loop() -> None:
    while True:
        try:
            scan_once()
        except Exception:  # noqa: BLE001
            log.exception("Збій циклу сканування")
        time.sleep(SCAN_INTERVAL)


# ---------------------------------------------------------------------------
# Веб-інтерфейс
# ---------------------------------------------------------------------------
def human_size(n: int) -> str:
    return f"{n / 1048576:.1f} МБ" if n >= 1048576 else f"{max(n // 1024, 1)} КБ"


def human_dur(sec: float) -> str:
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} год {m} хв"
    if m:
        return f"{m} хв {s} с" if m < 10 else f"{m} хв"
    return f"{s} с"


def render_files(m: dict) -> str:
    """Доріжки дзвінка: посилання на завантаження + сонограма на спільній часовій шкалі."""
    e = html.escape
    sid = m["id"]
    mx = m.get("mixed")
    audio = [f for f in m.get("files", []) if f.get("has_audio")]
    t0 = min((f["start"] for f in audio), default=m["start"])
    total = (mx or {}).get("duration") or max((f["start"] - t0 + f["duration"] for f in audio), default=0) or 1.0

    def lane(entry: dict, left: float, width: float, title: str) -> str:
        if not entry.get("spec"):
            return ""
        return (f'<div class="lane" data-audio="files/{e(sid)}/{e(entry["ogg"])}" data-dur="{entry["duration"]:.2f}" '
                f'data-left="{left:.3f}" data-w="{width:.3f}" data-title="{e(title)}">'
                f'<img src="files/{e(sid)}/{e(entry["spec"])}?v={int(m.get("updated", 0))}" alt="сонограма: {e(title)}" loading="lazy" '
                f'style="left:{left:.3f}%;width:{width:.3f}%"><i class="ph"></i></div>')

    out = []
    if mx:
        out.append(f'<div class="trk mix"><div class="lbl"><a class="dl" href="files/{e(sid)}/{e(mx["ogg"])}">⬇ Загальний запис</a> '
                   f'<small>{e(human_dur(mx["duration"]))} · {e(human_size(mx["size"]))}</small></div>'
                   f'{lane(mx, 0.0, 100.0, "Загальний запис")}</div>')
    else:
        out.append("<small>немає звуку</small>")

    def trk(f: dict) -> str:
        left = max(0.0, (f["start"] - t0) / total * 100)
        width = min(100.0 - left, max(f["duration"] / total * 100, 0.3))
        return (f'<div class="trk"><div class="lbl"><a href="files/{e(sid)}/{e(f["ogg"])}">⬇ {e(f["participant"])}</a> '
                f'<small>{e(human_dur(f["duration"]))} · {e(human_size(f["size"]))}</small></div>'
                f'{lane(f, left, width, f["participant"])}</div>')

    def by_participant(items: list[dict]) -> str:
        cnt: dict[str, int] = {}
        for f in items:
            cnt[f["participant"]] = cnt.get(f["participant"], 0) + 1
        parts = sorted(cnt.items(), key=lambda kv: -kv[1])
        return ", ".join(f"{e(n)} — {c}" for n, c in parts)

    main = [f for f in audio if f["duration"] >= SHORT_TRACK_SEC]
    short = [f for f in audio if f["duration"] < SHORT_TRACK_SEC]
    mute = [f for f in m.get("files", []) if not f.get("has_audio")]
    out += [trk(f) for f in main]
    if short:
        out.append(f'<details class="fold"><summary>Короткі доріжки (менше {int(SHORT_TRACK_SEC)} с): {len(short)}'
                   f' <small>{by_participant(short)}</small></summary>'
                   + "".join(trk(f) for f in short) + "</details>")
    if mute:
        out.append(f'<details class="fold"><summary>Без звуку (відео/екран): {len(mute)}'
                   f' <small>{by_participant(mute)}</small></summary>'
                   f'<div class="trk mute"><small>Ці файли Galène записала для відео чи демонстрації екрана, звуку в них немає; '
                   f'у загальний мікс вони не входять.</small></div></details>')
    return "".join(out)


def render_index() -> str:
    e = html.escape
    metas = sorted(all_metas(), key=lambda m: m.get("start", 0), reverse=True)
    rows = []
    for m in metas:
        sid, status = m["id"], m.get("status")
        start, end = m["start"], m["end"]
        when = fmt_local(start, "%d.%m.%Y %H:%M")
        end_fmt = "%H:%M" if fmt_local(start, "%d.%m") == fmt_local(end, "%d.%m") else "%d.%m %H:%M"
        can_del = status in ("ready", "error")
        pick = (f'<input type="checkbox" class="pick" data-sid="{e(sid)}" aria-label="Вибрати дзвінок">' if can_del else "")
        when_html = (f'<label class="when">{pick}<span><b>{e(when)}</b> – {e(fmt_local(end, end_fmt))}'
                     f"<br><small>{e(human_dur(end - start))}</small></span></label>"
                     + (f'<button type="button" class="delbtn" data-sid="{e(sid)}">Видалити</button>' if can_del else ""))
        if status == "ready":
            files_html = render_files(m)
        elif status == "recording":
            files_html = (f'<span class="badge rec">Триває запис…</span> '
                          f'<small>учасників: {m.get("participants_count", "?")}. Файли буде показано після завершення дзвінка</small>')
        elif status == "processing":
            files_html = '<span class="badge proc">Обробка…</span>'
        else:
            files_html = f'<span class="badge err">Помилка</span> <small>{e(m.get("error") or "")}</small>'
        rows.append(f"<tr><td>{when_html}</td><td>{e(m['group'])}</td><td>{files_html}</td></tr>")
    body = "\n".join(rows) or '<tr><td colspan="3"><small>Записів поки немає.</small></td></tr>'
    scanned = fmt_local(STATE["last_scan"], "%d.%m.%Y %H:%M:%S") if STATE["last_scan"] else "—"
    return f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Записи дзвінків</title>
<style>
:root {{ color-scheme: light dark; --lane:#eef0f3; --bg:#fff; --fg:#1b1f24; --mut:#667; --line:#dde1e6; --acc:#1a6fd6; }}
@media (prefers-color-scheme: dark) {{ :root {{ --lane:#20252b; --bg:#14171b; --fg:#e6e8eb; --mut:#98a; --line:#2b3138; --acc:#6aa8ff; }} }}
body {{ margin:0; padding:24px 16px; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui,sans-serif; }}
main {{ max-width:1100px; margin:0 auto; }}
h1 {{ font-size:22px; margin:0 0 4px; }}
p.sub {{ color:var(--mut); margin:0 0 16px; font-size:13px; }}
table {{ width:100%; border-collapse:collapse; }}
th, td {{ text-align:left; vertical-align:top; padding:10px 12px; border-bottom:1px solid var(--line); }}
th {{ font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--mut); }}
a {{ color:var(--acc); text-decoration:none; }} a:hover {{ text-decoration:underline; }}
a.dl {{ font-weight:600; }}
ul {{ margin:0; padding:0; list-style:none; }} li {{ padding:2px 0; }}
small, .mute {{ color:var(--mut); }}
.badge {{ display:inline-block; padding:2px 8px; border-radius:10px; font-size:12px; }}
.rec {{ background:#fde7e7; color:#a11; }} .proc {{ background:#fff3d6; color:#8a5a00; }} .err {{ background:#f4d0d0; color:#800; }}
header {{ display:flex; justify-content:space-between; align-items:baseline; gap:12px; flex-wrap:wrap; }}
.navlink {{ font-size:14px; }}
.xlinks {{ display:flex; gap:6px; flex-wrap:wrap; }}
.xlinks a {{ font-size:13px; padding:3px 10px; border-radius:99px; border:1px solid var(--line); background:var(--card2, transparent); white-space:nowrap; }}
.xlinks a:hover {{ text-decoration:none; background:var(--line); }}
.xlinks a.here {{ font-weight:600; color:var(--fg); }}
h2 {{ font-size:15px; margin:18px 0 8px; }}
.roomlist {{ display:flex; flex-direction:column; gap:8px; margin-bottom:6px; }}
.room {{ display:flex; align-items:center; gap:12px; flex-wrap:wrap; padding:8px 12px; border:1px solid var(--line); border-radius:8px; }}
.room .nm {{ font-weight:600; min-width:120px; }}
.room .st {{ flex:1; min-width:140px; font-size:13px; color:var(--mut); }}
.room .st.on {{ color:#c62828; font-weight:600; }}
button {{ font:inherit; padding:6px 14px; border-radius:6px; border:1px solid var(--line); background:transparent; color:var(--fg); cursor:pointer; }}
button:hover:not(:disabled) {{ border-color:var(--acc); }}
button:disabled {{ opacity:.45; cursor:default; }}
button.start {{ background:#c62828; border-color:#c62828; color:#fff; }}
.roommsg {{ min-height:1.3em; margin:4px 0 14px; font-size:13px; color:var(--mut); }}
.roommsg.err {{ color:#c62828; }}
.trk {{ margin:0 0 8px; }} .trk.mute {{ color:var(--mut); }}
details.fold {{ margin:4px 0 10px; }}
details.fold > summary {{ cursor:pointer; color:var(--mut); font-size:13.5px; padding:3px 0; }}
details.fold > summary:hover {{ color:var(--acc); }}
details.fold[open] > summary {{ margin-bottom:6px; }}
.lbl {{ line-height:1.3; margin-bottom:2px; }}
.lane {{ position:relative; height:{SPEC_HEIGHT}px; background:var(--lane); border-radius:4px; overflow:hidden; cursor:pointer; }}
.lane img {{ position:absolute; top:0; height:100%; display:block; }}
.lane .ph {{ position:absolute; top:0; bottom:0; width:2px; background:#fff; mix-blend-mode:difference; display:none; pointer-events:none; }}
.lane.on .ph {{ display:block; }}
#bar {{ position:sticky; bottom:0; margin-top:14px; padding:8px 12px; background:var(--bg); border-top:1px solid var(--line); display:none; gap:12px; align-items:center; flex-wrap:wrap; }}
#bar.show {{ display:flex; }} #bar audio {{ flex:1; min-width:220px; }}
.when {{ display:flex; gap:8px; align-items:flex-start; cursor:pointer; }} .when input {{ margin-top:4px; }}
button.delbtn {{ margin-top:6px; padding:2px 10px; font-size:12px; color:#c62828; }}
th button.delbtn {{ margin:4px 0 0; text-transform:none; letter-spacing:0; display:block; }}
@media (max-width:720px) {{ th:nth-child(2), td:nth-child(2) {{ display:none; }} }}
</style></head><body><main>
<header><h1>Записи дзвінків</h1>
<nav class="xlinks" aria-label="Сервіси Galène"><a class="here" href="./">Записи</a><a href="admin">Адмінпанель</a><a href="{e(PLAYER_PATH, quote=True)}">Плеєр</a></nav></header>
<p class="sub">Формат OGG (звук). Сторінка оновлюється раз на хвилину · остання перевірка: {e(scanned)}</p>
<section id="rooms" aria-label="Запис у кімнатах"><h2>Кімнати</h2><div id="roomlist" class="roomlist"><small>Завантаження…</small></div>
<p id="roommsg" class="roommsg" role="status"></p></section>
<table>
<thead><tr><th>Дата й час дзвінка <button type="button" id="delsel" class="delbtn" disabled>Видалити позначені</button></th><th>Група</th><th>Файли <small>(клік по сонограмі — слухати з цього місця)</small></th></tr></thead>
<tbody>
{body}
</tbody></table>
<div id="bar"><span id="now"></span><audio id="player" controls preload="none"></audio></div></main>
<script>
(function () {{
  var delsel = document.getElementById('delsel');
  function hdr() {{ return {{ 'X-Requested-With': 'recordings-ui' }}; }}
  function picked() {{ return Array.prototype.slice.call(document.querySelectorAll('.pick:checked')); }}
  function sync() {{ var n = picked().length; delsel.disabled = !n; delsel.textContent = n ? 'Видалити позначені (' + n + ')' : 'Видалити позначені'; }}
  function remove(sids) {{
    var msg = sids.length === 1 ? 'Видалити цей дзвінок безповоротно?' : 'Видалити дзвінки (' + sids.length + ') безповоротно?';
    if (!confirm(msg + '\\nБудуть видалені OGG-файли, сонограми та оригінали (.webm) з тек запису.')) return;
    var errs = [];
    sids.reduce(function (p, sid) {{
      return p.then(function () {{
        return fetch('api/sessions/' + encodeURIComponent(sid), {{ method: 'DELETE', headers: hdr() }}).then(function (r) {{
          if (!r.ok) return r.json().catch(function () {{ return {{}}; }}).then(function (j) {{ errs.push(sid + ': ' + (j.detail || r.status)); }});
        }});
      }});
    }}, Promise.resolve()).then(function () {{
      if (errs.length) alert('Видалено не все:\\n' + errs.join('\\n'));
      location.reload();
    }});
  }}
  document.addEventListener('click', function (ev) {{
    var b = ev.target.closest && ev.target.closest('button.delbtn');
    if (!b) return;
    if (b.id === 'delsel') remove(picked().map(function (c) {{ return c.dataset.sid; }}));
    else remove([b.dataset.sid]);
  }});
  document.addEventListener('change', function (ev) {{ if (ev.target.classList && ev.target.classList.contains('pick')) sync(); }});
  sync();
}})();
</script>
<script>
(function () {{
  var player = document.getElementById('player'), bar = document.getElementById('bar'), now = document.getElementById('now'), cur = null;
  document.addEventListener('click', function (ev) {{
    var lane = ev.target.closest && ev.target.closest('.lane'); if (!lane) return;
    var img = lane.querySelector('img'); if (!img) return;
    var r = img.getBoundingClientRect(), f = (ev.clientX - r.left) / r.width;
    if (f < 0 || f > 1) return;
    var t = f * parseFloat(lane.dataset.dur);
    if (cur && cur !== lane) cur.classList.remove('on');
    var same = cur === lane; cur = lane; lane.classList.add('on');
    bar.classList.add('show'); now.textContent = lane.dataset.title;
    function go() {{ player.currentTime = t; player.play(); }}
    if (same && player.readyState > 0) go();
    else {{ player.src = lane.dataset.audio; player.addEventListener('loadedmetadata', go, {{ once: true }}); player.load(); }}
  }});
  player.addEventListener('timeupdate', function () {{
    if (!cur || !player.duration) return;
    var ph = cur.querySelector('.ph');
    ph.style.left = (parseFloat(cur.dataset.left) + parseFloat(cur.dataset.w) * player.currentTime / player.duration) + '%';
  }});
}})();
</script>
<script>
(function () {{
  var list = document.getElementById('roomlist'), msg = document.getElementById('roommsg'), busy = false;
  function say(t, err) {{ msg.textContent = t || ''; msg.className = 'roommsg' + (err ? ' err' : ''); }}
  function hdr() {{ return {{ 'X-Requested-With': 'recordings-ui', 'Content-Type': 'application/json' }}; }}
  function render(rooms) {{
    list.textContent = '';
    if (!rooms.length) {{ list.innerHTML = '<small>Кімнат немає. Створіть їх в адмінпанелі.</small>'; return; }}
    rooms.forEach(function (r) {{
      var row = document.createElement('div'); row.className = 'room';
      var nm = document.createElement('span'); nm.className = 'nm'; nm.textContent = r.displayName || r.name;
      var st = document.createElement('span'); st.className = 'st' + (r.recording ? ' on' : '');
      st.textContent = !r.allowRecording ? 'запис у кімнаті вимкнено' : (r.recording ? '● триває запис' : 'запис не триває');
      var b1 = document.createElement('button'); b1.className = 'start'; b1.textContent = '● Старт запису';
      var b2 = document.createElement('button'); b2.textContent = '■ Стоп запису';
      b1.disabled = !r.allowRecording; b2.disabled = !r.allowRecording;
      b1.onclick = function () {{ act(r.name, 'record'); }}; b2.onclick = function () {{ act(r.name, 'unrecord'); }};
      row.append(nm, st, b1, b2); list.appendChild(row);
    }});
  }}
  function load() {{
    fetch('api/rooms', {{ headers: hdr() }}).then(function (x) {{ return x.json().then(function (j) {{ return [x.ok, j]; }}); }})
      .then(function (a) {{ if (a[0]) render(a[1]); else list.innerHTML = '<small>' + (a[1].detail || 'Помилка') + '</small>'; }})
      .catch(function () {{ list.innerHTML = '<small>Не вдалося отримати список кімнат</small>'; }});
  }}
  function act(room, action) {{
    if (busy) return; busy = true;
    var btns = list.querySelectorAll('button'); btns.forEach(function (b) {{ b.disabled = true; }});
    say('Підключаюся до кімнати «' + room + '»…');
    fetch('api/rooms/' + encodeURIComponent(room) + '/' + action, {{ method: 'POST', headers: hdr(), body: '{{}}' }})
      .then(function (x) {{ return x.json().then(function (j) {{ return [x.ok, j]; }}); }})
      .then(function (a) {{ say(a[0] ? a[1].message : (a[1].detail || 'Помилка'), !a[0]); }})
      .catch(function () {{ say('Мережа недоступна', true); }})
      .then(function () {{ busy = false; load(); }});
  }}
  load();
  setInterval(function () {{ if (!busy && !document.hidden) load(); }}, 15000);
  setInterval(function () {{ if (!busy && !document.hidden && !document.querySelector('.pick:checked')) location.reload(); }}, 120000);
}})();
</script>
</body></html>"""


def room_is_recording(group: str, requested: dict) -> bool:
    """Оцінка за файлами: останні ACTIVE_SEC секунд змінювався файл кімнати; плюс 2 хв після натискання «Старт»."""
    now = time.time()
    try:
        for p in (RECORDINGS_DIR / group).iterdir():
            if p.is_file() and NAME_RE.match(p.name) and now - p.stat().st_mtime < ACTIVE_SEC:
                return True
    except OSError:
        pass
    ts = requested.get(group, 0)
    return bool(ts) and now - ts < 120


# ---------------------------------------------------------------------------
# Публічна сторінка: кеш кімнат/учасників і сховище особистих посилань
# ---------------------------------------------------------------------------
PUB_LINKS_FILE = DATA_DIR / "public_links.json"
_pub_lock = threading.Lock()
_pub_cache: dict = {"ts": 0.0, "rooms": []}


def _pub_load_links() -> dict:
    try:
        return json.loads(PUB_LINKS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _pub_save_links(data: dict) -> None:
    try:
        PUB_LINKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = PUB_LINKS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(PUB_LINKS_FILE)
    except OSError as e:
        log.warning("не вдалося зберегти %s: %s", PUB_LINKS_FILE.name, e)


def pub_rooms(force: bool = False) -> list[dict]:
    """[{name, title, users:[імена]}] з кешем: сторінку може відкрити багато людей одночасно."""
    import galene
    with _pub_lock:
        fresh = time.time() - _pub_cache["ts"] < PUBLIC_CACHE_SEC
        if fresh and not force and _pub_cache["rooms"]:
            return _pub_cache["rooms"]
    rooms = []
    for name in galene.list_rooms():
        if PUBLIC_ROOMS and name not in PUBLIC_ROOMS:
            continue
        try:
            desc = galene.get_room(name)
            users = galene.list_user_names(name)
        except galene.GaleneError as e:
            log.warning("публічна сторінка: кімната %s недоступна (%s)", name, e.message)
            continue
        rooms.append({"name": name, "title": desc.get("displayName") or name, "users": users})
    with _pub_lock:
        _pub_cache["rooms"], _pub_cache["ts"] = rooms, time.time()
    return rooms


def pub_user_link(group: str, user: str) -> str:
    """Постійне посилання входу для користувача. Токен Galène створюється один раз і зберігається."""
    import galene
    key = f"{group}\u0000{user}"
    perms = galene.user_perms(group, user)
    with _pub_lock:
        store = _pub_load_links()
        rec = store.get(key)
        if rec and rec.get("perms") == perms and rec.get("url"):
            return rec["url"]
    role = galene._perm_name(perms)
    tok = galene.create_token(group, user, role if role in galene.ROLES else "present",
                              perms=None if role in galene.ROLES else (perms or []))
    with _pub_lock:
        store = _pub_load_links()
        store[key] = {"perms": perms, "url": tok["url"], "token": tok["token"],
                      "expires": tok["expires"], "created": time.time()}
        _pub_save_links(store)
    return tok["url"]


PUB_DENIED = """<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Доступ за посиланням</title>
<body style="font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1.2rem;color:#222">
<h1 style="font-size:1.3rem">Потрібне повне посилання</h1>
<p>Ця сторінка відкривається за особистим посиланням із токеном доступу. Попросіть його в адміністратора каналу.</p>
</body></html>"""


def build_app():
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse,
                                   RedirectResponse)
    from fastapi.security import HTTPBasic, HTTPBasicCredentials
    from pydantic import BaseModel, Field

    import galene

    @asynccontextmanager
    async def lifespan(_app):
        threading.Thread(target=scanner_loop, name="scanner", daemon=True).start()
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    sec_view = HTTPBasic(realm="Recordings")
    sec_admin = HTTPBasic(realm="Recordings")

    def same(a: str, b: str) -> bool:
        return secrets.compare_digest(a.encode(), b.encode())

    def deny(realm: str):
        time.sleep(0.4)  # гальмуємо перебір паролів
        raise HTTPException(status_code=401, detail="Unauthorized",
                            headers={"WWW-Authenticate": f'Basic realm="{realm}"'})

    def is_admin(c: HTTPBasicCredentials) -> bool:
        return bool(ADMIN_WEB_PASSWORD) and same(c.username, ADMIN_WEB_USER) and same(c.password, ADMIN_WEB_PASSWORD)

    def auth(c: HTTPBasicCredentials = Depends(sec_view)) -> None:
        if (same(c.username, AUTH_USER) and same(c.password, AUTH_PASSWORD)) or is_admin(c):
            return
        deny("Recordings")

    def auth_admin(c: HTTPBasicCredentials = Depends(sec_admin)) -> None:
        if not is_admin(c):
            deny("Recordings")

    def csrf(request: Request) -> None:
        # Браузер не додасть власний заголовок у міжсайтовому запиті без CORS-перевірки.
        if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "recordings-ui":
            raise HTTPException(403, "Forbidden")

    def wrap(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except galene.GaleneError as e:
            code = e.status if 400 <= e.status < 600 else 502
            raise HTTPException(code, e.message) from None
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("API error")
            raise HTTPException(502, f"Помилка: {e}") from None

    # --- сторінки та файли -------------------------------------------------
    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
    def index() -> HTMLResponse:
        return HTMLResponse(render_index(), headers={"Cache-Control": "no-store"})

    def public_link() -> str:
        """Посилання, яке адміністратор роздає учасникам (порожнє — сторінка вимкнена)."""
        if not (PUBLIC_PAGE and PUBLIC_TOKEN):
            return ""
        base = galene.PUBLIC_URL or ""
        return f"{base}{PUBLIC_PAGE_PATH}{PUBLIC_TOKEN}"

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(auth_admin)])
    def admin_page() -> HTMLResponse:
        page = (Path(__file__).resolve().parent / "admin.html").read_text(encoding="utf-8")
        page = page.replace("__PLAYER_PATH__", html.escape(PLAYER_PATH, quote=True))
        page = page.replace("__PUBLIC_LINK__", html.escape(public_link(), quote=True))
        page = page.replace("__PUBLIC_TITLE__", html.escape(PUBLIC_TITLE))
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.get("/files/{sid}/{fname}", dependencies=[Depends(auth)])
    def download(sid: str, fname: str) -> FileResponse:
        if not (SAFE_RE.match(sid) and SAFE_RE.match(fname)):
            raise HTTPException(404)
        meta = read_meta(sid)
        if not meta or meta.get("status") != "ready":
            raise HTTPException(404)
        entries = list(meta.get("files", [])) + ([meta["mixed"]] if meta.get("mixed") else [])
        path = SESSIONS_DIR / sid / fname
        entry = next((x for x in entries if x.get("ogg") == fname), None)
        if entry:
            if not path.is_file():
                raise HTTPException(404)
            return FileResponse(path, media_type="audio/ogg",
                                filename=entry.get("download_name") or fname,
                                headers={"Cache-Control": "private"})
        if any(x.get("spec") == fname for x in entries) and path.is_file():   # сонограма — показується прямо на сторінці
            return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})
        raise HTTPException(404)

    @app.get("/api/sessions", dependencies=[Depends(auth)])
    def api_sessions() -> JSONResponse:
        """Готові дзвінки для плеєра-клієнта: спільний мікс першим, далі доріжки учасників."""
        out = []
        for m in sorted(all_metas(), key=lambda x: x.get("start", 0), reverse=True):
            if m.get("status") != "ready":
                continue
            sid = m["id"]

            def track(e: dict, name: str, mixed: bool) -> dict:
                return {"name": name, "mixed": mixed, "url": f"files/{sid}/{e['ogg']}",
                        "spec": f"files/{sid}/{e['spec']}" if e.get("spec") else None,
                        "duration": round(float(e.get("duration") or 0), 2), "size": e.get("size", 0)}

            tracks = []
            if m.get("mixed"):
                tracks.append(track(m["mixed"], "Общая запись", True))
            tracks += [track(f, f.get("participant") or "участник", False)
                       for f in m.get("files", []) if f.get("has_audio") and f.get("ogg")]
            if tracks:
                out.append({"id": sid, "group": m.get("group", ""), "start": m.get("start", 0),
                            "title": fmt_local(m.get("start", 0), "%Y-%m-%d %H:%M"), "tracks": tracks})
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    @app.delete("/api/sessions/{sid}", dependencies=[Depends(auth), Depends(csrf)])
    def api_delete_session(sid: str) -> dict:
        try:
            return {"ok": True, **delete_session(sid)}
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        except OSError as e:
            raise HTTPException(500, f"Не вдалося видалити файли: {e}") from None

    # --- кімнати: старт/стоп запису (рівень «записи») -------------------------
    @app.get("/api/rooms", dependencies=[Depends(auth), Depends(csrf)])
    def api_rooms() -> list:
        def build():
            req = galene.requested_map()
            out = []
            for name in galene.list_rooms():
                d = galene.get_room(name)
                out.append({"name": name, "displayName": d.get("displayName", ""),
                            "allowRecording": bool(d.get("allow-recording")),
                            "recording": room_is_recording(name, req)})
            return out
        return wrap(build)

    @app.post("/api/rooms/{name}/record", dependencies=[Depends(auth), Depends(csrf)])
    def api_record(name: str) -> dict:
        return wrap(galene.recording_action, name, "record")

    @app.post("/api/rooms/{name}/unrecord", dependencies=[Depends(auth), Depends(csrf)])
    def api_unrecord(name: str) -> dict:
        return wrap(galene.recording_action, name, "unrecord")

    # --- адмін-панель -------------------------------------------------------------
    class RoomIn(BaseModel):
        name: str = ""
        displayName: str = Field("", max_length=100)
        description: str = Field("", max_length=500)
        allowRecording: bool = True
        public: bool = False
        maxClients: int = Field(0, ge=0, le=1000)

        def fields(self) -> dict:
            return {"displayName": self.displayName.strip(), "description": self.description.strip(),
                    "allow-recording": self.allowRecording, "public": self.public,
                    "max-clients": self.maxClients}

    class UserIn(BaseModel):
        role: str = "present"
        password: str = Field("", max_length=200)

    class BulkUsersIn(BaseModel):
        """Список імен через кому: створює одразу кілька користувачів кімнати."""
        users: str = Field("", max_length=4000)
        role: str = "present"

        def names(self) -> list[str]:
            out, seen = [], set()
            for raw in re.split(r"[,;\n\r\t]+", self.users or ""):
                u = raw.strip()
                if not u or u.lower() in seen:
                    continue
                seen.add(u.lower())
                out.append(u)
            return out

    adm = [Depends(auth_admin), Depends(csrf)]

    @app.get("/api/admin/rooms", dependencies=adm)
    def admin_rooms() -> dict:
        def build():
            rooms = []
            for name in galene.list_rooms():
                d = galene.get_room(name)
                rooms.append({"name": name, "displayName": d.get("displayName", ""),
                              "description": d.get("description", ""),
                              "allowRecording": bool(d.get("allow-recording")),
                              "public": bool(d.get("public")), "maxClients": d.get("max-clients", 0),
                              "link": galene.room_link(name), **galene.list_users(name)})
            return {"rooms": rooms, "roles": galene.ROLES, "maxUsers": MAX_BULK_USERS,
                    "tokenDays": galene.TOKEN_DAYS}
        return wrap(build)

    @app.post("/api/admin/rooms", dependencies=adm)
    def admin_create_room(body: RoomIn) -> dict:
        wrap(galene.create_room, body.name.strip(), body.fields())
        return {"ok": True}

    @app.patch("/api/admin/rooms/{name}", dependencies=adm)
    def admin_update_room(name: str, body: RoomIn) -> dict:
        wrap(galene.update_room, name, body.fields())
        return {"ok": True}

    @app.delete("/api/admin/rooms/{name}", dependencies=adm)
    def admin_delete_room(name: str) -> dict:
        wrap(galene.delete_room, name)
        return {"ok": True}

    @app.post("/api/admin/rooms/{name}/users", dependencies=adm)
    def admin_bulk_users(name: str, body: BulkUsersIn) -> dict:
        """Створює до MAX_BULK_USERS користувачів кімнати з паролями, що генеруються."""
        names = body.names()
        if not names:
            raise HTTPException(400, "Не вказано жодного імені")
        if len(names) > MAX_BULK_USERS:
            raise HTTPException(400, f"Забагато імен: {len(names)} (максимум {MAX_BULK_USERS})")

        def build():
            created, errors = [], []
            for u in names:
                try:
                    password = galene.put_user(name, u, body.role, None)
                    if password is None:             # користувач уже існував → ставимо йому новий пароль
                        password = galene.gen_password()
                        galene.put_user(name, u, body.role, password)
                    link = ""
                    try:
                        link = galene.create_token(name, u, body.role)["url"]
                    except galene.GaleneError as exc:          # посилання не критичне: пароль уже є
                        errors.append(f"{u}: посилання не створено ({exc.message})")
                    created.append({"user": u, "password": password, "link": link})
                except galene.GaleneError as exc:
                    errors.append(f"{u}: {exc.message}")
            return {"created": created, "errors": errors, "link": galene.room_link(name)}
        return wrap(build)

    @app.put("/api/admin/rooms/{name}/users/{user}", dependencies=adm)
    def admin_put_user(name: str, user: str, body: UserIn) -> dict:
        generated = wrap(galene.put_user, name, user, body.role, body.password or None)
        return {"ok": True, "password": generated}

    @app.post("/api/admin/rooms/{name}/users/{user}/link", dependencies=adm)
    def admin_user_link(name: str, user: str, body: UserIn) -> dict:
        """Посилання для входу: токен з іменем і правами користувача (пароль вводити не треба)."""
        return wrap(galene.create_token, name, user, body.role)

    @app.delete("/api/admin/rooms/{name}/users/{user}", dependencies=adm)
    def admin_delete_user(name: str, user: str) -> dict:
        wrap(galene.delete_user, name, user)
        return {"ok": True}

    @app.put("/api/admin/rooms/{name}/wildcard", dependencies=adm)
    def admin_put_wildcard(name: str, body: UserIn) -> dict:
        wrap(galene.put_wildcard, name, body.role, body.password or None)
        return {"ok": True}

    @app.delete("/api/admin/rooms/{name}/wildcard", dependencies=adm)
    def admin_delete_wildcard(name: str) -> dict:
        wrap(galene.delete_wildcard, name)
        return {"ok": True}

    # --- публічна сторінка учасників --------------------------------------
    # Доступ за постійним токеном у посиланні; пароля браузера тут немає.
    def pub_token_ok(request: Request) -> bool:
        t = request.query_params.get("t") or request.cookies.get(PUBLIC_COOKIE) or ""
        return bool(PUBLIC_TOKEN) and same(t, PUBLIC_TOKEN)

    def pub_gate(request: Request) -> None:
        if not (PUBLIC_PAGE and PUBLIC_TOKEN):
            raise HTTPException(404)
        if not pub_token_ok(request):
            time.sleep(0.4)   # гальмуємо перебір токена
            raise HTTPException(403, "Потрібне посилання з токеном доступу")

    pub = [Depends(pub_gate)]

    def pub_enabled() -> None:
        if not (PUBLIC_PAGE and PUBLIC_TOKEN):
            raise HTTPException(404)

    def pub_remember(resp):
        """Cookie — лише зручність (щоб працювала коротка адреса /omnika/).
        Сторінка не покладається на неї: токен із посилання передається далі в запитах."""
        resp.set_cookie(PUBLIC_COOKIE, PUBLIC_TOKEN, max_age=400 * 86400, httponly=True,
                        samesite="lax", secure=galene.PUBLIC_URL.startswith("https://"), path="/")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def pub_html() -> str:
        page = (Path(__file__).resolve().parent / "public.html").read_text(encoding="utf-8")
        return page.replace("__TITLE__", html.escape(PUBLIC_TITLE))

    def pub_denied(request: Request | None = None, why: str = "немає токена") -> HTMLResponse:
        who = (request.client.host if request and request.client else "?") if request else "?"
        log.info("публічна сторінка: відмова (%s), клієнт %s", why, who)
        time.sleep(0.4)   # гальмуємо перебір токена
        return HTMLResponse(PUB_DENIED, status_code=403, headers={"Cache-Control": "no-store"})

    @app.get("/u", include_in_schema=False)
    def public_slash():
        pub_enabled()
        # сторінка живе в каталозі: без слеша відносні адреси api/* вказували б не туди
        return RedirectResponse("u/", status_code=307, headers={"Cache-Control": "no-store"})

    @app.get("/u/", response_class=HTMLResponse)
    def public_index(request: Request):
        pub_enabled()
        if request.query_params.get("t"):
            if not same(request.query_params["t"], PUBLIC_TOKEN):
                return pub_denied(request, "хибний токен у ?t=")
            # токен у посиланні — віддаємо сторінку одразу, не покладаючись на cookie
            return pub_remember(HTMLResponse(pub_html()))
        if not pub_token_ok(request):
            return pub_denied(request, "коротка адреса без cookie")
        return HTMLResponse(pub_html(), headers={"Cache-Control": "no-store"})

    @app.get("/u/api/rooms", dependencies=pub)
    def public_rooms() -> dict:
        rooms = wrap(pub_rooms)
        return {"rooms": [{"name": r["name"], "title": r["title"], "users": len(r["users"])}
                          for r in rooms if r["users"]]}

    @app.get("/u/api/users", dependencies=pub)
    def public_users(room: str) -> dict:
        rooms = wrap(pub_rooms)
        r = next((x for x in rooms if x["name"] == room), None)
        if not r:
            raise HTTPException(404, "Кімнату не знайдено")
        return {"room": r["name"], "title": r["title"], "users": r["users"]}

    @app.get("/u/api/me", dependencies=pub)
    def public_me(user: str) -> dict:
        user = (user or "").strip()
        if not galene.USER_RE.match(user):
            raise HTTPException(400, "Некоректне ім'я")
        rooms = wrap(pub_rooms)
        mine = [r for r in rooms if user in r["users"]]
        if not mine:
            raise HTTPException(404, "Такого учасника немає в жодній кімнаті")
        out = []
        for r in mine:
            try:
                out.append({"room": r["name"], "title": r["title"], "url": pub_user_link(r["name"], user)})
            except galene.GaleneError as e:
                log.warning("посилання для %s у %s: %s", user, r["name"], e.message)
                out.append({"room": r["name"], "title": r["title"], "url": "", "error": e.message})
        return {"user": user, "rooms": out}

    @app.get("/u/{token}", include_in_schema=False)
    def public_index_token(request: Request, token: str):
        pub_enabled()
        if token == "api":
            raise HTTPException(404)
        if not same(token, PUBLIC_TOKEN):
            return pub_denied(request, "хибний токен у посиланні")
        # Раніше тут був 303 на "./" — але якщо браузер не зберіг cookie
        # (режим інкогніто, вбудований браузер застосунку, блокування cookie),
        # наступний запит прилітав без токена і людина бачила 403.
        return pub_remember(HTMLResponse(pub_html()))

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    if "--once" in sys.argv:
        scan_once()
        return
    if not AUTH_PASSWORD:
        sys.exit("AUTH_PASSWORD не задано: сервіс без пароля не запускається.")
    import uvicorn
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="info", log_config=None)


if __name__ == "__main__":
    main()
