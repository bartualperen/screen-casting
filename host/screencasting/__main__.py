"""Entry point: `python3 -m screencasting` (tray) or `--no-tray` (console)."""
import argparse
import logging
import signal
import sys
import threading

import gi

gi.require_version("Gst", "1.0")
gi.require_version("Gio", "2.0")
from gi.repository import GLib, Gst  # noqa: E402

from . import __version__  # noqa: E402
from .config import Config, cache_dir  # noqa: E402
from .controller import Controller  # noqa: E402

HELP = ("commands: d <ms> video delay | a <ms> audio offset | b <kbps> bitrate | s sync test | "
        "w send window | c <file|url> cast | p pause | x stop | y/n answer a pairing request | q quit")
_pending = []  # pairing answers waiting for y/n


def _console(ctl: Controller, loop: GLib.MainLoop):
    print(HELP, flush=True)
    for line in sys.stdin:
        p = line.split()
        if not p:
            continue

        def do(fn, *a):
            GLib.idle_add(lambda: (fn(*a), False)[1])
        try:
            match p[0]:
                case "d": do(ctl.set_setting, None, "video_delay_ms", int(p[1]))
                case "a": do(ctl.set_setting, None, "audio_offset_ms", int(p[1]))
                case "b": do(ctl.set_setting, None, "bitrate_kbps", int(p[1]))
                case "y" | "n" if _pending: do(_pending.pop(0), p[0] == "y")
                case "s": do(ctl.stop_sync_test if ctl.sync_test_running else ctl.start_sync_test)
                case "w": do(ctl.send_active_window)
                case "c": do(lambda: print(ctl.cast([line.split(None, 1)[1].strip()]), flush=True))
                case "p": do(lambda: print(ctl.control("pause"), flush=True))
                case "x": do(lambda: print(ctl.control("stop"), flush=True))
                case "q": do(loop.quit)
                case _: print(HELP, flush=True)
        except (IndexError, ValueError):
            print(HELP, flush=True)


def _quiet_known_warnings():
    """GStreamer/PipeWire threads pop a GLib main context they never pushed when the virtual
    monitor is resized; PyGObject reports it as a Python warning. Harmless and outside our
    code - hide just that one message."""
    import warnings
    warnings.filterwarnings("ignore", message=r".*g_main_context_pop_thread_default.*")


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
    if len(sys.argv) > 1 and sys.argv[1] in ("cast", "pause", "stop", "next", "prev", "seek", "status"):
        from .cli import main as cli_main
        return cli_main(sys.argv[1:])
    ap = argparse.ArgumentParser(prog="screen-casting",
                                 description="Use an Android phone/tablet as a second screen; audio stays on this PC.")
    ap.add_argument("--no-tray", action="store_true", help="run without the tray icon (console commands)")
    ap.add_argument("--sysmem", action="store_true", help="copy frames through system memory (if DMA-BUF fails)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=f"screen-casting {__version__}")
    args = ap.parse_args()
    _setup_logging(args.verbose)
    _quiet_known_warnings()
    Gst.init(None)
    ctl = Controller(Config.load(), sysmem=args.sysmem)
    if not ctl.service.claim():
        print("Screen Casting is already running.", file=sys.stderr)
        return 1

    if not args.no_tray:
        from .tray import run
        return run(ctl)

    loop = GLib.MainLoop()
    for sig in (signal.SIGINT, signal.SIGTERM):  # handled at the next Python tick (status timer)
        signal.signal(sig, lambda *_: GLib.idle_add(loop.quit))

    def pair_prompt(name, code, answer):
        _pending.append(answer)
        print(f"PAIRING REQUEST from {name}: code {code[:3]} {code[3:]} - type y to allow, n to deny", flush=True)
    ctl.pair_prompt = pair_prompt

    def status():
        for sess in ctl.sessions.values():
            s = sess.stats
            if s:
                logging.info("%s [%s] %s/%s fps | enc %.1f | net %.1f | dec %.1f | screen %.1f ms "
                             "(p95 %.1f, target %s) | late %s | dropped %s",
                             sess.name, sess.conn.transport_name if sess.conn else "-", s.get("fps"),
                             s.get("src_fps"), s.get("enc", 0), s.get("net", 0), s.get("dec", 0),
                             s.get("e2e", 0), s.get("e2e95", 0), sess.video_delay_ms,
                             s.get("late"), s.get("dropped"))
        return True
    GLib.timeout_add_seconds(2, status)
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
