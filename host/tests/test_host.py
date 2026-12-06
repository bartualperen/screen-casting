"""Unit tests for the parts of the host that don't need a desktop session."""
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from screencasting import audio, protocol as P  # noqa: E402
from screencasting.adb import parse_devices  # noqa: E402
from screencasting.config import Config  # noqa: E402


class RoutingTest(unittest.TestCase):
    # process tree: 1 <- 100 (browser) <- 150 (audio utility) ; 1 <- 200 (player)
    PARENTS = {100: 1, 150: 100, 200: 1, 300: 1}

    def parent(self, pid):
        return self.PARENTS.get(pid)

    def test_child_process_belongs_to_window_owner(self):
        self.assertTrue(audio.belongs_to(150, {100}, self.parent))
        self.assertTrue(audio.belongs_to(100, {100}, self.parent))
        self.assertFalse(audio.belongs_to(200, {100}, self.parent))
        self.assertFalse(audio.belongs_to(0, {100}, self.parent))

    def test_plan_moves_only_what_changed(self):
        streams = [
            {"id": 11, "pid": 150, "name": "browser"},
            {"id": 12, "pid": 200, "name": "player"},
            {"id": 13, "pid": 300, "name": "chat"},
            {"id": 14, "pid": 999, "name": audio.OUT_NAME},
        ]
        to_dev, to_def = audio.plan_routes(streams, {100}, routed={12}, parent=self.parent)
        self.assertEqual(to_dev, [11])      # browser audio follows its window to the device
        self.assertEqual(to_def, [12])      # player window left the device: give it back
        # stream 13 was never ours and is not on the device: untouched; our own output skipped

    def test_nothing_on_device_releases_everything_we_moved(self):
        streams = [{"id": 11, "pid": 150, "name": "b"}]
        self.assertEqual(audio.plan_routes(streams, set(), {11}, self.parent), ([], [11]))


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


if __name__ == "__main__":
    unittest.main()
