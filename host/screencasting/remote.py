"""Remote control: what plays on the PC (MPRIS players) and the volume.

Devices get a small JSON state once a second while something plays (and right after
changes) plus the album art; their buttons come back as CONTROL messages.
"""
import base64
import collections
import glob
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

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import icons  # noqa: E402

log = logging.getLogger(__name__)

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
_DESKTOP_DIRS = [os.path.expanduser("~/.local/share/applications"), "/usr/local/share/applications",
                 "/usr/share/applications", "/var/lib/snapd/desktop/applications",
                 "/var/lib/flatpak/exports/share/applications",
                 os.path.expanduser("~/.local/share/flatpak/exports/share/applications")]
MPRIS_PATH = "/org/mpris/MediaPlayer2"
BUS_NAME = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
ART_SIZE = 480


def desktop_info(candidates: list[str]) -> tuple[str | None, str | None]:
    """(Name, Icon) from the first desktop file found among candidate ids. The icon is
    looked up later, on the art thread (indexing an icon theme takes a moment)."""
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
            return name, icon
    return None, None


_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def youtube_thumbnails(page_url: str | None) -> list[str]:
    """Covers for a YouTube video (xesam:url): browsers often send no artUrl for them, or drop it
    when the page updates its metadata. maxresdefault is missing for some videos; mqdefault
    always exists (hqdefault/sddefault have black bars)."""
    if not page_url:
        return []
    try:
        u = urllib.parse.urlparse(page_url)
    except ValueError:
        return []
    host = (u.hostname or "").lower()
    vid = None
    if host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    elif host == "youtube.com" or host.endswith(".youtube.com"):
        if u.path == "/watch":
            vid = (urllib.parse.parse_qs(u.query).get("v") or [""])[0]
        else:
            parts = u.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed"):
                vid = parts[1]
    if not vid or not _YT_ID.match(vid):
        return []
    return [f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg", f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"]


# where Firefox and its forks (Zen, LibreWolf, Floorp...) keep the cover of what plays:
# $XDG_DATA_HOME/firefox-mpris, also inside Flatpak and Snap homes. Only the current one is kept.
FIREFOX_ART_GLOBS = ("~/.local/share/firefox-mpris/*", "~/.var/app/*/data/firefox-mpris/*",
                     "~/snap/*/current/.local/share/firefox-mpris/*")


def newest_firefox_art() -> tuple[str, float] | None:
    """(path, mtime) of the newest cover a Firefox-family browser wrote."""
    best = None
    for pattern in FIREFOX_ART_GLOBS:
        for f in glob.glob(os.path.expanduser(pattern)):
            try:
                m = os.stat(f).st_mtime
            except OSError:
                continue
            if best is None or m > best[1]:
                best = (f, m)
    return best


def readable_path(path: str, pid: int | None = None) -> str:
    """A file a sandboxed player wrote, as this process can read it. Snaps and Flatpaks have a
    private /tmp (Chromium writes its covers there): look through the player's own view of the
    file system (/proc/<pid>/root) and the Flatpak instances' private /tmp."""
    if os.path.exists(path) or not os.path.isabs(path):
        return path
    candidates = [f"/proc/{pid}/root{path}"] if pid else []
    if path.startswith("/tmp/"):
        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        candidates += [d + path[4:] for d in glob.glob(os.path.join(runtime, ".flatpak", "*", "tmp"))]
    for c in candidates:
        try:
            if os.path.isfile(c):
                return c
        except OSError:
            pass
    return path


class MprisPlayer:
    def __init__(self, bus, name: str, on_change):
        self.bus = bus
        self.name = name
        self.last_playing = 0.0
        self._last_art: tuple[tuple, str] | None = None  # (track, artUrl): kept while the track plays
        self._track: tuple | None = None
        self._track_since = 0.0  # wall clock when the track was first seen; 0: playing already when we came
        self.firefox = name[len(MPRIS_PREFIX):].startswith("firefox")
        # properties a player only invalidates (instead of sending the new value) are fetched again
        self.proxy = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.GET_INVALIDATED_PROPERTIES, None, name,
                                            MPRIS_PATH, PLAYER_IFACE, None)
        try:
            self.pid = bus.call_sync(BUS_NAME, BUS_PATH, BUS_NAME, "GetConnectionUnixProcessID",
                                     GLib.Variant("(s)", (name,)), GLib.VariantType("(u)"),
                                     Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
        except GLib.Error:
            self.pid = None
        self.proxy.connect("g-properties-changed", lambda _p, changed, _inv: self._changed(on_change, changed))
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

    def _changed(self, on_change, changed=None):
        # Firefox sends the cover in one PropertiesChanged and drops it again in the next one,
        # often within the same second: note it as it comes
        md = changed.lookup_value("Metadata", None) if changed is not None else None
        if md is not None:
            self._note_track(md.unpack() or {})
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

    @staticmethod
    def _track_key(md: dict) -> tuple:
        artist = md.get("xesam:artist") or []
        return (md.get("mpris:trackid"), md.get("xesam:title"), tuple(artist) if isinstance(artist, list) else artist,
                md.get("xesam:url"))

    def _note_track(self, md: dict) -> tuple:
        track = self._track_key(md)
        if track != self._track:
            if self._track is not None:  # a change we saw happen (not the track playing at start)
                self._track_since = time.time()
            self._track = track
        if md.get("mpris:artUrl"):
            self._last_art = (track, md["mpris:artUrl"])
        return track

    def art_candidates(self) -> list[tuple[str, str]]:
        """(url, kind) to try in order: the player's cover, the cover a Firefox-family browser
        wrote for this track, a YouTube thumbnail, the app icon. Browsers often drop artUrl
        right after sending it (or when the page updates its metadata): the last cover is kept
        while the same track plays."""
        md = self.metadata
        track = self._note_track(md)
        art = md.get("mpris:artUrl") or ""
        if not art and self._last_art and self._last_art[0] == track:
            art = self._last_art[1]
        if not art and self.firefox:
            # the file is written when the track starts; one older than the track belongs to another
            hit = newest_firefox_art()
            if hit and hit[1] >= self._track_since - 3:
                art = GLib.filename_to_uri(hit[0], None)
        if art.startswith("https://open.spotify.com/image/"):  # older Spotify clients: a page, not the image
            art = "https://i.scdn.co/image/" + art.rsplit("/", 1)[1]
        out = []
        if art.startswith("file://"):
            try:
                path = readable_path(GLib.filename_from_uri(art)[0], self.pid)
                art = GLib.filename_to_uri(path, None)
            except GLib.Error:
                pass
        if art:
            out.append((art, "cover"))
        out += [(u, "cover") for u in youtube_thumbnails(md.get("xesam:url"))]
        if self.icon:
            out.append(("icon:" + self.icon, "icon"))
        return out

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
        names = self.bus.call_sync(BUS_NAME, BUS_PATH, BUS_NAME, "ListNames", None, GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE,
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
    """Pictures for the devices: url -> (id, image), loaded in the background; on_ready() runs
    on the main loop when one arrives.

    The id is known before the picture is loaded, so a device can keep showing the previous
    cover until the new one arrives. Files are keyed by their size and time too: some players
    write every cover to the same file. A failed load is tried again soon (a browser may announce
    a cover before it has written the file), then once a minute.
    """

    MAX = 32
    RETRY_S = (2, 5, 15, 60)

    def __init__(self, on_ready):
        self.on_ready = on_ready
        self.ready: collections.OrderedDict[str, tuple[str, bytes]] = collections.OrderedDict()
        self.loading: set[str] = set()
        self.failed: dict[str, tuple[float, int]] = {}  # key -> (when, attempts)
        self.by_id: dict[str, bytes] = {}

    @staticmethod
    def key(url: str) -> str:
        if url.startswith("file://"):
            try:
                st = os.stat(GLib.filename_from_uri(url)[0])
                return f"{url}#{st.st_mtime_ns}:{st.st_size}"
            except (OSError, GLib.Error):
                return url
        return url

    @staticmethod
    def art_id(key: str) -> str:
        return hashlib.sha1(key.encode()).hexdigest()[:12]

    def lookup(self, url: str) -> tuple[str, str | None]:
        """("ready", id), ("loading", id) or ("failed", None); starts loading when needed."""
        if not url:
            return "failed", None
        key = self.key(url)
        hit = self.ready.get(key)
        if hit:
            return "ready", hit[0]
        if key in self.loading:
            return "loading", self.art_id(key)
        when, attempts = self.failed.get(key, (0.0, 0))
        if attempts:
            wait = self.RETRY_S[min(attempts, len(self.RETRY_S)) - 1]
            if time.monotonic() - when < wait:
                return "failed", None
        self.loading.add(key)
        threading.Thread(target=self._load, args=(url, key), daemon=True).start()
        return "loading", self.art_id(key)

    def get(self, url: str) -> tuple[str, bytes] | None:
        state, _aid = self.lookup(url)
        return self.ready.get(self.key(url)) if state == "ready" else None

    def pick(self, candidates: list[tuple[str, str]]) -> tuple[str, str]:
        """(id, kind) of the first candidate that is loaded or still loading; ("", "") if none."""
        for url, kind in candidates:
            state, aid = self.lookup(url)
            if state != "failed":
                return aid, kind
        return "", ""

    def image(self, art_id: str) -> bytes | None:
        return self.by_id.get(art_id)

    def _load(self, url, key):
        try:
            image = load_art(url)
        except Exception as e:  # noqa: BLE001 - art is optional
            log.debug("album art %s: %s", url[:200], e)
            image = None
        GLib.idle_add(self._done, key, image)

    def _done(self, key, image):
        self.loading.discard(key)
        if image is None:
            _when, attempts = self.failed.get(key, (0.0, 0))
            self.failed[key] = (time.monotonic(), attempts + 1)
            if attempts == 0:
                self.on_ready()  # fall back to the next candidate now
            return False
        self.failed.pop(key, None)
        aid = self.art_id(key)
        self.ready[key] = (aid, image)
        self.by_id[aid] = image
        while len(self.ready) > self.MAX:
            _k, (old, _img) = self.ready.popitem(last=False)
            self.by_id.pop(old, None)
        if len(self.failed) > 256:
            self.failed.clear()
        self.on_ready()
        return False


def load_art(url: str) -> bytes | None:
    """Cover (file/http/data URL) or app icon ("icon:<name>") -> image bytes for the device."""
    if url.startswith("icon:"):
        path = icons.find(url[5:])
        return icons.icon_file_image(path, 256) if path else None
    if url.startswith("file://"):
        with open(GLib.filename_from_uri(url)[0], "rb") as f:
            raw = f.read(8 << 20)
    elif url.startswith(("http://", "https://")):
        req = urllib.request.Request(url, headers={"User-Agent": "screen-casting"})
        with urllib.request.urlopen(req, timeout=8) as r:
            raw = r.read(8 << 20)
    elif url.startswith("data:") and ";base64," in url[:100]:
        raw = base64.b64decode(url.split(",", 1)[1])
    else:
        return None
    if not raw:
        raise ValueError("empty image")
    return scale_art(raw)


def scale_art(raw: bytes, size: int = ART_SIZE) -> bytes:
    """Covers -> JPEG; app icons (transparent) -> PNG, drawn on the device's themed background."""
    return icons.scale_image(raw, size)
