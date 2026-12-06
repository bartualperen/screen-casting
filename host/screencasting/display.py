"""KDE output configuration through kscreen-doctor: size and scale of the virtual monitors.

The portal always creates a 1920x1080 virtual monitor. We add a custom mode with
the device's aspect ratio and set a scale so text is readable on a small screen.
All virtual monitors of this app share one output name, so they are told apart
by their position in the layout.
"""
import json
import logging
import subprocess

log = logging.getLogger(__name__)

PREFIX = "Virtual-virtual-xdp-kde"


def outputs() -> list[dict]:
    try:
        r = subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True, timeout=5)
        return json.loads(r.stdout).get("outputs", [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def virtual_outputs() -> list[dict]:
    return [o for o in outputs() if o.get("name", "").startswith(PREFIX) and o.get("enabled")]


def find_by_pos(x: int, y: int) -> dict | None:
    for o in virtual_outputs():
        p = o.get("pos", {})
        if p.get("x") == x and p.get("y") == y:
            return o
    return None


def _doctor(*args) -> bool:
    try:
        r = subprocess.run(["kscreen-doctor", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0:
        log.warning("kscreen-doctor %s: %s", " ".join(args), r.stderr.strip()[:200])
    return r.returncode == 0


def configure(output_id: int, width: int, height: int, scale: float,
              position: tuple[int, int] | None = None) -> tuple[bool, tuple[int, int]]:
    """Gives the output a width x height @60 mode (added if missing), a scale and a position
    (default: right of everything else). Returns (ok, position)."""
    def mode_id():
        for o in outputs():
            if o["id"] == output_id:
                for m in o.get("modes", []):
                    if m["size"] == {"width": width, "height": height} and round(m["refreshRate"]) == 60:
                        return m["id"]
        return None

    mid = mode_id()
    if mid is None:
        _doctor(f"output.{output_id}.addCustomMode.{width}.{height}.60000.reduced")
        mid = mode_id()
    args = [f"output.{output_id}.scale.{scale:g}"]
    if mid is not None:
        args.insert(0, f"output.{output_id}.mode.{mid}")
    else:
        log.warning("could not add a %dx%d mode; keeping the default size", width, height)
    ok = _doctor(*args)
    # KScreen remembers one position for the shared output name, so a second device's monitor
    # would land on top of the first one: place new monitors right of everything else.
    x, y = position if position is not None else free_position(outputs(), output_id)
    return _doctor(f"output.{output_id}.position.{x},{y}") and ok, (x, y)


def matches(o: dict, width: int, height: int, scale: float, position: tuple[int, int]) -> bool:
    return (o.get("size") == {"width": width, "height": height}
            and abs(float(o.get("scale") or 1) - scale) < 0.01
            and (o["pos"]["x"], o["pos"]["y"]) == tuple(position))


def free_position(outs: list[dict], output_id: int) -> tuple[int, int]:
    """Top-right corner of the layout, ignoring output_id itself."""
    others = [o for o in outs if o.get("enabled") and o["id"] != output_id]
    if not others:
        return 0, 0
    right = max(o["pos"]["x"] + round(o["size"]["width"] / (o.get("scale") or 1)) for o in others)
    top = min(o["pos"]["y"] for o in others)
    return right, top


def current_size(output_id: int) -> tuple[int, int] | None:
    for o in outputs():
        if o["id"] == output_id:
            s = o.get("size") or {}
            return s.get("width"), s.get("height")
    return None


def stream_size(device_w: int, device_h: int, max_w: int = 1920, max_h: int = 1200) -> tuple[int, int]:
    """A landscape size with the device's aspect ratio that fits max_w x max_h,
    rounded to multiples of 8 (encoder friendly)."""
    w, h = max(device_w, device_h), min(device_w, device_h)
    if w <= 0 or h <= 0:
        return 1920, 1080
    s = min(1.0, max_w / w, max_h / h)
    return int(w * s) // 8 * 8, int(h * s) // 8 * 8


def auto_scale(stream_w: int, device_w_px: int, device_h_px: int, device_xdpi: float) -> float:
    """Scale so text is readable at the usual viewing distance: one logical pixel is about
    1/180 inch on a phone (held close) and 1/160 inch on a tablet (> 7" diagonal)."""
    if device_w_px <= 0 or device_xdpi <= 0:
        return 1.0
    diagonal = (device_w_px ** 2 + max(device_h_px, 0) ** 2) ** 0.5 / device_xdpi
    target_dpi = 160 if diagonal > 7 else 180
    dpi = stream_w / (device_w_px / device_xdpi)
    return max(1.0, min(3.0, round(dpi / target_dpi * 4) / 4))
