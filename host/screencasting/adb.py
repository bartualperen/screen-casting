"""USB plug-and-play: when an Android device shows up in adb, tunnel the port and open the app."""
import logging
import shutil
import subprocess
import threading

log = logging.getLogger(__name__)

PACKAGE = "dev.screencasting.client"
ACTIVITY = f"{PACKAGE}/.MainActivity"


def parse_devices(output: str) -> dict[str, dict]:
    """Parses `adb devices -l`. Emulators are skipped. Returns {serial: {"state", "model"}}."""
    devices = {}
    for line in output.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("emulator-"):
            continue
        info = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        devices[parts[0]] = {"state": parts[1], "model": info.get("model", parts[0]).replace("_", " ")}
    return devices


class AdbWatcher:
    def __init__(self, port: int, should_launch, on_event):
        """should_launch() -> bool; on_event(kind, serial, model) with kind in
        {"attached", "detached", "not-installed"} (called from a worker thread)."""
        self.port = port
        self.should_launch = should_launch
        self.on_event = on_event
        self.adb = shutil.which("adb")
        self.devices: dict[str, dict] = {}
        self._stop = threading.Event()

    def start(self):
        if not self.adb:
            log.info("adb not found: USB plug-and-play disabled")
            return
        threading.Thread(target=self._loop, name="adb", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _adb(self, *args, serial=None, timeout=10) -> subprocess.CompletedProcess:
        cmd = [self.adb] + (["-s", serial] if serial else []) + list(args)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)

    def _loop(self):
        while not self._stop.is_set():
            try:
                now = {s: d for s, d in parse_devices(self._adb("devices", "-l").stdout).items()
                       if d["state"] == "device"}
            except (OSError, subprocess.SubprocessError):
                now = {}
            for serial, d in now.items():
                if serial not in self.devices:
                    self._attach(serial, d["model"])
            for serial, d in self.devices.items():
                if serial not in now:
                    log.info("USB device detached: %s", d["model"])
                    self.on_event("detached", serial, d["model"])
            self.devices = now
            self._stop.wait(2)

    def _attach(self, serial: str, model: str):
        log.info("USB device attached: %s (%s)", model, serial)
        try:
            self._adb("reverse", f"tcp:{self.port}", f"tcp:{self.port}", serial=serial)
            self.on_event("attached", serial, model)
            if not self.should_launch():
                return
            self._adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", serial=serial)
            r = self._adb("shell", "am", "start", "-n", ACTIVITY, serial=serial)
            if "does not exist" in (r.stdout + r.stderr) or "Error" in r.stdout:
                self.on_event("not-installed", serial, model)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("adb setup failed for %s: %s", serial, e)

    def relaunch_all(self):
        for serial in list(self.devices):
            threading.Thread(target=self._attach, args=(serial, self.devices[serial]["model"]),
                             daemon=True).start()
