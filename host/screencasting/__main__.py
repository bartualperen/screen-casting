"""Entry point: `python3 -m screencasting` (tray) or `--no-tray` (console)."""
import argparse
import logging
import signal
import sys
import threading

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib  # noqa: E402

from . import __version__  # noqa: E402
from .config import Config, cache_dir  # noqa: E402
from .controller import Controller  # noqa: E402

HELP = "commands: s status | c clear notifications | y/n answer a pairing request | q quit"
_pending = []  # pairing answers waiting for y/n


def _console(ctl: Controller, loop: GLib.MainLoop):
    print(HELP, flush=True)
    for line in sys.stdin:
        p = line.split()
        if not p:
            continue

        def do(fn, *a):
            GLib.idle_add(lambda: (fn(*a), False)[1])
        match p[0]:
            case "y" | "n" if _pending:
                do(_pending.pop(0), p[0] == "y")
            case "s":
                do(lambda: print(ctl.status_text(), f"\n{len(ctl.notes.items)} notification(s)", flush=True))
            case "c":
                do(ctl.clear_notifications)
            case "q":
                do(loop.quit)
            case _:
                print(HELP, flush=True)


def _setup_logging(verbose: bool):
    """stderr (the journal when started from the menu) and a small rotating file for bug reports."""
    from logging.handlers import RotatingFileHandler
    fmt = logging.Formatter("%(asctime)s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    err = logging.StreamHandler()
    err.setFormatter(fmt)
    root.addHandler(err)
    try:
        cache_dir().mkdir(parents=True, exist_ok=True)
        f = RotatingFileHandler(cache_dir() / "host.log", maxBytes=1 << 20, backupCount=2)
        f.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(f)
    except OSError:
        pass
    logging.getLogger(__name__).info("screen-casting %s", __version__)


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="screen-casting",
        description="Use an Android phone/tablet as this computer's media dashboard: "
                    "now playing with controls, volume, notifications and a clock.")
    ap.add_argument("--no-tray", action="store_true", help="run without the tray icon (console commands)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=f"screen-casting {__version__}")
    args = ap.parse_args()
    _setup_logging(args.verbose)
    ctl = Controller(Config.load())
    if not ctl.service.claim():
        print("Screen Casting is already running.", file=sys.stderr)
        return 1

    if not args.no_tray:
        from .tray import run
        return run(ctl)

    loop = GLib.MainLoop()
    for sig in (signal.SIGINT, signal.SIGTERM):  # handled at the next Python tick
        signal.signal(sig, lambda *_: GLib.idle_add(loop.quit))
    GLib.timeout_add(500, lambda: True)  # lets Python handle signals

    def pair_prompt(name, code, answer):
        _pending.append(answer)
        print(f"PAIRING REQUEST from {name}: code {code[:3]} {code[3:]} - type y to allow, n to deny", flush=True)
    ctl.pair_prompt = pair_prompt
    ctl.start()
    threading.Thread(target=_console, args=(ctl, loop), daemon=True).start()
    try:
        loop.run()
    finally:
        ctl.shutdown()
        ctl.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
