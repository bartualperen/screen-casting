"""Unit tests for the parts of the host that don't need a desktop session."""
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

from screencasting import deck, icons, notifications, protocol as P, remote, weather  # noqa: E402
from screencasting.adb import parse_devices  # noqa: E402
from screencasting.config import Config  # noqa: E402
from screencasting.security import DeviceStore  # noqa: E402
from deck_mock import DeckMock  # noqa: E402


def _drain(ctx=None, rounds=50):
    """Runs pending GLib idle callbacks (the art cache and Deck publish through them)."""
    ctx = ctx or GLib.MainContext.default()
    for _ in range(rounds):
        if not ctx.iteration(False):
            break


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


    def test_opaque_rgba_covers_become_jpeg(self):
        # browsers write covers as RGBA PNGs that are opaque everywhere
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 336, 188)
        pb.fill(0x20C040FF)
        _ok, png = pb.save_to_bufferv("png", [], [])
        out = remote.scale_art(bytes(png))
        self.assertEqual(out[:2], b"\xff\xd8")
        self.assertEqual(_decode(out).get_width(), 336)

    def test_youtube_thumbnails(self):
        want = ["https://i.ytimg.com/vi/SdyvtiHbFDA/maxresdefault.jpg", "https://i.ytimg.com/vi/SdyvtiHbFDA/mqdefault.jpg"]
        for url in ("https://www.youtube.com/watch?v=SdyvtiHbFDA&t=10", "https://youtu.be/SdyvtiHbFDA",
                    "https://music.youtube.com/watch?v=SdyvtiHbFDA&list=x", "https://www.youtube.com/shorts/SdyvtiHbFDA"):
            self.assertEqual(remote.youtube_thumbnails(url), want, url)
        for url in ("https://example.com/watch?v=SdyvtiHbFDA", "https://www.youtube.com/watch?v=short", "", None,
                    "https://www.youtube.com/feed/subscriptions"):
            self.assertEqual(remote.youtube_thumbnails(url), [], url)

    def test_sandboxed_players_private_tmp(self):
        with tempfile.TemporaryDirectory() as rt, _Env(XDG_RUNTIME_DIR=rt):
            inner = Path(rt, ".flatpak", "123-private", "tmp")
            inner.mkdir(parents=True)
            (inner / ".org.chromium.Chromium.abc").write_bytes(b"x")
            self.assertEqual(remote.readable_path("/tmp/.org.chromium.Chromium.abc"),
                             str(inner / ".org.chromium.Chromium.abc"))
            self.assertEqual(remote.readable_path("/tmp/missing-file-xyz"), "/tmp/missing-file-xyz")

    def test_cache_falls_back_and_follows_rewritten_files(self):
        loads = []

        def fake_load(url):
            loads.append(url)
            if "bad" in url:
                raise OSError("nope")
            return b"img:" + url.encode()
        changed = []
        old = remote.load_art
        remote.load_art = fake_load
        try:
            cache = remote.ArtCache(lambda: changed.append(1))
            cands = [("http://x/bad.jpg", "cover"), ("http://x/good.jpg", "cover"), ("icon:app", "icon")]
            aid, kind = cache.pick(cands)
            # the first one is loading: its id goes out already, the device keeps the old picture
            self.assertEqual(aid, remote.ArtCache.art_id("http://x/bad.jpg"))
            for _ in range(100):
                _drain()
                aid, kind = cache.pick(cands)
                if cache.image(aid):
                    break
                time.sleep(0.01)
            self.assertEqual((cache.image(aid), kind), (b"img:http://x/good.jpg", "cover"))
            self.assertTrue(changed)
            # a failed URL is not tried again right away
            n = loads.count("http://x/bad.jpg")
            cache.pick(cands)
            self.assertEqual(loads.count("http://x/bad.jpg"), n)

            # the same file written again with another picture gets another id
            with tempfile.TemporaryDirectory() as tmp:
                f = Path(tmp, "cover.png")
                f.write_bytes(b"1")
                url = f.as_uri()
                first = cache.key(url)
                os.utime(f, ns=(1, 2_000_000_000))
                f.write_bytes(b"22")
                self.assertNotEqual(first, cache.key(url))
        finally:
            remote.load_art = old


class FirefoxCoverTest(unittest.TestCase):
    """Firefox (and Zen) send artUrl in one PropertiesChanged and drop it in the next."""

    class Player(remote.MprisPlayer):
        md: dict = {}
        metadata = property(lambda self: self.md)
        status = property(lambda self: "Playing")

        def __init__(self):  # no D-Bus
            self.last_playing = 0.0
            self.name, self.pid, self.icon, self.firefox = remote.MPRIS_PREFIX + "firefox.instance_1_84", None, "firefox", True
            self._last_art, self._track, self._track_since = None, None, 0.0

    @staticmethod
    def _signal(p, md):
        p._changed(lambda: None, GLib.Variant("a{sv}", {"Metadata": GLib.Variant("a{sv}", {
            k: GLib.Variant("as" if isinstance(v, list) else "s", v) for k, v in md.items()})}))

    def test_cover_seen_in_a_signal_stays_and_the_written_file_is_used(self):
        with tempfile.TemporaryDirectory() as home, _Env(HOME=home):
            p = self.Player()
            p.md = {"xesam:title": "Song A", "xesam:artist": ["X"], "xesam:url": "https://music.youtube.com/"}
            art_dir = Path(home, ".var/app/app.zen_browser.zen/data/firefox-mpris")
            art_dir.mkdir(parents=True)
            old = art_dir / "2_147.png"
            old.write_bytes(b"a")
            # playing already when we came: the browser's newest cover is the best guess
            self.assertEqual(p.art_candidates()[0], (old.as_uri(), "cover"))
            # the next track: its cover comes and goes within a second
            yt = "https://music.youtube.com/"
            self._signal(p, {"xesam:title": "Song B", "xesam:artist": ["Y"], "xesam:url": yt, "mpris:artUrl": "file:///tmp/b.png"})
            self._signal(p, {"xesam:title": "Song B", "xesam:artist": ["Y"], "xesam:url": yt})
            p.md = {"xesam:title": "Song B", "xesam:artist": ["Y"], "xesam:url": "https://music.youtube.com/"}
            self.assertEqual(p.art_candidates()[0], ("file:///tmp/b.png", "cover"))
            # a track whose cover never came in a signal: the file written for it
            os.utime(old, (time.time() - 60, time.time() - 60))
            self._signal(p, {"xesam:title": "Song C", "xesam:artist": ["Z"]})
            p.md = {"xesam:title": "Song C", "xesam:artist": ["Z"]}
            self.assertEqual(p.art_candidates(), [("icon:firefox", "icon")])  # an older file is another track's
            new = art_dir / "2_148.png"
            new.write_bytes(b"c")
            self.assertEqual(p.art_candidates()[0], (new.as_uri(), "cover"))


class WeatherTest(unittest.TestCase):
    def test_parse_forecast(self):
        data = {"current": {"temperature_2m": 1.44, "apparent_temperature": -1.9, "weather_code": 2, "is_day": 0,
                            "wind_speed_10m": 6.8, "wind_direction_10m": 360, "wind_gusts_10m": 15.8,
                            "precipitation": 0.0, "precipitation_probability": 13},
                "daily": {"temperature_2m_max": [4.9], "temperature_2m_min": [0.6], "precipitation_probability_max": [60]}}
        st = weather.parse_forecast(data, "İstanbul")
        self.assertEqual((st["place"], st["temp"], st["code"], st["day"], st["wind"], st["rain"], st["rain_today"]),
                         ("İstanbul", 1.4, 2, False, 6.8, 13, 60))
        self.assertEqual((st["high"], st["low"]), (4.9, 0.6))
        self.assertTrue(st["enabled"])

    def test_timezone_city(self):
        with _Env(TZ="America/New_York"):
            self.assertEqual(weather.timezone_city(), "New York")
        with _Env(TZ=":Europe/Istanbul"):
            self.assertEqual(weather.timezone_city(), "Istanbul")

    def test_disabled(self):
        cfg = Config()
        cfg.weather = False
        w = weather.Weather.__new__(weather.Weather)
        w.cfg, w.current = cfg, {"enabled": True, "temp": 3}
        self.assertEqual(w.state(), {"enabled": False})


class DeckTest(unittest.TestCase):
    def setUp(self):
        self.mock = DeckMock().start()
        self.acc = deck.Account(self.mock.url, "test", "secret")

    def tearDown(self):
        self.mock.stop()

    def _sync(self, board=0):
        cfg = Config()
        cfg.deck_board = board
        d = deck.DeckSync(cfg, lambda: None)
        api = deck.DeckApi(self.acc)
        d._sync(api, True)
        return d, api

    def test_normalize_server(self):
        self.assertEqual(deck.normalize_server(" cloud.example.com/ "), "https://cloud.example.com")
        self.assertEqual(deck.normalize_server("http://192.168.0.60:8081/index.php"), "http://192.168.0.60:8081")
        self.assertEqual(deck.normalize_server(""), "")

    def test_board_stacks_and_cards(self):
        d, _api = self._sync()
        self.assertEqual([b["title"] for b in d._boards], ["Kişisel", "İş"])  # the archived board is left out
        self.assertEqual(d._board_id, 1)
        todo = d._stacks[0]
        self.assertEqual(todo["title"], "Yapılacaklar")
        self.assertEqual([c["title"] for c in todo["cards"]], ["Market alışverişi", "Faturayı öde", "Kitap: Dune bitir"])
        bill = todo["cards"][1]
        self.assertEqual(bill["due"], 1796115600000)  # 2026-12-01T09:00Z
        self.assertEqual(bill["labels"], [{"t": "Acil", "c": "FF5470"}])
        self.assertEqual(d._stacks[2]["cards"], [])
        d2, _ = self._sync(board=2)
        self.assertEqual(d2._stacks[0]["cards"][0]["title"], "Toplantı notları")

    def test_quiet_polls_cost_one_304(self):
        d, api = self._sync()
        self.mock.requests.clear()
        before = d._stacks
        d._sync(api, False)
        self.assertIs(d._stacks, before)  # nothing parsed again
        self.assertEqual([r[1] for r in self.mock.requests], [deck.API + "/boards/1"])  # answered 304
        # a change made elsewhere shows up at the next poll
        with self.mock.lock:
            self.mock.data["stacks"][1][0]["cards"][0]["title"] = "Changed in Deck"
        d._sync(api, False)
        self.assertEqual(d._stacks[0]["cards"][0]["title"], "Changed in Deck")
        # and the cards are read again now and then whatever the ETag says
        self.mock.requests.clear()
        d._full_at -= deck.FULL_EVERY_S + 1
        d._sync(api, False)
        self.assertIn(deck.API + "/boards/1/stacks", [r[1] for r in self.mock.requests])

    def test_add_edit_move_done_delete(self):
        d, api = self._sync()
        d._do(api, "deck_add", {"stack": 10, "title": "  Yeni not  ", "desc": "ayrıntı"})
        d._sync(api, True)
        first = d._stacks[0]["cards"][0]
        self.assertEqual((first["title"], first["desc"]), ("Yeni not", "ayrıntı"))  # new notes go on top
        cid = first["id"]
        d._do(api, "deck_edit", {"card": cid, "stack": 10, "title": "Değişti", "desc": "yeni"})
        d._sync(api, True)
        self.assertEqual(d._stacks[0]["cards"][0]["title"], "Değişti")
        put = [b for m, p, b in self.mock.requests if m == "PUT" and p.endswith(f"/cards/{cid}")][-1]
        self.assertEqual((put["owner"], put["type"]), ("test", "plain"))  # Deck requires both
        d._do(api, "deck_edit", {"card": cid, "stack": 11, "title": "Değişti", "desc": "yeni"})
        d._sync(api, True)
        self.assertEqual(d._stacks[1]["cards"][0]["id"], cid)  # moved to the top of "Yapılıyor"
        self.assertNotIn(cid, [c["id"] for c in d._stacks[0]["cards"]])
        d._do(api, "deck_done", {"card": cid})
        d._sync(api, True)
        self.assertNotIn(cid, [c["id"] for c in d._stacks[1]["cards"]])  # archived
        d._do(api, "deck_delete", {"card": 102})
        d._sync(api, True)
        self.assertNotIn(102, [c["id"] for c in d._stacks[0]["cards"]])
        with self.assertRaises(deck.DeckError):
            d._do(api, "deck_done", {"card": 999999})

    def test_bad_login_and_unreachable(self):
        api = deck.DeckApi(deck.Account(self.mock.url, "test", "wrong"))
        with self.assertRaises(deck.DeckError) as e:
            api.boards()
        self.assertEqual(e.exception.status, 401)
        with self.assertRaises(deck.DeckError):
            deck.DeckApi(deck.Account("http://127.0.0.1:9", "a", "b")).boards()

    def test_login_flow(self):
        page, endpoint, token = deck.login_start(self.mock.url)
        self.assertTrue(page.startswith(self.mock.url))
        self.assertIsNone(deck.login_poll(endpoint, token))  # not granted yet
        got = deck.login_poll(endpoint, token)
        self.assertEqual((got["loginName"], got["appPassword"]), ("test", "secret"))

    def test_account_file_is_private(self):
        with tempfile.TemporaryDirectory() as tmp, _Env(XDG_CONFIG_HOME=tmp):
            self.acc.save()
            self.assertEqual(os.stat(deck.Account.path()).st_mode & 0o777, 0o600)
            self.assertEqual(deck.Account.load(), self.acc)
            deck.Account.delete()
            self.assertIsNone(deck.Account.load())

    def test_states_for_devices(self):
        cfg = Config()
        d = deck.DeckSync(cfg, lambda: None)
        d.acks["dev"] = 7
        self.assertEqual(d.state("dev")["ack"], 7)
        self.assertEqual(d.state("other")["ack"], 0)
        cfg.deck = False
        self.assertEqual(d.state("dev"), {"enabled": False})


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
