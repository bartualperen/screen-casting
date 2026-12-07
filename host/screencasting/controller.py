"""Ties everything together. Public methods run on the GLib/Qt main loop.

A device connects (USB or Wi-Fi) and becomes a media dashboard for this computer: what plays
(MPRIS) with its controls and the volume, and the notifications shown here. Wi-Fi devices must
be paired once: the user confirms a 6-digit code shown on both screens. Devices connected over
USB are paired automatically, so they can later join over Wi-Fi without a code.
"""
import json
import logging
import socket

from gi.repository import GLib

from . import desktop, remote
from . import protocol as P
from .deck import DeckSync
from .adb import AdbWatcher
from .config import Config
from .i18n import _
from .mdns import Announcer
from .notifications import NotificationCenter
from .security import DeviceStore, Identity
from .server import Server
from .service import HostService
from .session import DeviceSession, main_thread
from .weather import Weather

log = logging.getLogger(__name__)


class Controller:
    def __init__(self, cfg: Config):
        self.cfg = cfg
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
                             main_thread(self._on_disconnect), main_thread(self._on_control),
                             local_port=cfg.port, wifi_port=cfg.wifi_port if wifi else None,
                             ssl_context=self.identity.server_context() if wifi else None)
        self.announcer = Announcer(cfg.wifi_port, self.identity.fingerprint) if wifi else None
        self.service = HostService()
        self.mpris = remote.Mpris(self.remote_changed)
        self.art = remote.ArtCache(self.remote_changed)
        self.notes = NotificationCenter(self.notifications_changed)
        self.deck = DeckSync(cfg, self._deck_changed)
        self.weather = Weather(cfg, self._weather_changed)
        self._remote_timer = None
        self.adb = AdbWatcher(cfg.port, lambda: self.cfg.launch_on_plug, main_thread(self._on_adb))

    # -- lifecycle ----------------------------------------------------------
    def start(self):
        desktop.remove_screen_mirroring_leftovers()
        self.server.start()
        if self.announcer:
            self.announcer.start()
        self.adb.start()
        try:
            self.mpris.start()
        except GLib.Error as e:
            log.warning("MPRIS unavailable: %s", e.message)
        if self.cfg.notifications:
            self.notes.start()
        self.deck.start()
        self.weather.start()
        GLib.timeout_add(1000, self._remote_tick)
        self.changed()

    def shutdown(self):
        self.adb.stop()
        self.notes.shutdown()
        self.deck.stop()
        self.weather.stop()
        if self.announcer:
            self.announcer.stop()
        self.server.stop()
        self.service.stop()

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
    def set_setting(self, key: str, value):
        setattr(self.cfg, key, value)
        if key == "notifications":
            if value:
                self.notes.start()
            else:
                self.notes.stop()
        elif key in ("weather", "weather_location"):
            self.weather.refresh()
            self.push_weather()
        elif key == "deck":
            self.deck.refresh()
            self.push_deck()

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
            s = self.sessions[conn.device_id] = DeviceSession(self, conn.device_id)
        self.store.get(conn.device_id)["name"] = conn.name
        s.attach(conn)
        if int(conn.info.get("v", 0)) < P.VERSION:
            log.info("%s runs an older app (protocol %s): it will ask to be updated", conn.name, conn.info.get("v"))
        conn.hello()
        log.info("%s connected (%s)", conn.name, conn.transport_name)
        self.push_remote()
        self.push_notifications()
        self.push_deck()
        self.push_weather()
        self.deck.set_active(True)
        self.changed()

    def _on_disconnect(self, conn):
        s = self.sessions.get(conn.device_id)
        if s and s.detach(conn):
            del self.sessions[s.id]
        self.deck.set_active(bool(self.sessions))
        self.changed()

    def _on_stats(self, conn, stats):
        s = self.sessions.get(conn.device_id)
        if s and s.conn is conn:
            s.battery = {k: stats[k] for k in ("battery", "charging") if k in stats}
            self.changed()

    def _on_adb(self, kind, _serial, model):
        if kind == "not-installed":
            self.notify(_("Screen Casting"), _("The Android app is not installed on {name}.", name=model))

    # -- now playing ------------------------------------------------------------
    def remote_changed(self):
        """Something the remote shows changed: push soon (debounced)."""
        if self._remote_timer is None:
            self._remote_timer = GLib.timeout_add(150, self._push_remote_now)

    def _push_remote_now(self):
        self._remote_timer = None
        self.push_remote()
        return False

    def _remote_tick(self):
        self.push_remote()
        return True

    def remote_state(self, s: DeviceSession, vol: tuple[float, bool]) -> dict:
        players = [{"id": "mpris:" + p.name, "name": p.identity} for p in self.mpris.players.values()]
        p = self.mpris.pick(s.remote_player)
        player = p.state() if p else None
        if player:
            # while a new cover loads its id is sent already: the device keeps the old picture
            # until it arrives; one that can't be loaded falls back to the next candidate
            player["art"], player["art_kind"] = self.art.pick(p.art_candidates())
        return {"players": players, "player": player, "volume": {"level": round(vol[0], 2), "muted": vol[1]}}

    def push_remote(self):
        targets = [s for s in self.sessions.values() if s.ready]
        if not targets:
            return
        vol = remote.volume()
        for s in targets:
            st = self.remote_state(s, vol)
            raw = json.dumps(st, sort_keys=True)
            playing = (st["player"] or {}).get("status") == "Playing"
            if raw != s.remote_last or playing:  # positions move while playing
                s.remote_last = raw
                s.conn.send(P.T_REMOTE, st)
            art_id = (st["player"] or {}).get("art")
            image = self.art.image(art_id) if art_id else None
            if image and s.conn.sent_covers.get(art_id) is None:
                s.conn.send_raw(P.art(art_id, image))
                # the device keeps its last 24 pictures: remember fewer, in the order they went out,
                # so a cover it dropped is sent again
                s.conn.sent_covers[art_id] = True
                while len(s.conn.sent_covers) > 16:
                    s.conn.sent_covers.popitem(last=False)

    # -- notifications ------------------------------------------------------------
    def notifications_changed(self):
        self.push_notifications()
        self.changed()

    def push_notifications(self):
        st = self.notes.state()
        raw = json.dumps(st, sort_keys=True)
        for s in self.sessions.values():
            if not s.ready or raw == s.notes_last:
                continue
            sent = s.conn.sent_art
            # the device drops icons no notification uses any more: send them again when needed
            sent -= {k for k in sent if k.startswith("n") and k not in self.notes.icons}
            for icon_id, image in self.notes.icons.items():
                if icon_id not in sent:
                    s.conn.send_raw(P.art(icon_id, image))
                    sent.add(icon_id)
            s.notes_last = raw
            s.conn.send(P.T_NOTIFY, st)

    def clear_notifications(self):
        self.notes.clear()

    # -- notes (Nextcloud Deck) and weather ------------------------------------------
    def _deck_changed(self):
        self.push_deck()
        self.changed()

    def _weather_changed(self):
        self.push_weather()
        self.changed()

    def push_deck(self):
        for s in self.sessions.values():
            if not s.ready:
                continue
            st = self.deck.state(s.id)
            raw = json.dumps(st, sort_keys=True)
            if raw != s.deck_last:
                s.deck_last = raw
                s.conn.send(P.T_DECK, st)

    def push_weather(self):
        st = self.weather.state()
        raw = json.dumps(st, sort_keys=True)
        for s in self.sessions.values():
            if s.ready and raw != s.weather_last:
                s.weather_last = raw
                s.conn.send(P.T_WEATHER, st)

    # -- device buttons -----------------------------------------------------------
    def _on_control(self, conn, msg: dict):
        s = self.sessions.get(conn.device_id)
        if not s or s.conn is not conn:
            return
        action, value = msg.get("action"), msg.get("value")
        log.debug("%s: %s %s", s.name, action, value if value is not None else "")
        if action == "volume" and value is not None:
            remote.set_volume(float(value))
        elif action == "mute":
            remote.toggle_mute()
        elif action == "select":
            s.remote_player = value or None
        elif action in ("playpause", "next", "prev", "seek", "seek_by"):
            p = self.mpris.pick(s.remote_player)
            if p:
                p.control(action, value)
        elif action == "dismiss" and value is not None:
            self.notes.dismiss(int(value))
            return
        elif action == "dismiss_all":
            self.notes.clear()
            return
        elif action and action.startswith("deck_"):
            if action == "deck_board" and isinstance(value, dict) and value.get("board"):
                self.cfg.deck_board = int(value["board"])
                self.cfg.save()
            self.deck.request(s.id, action, value)
            return
        self.remote_changed()
