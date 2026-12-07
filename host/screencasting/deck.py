"""Nextcloud Deck: one board's cards as small notes on the devices, which can add, edit, move,
finish (archive) and delete them.

Signing in uses Nextcloud's Login Flow v2: the browser opens the server's login page, the user
grants access, and Nextcloud hands over an app password (it can be revoked under Settings ->
Security there). It is kept in ~/.config/screen-casting/nextcloud.json, readable only by the
user. All HTTP runs on one worker thread; the devices' changes queue up there, and the board is
polled every 30 s while a device is connected (cheaply: the server answers 304 when nothing
changed).
"""
import base64
import configparser
import dataclasses
import datetime
import json
import logging
import os
import queue
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import GLib

from .config import config_dir
from .i18n import _

log = logging.getLogger(__name__)

API = "/index.php/apps/deck/api/v1.0"
POLL_S = 30
BOARDS_EVERY_S = 600
FULL_EVERY_S = 300  # read the cards even when the board's ETag says nothing changed
LOGIN_TIMEOUT_S = 20 * 60
MAX_DESC = 1500


class DeckError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def normalize_server(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    for tail in ("/index.php", "/login"):
        if url.endswith(tail):
            url = url[: -len(tail)]
    return url.rstrip("/")


def desktop_client_server() -> str:
    """The server the Nextcloud desktop client uses, to suggest it in the settings."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cfg.read(os.path.join(base, "Nextcloud", "nextcloud.cfg"), encoding="utf-8")
        return cfg.get("Accounts", "0\\url", fallback="") or ""
    except (configparser.Error, UnicodeDecodeError):
        return ""


@dataclasses.dataclass
class Account:
    server: str
    user: str
    password: str

    @staticmethod
    def path():
        return config_dir() / "nextcloud.json"

    @classmethod
    def load(cls) -> "Account | None":
        try:
            d = json.loads(cls.path().read_text())
            return cls(d["server"], d["user"], d["password"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self):
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(dataclasses.asdict(self), f)
        os.chmod(tmp, 0o600)
        tmp.replace(p)

    @classmethod
    def delete(cls):
        try:
            cls.path().unlink()
        except OSError:
            pass


def _http(method: str, url: str, body=None, headers=None, auth: Account | None = None,
          form: bool = False, timeout: float = 12):
    """-> (status, headers, parsed JSON or None). HTTP errors come back as statuses."""
    h = {"User-Agent": f"Screen Casting ({socket.gethostname()})", "Accept": "application/json"}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
    if auth:
        h["Authorization"] = "Basic " + base64.b64encode(f"{auth.user}:{auth.password}".encode()).decode()
        h["OCS-APIRequest"] = "true"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(8 << 20)
            status, rh = r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, status, rh = e.read(1 << 16), e.code, e.headers
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return status, rh, parsed


def login_start(server: str) -> tuple[str, str, str]:
    """Login Flow v2: -> (page to open in the browser, poll endpoint, poll token)."""
    status, _h, d = _http("POST", server + "/index.php/login/v2")
    if status != 200 or not isinstance(d, dict) or "login" not in d:
        raise DeckError(_("Not a Nextcloud server (HTTP {status})", status=status), status)
    return d["login"], d["poll"]["endpoint"], d["poll"]["token"]


def login_poll(endpoint: str, token: str) -> dict | None:
    """The credentials once the user granted access in the browser, None until then."""
    status, _h, d = _http("POST", endpoint, {"token": token}, form=True)
    if status == 200 and isinstance(d, dict) and d.get("appPassword"):
        return d
    if status in (404, 403, 400):
        return None
    raise DeckError(f"HTTP {status}", status)


def revoke(account: Account):
    """Deletes the app password on the server (best effort)."""
    try:
        _http("DELETE", account.server + "/ocs/v2.php/core/apppassword", auth=account, timeout=6)
    except OSError:
        pass


class DeckApi:
    def __init__(self, account: Account):
        self.account = account

    def call(self, method: str, path: str, body=None, etag: str | None = None):
        """-> (data, etag); data is None when the server says nothing changed (304)."""
        headers = {"If-None-Match": etag} if etag else None
        try:
            status, rh, d = _http(method, self.account.server + API + path, body, headers, auth=self.account)
        except (OSError, ValueError) as e:  # URLError, timeouts, refused, bad URL
            reason = getattr(e, "reason", e)
            raise DeckError(_("Nextcloud is not reachable: {error}", error=reason)) from e
        if status == 304:
            return None, etag
        if status == 401:
            raise DeckError(_("Nextcloud no longer accepts the login: connect again in the settings."), 401)
        if status == 404 and path == "/boards":
            raise DeckError(_("The Deck app is not installed on the Nextcloud server."), 404)
        if status >= 400:
            msg = d.get("message") if isinstance(d, dict) else None
            raise DeckError(f"Deck: {msg or 'HTTP %d' % status}", status)
        return d, rh.get("ETag")

    def boards(self) -> list:
        d, _e = self.call("GET", "/boards")
        return d if isinstance(d, list) else []

    def stacks(self, board: int, etag: str | None = None):
        return self.call("GET", f"/boards/{board}/stacks", etag=etag)

    def create(self, board: int, stack: int, title: str, description: str) -> dict:
        d, _e = self.call("POST", f"/boards/{board}/stacks/{stack}/cards",
                          {"title": title, "type": "plain", "order": 999, "description": description})
        return d

    def update(self, board: int, stack: int, card: dict, title: str, description: str):
        owner = card.get("owner")
        if isinstance(owner, dict):
            owner = owner.get("uid") or owner.get("primaryKey")
        self.call("PUT", f"/boards/{board}/stacks/{stack}/cards/{card['id']}", {
            "title": title, "type": card.get("type") or "plain", "owner": owner or self.account.user,
            "description": description, "order": card.get("order") or 0, "duedate": card.get("duedate")})

    def move(self, board: int, card: int, to_stack: int, order: int = 0):
        # the target stack in the path and the body: the route's stackId may win over the body's
        self.call("PUT", f"/boards/{board}/stacks/{to_stack}/cards/{card}/reorder",
                  {"stackId": to_stack, "order": order})

    def archive(self, board: int, stack: int, card: int):
        self.call("PUT", f"/boards/{board}/stacks/{stack}/cards/{card}/archive")

    def delete(self, board: int, stack: int, card: int):
        self.call("DELETE", f"/boards/{board}/stacks/{stack}/cards/{card}")


def _due_ms(v) -> int:
    if not v:
        return 0
    try:
        dt = datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return int(dt.timestamp() * 1000)


def _color(c) -> str:
    c = str(c or "").lstrip("#")
    return c if len(c) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in c) else ""


def device_board(b: dict) -> dict:
    return {"id": int(b["id"]), "title": b.get("title") or "?", "color": _color(b.get("color"))}


def device_stacks(stacks: list) -> tuple[list, dict]:
    """The API's stacks -> (what the devices get, {card id: (stack id, card)} for later edits)."""
    out, cards = [], {}
    for st in sorted((s for s in stacks if isinstance(s, dict) and not s.get("deletedAt")),
                     key=lambda s: (s.get("order") or 0, s.get("id") or 0)):
        items = []
        for c in sorted((c for c in st.get("cards") or [] if not c.get("archived") and not c.get("deletedAt")),
                        key=lambda c: (c.get("order") or 0, c.get("id") or 0)):
            cards[int(c["id"])] = (int(st["id"]), c)
            desc = (c.get("description") or "").strip()
            items.append({
                "id": int(c["id"]), "title": c.get("title") or "",
                "desc": desc if len(desc) <= MAX_DESC else desc[:MAX_DESC - 1] + "…",
                "due": _due_ms(c.get("duedate")), "done": bool(c.get("done")),
                "labels": [{"t": lb.get("title") or "", "c": _color(lb.get("color"))}
                           for lb in c.get("labels") or [] if isinstance(lb, dict)],
            })
        out.append({"id": int(st["id"]), "title": st.get("title") or "", "cards": items})
    return out, cards


class DeckSync:
    """Keeps the chosen board in sync. on_change() runs on the main loop."""

    def __init__(self, cfg, on_change):
        self.cfg = cfg
        self.on_change = on_change
        self.account = Account.load()
        self._q: queue.Queue = queue.Queue()
        self._thread = None
        self._active = False
        # worker state
        self._boards: list = []
        self._boards_at = 0.0
        self._board_id = 0
        self._etag = None         # of the stacks (not every Deck version sends one)
        self._board_etag = None   # of the board: changes with any card on it
        self._full_at = 0.0
        self._cards: dict = {}
        self._stacks: list = []
        # what the devices get (replaced as a whole, read on the main loop)
        self.snapshot: dict = self._snap("")
        self.acks: dict[str, int] = {}
        self._login_cancel = threading.Event()

    # -- main loop ----------------------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="deck", daemon=True)
            self._thread.start()

    def stop(self):
        self._login_cancel.set()
        self._q.put(None)

    def set_active(self, active: bool):
        """Poll only while a device is connected."""
        if active and not self._active:
            self._q.put(("refresh",))
        self._active = active

    def refresh(self):
        self._q.put(("refresh", True))

    def request(self, device_id: str, action: str, value):
        """A change made on a device: {"seq", ...} -> queued for the worker."""
        self._q.put(("action", device_id, action, value if isinstance(value, dict) else {"value": value}))

    def state(self, device_id: str) -> dict:
        if not self.cfg.deck:
            return {"enabled": False}
        return dict(self.snapshot, ack=self.acks.get(device_id, 0))

    @property
    def connected(self) -> bool:
        return self.account is not None

    def login(self, server: str, open_url, on_status):
        """Login Flow v2 in the background. open_url(url) and on_status(text, finished, ok) run on
        the main loop."""
        self._login_cancel.set()
        cancel = self._login_cancel = threading.Event()
        server = normalize_server(server)

        def ui(fn, *a):
            GLib.idle_add(lambda: (fn(*a), False)[1])

        def run():
            try:
                page, endpoint, token = login_start(server)
                ui(open_url, page)
                ui(on_status, _("Allow access in the browser that just opened…"), False, False)
                deadline = time.monotonic() + LOGIN_TIMEOUT_S
                while not cancel.is_set() and time.monotonic() < deadline:
                    cancel.wait(2)
                    if cancel.is_set():
                        return
                    got = login_poll(endpoint, token)
                    if got:
                        acc = Account(server, got.get("loginName") or "", got["appPassword"])
                        acc.save()
                        ui(self._logged_in, acc)
                        ui(on_status, _("Connected as {user}", user=acc.user), True, True)
                        return
                ui(on_status, _("Timed out: try again."), True, False)
            except DeckError as e:
                ui(on_status, str(e), True, False)
            except (OSError, ValueError, KeyError) as e:
                ui(on_status, _("Nextcloud is not reachable: {error}", error=getattr(e, "reason", e)), True, False)
        threading.Thread(target=run, name="nextcloud-login", daemon=True).start()

    def cancel_login(self):
        self._login_cancel.set()

    def _logged_in(self, acc: Account):
        self.account = acc
        self._q.put(("account", acc))

    def logout(self):
        acc, self.account = self.account, None
        Account.delete()
        if acc:
            threading.Thread(target=revoke, args=(acc,), daemon=True).start()
        self._q.put(("account", None))

    # -- worker -----------------------------------------------------------------
    def _snap(self, error: str) -> dict:
        board = next((b for b in self._boards if b["id"] == self._board_id), None)
        return {"enabled": True, "connected": self.account is not None, "error": error,
                "boards": list(self._boards), "board": board["id"] if board else 0,
                "stacks": self._stacks}

    def _publish(self, error: str = "", ack: tuple[str, int] | None = None):
        snap = self._snap(error)

        def apply():
            self.snapshot = snap
            if ack:
                self.acks[ack[0]] = max(self.acks.get(ack[0], 0), ack[1])
            self.on_change()
            return False
        GLib.idle_add(apply)

    def _run(self):
        acc = self.account
        while True:
            try:
                job = self._q.get(timeout=POLL_S if (self._active and acc) else None)
            except queue.Empty:
                job = ("refresh",)
            if job is None:
                return
            ack = None
            error = ""
            try:
                if job[0] == "account":
                    acc = job[1]
                    self._boards, self._stacks, self._cards, self._etag, self._boards_at = [], [], {}, None, 0
                    self._board_etag = None
                    if acc is None:
                        self._publish()
                        continue
                if acc is None:
                    self._publish()
                    continue
                api = DeckApi(acc)
                if job[0] == "action":
                    _k, device, action, value = job
                    ack = (device, int(value.get("seq") or 0))
                    try:
                        self._do(api, action, value)
                    except DeckError as e:
                        error = str(e)
                self._sync(api, force=len(job) > 1)
            except DeckError as e:
                log.info("deck: %s", e)
                error = error or str(e)
            except Exception as e:  # noqa: BLE001 - keep the worker alive
                log.exception("deck")
                error = error or str(e)
            self._publish(error, ack)

    def _sync(self, api: DeckApi, force: bool):
        now = time.monotonic()
        if force or not self._boards or now - self._boards_at > BOARDS_EVERY_S:
            boards = [device_board(b) for b in api.boards()
                      if isinstance(b, dict) and not b.get("archived") and not b.get("deletedAt")]
            self._boards, self._boards_at = boards, now
        want = int(self.cfg.deck_board or 0)
        ids = [b["id"] for b in self._boards]
        board = want if want in ids else (ids[0] if ids else 0)
        if board != self._board_id:
            self._board_id, self._etag, self._board_etag, force = board, None, None, True
        if not board:
            self._stacks, self._cards = [], {}
            return
        if now - self._full_at > FULL_EVERY_S:
            force = True
        # the board's ETag changes with every card on it: a quiet poll is one small 304
        d, board_etag = api.call("GET", f"/boards/{board}", etag=None if force else self._board_etag)
        if d is None:
            return
        self._board_etag = board_etag
        self._full_at = now
        data, etag = api.stacks(board, None if force else self._etag)
        if data is None:
            return  # unchanged
        self._etag = etag
        self._stacks, self._cards = device_stacks(data if isinstance(data, list) else [])

    def _do(self, api: DeckApi, action: str, v: dict):
        board = self._board_id
        if action == "deck_board":
            return  # the controller changed the setting; the sync after this picks it up
        if action == "deck_refresh" or not board:
            return
        if action == "deck_add":
            stack = int(v.get("stack") or 0)
            title = str(v.get("title") or "").strip()[:255]
            if not title or stack not in {s["id"] for s in self._stacks}:
                return
            card = api.create(board, stack, title, str(v.get("desc") or "").strip())
            if isinstance(card, dict) and card.get("id"):
                api.move(board, int(card["id"]), stack, 0)  # new notes go on top
            return
        cid = int(v.get("card") or 0)
        if cid not in self._cards:
            raise DeckError(_("The note was changed elsewhere: try again."))
        stack, card = self._cards[cid]
        if action == "deck_edit":
            title = str(v.get("title", card.get("title")) or "").strip()[:255]
            desc = str(v.get("desc", card.get("description")) or "")
            if title and (title != card.get("title") or desc.strip() != (card.get("description") or "").strip()):
                api.update(board, stack, card, title, desc)
            to = int(v.get("stack") or stack)
            if to != stack and to in {s["id"] for s in self._stacks}:
                api.move(board, cid, to, 0)
        elif action == "deck_done":
            api.archive(board, stack, cid)
        elif action == "deck_delete":
            api.delete(board, stack, cid)
