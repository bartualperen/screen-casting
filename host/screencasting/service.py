"""The app's name on the session bus (dev.screencasting.Host): owning it keeps the app single-instance."""
import logging

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

BUS_NAME = "dev.screencasting.Host"

# D-Bus: org.freedesktop.DBus.RequestName flags / replies
_DO_NOT_QUEUE = 4
_PRIMARY_OWNER = 1


class HostService:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def claim(self) -> bool:
        """Takes the bus name. False if another instance already runs."""
        r = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "RequestName", GLib.Variant("(su)", (BUS_NAME, _DO_NOT_QUEUE)),
                               GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 3000, None)
        return r.unpack()[0] == _PRIMARY_OWNER

    def stop(self):
        try:
            self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "ReleaseName", GLib.Variant("(s)", (BUS_NAME,)), None,
                               Gio.DBusCallFlags.NONE, 1000, None)
        except GLib.Error:
            pass
