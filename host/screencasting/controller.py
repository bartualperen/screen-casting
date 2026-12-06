"""Ties everything together. All public methods run on the GLib/Qt main loop.

Lifecycle: a device connects -> a virtual monitor is created and streamed; the
device disconnects -> after `keep_monitor_s` the monitor is removed again (KWin
moves its windows back to the real screens).
"""
import logging
import time

from gi.repository import GLib

from . import audio, synctest
from .adb import AdbWatcher
from .config import Config, config_dir
from .encoder import Encoder
from .i18n import _
from .kwin import KWinBridge
from .portal import VirtualMonitor
from .server import Server

log = logging.getLogger(__name__)

IDLE, STARTING, STREAMING = "idle", "starting", "streaming"


def main_thread(fn):
    """Decorator: run fn on the main loop when called from a worker thread."""
    def wrapper(*args):
        GLib.idle_add(lambda: (fn(*args), False)[1])
    return wrapper


class Controller:
    def __init__(self, cfg: Config, sysmem=False):
        self.cfg = cfg
        self.sysmem = sysmem
        self.state = IDLE
        self.size = (1920, 1080)
        self.stats: dict = {}
        self.device_name = ""
        self.listeners = []  # called with no args whenever status changes
        self.notify = lambda title, text: log.info("%s: %s", title, text)

        self.server = Server(cfg.bind, cfg.port, cfg.fps,
                             main_thread(self._on_connect), main_thread(self._on_disconnect),
                             main_thread(self._on_stats), main_thread(self._on_info))
        self.encoder = Encoder(self.server.push_frame, self._on_encoder_error)
        self.server.request_keyframe = self.encoder.request_keyframe
        self.monitor: VirtualMonitor | None = None
        self.sink = audio.DelaySink()
        self.router = audio.StreamRouter()
        self.router.enabled = cfg.auto_route_audio
        self.watcher = audio.StreamWatcher(main_thread(self._refresh_routes))
        self.kwin = KWinBridge(self._on_device_pids, cfg.shortcut)
        self.adb = AdbWatcher(cfg.port, lambda: self.cfg.launch_on_plug, main_thread(self._on_adb))
        self._teardown = None
        self._route_timer = None
        self._sync_proc = None
        self._fps_mark = (time.monotonic(), 0)

    # -- lifecycle ----------------------------------------------------------
    def start(self):
        self.server.start()
        self.kwin.start()
        self.watcher.start()
        self.adb.start()
        self._changed()

    def shutdown(self):
        self.stop_sync_test()
        self._stop_stream()
        self.adb.stop()
        self.watcher.stop()
        self.kwin.stop()
        self.server.stop()

    # -- status -------------------------------------------------------------
    def status_text(self) -> str:
        if self.state == STARTING:
            return _("Starting virtual monitor…")
        if self.server.conn and self.state == STREAMING:
            return _("Connected: {name}", name=self.device_name or self.server.conn.name)
        return _("Waiting for a device")

    def _changed(self):
        for cb in list(self.listeners):
            cb()

    # -- settings (live) ----------------------------------------------------
    def set_video_delay(self, ms: int):
        self.cfg.video_delay_ms = int(ms)
        self.server.send_config(delay_ms=self.cfg.video_delay_ms)
        self.sink.set_delay(self.cfg.audio_delay_ms)

    def set_audio_offset(self, ms: int):
        self.cfg.audio_offset_ms = int(ms)
        self.sink.set_delay(self.cfg.audio_delay_ms)

    def set_bitrate(self, kbps: int):
        self.cfg.bitrate_kbps = int(kbps)
        self.encoder.set_bitrate(self.cfg.bitrate_kbps)

    def set_audio_target(self, target: str):
        self.cfg.audio_target = target
        self.sink.set_target(target)

    def set_auto_route(self, on: bool):
        self.cfg.auto_route_audio = on
        self.router.enabled = on
        self._refresh_routes()

    def save(self):
        self.cfg.save()

    # -- device connection --------------------------------------------------
    def _on_connect(self, conn):
        if conn is not self.server.conn:
            return
        self._cancel_teardown()
        if self.state == STREAMING:
            self.server.send_hello(*self.size, self.cfg.fps, self.cfg.video_delay_ms)
        elif self.state == IDLE:
            self._start_stream()
        self._changed()

    def _on_disconnect(self, _conn):
        if self.server.conn is None:
            self.stats = {}
            if self.state != IDLE:
                self._cancel_teardown()
                self._teardown = GLib.timeout_add_seconds(max(1, self.cfg.keep_monitor_s),
                                                          self._teardown_now)
        self._changed()

    def _on_info(self, conn, info):
        if conn is self.server.conn:
            self.device_name = info.get("model", "")
            self._changed()

    def _on_stats(self, conn, s):
        if conn is self.server.conn:
            enc = list(self.encoder.encode_ms)
            s["enc"] = round(sum(enc) / len(enc), 1) if enc else 0
            now, n = time.monotonic(), self.encoder.frame_count
            last_t, last_n = self._fps_mark
            s["src_fps"] = round((n - last_n) / (now - last_t)) if now > last_t else 0
            self._fps_mark = (now, n)
            self.stats = s
            self._changed()

    def _on_adb(self, kind, _serial, model):
        if kind == "not-installed":
            self.notify(_("Screen Casting"), _("The Android app is not installed on {name}.", name=model))

    # -- streaming ----------------------------------------------------------
    def _start_stream(self):
        self.state = STARTING
        self._changed()
        token_file = config_dir() / "restore_token"
        token = token_file.read_text().strip() if token_file.exists() else None
        self.monitor = VirtualMonitor()
        self.monitor.on_closed = self._on_monitor_closed

        def ready(fd, node, props, new_token):
            if new_token:
                token_file.parent.mkdir(parents=True, exist_ok=True)
                token_file.write_text(new_token)
            self.size = tuple(props.get("size", self.size))
            try:
                self.encoder.start(Encoder.describe(fd, node, self.cfg.fps, self.cfg.bitrate_kbps,
                                                    sysmem=self.sysmem))
            except Exception as e:  # noqa: BLE001 - surface any GStreamer failure to the user
                return failed(e)
            self.sink.start(self.cfg.audio_delay_ms, self.cfg.audio_target)
            self.state = STREAMING
            log.info("streaming virtual monitor %dx%d", *self.size)
            if self.server.conn:
                self.server.send_hello(*self.size, self.cfg.fps, self.cfg.video_delay_ms)
            GLib.timeout_add(800, lambda: (self._refresh_routes(), False)[1])
            self._changed()

        def failed(e):
            if token and "cancelled" in str(e):
                token_file.unlink(missing_ok=True)  # stale token: ask again next time
            self._stop_stream()
            self.notify(_("Screen Casting"), _("Virtual monitor could not be started: {err}", err=e))

        self.monitor.start(token, ready, failed)

    def _stop_stream(self):
        self._cancel_teardown()
        self.encoder.stop()
        if self.monitor:
            self.monitor.on_closed = None
            self.monitor.close()
            self.monitor = None
        self.router.release_all()
        self.sink.stop()
        self.state = IDLE
        self._changed()

    def _teardown_now(self):
        self._teardown = None
        if self.server.conn is None:
            log.info("no device for %ds: removing virtual monitor", self.cfg.keep_monitor_s)
            self._stop_stream()
        return False

    def _cancel_teardown(self):
        if self._teardown:
            GLib.source_remove(self._teardown)
            self._teardown = None

    def _on_monitor_closed(self):
        self.monitor = None
        self._stop_stream()

    def _on_encoder_error(self, msg):
        self._stop_stream()
        self.notify(_("Screen Casting"), msg)
        if self.server.conn:  # try again once the error is out of the way
            GLib.timeout_add_seconds(2, lambda: (self._start_stream() if self.state == IDLE
                                                 and self.server.conn else None, False)[1])

    # -- windows & audio ----------------------------------------------------
    def _on_device_pids(self, pids):
        self.router.device_pids = set(pids)
        self._refresh_routes()

    def _refresh_routes(self):
        # debounce bursts of window/stream events
        if self._route_timer:
            return
        def run():
            self._route_timer = None
            if self.sink.running:
                self.router.update()
                if self.router.routed:
                    # the filter only applies controls while audio flows; re-assert ours
                    self.sink.set_delay(self.cfg.audio_delay_ms)
            return False
        self._route_timer = GLib.timeout_add(250, run)

    @property
    def can_retry(self) -> bool:
        return self.state == IDLE and self.server.conn is not None

    def retry(self):
        if self.can_retry:
            self._start_stream()

    def send_active_window(self):
        self.kwin.toggle_active_window()

    # -- calibration ----------------------------------------------------------
    def start_sync_test(self):
        self.stop_sync_test()
        self._sync_proc = synctest.play()
        if self._sync_proc:
            GLib.timeout_add(1500, lambda: (self.kwin.move_to_device(synctest.TITLE), False)[1])

    def stop_sync_test(self):
        if self._sync_proc:
            self._sync_proc.terminate()
            self._sync_proc = None

    @property
    def sync_test_running(self) -> bool:
        return self._sync_proc is not None and self._sync_proc.poll() is None
