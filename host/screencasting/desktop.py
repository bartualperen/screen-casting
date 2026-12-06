"""Desktop integration: launcher command, the login autostart entry and cleaning up after older versions."""
import logging
import os
import shutil
import sys
from pathlib import Path

log = logging.getLogger(__name__)

APP_ID = "screen-casting"
COMMENT = "A phone or tablet as this computer's media dashboard: now playing, notifications, clock"
COMMENT_TR = "Telefon veya tablet bu bilgisayarın medya paneli olur: çalan medya, bildirimler, saat"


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
        f"Comment={COMMENT}",
        f"Comment[tr]={COMMENT_TR}",
        f"Exec={launch_command()}",
        f"Icon={icon_path()}",
        "Categories=AudioVideo;Audio;",
        "Keywords=remote;media;now playing;notifications;dashboard;tablet;phone;android;",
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


def service_menu_file() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))
    return data / "kio" / "servicemenus" / f"{APP_ID}.desktop"


def remove_screen_mirroring_leftovers() -> None:
    """Versions before 0.2 mirrored a virtual monitor: they left Dolphin's "Cast to device" menu
    and a KWin shortcut behind. Both would now point at nothing."""
    try:
        service_menu_file().unlink(missing_ok=True)
    except OSError as e:
        log.debug("service menu: %s", e)
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync("org.kde.kglobalaccel", "/kglobalaccel", "org.kde.KGlobalAccel", "unregister",
                      GLib.Variant("(ss)", ("kwin", "ScreenCastingToggle")), None,
                      Gio.DBusCallFlags.NO_AUTO_START, 2000, None)
    except Exception as e:  # noqa: BLE001 - not on KDE, or already gone
        log.debug("old KWin shortcut: %s", e)
