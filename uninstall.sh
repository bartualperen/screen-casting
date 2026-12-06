#!/usr/bin/env bash
# Removes the Screen Casting host installed by install.sh (settings are kept).
set -euo pipefail
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
pkill -f "python3 -m screencasting" 2>/dev/null || true
rm -rf "$DATA/screen-casting"
rm -f "$HOME/.local/bin/screen-casting" "$DATA/applications/screen-casting.desktop" \
      "$CONF/autostart/screen-casting.desktop" "$DATA/kio/servicemenus/screen-casting.desktop"
echo "Removed. Settings remain in $CONF/screen-casting (delete it to reset)."
