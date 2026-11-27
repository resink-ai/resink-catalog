"""The web UI ships in the wheel and the sdist (a user installing a wheel needs no Node), and a source build that
lacks it builds it or stops, never producing a package whose `serve` says "the web UI is not built"."""

import importlib.util
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
UI = ("resink_catalog/static/index.html", "resink_catalog/static/favicon.svg")


def _hook():
    import sys
    import types

    try:
        import hatchling  # noqa: F401
    except ImportError:  # only the build backend has it; the helper under test does not need the real one
        for name in ("hatchling", "hatchling.builders", "hatchling.builders.hooks", "hatchling.builders.hooks.plugin"):
            sys.modules.setdefault(name, types.ModuleType(name))
        iface = types.ModuleType("hatchling.builders.hooks.plugin.interface")
        iface.BuildHookInterface = object
        sys.modules["hatchling.builders.hooks.plugin.interface"] = iface
    spec = importlib.util.spec_from_file_location("hatch_build", ROOT / "hatch_build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tree(tmp_path, *, built=False, sources=True):
    if built:
        (tmp_path / "src" / "resink_catalog" / "static").mkdir(parents=True)
        (tmp_path / "src" / "resink_catalog" / "static" / "index.html").write_text("<html>")
    if sources:
        (tmp_path / "web").mkdir()
        (tmp_path / "web" / "package.json").write_text("{}")
    return tmp_path


def test_a_tree_with_the_built_ui_is_left_alone(tmp_path):
    hook = _hook()
    ran = []
    out = hook.ensure_ui(_tree(tmp_path, built=True), which=lambda _: "npm", run=lambda *a, **k: ran.append(a))
    assert out == "present" and ran == []


def test_a_tree_without_the_ui_builds_it_with_npm_ci_then_the_build(tmp_path):
    hook = _hook()
    root = _tree(tmp_path)
    calls = []

    def fake_run(args, cwd, check):
        calls.append((args[1:], cwd))
        if args[1:] == ["run", "build"]:  # what vite does
            (root / "src" / "resink_catalog" / "static").mkdir(parents=True)
            (root / "src" / "resink_catalog" / "static" / "index.html").write_text("<html>")
        return subprocess.CompletedProcess(args, 0)

    assert hook.ensure_ui(root, which=lambda _: "/bin/npm", run=fake_run, environ={}) == "built"
    assert calls == [(["ci"], root / "web"), (["run", "build"], root / "web")]


def test_without_the_ui_and_without_node_the_build_stops_with_a_way_out(tmp_path):
    hook = _hook()
    with pytest.raises(hook.UiBuildError, match=r"Node\.js 20\+.*release wheel.*RESINK_CATALOG_NO_UI=1"):
        hook.ensure_ui(_tree(tmp_path), which=lambda _: None, environ={})


def test_a_failing_ui_build_fails_the_package_build(tmp_path):
    hook = _hook()
    with pytest.raises(hook.UiBuildError, match="exited with 1"):
        hook.ensure_ui(
            _tree(tmp_path),
            which=lambda _: "npm",
            run=lambda args, cwd, check: subprocess.CompletedProcess(args, 1),
            environ={},
        )


def test_no_sources_and_no_ui_is_an_error_and_the_opt_out_is_explicit(tmp_path):
    hook = _hook()
    with pytest.raises(hook.UiBuildError, match="neither the built web UI"):
        hook.ensure_ui(_tree(tmp_path, sources=False), environ={})
    assert hook.ensure_ui(_tree(tmp_path, sources=False), environ={"RESINK_CATALOG_NO_UI": "1"}) == "skipped"


def test_packaging_asks_for_the_ui_in_the_wheel_and_in_the_sdist():
    import sys

    tomllib = __import__("tomllib") if sys.version_info >= (3, 11) else __import__("tomli")
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]
    assert cfg["hooks"]["custom"]["path"] == "hatch_build.py"
    for target in ("wheel", "sdist"):  # git ignores the build; the artifacts line is what puts it in
        assert "src/resink_catalog/static/**" in cfg["targets"][target]["artifacts"], target


def _uv_build(tmp_path, *args):
    if shutil.which("uv") is None:
        pytest.skip("uv is not installed")
    out = tmp_path / "dist"
    r = subprocess.run(["uv", "build", *args, "-o", str(out), str(ROOT)], capture_output=True, text=True)
    if r.returncode != 0:
        # building needs hatchling from the package index (or uv's cache) and, without a built UI, Node
        if os.environ.get("RESINK_CATALOG_REQUIRE_WHEEL_TEST") == "1":
            pytest.fail(r.stderr)
        pytest.skip(f"cannot build here: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else r.returncode}")
    return out


def _wheel_names(path):
    with zipfile.ZipFile(path) as z:
        return z.namelist()


def test_the_wheel_contains_the_web_ui(tmp_path):
    out = _uv_build(tmp_path, "--wheel")
    names = _wheel_names(next(out.glob("*.whl")))
    for f in UI:
        assert f in names, f
    assert any(n.startswith("resink_catalog/static/assets/") and n.endswith(".js") for n in names)


def test_the_sdist_and_the_wheel_made_from_it_contain_the_web_ui(tmp_path):
    out = _uv_build(tmp_path)  # what `uv build` does: the sdist, then the wheel built from it
    with tarfile.open(next(out.glob("*.tar.gz"))) as t:
        names = t.getnames()
    for f in UI:
        assert any(n.endswith("src/" + f) for n in names), f"sdist misses {f}"
    wheel = _wheel_names(next(out.glob("*.whl")))
    for f in UI:
        assert f in wheel, f"the wheel built from the sdist misses {f}"
