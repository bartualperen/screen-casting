#!/usr/bin/env bash
# Installs the Screen Casting host for the current user (no root needed).
#   ./install.sh              install / update
#   ./install.sh --autostart  also start it when you log in
#   ./install.sh --apk        also build the Android app and install it on the plugged-in device
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
PREFIX="$DATA/screen-casting"
BIN="$HOME/.local/bin"
AUTOSTART=0
APK=0
for a in "$@"; do
  case "$a" in
    --autostart) AUTOSTART=1 ;;
    --apk) APK=1 ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

missing=()
check_py() { python3 -c "$1" 2>/dev/null || missing+=("$2"); }
check_py "import gi; gi.require_version('Gst','1.0'); from gi.repository import Gst" "python3-gi + gir1.2-gstreamer-1.0"
check_py "import PyQt6.QtWidgets" "python3-pyqt6"
for cmd in pipewire pw-cli pw-dump pw-metadata pactl openssl kscreen-doctor; do
  command -v "$cmd" >/dev/null || missing+=("$cmd")
done
python3 - <<'EOF' || missing+=("GStreamer plugins: gstreamer1.0-pipewire, gstreamer1.0-plugins-bad (va), gstreamer1.0-plugins-good")
import gi, sys
gi.require_version('Gst', '1.0')
from gi.repository import Gst
Gst.init(None)
need = ["pipewiresrc", "vapostproc", "vah264enc", "h264parse", "appsink", "queue"]
miss = [e for e in need if not Gst.ElementFactory.find(e)]
if miss:
    print("missing GStreamer elements:", ", ".join(miss), file=sys.stderr)
    sys.exit(1)
EOF
if ((${#missing[@]})); then
  echo "Missing dependencies:" >&2
  printf '  - %s\n' "${missing[@]}" >&2
  echo "On Ubuntu/Kubuntu: sudo apt install python3-gi gir1.2-gstreamer-1.0 python3-pyqt6 \\" >&2
  echo "    gstreamer1.0-pipewire gstreamer1.0-plugins-extra (or -bad on older releases) gstreamer1.0-plugins-good pipewire-bin pulseaudio-utils libkscreen-bin" >&2
  exit 1
fi
command -v adb >/dev/null || echo "note: adb not found - USB plug-and-play disabled (sudo apt install adb)"
systemctl is-active --quiet avahi-daemon 2>/dev/null || echo "note: avahi-daemon not running - devices cannot find this PC on Wi-Fi by themselves"
command -v ffplay >/dev/null || echo "note: ffplay not found - the sync test needs ffmpeg"
command -v mpv >/dev/null || echo "note: mpv not found - casting files/links needs it (sudo apt install mpv)"

mkdir -p "$PREFIX" "$BIN" "$DATA/applications"
rm -rf "$PREFIX/screencasting"
cp -r "$HERE/host/screencasting" "$PREFIX/"
find "$PREFIX" -name __pycache__ -prune -exec rm -rf {} +

cat > "$BIN/screen-casting" <<EOF
#!/bin/sh
PYTHONPATH="$PREFIX\${PYTHONPATH:+:\$PYTHONPATH}" exec python3 -m screencasting "\$@"
EOF
chmod +x "$BIN/screen-casting"

PATH="$BIN:$PATH" PYTHONPATH="$PREFIX" python3 -c "
from screencasting import desktop
open('$DATA/applications/screen-casting.desktop', 'w').write(desktop.desktop_entry())
if $AUTOSTART: desktop.set_autostart(True)
"
update-desktop-database "$DATA/applications" 2>/dev/null || true
echo "Installed: $BIN/screen-casting (menu: Screen Casting)"
((AUTOSTART)) && echo "Autostart enabled."

if ((APK)); then
  # Gradle 8.14 needs JDK 17-24; prefer a matching JDK if the default one is newer.
  jdk=$(ls -d /usr/lib/jvm/java-21-openjdk-* /usr/lib/jvm/java-17-openjdk-* 2>/dev/null | head -1 || true)
  (cd "$HERE/android" && env ${jdk:+JAVA_HOME=$jdk} ./gradlew -q assembleRelease)
  adb install -r "$HERE/android/app/build/outputs/apk/release/app-release.apk"
fi
