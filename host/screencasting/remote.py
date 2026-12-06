"""Remote control: what plays on the PC (MPRIS players and our cast players) and the volume.

Devices get a small JSON state once a second (and right after changes) plus the
album art as a JPEG; their buttons come back as CONTROL messages.
"""
import hashlib
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib  # noqa: E402

log = logging.getLogger(__name__)

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
ART_SIZE = 480


class MprisPlayer:
    def __init__(self, bus, name: str, on_change):
        self.bus = bus
        self.name = name
        self.last_playing = 0.0
        self.proxy = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, name, MPRIS_PATH,
                                            PLAYER_IFACE, None)
        self.proxy.connect("g-properties-changed", lambda *_: self._changed(on_change))
        try:
            ident = bus.call_sync(name, MPRIS_PATH, "org.freedesktop.DBus.Properties", "Get",
                                  GLib.Variant("(ss)", ("org.mpris.MediaPlayer2", "Identity")),
                                  GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 1000, None)
            self.identity = ident.unpack()[0]
        except GLib.Error:
            self.identity = name[len(MPRIS_PREFIX):].split(".")[0].capitalize()
        if self.status == "Playing":
            self.last_playing = time.monotonic()

    def _changed(self, on_change):
        if self.status == "Playing":
            self.last_playing = time.monotonic()
        on_change()

    def _prop(self, key, default=None):
        v = self.proxy.get_cached_property(key)
        return v.unpack() if v is not None else default

    @property
    def status(self) -> str:
        return self._prop("PlaybackStatus", "Stopped")

    @property
    def metadata(self) -> dict:
        return self._prop("Metadata", {}) or {}

    def position_us(self) -> int:
        try:  # Position is never signalled, so ask for it
            r = self.bus.call_sync(self.name, MPRIS_PATH, "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (PLAYER_IFACE, "Position")),
                                   GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 300, None)
            return int(r.unpack()[0])
        except (GLib.Error, TypeError, ValueError):
            return 0

    def state(self) -> dict:
        md = self.metadata
        artist = md.get("xesam:artist") or []
        return {
            "id": "mpris:" + self.name, "name": self.identity,
            "title": md.get("xesam:title") or "", "artist": ", ".join(artist) if isinstance(artist, list) else str(artist),
            "status": self.status, "position_ms": self.position_us() // 1000,
            "length_ms": int(md.get("mpris:length") or 0) // 1000,
            "can_next": bool(self._prop("CanGoNext", False)), "can_prev": bool(self._prop("CanGoPrevious", False)),
            "can_seek": bool(self._prop("CanSeek", False)), "art_url": md.get("mpris:artUrl") or "",
        }

    def control(self, action: str, value=None):
        def done(proxy, result):
            try:
                proxy.call_finish(result)
            except GLib.Error as e:
                log.debug("MPRIS %s: %s", self.name, e.message)

        def call(method, sig=None, args=None):
            # an explicit callback: without one PyGObject returns an asyncio awaitable
            self.proxy.call(method, GLib.Variant(sig, args) if sig else None, Gio.DBusCallFlags.NONE,
                            1000, None, done)
        match action:
            case "playpause":
                call("PlayPause")
            case "next":
                call("Next")
            case "prev":
                call("Previous")
            case "seek" if value is not None:
                track = self.metadata.get("mpris:trackid")
                if track:
                    call("SetPosition", "(ox)", (track, int(value) * 1000))
                else:
                    call("Seek", "(x)", (int(value) * 1000 - self.position_us(),))


class Mpris:
    """Keeps track of the MPRIS players on the session bus."""

    def __init__(self, on_change):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.on_change = on_change
        self.players: dict[str, MprisPlayer] = {}

    def start(self):
        names = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                   "ListNames", None, GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE,
                                   2000, None).unpack()[0]
        for n in names:
            if n.startswith(MPRIS_PREFIX):
                self._add(n)
        self.bus.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                                  "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE, self._owner_changed)

    def _add(self, name):
        try:
            self.players[name] = MprisPlayer(self.bus, name, self.on_change)
        except GLib.Error as e:
            log.debug("MPRIS player %s: %s", name, e.message)

    def _owner_changed(self, _c, _s, _p, _i, _sig, params, *_):
        name, _old, new = params.unpack()
        if not name.startswith(MPRIS_PREFIX):
            return
        if new:
            self._add(name)
        else:
            self.players.pop(name, None)
        self.on_change()

    def pick(self, preferred: str | None = None) -> MprisPlayer | None:
        """The player the user picked, else the one that played most recently."""
        if preferred and preferred.startswith("mpris:"):
            p = self.players.get(preferred[6:])
            if p:
                return p
        playing = [p for p in self.players.values() if p.status == "Playing"]
        pool = playing or list(self.players.values())
        return max(pool, key=lambda p: p.last_playing, default=None)


# -- volume of the default output ---------------------------------------------------
_VOL = re.compile(r"Volume:\s*([\d.]+)(\s*\[MUTED\])?")
_ENV = {**os.environ, "LC_ALL": "C"}


def volume() -> tuple[float, bool]:
    try:
        out = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True,
                             text=True, timeout=2, env=_ENV).stdout
    except (OSError, subprocess.SubprocessError):
        return 0.0, False
    m = _VOL.search(out)
    return (float(m.group(1)), bool(m.group(2))) if m else (0.0, False)


def set_volume(level: float):
    level = max(0.0, min(1.5, float(level)))
    subprocess.run(["wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", f"{level:.3f}"],
                   capture_output=True, timeout=2, check=False)


def toggle_mute():
    subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], capture_output=True, timeout=2,
                   check=False)


# -- album art --------------------------------------------------------------------
class ArtCache:
    """url -> (id, JPEG); loads in the background, calls on_ready() on the main loop."""

    def __init__(self, on_ready):
        self.on_ready = on_ready
        self.ready: dict[str, tuple[str, bytes]] = {}
        self.loading: set[str] = set()

    def get(self, url: str) -> tuple[str, bytes] | None:
        if not url:
            return None
        if url in self.ready:
            return self.ready[url]
        if url not in self.loading:
            self.loading.add(url)
            threading.Thread(target=self._load, args=(url,), daemon=True).start()
        return None

    def _load(self, url):
        try:
            if url.startswith("file://"):
                with open(urllib.parse.unquote(urllib.parse.urlparse(url).path), "rb") as f:
                    raw = f.read(8 << 20)
            elif url.startswith(("http://", "https://")):
                req = urllib.request.Request(url, headers={"User-Agent": "screen-casting"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    raw = r.read(8 << 20)
            else:
                return
            jpeg = scale_jpeg(raw)
        except Exception as e:  # noqa: BLE001 - art is optional
            log.debug("album art %s: %s", url, e)
            return
        finally:
            self.loading.discard(url)
        art_id = hashlib.sha1(url.encode()).hexdigest()[:12]
        if len(self.ready) > 32:
            self.ready.clear()
        self.ready[url] = (art_id, jpeg)
        GLib.idle_add(lambda: (self.on_ready(), False)[1])


def scale_jpeg(raw: bytes, size: int = ART_SIZE) -> bytes:
    loader = GdkPixbuf.PixbufLoader()
    loader.write(raw)
    loader.close()
    pb = loader.get_pixbuf()
    s = min(1.0, size / max(pb.get_width(), pb.get_height()))
    if s < 1.0:
        pb = pb.scale_simple(max(1, int(pb.get_width() * s)), max(1, int(pb.get_height() * s)),
                             GdkPixbuf.InterpType.BILINEAR)
    ok, data = pb.save_to_bufferv("jpeg", ["quality"], ["85"])
    return bytes(data)
