"""Wire protocol shared with the Android client (android/.../Link.kt).

Every message is ``[type u8][length u32 BE][payload]``.

Connection flow:
  device -> INFO {id, model, nonce, token?, stream_w, stream_h, ...}
  host   -> PAIR {code}            (Wi-Fi, unknown device: confirm the code on both screens)
  host   -> PAIRED {token, fp}     (after approval, or right away over USB)
  host   -> DENIED                 (and closes)
  host   -> HELLO {v, w, h, fps, delay_ms}, then VIDEO frames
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


def pairing_code(cert_fp_hex: str, device_id: str, nonce: str) -> str:
    """6-digit code both sides derive from the TLS certificate the device actually sees.
    A man in the middle presents a different certificate, so the codes would not match."""
    h = hashlib.sha256(f"{cert_fp_hex.lower()}|{device_id}|{nonce}".encode()).digest()
    return f"{int.from_bytes(h[:4], 'big') % 1_000_000:06d}"
