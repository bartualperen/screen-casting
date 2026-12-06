"""Ties everything together. Public methods run on the GLib/Qt main loop.

A device connects (USB or Wi-Fi) -> it gets its own virtual monitor, encoder and
delayed audio output (DeviceSession). Wi-Fi devices must be paired once: the
user confirms a 6-digit code shown on both screens. Devices connected over USB
are paired automatically, so they can later join over Wi-Fi without a code.
"""
import logging
import socket

from gi.repository import GLib

from . import audio, display, synctest
from . import protocol as P
from .adb import AdbWatcher
from .config import Config
from .i18n import _
from .kwin import KWinBridge
from .mdns import Announcer
from .security import DeviceStore, Identity
from .server import Server
from .session import DEVICE_SETTINGS, DeviceSession, main_thread

log = logging.getLogger(__name__)


class Controller:
    def __init__(self, cfg: Config, sysmem=False):
        self.cfg = cfg
        self.sysmem = sysmem
        self.store = DeviceStore()
        self.identity = Identity()
        self.identity.ensure()
        self.sessions: dict[str, DeviceSession] = {}
        self.listeners = []  # called with no args whenever status changes
        self.notify = lambda title, text: log.info("%s: %s", title, text)
        # UI hook: pair_prompt(device_name, code, answer) with answer(bool)
        self.pair_prompt = lambda name, code, answer: answer(False)

        wifi = cfg.wifi_enabled
        self.server = Server(main_thread(self._on_info), main_thread(self._on_stats),
                             main_thread(self._on_disconnect), local_port=cfg.port,
                             wifi_port=cfg.wifi_port if wifi else None,
                             ssl_context=self.identity.server_context() if wifi else None)
        self.announcer = Announcer(cfg.wifi_port, self.identity.fingerprint) if wifi else None
        self.router = audio.StreamRouter()
        self.router.enabled = cfg.auto_route_audio
        self.watcher = audio.StreamWatcher(main_thread(self.refresh_routes))
        self.kwin = KWinBridge(self._on_kwin_report, cfg.shortcut)
        self.adb = AdbWatcher(cfg.port, lambda: self.cfg.launch_on_plug, main_thread(self._on_adb))
        self._queue: list[DeviceSession] = []
        self._starting = False
        self._route_timer = None
        self._sync_proc = None

    # -- lifecycle ----------------------------------------------------------
    def start(self):
        self.server.start()
        if self.announcer:
            self.announcer.start()
        self.kwin.start()
        self.watcher.start()
        self.adb.start()
        self.changed()

    def shutdown(self):
        self.stop_sync_test()
        for s in list(self.sessions.values()):
            s.stop_stream()
        self.adb.stop()
        self.watcher.stop()
        self.kwin.stop()
        if self.announcer:
            self.announcer.stop()
        self.server.stop()

    def changed(self):
        for cb in list(self.listeners):
            cb()

    def status_text(self) -> str:
        if not self.sessions:
            return _("Waiting for a device")
        return "\n".join(s.status_text() for s in self.sessions.values())

    def save(self):
        self.cfg.save()
        self.store.save()

    # -- settings -------------------------------------------------------------
    def set_setting(self, device_id: str | None, key: str, value):
        """device_id None changes the default for all devices."""
        if device_id is None or key not in DEVICE_SETTINGS:
            setattr(self.cfg, key, value)
            targets = list(self.sessions.values())
        else:
            self.store.get(device_id).setdefault("settings", {})[key] = value
            targets = [self.sessions[device_id]] if device_id in self.sessions else []
        for s in targets:
            s.apply(key)
        if key == "auto_route_audio":
            self.router.enabled = bool(value)
            self.refresh_routes()
        elif key == "audio_target":
            for s in self.sessions.values():
                s.sink.set_target(value)

    def get_setting(self, device_id: str | None, key: str):
        if device_id and key in DEVICE_SETTINGS:
            per = self.store.get(device_id).get("settings", {})
            if key in per:
                return per[key]
        return getattr(self.cfg, key)

    def forget_device(self, device_id: str):
        s = self.sessions.get(device_id)
        if s and s.conn:
            s.conn.close()
        self.store.forget(device_id)
        self.changed()

    # -- connections ----------------------------------------------------------
    def _on_info(self, conn, info):
        if not conn.alive:
            return
        paired = self.store.is_paired(conn.device_id, info.get("token"))
        if not paired and conn.secure:
            code = P.pairing_code(self.identity.fingerprint, conn.device_id, info.get("nonce", ""))
            conn.send(P.T_PAIR, {"code": code})
            log.info("pairing request from %s, code %s", conn.name, code)
            self.pair_prompt(conn.name, code, lambda ok: self._pair_answer(conn, ok))
            return
        if not paired:  # USB: physical access + adb authorization is enough
            self._send_paired(conn)
        self._accept(conn)

    def _send_paired(self, conn):
        token = self.store.pair(conn.device_id, conn.name)
        conn.send(P.T_PAIRED, {"token": token, "fp": self.identity.fingerprint,
                               "name": socket.gethostname(), "port": self.cfg.wifi_port})

    def _pair_answer(self, conn, ok: bool):
        if not conn.alive:
            return
        if ok:
            self._send_paired(conn)
            self._accept(conn)
        else:
            conn.send(P.T_DENIED, {"reason": "denied"})
            conn.close()

    def _accept(self, conn):
        s = self.sessions.get(conn.device_id)
        if s is None:
            used = {x.index for x in self.sessions.values()}
            s = DeviceSession(self, conn.device_id, next(i for i in range(1, 99) if i not in used))
            self.sessions[conn.device_id] = s
        self.store.get(conn.device_id)["name"] = conn.name
        s.attach(conn)
        self.changed()

    def _on_disconnect(self, conn):
        s = self.sessions.get(conn.device_id)
        if s:
            s.detach(conn)
        self.changed()

    def _on_stats(self, conn, stats):
        s = self.sessions.get(conn.device_id)
        if s and s.conn is conn:
            s.update_stats(stats)
            self.changed()

    def _on_adb(self, kind, _serial, model):
        if kind == "not-installed":
            self.notify(_("Screen Casting"), _("The Android app is not installed on {name}.", name=model))

    def forget_session(self, s: DeviceSession):
        if self.sessions.get(s.id) is s and s.conn is None:
            del self.sessions[s.id]
            self.changed()

    # -- one portal request at a time (we must know which new monitor is whose)
    def queue_start(self, s: DeviceSession):
        if s not in self._queue:
            self._queue.append(s)
        self._pump()

    def _pump(self):
        if self._starting or not self._queue:
            return
        s = self._queue.pop(0)
        if s.conn is None or s.state != "idle":
            return self._pump()
        self._starting = True

        def done():
            self._starting = False
            self._pump()
        s.start_stream(done)

    def claimed_outputs(self) -> set[int]:
        return {s.output_id for s in self.sessions.values() if s.output_id is not None}

    def retry(self):
        for s in self.sessions.values():
            if s.state == "idle" and s.conn:
                self.queue_start(s)

    @property
    def can_retry(self) -> bool:
        return any(s.state == "idle" and s.conn for s in self.sessions.values())

    # -- windows & audio ----------------------------------------------------
    def _on_kwin_report(self, monitors):
        by_output = {s.output_id: s for s in self.sessions.values() if s.output_id is not None}
        owners = {}
        for m in monitors:
            out = display.find_by_pos(m.get("x"), m.get("y"))
            s = by_output.get(out["id"]) if out else None
            if s:
                for pid in m.get("pids", []):
                    owners[int(pid)] = s.sink.name
        self.router.owners = owners
        self.refresh_routes()

    def refresh_routes(self):
        if self._route_timer:  # debounce bursts of window/stream events
            return

        def run():
            self._route_timer = None
            if any(s.sink.running for s in self.sessions.values()):
                self.router.update()
                for s in self.sessions.values():
                    if s.sink.name in self.router.routed.values():
                        s.sink.set_delay(s.audio_delay_ms)  # re-assert after audio starts flowing
            return False
        self._route_timer = GLib.timeout_add(250, run)

    def send_active_window(self):
        self.kwin.toggle_active_window()

    # -- calibration ----------------------------------------------------------
    def start_sync_test(self, device_id: str | None = None):
        self.stop_sync_test()
        s = self.sessions.get(device_id) if device_id else next(iter(self.sessions.values()), None)
        if not s or not s.output_pos():
            return
        self._sync_proc = synctest.play(s.sink.name)
        if self._sync_proc:
            GLib.timeout_add(1500, lambda: (self.kwin.move_to_device(synctest.TITLE, *s.output_pos()), False)[1])

    def stop_sync_test(self):
        if self._sync_proc:
            self._sync_proc.terminate()
            self._sync_proc = None

    @property
    def sync_test_running(self) -> bool:
        return self._sync_proc is not None and self._sync_proc.poll() is None
