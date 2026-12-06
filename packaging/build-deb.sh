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
Comment=A phone or tablet as this computer's media dashboard: now playing, notifications, clock
Comment[tr]=Telefon veya tablet bu bilgisayarın medya paneli olur: çalan medya, bildirimler, saat
Exec=screen-casting
Icon=screen-casting
Categories=AudioVideo;Audio;
Keywords=remote;media;now playing;notifications;dashboard;tablet;phone;android;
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
Section: sound
Priority: optional
Installed-Size: $SIZE
Maintainer: bartualperen <bartualperen@users.noreply.github.com>
Homepage: https://github.com/bartualperen/screen-casting
Depends: python3 (>= 3.10), python3-gi, gir1.2-glib-2.0, gir1.2-gdkpixbuf-2.0, python3-pyqt6, openssl
Recommends: wireplumber, adb, avahi-daemon
Description: an Android phone or tablet as the PC's media dashboard
 Screen Casting turns an Android device into a dashboard for this computer, over USB
 or Wi-Fi: what plays (any MPRIS player) with its cover and controls, the volume, the
 computer's notifications (which can be cleared from the device), the device's battery
 and a neon clock whose colours follow the cover art. The Android app is available
 from the project's releases.
EOF

mkdir -p "$OUT"
dpkg-deb --root-owner-group --build "$ROOT" "$OUT/screen-casting_${VERSION}_all.deb" >/dev/null
echo "$OUT/screen-casting_${VERSION}_all.deb"
