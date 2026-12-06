"""The app's D-Bus service (dev.screencasting.Host on the session bus).

Used by the KWin helper script (window reports) and by the `screen-casting cast`
command line, Dolphin's service menu and anything else that wants to cast.
Owning the name also makes the app single-instance.
"""
import json
import logging

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

BUS_NAME = "dev.screencasting.Host"
OBJECT = "/dev/screencasting/Host"
IFACE = "dev.screencasting.Host"

XML = f"""
<node>
  <interface name="{IFACE}">
    <method name="WindowsOnDevices"><arg type="s" name="json" direction="in"/></method>
    <method name="Cursor"><arg type="s" name="json" direction="in"/></method>
    <method name="Cast">
      <arg type="as" name="sources" direction="in"/>
      <arg type="s" name="device" direction="in"/>
      <arg type="b" name="append" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="Control">
      <arg type="s" name="action" direction="in"/>
      <arg type="s" name="device" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="Status"><arg type="s" name="json" direction="out"/></method>
  </interface>
</node>
"""

# D-Bus: org.freedesktop.DBus.RequestName flags / replies
_DO_NOT_QUEUE = 4
_PRIMARY_OWNER = 1


class HostService:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.handlers = {}
        self._reg = None

    def claim(self) -> bool:
        """Takes the bus name. False if another instance already runs."""
        r = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "RequestName", GLib.Variant("(su)", (BUS_NAME, _DO_NOT_QUEUE)),
                               GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 3000, None)
        return r.unpack()[0] == _PRIMARY_OWNER

    def handle(self, method: str, fn):
        """fn(*args) -> return value (str) or None for methods without output."""
        self.handlers[method] = fn

    def start(self):
        iface = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
        register = getattr(self.bus, "register_object_with_closures2", None) or self.bus.register_object
        self._reg = register(OBJECT, iface, self._on_call, None, None)

    def stop(self):
        if self._reg:
            self.bus.unregister_object(self._reg)
            self._reg = None
        try:
            self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "ReleaseName", GLib.Variant("(s)", (BUS_NAME,)), None,
                               Gio.DBusCallFlags.NONE, 1000, None)
        except GLib.Error:
            pass

    def _on_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        fn = self.handlers.get(method)
        if fn is None:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        try:
            out = fn(*params.unpack())
        except Exception as e:  # noqa: BLE001 - report to the caller instead of dying
            log.exception("D-Bus %s failed", method)
            invocation.return_dbus_error("dev.screencasting.Error", str(e))
            return
        invocation.return_value(GLib.Variant("(s)", (out,)) if isinstance(out, str) else None)


# -- client side (the `screen-casting` command line) ----------------------------
def call(method: str, args: GLib.Variant | None, timeout_ms=5000) -> str | None:
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    r = bus.call_sync(BUS_NAME, OBJECT, IFACE, method, args, None, Gio.DBusCallFlags.NONE, timeout_ms, None)
    v = r.unpack()
    return v[0] if v else None


def running() -> bool:
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    r = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                      "NameHasOwner", GLib.Variant("(s)", (BUS_NAME,)), GLib.VariantType("(b)"),
                      Gio.DBusCallFlags.NONE, 2000, None)
    return r.unpack()[0]


def status() -> list[dict]:
    return json.loads(call("Status", None) or "[]")
