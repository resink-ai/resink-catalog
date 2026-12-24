#!/usr/bin/env bash
# Runs inside the build container (desktop/linux/run.sh): the engine, the test files, the app (the version in
# pyproject.toml) and a second build with a higher version for the upgrade check.
set -euo pipefail
t0=$(date +%s)
/src/desktop/engine/build.sh /out/engine-build
uv run -q --no-project --with pyarrow python /src/desktop/tests/make_fixtures.py /out/fixtures
# push and Parquet from the packaged engine, against the repository's fake cloud (its dev dependencies, no network
# beyond installing them)
UV_PROJECT_ENVIRONMENT=/tmp/push-check-venv uv sync -q --project /src --frozen --no-install-project
/tmp/push-check-venv/bin/python /src/desktop/tests/push_check.py --engine /out/engine-build/engine/resink-catalog-engine \
  --fixtures /out/fixtures --out /out/push-check.json
# DESKTOP_TEST_VERSION: a test build's own number (higher than an earlier test build's), the package's otherwise
v=${DESKTOP_TEST_VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' /src/pyproject.toml | head -1)}
/src/desktop/build-app.sh /out/engine-build deb /out "$v"
/src/desktop/build-app.sh /out/engine-build deb /out "$(/src/desktop/tests/next_version.sh "$v")"
cp /opt/cargo/bin/tauri-driver /out/tauri-driver
echo "build took $(( $(date +%s) - t0 ))s"
chown -R "${HOST_UID:-0}:${HOST_GID:-0}" /out
