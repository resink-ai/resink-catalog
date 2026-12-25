#!/usr/bin/env bash
# Builds the desktop app around an engine folder made by desktop/engine/build.sh, unsigned.
#
# Usage: desktop/build-app.sh ENGINE_OUT BUNDLES OUT [VERSION]
#   ENGINE_OUT  the OUT given to engine/build.sh (its engine/ folder is used)
#   BUNDLES     deb (Linux) | app,dmg (macOS: Tauri makes the .app, this script nests the engine and makes the DMG)
#               | nsis (Windows)
#   OUT         installers go to OUT/app-VERSION/
#   VERSION     default: the version in pyproject.toml. The upgrade checks build two versions of the same code.
# CARGO_TARGET_DIR is used when set. Writes only OUT, CARGO_TARGET_DIR and a work folder.
set -euo pipefail
if [ -n "${RUNNER_TEMP:-}" ] && command -v cygpath >/dev/null 2>&1; then RUNNER_TEMP=$(cygpath -u "$RUNNER_TEMP"); fi
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
engine_out=$(cd "$1" && pwd) bundles=$2 out=$3
version=${4:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$src/pyproject.toml" | head -1)}
mkdir -p "$out" && out=$(cd "$out" && pwd)
mac=0; [ "$(uname -s)" = Darwin ] && mac=1
if [ $mac = 1 ]; then
  engine=$engine_out/engine.app
  [ -x "$engine/Contents/MacOS/resink-catalog-engine" ] || { echo "no engine bundle in $engine" >&2; exit 1; }
else
  engine=$engine_out/engine
  [ -x "$engine/resink-catalog-engine" ] || [ -f "$engine/resink-catalog-engine.exe" ] || { echo "no engine in $engine" >&2; exit 1; }
fi
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-$here/shell/src-tauri/target} NO_STRIP=true
w=${RUNNER_TEMP:-/tmp}/resink-desktop-$version
rm -rf "$w" && mkdir -p "$w"
tar -C "$here/shell" --exclude=./node_modules --exclude=./src-tauri/target --exclude=./src-tauri/gen \
    --exclude=./src-tauri/engine --exclude=./src-tauri/icons -cf - . | tar -C "$w" -xf -
# Linux and Windows: the engine folder is a Tauri resource. macOS: it is nested into the bundle after Tauri built it
# (tauri.macos.conf.json drops the resource), because Tauri resolves symbolic links when it copies resources, and
# Apple expects code in Contents/MacOS, Frameworks or Helpers, not Resources.
if [ $mac = 0 ]; then cp -a "$engine" "$w/src-tauri/engine"; fi
# a running app compares its own version with this file at the path it was started from, to notice an upgrade
echo "$version" > "$w/src-tauri/app-version.txt"
cd "$w"
npm ci --no-audit --no-fund --loglevel=error >/dev/null
npx tauri icon "$src/web/public/favicon.svg" -o src-tauri/icons >/dev/null 2>&1
t=$CARGO_TARGET_DIR; command -v cygpath >/dev/null 2>&1 && t=$(cygpath -u "$t")
rm -rf "$t/release/engine" "$t/release/bundle"
# the shell's own tests; one compares the file window's endings with what the engine reads (readers.py)
readers=$src/src/resink_catalog/readers.py; command -v cygpath >/dev/null 2>&1 && readers=$(cygpath -w "$readers")
(cd src-tauri && RESINK_READERS_PY=$readers cargo test --release --locked --quiet 2>&1 | tail -2)
t0=$(date +%s)
tauri_bundles=$bundles; [ $mac = 1 ] && tauri_bundles=app   # the DMG is made below, after the engine is nested
npx tauri build --bundles "$tauri_bundles" --config "{\"version\":\"$version\"}" -- --locked 2>&1 \
  | grep -v '^\s*Compiling ' | tail -25
echo "tauri build ($version $tauri_bundles) took $(( $(date +%s) - t0 ))s"
dest="$out/app-$version"
rm -rf "$dest" && mkdir -p "$dest"
find "$t/release/bundle" -maxdepth 2 -type f \( -name '*.deb' -o -name '*-setup.exe' \) -exec cp {} "$dest/" \;
if [ $mac = 1 ]; then
  app="$dest/Resink Catalog.app"
  ditto "$t/release/bundle/macos/Resink Catalog.app" "$app"
  mkdir -p "$app/Contents/Helpers"
  ditto "$engine" "$app/Contents/Helpers/resink-catalog-engine.app"   # ditto keeps the symbolic links
  echo "app: $(du -sm "$app" | cut -f1) MiB, $(find "$app" -type l | wc -l) links kept"
  "$here/macos/sign.sh" "$app"   # does nothing without a Developer ID certificate
  if [[ ",$bundles," == *",dmg,"* ]]; then
    stage=$w/dmg && rm -rf "$stage" && mkdir -p "$stage"
    ditto "$app" "$stage/Resink Catalog.app" && ln -s /Applications "$stage/Applications"
    hdiutil create -quiet -volname "Resink Catalog" -srcfolder "$stage" -fs HFS+ -format UDZO -ov \
      "$dest/Resink Catalog_${version}_aarch64.dmg"
  fi
fi
ls -la "$dest"
