"""Налаштування сервісу — усе зі змінних оточення (/etc/galene-player.env)."""
from __future__ import annotations

import os
import re
from pathlib import Path


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


VERSION = "2.0.0"
DATA_DIR = Path(env("DATA_DIR", "/var/lib/galene-player"))
WWW_DIR = Path(env("WWW_DIR", str(Path(__file__).resolve().parent.parent / "www")))
HOST = env("HOST", "127.0.0.1")
PORT = env_int("PORT", 8100)

AUTH_USER = env("AUTH_USER", "player")
AUTH_PASSWORD = env("AUTH_PASSWORD", "")

# Galène: адрес для API/WebSocket и админ-доступ (для токенов входа и списка комнат)
GALENE_URL = env("GALENE_URL", "http://127.0.0.1:8443").rstrip("/")
GALENE_ADMIN_USER = env("GALENE_ADMIN_USER", "admin")
GALENE_ADMIN_PASSWORD = env("GALENE_ADMIN_PASSWORD", "")
GALENE_TLS_VERIFY = env("GALENE_TLS_VERIFY", "0") == "1"
PUBLIC_URL = env("PUBLIC_URL", "").rstrip("/")
# ICE-серверы Galène: auto = брать из ответа Galène, none = только локальные адреса (Galène на этом же сервере)
PLAYER_ICE = env("PLAYER_ICE", "")

# веб-сервис записей (recordings-web) для импорта готовых дзвінков
RECORDINGS_URL = env("RECORDINGS_URL", "").rstrip("/")
RECORDINGS_USER = env("RECORDINGS_USER", "")
RECORDINGS_PASSWORD = env("RECORDINGS_PASSWORD", "")
# шлях (або повний URL) сторінки записів для посилань у шапці плеєра
RECORDINGS_PATH = env("RECORDINGS_PATH", "/recordings/").strip()
if not re.fullmatch(r"(/[^\s\"'<>\\]*|https?://[^\s\"'<>\\]+)", RECORDINGS_PATH):
    RECORDINGS_PATH = "/recordings/"

DISPLAY_TZ = env("DISPLAY_TZ", "Europe/Berlin")
FFMPEG = env("FFMPEG", "ffmpeg")
FFPROBE = env("FFPROBE", "ffprobe")
MAX_UPLOAD_MB = env_int("MAX_UPLOAD_MB", 4096)
SPEC_HEIGHT = env_int("SPEC_HEIGHT", 96)
SPEC_MAX_WIDTH = env_int("SPEC_MAX_WIDTH", 14000)
OPUS_BITRATE = env_int("OPUS_BITRATE", 96000)

SCHEDULE_GRACE_SEC = env_int("SCHEDULE_GRACE_SEC", 120)      # опоздание, при котором задание ещё запускается
IDLE_UNPUBLISH_SEC = env_float("IDLE_UNPUBLISH_SEC", 5)      # после конца воспроизведения снять поток
IDLE_LEAVE_SEC = env_float("IDLE_LEAVE_SEC", 60)             # и выйти из комнаты
PAUSE_KEEP_SEC = env_float("PAUSE_KEEP_SEC", 900)            # пауза дольше этого — выход из комнаты
RESUME_SEC = env_int("RESUME_SEC", 180)                       # после перезапуска сервиса продолжить эфир, если он был не дольше назад
