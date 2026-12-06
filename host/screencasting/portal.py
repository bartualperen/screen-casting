"""xdg-desktop-portal ScreenCast client that asks for a *virtual* monitor.

All calls are asynchronous and run on the GLib main loop (Qt drives it on Linux),
so the tray stays responsive while the permission dialog is open.
"""
import logging
import random

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

BUS = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"

SOURCE_VIRTUAL = 4
DEVICE_POINTER, DEVICE_TOUCH = 2, 4
CURSOR_EMBEDDED = 2
PERSIST_UNTIL_REVOKED = 2
# Some portal backends only answer once the permission dialog is closed: never time out.
NO_TIMEOUT = 0x7FFFFFFF


class PortalError(RuntimeError):
    pass


def _finish(conn, result):
    """Explicit completion callback: without one, PyGObject (3.50+) turns the call into an
    asyncio awaitable, which drags in its GLib event-loop policy."""
    try:
        conn.call_finish(result)
    except GLib.Error:
        pass


class VirtualMonitor:
    """One portal session = one virtual monitor. Closing the session removes it.

    With remote=True it is a RemoteDesktop session that also carries the virtual
    monitor, so touches on the device can be injected into that monitor."""

    def __init__(self, remote: bool = False):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.remote = remote
        self.session = None
        self.node = None
        self.devices = 0
        self._input_error_logged = False
        self._closed_sub = None
        self.on_closed = None  # called if the compositor/user ends the session

    @property
    def can_input(self) -> bool:
        return bool(self.remote and self.session and self.node is not None and self.devices & DEVICE_POINTER)

    # -- public -------------------------------------------------------------
    def start(self, restore_token, on_ready, on_error):
        """on_ready(fd, node_id, props: dict, restore_token) / on_error(exception)."""

        def fail(e):
            log.warning("portal: %s", e)
            self.close()
            on_error(e)

        persist = {"persist_mode": GLib.Variant("u", PERSIST_UNTIL_REVOKED)}
        if restore_token:
            persist["restore_token"] = GLib.Variant("s", restore_token)

        def created(res):
            self.session = res["session_handle"]
            self._closed_sub = self.bus.signal_subscribe(
                BUS, SESSION, "Closed", self.session, None, Gio.DBusSignalFlags.NONE,
                self._on_session_closed)
            if self.remote:  # persistence belongs to the RemoteDesktop part
                self._request("SelectDevices", lambda t: GLib.Variant("(oa{sv})", (self.session, {
                    **persist, "handle_token": GLib.Variant("s", t),
                    "types": GLib.Variant("u", DEVICE_POINTER)})),
                    select_sources, fail, REMOTE)
            else:
                select_sources(None)

        def select_sources(_res):
            opts = {
                "types": GLib.Variant("u", SOURCE_VIRTUAL),
                "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", CURSOR_EMBEDDED),
            }
            if not self.remote:
                opts.update(persist)
            self._request("SelectSources", lambda t: GLib.Variant(
                "(oa{sv})", (self.session, {**opts, "handle_token": GLib.Variant("s", t)})),
                selected, fail)

        def selected(_res):
            self._request("Start", lambda t: GLib.Variant(
                "(osa{sv})", (self.session, "", {"handle_token": GLib.Variant("s", t)})),
                started, fail, REMOTE if self.remote else SCREENCAST)

        def started(res):
            self.devices = res.get("devices", 0)
            streams = res.get("streams") or []
            if not streams:
                return fail(PortalError("portal returned no stream"))
            node_id, props = streams[0]
            self.node = node_id
            token = res.get("restore_token")

            def opened(conn, result):
                try:
                    ret, fds = conn.call_with_unix_fd_list_finish(result)
                    fd = fds.get(ret.unpack()[0])
                except GLib.Error as e:
                    return fail(e)
                on_ready(fd, node_id, dict(props), token)

            self.bus.call_with_unix_fd_list(
                BUS, PATH, SCREENCAST, "OpenPipeWireRemote",
                GLib.Variant("(oa{sv})", (self.session, {})), None,
                Gio.DBusCallFlags.NONE, NO_TIMEOUT, None, None, opened)

        self._request("CreateSession", lambda t: GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", t),
            "session_handle_token": GLib.Variant("s", t + "s"),
        },)), created, fail, REMOTE if self.remote else SCREENCAST)

    # -- input (RemoteDesktop sessions) --------------------------------------
    # KDE's portal ignores the stream for touch events (they land at workspace coordinates),
    # but maps absolute pointer motion to the stream's monitor - so touches become a mouse.
    def pointer_move(self, x: float, y: float):
        """x, y: logical coordinates inside this monitor."""
        if self.can_input:
            self._notify("NotifyPointerMotionAbsolute", "(oa{sv}udd)", (self.session, {}, self.node, x, y))

    def pointer_button(self, button: int, pressed: bool):
        if self.can_input:
            self._notify("NotifyPointerButton", "(oa{sv}iu)", (self.session, {}, button, 1 if pressed else 0))

    def pointer_axis(self, dx: float, dy: float):
        if self.can_input:
            self._notify("NotifyPointerAxis", "(oa{sv}dd)",
                         (self.session, {"finish": GLib.Variant("b", True)}, dx, dy))

    def _notify(self, method, sig, args):
        def done(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as e:
                if not self._input_error_logged:
                    self._input_error_logged = True
                    log.warning("input injection failed (%s): %s", method, e.message)
        self.bus.call(BUS, PATH, REMOTE, method, GLib.Variant(sig, args), None,
                      Gio.DBusCallFlags.NONE, 1000, None, done)

    def close(self):
        self.node = None
        if self._closed_sub is not None:
            self.bus.signal_unsubscribe(self._closed_sub)
            self._closed_sub = None
        if self.session:
            self.bus.call(BUS, self.session, SESSION, "Close", None, None,
                          Gio.DBusCallFlags.NONE, NO_TIMEOUT, None, _finish)
            self.session = None

    # -- internals ----------------------------------------------------------
    def _on_session_closed(self, *_args):
        log.info("portal session closed by the compositor")
        self.session = None
        if self.on_closed:
            self.on_closed()

    def _request(self, method, build, on_ok, on_err, iface=SCREENCAST):
        token = f"sc{random.getrandbits(32)}"
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        sub = None

        def on_response(_conn, _sender, _path, _iface, _signal, params, *_):
            self.bus.signal_unsubscribe(sub)
            code, results = params.unpack()
            if code == 0:
                on_ok(results)
            else:
                on_err(PortalError(f"{method} was cancelled or denied (code {code})"))

        sub = self.bus.signal_subscribe(BUS, REQUEST, "Response", path, None,
                                        Gio.DBusSignalFlags.NONE, on_response)

        def on_called(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as e:
                self.bus.signal_unsubscribe(sub)
                on_err(e)

        self.bus.call(BUS, PATH, iface, method, build(token), None,
                      Gio.DBusCallFlags.NONE, NO_TIMEOUT, None, on_called)
