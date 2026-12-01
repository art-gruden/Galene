"""Канал = одна комната Galène: плейлист, состояние воспроизведения и соединение сервера с комнатой.

Воспроизведение целиком на сервере: браузер только отправляет команды и показывает состояние.
Звук идёт ffmpeg → PlayerTrack → aiortc → Galène, пока сервис работает, независимо от открытых страниц.
"""
from __future__ import annotations

import asyncio
import secrets
import time

import audio
import galene_ws
import settings


class ChannelError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def _num(v, default=None):
    if v is None or v == "":
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ChannelError("Час має бути числом (секунди)") from None
    if f != f or f < 0 or f > 10 ** 7:
        raise ChannelError("Час поза допустимим діапазоном")
    return f


class Channel:
    def __init__(self, hub, room: str):
        self.hub, self.room = hub, room
        self.profile = {"username": "Плеєр", "password": ""}
        self.playlist: list[dict] = []
        self.index = 0
        self.status = "idle"                      # idle | playing | paused
        self.volume = 1.0
        self.loop_playlist = False
        self.loop_item = False
        self.pos = 0.0                            # позиция в текущем элементе, когда не играет
        self.conn = "disconnected"                # disconnected | connecting | joined | publishing | error
        self.error = ""
        self.finished = False
        self.users = 0
        self.stats: dict = {}
        self._pump: audio.Pump | None = None
        self._sess: galene_ws.GaleneSession | None = None
        self._lock = asyncio.Lock()
        self._conn_lock = asyncio.Lock()
        self._idle_task: asyncio.Task | None = None
        self._reconnect_task: asyncio.Task | None = None
        self._stats_task: asyncio.Task | None = None
        self._end_pending = False
        self.resume_pending = False               # эфир шёл в момент остановки сервиса

    # ------------------------------------------------------------ данные
    def log(self, level: str, text: str) -> None:
        self.hub.log(level, f"[{self.room}] {text}")

    def item(self) -> dict | None:
        return self.playlist[self.index] if 0 <= self.index < len(self.playlist) else None

    def _meta(self, it: dict) -> dict:
        m = self.hub.library.get(it["file"])
        if not m:
            raise ChannelError("Файла немає в бібліотеці (видалено?)", 404)
        return m

    def _bounds(self, it: dict) -> tuple[float, float | None]:
        m = self._meta(it)
        dur = float(m.get("duration") or 0)
        start = min(it.get("start") or 0.0, max(dur - 0.05, 0))
        end = it.get("end")
        if end is not None and end >= dur - 0.01:
            end = None
        if end is not None and end <= start + 0.05:
            end = None
        return start, end

    def position(self) -> float:
        if self.status == "playing" and self._pump is not None:
            return self._pump.position
        return self.pos

    def snapshot(self) -> dict:
        it = self.item()
        return {
            "room": self.room, "status": self.status, "conn": self.conn, "error": self.error,
            "playlist": self.playlist, "index": self.index, "position": round(self.position(), 2),
            "uid": it["uid"] if it else "", "volume": self.volume,
            "loop_playlist": self.loop_playlist, "loop_item": self.loop_item,
            "users": self.users, "rtt_ms": self.stats.get("rtt_ms"), "loss_pct": self.stats.get("loss_pct"),
            "finished": self.finished, "username": self.profile.get("username", ""),
            "has_password": bool(self.profile.get("password")),
        }

    def participants(self) -> tuple[dict, str]:
        """Імена учасників кімнати (id → ім'я) і власний id плеєра, поки сесія відкрита."""
        sess = self._sess
        if sess is None or sess.closed:
            return {}, ""
        return ({uid: (u or {}).get("username") or "" for uid, u in sess.users.items()}, sess.id)

    def to_dict(self) -> dict:
        return {"profile": self.profile, "playlist": self.playlist, "index": self.index, "pos": round(self.position(), 2),
                "volume": self.volume, "loop_playlist": self.loop_playlist, "loop_item": self.loop_item,
                "playing": self.status == "playing"}

    def load_dict(self, d: dict) -> None:
        p = d.get("profile") or {}
        self.profile = {"username": str(p.get("username") or "Плеєр")[:64], "password": str(p.get("password") or "")}
        self.playlist = [i for i in (d.get("playlist") or []) if isinstance(i, dict) and i.get("file")]
        for i in self.playlist:
            i.setdefault("uid", secrets.token_hex(6))
        self.index = min(max(int(d.get("index") or 0), 0), max(len(self.playlist) - 1, 0))
        self.pos = float(d.get("pos") or 0)
        self.volume = float(d.get("volume") or 1.0)
        self.loop_playlist = bool(d.get("loop_playlist"))
        self.loop_item = bool(d.get("loop_item"))
        self.resume_pending = bool(d.get("playing"))

    # ------------------------------------------------------------ плейлист
    def clean_items(self, items: list) -> list[dict]:
        out, seen = [], set()
        for raw in items or []:
            if not isinstance(raw, dict):
                raise ChannelError("Некоректний елемент плейлиста")
            fid = str(raw.get("file") or "")
            if not self.hub.library.get(fid):
                raise ChannelError(f"Файла «{fid}» немає в бібліотеці", 404)
            start, end = _num(raw.get("start"), 0.0), _num(raw.get("end"), None)
            if end is not None and end <= start:
                raise ChannelError("Кінець фрагмента має бути більшим за початок")
            uid = str(raw.get("uid") or "")
            if not uid or uid in seen:
                uid = secrets.token_hex(6)
            seen.add(uid)
            out.append({"uid": uid, "file": fid, "start": start, "end": end})
        if len(out) > 500:
            raise ChannelError("У плейлисті не більше ніж 500 елементів")
        return out

    async def set_playlist(self, items: list, index: int | None = None) -> None:
        new = self.clean_items(items)
        async with self._lock:
            cur = self.item()
            cur_uid = cur["uid"] if cur else None
            old_range = (cur.get("start"), cur.get("end")) if cur else None
            self.playlist = new
            if index is not None:
                self.index = min(max(int(index), 0), max(len(new) - 1, 0))
                if self.status == "idle":
                    self.pos = new[self.index]["start"] if new else 0.0
            elif cur_uid:
                pos = next((n for n, i in enumerate(new) if i["uid"] == cur_uid), None)
                if pos is not None:
                    self.index = pos
                    ni = new[pos]
                    if self.status == "playing" and old_range != (ni.get("start"), ni.get("end")):
                        p = min(max(self.position(), ni.get("start") or 0.0), ni["end"] if ni.get("end") else 1e9)
                        await self._start_pump(p)
                else:                              # текущий элемент удалён
                    self.index = min(self.index, max(len(new) - 1, 0))
                    if not new:
                        await self._stop_locked()
                    elif self.status == "playing":
                        await self._start_pump(new[self.index].get("start") or 0.0)
                    else:
                        self.pos = new[self.index].get("start") or 0.0
            else:
                self.index = min(self.index, max(len(new) - 1, 0))
        self.hub.changed(save=True)

    async def append(self, items: list) -> int:
        """Додає в кінець плейлиста (атомарно, не затираючи паралельні правки). Повертає індекс першого нового."""
        new = self.clean_items(items)
        async with self._lock:
            first = len(self.playlist)
            if first + len(new) > 500:
                raise ChannelError("У плейлисті не більше ніж 500 елементів")
            seen = {i["uid"] for i in self.playlist}
            for i in new:
                if i["uid"] in seen:
                    i["uid"] = secrets.token_hex(6)
            self.playlist.extend(new)
            if first == 0:
                self.pos = new[0].get("start") or 0.0
        self.hub.changed(save=True)
        return first

    # ------------------------------------------------------------ транспорт
    async def play(self, index: int | None = None, position: float | None = None) -> None:
        async with self._lock:
            if not self.playlist:
                raise ChannelError("Плейлист порожній")
            if index is not None:
                if not 0 <= index < len(self.playlist):
                    raise ChannelError("Немає такого елемента плейлиста")
                self.index = index
                if position is None:
                    position = self.playlist[index].get("start") or 0.0
            it = self.item()
            self._meta(it)
            if position is None:
                position = self.pos if (self.pos and not self.finished and self.status != "playing") else (it.get("start") or 0.0)
            await self._ensure_publishing()
            await self._start_pump(position)
            self.status, self.finished, self.error = "playing", False, ""
            self._cancel_idle()
            self.log("info", f"▶ {self.hub.library.name(it['file'])} з {position:.1f} с")
        self.hub.changed(save=True)

    async def pause(self) -> None:
        async with self._lock:
            if self.status != "playing":
                return
            self.pos = self.position()
            await self._close_pump()
            self.status = "paused"
            self._schedule_idle(settings.PAUSE_KEEP_SEC, leave_only=True)
        self.hub.changed(save=True)

    async def resume(self) -> None:
        if self.status == "paused":
            await self.play(position=self.pos)
        elif self.status == "idle":
            await self.play()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()
        self.hub.changed(save=True)

    async def _stop_locked(self) -> None:
        was = self.status
        await self._close_pump()
        it = self.item()
        self.status, self.pos = "idle", (it.get("start") or 0.0) if it else 0.0
        if was != "idle":
            self.log("info", "■ зупинено")
        self._schedule_idle(settings.IDLE_UNPUBLISH_SEC)

    async def seek(self, t: float) -> None:
        async with self._lock:
            it = self.item()
            if not it:
                raise ChannelError("Плейлист порожній")
            start, end = self._bounds(it)
            dur = float(self._meta(it).get("duration") or 0)
            limit = end if end is not None else dur
            t = max(min(t, limit - 0.05), start) if limit > 0.1 else max(t, 0.0)
            if self.status == "playing":
                await self._start_pump(t)
            else:
                self.pos = t
                self.finished = False
        self.hub.changed(save=False)

    async def skip(self, delta: int) -> None:
        async with self._lock:
            if not self.playlist:
                return
            n = len(self.playlist)
            if delta < 0 and self.status == "playing" and self.position() - (self.item().get("start") or 0.0) > 3:
                new = self.index                    # «назад» в середине трека = к началу трека
            else:
                new = self.index + delta
                if new >= n:
                    new = 0 if self.loop_playlist else n - 1
                if new < 0:
                    new = n - 1 if self.loop_playlist else 0
            self.index = new
            start = self.playlist[new].get("start") or 0.0
            if self.status == "playing":
                await self._start_pump(start)
            else:
                self.pos = start
        self.hub.changed(save=True)

    def set_volume(self, v: float) -> None:
        if not 0.0 <= v <= 2.0:
            raise ChannelError("Гучність 0…2")
        self.volume = v
        self.hub.changed(save=True)

    def set_loops(self, loop_playlist: bool | None, loop_item: bool | None) -> None:
        if loop_playlist is not None:
            self.loop_playlist = bool(loop_playlist)
        if loop_item is not None:
            self.loop_item = bool(loop_item)
        self.hub.changed(save=True)

    # ------------------------------------------------------------ воспроизведение
    async def _close_pump(self) -> None:
        p, self._pump = self._pump, None
        if p:
            await p.close()
        self._end_pending = False

    async def _start_pump(self, position: float) -> None:
        it = self.item()
        meta = self._meta(it)
        start, end = self._bounds(it)
        position = max(position, 0.0)
        if position < start - 0.001 and (it.get("start") or 0.0) > 0:
            position = start
        old = self._pump
        self._pump = audio.Pump(str(self.hub.library.path(it["file"])), position, end, settings.FFMPEG)
        self._end_pending = False
        self.pos = position
        if old:
            await old.close()
        _ = meta

    def pull_frame(self) -> bytes:
        """Викликається треком кожні 20 мс (у потоці подій): наступний кадр PCM або тиша."""
        p = self._pump
        if self.status != "playing" or p is None:
            return audio.SILENCE
        d = p.pull()
        if d is None:
            if not self._end_pending:
                self._end_pending = True
                asyncio.ensure_future(self._item_ended(p))
            return audio.SILENCE
        if not d:
            return audio.SILENCE
        return audio.apply_gain(d, self.volume)

    async def _item_ended(self, pump: audio.Pump) -> None:
        async with self._lock:
            self._end_pending = False
            if pump is not self._pump or self.status != "playing":
                return
            it = self.item()
            if pump.error and pump.delivered == 0:
                self.error = f"не вдалося відтворити «{self.hub.library.name(it['file'])}»: {pump.error}"
                self.log("error", self.error)
                await self._stop_locked()
                self.hub.changed(save=True)
                return
            if pump.delivered == 0:                 # пустой фрагмент: не зацикливаемся
                await self._stop_locked()
                self.hub.changed(save=True)
                return
            try:
                if self.loop_item:
                    await self._start_pump(it.get("start") or 0.0)
                elif self.index + 1 < len(self.playlist):
                    self.index += 1
                    await self._start_pump(self.item().get("start") or 0.0)
                elif self.loop_playlist and self.playlist:
                    self.index = 0
                    await self._start_pump(self.item().get("start") or 0.0)
                else:
                    self.index = 0
                    await self._stop_locked()
                    self.finished = True
                    self.log("info", "плейлист завершився")
            except ChannelError as e:
                self.error = e.message
                self.log("error", e.message)
                await self._stop_locked()
        self.hub.changed(save=True)

    # ------------------------------------------------------------ соединение с Galène
    async def _credentials(self) -> dict:
        name = (self.profile.get("username") or "Плеєр").strip()
        if self.profile.get("password"):
            return {"username": name, "password": self.profile["password"]}
        if galene_ws.admin_configured():
            token = await asyncio.to_thread(galene_ws.create_token, self.room, name)
            return {"token": token}
        raise galene_ws.GaleneError("Для входу в кімнату потрібен пароль плеєра (налаштування каналу) або адмін-доступ Galène "
                                    "(GALENE_ADMIN_PASSWORD у /etc/galene-player.env)")

    async def _ensure_publishing(self) -> None:
        async with self._conn_lock:
            s = self._sess
            if s and not s.closed and s.publishing:
                return
            self.conn, self.error = "connecting", ""
            self.hub.changed()
            try:
                if s and not s.closed:               # в комнате, но звук снят (после паузы/окончания)
                    try:
                        await s.publish(audio.PlayerTrack(self))
                        self.conn = "publishing"
                        self._start_stats()
                        self.hub.changed()
                        return
                    except galene_ws.GaleneError:
                        await s.close()
                        self._sess = None
                cred = await self._credentials()
                sess = galene_ws.GaleneSession(on_close=self._on_session_closed, log=lambda lv, tx: self.log(lv, tx))
                await sess.connect(self.room, **cred)
                self.conn = "joined"
                self._sess = sess
                self.hub.changed()
                await sess.publish(audio.PlayerTrack(self))
                self.conn = "publishing"
                self.log("info", f"у кімнаті як «{sess.username}», звук публікується")
                self._start_stats()
            except galene_ws.GaleneError as e:
                self.conn, self.error = "error", e.message
                self.log("error", f"Galène: {e.message}")
                if self._sess:
                    await self._sess.close()
                    self._sess = None
                self.hub.changed()
                raise ChannelError(e.message, 502) from None
            self.hub.changed()

    def _start_stats(self) -> None:
        if self._stats_task is None or self._stats_task.done():
            self._stats_task = asyncio.ensure_future(self._stats_loop())

    async def _stats_loop(self) -> None:
        try:
            while self._sess and not self._sess.closed:
                self.users = max(len(self._sess.users) - 1, 0)
                self.stats = await self._sess.stats()
                self.hub.changed()
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise
        finally:
            self.stats = {}

    async def _on_session_closed(self, sess: galene_ws.GaleneSession, reason: str) -> None:
        if sess is not self._sess:
            return
        self._sess = None
        self.conn, self.users, self.stats = "disconnected", 0, {}
        self.hub.changed()
        if self.status in ("playing", "paused"):
            self.log("warn", f"зв'язок із кімнатою втрачено ({reason}), перепідключаюся")
            if self._reconnect_task is None or self._reconnect_task.done():
                self._reconnect_task = asyncio.ensure_future(self._reconnect())
        else:
            self.log("info", f"вийшов із кімнати ({reason})")

    async def _reconnect(self) -> None:
        for delay in (2, 5, 10, 20, 30, 30, 30, 60, 60, 60):
            await asyncio.sleep(delay)
            if self.status not in ("playing", "paused"):
                return
            try:
                await self._ensure_publishing()
                self.log("info", "перепідключився до кімнати, відтворення триває")
                return
            except ChannelError:
                continue
        self.log("error", "не вдалося повернутися в кімнату, відтворення зупинено")
        async with self._lock:
            await self._stop_locked()
        self.hub.changed(save=True)

    def _cancel_idle(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    def _schedule_idle(self, first: float, leave_only: bool = False) -> None:
        self._cancel_idle()
        self._idle_task = asyncio.ensure_future(self._idle_watch(first, leave_only))

    async def _idle_watch(self, first: float, leave_only: bool) -> None:
        """Після завершення: зняти потік, потім вийти з кімнати (щоб «Плеєр» не висів у списку учасників)."""
        try:
            await asyncio.sleep(first)
            if self.status == "playing":
                return
            s = self._sess
            if not leave_only and s and not s.closed:
                await s.unpublish()
                if not s.closed:
                    self.conn = "joined"
                    self.hub.changed()
            await asyncio.sleep(0 if leave_only else settings.IDLE_LEAVE_SEC)
            if self.status == "playing" or (self.status == "paused" and not leave_only):
                return
            s = self._sess
            if s and not s.closed:
                self._sess = None
                self.conn, self.users, self.stats = "disconnected", 0, {}
                self.log("info", "вийшов із кімнати (простій)")
                self.hub.changed()
                await s.close()
        except asyncio.CancelledError:
            raise

    async def shutdown(self) -> None:
        self._cancel_idle()
        for t in (self._reconnect_task, self._stats_task):
            if t and not t.done():
                t.cancel()
        async with self._lock:
            await self._close_pump()
        s, self._sess = self._sess, None
        if s:
            await s.unpublish()
            await s.close()
