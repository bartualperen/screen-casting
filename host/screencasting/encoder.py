"""GStreamer pipeline: PipeWire screencast -> VAAPI H.264 -> appsink.

Capture timestamps are taken when a frame leaves pipewiresrc. vah264enc rewrites
PTS, so timestamps are matched to encoded frames in FIFO order at the encoder
input (no B-frames, so order is preserved).
"""
import collections
import logging
import time

from gi.repository import Gst

log = logging.getLogger(__name__)


def now_ns() -> int:
    return time.monotonic_ns()


class Encoder:
    def __init__(self, on_frame, on_error, on_size=None):
        """on_frame(data: bytes, capture_ns: int, key: bool) and on_size(w, h) run on a
        streaming thread; on_error(message: str) runs on the main loop."""
        self.on_frame = on_frame
        self.on_error = on_error
        self.on_size = on_size
        self.size = None
        self.pipeline = None
        self._src_times = {}
        self._fifo = collections.deque()
        self.encode_ms = collections.deque(maxlen=120)
        self.frame_count = 0

    @staticmethod
    def describe(fd, node, fps, bitrate, sysmem=False, test=False, width=1920, height=1080) -> str:
        if test:
            src = (f"videotestsrc is-live=true pattern=ball ! "
                   f"video/x-raw,width={width},height={height},framerate={fps}/1 ! "
                   f"identity name=src ! videoconvert ! video/x-raw,format=NV12")
        else:
            src = (f"pipewiresrc fd={fd} path={node} do-timestamp=true provide-clock=false "
                   f"keepalive-time=500 resend-last=true name=src")
            if sysmem:
                src += " ! videoconvert ! video/x-raw,format=NV12"
        return (
            f"{src} ! queue max-size-buffers=2 leaky=downstream ! vapostproc ! "
            f"video/x-raw(memory:VAMemory),format=NV12 ! "
            f"vah264enc name=enc rate-control=cbr bitrate={bitrate} key-int-max={fps * 2} "
            f"b-frames=0 ref-frames=1 target-usage=6 ! video/x-h264,profile=high ! "
            f"h264parse config-interval=-1 ! "
            f"video/x-h264,stream-format=byte-stream,alignment=au ! "
            f"appsink name=sink emit-signals=true sync=false max-buffers=8 drop=false"
        )

    def start(self, description: str):
        self.stop()
        log.info("pipeline: %s", description)
        self.pipeline = Gst.parse_launch(description)
        self.pipeline.use_clock(Gst.SystemClock.obtain())
        self.pipeline.get_by_name("src").get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, self._probe_src)
        self.enc = self.pipeline.get_by_name("enc")
        self.enc.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, self._probe_enc)
        self.sink = self.pipeline.get_by_name("sink")
        self.sink.connect("new-sample", self._on_sample)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_message)
        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self.stop()
            raise RuntimeError("pipeline failed to start")

    def stop(self):
        if self.pipeline:
            self.pipeline.get_bus().remove_signal_watch()
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        self._src_times.clear()
        self._fifo.clear()
        self.size = None

    @property
    def running(self) -> bool:
        return self.pipeline is not None

    def request_keyframe(self):
        if self.pipeline:
            s = Gst.Structure.new_from_string("GstForceKeyUnit, all-headers=(boolean)true")
            self.sink.send_event(Gst.Event.new_custom(Gst.EventType.CUSTOM_UPSTREAM, s))

    def set_bitrate(self, kbps: int):
        if self.pipeline:
            self.enc.set_property("bitrate", int(kbps))

    # -- streaming thread ---------------------------------------------------
    def _probe_src(self, _pad, info):
        self._src_times[info.get_buffer().pts] = now_ns()
        if len(self._src_times) > 300:
            for k in sorted(self._src_times)[:150]:
                del self._src_times[k]
        return Gst.PadProbeReturn.OK

    def _probe_enc(self, _pad, info):
        self._fifo.append(self._src_times.pop(info.get_buffer().pts, now_ns()))
        return Gst.PadProbeReturn.OK

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        st = sample.get_caps().get_structure(0)
        size = (st.get_value("width"), st.get_value("height"))
        if size != self.size:
            self.size = size
            log.info("stream size %dx%d", *size)
            if self.on_size:
                self.on_size(*size)
        t = now_ns()
        cap = self._fifo.popleft() if self._fifo else t
        self.encode_ms.append((t - cap) / 1e6)
        self.frame_count += 1
        ok, info = buf.map(Gst.MapFlags.READ)
        if ok:
            data = bytes(info.data)
            buf.unmap(info)
            self.on_frame(data, cap, not buf.has_flags(Gst.BufferFlags.DELTA_UNIT))
        return Gst.FlowReturn.OK

    # -- main loop ------------------------------------------------------------
    def _on_message(self, _bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            log.error("gstreamer: %s (%s)", err.message, dbg)
            self.on_error(err.message)
        elif msg.type == Gst.MessageType.WARNING:
            w, _ = msg.parse_warning()
            log.warning("gstreamer: %s", w.message)
