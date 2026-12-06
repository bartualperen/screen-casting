"""KWin integration: loads kwin_helper.js and receives its reports over D-Bus."""
import logging
import os
import tempfile
from importlib import resources

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

BUS_NAME = "dev.screencasting.Host"
OBJECT = "/dev/screencasting/Host"
PLUGIN = "screen-casting-helper"
SHORTCUT_ACTION = "ScreenCastingToggle"

_XML = """
<node>
  <interface name="dev.screencasting.Host">
    <method name="WindowsOnDevice"><arg type="s" name="pids" direction="in"/></method>
  </interface>
</node>
"""


def _kwin(bus, method, args, reply="(i)"):
    return bus.call_sync("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", method,
                         args, GLib.VariantType(reply) if reply else None,
                         Gio.DBusCallFlags.NONE, 5000, None)


def _load_script(bus, source: str, plugin: str) -> bool:
    fd, path = tempfile.mkstemp(prefix="screen-casting-", suffix=".js")
    with os.fdopen(fd, "w") as f:
        f.write(source)
    try:
        if _kwin(bus, "isScriptLoaded", GLib.Variant("(s)", (plugin,)), "(b)").unpack()[0]:
            _kwin(bus, "unloadScript", GLib.Variant("(s)", (plugin,)), "(b)")
        _kwin(bus, "loadScript", GLib.Variant("(ss)", (path, plugin)))
        _kwin(bus, "start", None, None)
        return True
    except GLib.Error as e:
        log.warning("KWin scripting unavailable: %s", e.message)
        return False
    finally:
        os.unlink(path)


class KWinBridge:
    def __init__(self, on_device_pids, shortcut: str):
        self.on_device_pids = on_device_pids
        self.shortcut = shortcut
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._reg = None
        self._own = None
        self.available = False

    def start(self):
        self._own = Gio.bus_own_name_on_connection(self.bus, BUS_NAME, Gio.BusNameOwnerFlags.NONE,
                                                   None, None)
        iface = Gio.DBusNodeInfo.new_for_xml(_XML).interfaces[0]
        self._reg = self.bus.register_object(OBJECT, iface, self._on_call, None, None)
        js = resources.files(__package__).joinpath("kwin_helper.js").read_text()
        self.available = _load_script(self.bus, js.replace("%SHORTCUT%", self.shortcut), PLUGIN)

    def stop(self):
        try:
            _kwin(self.bus, "unloadScript", GLib.Variant("(s)", (PLUGIN,)), "(b)")
        except GLib.Error:
            pass
        if self._reg:
            self.bus.unregister_object(self._reg)
            self._reg = None
        if self._own:
            Gio.bus_unown_name(self._own)
            self._own = None

    def toggle_active_window(self):
        """Same as pressing the shortcut."""
        try:
            self.bus.call_sync("org.kde.kglobalaccel", "/component/kwin",
                               "org.kde.kglobalaccel.Component", "invokeShortcut",
                               GLib.Variant("(s)", (SHORTCUT_ACTION,)), None,
                               Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as e:
            log.warning("could not invoke shortcut: %s", e.message)

    def move_to_device(self, caption: str):
        """Moves the window whose caption contains `caption` to the device, fullscreen."""
        js = """
const out = workspace.screens.find(o => o.name.startsWith("Virtual-virtual-xdp-kde"));
for (const w of workspace.windowList()) {
  if (out && w.normalWindow && w.caption.indexOf(%s) >= 0) {
    w.fullScreen = false; workspace.sendClientToScreen(w, out); w.fullScreen = true;
  }
}
""" % _js_string(caption)
        plugin = "screen-casting-move"
        if _load_script(self.bus, js, plugin):
            GLib.timeout_add(1000, lambda: (_kwin(self.bus, "unloadScript",
                                                  GLib.Variant("(s)", (plugin,)), "(b)"), False)[1])

    def _on_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        if method == "WindowsOnDevice":
            raw = params.unpack()[0]
            pids = {int(p) for p in raw.split(",") if p.strip().isdigit()}
            invocation.return_value(None)
            self.on_device_pids(pids)
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)


def _js_string(s: str) -> str:
    import json
    return json.dumps(s)
