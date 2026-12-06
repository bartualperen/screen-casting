"""One device: its connection, virtual monitor, encoder and delayed audio output."""
import logging
import time

from gi.repository import GLib

from . import display
from . import protocol as P
from .audio import SINK_PREFIX, DelaySink
from .cast import CastPlayer
from .encoder import Encoder
from .i18n import _
from .portal import VirtualMonitor
from .touchmouse import TouchMouse

log = logging.getLogger(__name__)

IDLE, STARTING, STREAMING = "idle", "starting", "streaming"

# settings a device can override; defaults come from Config
DEVICE_SETTINGS = ("video_delay_ms", "wifi_video_delay_ms", "audio_offset_ms", "bitrate_kbps",
                   "scale", "resolution")


def main_thread(fn):
    """Decorator: run fn on the main loop when called from a worker thread."""
    def wrapper(*args):
        GLib.idle_add(lambda: (fn(*args), False)[1])
    return wrapper


class DeviceSession:
    def __init__(self, ctl, device_id: str, index: int):
        self.ctl = ctl
        self.id = device_id
        self.index = index
        self.conn = None
        self.name = ctl.store.get(device_id).get("name", device_id)
        self.state = IDLE
        self.monitor: VirtualMonitor | None = None
        self.output_id: int | None = None
        self.size: tuple[int, int] | None = None
        self.stats: dict = {}
        self.encoder = Encoder(self._on_frame, self._on_encoder_error, main_thread(self._on_size))
        self.sink = DelaySink(f"{SINK_PREFIX}_{index}", _("Screen Casting – {name} (delayed)", name=self.name))
        self.cast = CastPlayer(self)
        self.has_windows = False      # something is shown on its monitor (else: remote panel)
        self.logical: tuple[float, float] | None = None  # monitor size in logical pixels
        self.origin: tuple[int, int] | None = None  # monitor position in the layout
        self.desired = None  # (w, h, scale, (x, y)) we asked KScreen for
        self.mouse: TouchMouse | None = None
        self.remote_player = None     # player picked on the device ("cast", "mpris:<name>")
        self.remote_last = None       # last state sent
        self._teardown = None
        self._hello_timer = None
        self._fps_mark = (time.monotonic(), 0)

    # -- settings -----------------------------------------------------------
    def setting(self, key):
        per = self.ctl.store.get(self.id).get("settings", {})
        return per.get(key, getattr(self.ctl.cfg, key))

    @property
    def video_delay_ms(self) -> int:
        """Wi-Fi needs more headroom for jitter than USB."""
        key = "wifi_video_delay_ms" if self.conn and self.conn.secure else "video_delay_ms"
        return int(self.setting(key))

    @property
    def audio_delay_ms(self) -> int:
        return max(0, self.video_delay_ms + int(self.setting("audio_offset_ms")))

    def apply(self, key):
        """Applies a changed setting live."""
        if key in ("video_delay_ms", "wifi_video_delay_ms") and self.conn:
            self.conn.send(P.T_CONFIG, {"delay_ms": self.video_delay_ms})
        if key in ("video_delay_ms", "wifi_video_delay_ms", "audio_offset_ms"):
            self.sink.set_delay(self.audio_delay_ms)
        elif key == "bitrate_kbps":
            self.encoder.set_bitrate(int(self.setting("bitrate_kbps")))
        elif key in ("scale", "resolution") and self.resolve_output() is not None:
            self._configure_output()  # the stream renegotiates; on_size sends a new HELLO

    def target_size(self) -> tuple[int, int]:
        res = str(self.setting("resolution"))
        if "x" in res:
            w, h = res.lower().split("x")
            return int(w) // 8 * 8, int(h) // 8 * 8
        info = self.conn.info if self.conn else self.ctl.store.get(self.id).get("info", {})
        if info.get("stream_w") and info.get("stream_h"):
            return int(info["stream_w"]) // 8 * 8, int(info["stream_h"]) // 8 * 8
        return display.stream_size(int(info.get("width", 1920)), int(info.get("height", 1080)))

    def target_scale(self, width: int) -> float:
        scale = float(self.setting("scale") or 0)
        if scale > 0:
            return scale
        info = self.conn.info if self.conn else self.ctl.store.get(self.id).get("info", {})
        return display.auto_scale(width, int(info.get("width", 0)), int(info.get("height", 0)),
                                  float(info.get("xdpi", 0)))

    def _configure_output(self):
        w, h = self.target_size()
        scale = self.target_scale(w)
        log.info("%s: monitor %dx%d at scale %g", self.name, w, h, scale)
        keep = tuple(self.origin) if self.origin is not None else None
        _ok, pos = display.configure(self.output_id, w, h, scale, keep)
        self.desired = (w, h, scale, pos)
        self.logical = (w / scale, h / scale)
        self.origin = pos

    def verify_output(self):
        """All our monitors share one output name, and KScreen keeps one configuration per name:
        when a monitor comes or goes it copies the last one to all of them. Put ours back."""
        if self.desired is None:
            return
        o = self.resolve_output()
        if o is not None and not display.matches(o, *self.desired):
            log.info("%s: monitor settings were changed from outside, re-applying", self.name)
            w, h, scale, pos = self.desired
            display.configure(o["id"], w, h, scale, pos)

    # -- connection -----------------------------------------------------------
    def attach(self, conn):
        old, self.conn = self.conn, conn
        if old and old is not conn:
            old.close()
        conn.request_keyframe = self.encoder.request_keyframe
        self.name = conn.name
        self.ctl.store.get(self.id)["info"] = dict(conn.info, token=None, nonce=None)
        self._cancel_teardown()
        if self.state == STREAMING and self.size:
            if self.resolve_output() is not None and display.current_size(self.output_id) != self.target_size():
                self._configure_output()  # e.g. the app now reports a different screen
            conn.hello(*self.size, self.ctl.cfg.fps, self.video_delay_ms, self.can_touch)
            self.sink.set_delay(self.audio_delay_ms)  # USB <-> Wi-Fi changes the delay
        elif self.state == IDLE:
            self.ctl.queue_start(self)

    def detach(self, conn):
        if conn is not self.conn:
            return
        self.conn = None
        self.stats = {}
        if self.state != IDLE:
            self._cancel_teardown()
            self._teardown = GLib.timeout_add_seconds(max(1, self.ctl.cfg.keep_monitor_s), self._teardown_now)

    def _teardown_now(self):
        self._teardown = None
        if self.conn is None:
            log.info("%s gone for %ds: removing its monitor", self.name, self.ctl.cfg.keep_monitor_s)
            self.stop_stream()
            self.ctl.forget_session(self)
        return False

    def _cancel_teardown(self):
        if self._teardown:
            GLib.source_remove(self._teardown)
            self._teardown = None

    # -- streaming ----------------------------------------------------------
    def start_stream(self, done):
        """Creates the virtual monitor and starts encoding. done() is called either way."""
        self.state = STARTING
        self.ctl.changed()
        stored = self.ctl.store.get(self.id)
        before = {o["id"] for o in display.virtual_outputs()}
        self.monitor = VirtualMonitor(remote=bool(self.ctl.cfg.touch_input))
        self.monitor.on_closed = self._on_monitor_closed

        def ready(fd, node, props, token):
            if self.monitor.can_input:
                self.mouse = TouchMouse(self.monitor, lambda: self.origin, self._touch_failed)
            if token:
                stored["restore_token"] = token
                self.ctl.store.save()
            claimed = self.ctl.claimed_outputs()
            new = [o for o in display.virtual_outputs() if o["id"] not in before and o["id"] not in claimed]
            if not new:  # fall back to any virtual monitor nobody owns
                new = [o for o in display.virtual_outputs() if o["id"] not in claimed]
            self.output_id = new[0]["id"] if new else None
            if self.output_id is not None:
                self._configure_output()
            GLib.timeout_add(400, lambda: (start_encoder(fd, node), False)[1])

        def start_encoder(fd, node):
            try:
                self.encoder.start(Encoder.describe(fd, node, self.ctl.cfg.fps, int(self.setting("bitrate_kbps")),
                                                    sysmem=self.ctl.sysmem))
            except Exception as e:  # noqa: BLE001 - surface any GStreamer failure
                return failed(e)
            self.sink.start(self.audio_delay_ms, self.ctl.cfg.audio_target)
            self.ctl.verify_outputs_soon()
            self.state = STREAMING
            log.info("%s: streaming", self.name)
            self.ctl.changed()
            GLib.timeout_add(800, lambda: (self.ctl.refresh_routes(), False)[1])
            done()

        def failed(e):
            if stored.get("restore_token") and "cancelled" in str(e):
                stored.pop("restore_token", None)  # stale token: ask again next time
            self.stop_stream()
            self.ctl.notify(_("Screen Casting"), _("Virtual monitor could not be started: {err}", err=e))
            done()

        self.monitor.start(stored.get("restore_token"), ready, failed)

    def stop_stream(self):
        self._cancel_teardown()
        self.cast.quit()
        self.encoder.stop()
        if self.monitor:
            self.monitor.on_closed = None
            self.monitor.close()
            self.monitor = None
        self.ctl.router.release(self.sink.name)
        self.sink.stop()
        self.output_id = None
        self.size = None
        self.has_windows = False
        self.remote_last = None
        self.mouse = None
        self.origin = None
        self.desired = None
        self.state = IDLE
        self.ctl.verify_outputs_soon()  # KScreen may now copy settings onto the others
        self.ctl.changed()

    @property
    def can_touch(self) -> bool:
        return bool(self.monitor and self.monitor.can_input and self.mouse and not self.mouse.disabled)

    def touch(self, action: int, slot: int, x: float, y: float):
        """x, y in 0..1 of the picture -> logical coordinates on this monitor."""
        if self.can_touch and self.logical:
            w, h = self.logical
            self.mouse.touch(action, slot, min(max(x, 0.0), 1.0) * w, min(max(y, 0.0), 1.0) * h)

    def _touch_failed(self):
        self.ctl.notify(_("Screen Casting"), _("Touch input is off for {name}: the pointer did not land on "
                                               "its monitor.", name=self.name))
        if self.conn and self.size:
            self.conn.hello(*self.size, self.ctl.cfg.fps, self.video_delay_ms, False)

    def resolve_output(self) -> dict | None:
        """KScreen renumbers outputs when another one goes away, but our monitor stays where we
        put it: find it by id if that still matches its position, else by position."""
        if self.output_id is None:
            return None
        outs = display.virtual_outputs()
        for o in outs:
            if o["id"] == self.output_id and (self.origin is None or
                                              (o["pos"]["x"], o["pos"]["y"]) == tuple(self.origin)):
                return o
        if self.origin is not None:
            for o in outs:
                if (o["pos"]["x"], o["pos"]["y"]) == tuple(self.origin):
                    log.debug("%s: monitor is now output %s", self.name, o["id"])
                    self.output_id = o["id"]
                    return o
        # moved by someone else (KScreen restoring a shared layout): trust the id
        return next((o for o in outs if o["id"] == self.output_id), None)

    def output_pos(self) -> tuple[int, int] | None:
        o = self.resolve_output()
        return (o["pos"]["x"], o["pos"]["y"]) if o else None

    # -- callbacks ------------------------------------------------------------
    def _on_frame(self, data, capture_ns, key):  # encoder thread
        c = self.conn
        if c:
            c.push_video(data, capture_ns, key)

    def _on_size(self, w, h):
        self.size = (w, h)
        if self._hello_timer:
            GLib.source_remove(self._hello_timer)
            self._hello_timer = None
        if self.output_id is not None and (w, h) != self.target_size():
            # KWin often sends a few frames at the old size right after a resize: give the
            # new size a moment instead of making the device rebuild its decoder twice.
            self._hello_timer = GLib.timeout_add(1500, self._send_hello)
        else:
            self._send_hello()

    def _send_hello(self):
        self._hello_timer = None
        if self.conn and self.size:
            self.conn.hello(*self.size, self.ctl.cfg.fps, self.video_delay_ms, self.can_touch)
        return False

    def _on_encoder_error(self, msg):
        self.stop_stream()
        self.ctl.notify(_("Screen Casting"), msg)
        if self.conn:
            GLib.timeout_add_seconds(2, lambda: (self.ctl.queue_start(self)
                                                 if self.state == IDLE and self.conn else None, False)[1])

    def _on_monitor_closed(self):
        self.monitor = None
        self.stop_stream()

    def update_stats(self, s: dict):
        enc = list(self.encoder.encode_ms)
        s["enc"] = round(sum(enc) / len(enc), 1) if enc else 0
        now, n = time.monotonic(), self.encoder.frame_count
        last_t, last_n = self._fps_mark
        s["src_fps"] = round((n - last_n) / (now - last_t)) if now > last_t else 0
        self._fps_mark = (now, n)
        s["dropped"] = self.conn.dropped if self.conn else 0
        self.stats = s

    def status_text(self) -> str:
        via = f" ({self.conn.transport_name})" if self.conn else ""
        if self.state == STARTING:
            return _("{name}: starting…", name=self.name)
        if self.conn and self.state == STREAMING:
            s = self.stats
            if s:
                return _("{name}{via}: {fps} fps · {e2e:.0f} ms", name=self.name, via=via,
                         fps=s.get("fps", 0), e2e=s.get("e2e", 0))
            return f"{self.name}{via}"
        return _("{name}: disconnected", name=self.name)
