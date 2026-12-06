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
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"

SOURCE_VIRTUAL = 4
CURSOR_EMBEDDED = 2
PERSIST_UNTIL_REVOKED = 2
# Some portal backends only answer once the permission dialog is closed: never time out.
NO_TIMEOUT = 0x7FFFFFFF


class PortalError(RuntimeError):
    pass


class VirtualMonitor:
    """One portal session = one virtual monitor. Closing the session removes it."""

    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.session = None
        self._closed_sub = None
        self.on_closed = None  # called if the compositor/user ends the session

    # -- public -------------------------------------------------------------
    def start(self, restore_token, on_ready, on_error):
        """on_ready(fd, node_id, props: dict, restore_token) / on_error(exception)."""

        def fail(e):
            log.warning("portal: %s", e)
            self.close()
            on_error(e)

        def created(res):
            self.session = res["session_handle"]
            self._closed_sub = self.bus.signal_subscribe(
                BUS, SESSION, "Closed", self.session, None, Gio.DBusSignalFlags.NONE,
                self._on_session_closed)
            opts = {
                "types": GLib.Variant("u", SOURCE_VIRTUAL),
                "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", CURSOR_EMBEDDED),
                "persist_mode": GLib.Variant("u", PERSIST_UNTIL_REVOKED),
            }
            if restore_token:
                opts["restore_token"] = GLib.Variant("s", restore_token)
            self._request("SelectSources", lambda t: GLib.Variant(
                "(oa{sv})", (self.session, {**opts, "handle_token": GLib.Variant("s", t)})),
                selected, fail)

        def selected(_res):
            self._request("Start", lambda t: GLib.Variant(
                "(osa{sv})", (self.session, "", {"handle_token": GLib.Variant("s", t)})),
                started, fail)

        def started(res):
            streams = res.get("streams") or []
            if not streams:
                return fail(PortalError("portal returned no stream"))
            node_id, props = streams[0]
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
        },)), created, fail)

    def close(self):
        if self._closed_sub is not None:
            self.bus.signal_unsubscribe(self._closed_sub)
            self._closed_sub = None
        if self.session:
            self.bus.call(BUS, self.session, SESSION, "Close", None, None,
                          Gio.DBusCallFlags.NONE, NO_TIMEOUT, None, None)
            self.session = None

    # -- internals ----------------------------------------------------------
    def _on_session_closed(self, *_args):
        log.info("portal session closed by the compositor")
        self.session = None
        if self.on_closed:
            self.on_closed()

    def _request(self, method, build, on_ok, on_err):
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

        self.bus.call(BUS, PATH, SCREENCAST, method, build(token), None,
                      Gio.DBusCallFlags.NONE, NO_TIMEOUT, None, on_called)
