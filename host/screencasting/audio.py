"""PipeWire side: one delayed output per device, and routing app audio to it.

Each delayed output is a filter-chain with PipeWire's builtin ``delay`` plugin,
run in its own ``pipewire -c`` process so it lives and dies with the device's
session. Its delay is changed live with ``pw-cli set-param`` (no audio gap).

Streams are routed by setting/removing the ``target.object`` metadata of the
stream node (what pavucontrol does), so removing it hands the stream back to
WirePlumber's normal default-output routing.
"""
import json
import logging
import os
import subprocess
import tempfile
import threading

log = logging.getLogger(__name__)

SINK_PREFIX = "screencasting_delay"
_ENV = {**os.environ, "LC_ALL": "C"}  # pw-cli prints localized decimals otherwise

_CONF = """\
context.properties = {{ log.level = 0 }}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt args = {{ nice.level = -11 }} flags = [ ifexists nofail ] }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
      args = {{
        node.description = "{desc}"
        media.name       = "{desc}"
        filter.graph = {{
          nodes = [
            {{ type = builtin name = dl label = delay config = {{ "max-delay" = 2.0 }} control = {{ "Delay (s)" = {sec:.4f} }} }}
            {{ type = builtin name = dr label = delay config = {{ "max-delay" = 2.0 }} control = {{ "Delay (s)" = {sec:.4f} }} }}
          ]
          inputs  = [ "dl:In" "dr:In" ]
          outputs = [ "dl:Out" "dr:Out" ]
        }}
        capture.props = {{
          node.name = "{sink}"
          media.class = Audio/Sink
          audio.position = [ FL FR ]
        }}
        playback.props = {{
          node.name = "{sink}_out"
          node.passive = true
          audio.position = [ FL FR ]
          {target}
        }}
      }}
    }}
]
"""


def _run(args, timeout=5) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=_ENV)


def pw_nodes() -> list[dict]:
    try:
        data = json.loads(_run(["pw-dump"], timeout=10).stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [o for o in data if o.get("type") == "PipeWire:Interface:Node"]


def node_id(name: str) -> int | None:
    for o in pw_nodes():
        if o.get("info", {}).get("props", {}).get("node.name") == name:
            return o["id"]
    return None


def list_sinks() -> list[tuple[str, str]]:
    """(node.name, description) of real/virtual sinks, excluding our own."""
    out = []
    for o in pw_nodes():
        p = o.get("info", {}).get("props", {})
        name = p.get("node.name", "")
        if p.get("media.class") == "Audio/Sink" and not name.startswith(SINK_PREFIX):
            out.append((name, p.get("node.description") or name))
    return out


def set_stream_target(node: int, target: str | None) -> bool:
    args = ["pw-metadata", str(node), "target.object", target] if target \
        else ["pw-metadata", "-d", str(node), "target.object"]
    try:
        return _run(args).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class DelaySink:
    def __init__(self, name: str, description: str):
        self.name = name
        self.description = description
        self.proc = None
        self._conf = None
        self._id = None
        self.delay_ms = 0
        self.target = ""

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, delay_ms: int, target: str = ""):
        self.stop()
        self.delay_ms, self.target = delay_ms, target
        conf = _CONF.format(desc=self.description.replace('"', "'"), sec=delay_ms / 1000, sink=self.name,
                            target=f'target.object = "{target}"' if target else "")
        fd, self._conf = tempfile.mkstemp(prefix="screen-casting-", suffix=".conf")
        with os.fdopen(fd, "w") as f:
            f.write(conf)
        self.proc = subprocess.Popen(["pipewire", "-c", self._conf],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._id = None
        log.info("%s started (%d ms, target %s)", self.name, delay_ms, target or "default")

    def set_delay(self, delay_ms: int) -> bool:
        """Changes the delay live (also while idle; applied when audio flows)."""
        self.delay_ms = delay_ms
        if not self.running:
            return False
        if self._id is None:
            self._id = node_id(self.name)
        if self._id is None:
            return False
        sec = max(0.0, delay_ms / 1000)
        params = f'{{ params = [ "dl:Delay (s)" {sec:.4f} "dr:Delay (s)" {sec:.4f} ] }}'
        try:
            r = _run(["pw-cli", "set-param", str(self._id), "Props", params])
        except (OSError, subprocess.SubprocessError):
            return False
        ok = r.returncode == 0 and "error" not in (r.stdout + r.stderr).lower()
        if not ok:
            self._id = None
        return ok

    def set_target(self, target: str):
        """Where the delayed audio goes ("" = default output). Live, via metadata."""
        self.target = target
        if self.running:
            out = node_id(f"{self.name}_out")
            if out is not None:
                set_stream_target(out, target or None)

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None
        if self._conf:
            try:
                os.unlink(self._conf)
            except OSError:
                pass
            self._conf = None


# -- routing ------------------------------------------------------------------
def parent_pid(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def owner_sink(pid: int, owners: dict[int, str], parent=parent_pid) -> str | None:
    """Sink of the first process in pid's ancestry that owns a window on a device
    (browsers play audio from child processes)."""
    seen = 0
    while pid and pid > 1 and seen < 64:
        if pid in owners:
            return owners[pid]
        pid = parent(pid)
        seen += 1
    return None


def plan_routes(streams: list[dict], owners: dict[int, str], routed: dict[int, str],
                parent=parent_pid) -> list[tuple[int, str | None]]:
    """Decide which playback streams to move.

    streams: [{"id": node id, "pid": app pid, "name": node.name}]
    owners:  window-owner pid -> sink of the device its window is on
    routed:  node id -> sink we moved it to (streams the user moved are never touched)
    Returns [(node id, sink or None for "back to default")].
    """
    moves = []
    for s in streams:
        if s.get("name", "").startswith(SINK_PREFIX):
            continue  # our own delayed outputs
        target = owner_sink(s["pid"], owners, parent) if s.get("pid") else None
        current = routed.get(s["id"])
        if target != current and (target or current):
            moves.append((s["id"], target))
    return moves


def playback_streams() -> list[dict]:
    out = []
    for o in pw_nodes():
        p = o.get("info", {}).get("props", {})
        if p.get("media.class") != "Stream/Output/Audio":
            continue
        try:
            pid = int(p.get("application.process.id") or 0)
        except ValueError:
            pid = 0
        out.append({"id": o["id"], "pid": pid, "name": p.get("node.name", ""),
                    "app": p.get("application.name", "")})
    return out


class StreamRouter:
    def __init__(self):
        self.owners: dict[int, str] = {}
        self.routed: dict[int, str] = {}
        self.enabled = True

    def update(self):
        streams = playback_streams()
        live = {s["id"] for s in streams}
        self.routed = {k: v for k, v in self.routed.items() if k in live}
        owners = self.owners if self.enabled else {}
        names = {s["id"]: s["app"] or s["name"] for s in streams}
        for sid, sink in plan_routes(streams, owners, self.routed):
            if sink:
                if set_stream_target(sid, sink):
                    self.routed[sid] = sink
                    log.info("audio of %s -> %s", names.get(sid), sink)
            else:
                set_stream_target(sid, None)
                self.routed.pop(sid, None)
                log.info("audio of %s -> default output", names.get(sid))

    def release(self, sink: str | None = None):
        """Gives streams back to the default output (all, or those on one sink)."""
        for sid, s in list(self.routed.items()):
            if sink is None or s == sink:
                set_stream_target(sid, None)
                del self.routed[sid]


class StreamWatcher:
    """Calls on_change() when playback streams appear/disappear (pactl subscribe)."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.proc = None

    def start(self):
        try:
            self.proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, env=_ENV)
        except OSError:
            log.warning("pactl not found; new audio streams are routed only on window changes")
            return
        threading.Thread(target=self._loop, name="pactl", daemon=True).start()

    def _loop(self):
        for line in self.proc.stdout:
            if "sink-input" in line and ("'new'" in line or "'remove'" in line):
                self.on_change()

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            if self.proc.stdout:
                self.proc.stdout.close()
            self.proc = None
