"""Клієнт адмін-API Galène та керування записом кімнати.

Адмін-API Galène: https://github.com/jech/galene/blob/master/galene-api.md
Запис у Galène вмикається лише командою клієнта в кімнаті (groupaction record/unrecord),
HTTP-API для цього немає. Тому сервіс на кілька секунд заходить у кімнату службовим
оператором `_recorder`, надсилає команду й виходить. Запис при цьому продовжується
на боці Galène, доки хтось не надішле unrecord.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import ssl
import threading
import time
import datetime as _dt
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GALENE_URL = os.environ.get("GALENE_URL", "http://127.0.0.1:8443").rstrip("/")
ADMIN_USER = os.environ.get("GALENE_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("GALENE_ADMIN_PASSWORD", "")
TLS_VERIFY = os.environ.get("GALENE_TLS_VERIFY", "0") == "1"
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
STATE_FILE = Path(os.environ.get("DATA_DIR", "/var/lib/galene-recordings")) / "recorder.json"

RECORDER_USER = "_recorder"
ROLES = {"op": "Оператор (керує кімнатою, запис)",
         "present-record": "Учасник із записом (камера, мікрофон, /record)",
         "present": "Учасник (камера, мікрофон)",
         "observe": "Глядач (лише перегляд)"}
NAMED_ROLES = {"op", "present", "observe"}   # набори прав, які Galène знає за назвою
GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
# Повний набір прав для кожної ролі (як у Galène group/description.go) — для токенів-посилань
PERMS = {"op": ["op", "present", "message", "caption", "token"],
         "present-record": ["present", "message", "record"],   # право «record» дає команди /record і /unrecord
         "present": ["present", "message"], "observe": []}
TOKEN_DAYS = max(0, int(os.environ.get("TOKEN_DAYS", "0")))   # скільки днів діє посилання для входу (0 — без обмеження)
FOREVER_DAYS = 36500   # Galène вимагає дату закінчення, тож «без обмеження» — це сто років
USER_RE = re.compile(r"^[\w.@-]{1,64}$")

_state_lock = threading.Lock()


class GaleneError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _ssl_ctx() -> ssl.SSLContext | None:
    if not GALENE_URL.startswith("https://"):
        return None
    ctx = ssl.create_default_context()
    if not TLS_VERIFY:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_header() -> str:
    raw = f"{ADMIN_USER}:{ADMIN_PASSWORD}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def api(method: str, path: str, body=None, headers: dict | None = None):
    """Запит до /galene-api/v0. Повертає (status, json|None, etag)."""
    url = f"{GALENE_URL}/galene-api/v0{path}"
    hdrs = {"Authorization": _auth_header(), **(headers or {})}
    data = None
    if isinstance(body, str):
        data, hdrs["Content-Type"] = body.encode(), "text/plain"
    elif body is not None:
        data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=10, context=_ssl_ctx()) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None), r.headers.get("ETag")
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace").strip()[:200]
        if e.code == 401:
            text = "Galène відхилила адмін-логін (GALENE_ADMIN_USER/GALENE_ADMIN_PASSWORD)"
        raise GaleneError(e.code, text or e.reason) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise GaleneError(0, f"Galène недоступна: {e}") from None


def _gq(name: str) -> str:
    return "/.groups/" + urllib.parse.quote(name, safe="/")


def check_group_name(name: str) -> str:
    if not GROUP_RE.match(name or ""):
        raise GaleneError(400, "Назва кімнати: латиниця, цифри, - і _, до 64 символів, без пробілів")
    return name


def check_user_name(name: str) -> str:
    if not USER_RE.match(name or "") or name == RECORDER_USER:
        raise GaleneError(400, "Ім'я користувача: літери, цифри, . _ - @, до 64 символів, без пробілів")
    return name


# ---------------------------------------------------------------------------
# Кімнати
# ---------------------------------------------------------------------------
ROOM_FIELDS = ("displayName", "description", "public", "allow-recording", "max-clients")


def list_rooms() -> list[str]:
    _, groups, _ = api("GET", "/.groups/")
    return sorted(g for g in (groups or []) if not g.startswith("."))


def get_room(name: str) -> dict:
    _, desc, _ = api("GET", _gq(name))
    return desc or {}


def create_room(name: str, fields: dict) -> None:
    check_group_name(name)
    desc = {k: fields[k] for k in ROOM_FIELDS if fields.get(k) not in (None, "", False, 0)}
    api("PUT", _gq(name), desc, {"If-None-Match": "*"})


def update_room(name: str, fields: dict) -> None:
    desc = get_room(name)  # PUT замінює опис цілком, тому беремо поточний і змінюємо поля
    for k in ROOM_FIELDS:
        if k in fields:
            if fields[k] in (None, "", False, 0):
                desc.pop(k, None)
            else:
                desc[k] = fields[k]
    api("PUT", _gq(name), desc)


def delete_room(name: str) -> None:
    api("DELETE", _gq(name))
    with _state_lock:
        st = _load_state()
        if st["recorders"].pop(name, None) is not None:
            _save_state(st)


# ---------------------------------------------------------------------------
# Користувачі
# ---------------------------------------------------------------------------
def _perm_name(p) -> str:
    """Значення permissions від Galène → наша роль (назва набору або список прав)."""
    if isinstance(p, str):
        return p
    if isinstance(p, list):
        want = sorted(p)
        for role, perms in PERMS.items():
            if sorted(perms) == want:
                return role
    return "custom"


def _perm_value(role: str):
    """Що надсилати Galène: назву набору або явний список прав (для ролей, яких Galène не знає)."""
    return role if role in NAMED_ROLES else PERMS[role]


def list_users(group: str) -> dict:
    _, names, _ = api("GET", _gq(group) + "/.users/")
    users = []
    for n in sorted(names or []):
        if n == RECORDER_USER:
            continue
        _, u, _ = api("GET", f"{_gq(group)}/.users/{urllib.parse.quote(n)}")
        users.append({"name": n, "role": _perm_name((u or {}).get("permissions"))})
    wildcard = None
    try:
        _, w, _ = api("GET", _gq(group) + "/.wildcard-user")
        wildcard = {"role": _perm_name((w or {}).get("permissions"))}
    except GaleneError as e:
        if e.status != 404:
            raise
    return {"users": users, "wildcard": wildcard}


def list_user_names(group: str) -> list[str]:
    """Лише імена користувачів кімнати (без запиту по кожному) — для публічної сторінки."""
    _, names, _ = api("GET", _gq(group) + "/.users/")
    return sorted(n for n in (names or []) if n != RECORDER_USER)


def user_perms(group: str, user: str):
    """Права користувача так, як їх зберігає Galène (назва набору або список)."""
    _, u, _ = api("GET", f"{_gq(group)}/.users/{urllib.parse.quote(user)}")
    return (u or {}).get("permissions")


def gen_password() -> str:
    return secrets.token_urlsafe(12).replace("_", "x").replace("-", "y")[:14]


def put_user(group: str, user: str, role: str, password: str | None) -> str | None:
    """Створює/змінює користувача. Повертає згенерований пароль, якщо його створено автоматично."""
    check_user_name(user)
    if role not in ROLES:
        raise GaleneError(400, "Невідома роль")
    path = f"{_gq(group)}/.users/{urllib.parse.quote(user)}"
    exists = True
    try:
        api("GET", path)
    except GaleneError as e:
        if e.status != 404:
            raise
        exists = False
    api("PUT", path, {"permissions": _perm_value(role)})
    generated = None
    if not exists and not password:
        password = generated = gen_password()
    if password:
        api("POST", path + "/.password", password)
    return generated


def delete_user(group: str, user: str) -> None:
    api("DELETE", f"{_gq(group)}/.users/{urllib.parse.quote(user)}")


def put_wildcard(group: str, role: str, password: str | None) -> None:
    """Гостьовий доступ: будь-яке ім'я. Пароль порожній → без пароля; інакше спільний пароль."""
    if role not in ROLES:
        raise GaleneError(400, "Невідома роль")
    path = _gq(group) + "/.wildcard-user"
    api("PUT", path, {"permissions": _perm_value(role)})
    if password:
        api("POST", path + "/.password", password)
    else:
        api("PUT", path + "/.password", {"type": "wildcard"})


def delete_wildcard(group: str) -> None:
    api("DELETE", _gq(group) + "/.wildcard-user")


def room_link(group: str) -> str:
    return f"{PUBLIC_URL}/group/{urllib.parse.quote(group)}/" if PUBLIC_URL else f"/group/{group}/"


def create_token(group: str, username: str, role: str = "present", days: int | None = None,
                 perms=None) -> dict:
    """Посилання для входу в кімнату: вхід під своїм іменем і зі своїми правами, без введення пароля.

    Galène не вміє приймати пароль із URL, тому запрошення — це токен (stateful token):
    у ньому зашиті ім'я, права й строк дії. `perms` — явні права (коли роль користувача
    не збігається з жодним нашим набором); інакше беруться права ролі.
    """
    check_group_name(group)
    check_user_name(username)
    if perms is None and role not in ROLES:
        raise GaleneError(400, "Невідома роль")
    days = TOKEN_DAYS if days is None else days
    # Galène вважає токен без поля expires простроченим (token/stateful.go), тому дату ставимо завжди
    expires = (_dt.datetime.now(_dt.timezone.utc)
               + _dt.timedelta(days=days or FOREVER_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"username": username, "permissions": PERMS[role] if perms is None else perms,
            "expires": expires}
    url = f"{GALENE_URL}/galene-api/v0{_gq(group)}/.tokens/"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": _auth_header(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10, context=_ssl_ctx()) as r:
            loc = r.headers.get("Location") or ""
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace").strip()[:200]
        if e.code == 401:
            text = "Galène відхилила адмін-логін (GALENE_ADMIN_USER/GALENE_ADMIN_PASSWORD)"
        raise GaleneError(e.code, text or e.reason) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise GaleneError(0, f"Galène недоступна: {e}") from None
    token = loc.rstrip("/").rsplit("/", 1)[-1]
    if not token:
        raise GaleneError(502, "Galène не повернула токен входу")
    return {"user": username, "role": role, "token": token, "days": days, "expires": expires,
            "unlimited": not days, "url": f"{room_link(group)}?token={urllib.parse.quote(token)}"}


# ---------------------------------------------------------------------------
# Службовий оператор для керування записом
# ---------------------------------------------------------------------------
def _load_state() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("recorders", {})   # група -> пароль _recorder
    st.setdefault("requested", {})   # група -> час останнього успішного старту (0 = зупинено)
    return st


def _save_state(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE_FILE)


def requested_map() -> dict:
    with _state_lock:
        return dict(_load_state()["requested"])


def _set_requested(group: str, value: float) -> None:
    with _state_lock:
        st = _load_state()
        st["requested"][group] = value
        _save_state(st)


def _ensure_recorder(group: str) -> str:
    """Гарантує, що в кімнаті є користувач _recorder з роллю op і відомим паролем."""
    with _state_lock:
        st = _load_state()
        pw = st["recorders"].get(group)
        path = f"{_gq(group)}/.users/{RECORDER_USER}"
        exists = True
        try:
            api("GET", path)
        except GaleneError as e:
            if e.status != 404:
                raise
            exists = False
        if exists and pw:
            return pw
        if not exists:
            api("PUT", path, {"permissions": "op"})
        pw = secrets.token_urlsafe(24)
        api("POST", path + "/.password", pw)
        st["recorders"][group] = pw
        _save_state(st)
        return pw


def _ws_url() -> str:
    return ("wss://" if GALENE_URL.startswith("https://") else "ws://") + GALENE_URL.split("://", 1)[1] + "/ws"


def recording_action(group: str, action: str) -> dict:
    """action: 'record' | 'unrecord' | 'status'. Повертає {'recording': bool, 'message': str}."""
    from websockets.sync.client import connect  # імпорт тут: решта модуля працює і без бібліотеки

    check_group_name(group)
    desc = get_room(group)  # 404, якщо кімнати немає
    if action == "record" and not desc.get("allow-recording"):
        raise GaleneError(400, "У кімнаті вимкнено запис (allow-recording). Увімкніть її в адмін-панелі.")
    password = _ensure_recorder(group)

    ssl_ctx = _ssl_ctx() if GALENE_URL.startswith("https://") else None
    try:
        ws = connect(_ws_url(), ssl=ssl_ctx, open_timeout=10, close_timeout=2, max_size=2**22)
    except Exception as e:  # noqa: BLE001
        raise GaleneError(0, f"Не вдалося підключитися до Galène (WebSocket): {e}") from None

    state = {"recording": False, "perms": None}
    my_id = secrets.token_hex(8)

    def recv(timeout: float):
        try:
            raw = ws.recv(timeout=timeout)
        except TimeoutError:
            return None
        msg = json.loads(raw)
        if msg.get("type") == "ping":
            ws.send(json.dumps({"type": "pong"}))
        return msg

    def absorb(msg) -> str | None:
        """Оновлює стан за повідомленням; повертає текст помилки, якщо вона прийшла."""
        if not msg:
            return None
        t, k = msg.get("type"), msg.get("kind")
        if t == "user" and msg.get("username") == "RECORDING":
            state["recording"] = k in ("add", "change")
        elif t == "joined" and k == "join":
            state["perms"] = msg.get("permissions") or []
        elif t == "joined" and k == "fail":
            return msg.get("value") or "не вдалося увійти в кімнату"
        elif t == "usermessage" and k in ("error", "warning"):
            return str(msg.get("value") or "помилка")
        return None

    try:
        ws.send(json.dumps({"type": "handshake", "version": ["2"], "id": my_id}))
        ws.send(json.dumps({"type": "join", "kind": "join", "group": group,
                            "username": RECORDER_USER, "password": password}))
        deadline = time.time() + 10
        while state["perms"] is None:
            if time.time() > deadline:
                raise GaleneError(504, "Galène не відповіла на вхід у кімнату")
            err = absorb(recv(1.0))
            if err:
                raise GaleneError(403, f"Вхід у кімнату не вдався: {err}")
        # Початковий список клієнтів приходить одразу після joined: чекаємо тишу.
        settle = time.time() + 1.5
        while time.time() < settle:
            absorb(recv(0.4))

        if action == "status":
            return {"recording": state["recording"], "message": ""}
        if "record" not in state["perms"]:
            raise GaleneError(403, "У _recorder немає права record: перевірте allow-recording у кімнаті")

        if action == "record":
            if state["recording"]:
                _set_requested(group, time.time())
                return {"recording": True, "message": "Запис уже йшов"}
            ws.send(json.dumps({"type": "groupaction", "kind": "record"}))
            want = True
        elif action == "unrecord":
            if not state["recording"]:
                _set_requested(group, 0)
                return {"recording": False, "message": "Запис не вівся"}
            ws.send(json.dumps({"type": "groupaction", "kind": "unrecord"}))
            want = False
        else:
            raise GaleneError(400, "Невідома дія")

        end = time.time() + 6
        while time.time() < end and state["recording"] != want:
            err = absorb(recv(0.5))
            if err:
                raise GaleneError(409, err)
        if state["recording"] != want:
            raise GaleneError(504, "Galène не підтвердила зміну стану запису")
        _set_requested(group, time.time() if want else 0)
        return {"recording": want, "message": "Запис запущено" if want else "Запис зупинено"}
    finally:
        try:
            ws.send(json.dumps({"type": "join", "kind": "leave", "group": group}))
        except Exception:  # noqa: BLE001
            pass
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
