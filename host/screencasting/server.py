"""Device connections: plain TCP on localhost (USB via adb reverse) and TLS on the LAN.

All socket I/O runs on one asyncio loop in a background thread (TLS sockets must
not be read and written from different threads). Other threads talk to a
connection through its thread-safe methods.
"""
import asyncio
import json
import logging
import socket
import ssl
import struct
import threading
import time

from . import protocol as P

log = logging.getLogger(__name__)

MAX_BUFFER = 1_500_000  # bytes queued for one device (~1 s at 12 Mbps) before frames are dropped


class Conn:
    def __init__(self, server: "Server", writer: asyncio.StreamWriter, secure: bool):
        self.server = server
        self.writer = writer
        self.secure = secure
        self.addr = writer.get_extra_info("peername") or ("?", 0)
        self.info: dict = {}
        self.alive = True
        self.ready = False      # HELLO sent, video may flow
        self.need_key = True
        self.request_keyframe = lambda: None
        self.dropped = 0
        self.sent_art: set[str] = set()

    @property
    def device_id(self) -> str:
        return self.info.get("id") or f"{self.addr[0]}"

    @property
    def name(self) -> str:
        return self.info.get("model") or self.addr[0]

    @property
    def transport_name(self) -> str:
        return "Wi-Fi" if self.secure else "USB"

    # -- thread-safe API ----------------------------------------------------
    def send(self, typ: int, obj: dict | None = None):
        raw = P.message(typ, json.dumps(obj or {}).encode())
        self.server.call(self._write, raw)

    def send_raw(self, raw: bytes):
        self.server.call(self._write, raw)

    def hello(self, w, h, fps, delay_ms, touch=False):
        def do():
            self.ready = True
            self.need_key = True
            self._write(P.message(P.T_HELLO, json.dumps(
                {"v": P.VERSION, "w": w, "h": h, "fps": fps, "delay_ms": delay_ms, "touch": touch}).encode()))
            self.request_keyframe()
        self.server.call(do)

    def push_video(self, data: bytes, capture_ns: int, key: bool):
        """Called from an encoder streaming thread."""
        if self.alive and self.ready:
            self.server.call(self._push_video, data, capture_ns, key)

    def close(self):
        self.server.call(self._close)

    # -- loop thread ----------------------------------------------------------
    def _write(self, raw: bytes):
        if self.alive and not self.writer.is_closing():
            self.writer.write(raw)

    def _push_video(self, data, capture_ns, key):
        if not self.ready or (self.need_key and not key):
            return
        if self.writer.transport.get_write_buffer_size() > MAX_BUFFER:
            # the link can't keep up: drop until the backlog drains, then restart from a keyframe
            self.dropped += 1
            if not self.need_key:
                log.warning("%s: link too slow, dropping frames", self.name)
                self.need_key = True
                self.request_keyframe()
            return
        self.need_key = False
        self._write(P.video(key, capture_ns, data))

    def _close(self):
        self.alive = False
        self.writer.close()


class Server:
    """Callbacks (on a server thread; the controller marshals them to the main loop):
    on_info(conn, info), on_stats(conn, stats), on_disconnect(conn),
    on_control(conn, dict), on_touch(conn, (action, slot, x, y))."""

    def __init__(self, on_info, on_stats, on_disconnect, on_control=None, on_touch=None,
                 local_port=P.PORT, wifi_port: int | None = None, ssl_context: ssl.SSLContext | None = None):
        self.on_info, self.on_stats, self.on_disconnect = on_info, on_stats, on_disconnect
        self.on_control = on_control or (lambda c, d: None)
        self.on_touch = on_touch or (lambda c, t: None)
        self.local_port, self.wifi_port, self.ssl_context = local_port, wifi_port, ssl_context
        # a plain asyncio loop: with PyGObject's asyncio support active, new_event_loop() would
        # hand out a GLib-based loop, which doesn't belong on this thread
        self.loop = asyncio.SelectorEventLoop()
        self.conns: set[Conn] = set()
        self._servers = []

    def call(self, fn, *args):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(fn, *args)

    def start(self):
        ready = threading.Event()
        errors = []

        def run():
            # no asyncio.set_event_loop(): with PyGObject's GLib loop policy installed it would
            # push/pop GLib main contexts on this thread (GLib assertion warnings)
            try:
                self.loop.run_until_complete(self._listen())
            except OSError as e:
                errors.append(e)
            ready.set()
            if not errors:
                self.loop.run_forever()

        threading.Thread(target=run, name="server", daemon=True).start()
        ready.wait(5)
        if errors:
            raise errors[0]

    async def _listen(self):
        self._servers.append(await asyncio.start_server(
            lambda r, w: self._handle(r, w, False), "127.0.0.1", self.local_port))
        log.info("listening on 127.0.0.1:%d (USB)", self.local_port)
        if self.wifi_port and self.ssl_context:
            try:
                # IPv4 and IPv6: mDNS often hands devices a link-local IPv6 address
                self._servers.append(await asyncio.start_server(
                    lambda r, w: self._handle(r, w, True), None, self.wifi_port,
                    ssl=self.ssl_context, ssl_handshake_timeout=10))
                log.info("listening on port %d (Wi-Fi, TLS, IPv4+IPv6)", self.wifi_port)
            except OSError as e:
                log.warning("Wi-Fi port %d unavailable: %s", self.wifi_port, e)

    def stop(self):
        def do():
            for c in list(self.conns):
                c._close()
            for s in self._servers:
                s.close()
            self.loop.stop()
        self.call(do)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secure: bool):
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 512 * 1024)
        c = Conn(self, writer, secure)
        self.conns.add(c)
        log.info("connection from %s:%d (%s)", c.addr[0], c.addr[1], c.transport_name)
        try:
            while c.alive:
                hdr = await reader.readexactly(P.HEADER.size)
                typ, n = P.HEADER.unpack(hdr)
                if n > 1 << 20:
                    break
                body = await reader.readexactly(n)
                if typ == P.T_PING:
                    t1 = time.monotonic_ns()
                    c._write(P.pong(P.parse_ping(body), t1, time.monotonic_ns()))
                elif typ == P.T_INFO:
                    c.info = json.loads(body)
                    self.on_info(c, c.info)
                elif typ == P.T_STATS and c.info:
                    self.on_stats(c, json.loads(body))
                elif typ == P.T_TOUCH and c.ready:
                    self.on_touch(c, P.parse_touch(body))
                elif typ == P.T_CONTROL and c.ready:
                    self.on_control(c, json.loads(body))
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, ValueError, struct.error):
            pass
        finally:
            c.alive = False
            self.conns.discard(c)
            writer.close()
            log.info("disconnected: %s (%s)", c.name, c.transport_name)
            self.on_disconnect(c)
