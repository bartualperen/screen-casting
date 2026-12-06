"""KWin integration: loads kwin_helper.js (reports arrive through HostService) and runs
short one-off scripts that move windows onto a device's monitor."""
import itertools
import json
import logging
import os
import tempfile
from importlib import resources

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

PLUGIN = "screen-casting-helper"
SHORTCUT_ACTION = "ScreenCastingToggle"
_counter = itertools.count(1)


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


def _unload(bus, plugin: str):
    try:
        _kwin(bus, "unloadScript", GLib.Variant("(s)", (plugin,)), "(b)")
    except GLib.Error:
        pass
    return False


class KWinBridge:
    def __init__(self, service, on_report, shortcut: str):
        """on_report([{"x", "y", "pids": [...]}, ...]) - one entry per device monitor."""
        self.service = service
        self.on_report = on_report
        self.shortcut = shortcut
        self.bus = service.bus
        self.available = False
        service.handle("WindowsOnDevices", self._on_windows)

    def start(self):
        js = resources.files(__package__).joinpath("kwin_helper.js").read_text()
        self.available = _load_script(self.bus, js.replace("%SHORTCUT%", self.shortcut), PLUGIN)

    def stop(self):
        _unload(self.bus, PLUGIN)

    def _on_windows(self, raw: str):
        try:
            self.on_report(json.loads(raw))
        except ValueError:
            log.warning("bad report from KWin helper")

    def toggle_active_window(self):
        """Same as pressing the shortcut."""
        try:
            self.bus.call_sync("org.kde.kglobalaccel", "/component/kwin",
                               "org.kde.kglobalaccel.Component", "invokeShortcut",
                               GLib.Variant("(s)", (SHORTCUT_ACTION,)), None,
                               Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as e:
            log.warning("could not invoke shortcut: %s", e.message)

    def place(self, caption: str, x: int, y: int, wait_ms: int = 10000):
        """Moves windows whose caption contains `caption` to the monitor at (x, y), full screen -
        also ones that appear (or get that caption) within wait_ms."""
        js = """
const MARK = %s, X = %d, Y = %d;
const done = new Set();
function place(w) {
  const out = workspace.screens.find(o => o.geometry.x === X && o.geometry.y === Y);
  const id = w.internalId.toString();
  if (!out || done.has(id) || !w.normalWindow || w.caption.indexOf(MARK) < 0) return;
  done.add(id);
  w.fullScreen = false; workspace.sendClientToScreen(w, out); w.fullScreen = true;
}
for (const w of workspace.windowList()) place(w);
workspace.windowAdded.connect(w => { place(w); w.captionChanged.connect(() => place(w)); });
""" % (json.dumps(caption), int(x), int(y))
        plugin = f"screen-casting-place-{next(_counter)}"
        if _load_script(self.bus, js, plugin):
            GLib.timeout_add(wait_ms, _unload, self.bus, plugin)
