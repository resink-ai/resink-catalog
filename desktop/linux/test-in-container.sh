#!/usr/bin/env bash
# Runs as the unprivileged user `tester` in the test container: a virtual display (Xvfb 1920x1080), a session D-Bus,
# a window manager, then the checks. /work is the build output, /desktop the repository's desktop/ (read-only).
set -euo pipefail
export DISPLAY=:99 HOME=/home/tester XDG_RUNTIME_DIR=/tmp/xdg-tester
mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
sleep 1
eval "$(dbus-launch --sh-syntax)"
export DBUS_SESSION_BUS_ADDRESS
openbox >/tmp/openbox.log 2>&1 &
sleep 1
lib="/usr/lib/Resink Catalog"
out=${OUT:-/work/results-linux}  # OUT: the offline run writes beside it
rm -rf "$out" /tmp/desktop-scratch
code=0
python3 /desktop/tests/checks.py --app /usr/bin/resink-catalog-desktop --engine-dir "$lib/engine" --install-dir "$lib" \
  --installers /work/"$APP_A"/*.deb --fixtures /work/fixtures --out "$out" --scratch /tmp/desktop-scratch \
  --tauri-driver /work/tauri-driver --runs "${RUNS:-5}" --idle "${IDLE:-30}" \
  --upgrade-to "$(ls /work/"$APP_B"/*.deb)" --downgrade-to "$(ls /work/"$APP_A"/*.deb)" \
  --install-cmd "sudo dpkg -i {}" ${PREVIOUS:+--previous "/work/$PREVIOUS"} ${ONLY:+--only "$ONLY"} || code=$?
cp -r /tmp/desktop-scratch/shell-logs "$out/" 2>/dev/null || true
exit $code
