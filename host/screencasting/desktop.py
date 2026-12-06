"""Desktop integration: launcher command and the login autostart entry."""
import os
import shutil
import sys
from pathlib import Path

APP_ID = "screen-casting"


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))


def autostart_file() -> Path:
    return _config_home() / "autostart" / f"{APP_ID}.desktop"


def launch_command() -> str:
    exe = shutil.which(APP_ID)
    if exe:
        return exe
    pkg_parent = Path(__file__).resolve().parent.parent
    return f"env PYTHONPATH={pkg_parent} {sys.executable} -m screencasting"


def icon_path() -> str:
    return str(Path(__file__).resolve().parent / "icons" / f"{APP_ID}.svg")


def desktop_entry(autostart: bool = False) -> str:
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Screen Casting",
        "Comment=Use a phone or tablet as a second screen; sound stays on this computer",
        "Comment[tr]=Telefonu veya tableti ikinci ekran olarak kullan; ses bilgisayarda kalır",
        f"Exec={launch_command()}",
        f"Icon={icon_path()}",
        "Categories=AudioVideo;Video;Utility;",
        "Keywords=cast;second screen;tablet;phone;android;",
        "StartupNotify=false",
    ]
    if autostart:
        lines.append("X-KDE-autostart-after=panel")
    return "\n".join(lines) + "\n"


def autostart_enabled() -> bool:
    return autostart_file().exists()


def set_autostart(on: bool) -> None:
    f = autostart_file()
    if on:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(desktop_entry(autostart=True))
    else:
        f.unlink(missing_ok=True)
