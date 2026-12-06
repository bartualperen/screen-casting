"""Notifications shown on this computer, mirrored to the devices.

Applications hand their notifications to the notification server (Plasma) with
org.freedesktop.Notifications.Notify. We watch the session bus as a monitor (as dbus-monitor
does): the Notify calls, the server's replies (they carry the id) and NotificationClosed.
Dismissing one on a device closes it on the computer too (CloseNotification), and one the user
closes on the computer disappears from the devices. Popups that merely time out stay listed:
they went to Plasma's history and are still unread.
"""
import collections
import dataclasses
import hashlib
import html
import logging
import queue
import re
import threading
import time

from gi.repository import Gio, GLib

from . import icons, remote

log = logging.getLogger(__name__)

NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
BUS = "org.freedesktop.DBus"
NOTIFY_SIG = "(susssasa{sv}i)"
MAX_ITEMS = 50
EXPIRED, DISMISSED, CLOSED = 1, 2, 3   # NotificationClosed reasons

_BR = re.compile(r"(?i)<br\s*/?>|</p\s*>")
_TAG = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"[ \t\r\f\v]+")
_LINES = re.compile(r"\n\s*\n\s*\n+")


def plain_text(text: str, limit: int) -> str:
    """Notification bodies may carry simple HTML markup: the device shows plain text."""
    text = _TAG.sub("", _BR.sub("\n", text or ""))
    text = html.unescape(text)
    text = _LINES.sub("\n\n", "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _hint(hints: GLib.Variant, *names: str, sig: str | None = None):
    for n in names:
        v = hints.lookup_value(n, GLib.VariantType(sig) if sig else None)
        if v is not None:
            return v
    return None


def parse_notify(body: GLib.Variant) -> dict:
    """Notify(app_name, replaces_id, app_icon, summary, body, actions, hints, expire_timeout)
    -> plain Python values (runs on the D-Bus thread, the message is gone afterwards)."""
    app, replaces, app_icon, summary, text = (body.get_child_value(i).unpack() for i in range(5))
    hints = body.get_child_value(6)
    image = None
    v = _hint(hints, "image-data", "image_data", "icon_data", sig="(iiibiiay)")
    if v is not None:
        image = tuple(v.get_child_value(i).unpack() for i in range(6)) + \
            (bytes(v.get_child_value(6).get_data_as_bytes().get_data() or b""),)
    path = _hint(hints, "image-path", "image_path", sig="s")
    entry = _hint(hints, "desktop-entry", sig="s")
    urgency = _hint(hints, "urgency")
    transient = _hint(hints, "transient")
    try:
        urgency = int(urgency.unpack()) if urgency is not None else 1
    except (TypeError, ValueError):
        urgency = 1
    return {
        "app": app, "replaces": replaces, "app_icon": app_icon,
        "summary": plain_text(summary, 200), "body": plain_text(text, 600),
        "image": image, "image_path": path.get_string() if path else "",
        "entry": entry.get_string() if entry else "", "urgency": max(0, min(2, urgency)),
        "transient": bool(transient.unpack()) if transient is not None else False,
    }


def resolve_icon(d: dict) -> bytes | None:
    """The notification's picture, as the spec ranks them: image data, image path, app icon,
    then the icon of its desktop entry."""
    if d.get("image"):
        try:
            return icons.raw_image(*d["image"])
        except (ValueError, GLib.Error) as e:
            log.debug("notification image: %s", e)
    names = [d.get("image_path"), d.get("app_icon")]
    if d.get("entry"):
        names.append(remote.desktop_info([d["entry"]])[1])
    for name in names:
        path = icons.find(name or "")
        if path:
            try:
                return icons.icon_file_image(path)
            except GLib.Error as e:
                log.debug("notification icon %s: %s", path, e)
    return None


@dataclasses.dataclass
class Note:
    id: int
    app: str
    summary: str
    body: str
    icon: str = ""          # art id sent with ART ("" = none)
    time_ms: int = 0
    urgency: int = 1
    transient: bool = False

    def to_json(self) -> dict:
        return {"id": self.id, "app": self.app, "summary": self.summary, "body": self.body,
                "icon": self.icon, "time": self.time_ms, "urgency": self.urgency}


class NotificationCenter:
    """Keeps the current notifications. on_change() runs on the main loop."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.items: dict[int, Note] = {}         # oldest first
        self.icons: dict[str, bytes] = {}
        self.enabled = False
        self.bus: Gio.DBusConnection | None = None
        self._mon: Gio.DBusConnection | None = None
        self._owner_sub = None
        self._pending: collections.OrderedDict[tuple[str, int], dict] = collections.OrderedDict()
        self._queue: queue.Queue = queue.Queue()
        self._worker = None
        self._retry = None
        self._failures = 0

    # -- state (main loop) ----------------------------------------------------------
    def newest_first(self) -> list[Note]:
        return list(reversed(self.items.values()))

    def state(self) -> dict:
        return {"enabled": self.enabled, "items": [n.to_json() for n in self.newest_first()]}

    def add(self, nid: int, d: dict, icon: bytes | None):
        if not self.enabled:
            return
        icon_id = ""
        if icon:
            icon_id = "n" + hashlib.sha1(icon).hexdigest()[:11]
            self.icons[icon_id] = icon
        app = d.get("app") or ""
        if not app and d.get("entry"):
            app = remote.desktop_info([d["entry"]])[0] or d["entry"]
        if not (d.get("summary") or d.get("body")):
            return
        self.items.pop(nid, None)  # an update (replaces_id) moves it to the top
        self.items[nid] = Note(nid, app, d.get("summary", ""), d.get("body", ""), icon_id,
                               int(time.time() * 1000), d.get("urgency", 1), d.get("transient", False))
        while len(self.items) > MAX_ITEMS:
            self.items.pop(next(iter(self.items)))
        self._drop_unused_icons()
        self.on_change()

    def closed(self, nid: int, reason: int):
        """Closed on the computer. Expired popups stay (they are in Plasma's history)."""
        n = self.items.get(nid)
        if n and (reason != EXPIRED or n.transient):
            del self.items[nid]
            self._drop_unused_icons()
            self.on_change()

    def dismiss(self, nid: int):
        """Cleared on a device: gone everywhere."""
        if self.items.pop(nid, None) is not None:
            self._close_on_pc(nid)
            self._drop_unused_icons()
            self.on_change()

    def clear(self):
        ids = list(self.items)
        self.items.clear()
        for nid in ids:
            self._close_on_pc(nid)
        self._drop_unused_icons()
        self.on_change()

    def _drop_unused_icons(self):
        used = {n.icon for n in self.items.values()}
        for k in [k for k in self.icons if k not in used]:
            del self.icons[k]

    def _close_on_pc(self, nid: int):
        if self.bus is None:
            return

        def done(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error as e:  # already gone
                log.debug("CloseNotification %d: %s", nid, e.message)
        self.bus.call(NAME, PATH, NAME, "CloseNotification", GLib.Variant("(u)", (nid,)), None,
                      Gio.DBusCallFlags.NONE, 2000, None, done)

    # -- watching the bus -------------------------------------------------------------
    def start(self):
        if self.enabled:
            return
        self.enabled = True
        try:
            self.bus = self.bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as e:
            log.warning("notifications unavailable: %s", e.message)
            return
        if self._worker is None:
            self._worker = threading.Thread(target=self._work, name="notifications", daemon=True)
            self._worker.start()
        self._owner_sub = self.bus.signal_subscribe(
            BUS, BUS, "NameOwnerChanged", "/org/freedesktop/DBus", NAME, Gio.DBusSignalFlags.NONE,
            lambda *_: self._restart())
        self._restart()

    def stop(self):
        if not self.enabled:
            return
        self.enabled = False
        if self._owner_sub is not None and self.bus is not None:
            self.bus.signal_unsubscribe(self._owner_sub)
            self._owner_sub = None
        if self._retry:
            GLib.source_remove(self._retry)
            self._retry = None
        self._close_monitor()
        self.items.clear()
        self.icons.clear()
        self.on_change()

    def shutdown(self):
        self.stop()
        self._queue.put(None)

    def _close_monitor(self):
        mon, self._mon = self._mon, None
        if mon is not None:
            try:
                mon.close_sync(None)
            except GLib.Error:
                pass

    def _owner(self) -> str | None:
        try:
            return self.bus.call_sync(BUS, "/org/freedesktop/DBus", BUS, "GetNameOwner",
                                      GLib.Variant("(s)", (NAME,)), GLib.VariantType("(s)"),
                                      Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        except GLib.Error:
            return None

    def _restart(self):
        """(Re)starts monitoring; the notification server's replies are matched by its unique
        name, so this runs again whenever the server changes (Plasma restarted)."""
        self._close_monitor()
        if not self.enabled:
            return
        owner = self._owner()
        rules = [f"type='method_call',interface='{NAME}',member='Notify'",
                 f"type='signal',interface='{NAME}',member='NotificationClosed'"]
        if owner:
            rules.append(f"type='method_return',sender='{owner}'")
        try:
            addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            mon = Gio.DBusConnection.new_for_address_sync(
                addr, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
            mon.set_exit_on_close(False)
            mon.add_filter(self._filter)
            mon.call_sync(BUS, "/org/freedesktop/DBus", f"{BUS}.Monitoring", "BecomeMonitor",
                          GLib.Variant("(asu)", (rules, 0)), None, Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error as e:
            log.warning("cannot watch notifications: %s", e.message)
            self._schedule_retry()
            return
        mon.connect("closed", self._on_monitor_closed)
        self._mon = mon
        self._failures = 0
        log.info("watching notifications (server %s)", owner or "not running yet")

    def _on_monitor_closed(self, conn, _remote_peer_vanished, _error):
        if conn is self._mon:
            log.info("notification monitor closed by the bus")
            self._mon = None
            GLib.idle_add(lambda: (self._schedule_retry(), False)[1])

    def _schedule_retry(self):
        if self._retry or not self.enabled:
            return
        self._failures += 1
        delay = min(300, 5 * 2 ** min(self._failures, 6))

        def again():
            self._retry = None
            self._restart()
            return False
        self._retry = GLib.timeout_add_seconds(delay, again)

    def _filter(self, _conn, msg, incoming, *_):
        """GDBus worker thread. Every monitored message is dropped here: a monitor must never
        answer anything, and GDBus would reply to method calls it doesn't know."""
        if not incoming:
            return msg
        try:
            t = msg.get_message_type()
            if msg.get_sender() == BUS and t in (Gio.DBusMessageType.METHOD_RETURN, Gio.DBusMessageType.ERROR):
                return msg  # the answer to BecomeMonitor
            if t == Gio.DBusMessageType.METHOD_CALL:
                body = msg.get_body()
                if msg.get_member() == "Notify" and body is not None and body.get_type_string() == NOTIFY_SIG:
                    self._pending[(msg.get_sender(), msg.get_serial())] = parse_notify(body)
                    while len(self._pending) > 32:  # calls the server never answered
                        self._pending.popitem(last=False)
            elif t == Gio.DBusMessageType.METHOD_RETURN:
                d = self._pending.pop((msg.get_destination(), msg.get_reply_serial()), None)
                body = msg.get_body()
                if d is not None and body is not None and body.get_type_string() == "(u)":
                    self._queue.put(("add", body.get_child_value(0).get_uint32(), d))
            elif t == Gio.DBusMessageType.SIGNAL and msg.get_member() == "NotificationClosed":
                body = msg.get_body()
                if body is not None and body.get_type_string() == "(uu)":
                    nid, reason = body.unpack()
                    self._queue.put(("closed", nid, reason))
        except Exception:  # noqa: BLE001 - never let one odd message break monitoring
            log.exception("notification monitor")
        return None

    def _work(self):
        """Icons are looked up and scaled here, in order with the close events."""
        while True:
            ev = self._queue.get()
            if ev is None:
                return
            kind, nid, x = ev
            if kind == "add":
                try:
                    icon = resolve_icon(x)
                except Exception:  # noqa: BLE001 - icons are optional
                    log.exception("notification icon")
                    icon = None
                GLib.idle_add(self.add, nid, x, icon)
            else:
                GLib.idle_add(self.closed, nid, x)
