"""Connecting the Claude desktop app: our own entry in Claude's settings file, and nothing else changes."""

import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from resink_catalog import connect
from resink_catalog.app import create_app
from resink_catalog.cli import main

PROGRAM = str(Path(sys.executable).parent / ("resink-catalog.exe" if sys.platform == "win32" else "resink-catalog"))
OTHERS = {
    "globalShortcut": "Ctrl+Space",
    "mcpServers": {
        "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\Users\\a b"]},
        "weather": {"command": "uvx", "args": ["weather"], "env": {"KEY": "x"}},
    },
    "preferences": {"menuBarEnabled": False},
}


@pytest.fixture
def cfg(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "Claude" / connect.CONFIG_FILE
    monkeypatch.setenv(connect.CONFIG_ENV, str(path))
    monkeypatch.setenv(connect.PROGRAM_ENV, PROGRAM)  # a program that exists, outside the temporary folder
    return path


@pytest.fixture
def home(tmp_path) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    return h


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data, indent=4), encoding="utf-8")


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_no_file_yet_connect_creates_it_with_only_our_entry(cfg, home):
    assert connect.status(home)["state"] == "not_connected"
    st = connect.connect(home)
    assert st["state"] == "connected"
    assert read(cfg) == {"mcpServers": {"resink-catalog": {"command": PROGRAM, "args": ["mcp", "--home", str(home)]}}}
    assert st["backup"] is None  # there was nothing to back up


def test_everything_else_keeps_its_keys_values_and_order(cfg, home):
    write(cfg, OTHERS)
    connect.connect(home)
    after = read(cfg)
    assert list(after) == list(OTHERS)
    assert list(after["mcpServers"]) == ["filesystem", "weather", "resink-catalog"]
    assert {k: v for k, v in after["mcpServers"].items() if k != "resink-catalog"} == OTHERS["mcpServers"]
    assert after["preferences"] == OTHERS["preferences"] and after["globalShortcut"] == "Ctrl+Space"


def test_the_first_backup_is_kept_and_never_overwritten(cfg, home):
    write(cfg, OTHERS)
    original = cfg.read_bytes()
    st = connect.connect(home)
    backup = Path(st["backup"])
    assert backup.read_bytes() == original
    connect.disconnect(home)
    connect.connect(home)
    assert backup.read_bytes() == original
    assert not list(cfg.parent.glob(".*resink-new"))  # the new file was swapped in, nothing left over


def test_disconnect_removes_only_our_entry(cfg, home):
    write(cfg, OTHERS)
    connect.connect(home)
    st = connect.disconnect(home)
    assert st["state"] == "not_connected"
    assert read(cfg) == OTHERS
    assert connect.disconnect(home)["state"] == "not_connected"  # twice is fine


@pytest.mark.parametrize("text", ["{not json", '{"mcpServers": []}', "[1, 2]"])
def test_a_file_that_is_not_valid_is_never_touched(cfg, home, text):
    write(cfg, text)
    assert connect.status(home)["state"] == "invalid"
    with pytest.raises(connect.ConnectError, match="left as it is"):
        connect.connect(home)
    with pytest.raises(connect.ConnectError):
        connect.disconnect(home)
    assert cfg.read_text(encoding="utf-8") == text
    assert not (cfg.parent / connect.BACKUP_FILE).exists()


def test_an_empty_file_is_treated_as_no_settings(cfg, home):
    write(cfg, "")
    assert connect.connect(home)["state"] == "connected"


def test_an_entry_with_our_name_that_we_did_not_write_is_replaced_only_when_asked(cfg, home):
    theirs = {"command": "docker", "args": ["run", "something-else"]}
    write(cfg, {"mcpServers": {"resink-catalog": theirs}})
    assert connect.status(home)["state"] == "other"
    with pytest.raises(connect.NotOurs, match="did not make"):
        connect.connect(home)
    with pytest.raises(connect.ConnectError, match="not made by this app"):
        connect.disconnect(home)
    assert read(cfg)["mcpServers"]["resink-catalog"] == theirs
    assert connect.connect(home, replace_other=True)["state"] == "connected"


def test_claude_rewrote_its_file_and_our_entry_is_gone(cfg, home):
    connect.connect(home)
    write(cfg, {"mcpServers": {}})
    assert connect.status(home)["state"] == "not_connected"


def test_the_program_moved_or_another_data_folder_offers_a_repair(cfg, home, tmp_path, monkeypatch):
    connect.connect(home)
    gone = {"command": "/Applications/Old Place/resink-catalog", "args": ["mcp", "--home", str(home)]}
    write(cfg, {"mcpServers": {"weather": {"command": "uvx"}, "resink-catalog": gone}})
    assert connect.status(home)["state"] == "moved"
    assert connect.connect(home)["state"] == "connected"  # the repair
    assert list(read(cfg)["mcpServers"]) == ["weather", "resink-catalog"]  # in its place
    assert connect.status(tmp_path / "other-home")["state"] == "moved"


def test_a_program_in_a_temporary_place_is_refused(cfg, home, tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv(connect.PROGRAM_ENV, str(tmp_path / "Resink" / "resink-catalog"))
    assert connect.status(home)["problem"]
    with pytest.raises(connect.ConnectError, match="first"):
        connect.connect(home)
    assert not cfg.exists()


@pytest.mark.parametrize(
    "path", ["/Volumes/Resink/Resink.app/Contents/MacOS/resink-catalog", "/private/var/folders/x/AppTranslocation/y/r"]
)
def test_on_macos_the_disk_image_is_refused(monkeypatch, path):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "Move the app to Applications first" in connect.unsafe_location(path)


def test_windows_paths_with_spaces_and_backslashes_are_ours(cfg, home, monkeypatch):
    prog = "C:\\Program Files\\Resink\\resink-catalog.exe"
    assert connect.is_ours({"command": prog, "args": ["mcp", "--home", "C:\\Users\\A B\\.resink-catalog"]})
    assert not connect.is_ours({"command": "C:\\tools\\other.exe", "args": ["mcp"]})
    assert connect.is_ours({"command": sys.executable, "args": ["-m", "resink_catalog.cli", "mcp"]})


def test_the_api_shows_connects_and_disconnects(cfg, home):
    write(cfg, OTHERS)
    client = TestClient(create_app("t", home), base_url="http://127.0.0.1")
    auth = {"Authorization": "Bearer t"}
    st = client.get("/api/v1/connect/claude", headers=auth).json()
    assert st["state"] == "not_connected" and st["proposed"]["resink-catalog"]["args"][-1] == str(home)
    assert client.post("/api/v1/connect/claude", json={}, headers=auth).json()["state"] == "connected"
    assert client.delete("/api/v1/connect/claude", headers=auth).json()["state"] == "not_connected"
    assert read(cfg) == OTHERS
    write(cfg, {"mcpServers": {"resink-catalog": {"command": "x", "args": []}}})
    r = client.post("/api/v1/connect/claude", json={}, headers=auth)
    assert r.status_code == 409 and "did not make" in r.json()["detail"]
    assert client.get("/api/v1/connect/claude").status_code == 401


def test_the_command_line(cfg, home, capsys):
    write(cfg, OTHERS)
    assert main(["connect", "claude", "--show", "--home", str(home)]) == 0
    assert "nothing else is changed" in capsys.readouterr().out and read(cfg) == OTHERS
    assert main(["connect", "claude", "--home", str(home)]) == 0
    assert "Quit Claude completely" in capsys.readouterr().out
    assert connect.status(home)["state"] == "connected"
    assert main(["connect", "claude", "--disconnect", "--home", str(home)]) == 0
    assert read(cfg) == OTHERS


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o600, 0o644])
def test_the_file_keeps_its_permissions_and_the_backup_is_private(cfg, home, mode):
    write(cfg, OTHERS)
    os.chmod(cfg, mode)
    connect.connect(home)
    assert cfg.stat().st_mode & 0o777 == mode
    assert (cfg.parent / connect.BACKUP_FILE).stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_new_file_is_private(cfg, home):
    connect.connect(home)
    assert cfg.stat().st_mode & 0o777 == 0o600


def test_a_settings_file_that_is_a_link_is_written_behind_the_link(cfg, home, tmp_path):
    real = tmp_path / "dotfiles" / "claude.json"
    write(real, OTHERS)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    try:
        cfg.symlink_to(real)
    except OSError:
        pytest.skip("this Windows account may not create links")
    connect.connect(home)
    assert cfg.is_symlink() and cfg.samefile(real)  # Windows reads the link back in its long form
    assert read(real)["mcpServers"]["resink-catalog"]["args"][-1] == str(home)
    assert json.loads((cfg.parent / connect.BACKUP_FILE).read_text()) == OTHERS
    connect.disconnect(home)
    assert cfg.is_symlink() and read(real) == OTHERS


def test_it_still_works_where_permissions_are_not_posix(cfg, home):
    """On Windows the mode is only read-only or not: connecting and disconnecting still work."""
    write(cfg, OTHERS)
    connect.connect(home)
    connect.disconnect(home)
    assert read(cfg) == OTHERS
