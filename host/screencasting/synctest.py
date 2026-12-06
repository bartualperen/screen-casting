"""Flash + beep calibration video, played on the device with audio on the delayed output."""
import logging
import os
import shutil
import subprocess

from .config import cache_dir

log = logging.getLogger(__name__)

TITLE = "screen-casting-sync-test"

_FILTER = (
    "[0:v][1:v]overlay=x='mod(t*960\\,1860)':y=820[m];"
    "[m]drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='lt(mod(t\\,1)\\,0.05)',"
    "drawtext=text='%{pts\\:hms}':fontsize=140:fontcolor=white:x=(w-tw)/2:y=(h-th)/2-80,"
    "drawtext=text='flash + beep together?':fontsize=48:fontcolor=gray:x=(w-tw)/2:y=80,"
    "format=yuv420p[v];"
    "[2:a]volume=0:enable='gte(mod(t\\,1)\\,0.05)',volume=0.4,aformat=channel_layouts=stereo[a]"
)


def video_path() -> str:
    path = cache_dir() / "sync_test.mp4"
    if path.exists():
        return str(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.mp4")
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0x1a1a1a:s=1920x1080:r=60:d=10",
        "-f", "lavfi", "-i", "color=c=orange:s=60x200:r=60:d=10",
        "-f", "lavfi", "-i", "sine=f=1000:r=48000:d=10",
        "-filter_complex", _FILTER, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-g", "60",
        "-c:a", "aac", "-b:a", "128k", str(tmp),
    ], check=True, timeout=120)
    tmp.replace(path)
    return str(path)


def play(sink: str) -> subprocess.Popen | None:
    """Starts looping playback in a window titled TITLE with audio on `sink`
    (the caller moves the window to the device)."""
    if not (shutil.which("ffmpeg") and shutil.which("ffplay")):
        log.warning("ffmpeg/ffplay not found: sync test unavailable")
        return None
    env = {**os.environ, "PULSE_SINK": sink}
    return subprocess.Popen(
        ["ffplay", "-hide_banner", "-loglevel", "error", "-loop", "0",
         "-window_title", TITLE, "-x", "960", "-y", "540", video_path()],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
