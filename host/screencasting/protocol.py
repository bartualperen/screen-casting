"""Wire protocol shared with the Android client (android/.../Link.kt).

Every message is ``[type u8][length u32 BE][payload]``.
"""
import struct

PORT = 27183
VERSION = 1

T_HELLO = 0x01   # host -> device  JSON {v, w, h, fps, delay_ms}
T_VIDEO = 0x02   # host -> device  flags u8, capture_ns i64 (host monotonic), H.264 Annex-B access unit
T_CONFIG = 0x03  # host -> device  JSON {delay_ms}
T_PING = 0x10    # device -> host  t0 i64 (device clock)
T_PONG = 0x11    # host -> device  t0, t1, t2 i64
T_STATS = 0x12   # device -> host  JSON (once per second)
T_INFO = 0x13    # device -> host  JSON {model, android, width, height, refresh}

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
