#!/usr/bin/env bash
# Builds dist/screen-casting_<version>_all.deb for Debian, Ubuntu, Kubuntu and friends.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$HERE/host/screencasting/__init__.py")
OUT="$HERE/dist"
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT

install -d "$ROOT/DEBIAN" "$ROOT/usr/lib/screen-casting" "$ROOT/usr/bin" \
  "$ROOT/usr/share/applications" "$ROOT/usr/share/icons/hicolor/scalable/apps" \
  "$ROOT/usr/share/doc/screen-casting"

cp -r "$HERE/host/screencasting" "$ROOT/usr/lib/screen-casting/"
find "$ROOT" -name __pycache__ -prune -exec rm -rf {} +

cat > "$ROOT/usr/bin/screen-casting" <<'EOF'
#!/bin/sh
PYTHONPATH="/usr/lib/screen-casting${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m screencasting "$@"
EOF
chmod 755 "$ROOT/usr/bin/screen-casting"

install -m 644 "$HERE/host/screencasting/icons/screen-casting.svg" \
  "$ROOT/usr/share/icons/hicolor/scalable/apps/screen-casting.svg"

cat > "$ROOT/usr/share/applications/screen-casting.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Screen Casting
Comment=Use a phone or tablet as a second screen; sound stays on this computer
Comment[tr]=Telefonu veya tableti ikinci ekran olarak kullan; ses bilgisayarda kalır
Exec=screen-casting
Icon=screen-casting
Categories=AudioVideo;Video;
Keywords=cast;second screen;tablet;phone;android;
StartupNotify=false
EOF

install -m 644 "$HERE/README.md" "$ROOT/usr/share/doc/screen-casting/README.md"
{
  echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
  echo "Upstream-Name: screen-casting"
  echo "Source: https://github.com/bartualperen/screen-casting"
  echo
  echo "Files: *"
  echo "License: MIT"
  sed 's/^/ /; s/^ $/ ./' "$HERE/LICENSE"
} > "$ROOT/usr/share/doc/screen-casting/copyright"

SIZE=$(du -ks "$ROOT/usr" | cut -f1)
cat > "$ROOT/DEBIAN/control" <<EOF
Package: screen-casting
Version: $VERSION
Architecture: all
Section: video
Priority: optional
Installed-Size: $SIZE
Maintainer: bartualperen <bartualperen@users.noreply.github.com>
Homepage: https://github.com/bartualperen/screen-casting
Depends: python3 (>= 3.10), python3-gi, gir1.2-gstreamer-1.0, gir1.2-gdkpixbuf-2.0, python3-pyqt6,
 gstreamer1.0-pipewire, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good,
 gstreamer1.0-plugins-extra | gstreamer1.0-plugins-bad (>= 1.24), pipewire-bin, wireplumber,
 pulseaudio-utils, libkscreen-bin, openssl
Recommends: adb, mpv, yt-dlp, ffmpeg, avahi-daemon, xdg-desktop-portal-kde
Description: use an Android phone or tablet as a second screen, sound stays on the PC
 Screen Casting streams a KDE Plasma (Wayland) virtual monitor to an Android device
 over USB or Wi-Fi with a fixed latency and delays the PC's audio by the same amount,
 so picture and sound stay in sync. It can also cast files and links to a device,
 show what plays on the PC as a remote control, and use the device's touchscreen as
 a mouse. The Android app is available from the project's releases.
EOF

mkdir -p "$OUT"
dpkg-deb --root-owner-group --build "$ROOT" "$OUT/screen-casting_${VERSION}_all.deb" >/dev/null
echo "$OUT/screen-casting_${VERSION}_all.deb"
