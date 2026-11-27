"""Расписание: запуск выбранной записи/плейлиста в комнате в заданное время (один раз, ежедневно, по дням недели)."""
from __future__ import annotations

import asyncio
import re
import secrets
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

import settings
from channel import ChannelError

UTC = timezone.utc
ROOM_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,63}$")
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def tz() -> ZoneInfo:
    try:
        return ZoneInfo(settings.DISPLAY_TZ)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def next_occurrence(s: dict, after: datetime, zone: ZoneInfo | None = None) -> datetime | None:
    """Ближайшее срабатывание строго позже `after` (UTC) или None (для одноразового, которое прошло)."""
    zone = zone or tz()
    m = TIME_RE.match(s.get("time") or "")
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    kind = s.get("recurrence")
    if kind == "once":
        try:
            d = date.fromisoformat(s.get("date") or "")
        except ValueError:
            return None
        dt = datetime.combine(d, dtime(h, mi), tzinfo=zone)
        return dt if dt.astimezone(UTC) > after else None
    days = set(s.get("weekdays") or []) if kind == "weekly" else set(range(7))
    if not days:
        return None
    start = after.astimezone(zone).date()
    for off in range(0, 9):
        d = start + timedelta(days=off)
        if d.weekday() not in days:
            continue
        dt = datetime.combine(d, dtime(h, mi), tzinfo=zone)
        if dt.astimezone(UTC) > after:
            return dt
    return None


class Scheduler:
    def __init__(self, hub):
        self.hub = hub
        self.items: list[dict] = []
        self._task: asyncio.Task | None = None
        self._running: set[asyncio.Task] = set()
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------ данные
    def load(self, items: list) -> None:
        self.items = [i for i in (items or []) if isinstance(i, dict) and i.get("id")]

    def to_list(self) -> list[dict]:
        zone = tz()
        out = []
        for s in self.items:
            d = dict(s)
            nr = self.next_run(s) if s.get("enabled") else None
            d["next_run"] = nr.astimezone(zone).isoformat(timespec="minutes") if nr else None
            d["next_run_ts"] = nr.timestamp() if nr else None
            out.append(d)
        out.sort(key=lambda d: (d["next_run_ts"] is None, d["next_run_ts"] or 0, d.get("name", "")))
        return out

    def get(self, sid: str) -> dict | None:
        return next((s for s in self.items if s["id"] == sid), None)

    def next_run(self, s: dict) -> datetime | None:
        base = parse_iso(s.get("handled_until")) or datetime.now(UTC)
        return next_occurrence(s, base)

    def clean(self, d: dict, old: dict | None = None) -> dict:
        room = str(d.get("room") or "").strip()
        if not ROOM_RE.match(room) or ".." in room:
            raise ChannelError("Укажите комнату")
        items = self.hub.get_channel(room, create=True).clean_items(d.get("items") or [])
        if not items:
            raise ChannelError("Выберите хотя бы один файл для воспроизведения")
        rec = d.get("recurrence")
        if rec not in ("once", "daily", "weekly"):
            raise ChannelError("Повтор: once, daily или weekly")
        t = str(d.get("time") or "").strip()
        if not TIME_RE.match(t):
            raise ChannelError("Время в формате ЧЧ:ММ")
        h, mi = TIME_RE.match(t).groups()
        out = {
            "id": (old or {}).get("id") or secrets.token_hex(5),
            "name": str(d.get("name") or "").strip()[:100] or "Без названия",
            "enabled": bool(d.get("enabled", True)),
            "room": room, "items": items, "recurrence": rec, "time": f"{int(h):02d}:{mi}",
            "date": "", "weekdays": [],
            "when_busy": d.get("when_busy") if d.get("when_busy") in ("skip", "interrupt") else "skip",
            "loop_playlist": bool(d.get("loop_playlist")),
            "volume": min(max(float(d.get("volume") or 1.0), 0.0), 2.0),
            "created": (old or {}).get("created") or datetime.now(UTC).isoformat(timespec="seconds"),
            "last_run": (old or {}).get("last_run"), "last_result": (old or {}).get("last_result", ""),
        }
        if rec == "once":
            try:
                date.fromisoformat(str(d.get("date") or ""))
            except ValueError:
                raise ChannelError("Укажите дату") from None
            out["date"] = str(d["date"])
        if rec == "weekly":
            days = sorted({int(x) for x in (d.get("weekdays") or []) if str(x).isdigit() and 0 <= int(x) <= 6})
            if not days:
                raise ChannelError("Выберите дни недели")
            out["weekdays"] = days
        # события до момента сохранения не срабатывают: «позавчерашнее» задание не стартует задним числом
        out["handled_until"] = datetime.now(UTC).isoformat(timespec="seconds")
        changed = old is None or old.get("date") != out["date"] or old.get("time") != out["time"] or old.get("recurrence") != rec
        if rec == "once" and changed and not self.next_run(out):
            raise ChannelError("Это время уже прошло — выберите будущее")
        return out

    def add(self, d: dict) -> dict:
        s = self.clean(d)
        self.items.append(s)
        self.hub.log("info", f"расписание «{s['name']}» создано")
        self.hub.changed(save=True)
        return s

    def update(self, sid: str, d: dict) -> dict:
        old = self.get(sid)
        if not old:
            raise ChannelError("Задания нет", 404)
        s = self.clean(d, old)
        self.items[self.items.index(old)] = s
        self.hub.changed(save=True)
        return s

    def delete(self, sid: str) -> None:
        s = self.get(sid)
        if not s:
            raise ChannelError("Задания нет", 404)
        self.items.remove(s)
        self.hub.changed(save=True)

    def uses_file(self, fid: str) -> list[str]:
        return [s["name"] for s in self.items if any(i["file"] == fid for i in s["items"])]

    # ------------------------------------------------------------ запуск
    async def fire(self, s: dict, manual: bool = False) -> str:
        async with self._locks.setdefault(s["room"], asyncio.Lock()):      # задания одной комнаты — по очереди
            return await self._fire(s, manual)

    async def _fire(self, s: dict, manual: bool) -> str:
        ch = self.hub.get_channel(s["room"], create=True)
        label = f"расписание «{s['name']}»" + (" (запуск вручную)" if manual else "")
        if ch.status == "playing" and s.get("when_busy") != "interrupt":
            res = "пропущено: в комнате уже идёт воспроизведение"
            self.hub.log("warn", f"{label}: {res}")
        else:
            try:
                if ch.status != "idle":
                    await ch.stop()
                await ch.set_playlist(s["items"], index=0)
                ch.volume = s.get("volume", 1.0)
                ch.set_loops(bool(s.get("loop_playlist")), False)
                await ch.play(index=0)
                res = "запущено"
                self.hub.log("info", f"{label}: запущено в комнате {s['room']}")
            except ChannelError as e:
                res = f"ошибка: {e.message}"
                self.hub.log("error", f"{label}: {res}")
        s["last_run"] = datetime.now(UTC).isoformat(timespec="seconds")
        s["last_result"] = res
        self.hub.changed(save=True)
        return res

    async def tick(self) -> None:
        now = datetime.now(UTC)
        for s in list(self.items):
            if not s.get("enabled"):
                continue
            nr = self.next_run(s)
            if not nr or now < nr.astimezone(UTC):
                continue
            s["handled_until"] = nr.astimezone(UTC).isoformat(timespec="seconds")
            late = (now - nr.astimezone(UTC)).total_seconds()
            if late <= settings.SCHEDULE_GRACE_SEC:
                t = asyncio.ensure_future(self.fire(s))
                self._running.add(t)
                t.add_done_callback(self._running.discard)
            else:
                s["last_result"] = f"пропущено: сервис был недоступен в {nr.astimezone(tz()).strftime('%d.%m %H:%M')}"
                s["last_run"] = s.get("last_run")
                self.hub.log("warn", f"расписание «{s['name']}»: {s['last_result']}")
            self.hub.changed(save=True)

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001
                self.hub.log("error", f"планировщик: {type(e).__name__}: {e}")
            await asyncio.sleep(1)

    def start(self) -> None:
        self._task = asyncio.ensure_future(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
