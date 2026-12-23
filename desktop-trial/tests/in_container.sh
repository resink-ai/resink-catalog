#!/usr/bin/env bash
# Runs as the unprivileged user `tester` inside the test container: a virtual display (Xvfb 1920x1080), a session
# D-Bus, a window manager, then the checks. /work is the build output, /trial this folder (read-only).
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
out=/work/results-linux
rm -rf "$out" /tmp/lctrial-scratch
python3 /trial/tests/checks.py --app /usr/bin/resink-catalog-desktop --engine-dir "$lib/engine" --install-dir "$lib" \
  --installers /work/app-pyi-0.1.0/*.deb /work/app-pyi-0.1.0/*.AppImage /work/app-pbs-0.1.0/*.deb \
  --appimage "$(ls /work/app-pyi-0.1.0/*.AppImage)" --fixtures /work/fixtures --out "$out" --scratch /tmp/lctrial-scratch \
  --tauri-driver /work/tauri-driver --runs "${RUNS:-5}" --idle "${IDLE:-30}" \
  --upgrade-to "$(ls /work/app-pyi-0.2.0/*.deb)" --downgrade-to "$(ls /work/app-pyi-0.1.0/*.deb)" \
  --install-cmd "sudo dpkg -i {}" ${ONLY:+--only "$ONLY"} || true
cp -r /tmp/lctrial-scratch/shell-logs "$out/" 2>/dev/null || true
