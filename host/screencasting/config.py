"""User settings, stored as JSON in $XDG_CONFIG_HOME/screen-casting/config.json."""
import dataclasses
import json
import os
from pathlib import Path

from .protocol import PORT, WIFI_PORT


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "screen-casting"


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "screen-casting"


@dataclasses.dataclass
class Config:
    # Every frame is shown on the device exactly this long after it was captured.
    video_delay_ms: int = 80
    # Same over Wi-Fi, where the network jitters more.
    wifi_video_delay_ms: int = 130
    # Fine tuning: audio delay = video delay + offset (speaker/room latency differs per setup).
    audio_offset_ms: int = 0
    bitrate_kbps: int = 12000
    fps: int = 60
    # Sink the delayed audio is played on; "" follows the default output.
    audio_target: str = ""
    # Move audio of apps whose windows are on the device to the delayed output.
    auto_route_audio: bool = True
    # Start the Android app over adb when a device is plugged in.
    launch_on_plug: bool = True
    # Keep the virtual monitor this long after the device disconnects.
    keep_monitor_s: int = 15
    # Size of the virtual monitor: "auto" (device's aspect ratio, decoder limits) or "WIDTHxHEIGHT".
    resolution: str = "auto"
    # KDE scale of the virtual monitor; 0 = auto (readable text at handheld distance).
    scale: float = 0.0
    port: int = PORT
    # Accept paired devices over Wi-Fi (TLS) and announce this computer with mDNS.
    wifi_enabled: bool = True
    wifi_port: int = WIFI_PORT
    shortcut: str = "Meta+Shift+C"
    # Touches on the device act as a touchscreen on its monitor (asks KDE for remote control once).
    touch_input: bool = True

    @property
    def audio_delay_ms(self) -> int:
        return max(0, self.video_delay_ms + self.audio_offset_ms)

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or config_dir() / "config.json"
        cfg = cls()
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return cfg
        for f in dataclasses.fields(cls):
            if f.name in data:
                try:
                    setattr(cfg, f.name, type(getattr(cfg, f.name))(data[f.name]))
                except (TypeError, ValueError):
                    pass
        return cfg

    def save(self, path: Path | None = None) -> None:
        path = path or config_dir() / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dataclasses.asdict(self), indent=2) + "\n")
        tmp.replace(path)
