"""Device connections: plain TCP on localhost (USB via adb reverse) and TLS on the LAN.

All socket I/O runs on one asyncio loop in a background thread (TLS sockets must
not be read and written from different threads). Other threads talk to a
connection through its thread-safe methods.
"""
import asyncio
import collections
import json
import logging
import socket
import ssl
import struct
import threading
import time

from . import protocol as P

log = logging.getLogger(__name__)

# devices ping every 2 s: a connection that stays silent this long is gone (Wi-Fi dropped,
# phone asleep) even if TCP hasn't noticed yet
IDLE_TIMEOUT_S = 20
MAX_BUFFER = 4 << 20  # bytes queued for one device before it counts as stuck


class Conn:
    def __init__(self, server: "Server", writer: asyncio.StreamWriter, secure: bool):
        self.server = server
        self.writer = writer
        self.secure = secure
        self.addr = writer.get_extra_info("peername") or ("?", 0)
        self.info: dict = {}
        self.alive = True
        self.ready = False      # HELLO sent: remote state and notifications may flow
        self.sent_art: set[str] = set()   # notification icons the device has
        self.sent_covers: collections.OrderedDict[str, bool] = collections.OrderedDict()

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

    def hello(self):
        """Ready right away: whatever is sent after this is queued behind the HELLO."""
        self.ready = True
        self.send_raw(P.message(P.T_HELLO, json.dumps({"v": P.VERSION, "name": socket.gethostname()}).encode()))

    def close(self):
        self.server.call(self._close)

    # -- loop thread ----------------------------------------------------------
    def _write(self, raw: bytes):
        if not self.alive or self.writer.is_closing():
            return
        if self.writer.transport.get_write_buffer_size() > MAX_BUFFER:
            log.warning("%s: not reading, closing the connection", self.name)
            self._close()
            return
        self.writer.write(raw)

    def _close(self):
        self.alive = False
        self.writer.close()


class Server:
    """Callbacks (on a server thread; the controller marshals them to the main loop):
    on_info(conn, info), on_stats(conn, stats), on_disconnect(conn), on_control(conn, dict)."""

    def __init__(self, on_info, on_stats, on_disconnect, on_control=None,
                 local_port=P.PORT, wifi_port: int | None = None, ssl_context: ssl.SSLContext | None = None):
        self.on_info, self.on_stats, self.on_disconnect = on_info, on_stats, on_disconnect
        self.on_control = on_control or (lambda c, d: None)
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
        c = Conn(self, writer, secure)
        self.conns.add(c)
        log.info("connection from %s:%d (%s)", c.addr[0], c.addr[1], c.transport_name)
        try:
            while c.alive:
                hdr = await asyncio.wait_for(reader.readexactly(P.HEADER.size), IDLE_TIMEOUT_S)
                typ, n = P.HEADER.unpack(hdr)
                if n > 1 << 20:
                    break
                body = await asyncio.wait_for(reader.readexactly(n), IDLE_TIMEOUT_S)
                if typ == P.T_PING:
                    t1 = time.monotonic_ns()
                    c._write(P.pong(P.parse_ping(body), t1, time.monotonic_ns()))
                elif typ == P.T_INFO:
                    c.info = json.loads(body)
                    self.on_info(c, c.info)
                elif typ == P.T_STATS and c.info:
                    self.on_stats(c, json.loads(body))
                elif typ == P.T_CONTROL and c.ready:
                    self.on_control(c, json.loads(body))
        except asyncio.TimeoutError:
            log.info("%s: no keepalive for %d s", c.name, IDLE_TIMEOUT_S)
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, ValueError, struct.error):
            pass
        finally:
            c.alive = False
            self.conns.discard(c)
            writer.close()
            log.info("disconnected: %s (%s)", c.name, c.transport_name)
            self.on_disconnect(c)
