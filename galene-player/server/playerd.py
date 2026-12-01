#!/usr/bin/env python3
"""galene-player: сервер воспроизводит файлы в комнаты Galène, веб-страница только управляет.

HTTP API + страница (`/`), события в реальном времени (SSE `/api/events`), планировщик.
Запуск: python playerd.py  (настройки — переменные окружения, см. settings.py)
"""

import asyncio
import base64
import collections
import functools
import json
import logging
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I не добавляет папку скрипта сам

import audio
import galene_ws
import settings
from channel import Channel, ChannelError
from library import Library, LibraryError
from scheduler import ROOM_RE, Scheduler

log = logging.getLogger("galene-player")


class Hub:
    """Спільний контекст: канали, бібліотека, розклад, події для сторінок, збереження стану."""

    def __init__(self):
        self.loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        self.channels: dict[str, Channel] = {}
        self.subs: set[asyncio.Queue] = set()
        self.logbuf: collections.deque = collections.deque(maxlen=300)
        self.state_file = settings.DATA_DIR / "state.json"
        self.library = Library(settings.DATA_DIR / "library", on_change=lambda: self.loop.call_soon_threadsafe(self._notify_library))
        self.scheduler = Scheduler(self)
        self.rooms_cache: tuple[float, list[str]] = (0.0, [])
        self.rooms_error = ""
        self._flush = None
        self._save_handle = None
        self._dirty_save = False
        self._tasks: list[asyncio.Task] = []
        self._state_age = 1e9
        self._load()

    # ------------------------------------------------------------ состояние на диске
    def _load(self) -> None:
        try:
            st = json.loads(self.state_file.read_text("utf-8"))
            self._state_age = time.time() - self.state_file.stat().st_mtime
        except (OSError, ValueError):
            st = {}
        for room, d in (st.get("channels") or {}).items():
            if ROOM_RE.match(room):
                ch = Channel(self, room)
                ch.load_dict(d)
                ch.playlist = [i for i in ch.playlist if self.library.get(i["file"])]
                ch.index = min(ch.index, max(len(ch.playlist) - 1, 0))
                self.channels[room] = ch
        self.scheduler.load(st.get("schedules"))

    def save_now(self) -> None:
        self._save_handle = None
        data = {"channels": {r: c.to_dict() for r, c in self.channels.items()}, "schedules": self.scheduler.items}
        settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_name("state.json.part")
        tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.state_file)

    def changed(self, save: bool = False) -> None:
        self._dirty_save = self._dirty_save or save
        if self._flush is None:
            self._flush = self.loop.call_later(0.05, self._do_flush)

    def _do_flush(self) -> None:
        self._flush = None
        self.notify("state")
        self.notify("schedules")
        if self._dirty_save and self._save_handle is None:
            self._dirty_save = False
            self._save_handle = self.loop.call_later(1.0, self._safe_save)

    def _safe_save(self) -> None:
        try:
            self.save_now()
        except OSError as e:
            log.error("не вдалося зберегти стан: %s", e)

    # ------------------------------------------------------------ события
    def log(self, level: str, text: str) -> None:
        entry = {"t": time.time(), "level": level, "text": text}
        self.logbuf.append(entry)
        getattr(log, {"error": "error", "warn": "warning"}.get(level, "info"))("%s", text)
        self.broadcast("log", entry)

    def broadcast(self, event: str, data) -> None:
        msg = (event, json.dumps(data, ensure_ascii=False))
        for q in list(self.subs):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(msg)

    def notify(self, topic: str) -> None:
        if not self.subs:
            return
        if topic == "state":
            self.broadcast("state", self.state_payload())
        elif topic == "library":
            self.broadcast("library", self.library.list())
        elif topic == "schedules":
            self.broadcast("schedules", self.scheduler.to_list())

    def _notify_library(self) -> None:
        self.notify("library")

    def state_payload(self) -> dict:
        return {"time": time.time(), "channels": {r: c.snapshot() for r, c in self.channels.items()}}

    def info(self) -> dict:
        return {"version": settings.VERSION, "tz": settings.DISPLAY_TZ, "galene_admin": galene_ws.admin_configured(),
                "recordings": bool(settings.RECORDINGS_URL), "max_upload_mb": settings.MAX_UPLOAD_MB,
                "public_url": settings.PUBLIC_URL, "time": time.time(), "library_bytes": self.library.disk_usage(),
                "recordings_path": settings.RECORDINGS_PATH}

    # ------------------------------------------------------------ каналы
    def get_channel(self, room: str, create: bool = False) -> Channel:
        ch = self.channels.get(room)
        if ch is None:
            if not create:
                raise ChannelError("Такого каналу немає", 404)
            if not ROOM_RE.match(room) or ".." in room:
                raise ChannelError("Некоректна назва кімнати")
            ch = self.channels[room] = Channel(self, room)
            self.changed(save=True)
        return ch

    async def delete_channel(self, room: str) -> None:
        ch = self.get_channel(room)
        await ch.shutdown()
        del self.channels[room]
        self.changed(save=True)

    async def delete_file(self, fid: str) -> None:
        if not self.library.get(fid):
            raise LibraryError("Файла немає в бібліотеці", 404)
        used = self.scheduler.uses_file(fid)
        if used:
            raise LibraryError(f"Файл використовується в розкладі: {', '.join(used)}", 409)
        for ch in self.channels.values():
            cur = ch.item()
            if ch.status != "idle" and cur and cur["file"] == fid:
                raise LibraryError(f"Файл зараз в ефірі (кімната {ch.room}): зупиніть відтворення", 409)
        for ch in self.channels.values():
            if any(i["file"] == fid for i in ch.playlist):
                await ch.set_playlist([i for i in ch.playlist if i["file"] != fid])
        self.library.delete(fid)

    def rooms(self) -> list[str]:
        ts, cache = self.rooms_cache
        if time.time() - ts > 30:
            try:
                cache = galene_ws.list_rooms()
            except galene_ws.GaleneError as e:
                self.rooms_error = e.message
                self.log("warn", f"список кімнат Galène недоступний: {e.message}")
                cache = cache or []
            else:
                self.rooms_error = ""
            self.rooms_cache = (time.time(), cache)
        return cache

    # ------------------------------------------------------------ фоновые задачи
    async def _tick(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(1)
            n += 1
            active = any(c.status != "idle" for c in self.channels.values())
            if self.subs and (active or n % 5 == 0):
                self.notify("state")
            if active and n % 10 == 0:
                self.changed(save=True)             # позиция воспроизведения на диск раз в 10 с

    async def _resume(self, ch: Channel) -> None:
        try:
            self.log("info", f"[{ch.room}] продовжую відтворення після перезапуску сервісу")
            await ch.play(position=ch.pos)
        except ChannelError as e:
            self.log("error", f"[{ch.room}] не вдалося продовжити: {e.message}")

    def start(self) -> None:
        self.scheduler.start()
        self._tasks.append(asyncio.ensure_future(self._tick()))
        if settings.RESUME_SEC > 0 and self._state_age <= settings.RESUME_SEC:
            for ch in self.channels.values():
                if ch.resume_pending and ch.playlist:
                    self._tasks.append(asyncio.ensure_future(self._resume(ch)))
        for ch in self.channels.values():
            ch.resume_pending = False

    async def stop(self) -> None:
        await self.scheduler.stop()
        for t in self._tasks:
            t.cancel()
        for ch in list(self.channels.values()):
            try:
                ch.pos = ch.position()
                await ch.shutdown()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.save_now()
        except OSError:
            pass


# ---------------------------------------------------------------- импорт файлов
def _download(url: str, dest: Path, auth: tuple[str, str] | None, limit: int) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "galene-player"})
    if auth and auth[0]:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
            size = 0
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise LibraryError(f"Файл більший за {settings.MAX_UPLOAD_MB} МБ", 413)
                f.write(chunk)
    except urllib.error.HTTPError as e:
        raise LibraryError(f"Джерело відповіло HTTP {e.code}", 502) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise LibraryError(f"Не вдалося завантажити: {e}", 502) from None


def _recordings_get(path: str):
    req = urllib.request.Request(settings.RECORDINGS_URL + path)
    raw = f"{settings.RECORDINGS_USER}:{settings.RECORDINGS_PASSWORD}".encode()
    req.add_header("Authorization", "Basic " + base64.b64encode(raw).decode())
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


# ---------------------------------------------------------------- приложение
def build_app():
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
    from fastapi.security import HTTPBasic, HTTPBasicCredentials
    from pydantic import BaseModel
    from starlette.concurrency import run_in_threadpool

    hub: Hub | None = None

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal hub
        audio.patch_opus(settings.OPUS_BITRATE)
        hub = Hub()
        hub.start()
        hub.log("info", f"galene-player {settings.VERSION} запущено; файлів у бібліотеці: {len(hub.library.list())}")
        yield
        await hub.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    sec = HTTPBasic(realm="Galene player")

    def same(a: str, b: str) -> bool:
        return secrets.compare_digest(a.encode(), b.encode())

    def auth(c: HTTPBasicCredentials = Depends(sec)) -> None:
        if same(c.username, settings.AUTH_USER) and same(c.password, settings.AUTH_PASSWORD):
            return
        time.sleep(0.4)
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": 'Basic realm="Galene player"'})

    def csrf(request: Request) -> None:
        if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "player-ui":
            raise HTTPException(403, "Forbidden")

    def guard(fn):
        @functools.wraps(fn)
        async def inner(*a, **kw):
            try:
                return await fn(*a, **kw)
            except (ChannelError, LibraryError, galene_ws.GaleneError) as e:
                code = getattr(e, "status", 400) or 400
                raise HTTPException(code if 400 <= code < 600 else 502, e.message) from None
        return inner

    deps = [Depends(auth), Depends(csrf)]

    # --- состояние и события
    @app.get("/api/state", dependencies=[Depends(auth)])
    async def api_state():
        return {"info": hub.info(), **hub.state_payload(), "library": hub.library.list(),
                "schedules": hub.scheduler.to_list(), "log": list(hub.logbuf)[-100:], "rooms": await run_in_threadpool(hub.rooms)}

    @app.get("/api/events", dependencies=[Depends(auth)])
    async def api_events(request: Request):
        q: asyncio.Queue = asyncio.Queue(maxsize=200)

        async def gen():
            hub.subs.add(q)
            try:
                yield "retry: 2000\n\n"
                snapshot = [("info", hub.info()), ("state", hub.state_payload()), ("library", hub.library.list()),
                            ("schedules", hub.scheduler.to_list()), ("logs", list(hub.logbuf)[-100:])]
                for ev, data in snapshot:
                    yield f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                while True:
                    try:
                        ev, data = await asyncio.wait_for(q.get(), 15)
                        yield f"event: {ev}\ndata: {data}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                    if await request.is_disconnected():
                        break
            finally:
                hub.subs.discard(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/rooms", dependencies=[Depends(auth)])
    async def api_rooms():
        hub.rooms_cache = (0.0, hub.rooms_cache[1])
        rooms = await run_in_threadpool(hub.rooms)
        return {"rooms": rooms, "error": hub.rooms_error, "admin": galene_ws.admin_configured()}

    @app.get("/api/quality/{room:path}", dependencies=[Depends(auth)])
    async def api_quality(room: str):
        """Якість зв'язку всіх учасників кімнати за даними Galène (/.stats)."""
        ch = hub.channels.get(room)
        if ch is None:
            raise HTTPException(404, "Такого каналу немає")
        names, me = ch.participants()
        try:
            raw = await run_in_threadpool(galene_ws.group_stats, room)
        except galene_ws.GaleneError as e:
            return {"room": room, "participants": [], "error": e.message}
        out = []
        for c in raw:
            out.append({"id": c["id"], "name": names.get(c["id"], ""), "self": c["id"] == me,
                        "up": c["up"], "down": c["down"]})
        out.sort(key=lambda p: (not p["self"], (p["name"] or "~").lower()))
        return {"room": room, "participants": out, "error": ""}

    # --- каналы
    class ChannelIn(BaseModel):
        room: str
        username: str | None = None
        password: str | None = None

    @app.post("/api/channels", dependencies=deps)
    @guard
    async def api_channel_create(b: ChannelIn):
        ch = hub.get_channel(b.room.strip(), create=True)
        if b.username is not None:
            ch.profile["username"] = b.username.strip()[:64] or "Плеєр"
        if b.password is not None:
            ch.profile["password"] = b.password
        hub.changed(save=True)
        return ch.snapshot()

    @app.delete("/api/channels/{room:path}", dependencies=deps)
    @guard
    async def api_channel_delete(room: str):
        await hub.delete_channel(room)
        return {"ok": True}

    class PlaylistIn(BaseModel):
        items: list[dict]
        index: int | None = None

    @app.put("/api/playlist/{room:path}", dependencies=deps)
    @guard
    async def api_playlist(room: str, b: PlaylistIn):
        ch = hub.get_channel(room)
        await ch.set_playlist(b.items, b.index)
        return ch.snapshot()

    class AppendIn(BaseModel):
        items: list[dict]
        play: bool = False

    @app.post("/api/playlist/{room:path}/append", dependencies=deps)
    @guard
    async def api_playlist_append(room: str, b: AppendIn):
        ch = hub.get_channel(room)
        first = await ch.append(b.items)
        if b.play:
            await ch.play(first)
        return ch.snapshot()

    class CmdIn(BaseModel):
        cmd: str
        index: int | None = None
        position: float | None = None
        value: float | None = None
        loop_playlist: bool | None = None
        loop_item: bool | None = None

    @app.post("/api/cmd/{room:path}", dependencies=deps)
    @guard
    async def api_cmd(room: str, b: CmdIn):
        ch = hub.get_channel(room)
        c = b.cmd
        if c == "play":
            await (ch.resume() if (b.index is None and b.position is None and ch.status == "paused") else ch.play(b.index, b.position))
        elif c == "pause":
            await ch.pause()
        elif c == "stop":
            await ch.stop()
        elif c == "seek":
            if b.position is None:
                raise ChannelError("Потрібна позиція")
            await ch.seek(b.position)
        elif c == "next":
            await ch.skip(1)
        elif c == "prev":
            await ch.skip(-1)
        elif c == "volume":
            ch.set_volume(1.0 if b.value is None else b.value)
        elif c == "loop":
            ch.set_loops(b.loop_playlist, b.loop_item)
        elif c == "leave":
            await ch.stop()
            if ch._sess:
                s, ch._sess = ch._sess, None
                await s.close()
                ch.conn = "disconnected"
                hub.changed()
        else:
            raise ChannelError("Невідома команда")
        return ch.snapshot()

    # --- библиотека
    @app.get("/api/library", dependencies=[Depends(auth)])
    async def api_library(room: str = ""):
        """Без room — уся бібліотека; з room — файли цієї кімнати та спільні (без кімнати)."""
        items = hub.library.list()
        if room:
            items = [m for m in items if m.get("room", "") in ("", room)]
        return items

    def _room_arg(room: str) -> str:
        """Перевіряє назву кімнати для файла бібліотеки; порожня — спільний файл."""
        room = (room or "").strip()[:200]
        if room and (not ROOM_RE.match(room) or ".." in room):
            raise LibraryError("Некоректна назва кімнати")
        return room

    @app.post("/api/library", dependencies=deps)
    @guard
    async def api_upload(request: Request, name: str = "", room: str = ""):
        room = _room_arg(room)
        tmpdir = settings.DATA_DIR / "tmp"
        tmpdir.mkdir(parents=True, exist_ok=True)
        tmp = tmpdir / (secrets.token_hex(8) + ".part")
        limit, size = settings.MAX_UPLOAD_MB * 1024 * 1024, 0
        try:
            with open(tmp, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise LibraryError(f"Файл більший за {settings.MAX_UPLOAD_MB} МБ (MAX_UPLOAD_MB)", 413)
                    f.write(chunk)
            if size == 0:
                raise LibraryError("Порожній файл (0 байт)")
            m = await run_in_threadpool(hub.library.add, tmp, name or "без назви", "upload", room)
        finally:
            tmp.unlink(missing_ok=True)
        hub.log("info", f"завантажено «{m['name']}» ({m['size'] / 1048576:.1f} МБ, {m['duration']:.0f} с)")
        return m

    class ImportIn(BaseModel):
        url: str | None = None
        recording: str | None = None
        name: str | None = None
        room: str = ""

    @app.post("/api/library/import", dependencies=deps)
    @guard
    async def api_import(b: ImportIn):
        tmpdir = settings.DATA_DIR / "tmp"
        tmpdir.mkdir(parents=True, exist_ok=True)
        tmp = tmpdir / (secrets.token_hex(8) + ".part")
        limit = settings.MAX_UPLOAD_MB * 1024 * 1024
        try:
            if b.recording:
                if not settings.RECORDINGS_URL:
                    raise LibraryError("Сервіс записів не налаштовано (RECORDINGS_URL)", 501)
                if not re.match(r"^files/[^/\\]+/[^/\\]+$", b.recording) or ".." in b.recording:
                    raise LibraryError("Некоректний шлях запису")
                url = settings.RECORDINGS_URL + "/" + "/".join(urllib.parse.quote(p) for p in b.recording.split("/"))
                auth_pair = (settings.RECORDINGS_USER, settings.RECORDINGS_PASSWORD)
            elif b.url:
                if urllib.parse.urlparse(b.url).scheme not in ("http", "https"):
                    raise LibraryError("Підтримуються лише http:// і https:// посилання")
                url, auth_pair = b.url, None
            else:
                raise LibraryError("Потрібне посилання або запис")
            await run_in_threadpool(_download, url, tmp, auth_pair, limit)
            fallback = urllib.parse.unquote(url.rsplit("/", 1)[-1].split("?")[0]) or "запис.ogg"
            m = await run_in_threadpool(hub.library.add, tmp, b.name or fallback, "import", _room_arg(b.room))
        finally:
            tmp.unlink(missing_ok=True)
        hub.log("info", f"імпортовано «{m['name']}»")
        return m

    @app.get("/api/recordings", dependencies=[Depends(auth)])
    async def api_recordings():
        if not settings.RECORDINGS_URL:
            return {"configured": False, "sessions": []}
        try:
            return {"configured": True, "sessions": await run_in_threadpool(_recordings_get, "/api/sessions")}
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise HTTPException(502, f"Сервіс записів недоступний: {e}") from None

    class MoveIn(BaseModel):
        room: str = ""

    class RenameIn(BaseModel):
        name: str

    @app.patch("/api/library/{fid}", dependencies=deps)
    @guard
    async def api_rename(fid: str, b: RenameIn):
        return hub.library.rename(fid, b.name)

    @app.post("/api/library/{fid}/room", dependencies=deps)
    @guard
    async def api_move_file(fid: str, b: MoveIn):
        """Переносить файл в іншу кімнату (порожньо — зробити спільним)."""
        return hub.library.move(fid, _room_arg(b.room))

    @app.delete("/api/library/{fid}", dependencies=deps)
    @guard
    async def api_delete_file(fid: str):
        await hub.delete_file(fid)
        return {"ok": True}

    @app.get("/api/library/{fid}/spec.png", dependencies=[Depends(auth)])
    async def api_spec(fid: str):
        m = hub.library.get(fid)
        p = hub.library.spec_path(fid) if m else None
        if not p or not p.is_file():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/library/{fid}/audio", dependencies=[Depends(auth)])
    async def api_audio(fid: str):
        m = hub.library.get(fid)
        if not m:
            raise HTTPException(404)
        return FileResponse(hub.library.path(fid), filename=m["name"], headers={"Cache-Control": "private"})

    # --- расписание
    @app.get("/api/schedules", dependencies=[Depends(auth)])
    async def api_schedules():
        return hub.scheduler.to_list()

    @app.post("/api/schedules", dependencies=deps)
    @guard
    async def api_schedule_add(d: dict):
        return hub.scheduler.add(d)

    @app.put("/api/schedules/{sid}", dependencies=deps)
    @guard
    async def api_schedule_update(sid: str, d: dict):
        return hub.scheduler.update(sid, d)

    @app.delete("/api/schedules/{sid}", dependencies=deps)
    @guard
    async def api_schedule_delete(sid: str):
        hub.scheduler.delete(sid)
        return {"ok": True}

    @app.post("/api/schedules/{sid}/run", dependencies=deps)
    @guard
    async def api_schedule_run(sid: str):
        s = hub.scheduler.get(sid)
        if not s:
            raise ChannelError("Завдання немає", 404)
        return {"result": await hub.scheduler.fire(s, manual=True)}

    # --- страница
    www = settings.WWW_DIR

    @app.get("/", dependencies=[Depends(auth)])
    async def index():
        return FileResponse(www / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/{name}", dependencies=[Depends(auth)])
    async def static(name: str):
        if not re.match(r"^[\w.-]+$", name) or name.startswith("."):
            raise HTTPException(404)
        p = www / name
        if not p.is_file():
            raise HTTPException(404)
        return FileResponse(p, headers={"Cache-Control": "no-cache"})

    @app.exception_handler(Exception)
    async def unhandled(_req, exc):
        log.exception("необроблена помилка")
        return JSONResponse({"detail": f"Внутрішня помилка: {exc}"}, status_code=500)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not settings.AUTH_PASSWORD:
        sys.exit("AUTH_PASSWORD не задано: сервіс без пароля не запускається.")
    uvicorn.run(build_app(), host=settings.HOST, port=settings.PORT, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
