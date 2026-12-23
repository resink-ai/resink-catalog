#!/usr/bin/env bash
# Bundles the Tauri shell with one packaged engine folder (built by engine/build.sh into OUT/engine/engine-KIND).
# Usage: build-app.sh KIND VERSION BUNDLES OUT     KIND pyi|pbs; BUNDLES e.g. deb,appimage | app,dmg | nsis
# SRC (the resink-catalog checkout, default /src) and CARGO_TARGET_DIR (default /cache/target) from the environment.
set -euo pipefail
kind=$1 version=$2 bundles=$3 out=$4
src=${SRC:-/src}
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-/cache/target} APPIMAGE_EXTRACT_AND_RUN=1 NO_STRIP=true
w=${RUNNER_TEMP:-/tmp}/shell-$kind-$version
rm -rf "$w" && mkdir -p "$w" "$out"
tar -C "$src/desktop-trial/shell" --exclude=./node_modules --exclude=./src-tauri/target -cf - . | tar -C "$w" -xf -
cp -a "$out/engine/engine-$kind" "$w/src-tauri/engine"
echo "engine=$kind app=$version" > "$w/src-tauri/engine/BUILD_ID"   # tells the upgrade check which build is installed
cd "$w"
npm install --no-audit --no-fund --loglevel=error >/dev/null
npx tauri icon "$src/web/public/favicon.svg" -o src-tauri/icons >/dev/null
rm -rf "$CARGO_TARGET_DIR/release/engine" "$CARGO_TARGET_DIR/release/bundle"
(cd src-tauri && cargo test --release --quiet 2>&1 | tail -2)   # the shell's unit test (listen-line parser)
t0=$(date +%s)
npx tauri build --bundles "$bundles" --config "{\"version\":\"$version\"}" 2>&1 | grep -v '^\s*Compiling ' | tail -25
echo "tauri build ($kind $version $bundles) took $(( $(date +%s) - t0 ))s"
dest="$out/app-$kind-$version"
rm -rf "$dest" && mkdir -p "$dest"
b="$CARGO_TARGET_DIR/release/bundle"
find "$b" -maxdepth 2 -type f \( -name '*.deb' -o -name '*.AppImage' -o -name '*.dmg' -o -name '*-setup.exe' -o -name '*.msi' \) \
  -exec cp {} "$dest/" \;
[ -d "$b/macos" ] && cp -a "$b"/macos/*.app "$dest/" || true
ls -la "$dest"
