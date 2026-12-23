#!/usr/bin/env bash
# Builds the product wheel (with the web UI) from a copy of the source, then packages the engine as a FOLDER:
#   OUT/engine-pyi/  PyInstaller --onedir (an executable plus _internal/)
#   OUT/engine-pbs/  a relocatable CPython (python-build-standalone, as `uv python install` ships it) with the wheel
#                    installed into its own site-packages, started as `python/bin/python3 -I desktop_entry.py`
# Usage: build.sh SRC OUT        SRC a checkout of resink-catalog (only read), OUT a writable directory
# ENGINE_KINDS="pyi pbs" (default) chooses which. Linux (container), macOS and Windows (Git Bash) runners.
set -euo pipefail
# Git Bash on Windows: RUNNER_TEMP is D:\a\_temp, which tar reads as a remote host; use the /d/a/_temp form here
if [ -n "${RUNNER_TEMP:-}" ] && command -v cygpath >/dev/null 2>&1; then RUNNER_TEMP=$(cygpath -u "$RUNNER_TEMP"); fi
src=$(cd "$1" && pwd) out=$2
mkdir -p "$out" && out=$(cd "$out" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=${ENGINE_WORK:-${RUNNER_TEMP:-/tmp}/engine-work}
kinds=${ENGINE_KINDS:-pyi pbs}
pyver=3.12
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) win=1 ;; *) win=0 ;; esac
venv_bin() { if [ $win = 1 ]; then echo "$1/Scripts"; else echo "$1/bin"; fi; }
rm -rf "$work" && mkdir -p "$work/src"

echo "== copy source (without node_modules, build output and this trial)"
tar -C "$src" --exclude=./web/node_modules --exclude=./desktop-trial --exclude=./dist --exclude=./.venv \
    --exclude=./.git --exclude=./src/resink_catalog/static -cf - . | tar -C "$work/src" -xf -

echo "== web UI and wheel"
(cd "$work/src/web" && npm ci --no-audit --no-fund --loglevel=error && npm run build >/dev/null)
(cd "$work/src" && uv build --wheel -o "$work/wheel" >/dev/null)
wheel=$(ls "$work"/wheel/*.whl)
mkdir -p "$out/wheel" && rm -f "$out"/wheel/*.whl && cp "$wheel" "$out/wheel/"
echo "wheel: $(basename "$wheel") $(du -k "$wheel" | cut -f1) KiB"
# the exact versions of the product's uv.lock, wheels only: an unpinned install picked up a newer cryptography that
# had to be compiled on the Intel Mac runner, against an OpenSSL that clashed with the one PyInstaller collected
(cd "$work/src" && uv export -q --frozen --no-dev --no-emit-project --no-hashes -o "$work/requirements.txt")
pins=(--only-binary :all: -r "$work/requirements.txt")

if [[ " $kinds " == *" pyi "* ]]; then
  echo "== A: PyInstaller onedir"
  uv venv -q -p "$pyver" "$work/pyi-venv"
  VIRTUAL_ENV="$work/pyi-venv" uv pip install -q "${pins[@]}" "$wheel" "pyinstaller>=6.11"
  t0=$(date +%s)
  # mcp.cli needs the optional typer and is never used by the engine, so it is excluded
  (cd "$work" && "$(venv_bin "$work/pyi-venv")/pyinstaller" --noconfirm --clean --log-level WARN --onedir \
      --name resink-catalog-engine --console \
      --collect-all resink_catalog --collect-all pyiceberg --collect-all duckdb --collect-submodules uvicorn \
      --copy-metadata pyiceberg --copy-metadata mcp --copy-metadata fastapi \
      --copy-metadata resink-catalog --copy-metadata pydantic --exclude-module tkinter --exclude-module mcp.cli \
      --distpath "$work/pyi-dist" --workpath "$work/pyi-build" --specpath "$work" \
      "$here/desktop_entry.py")
  echo "pyinstaller took $(( $(date +%s) - t0 ))s"
  rm -rf "$out/engine-pyi" && cp -a "$work/pyi-dist/resink-catalog-engine" "$out/engine-pyi"
  # Tauri copies resources with symbolic links resolved, so each of PyInstaller's links (to the real libraries inside
  # the package folders, e.g. _internal/libarrow.so.2700 -> pyarrow/libarrow.so.2700) would become a second full copy.
  # On Linux the engine finds those libraries without the links (checked by desktop-selfcheck and the app checks).
  # Not on macOS: there _internal/Python itself is a link into Python.framework, and removing it breaks the engine.
  if [ "${KEEP_SYMLINKS:-0}" != 1 ] && [ "$(uname -s)" = Linux ]; then
    echo "removing $(find "$out/engine-pyi" -type l | wc -l) symbolic links"
    find "$out/engine-pyi" -type l -delete
  fi
fi

if [[ " $kinds " == *" pbs "* ]]; then
  echo "== B: relocatable CPython + wheel"
  uv python install -q --install-dir "$work/pbs" "$pyver"
  pydir=$(ls -d "$work"/pbs/cpython-${pyver}* | head -1)
  rm -rf "$out/engine-pbs" && mkdir -p "$out/engine-pbs" && cp -a "$pydir" "$out/engine-pbs/python"
  if [ $win = 1 ]; then py="$out/engine-pbs/python/python.exe" lib="$out/engine-pbs/python/Lib"
  else py="$out/engine-pbs/python/bin/python3" lib="$out/engine-pbs/python/lib/python${pyver}"; fi
  rm -f "$lib/EXTERNALLY-MANAGED"
  uv pip install -q --python "$py" "${pins[@]}" "$wheel"
  cp "$here/desktop_entry.py" "$out/engine-pbs/"
  # trim what a running engine never uses
  rm -rf "$lib"/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3} "$out"/engine-pbs/python/include \
      "$out"/engine-pbs/python/share "$lib"/site-packages/pip "$lib"/site-packages/pip-* "$lib"/config-*/libpython*.a \
      "$out"/engine-pbs/python/lib/libtcl* "$out"/engine-pbs/python/lib/libtk* "$out"/engine-pbs/python/lib/tcl* \
      "$out"/engine-pbs/python/lib/tk* "$lib"/lib-dynload/_tkinter* "$out"/engine-pbs/python/tcl
  find "$out/engine-pbs" -name __pycache__ -prune -exec rm -rf {} +
  "$py" -I -m compileall -q -j 4 "$out/engine-pbs" >/dev/null || true   # bytecode up front: faster first start
fi

for e in $kinds; do echo "engine-$e: $(du -sm "$out/engine-$e" | cut -f1) MiB, $(find "$out/engine-$e" -type f | wc -l) files"; done
