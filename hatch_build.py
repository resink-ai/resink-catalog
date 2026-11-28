"""Build hook: a wheel or an sdist always carries the built web UI, or the build fails.

The UI (`web/`, React) is built into `src/resink_catalog/static`, which git ignores. Released wheels and sdists are
built after `scripts/build_ui.sh`, so the folder is there. Anyone building from a source tree without it (`pip
install git+https://...`, `uv build`) would silently get a package whose `serve` shows "the web UI is not built", so
this hook builds it with Node (20+) when it is missing, and stops with a clear message when it cannot. A user installing
a released wheel never runs this: the wheel already contains the UI and needs no Node.

`RESINK_CATALOG_NO_UI=1` skips the UI on purpose (an API-only package). Editable installs (`uv sync`) are left alone:
a development checkout builds the UI with `scripts/build_ui.sh`.
"""

import os
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

STATIC = Path("src") / "resink_catalog" / "static"


class UiBuildError(RuntimeError):
    pass


def ensure_ui(root: Path, *, which=shutil.which, run=subprocess.run, environ=os.environ) -> str:
    """Make sure the built UI exists in `root`. Returns what was done: `skipped`, `present` or `built`."""
    if environ.get("RESINK_CATALOG_NO_UI") == "1":
        return "skipped"
    if (root / STATIC / "index.html").is_file():
        return "present"
    web = root / "web"
    if not (web / "package.json").is_file():
        raise UiBuildError(
            "this source tree has neither the built web UI (src/resink_catalog/static) nor its sources (web/): "
            "use a release wheel, or set RESINK_CATALOG_NO_UI=1 for a package without the UI"
        )
    npm = which("npm")
    if npm is None:
        raise UiBuildError(
            "building the web UI needs Node.js 20+ (npm), which was not found. Install Node, or install a release "
            "wheel (it contains the UI and needs no Node), or set RESINK_CATALOG_NO_UI=1 for a package without the UI"
        )
    for args in ([npm, "ci"], [npm, "run", "build"]):
        done = run(args, cwd=web, check=False)
        if done.returncode != 0:
            raise UiBuildError(f"building the web UI failed: `{' '.join(args[1:])}` exited with {done.returncode}")
    if not (root / STATIC / "index.html").is_file():
        raise UiBuildError("the web UI build finished but wrote no src/resink_catalog/static/index.html")
    return "built"


class CustomBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version, build_data):
        if version == "editable":
            return
        ensure_ui(Path(self.root))
