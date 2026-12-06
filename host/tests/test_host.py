"""Unit tests for the parts of the host that don't need a desktop session."""
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from screencasting import audio, display, protocol as P  # noqa: E402
from screencasting.adb import parse_devices  # noqa: E402
from screencasting.config import Config  # noqa: E402
from screencasting.security import DeviceStore  # noqa: E402


class RoutingTest(unittest.TestCase):
    # process tree: 1 <- 100 (browser) <- 150 (audio utility) ; 1 <- 200 (player) ; 1 <- 300 (chat)
    PARENTS = {100: 1, 150: 100, 200: 1, 300: 1}

    def parent(self, pid):
        return self.PARENTS.get(pid)

    def test_child_process_follows_window_owner(self):
        owners = {100: "sink_1"}
        self.assertEqual(audio.owner_sink(150, owners, self.parent), "sink_1")
        self.assertEqual(audio.owner_sink(100, owners, self.parent), "sink_1")
        self.assertIsNone(audio.owner_sink(200, owners, self.parent))
        self.assertIsNone(audio.owner_sink(0, owners, self.parent))

    def test_plan_moves_only_what_changed(self):
        streams = [
            {"id": 11, "pid": 150, "name": "browser"},
            {"id": 12, "pid": 200, "name": "player"},
            {"id": 13, "pid": 300, "name": "chat"},
            {"id": 14, "pid": 999, "name": audio.SINK_PREFIX + "_1_out"},
        ]
        moves = audio.plan_routes(streams, {100: "sink_1"}, routed={12: "sink_1"}, parent=self.parent)
        # browser audio follows its window; the player left the device; chat and our own output untouched
        self.assertEqual(moves, [(11, "sink_1"), (12, None)])

    def test_window_moved_between_devices(self):
        streams = [{"id": 11, "pid": 150, "name": "b"}]
        self.assertEqual(audio.plan_routes(streams, {100: "sink_2"}, {11: "sink_1"}, self.parent), [(11, "sink_2")])
        self.assertEqual(audio.plan_routes(streams, {100: "sink_2"}, {11: "sink_2"}, self.parent), [])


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


class DisplayTest(unittest.TestCase):
    def test_stream_size_keeps_aspect_and_limits(self):
        self.assertEqual(display.stream_size(1080, 2400), (1920, 864))   # portrait phone -> landscape
        self.assertEqual(display.stream_size(1920, 1200), (1920, 1200))
        self.assertEqual(display.stream_size(2560, 1600), (1920, 1200))
        self.assertEqual(display.stream_size(1280, 800), (1280, 800))    # never upscaled

    def test_auto_scale(self):
        self.assertEqual(display.auto_scale(1920, 2400, 1080, 409), 1.75)  # 6.4" phone
        self.assertEqual(display.auto_scale(1336, 1340, 800, 190), 1.25)   # 8.7" tablet
        self.assertEqual(display.auto_scale(1920, 1920, 1200, 224), 1.5)   # 10" tablet
        self.assertEqual(display.auto_scale(1920, 0, 0, 0), 1.0)

    def test_matches_detects_copied_settings(self):
        tablet = {"id": 4, "pos": {"x": 6400, "y": 0}, "size": {"width": 1920, "height": 864}, "scale": 1.75}
        self.assertFalse(display.matches(tablet, 1336, 800, 1.25, (6400, 0)))  # got the phone's settings
        ok = dict(tablet, size={"width": 1336, "height": 800}, scale=1.25)
        self.assertTrue(display.matches(ok, 1336, 800, 1.25, (6400, 0)))
        self.assertFalse(display.matches(ok, 1336, 800, 1.25, (7000, 0)))

    def test_new_monitor_goes_right_of_everything(self):
        outs = [
            {"id": 1, "enabled": True, "pos": {"x": 0, "y": 0}, "size": {"width": 2560, "height": 1440}, "scale": 1},
            {"id": 2, "enabled": True, "pos": {"x": 2560, "y": 185}, "size": {"width": 1920, "height": 1080}, "scale": 1},
            {"id": 4, "enabled": True, "pos": {"x": 4480, "y": 185}, "size": {"width": 1920, "height": 864}, "scale": 1.75},
            {"id": 5, "enabled": True, "pos": {"x": 4480, "y": 185}, "size": {"width": 1336, "height": 800}, "scale": 1},
            {"id": 9, "enabled": False, "pos": {"x": 9000, "y": 0}, "size": {"width": 800, "height": 600}, "scale": 1},
        ]
        self.assertEqual(display.free_position(outs, 5), (4480 + round(1920 / 1.75), 0))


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
            c = Config(video_delay_ms=100, audio_offset_ms=-30)
            c.save(path)
            self.assertEqual(Config.load(path).audio_delay_ms, 70)
            path.write_text(json.dumps({"video_delay_ms": "oops", "bitrate_kbps": 8000, "unknown": 1}))
            c2 = Config.load(path)
            self.assertEqual(c2.video_delay_ms, Config().video_delay_ms)
            self.assertEqual(c2.bitrate_kbps, 8000)

    def test_audio_delay_never_negative(self):
        self.assertEqual(Config(video_delay_ms=20, audio_offset_ms=-50).audio_delay_ms, 0)


class ProtocolTest(unittest.TestCase):
    def test_video_frame_layout(self):
        raw = P.video(True, 123456789, b"\x00\x00\x00\x01\x65")
        typ, n = P.HEADER.unpack(raw[:5])
        self.assertEqual((typ, n), (P.T_VIDEO, 9 + 5))
        flags, cap = struct.unpack(">Bq", raw[5:14])
        self.assertEqual((flags, cap), (P.F_KEY, 123456789))
        self.assertEqual(raw[14:], b"\x00\x00\x00\x01\x65")

    def test_ping_pong(self):
        self.assertEqual(P.parse_ping(struct.pack(">q", -5)), -5)
        raw = P.pong(1, 2, 3)
        self.assertEqual(struct.unpack(">qqq", raw[5:]), (1, 2, 3))


class CastTest(unittest.TestCase):
    def test_sources(self):
        from screencasting import cast
        self.assertEqual(cast.normalize("https://youtu.be/x"), "https://youtu.be/x")
        self.assertTrue(cast.normalize("video.mp4").startswith("/"))
        self.assertEqual(cast.ytdl_format(800), "bv*[height<=800]+ba/b[height<=800]/bv*+ba/b")

    def test_dolphin_menu_lists_devices(self):
        import os
        from screencasting import desktop
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = tmp
            try:
                desktop.write_service_menu([("id-1", "Tablet"), ("id-2", "Phone")])
                f = desktop.service_menu_file()
                text = f.read_text()
                self.assertTrue(os.access(f, os.X_OK))  # KIO ignores non-executable menus
            finally:
                if old is None:
                    del os.environ["XDG_DATA_HOME"]
                else:
                    os.environ["XDG_DATA_HOME"] = old
        self.assertIn("Actions=castAny;cast0;cast1;", text)
        self.assertIn("cast --device id-2 %F", text)
        self.assertIn("Name=Tablet", text)


class ArtTest(unittest.TestCase):
    def test_transparent_icons_become_jpeg(self):
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        from screencasting import remote
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 600, 300)
        pb.fill(0x3DAEE980)
        ok, png = pb.save_to_bufferv("png", [], [])
        jpeg = remote.scale_jpeg(bytes(png))
        self.assertEqual(jpeg[:2], b"\xff\xd8")
        out = GdkPixbuf.PixbufLoader()
        out.write(jpeg)
        out.close()
        self.assertEqual(out.get_pixbuf().get_width(), remote.ART_SIZE)


class FakeMonitor:
    def __init__(self):
        self.calls = []

    def pointer_move(self, x, y):
        self.calls.append(("move", round(x), round(y)))

    def pointer_button(self, b, pressed):
        self.calls.append(("press" if pressed else "release",))

    def pointer_axis(self, dx, dy):
        self.calls.append(("scroll", round(dy)))


class TouchMouseTest(unittest.TestCase):
    def setUp(self):
        from screencasting.touchmouse import TouchMouse
        self.mon = FakeMonitor()
        self.tm = TouchMouse(self.mon, lambda: (1000, 0))
        self.tm._arm_timeout = lambda: None  # no main loop in tests

    def test_click_only_after_kwin_confirms_position(self):
        self.tm.touch(0, 0, 100, 50)
        self.assertEqual(self.mon.calls, [("move", 100, 50)])
        self.tm.cursor(400, 50)              # cursor somewhere else: no click
        self.assertEqual(self.mon.calls, [("move", 100, 50)])
        self.tm.cursor(1100, 50)             # landed on our monitor
        self.tm.touch(2, 0, 100, 50)
        self.assertEqual(self.mon.calls[1:], [("press",), ("release",)])

    def test_quick_tap_clicks_when_confirmed_later(self):
        self.tm.touch(0, 0, 10, 10)
        self.tm.touch(2, 0, 10, 10)
        self.tm.cursor(1010, 10)
        self.assertEqual(self.mon.calls, [("move", 10, 10), ("press",), ("release",)])

    def test_same_spot_again_needs_no_new_report(self):
        self.tm.touch(0, 0, 10, 10)
        self.tm.cursor(1010, 10)
        self.tm.touch(2, 0, 10, 10)
        self.mon.calls.clear()
        self.tm.touch(0, 0, 10, 10)  # KWin sends nothing: the cursor did not move
        self.tm.touch(2, 0, 10, 10)
        self.assertEqual(self.mon.calls, [("move", 10, 10), ("press",), ("release",)])

    def test_cancel_never_clicks(self):
        self.tm.touch(0, 0, 10, 10)
        self.tm.touch(3, 0, 10, 10)   # cancelled before KWin confirmed the position
        self.tm.cursor(1010, 10)
        self.assertNotIn(("press",), self.mon.calls)

    def test_two_fingers_scroll(self):
        self.tm.touch(0, 0, 100, 100)
        self.tm.touch(0, 1, 200, 100)
        self.tm.touch(1, 0, 100, 80)
        self.tm.touch(1, 1, 200, 80)
        self.assertIn(("scroll", 10), self.mon.calls)
        self.assertNotIn(("press",), self.mon.calls)


if __name__ == "__main__":
    unittest.main()
