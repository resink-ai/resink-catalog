#!/usr/bin/env bash
# Builds the engine folder of the desktop app: the product wheel (with the web UI) and the exact libraries of the
# repository's uv.lock, wheels only, packaged by PyInstaller as one folder (an executable plus _internal/).
#
# Usage: desktop/engine/build.sh OUT     OUT/engine is the folder (Linux, Windows), OUT/engine.app the engine as a
#                                       macOS bundle, OUT/wheel the product wheel.
# Runs on Linux, macOS and Windows (Git Bash). Reads the repository; writes only OUT and $ENGINE_WORK.
set -euo pipefail
# Git Bash on Windows: RUNNER_TEMP is D:\a\_temp, which tar reads as a remote host; use the /d/a/_temp form
if [ -n "${RUNNER_TEMP:-}" ] && command -v cygpath >/dev/null 2>&1; then RUNNER_TEMP=$(cygpath -u "$RUNNER_TEMP"); fi
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../.." && pwd)
out=$1
mkdir -p "$out" && out=$(cd "$out" && pwd)
work=${ENGINE_WORK:-${RUNNER_TEMP:-/tmp}/resink-engine-work}
pyver=3.12
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) win=1 ;; *) win=0 ;; esac
rm -rf "$work" && mkdir -p "$work/src"

echo "== copy the source (without node_modules, build output and the desktop app)"
tar -C "$src" --exclude=./web/node_modules --exclude=./desktop --exclude=./dist --exclude=./.venv \
    --exclude=./.git --exclude=./src/resink_catalog/static -cf - . | tar -C "$work/src" -xf -

echo "== web UI and wheel"
(cd "$work/src/web" && npm ci --no-audit --no-fund --loglevel=error && npm run build >/dev/null)
(cd "$work/src" && uv build -q --wheel -o "$work/wheel")
wheel=$(ls "$work"/wheel/*.whl)
mkdir -p "$out/wheel" && rm -f "$out"/wheel/*.whl && cp "$wheel" "$out/wheel/"
echo "wheel: $(basename "$wheel")"

echo "== libraries from uv.lock, wheels only"
# An unpinned install once picked a newer cryptography that had to be compiled from source and clashed with the
# OpenSSL PyInstaller collected. The lock and --only-binary make every build use the same tested files.
(cd "$work/src" && uv export -q --frozen --no-dev --no-emit-project --no-hashes -o "$work/requirements.txt")
uv venv -q -p "$pyver" "$work/venv"
VIRTUAL_ENV="$work/venv" uv pip install -q --only-binary :all: \
  -r "$work/requirements.txt" -r "$here/build-tools.txt" "$wheel"
if [ $win = 1 ]; then bin="$work/venv/Scripts"; else bin="$work/venv/bin"; fi

echo "== PyInstaller folder"
t0=$(date +%s)
# macOS: also a bundle (resink-catalog-engine.app), PyInstaller's layout for code signing: the executable in
# Contents/MacOS, every library in Contents/Frameworks, every data file in Contents/Resources, linked both ways.
# The app nests it in Contents/Helpers. It is still a command-line program: --windowed only asks for the bundle.
mac=()
if [ "$(uname -s)" = Darwin ]; then mac=(--windowed --osx-bundle-identifier ai.resink.catalog.engine); fi
# mcp.cli needs the optional typer and is never used by the engine
(cd "$work" && "$bin/pyinstaller" --noconfirm --clean --log-level WARN --onedir \
    --name resink-catalog-engine --console ${mac[@]+"${mac[@]}"} \
    --collect-all resink_catalog --collect-all pyiceberg --collect-all duckdb --collect-submodules uvicorn \
    --copy-metadata pyiceberg --copy-metadata mcp --copy-metadata fastapi \
    --copy-metadata resink-catalog --copy-metadata pydantic --exclude-module tkinter --exclude-module mcp.cli \
    --distpath "$work/dist" --workpath "$work/build" --specpath "$work" \
    "$here/entry.py")
echo "pyinstaller took $(( $(date +%s) - t0 ))s"
rm -rf "$out/engine" && cp -a "$work/dist/resink-catalog-engine" "$out/engine"
# Tauri copies resources with symbolic links resolved, so each of PyInstaller's links (to the real libraries inside
# the package folders, e.g. _internal/libarrow.so.N -> pyarrow/libarrow.so.N) would become a second full copy.
# On Linux the engine finds those libraries without the links (desktop-selfcheck and the app checks prove it).
# Not on macOS, where _internal/Python is a link into Python.framework.
if [ "$(uname -s)" = Linux ]; then
  echo "removing $(find "$out/engine" -type l | wc -l) symbolic links"
  find "$out/engine" -type l -delete
fi
echo "engine: $(du -sm "$out/engine" | cut -f1) MiB, $(find "$out/engine" -type f | wc -l) files"
if [ "$(uname -s)" = Darwin ]; then
  rm -rf "$out/engine.app" && ditto "$work/dist/resink-catalog-engine.app" "$out/engine.app"   # links kept
  # never a Dock icon or a menu bar of its own, should anything launch it as an app
  plutil -replace LSBackgroundOnly -bool YES "$out/engine.app/Contents/Info.plist"
  echo "engine.app: $(du -sm "$out/engine.app" | cut -f1) MiB, $(find "$out/engine.app" -type f | wc -l) files," \
       "$(find "$out/engine.app" -type l | wc -l) links"
  "$out/engine.app/Contents/MacOS/resink-catalog-engine" desktop-selfcheck
else
  "$out/engine/resink-catalog-engine" desktop-selfcheck
fi
