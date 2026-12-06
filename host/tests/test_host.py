"""Unit tests for the parts of the host that don't need a desktop session."""
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

from screencasting import icons, notifications, protocol as P, remote  # noqa: E402
from screencasting.adb import parse_devices  # noqa: E402
from screencasting.config import Config  # noqa: E402
from screencasting.security import DeviceStore  # noqa: E402


def _decode(image: bytes) -> GdkPixbuf.Pixbuf:
    loader = GdkPixbuf.PixbufLoader()
    loader.write(image)
    loader.close()
    return loader.get_pixbuf()


class _Env:
    """Temporarily set environment variables."""

    def __init__(self, **kw):
        self.kw, self.old = kw, {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = os.environ.get(k)
            os.environ[k] = v

    def __exit__(self, *_):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class PairingTest(unittest.TestCase):
    def test_code_depends_on_certificate(self):
        a = P.pairing_code("AB" * 32, "dev-1", "nonce")
        self.assertRegex(a, r"^\d{6}$")
        self.assertEqual(a, P.pairing_code("ab" * 32, "dev-1", "nonce"))  # case-insensitive fingerprint
        self.assertNotEqual(a, P.pairing_code("cd" * 32, "dev-1", "nonce"))  # a MITM certificate changes it

    def test_store_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DeviceStore(Path(tmp) / "devices.json")
            token = store.pair("dev-1", "Phone")
            self.assertTrue(store.is_paired("dev-1", token))
            self.assertFalse(store.is_paired("dev-1", "wrong"))
            self.assertFalse(store.is_paired("dev-1", None))
            self.assertNotIn(token, (Path(tmp) / "devices.json").read_text())  # only the hash is stored
            self.assertTrue(DeviceStore(Path(tmp) / "devices.json").is_paired("dev-1", token))
            store.forget("dev-1")
            self.assertFalse(store.is_paired("dev-1", token))


class AdbTest(unittest.TestCase):
    def test_parse_devices_skips_emulators_and_reads_model(self):
        out = ("List of devices attached\n"
               "0123456789ab               device usb:5-2 product:spes_tr model:Redmi_Note_11 device:spes transport_id:5\n"
               "emulator-5580          device product:sdk_gphone64 model:sdk transport_id:2\n"
               "abc123                 unauthorized usb:1-3 transport_id:1\n\n")
        d = parse_devices(out)
        self.assertEqual(set(d), {"0123456789ab", "abc123"})
        self.assertEqual(d["0123456789ab"], {"state": "device", "model": "Redmi Note 11"})
        self.assertEqual(d["abc123"]["state"], "unauthorized")


class ConfigTest(unittest.TestCase):
    def test_roundtrip_and_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            Config(notifications=False, wifi_port=30000).save(path)
            c = Config.load(path)
            self.assertFalse(c.notifications)
            self.assertEqual(c.wifi_port, 30000)
            path.write_text(json.dumps({"wifi_port": "oops", "launch_on_plug": False, "unknown": 1}))
            c2 = Config.load(path)
            self.assertEqual(c2.wifi_port, Config().wifi_port)
            self.assertFalse(c2.launch_on_plug)

    def test_old_screen_mirroring_settings_are_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"video_delay_ms": 80, "touch_input": True, "wifi_enabled": False}))
            c = Config.load(path)
            self.assertFalse(c.wifi_enabled)
            c.save(path)
            self.assertNotIn("video_delay_ms", json.loads(path.read_text()))


class ProtocolTest(unittest.TestCase):
    def test_ping_pong(self):
        self.assertEqual(P.parse_ping(struct.pack(">q", -5)), -5)
        raw = P.pong(1, 2, 3)
        self.assertEqual(P.HEADER.unpack(raw[:5]), (P.T_PONG, 24))
        self.assertEqual(struct.unpack(">qqq", raw[5:]), (1, 2, 3))

    def test_art_layout(self):
        raw = P.art("n0123", b"\x89PNG")
        typ, n = P.HEADER.unpack(raw[:5])
        self.assertEqual((typ, n), (P.T_ART, 1 + 5 + 4))
        self.assertEqual(raw[5], 5)
        self.assertEqual(raw[6:11], b"n0123")
        self.assertEqual(raw[11:], b"\x89PNG")


class ServerTest(unittest.TestCase):
    """A device on a real socket: what it is sent right after HELLO arrives, pings are answered."""

    @staticmethod
    def _read(sock) -> tuple[int, bytes]:
        def exactly(n):
            buf = b""
            while len(buf) < n:
                chunk = sock.recv(n - len(buf))
                if not chunk:
                    raise ConnectionError("closed")
                buf += chunk
            return buf
        typ, n = P.HEADER.unpack(exactly(P.HEADER.size))
        return typ, exactly(n)

    def test_messages_sent_right_after_hello_are_not_lost(self):
        import socket
        from screencasting.server import Server
        controls = []

        def on_info(conn, info):  # what the controller does when a device is accepted
            conn.hello()
            if conn.ready:
                conn.send(P.T_NOTIFY, {"enabled": True, "items": [{"id": 1}]})

        srv = Server(on_info, lambda c, s: None, lambda c: None, lambda c, m: controls.append(m), local_port=0)
        srv.start()
        try:
            port = srv._servers[0].sockets[0].getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(P.message(P.T_INFO, json.dumps({"id": "dev-1", "model": "Tablet", "v": P.VERSION}).encode()))
                typ, body = self._read(s)
                self.assertEqual(typ, P.T_HELLO)
                self.assertEqual(json.loads(body)["v"], P.VERSION)
                typ, body = self._read(s)
                self.assertEqual((typ, json.loads(body)["items"]), (P.T_NOTIFY, [{"id": 1}]))
                s.sendall(P.message(P.T_PING, struct.pack(">q", 1234)))
                typ, body = self._read(s)
                self.assertEqual((typ, struct.unpack(">qqq", body)[0]), (P.T_PONG, 1234))
                s.sendall(P.message(P.T_CONTROL, json.dumps({"action": "dismiss", "value": 7}).encode()))
                s.sendall(P.message(P.T_PING, struct.pack(">q", 1)))
                self._read(s)  # the control was handled before this pong
            self.assertEqual(controls, [{"action": "dismiss", "value": 7}])
        finally:
            srv.stop()


class ArtTest(unittest.TestCase):
    def test_transparent_icons_stay_png_covers_become_jpeg(self):
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 600, 300)
        pb.fill(0x3DAEE980)
        _ok, png = pb.save_to_bufferv("png", [], [])
        icon = remote.scale_art(bytes(png))
        self.assertEqual(icon[:4], b"\x89PNG")
        self.assertEqual(_decode(icon).get_width(), remote.ART_SIZE)
        self.assertTrue(_decode(icon).get_has_alpha())

        cover = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 300, 300)
        cover.fill(0xFF0000FF)
        _ok, png = cover.save_to_bufferv("png", [], [])
        jpeg = remote.scale_art(bytes(png))
        self.assertEqual(jpeg[:2], b"\xff\xd8")
        self.assertEqual(_decode(jpeg).get_width(), 300)  # never upscaled


class IconTest(unittest.TestCase):
    def test_score_prefers_vectors_then_large_bitmaps(self):
        self.assertGreater(icons._score("apps/48", ".svg"), icons._score("256x256/apps", ".png"))
        self.assertGreater(icons._score("256x256/apps", ".png"), icons._score("48x48/apps", ".png"))
        self.assertEqual(icons._score("apps/22@2x", ".png"), 44)

    def test_theme_lookup_follows_inherits(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "icons"
            (base / "mytheme").mkdir(parents=True)
            (base / "mytheme" / "index.theme").write_text("[Icon Theme]\nName=My\nInherits=parent\n")
            for theme, rel in (("mytheme", "apps/48"), ("parent", "64x64/apps"), ("hicolor", "128x128/apps")):
                (base / theme / rel).mkdir(parents=True)
            pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 64, 64)
            pb.fill(0x112233FF)
            for theme, rel, name in (("mytheme", "apps/48", "own"), ("parent", "64x64/apps", "inherited"),
                                     ("hicolor", "128x128/apps", "fallback"), ("parent", "64x64/apps", "own")):
                pb.savev(str(base / theme / rel / f"{name}.png"), "png", [], [])
            icons._indexes.clear()
            try:
                with _Env(XDG_DATA_HOME=tmp, XDG_DATA_DIRS=str(Path(tmp) / "none"), HOME=tmp):
                    self.assertEqual(icons.theme_chain("mytheme"), ["mytheme", "parent", "hicolor"])
                    self.assertIn("mytheme", icons.find("own", "mytheme"))
                    self.assertIn("parent", icons.find("inherited", "mytheme"))
                    self.assertIn("hicolor", icons.find("fallback", "mytheme"))
                    self.assertIsNone(icons.find("missing", "mytheme"))
                    f = icons.find("own", "mytheme")
                    self.assertEqual(icons.find("file://" + f), f)
                    self.assertEqual(_decode(icons.icon_file_image(f, 32)).get_width(), 32)
            finally:
                icons._indexes.clear()


def _notify_args(app="App", replaces=0, icon="", summary="Hi", body="", hints=None):
    return GLib.Variant(notifications.NOTIFY_SIG, (app, replaces, icon, summary, body, [], hints or {}, -1))


class NotificationParseTest(unittest.TestCase):
    def test_markup_becomes_plain_text(self):
        self.assertEqual(notifications.plain_text("<b>Ali</b>: selam&amp;merhaba<br/>second  line", 100),
                         "Ali: selam&merhaba\nsecond line")
        self.assertEqual(notifications.plain_text("x" * 20, 10), "x" * 9 + "…")

    def test_hints(self):
        pixels = bytes(range(256)) * 3  # 16 x 12 RGBA
        hints = {"urgency": GLib.Variant("y", 2), "transient": GLib.Variant("b", True),
                 "desktop-entry": GLib.Variant("s", "org.kde.konsole"),
                 "image-data": GLib.Variant("(iiibiiay)", (16, 12, 64, True, 8, 4, pixels))}
        d = notifications.parse_notify(_notify_args("Konsole", 7, "utilities-terminal", "Done", "<i>ok</i>", hints))
        self.assertEqual((d["app"], d["replaces"], d["app_icon"], d["summary"], d["body"]),
                         ("Konsole", 7, "utilities-terminal", "Done", "ok"))
        self.assertEqual((d["urgency"], d["transient"], d["entry"]), (2, True, "org.kde.konsole"))
        self.assertEqual(d["image"][:6], (16, 12, 64, True, 8, 4))
        self.assertEqual(d["image"][6], pixels)
        image = notifications.resolve_icon(d)
        self.assertEqual(image[:4], b"\x89PNG")
        self.assertEqual(_decode(image).get_width(), 16)

    def test_defaults(self):
        d = notifications.parse_notify(_notify_args())
        self.assertEqual((d["urgency"], d["transient"], d["image"], d["entry"]), (1, False, None, ""))


class NotificationCenterTest(unittest.TestCase):
    def setUp(self):
        self.changes = 0
        self.closed_on_pc = []
        self.nc = notifications.NotificationCenter(self._changed)
        self.nc.enabled = True
        self.nc._close_on_pc = self.closed_on_pc.append

    def _changed(self):
        self.changes += 1

    def add(self, nid, summary="s", icon=None, **kw):
        self.nc.add(nid, dict(app="App", summary=summary, body="", **kw), icon)

    def test_newest_first_and_updates_move_up(self):
        self.add(1, "first")
        self.add(2, "second")
        self.add(1, "first, updated")
        self.assertEqual([(n.id, n.summary) for n in self.nc.newest_first()], [(1, "first, updated"), (2, "second")])
        self.assertEqual(self.nc.state()["items"][0]["summary"], "first, updated")
        self.assertTrue(self.nc.state()["enabled"])

    def test_limit(self):
        for i in range(notifications.MAX_ITEMS + 5):
            self.add(i)
        self.assertEqual(len(self.nc.items), notifications.MAX_ITEMS)
        self.assertNotIn(0, self.nc.items)

    def test_expired_stays_dismissed_goes(self):
        self.add(1)
        self.add(2, transient=True)
        self.add(3)
        self.nc.closed(1, notifications.EXPIRED)
        self.nc.closed(2, notifications.EXPIRED)   # transient: never kept in history
        self.nc.closed(3, notifications.DISMISSED)
        self.assertEqual(list(self.nc.items), [1])
        self.assertEqual(self.closed_on_pc, [])  # the computer closed them itself

    def test_dismiss_on_device_closes_on_pc(self):
        self.add(1, icon=b"png-1")
        self.add(2, icon=b"png-1")
        self.add(3, icon=b"png-2")
        self.assertEqual(len(self.nc.icons), 2)  # same picture, one icon
        self.nc.dismiss(3)
        self.assertEqual(self.closed_on_pc, [3])
        self.assertEqual(len(self.nc.icons), 1)  # no longer used
        self.nc.clear()
        self.assertEqual(sorted(self.closed_on_pc), [1, 2, 3])
        self.assertEqual((self.nc.items, self.nc.icons), ({}, {}))

    def test_empty_notifications_are_ignored(self):
        self.nc.add(1, {"app": "App", "summary": "", "body": ""}, None)
        self.assertEqual(self.nc.items, {})

    def test_disabled_collects_nothing(self):
        self.nc.enabled = False
        self.add(1)
        self.assertEqual(self.nc.items, {})


class DesktopTest(unittest.TestCase):
    def test_entry_and_old_cast_menu_cleanup(self):
        from screencasting import desktop
        self.assertIn("Name=Screen Casting", desktop.desktop_entry())
        self.assertIn("X-KDE-autostart-after=panel", desktop.desktop_entry(autostart=True))
        with tempfile.TemporaryDirectory() as tmp, _Env(XDG_DATA_HOME=tmp, DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent"):
            f = desktop.service_menu_file()
            f.parent.mkdir(parents=True)
            f.write_text("[Desktop Entry]\nExec=screen-casting cast %F\n")
            desktop.remove_screen_mirroring_leftovers()
            self.assertFalse(f.exists())


if __name__ == "__main__":
    unittest.main()
