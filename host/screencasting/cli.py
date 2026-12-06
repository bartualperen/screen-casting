"""`screen-casting cast|pause|stop|next|prev|seek|status` - talks to the running app over D-Bus."""
import argparse
import os
import shlex
import subprocess
import sys
import time

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib  # noqa: E402

from . import desktop, service  # noqa: E402

COMMANDS = ("cast", "pause", "stop", "next", "prev", "seek", "status")


def _ensure_running(wait_s: float = 25) -> bool:
    """Starts the app if needed and waits until a device streams."""
    if not service.running():
        subprocess.Popen(shlex.split(desktop.launch_command()), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + wait_s
    while time.time() < end:
        try:
            if service.running() and any(d["state"] == "streaming" for d in service.status()):
                return True
        except GLib.Error:
            pass
        time.sleep(0.5)
    return service.running()


def _notify(text: str):
    """Dolphin runs us without a terminal: show failures as a notification."""
    if not sys.stderr.isatty():
        subprocess.run(["notify-send", "-a", "Screen Casting", "-i", desktop.icon_path(),
                        "Screen Casting", text], check=False)
    print(text, file=sys.stderr)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="screen-casting")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cast", help="play files or links on a device")
    c.add_argument("sources", nargs="+")
    c.add_argument("--device", default="", help="device id or (part of) its name")
    c.add_argument("--append", action="store_true", help="add to the playlist instead of replacing")
    for name in ("pause", "stop", "next", "prev"):
        sub.add_parser(name).add_argument("--device", default="")
    s = sub.add_parser("seek", help="seek by SECONDS (negative goes back)")
    s.add_argument("seconds", type=float)
    s.add_argument("--device", default="")
    sub.add_parser("status")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "status":
            if not service.running():
                print("Screen Casting is not running")
                return 1
            for d in service.status():
                cast = d.get("cast")
                line = f"{d['name']} ({d.get('via') or '-'}): {d['state']}"
                if cast:
                    line += f" - {'paused' if cast['paused'] else 'playing'} {cast['title']!r}" \
                            f" {cast['time']:.0f}/{cast['duration']:.0f}s"
                print(line)
            return 0
        if a.cmd == "cast":
            if not _ensure_running():
                _notify("Screen Casting is not running and could not be started.")
                return 1
            # the app runs elsewhere: hand it absolute paths
            sources = [x if "://" in x else os.path.abspath(os.path.expanduser(x)) for x in a.sources]
            result = service.call("Cast", GLib.Variant("(assb)", (sources, a.device, a.append)), 30000)
        else:
            if not service.running():
                print("Screen Casting is not running", file=sys.stderr)
                return 1
            action = f"seek {a.seconds}" if a.cmd == "seek" else a.cmd
            result = service.call("Control", GLib.Variant("(ss)", (action, a.device)))
    except GLib.Error as e:
        _notify(e.message)
        return 1
    if result != "ok":
        _notify(result or "failed")
        return 1
    return 0
