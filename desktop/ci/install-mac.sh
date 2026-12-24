#!/usr/bin/env bash
# Installs (or upgrades) the app from a .dmg the way a user does: open it, drag the app to /Applications, replacing the
# old one, eject. Usage: install_mac.sh FILE.dmg
set -euo pipefail
mnt=$(mktemp -d)
hdiutil attach -nobrowse -quiet -mountpoint "$mnt" "$1"
app=$(ls -d "$mnt"/*.app | head -1)
rm -rf "/Applications/$(basename "$app")"
ditto "$app" "/Applications/$(basename "$app")"
hdiutil detach -quiet "$mnt"
