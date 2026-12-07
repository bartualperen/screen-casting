"""Wire protocol shared with the Android client (android/.../Link.kt).

Every message is ``[type u8][length u32 BE][payload]``.

Connection flow:
  device -> INFO {id, model, v, nonce, token?}
  host   -> PAIR {code}            (Wi-Fi, unknown device: confirm the code on both screens)
  host   -> PAIRED {token, fp}     (after approval, or right away over USB)
  host   -> DENIED                 (and closes)
  host   -> HELLO {v, name}
  host   -> REMOTE {...} once a second while playing and on changes (now playing, volume),
            ART when a cover or an icon is needed, NOTIFY when the notification list changes,
            DECK when the notes change (Nextcloud Deck), WEATHER every few minutes
  device -> CONTROL {action, value?} (remote buttons, dismissing notifications, editing notes),
            STATS {battery, charging} when they change, PING every 2 s (keepalive)
"""
import hashlib
import struct

PORT = 27183        # plain TCP on 127.0.0.1, reached through `adb reverse` (USB)
WIFI_PORT = 27184   # TLS on the LAN, paired devices only
SERVICE_TYPE = "_screencasting._tcp"
VERSION = 3         # 3: media dashboard only (2 streamed a virtual monitor)

T_HELLO = 0x01   # host -> device  JSON {v, name}
# 0x02 (video) and 0x03 (video config) belonged to screen mirroring, removed in version 3
T_PAIR = 0x04    # host -> device  JSON {code}
T_PAIRED = 0x05  # host -> device  JSON {token, fp, name}
T_DENIED = 0x06  # host -> device  JSON {reason}
T_REMOTE = 0x07  # host -> device  JSON now-playing / volume state (see remote.py)
T_ART = 0x08     # host -> device  id_len u8, id, image (JPEG for covers, PNG for icons)
T_NOTIFY = 0x09  # host -> device  JSON {enabled, items: [...]} (see notifications.py), newest first
T_PING = 0x10    # device -> host  t0 i64 (device clock)
T_PONG = 0x11    # host -> device  t0, t1, t2 i64
T_STATS = 0x12   # device -> host  JSON {battery, charging}
T_INFO = 0x13    # device -> host  JSON, first message
T_CONTROL = 0x14  # device -> host JSON {action, value?}
# 0x15 (touch input) belonged to screen mirroring
# added in 0.3, still protocol 3 (older apps ignore them; older hosts never send them):
T_DECK = 0x16     # host -> device  JSON {enabled, connected, error, boards, board, stacks, ack} (deck.py)
T_WEATHER = 0x17  # host -> device  JSON {enabled, place, temp, code, day, wind, rain, ...} (weather.py)

HEADER = struct.Struct(">BI")
_PONG = struct.Struct(">qqq")
_I64 = struct.Struct(">q")


def message(typ: int, payload: bytes) -> bytes:
    return HEADER.pack(typ, len(payload)) + payload


def pong(t0: int, t1: int, t2: int) -> bytes:
    return message(T_PONG, _PONG.pack(t0, t1, t2))


def parse_ping(body: bytes) -> int:
    return _I64.unpack(body)[0]


def art(art_id: str, image: bytes) -> bytes:
    i = art_id.encode()
    return message(T_ART, bytes([len(i)]) + i + image)


def pairing_code(cert_fp_hex: str, device_id: str, nonce: str) -> str:
    """6-digit code both sides derive from the TLS certificate the device actually sees.
    A man in the middle presents a different certificate, so the codes would not match."""
    h = hashlib.sha256(f"{cert_fp_hex.lower()}|{device_id}|{nonce}".encode()).digest()
    return f"{int.from_bytes(h[:4], 'big') % 1_000_000:06d}"
