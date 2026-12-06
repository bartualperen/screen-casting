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
_DESKTOP_DIRS = [os.path.expanduser("~/.local/share/applications"), "/usr/local/share/applications",
                 "/usr/share/applications", "/var/lib/snapd/desktop/applications",
                 "/var/lib/flatpak/exports/share/applications",
                 os.path.expanduser("~/.local/share/flatpak/exports/share/applications")]
_ICON_DIRS = [os.path.expanduser("~/.local/share/icons/hicolor"), "/usr/share/icons/hicolor"]
_ICON_SIZES = ("512x512", "256x256", "scalable", "192x192", "128x128", "96x96", "64x64", "48x48")
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
ART_SIZE = 480


def find_icon(icon: str) -> str | None:
    """Icon file for an Icon= value (absolute path or a hicolor/pixmaps name), largest first."""
    if not icon:
        return None
    if os.path.isabs(icon):
        return icon if os.path.exists(icon) else None
    for base in _ICON_DIRS:
        for size in _ICON_SIZES:
            for ext in ("png", "svg"):
                f = os.path.join(base, size, "apps", f"{icon}.{ext}")
                if os.path.exists(f):
                    return f
    for ext in ("png", "svg"):
        f = f"/usr/share/pixmaps/{icon}.{ext}"
        if os.path.exists(f):
            return f
    return None


def desktop_info(candidates: list[str]) -> tuple[str | None, str | None]:
    """(Name, icon file) from the first desktop file found among candidate ids."""
    for cid in candidates:
        if not cid:
            continue
        for d in _DESKTOP_DIRS:
            f = os.path.join(d, cid + ".desktop")
            if not os.path.exists(f):
                continue
            name = icon = None
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    in_entry = False
                    for line in fh:
                        line = line.strip()
                        if line.startswith("["):
                            in_entry = line == "[Desktop Entry]"
                        elif in_entry and line.startswith("Name=") and name is None:
                            name = line[5:]
                        elif in_entry and line.startswith("Icon=") and icon is None:
                            icon = line[5:]
            except OSError:
                continue
            return name, find_icon(icon or "")
    return None, None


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
        # a friendlier name and an icon (shown when the player gives no cover art)
        entry = None
        try:
            r = bus.call_sync(name, MPRIS_PATH, "org.freedesktop.DBus.Properties", "Get",
                              GLib.Variant("(ss)", ("org.mpris.MediaPlayer2", "DesktopEntry")),
                              GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 1000, None)
            entry = r.unpack()[0]
        except GLib.Error:
            pass  # e.g. snaps deny it
        short = name[len(MPRIS_PREFIX):].split(".")[0]
        app_name, self.icon = desktop_info([entry, short, f"{short}_{short}", short.capitalize()])
        if app_name:
            self.identity = app_name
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
            "can_seek": bool(self._prop("CanSeek", False)),
            "art_url": md.get("mpris:artUrl") or ("file://" + self.icon if self.icon else ""),
            "art_kind": "cover" if md.get("mpris:artUrl") else "icon",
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
            case "seek_by" if value is not None:
                call("Seek", "(x)", (int(value) * 1000,))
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
    if pb.get_has_alpha():
        # JPEG has no alpha: flatten icons onto the panel's dark tile colour
        flat = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, pb.get_width(), pb.get_height())
        flat.fill(0x232323FF)
        pb.composite(flat, 0, 0, pb.get_width(), pb.get_height(), 0, 0, 1, 1,
                     GdkPixbuf.InterpType.BILINEAR, 255)
        pb = flat
    ok, data = pb.save_to_bufferv("jpeg", ["quality"], ["85"])
    return bytes(data)
