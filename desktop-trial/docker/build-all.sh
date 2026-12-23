#!/usr/bin/env bash
# Runs inside the build container: engine folders (two ways), test fixtures, app A (0.1.0) and B (0.2.0).
set -euo pipefail
t0=$(date +%s)
/src/desktop-trial/engine/build.sh /src /out/engine
uv run -q --no-project --with pyarrow python /src/desktop-trial/tests/make_fixtures.py /out/fixtures
SRC=/src /src/desktop-trial/docker/build-app.sh pyi 0.1.0 deb,appimage /out
SRC=/src /src/desktop-trial/docker/build-app.sh pyi 0.2.0 deb /out
SRC=/src /src/desktop-trial/docker/build-app.sh pbs 0.1.0 deb /out
cp /opt/cargo/bin/tauri-driver /out/tauri-driver
echo "build-all took $(( $(date +%s) - t0 ))s"
chown -R "${HOST_UID:-0}:${HOST_GID:-0}" /out
