"""Casting: plays files and links on a device with mpv.

Each device gets its own mpv. Its window carries a marker in the title and is moved
onto that device's monitor (full screen); its audio goes straight to the device's
delayed output, so picture and sound stay in sync. mpv is controlled through its
JSON IPC socket. Links (YouTube etc.) are opened by mpv's yt-dlp hook, limited to
the device's screen height.
"""
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from gi.repository import GLib

from .config import cache_dir
from .i18n import _

log = logging.getLogger(__name__)

PROPS = ("media-title", "pause", "duration", "time-pos", "idle-active", "playlist-count")


def available() -> bool:
    return shutil.which("mpv") is not None


def normalize(source: str) -> str:
    """Absolute path for files, unchanged URLs."""
    if "://" in source:
        return source
    return str(Path(source).expanduser().resolve())


def ytdl_format(height: int) -> str:
    h = max(240, int(height))
    return f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"


class Mpv:
    """mpv process + JSON IPC client. Callbacks run on the main loop."""

    def __init__(self, tag: str, sink: str, max_height: int, on_change, on_error=None):
        self.on_error = on_error or (lambda msg: None)
        self.tag = tag
        self.sink = sink
        self.max_height = max_height
        self.on_change = on_change
        self.proc: subprocess.Popen | None = None
        self.sock: socket.socket | None = None
        self.state: dict = {}
        self._lock = threading.Lock()
        run = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "screen-casting"
        run.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = run / f"mpv-{tag}.sock"

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None and self.sock is not None

    @property
    def marker(self) -> str:
        return f"[cast {self.tag}]"

    def start(self) -> bool:
        if self.running:
            return True
        self.path.unlink(missing_ok=True)
        env = {**os.environ, "PULSE_SINK": self.sink}
        cache_dir().mkdir(parents=True, exist_ok=True)
        log_file = open(cache_dir() / f"mpv-{self.tag}.log", "w")
        self.proc = subprocess.Popen([
            "mpv", "--idle=yes", "--force-window=no", "--keep-open=no", "--fs",
            "--no-input-terminal", "--msg-level=all=warn", "--osd-level=1",
            f"--title={self.marker} ${{media-title}}",
            f"--input-ipc-server={self.path}",
            "--ao=pipewire,pulse,", f"--audio-device=pipewire/{self.sink}",
            "--hwdec=auto-safe", f"--ytdl-format={ytdl_format(self.max_height)}",
            "--image-display-duration=inf",
        ], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log_file,
            start_new_session=True)
        log_file.close()
        for _ in range(50):  # wait for the IPC socket
            if self.proc.poll() is not None:
                log.warning("mpv exited, see %s", cache_dir() / f"mpv-{self.tag}.log")
                self.proc = None
                return False
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(self.path))
                self.sock = s
                break
            except OSError:
                time.sleep(0.1)
        if not self.sock:
            self.quit()
            return False
        threading.Thread(target=self._reader, name=f"mpv-{self.tag}", daemon=True).start()
        for i, p in enumerate(PROPS, 1):
            self.command("observe_property", i, p)
        return True

    def command(self, *args):
        s = self.sock
        if not s:
            return
        data = (json.dumps({"command": list(args)}) + "\n").encode()
        with self._lock:
            try:
                s.sendall(data)
            except OSError:
                self.sock = None

    def quit(self):
        if self.sock:
            self.command("quit")
        if self.proc:
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        self.proc = None
        if self.sock:
            self.sock.close()
            self.sock = None
        self.state = {}
        self.path.unlink(missing_ok=True)

    def _reader(self):
        buf = b""
        s = self.sock
        while s is not None:
            try:
                chunk = s.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("event") == "end-file" and msg.get("reason") == "error":
                    err = msg.get("file_error") or "error"
                    GLib.idle_add(lambda e=err: (self.on_error(e), False)[1])
                elif msg.get("event") == "property-change":
                    self.state[msg["name"]] = msg.get("data")
                    if msg["name"] != "time-pos":  # too chatty for the UI
                        GLib.idle_add(lambda: (self.on_change(), False)[1])
        GLib.idle_add(lambda: (self._on_exit(), False)[1])

    def _on_exit(self):
        self.sock = None
        self.state = {}
        self.on_change()


class CastPlayer:
    """Casting for one DeviceSession."""

    def __init__(self, session):
        self.s = session
        self.mpv: Mpv | None = None
        self._thumb_n = 0
        self._thumb_title = None
        self._thumb_at = 0.0

    def art_url(self) -> str:
        """A frame of what plays, as the remote's cover: taken when the title changes and every
        30 s (mpv writes it asynchronously; the art loader retries until the file is complete)."""
        if not self.active or not self.mpv:
            return ""
        now = time.monotonic()
        if self.title != self._thumb_title or now - self._thumb_at > 30:
            self._thumb_title, self._thumb_at = self.title, now
            self._thumb_n += 1
            self._thumb(self._thumb_n - 2).unlink(missing_ok=True)
            self.mpv.command("screenshot-to-file", str(self._thumb(self._thumb_n)), "video")
        return f"file://{self._thumb(self._thumb_n)}"

    def _thumb(self, n: int) -> Path:
        return cache_dir() / f"cast-{self.s.index}-{n}.jpg"

    @property
    def active(self) -> bool:
        return bool(self.mpv and self.mpv.running and not self.mpv.state.get("idle-active", True))

    @property
    def title(self) -> str:
        return (self.mpv.state.get("media-title") or "") if self.mpv else ""

    @property
    def paused(self) -> bool:
        return bool(self.mpv and self.mpv.state.get("pause"))

    @property
    def playlist_count(self) -> int:
        return int(self.mpv.state.get("playlist-count") or 0) if self.mpv else 0

    def progress(self) -> tuple[float, float]:
        st = self.mpv.state if self.mpv else {}
        return float(st.get("time-pos") or 0), float(st.get("duration") or 0)

    def play(self, sources: list[str], append=False) -> str:
        pos = self.s.output_pos()
        if pos is None:
            return "device monitor is not ready"
        if not available():
            return "mpv is not installed"
        height = (self.s.size or (0, 1080))[1]
        if self.mpv is None or not self.mpv.running:
            self.mpv = Mpv(str(self.s.index), self.s.sink.name, height, self.s.ctl.changed, self._on_error)
            if not self.mpv.start():
                return "mpv could not be started"
        if not append:
            self.mpv.command("set_property", "pause", False)  # mpv keeps "paused" across files
        for i, src in enumerate(sources):
            mode = "append-play" if (append or i > 0) else "replace"
            self.mpv.command("loadfile", normalize(src), mode)
        # the window (re)appears for every new file; put it on the device
        self.s.ctl.kwin.place(self.mpv.marker, *pos)
        log.info("%s: casting %s", self.s.name, ", ".join(sources))
        return "ok"

    def _on_error(self, err: str):
        log.warning("%s: playback failed: %s", self.s.name, err)
        self.s.ctl.notify(_("Screen Casting"), _("Could not play it on {name}: {err}. Links may need a newer "
                                                 "yt-dlp; details in {log}.", name=self.s.name, err=err,
                                                 log=cache_dir() / f"mpv-{self.mpv.tag if self.mpv else ''}.log"))

    def control(self, action: str, arg: float = 0) -> str:
        if not self.mpv or not self.mpv.running:
            return "nothing is playing"
        match action:
            case "pause":
                self.mpv.command("cycle", "pause")
            case "stop":
                self.mpv.command("stop")
            case "next":
                self.mpv.command("playlist-next")
            case "prev":
                self.mpv.command("playlist-prev")
            case "seek":
                self.mpv.command("seek", arg, "relative")
            case "seek_to":
                self.mpv.command("seek", arg, "absolute")
            case _:
                return f"unknown action {action}"
        return "ok"

    def quit(self):
        if self.mpv:
            self.mpv.quit()
            self.mpv = None
