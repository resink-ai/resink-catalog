"""The version is the same everywhere it lives (scripts/set_version.sh sets them all): pyproject.toml, the engine,
uv.lock, and the web UI's package files. The desktop app takes it from pyproject.toml at build time."""

from __future__ import annotations

import json
import re
from pathlib import Path

import resink_catalog

ROOT = Path(__file__).resolve().parents[1]


def test_the_version_is_the_same_everywhere():
    # no tomllib on Python 3.10: the two lines are read as text
    want = re.search(r'^version = "(.+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    assert re.fullmatch(r"\d+\.\d+\.\d+", want)
    assert resink_catalog.__version__ == want
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert re.findall(r'^name = "resink-catalog"\nversion = "(.+)"$', lock, re.M) == [want]
    web = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    assert web["version"] == want
    locked = json.loads((ROOT / "web" / "package-lock.json").read_text(encoding="utf-8"))
    assert locked["version"] == want and locked["packages"][""]["version"] == want


def test_the_desktop_app_takes_the_version_from_pyproject_when_it_is_built():
    build = (ROOT / "desktop" / "build-app.sh").read_text(encoding="utf-8")
    assert "pyproject.toml" in build and '--config "{\\"version\\":\\"$version\\"}"' in build
