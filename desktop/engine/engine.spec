# PyInstaller spec of the desktop engine: one folder (Linux, Windows), and on macOS also a bundle,
# resink-catalog-engine.app, in PyInstaller's layout for signing. Run by desktop/engine/build.sh.
#
# ENGINE_TRIM=0 keeps every file. By default what the engine never loads is left out:
#   - Arrow Flight (RPC) and its Python bindings: nothing imports pyarrow.flight
#   - PyArrow's C++ headers, sources and tests
#   - zstandard's cffi backend: zstandard uses its C backend, and the cffi one only if that is missing
# Kept although a local catalog does not use them: Substrait (libarrow_python, which every pyarrow import loads,
# links it) and the S3 file system (pyiceberg.io.pyarrow imports pyarrow._s3fs when it is imported).
# Every check, push and Parquet included, runs on the trimmed engine (desktop/tests/checks.py, push_check.py).
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

here = os.environ["ENGINE_SPEC_DIR"]
trim = os.environ.get("ENGINE_TRIM", "1") == "1"
# Linux: debug symbols out of the libraries (strip -S); macOS and Windows libraries come without them, and on
# macOS stripping would invalidate their signatures
strip = trim and sys.platform.startswith("linux")

datas, binaries, hiddenimports = [], [], []
for package in ("resink_catalog", "pyiceberg", "duckdb"):
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += collect_submodules("uvicorn")
for dist in ("pyiceberg", "mcp", "fastapi", "resink-catalog", "pydantic"):
    datas += copy_metadata(dist)

excludes = ["tkinter", "mcp.cli"]  # mcp.cli needs the optional typer and is never used
if trim:
    excludes += [
        "pyarrow.flight",
        "pyarrow._flight",
        "pyarrow.tests",
        "zstandard._cffi",
    ]

# parts of file names (lower case, with "/") that are left out; each matches the Linux, macOS and Windows names
# (libarrow_flight.so.2600, libarrow_flight.2600.dylib, arrow_flight.dll, _flight.cpython-312-*.so, _flight.*.pyd)
UNWANTED = (
    "arrow_flight",  # also libarrow_python_flight
    "pyarrow/_flight.",
    "pyarrow/include/",
    "pyarrow/src/",
    "pyarrow/tests/",
    "zstandard/_cffi.",
)


def unwanted(dest: str) -> bool:
    p = dest.replace("\\", "/").lower()
    return any(u in p for u in UNWANTED)


a = Analysis(
    [os.path.join(here, "entry.py")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
)
if trim:
    left_out = sorted({x[0] for x in a.binaries + a.datas if unwanted(x[0])})
    print(f"engine.spec: leaving out {len(left_out)} files of PyArrow the engine never loads", flush=True)
    a.binaries = [x for x in a.binaries if not unwanted(x[0])]
    a.datas = [x for x in a.datas if not unwanted(x[0])]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="resink-catalog-engine",
    console=True,
    strip=strip,
)
coll = COLLECT(exe, a.binaries, a.datas, name="resink-catalog-engine", strip=strip)
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="resink-catalog-engine.app",
        bundle_identifier="ai.resink.catalog.engine",
        # never a Dock icon or a menu bar of its own, should anything launch it as an app
        info_plist={"LSBackgroundOnly": True},
    )
