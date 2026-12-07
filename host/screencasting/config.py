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
    # Show this computer's notifications on the devices (and let them clear them).
    notifications: bool = True
    # Start the Android app over adb when a device is plugged in.
    launch_on_plug: bool = True
    port: int = PORT
    # Accept paired devices over Wi-Fi (TLS) and announce this computer with mDNS.
    wifi_enabled: bool = True
    wifi_port: int = WIFI_PORT
    # Live weather next to the date; the place ("" = the city of this computer's time zone).
    weather: bool = True
    weather_location: str = ""
    # Nextcloud Deck notes on the devices (the account is in nextcloud.json); the board shown
    # (0 = the first one).
    deck: bool = True
    deck_board: int = 0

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
