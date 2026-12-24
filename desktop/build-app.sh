#!/usr/bin/env bash
# Builds the desktop app around an engine folder made by desktop/engine/build.sh, unsigned.
#
# Usage: desktop/build-app.sh ENGINE_OUT BUNDLES OUT [VERSION]
#   ENGINE_OUT  the OUT given to engine/build.sh (its engine/ folder is used)
#   BUNDLES     deb (Linux) | app,dmg (macOS) | nsis (Windows)
#   OUT         installers go to OUT/app-VERSION/
#   VERSION     default: the version in pyproject.toml. The upgrade checks build two versions of the same code.
# CARGO_TARGET_DIR is used when set. Writes only OUT, CARGO_TARGET_DIR and a work folder.
set -euo pipefail
if [ -n "${RUNNER_TEMP:-}" ] && command -v cygpath >/dev/null 2>&1; then RUNNER_TEMP=$(cygpath -u "$RUNNER_TEMP"); fi
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
engine=$(cd "$1" && pwd)/engine bundles=$2 out=$3
version=${4:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$src/pyproject.toml" | head -1)}
mkdir -p "$out" && out=$(cd "$out" && pwd)
[ -x "$engine/resink-catalog-engine" ] || [ -f "$engine/resink-catalog-engine.exe" ] || { echo "no engine in $engine" >&2; exit 1; }
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-$here/shell/src-tauri/target} NO_STRIP=true
w=${RUNNER_TEMP:-/tmp}/resink-desktop-$version
rm -rf "$w" && mkdir -p "$w"
tar -C "$here/shell" --exclude=./node_modules --exclude=./src-tauri/target --exclude=./src-tauri/gen \
    --exclude=./src-tauri/engine --exclude=./src-tauri/icons -cf - . | tar -C "$w" -xf -
cp -a "$engine" "$w/src-tauri/engine"
cd "$w"
npm ci --no-audit --no-fund --loglevel=error >/dev/null
npx tauri icon "$src/web/public/favicon.svg" -o src-tauri/icons >/dev/null 2>&1
t=$CARGO_TARGET_DIR; command -v cygpath >/dev/null 2>&1 && t=$(cygpath -u "$t")
rm -rf "$t/release/engine" "$t/release/bundle"
(cd src-tauri && cargo test --release --locked --quiet 2>&1 | tail -2)
t0=$(date +%s)
npx tauri build --bundles "$bundles" --config "{\"version\":\"$version\"}" -- --locked 2>&1 \
  | grep -v '^\s*Compiling ' | tail -25
echo "tauri build ($version $bundles) took $(( $(date +%s) - t0 ))s"
dest="$out/app-$version"
rm -rf "$dest" && mkdir -p "$dest"
find "$t/release/bundle" -maxdepth 2 -type f \( -name '*.deb' -o -name '*.dmg' -o -name '*-setup.exe' \) \
  -exec cp {} "$dest/" \;
if [ -d "$t/release/bundle/macos" ]; then cp -a "$t"/release/bundle/macos/*.app "$dest/"; fi
ls -la "$dest"
