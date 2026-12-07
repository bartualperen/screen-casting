"""One connected device: its connection, the player it picked and what it was sent last."""
from gi.repository import GLib

from .i18n import _


def main_thread(fn):
    """Decorator: run fn on the main loop when called from a worker thread."""
    def wrapper(*args):
        GLib.idle_add(lambda: (fn(*args), False)[1])
    return wrapper


class DeviceSession:
    def __init__(self, ctl, device_id: str):
        self.ctl = ctl
        self.id = device_id
        self.conn = None
        self.name = ctl.store.get(device_id).get("name", device_id)
        self.remote_player = None     # player picked on the device ("mpris:<name>")
        self.remote_last = None       # last now-playing state sent
        self.notes_last = None        # last notification list sent
        self.deck_last = None         # last notes (Deck) state sent
        self.weather_last = None      # last weather sent
        self.battery: dict = {}       # {"battery": percent, "charging": bool} as the device reports it

    def attach(self, conn):
        old, self.conn = self.conn, conn
        if old and old is not conn:
            old.close()
        self.name = conn.name
        self.remote_last = None
        self.notes_last = None
        self.deck_last = None
        self.weather_last = None
        self.ctl.store.get(self.id)["info"] = dict(conn.info, token=None, nonce=None)

    def detach(self, conn) -> bool:
        """True if this was the session's current connection."""
        if conn is not self.conn:
            return False
        self.conn = None
        self.battery = {}
        return True

    @property
    def ready(self) -> bool:
        return bool(self.conn and self.conn.ready and self.conn.alive)

    def status_text(self) -> str:
        if not self.conn:
            return _("{name}: disconnected", name=self.name)
        text = f"{self.name} ({self.conn.transport_name})"
        level = self.battery.get("battery")
        if isinstance(level, (int, float)) and level >= 0:
            text += " · " + _("battery {level}%", level=int(level))
            if self.battery.get("charging"):
                text += " ⚡"
        return text
