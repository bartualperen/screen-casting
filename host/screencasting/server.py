"""TCP server for the Android client. One active device at a time (the newest wins)."""
import json
import logging
import queue
import socket
import struct
import threading
import time

from . import protocol as P

log = logging.getLogger(__name__)


class Conn:
    """A device connection. close() also wakes up its reader thread."""

    def __init__(self, sock, addr):
        self.sock, self.addr = sock, addr
        self.lock = threading.Lock()
        self.alive = True
        self.ready = False  # HELLO sent, video may flow
        self.info = {}

    @property
    def name(self) -> str:
        return self.info.get("model") or f"{self.addr[0]}:{self.addr[1]}"

    def send(self, raw: bytes) -> bool:
        if not self.alive:
            return False
        try:
            with self.lock:
                self.sock.sendall(raw)
            return True
        except OSError:
            self.close()
            return False

    def close(self):
        if not self.alive:
            return
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Server:
    """Callbacks run on server threads; the controller marshals them to the main loop.

    on_connect(conn), on_disconnect(conn), on_stats(conn, dict), on_info(conn, dict)
    """

    def __init__(self, bind: str, port: int, fps: int, on_connect, on_disconnect, on_stats, on_info):
        self.bind, self.port = bind, port
        self.on_connect, self.on_disconnect = on_connect, on_disconnect
        self.on_stats, self.on_info = on_stats, on_info
        self.conn: Conn | None = None
        self.q = queue.Queue(maxsize=fps)  # ~1 s of video
        self.need_key = True
        self.request_keyframe = lambda: None
        self._srv = None

    # -- lifecycle ----------------------------------------------------------
    def start(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.bind, self.port))
        srv.listen(2)
        self._srv = srv
        threading.Thread(target=self._accept_loop, name="accept", daemon=True).start()
        threading.Thread(target=self._sender_loop, name="sender", daemon=True).start()
        log.info("listening on %s:%d", self.bind, self.port)

    def stop(self):
        if self.conn:
            self.conn.close()
        if self._srv:
            self._srv.close()

    # -- outgoing -----------------------------------------------------------
    def send_hello(self, w, h, fps, delay_ms):
        c = self.conn
        if not c:
            return
        self._flush()
        self.need_key = True
        c.send(P.message(P.T_HELLO, json.dumps(
            {"v": P.VERSION, "w": w, "h": h, "fps": fps, "delay_ms": delay_ms}).encode()))
        c.ready = True
        self.request_keyframe()

    def send_config(self, **cfg):
        if self.conn:
            self.conn.send(P.message(P.T_CONFIG, json.dumps(cfg).encode()))

    def push_frame(self, data: bytes, capture_ns: int, key: bool):
        """Called from the encoder's streaming thread."""
        c = self.conn
        if not c or not c.ready:
            return
        if self.need_key and not key:
            return
        try:
            self.q.put_nowait((c, data, capture_ns, key))
            self.need_key = False
        except queue.Full:  # device/link too slow: drop the backlog, restart from a keyframe
            log.warning("send queue full, dropping %d frames", self.q.qsize())
            self._flush()
            self.need_key = True
            self.request_keyframe()

    # -- threads ------------------------------------------------------------
    def _flush(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    def _sender_loop(self):
        while True:
            c, data, cap, key = self.q.get()
            if c is self.conn:
                c.send(P.video(key, cap, data))

    def _accept_loop(self):
        while True:
            try:
                s, addr = self._srv.accept()
            except OSError:
                return
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            old, c = self.conn, Conn(s, addr)
            self.conn = c
            self._flush()
            if old:
                old.close()
            log.info("device connected from %s:%d", *addr)
            threading.Thread(target=self._reader_loop, args=(c,), name="reader", daemon=True).start()
            self.on_connect(c)

    def _reader_loop(self, c: Conn):
        f = c.sock.makefile("rb")
        try:
            while c.alive:
                hdr = f.read(P.HEADER.size)
                if len(hdr) < P.HEADER.size:
                    break
                typ, n = P.HEADER.unpack(hdr)
                body = f.read(n)
                if typ == P.T_PING:
                    t1 = time.monotonic_ns()
                    c.send(P.pong(P.parse_ping(body), t1, time.monotonic_ns()))
                elif typ == P.T_STATS:
                    self.on_stats(c, json.loads(body))
                elif typ == P.T_INFO:
                    c.info = json.loads(body)
                    self.on_info(c, c.info)
        except (OSError, ValueError, struct.error):
            pass
        finally:
            f.close()
            c.close()
            if self.conn is c:
                self.conn = None
            log.info("device disconnected: %s", c.name)
            self.on_disconnect(c)
