"""Клиент протокола Galène (версия 2) на Python: вход в комнату и публикация аудиотрека через aiortc.

Сервер ведёт себя как обычный участник комнаты («Плеер»): остальные видят его поток и слышат звук.
Сигнализация та же, что в браузерном клиенте: handshake → join → offer/answer/ice.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.sdp import candidate_from_sdp

import settings


class GaleneError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- admin API
def _ctx():
    if not settings.GALENE_URL.startswith("https://"):
        return None
    c = ssl.create_default_context()
    if not settings.GALENE_TLS_VERIFY:
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
    return c


def admin_configured() -> bool:
    return bool(settings.GALENE_ADMIN_PASSWORD)


def _admin_api(method: str, path: str, body=None):
    import base64

    raw = f"{settings.GALENE_ADMIN_USER}:{settings.GALENE_ADMIN_PASSWORD}".encode()
    hdrs = {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    data = None
    if body is not None:
        data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(f"{settings.GALENE_URL}/galene-api/v0{path}", data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=10, context=_ctx()) as r:
            payload = r.read()
            return (json.loads(payload) if payload else None), r.headers
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise GaleneError("Galène відхилила адмін-логін (GALENE_ADMIN_USER/GALENE_ADMIN_PASSWORD)", 401) from None
        raise GaleneError((e.read().decode("utf-8", "replace").strip()[:200] or e.reason), e.code) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise GaleneError(f"Galène недоступна: {e}") from None


def list_rooms() -> list[str]:
    if not admin_configured():
        return []
    data, _ = _admin_api("GET", "/.groups/")
    return sorted(str(x).strip("/") for x in (data or []))


def group_stats(group: str) -> list[dict]:
    """Статистика учасників кімнати з адмін-API Galène (/.stats): RTT, втрати, бітрейт по кожному потоку.

    up — те, що учасник відправляє на сервер, down — те, що сервер відправляє учаснику.
    """
    if not admin_configured():
        return []
    data, _ = _admin_api("GET", "/.stats")
    for g in (data or []):
        if (g or {}).get("name") != group:
            continue
        out = []
        for c in (g.get("clients") or []):
            out.append({"id": c.get("id", ""),
                        "up": _conn_stats(c.get("up")), "down": _conn_stats(c.get("down"))})
        return out
    return []


def _conn_stats(conns) -> dict | None:
    """Зводить усі доріжки напрямку в одне: сумарний бітрейт, найгірші втрати, середній RTT."""
    tracks = [t for c in (conns or []) for t in (c.get("tracks") or [])]
    if not tracks:
        return None
    rtts = [t["rtt"] for t in tracks if t.get("rtt")]
    return {"kbps": round(sum(t.get("bitrate") or 0 for t in tracks) / 1000),
            "loss_pct": round(max((t.get("loss") or 0) for t in tracks) * 100, 1),
            "rtt_ms": round(sum(rtts) / len(rtts)) if rtts else None,
            "tracks": len(tracks)}


def create_token(group: str, username: str, hours: int = 24) -> str:
    """Токен входу для сервера-плеєра: права «показ звуку» без пароля."""
    exp = (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"username": username, "permissions": ["present", "message"], "expires": exp}
    _, hdrs = _admin_api("POST", f"/.groups/{urllib.parse.quote(group)}/.tokens/", body)
    token = (hdrs.get("Location") or "").rstrip("/").rsplit("/", 1)[-1]
    if not token:
        raise GaleneError("Galène не повернула токен входу")
    return token


def ws_url() -> str:
    base = settings.GALENE_URL
    return ("wss://" if base.startswith("https://") else "ws://") + base.split("://", 1)[1] + "/ws"


def _local_galene() -> bool:
    host = urllib.parse.urlparse(settings.GALENE_URL).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1")


# ---------------------------------------------------------------- сессия
class GaleneSession:
    def __init__(self, on_close=None, log=None):
        self.id = secrets.token_hex(16)
        self.ws = None
        self.group = ""
        self.username = ""
        self.permissions: list[str] = []
        self.rtc_config: dict = {}
        self.users: dict[str, dict] = {}
        self.pc: RTCPeerConnection | None = None
        self.up_id = ""
        self.closed = False
        self._on_close = on_close
        self._log = log or (lambda level, text: None)
        self._reader: asyncio.Task | None = None
        self._join_fut: asyncio.Future | None = None
        self._hand_fut: asyncio.Future | None = None
        self._answer_fut: asyncio.Future | None = None
        self._remote_ice: list = []
        self._last_msg = 0.0

    # --- соединение
    async def connect(self, group: str, *, username: str = "", password: str = "", token: str = "", timeout: float = 15):
        from websockets.asyncio.client import connect

        loop = asyncio.get_running_loop()
        url = ws_url()
        try:
            self.ws = await connect(url, ssl=_ctx() if url.startswith("wss://") else None, open_timeout=timeout,
                                    max_size=2 ** 22, ping_interval=None, close_timeout=2)
        except Exception as e:  # noqa: BLE001
            raise GaleneError(f"Не вдалося підключитися до Galène (WebSocket {url}): {e}") from None
        self._hand_fut = loop.create_future()
        self._join_fut = loop.create_future()
        self._reader = asyncio.ensure_future(self._read_loop())
        await self._send({"type": "handshake", "version": ["2"], "id": self.id})
        try:
            await asyncio.wait_for(self._hand_fut, timeout)
        except asyncio.TimeoutError:
            await self.close()
            raise GaleneError("Galène не відповіла на handshake") from None
        msg = {"type": "join", "kind": "join", "group": group}
        if token:
            msg["token"] = token
        else:
            msg["username"], msg["password"] = username, password
        await self._send(msg)
        try:
            await asyncio.wait_for(self._join_fut, timeout)
        except asyncio.TimeoutError:
            await self.close()
            raise GaleneError("Galène не відповіла на вхід у кімнату") from None
        except GaleneError:
            await self.close()
            raise
        return self.permissions

    async def _send(self, m: dict):
        if self.ws is None or self.closed:
            raise GaleneError("з'єднання з Galène закрито")
        await self.ws.send(json.dumps(m))

    async def _read_loop(self):
        reason = "з'єднання закрито"
        try:
            async for raw in self.ws:
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                await self._on_message(m)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            reason = f"{type(e).__name__}: {e}"
        finally:
            if not self.closed:
                await self._finish(reason)

    async def _on_message(self, m: dict):
        t = m.get("type")
        if t == "ping":
            await self._send({"type": "pong"})
        elif t == "handshake":
            v = m.get("version")
            ok = "2" in v if isinstance(v, list) else str(v) == "2"
            if self._hand_fut and not self._hand_fut.done():
                if ok:
                    self._hand_fut.set_result(True)
                else:
                    self._hand_fut.set_exception(GaleneError(f"Galène не підтримує протокол версії 2 ({v})"))
        elif t == "joined":
            k = m.get("kind")
            if k == "join":
                self.group, self.username = m.get("group", ""), m.get("username", "")
                self.permissions = m.get("permissions") or []
                self.rtc_config = m.get("rtcConfiguration") or {}
                if self._join_fut and not self._join_fut.done():
                    self._join_fut.set_result(True)
            elif k == "change":
                self.permissions = m.get("permissions") or []
            elif k == "fail":
                if self._join_fut and not self._join_fut.done():
                    self._join_fut.set_exception(GaleneError(m.get("value") or m.get("error") or "вхід у кімнату не вдався", 403))
            elif k == "leave":
                await self._finish("Galène вивела з кімнати")
        elif t == "user":
            if m.get("kind") == "delete":
                self.users.pop(m.get("id"), None)
            else:
                self.users[m.get("id")] = {"username": m.get("username"), "permissions": m.get("permissions") or []}
        elif t == "answer" and m.get("id") == self.up_id:
            if self._answer_fut and not self._answer_fut.done():
                self._answer_fut.set_result(m.get("sdp"))
        elif t == "ice" and m.get("id") == self.up_id:
            await self._add_ice(m.get("candidate"))
        elif t in ("abort", "close") and m.get("id") == self.up_id:
            self._log("warn", "Galène закрила потік плеєра")
            await self._finish("Galène закрила потік")
        elif t == "renegotiate" and m.get("id") == self.up_id:
            await self._finish("Galène запросила переузгодження (ICE)")
        elif t == "usermessage" and m.get("kind") in ("error", "warning"):
            self._log("warn", f"Galène: {m.get('value')}")
        elif t == "offer":                       # входящие потоки нам не нужны
            try:
                await self._send({"type": "abort", "id": m.get("id")})
            except GaleneError:
                pass

    async def _add_ice(self, cand):
        if not cand or not cand.get("candidate"):
            return
        if self.pc is None or self.pc.remoteDescription is None:
            self._remote_ice.append(cand)
            return
        try:
            c = candidate_from_sdp(cand["candidate"].split(":", 1)[-1])
            c.sdpMid, c.sdpMLineIndex = cand.get("sdpMid"), cand.get("sdpMLineIndex")
            await self.pc.addIceCandidate(c)
        except Exception:  # noqa: BLE001
            pass

    # --- публикация
    def _ice_servers(self) -> list[RTCIceServer]:
        mode = settings.PLAYER_ICE or ("none" if _local_galene() else "auto")
        if mode == "none":
            return []
        out = []
        for s in self.rtc_config.get("iceServers") or []:
            urls = s.get("urls")
            if not urls:
                continue
            out.append(RTCIceServer(urls=urls, username=s.get("username"), credential=s.get("credential")))
        return out

    async def publish(self, track, label: str = "video", timeout: float = 25):
        if "present" not in self.permissions:
            raise GaleneError("у плеєра немає права «present» у цій кімнаті (потрібна роль «Учасник» або токен із present)", 403)
        loop = asyncio.get_running_loop()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=self._ice_servers()))
        self.pc = pc
        self.up_id = secrets.token_hex(16)
        self._answer_fut = loop.create_future()
        pc.addTransceiver(track, direction="sendonly")
        state_fut = loop.create_future()

        @pc.on("connectionstatechange")
        async def _state():
            if pc is not self.pc:                       # старое соединение, закрытое намеренно
                return
            s = pc.connectionState
            if s == "connected" and not state_fut.done():
                state_fut.set_result(True)
            elif s in ("failed", "closed") and not self.closed:
                if not state_fut.done():
                    state_fut.set_exception(GaleneError("не вдалося встановити медіаз'єднання (ICE)"))
                else:
                    await self._finish("медіаз'єднання втрачено")

        await pc.setLocalDescription(await pc.createOffer())
        await self._send({"type": "offer", "source": self.id, "username": self.username, "kind": "", "id": self.up_id,
                          "replace": None, "label": label, "sdp": pc.localDescription.sdp})
        try:
            sdp = await asyncio.wait_for(self._answer_fut, timeout)
            await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="answer"))
            for c in self._remote_ice:
                await self._add_ice(c)
            self._remote_ice.clear()
            await asyncio.wait_for(state_fut, timeout)
        except asyncio.TimeoutError:
            await self.close()
            raise GaleneError("Galène не відповіла на публікацію звуку (тайм-аут)") from None
        except Exception:
            await self.close()
            raise

    async def unpublish(self):
        if self.pc is not None:
            pc, self.pc = self.pc, None
            try:
                await self._send({"type": "close", "id": self.up_id})
            except GaleneError:
                pass
            self.up_id = ""
            try:
                await pc.close()
            except Exception:  # noqa: BLE001
                pass

    @property
    def publishing(self) -> bool:
        return self.pc is not None and self.pc.connectionState == "connected" and not self.closed

    async def stats(self) -> dict:
        """RTT і втрати за даними RTCP-звітів отримувача (Galène)."""
        if not self.publishing:
            return {}
        try:
            report = await self.pc.getStats()
        except Exception:  # noqa: BLE001
            return {}
        for st in report.values():
            if getattr(st, "type", "") == "remote-inbound-rtp":
                rtt = getattr(st, "roundTripTime", None)
                lost = getattr(st, "fractionLost", None)
                return {"rtt_ms": None if rtt is None else round(rtt * 1000), "loss_pct": None if lost is None else round(lost * 100, 1)}
        return {}

    # --- завершение
    async def _finish(self, reason: str):
        if self.closed:
            return
        await self.close()
        if self._on_close:
            try:
                res = self._on_close(self, reason)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:  # noqa: BLE001
                pass

    async def close(self):
        if self.closed:
            return
        self.closed = True
        for fut in (self._hand_fut, self._join_fut, self._answer_fut):
            if fut and not fut.done():
                fut.set_exception(GaleneError("з'єднання закрито"))
        pc, self.pc = self.pc, None
        if pc is not None:
            try:
                await pc.close()
            except Exception:  # noqa: BLE001
                pass
        ws = self.ws
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        cur = asyncio.current_task()
        if self._reader and self._reader is not cur and not self._reader.done():
            self._reader.cancel()
