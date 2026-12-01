"""Бібліотека файлів на сервері: оригінал + метадані + сонограма (будується один раз під час завантаження)."""
from __future__ import annotations

import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

import settings

ID_RE = re.compile(r"^[0-9a-f]{12}$")
EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,6}$")


class LibraryError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def pxpersec(duration: float) -> float:
    """Щільність сонограми: 20 пікс/с у коротких файлів, у довгих — так, щоб ширина не перевищувала SPEC_MAX_WIDTH."""
    return min(20.0, max(0.5, settings.SPEC_MAX_WIDTH / max(duration, 1.0)))


def probe(path: Path) -> dict:
    """ffprobe: тривалість і параметри першої звукової доріжки. Кидає LibraryError, якщо звуку немає."""
    p = subprocess.run([settings.FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "stream=codec_name,channels,sample_rate,duration:format=duration,format_name,bit_rate",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=300)
    try:
        j = json.loads(p.stdout or "{}")
    except ValueError:
        j = {}
    streams = j.get("streams") or []
    if p.returncode != 0 or not streams:
        raise LibraryError("У файлі немає звукової доріжки або формат не розпізнано (ffprobe не зміг його прочитати)", 422)
    st, fmt = streams[0], j.get("format") or {}
    dur = 0.0
    for v in (fmt.get("duration"), st.get("duration")):
        try:
            dur = max(dur, float(v))
        except (TypeError, ValueError):
            pass
    if dur <= 0:                                    # потоки без длительности в заголовке: считаем декодированием
        r = subprocess.run([settings.FFMPEG, "-nostdin", "-i", str(path), "-vn", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=3600)
        m = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
        if m:
            h, mi, s = m[-1]
            dur = int(h) * 3600 + int(mi) * 60 + float(s)
    if dur <= 0.05:
        raise LibraryError("Не вдалося визначити тривалість файла (порожній або пошкоджений)", 422)
    return {"duration": round(dur, 3), "codec": st.get("codec_name", ""), "channels": int(st.get("channels") or 0),
            "sample_rate": int(st.get("sample_rate") or 0), "format": (fmt.get("format_name") or "").split(",")[0]}


class Library:
    def __init__(self, root: Path, on_change=lambda: None):
        self.root = root
        self.on_change = on_change
        self._items: dict[str, dict] = {}
        self._lock = threading.RLock()
        self._jobs: queue.Queue = queue.Queue()
        root.mkdir(parents=True, exist_ok=True)
        self._load()
        threading.Thread(target=self._spec_worker, name="spec-worker", daemon=True).start()
        for m in self._items.values():              # недостроенные сонограммы (сервис перезапускали) — доделываем
            if m.get("spec") in ("pending", "building") or (m.get("spec") == "ready" and not (root / m["id"] / "spec.png").is_file()):
                m["spec"] = "pending"
                self._jobs.put(m["id"])

    # ------------------------------------------------------------ чтение
    def _load(self) -> None:
        for d in sorted(self.root.iterdir()):
            f = d / "meta.json"
            if d.is_dir() and ID_RE.match(d.name) and f.is_file():
                try:
                    self._items[d.name] = json.loads(f.read_text("utf-8"))
                except (OSError, ValueError):
                    continue

    def list(self) -> list[dict]:
        with self._lock:
            return sorted((dict(m) for m in self._items.values()), key=lambda m: m.get("uploaded", 0), reverse=True)

    def get(self, fid: str) -> dict | None:
        with self._lock:
            m = self._items.get(fid) if ID_RE.match(fid or "") else None
            return dict(m) if m else None

    def name(self, fid: str) -> str:
        m = self.get(fid)
        return m["name"] if m else fid

    def path(self, fid: str) -> Path:
        m = self.get(fid)
        if not m:
            raise LibraryError("Файла немає в бібліотеці", 404)
        return self.root / fid / m["stored"]

    def spec_path(self, fid: str) -> Path:
        return self.root / fid / "spec.png"

    # ------------------------------------------------------------ запись
    def _save(self, m: dict) -> None:
        d = self.root / m["id"]
        tmp = d / "meta.json.part"
        tmp.write_text(json.dumps(m, ensure_ascii=False), "utf-8")
        tmp.replace(d / "meta.json")

    def add(self, tmp: Path, name: str, source: str = "upload", room: str = "") -> dict:
        """Приймає вже збережений тимчасовий файл: перевіряє, що в ньому є звук, і кладе в бібліотеку."""
        name = re.sub(r"[\x00-\x1f/\\]", "_", name or "").strip()[:200] or "без назви"
        info = probe(tmp)                           # LibraryError, если это не звук
        fid = secrets.token_hex(6)
        ext = Path(name).suffix
        ext = ext.lower() if EXT_RE.match(ext) else ".bin"
        d = self.root / fid
        d.mkdir(parents=True)
        stored = f"orig{ext}"
        try:
            shutil.move(str(tmp), str(d / stored))
        except OSError as e:
            shutil.rmtree(d, ignore_errors=True)
            raise LibraryError(f"Не вдалося зберегти файл: {e}", 500) from None
        m = {"id": fid, "name": name, "stored": stored, "size": (d / stored).stat().st_size, "uploaded": time.time(),
             "source": source, "room": room or "", "spec": "pending", **info}
        with self._lock:
            self._items[fid] = m
            self._save(m)
        self._jobs.put(fid)
        self.on_change()
        return dict(m)

    def move(self, fid: str, room: str) -> dict:
        """Переносить файл в іншу кімнату; порожня назва кімнати — спільний для всіх."""
        with self._lock:
            m = self._items.get(fid)
            if not m:
                raise LibraryError("Файла немає в бібліотеці", 404)
            m["room"] = room or ""
            self._save(m)
        self.on_change()
        return dict(m)

    def rename(self, fid: str, name: str) -> dict:
        name = re.sub(r"[\x00-\x1f/\\]", "_", name or "").strip()[:200]
        if not name:
            raise LibraryError("Порожня назва")
        with self._lock:
            m = self._items.get(fid)
            if not m:
                raise LibraryError("Файла немає в бібліотеці", 404)
            m["name"] = name
            self._save(m)
        self.on_change()
        return dict(m)

    def delete(self, fid: str) -> None:
        with self._lock:
            if fid not in self._items:
                raise LibraryError("Файла немає в бібліотеці", 404)
            del self._items[fid]
        shutil.rmtree(self.root / fid, ignore_errors=True)
        self.on_change()

    def disk_usage(self) -> int:
        with self._lock:
            return sum(int(m.get("size") or 0) for m in self._items.values())

    # ------------------------------------------------------------ сонограммы
    def _spec_worker(self) -> None:
        import spectrogram
        while True:
            fid = self._jobs.get()
            with self._lock:
                m = self._items.get(fid)
                if not m:
                    continue
                m["spec"] = "building"
            self.on_change()
            ok = False
            try:
                dur = float(m["duration"])
                width = int(min(max(dur * pxpersec(dur), 40), settings.SPEC_MAX_WIDTH))
                ok = spectrogram.make_spectrogram(self.root / fid / m["stored"], self.spec_path(fid), dur, width,
                                                  settings.SPEC_HEIGHT, ffmpeg=settings.FFMPEG, timeout=7200)
            except Exception:  # noqa: BLE001
                ok = False
            with self._lock:
                if fid in self._items:
                    self._items[fid]["spec"] = "ready" if ok else "failed"
                    try:
                        self._save(self._items[fid])
                    except OSError:
                        pass
            self.on_change()
