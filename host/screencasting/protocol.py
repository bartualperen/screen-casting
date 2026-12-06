"""Wire protocol shared with the Android client (android/.../Link.kt).

Every message is ``[type u8][length u32 BE][payload]``.

Connection flow:
  device -> INFO {id, model, nonce, token?, stream_w, stream_h, ...}
  host   -> PAIR {code}            (Wi-Fi, unknown device: confirm the code on both screens)
  host   -> PAIRED {token, fp}     (after approval, or right away over USB)
  host   -> DENIED                 (and closes)
  host   -> HELLO {v, w, h, fps, delay_ms, touch}, then VIDEO frames
  host   -> REMOTE {...} once a second (now playing, volume), ART when the cover changes
  device -> CONTROL {action, ...} (remote buttons), TOUCH (touch input on the video)
"""
import hashlib
import struct

PORT = 27183        # plain TCP on 127.0.0.1, reached through `adb reverse` (USB)
WIFI_PORT = 27184   # TLS on the LAN, paired devices only
SERVICE_TYPE = "_screencasting._tcp"
VERSION = 2

T_HELLO = 0x01   # host -> device  JSON {v, w, h, fps, delay_ms}
T_VIDEO = 0x02   # host -> device  flags u8, capture_ns i64 (host monotonic), H.264 Annex-B access unit
T_CONFIG = 0x03  # host -> device  JSON {delay_ms}
T_PAIR = 0x04    # host -> device  JSON {code}
T_PAIRED = 0x05  # host -> device  JSON {token, fp, name}
T_DENIED = 0x06  # host -> device  JSON {reason}
T_REMOTE = 0x07  # host -> device  JSON now-playing / volume state (see remote.py)
T_ART = 0x08     # host -> device  id_len u8, id, JPEG
T_CONTROL = 0x14  # device -> host JSON {action, value?, player?}
T_TOUCH = 0x15   # device -> host  action u8 (0 down, 1 move, 2 up, 3 cancel), slot u8, x f32, y f32 (0..1)
T_PING = 0x10    # device -> host  t0 i64 (device clock)
T_PONG = 0x11    # host -> device  t0, t1, t2 i64
T_STATS = 0x12   # device -> host  JSON (once per second)
T_INFO = 0x13    # device -> host  JSON, first message

F_KEY = 0x01

HEADER = struct.Struct(">BI")
_VIDEO_HDR = struct.Struct(">Bq")
_PONG = struct.Struct(">qqq")
_I64 = struct.Struct(">q")


def message(typ: int, payload: bytes) -> bytes:
    return HEADER.pack(typ, len(payload)) + payload


def video(key: bool, capture_ns: int, data: bytes) -> bytes:
    return message(T_VIDEO, _VIDEO_HDR.pack(F_KEY if key else 0, capture_ns) + data)


def pong(t0: int, t1: int, t2: int) -> bytes:
    return message(T_PONG, _PONG.pack(t0, t1, t2))


def parse_ping(body: bytes) -> int:
    return _I64.unpack(body)[0]


_TOUCH = struct.Struct(">BBff")
TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP, TOUCH_CANCEL = 0, 1, 2, 3


def parse_touch(body: bytes) -> tuple[int, int, float, float]:
    return _TOUCH.unpack(body)


def touch(action: int, slot: int, x: float, y: float) -> bytes:
    return message(T_TOUCH, _TOUCH.pack(action, slot, x, y))


def art(art_id: str, jpeg: bytes) -> bytes:
    i = art_id.encode()
    return message(T_ART, bytes([len(i)]) + i + jpeg)


def pairing_code(cert_fp_hex: str, device_id: str, nonce: str) -> str:
    """6-digit code both sides derive from the TLS certificate the device actually sees.
    A man in the middle presents a different certificate, so the codes would not match."""
    h = hashlib.sha256(f"{cert_fp_hex.lower()}|{device_id}|{nonce}".encode()).digest()
    return f"{int.from_bytes(h[:4], 'big') % 1_000_000:06d}"
