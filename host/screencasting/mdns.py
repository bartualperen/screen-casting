"""Announces the Wi-Fi port with Avahi (mDNS/DNS-SD) so devices can find this computer."""
import logging
import socket

from gi.repository import Gio, GLib

from .protocol import SERVICE_TYPE, VERSION

log = logging.getLogger(__name__)

AVAHI = "org.freedesktop.Avahi"
IF_UNSPEC = -1
PROTO_UNSPEC = -1


class Announcer:
    def __init__(self, port: int, fingerprint: str):
        self.port = port
        self.fp = fingerprint
        self.group = None
        self.bus = None

    def start(self):
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            path = self.bus.call_sync(AVAHI, "/", f"{AVAHI}.Server", "EntryGroupNew", None,
                                      GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
            name = f"Screen Casting on {socket.gethostname()}"
            txt = [f"v={VERSION}".encode(), f"fp={self.fp[:16]}".encode(),
                   f"host={socket.gethostname()}".encode()]
            self.bus.call_sync(AVAHI, path, f"{AVAHI}.EntryGroup", "AddService",
                               GLib.Variant("(iiussssqaay)", (IF_UNSPEC, PROTO_UNSPEC, 0, name, SERVICE_TYPE,
                                                             "", "", self.port, txt)),
                               None, Gio.DBusCallFlags.NONE, 3000, None)
            self.bus.call_sync(AVAHI, path, f"{AVAHI}.EntryGroup", "Commit", None, None,
                               Gio.DBusCallFlags.NONE, 3000, None)
            self.group = path
            log.info("announced %s on port %d", SERVICE_TYPE, self.port)
        except GLib.Error as e:
            log.warning("mDNS announcement unavailable (is avahi-daemon running?): %s", e.message)

    def stop(self):
        if self.group and self.bus:
            try:
                self.bus.call_sync(AVAHI, self.group, f"{AVAHI}.EntryGroup", "Free", None, None,
                                   Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass
            self.group = None
