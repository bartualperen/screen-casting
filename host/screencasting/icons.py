"""Icons for the devices: freedesktop icon theme lookup and small images to send.

Album art and notification icons are scaled down here: covers become JPEGs, icons PNGs (they
keep their transparency, the device draws them on its themed background).
"""
import configparser
import os
import re
import threading

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

ICON_PX = 96   # notification icons: about 40 dp on a high-density screen
_EXTS = (".svg", ".svgz", ".png")
_SIZE = re.compile(r"^(\d+)(?:x\d+)?(?:@(\d+)x)?$")
_lock = threading.Lock()
_indexes: dict[str, dict[str, tuple[int, str]]] = {}


def _data_dirs() -> list[str]:
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    rest = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    return [os.path.expanduser("~/.icons"), os.path.join(home, "icons")] + [os.path.join(d, "icons") for d in rest if d]


def current_theme() -> str:
    """The icon theme KDE uses (kdeglobals [Icons] Theme), Breeze by default."""
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    try:
        cfg.read(os.path.join(home, "kdeglobals"), encoding="utf-8")
        return cfg.get("Icons", "Theme", fallback="breeze") or "breeze"
    except (configparser.Error, UnicodeDecodeError):
        return "breeze"


def _inherits(theme: str) -> list[str]:
    for base in _data_dirs():
        f = os.path.join(base, theme, "index.theme")
        if os.path.exists(f):
            cfg = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                cfg.read(f, encoding="utf-8")
                return [t.strip() for t in cfg.get("Icon Theme", "Inherits", fallback="").split(",") if t.strip()]
            except (configparser.Error, UnicodeDecodeError):
                return []
    return []


def theme_chain(theme: str | None = None) -> list[str]:
    """theme, what it inherits (breadth first), then hicolor."""
    chain, todo = [], [theme or current_theme()]
    while todo:
        t = todo.pop(0)
        if t not in chain and len(chain) < 8:
            chain.append(t)
            todo += _inherits(t)
    if "hicolor" in chain:
        chain.remove("hicolor")
    return chain + ["hicolor"]


def _score(rel_dir: str, ext: str) -> int:
    """Vector icons first, then the largest bitmap."""
    size = 0
    for part in rel_dir.split(os.sep):
        if part == "scalable":
            size = max(size, 512)
            continue
        m = _SIZE.match(part)
        if m:
            size = max(size, int(m.group(1)) * int(m.group(2) or 1))
    return (100_000 if ext != ".png" else 0) + size


def _index(theme: str) -> dict[str, tuple[int, str]]:
    with _lock:
        if theme in _indexes:
            return _indexes[theme]
        idx: dict[str, tuple[int, str]] = {}
        for base in _data_dirs():
            root = os.path.join(base, theme)
            for d, _subdirs, files in os.walk(root):
                rel = os.path.relpath(d, root)
                for f in files:
                    stem, ext = os.path.splitext(f)
                    if ext not in _EXTS:
                        continue
                    s = _score(rel, ext)
                    if stem not in idx or s > idx[stem][0]:
                        idx[stem] = (s, os.path.join(d, f))
        _indexes[theme] = idx
        return idx


def find(icon: str, theme: str | None = None) -> str | None:
    """File for an icon name (or an absolute path / file:// URL), best size first."""
    if not icon:
        return None
    if icon.startswith("file://"):
        icon = GLib.filename_from_uri(icon)[0]
    if os.path.isabs(icon):
        return icon if os.path.exists(icon) else None
    for t in theme_chain(theme):
        hit = _index(t).get(icon)
        if hit:
            return hit[1]
    for ext in (".png", ".svg", ".xpm"):
        f = f"/usr/share/pixmaps/{icon}{ext}"
        if os.path.exists(f):
            return f
    return None


def _drop_opaque_alpha(pb: GdkPixbuf.Pixbuf) -> GdkPixbuf.Pixbuf:
    """An alpha channel that is opaque everywhere (browsers write covers as RGBA PNGs) -> RGB,
    so the picture can go out as a much smaller JPEG."""
    if not pb.get_has_alpha() or pb.get_n_channels() != 4 or pb.get_bits_per_sample() != 8:
        return pb
    w, h, rs = pb.get_width(), pb.get_height(), pb.get_rowstride()
    px = pb.get_pixels()
    flat = px if rs == w * 4 else b"".join(px[y * rs:y * rs + w * 4] for y in range(h))
    flat = bytes(flat[:w * h * 4])
    if flat[3::4].count(255) != w * h:
        return pb
    rgb = bytearray(w * h * 3)
    for c in range(3):
        rgb[c::3] = flat[c::4]
    return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes(rgb)), GdkPixbuf.Colorspace.RGB, False, 8,
                                           w, h, w * 3)


def _encode(pb: GdkPixbuf.Pixbuf) -> bytes:
    pb = _drop_opaque_alpha(pb)
    if pb.get_has_alpha():
        ok, data = pb.save_to_bufferv("png", [], [])
    else:
        ok, data = pb.save_to_bufferv("jpeg", ["quality"], ["85"])
    return bytes(data)


def _fit(pb: GdkPixbuf.Pixbuf, size: int) -> GdkPixbuf.Pixbuf:
    s = min(1.0, size / max(pb.get_width(), pb.get_height()))
    if s < 1.0:
        pb = pb.scale_simple(max(1, round(pb.get_width() * s)), max(1, round(pb.get_height() * s)),
                             GdkPixbuf.InterpType.BILINEAR)
    return pb


def scale_image(raw: bytes, size: int) -> bytes:
    """Any image file's bytes -> at most size x size; PNG if it has transparency, else JPEG."""
    loader = GdkPixbuf.PixbufLoader()
    loader.write(raw)
    loader.close()
    return _encode(_fit(loader.get_pixbuf(), size))


def icon_file_image(path: str, size: int = ICON_PX) -> bytes:
    """An icon file (SVGs are rendered at the target size) -> PNG/JPEG."""
    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
    return _encode(pb)


def raw_image(width: int, height: int, rowstride: int, has_alpha: bool, bits: int, channels: int,
              data: bytes, size: int = ICON_PX) -> bytes:
    """The image-data hint of a notification (iiibiiay) -> PNG/JPEG."""
    if bits != 8 or channels not in (3, 4) or width <= 0 or height <= 0 or len(data) < rowstride * (height - 1):
        raise ValueError("unsupported image data")
    pb = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, has_alpha, 8,
                                         width, height, rowstride)
    return _encode(_fit(pb, size))
