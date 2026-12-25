"""Connect the Claude desktop app: one entry, ours, in Claude's settings file.

Claude starts the MCP servers listed under `mcpServers` in `claude_desktop_config.json` itself, so the catalog's
`mcp` command runs as a second process beside the app (and also while the app is closed). Connecting writes our
own entry there and nothing else; disconnecting removes it. Used by the API (the Connect screen) and by
`resink-catalog connect claude`, so it is tested in one place.

Rules: everything that is not ours keeps its keys, values and order (the formatting may change); the file is
written to a new file and swapped in; the first backup is kept and never overwritten; an entry called
`resink-catalog` that is not ours is replaced only when the person says so; a file that is not valid JSON is
never touched. Claude may rewrite its file at any time, so `status` reads it again every time.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

NAME = "resink-catalog"  # our key under mcpServers
CONFIG_FILE = "claude_desktop_config.json"
BACKUP_FILE = "claude_desktop_config.resink-backup.json"
PROGRAM_ENV = "RESINK_CATALOG_PROGRAM"  # the desktop app sets this to the engine program it ships
CONFIG_ENV = "RESINK_CLAUDE_CONFIG"  # tests, and a Claude installed in an unusual place


class ConnectError(Exception):
    """Connecting or disconnecting was refused; the message is for the person."""


class NotOurs(ConnectError):
    """Claude already has an entry with our name that we did not write: replace it only when asked."""


def claude_config_path() -> Path:
    """Where the Claude desktop app keeps its list of local MCP servers (from Claude's documentation)."""
    if os.environ.get(CONFIG_ENV):
        return Path(os.environ[CONFIG_ENV])
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / CONFIG_FILE
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Claude" / CONFIG_FILE
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Claude" / CONFIG_FILE


def program() -> list[str]:
    """The command that starts this engine: the desktop app's own program, an installed `resink-catalog`, or this
    Python running the module."""
    if os.environ.get(PROGRAM_ENV):
        return [os.environ[PROGRAM_ENV]]
    if getattr(sys, "frozen", False):
        return [sys.executable]
    script = Path(sys.executable).parent / (f"{NAME}.exe" if sys.platform == "win32" else NAME)
    if script.is_file():
        return [str(script)]
    return [sys.executable, "-m", "resink_catalog.cli"]


def entry(home: Path, cmd: list[str] | None = None) -> dict[str, Any]:
    cmd = cmd or program()
    return {"command": cmd[0], "args": [*cmd[1:], "mcp", "--home", str(home)]}


def is_ours(e: Any) -> bool:
    """An entry we wrote: it runs our program's `mcp` command."""
    if not isinstance(e, dict) or not isinstance(e.get("command"), str) or not isinstance(e.get("args"), list):
        return False
    if e["command"] == program()[0] and "mcp" in e["args"]:
        return True
    args = [str(a) for a in e["args"]]
    name = Path(e["command"].replace("\\", "/")).name.lower()
    return "mcp" in args and (name.startswith(NAME) or name.startswith("resink") or "resink_catalog.cli" in args)


def unsafe_location(cmd: str) -> str | None:
    """A program that will not be there tomorrow: the disk image it came on, or a temporary place."""
    p = cmd.replace("\\", "/")
    mac_temporary = p.startswith(("/Volumes/", "/private/var/folders/")) or "/AppTranslocation/" in p
    if sys.platform == "darwin" and mac_temporary:
        return "Move the app to Applications first, then connect again. It runs from its download now."
    temp = str(Path(tempfile.gettempdir()).resolve()).replace("\\", "/").rstrip("/") + "/"
    if p.startswith(temp) or str(Path(p).resolve()).replace("\\", "/").startswith(temp):
        what = "Move the app to Applications first" if sys.platform == "darwin" else "Install the app first"
        return f"{what}, then connect again. It runs from a temporary folder now."
    return None


def _read(path: Path) -> dict[str, Any] | None:
    """Claude's settings, or None when the file does not exist yet. Never guesses at a broken file."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ConnectError(f"Claude's settings file could not be read ({e.strerror}). Nothing was changed.") from e
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConnectError(
            "Claude's settings file is not valid JSON, so it was left as it is. In Claude, open Settings, Developer, "
            f"Edit Config, and correct it (line {e.lineno}), or ask for help. Nothing was changed."
        ) from e
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise ConnectError("Claude's settings file has an unexpected shape, so it was left as it is.")
    return data


def _private_copy(src: Path, dest: Path) -> None:
    """A copy only the owner can read: the settings file may hold other tools' keys."""
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out, open(src, "rb") as f:
        shutil.copyfileobj(f, out)
    with contextlib.suppress(OSError):
        os.chmod(dest, 0o600)


def _write(path: Path, data: dict[str, Any]) -> None:
    """A new file swapped in, so Claude never reads half a file. The new file has the old file's permissions from
    the start (private when there was none). A settings file that is a link is written behind the link, which
    stays. The first backup is kept, and private."""
    target = Path(os.path.realpath(path)) if path.is_symlink() else path  # people keep the file elsewhere
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(BACKUP_FILE)
    if target.exists() and not backup.exists():
        _private_copy(target, backup)
    mode = (target.stat().st_mode & 0o777) if target.exists() else 0o600
    tmp = target.with_name(f".{target.name}.resink-new")
    tmp.unlink(missing_ok=True)  # left over from a write that was cut off
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with contextlib.suppress(OSError):
        os.chmod(tmp, mode)  # os.open's mode is reduced by the umask; set it exactly, before any content
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):  # Windows: Claude may have the file open for a moment
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise ConnectError("Claude is using its settings file. Quit Claude, then try again.") from None
            time.sleep(0.2)


def status(home: Path | str) -> dict[str, Any]:
    """Where the connection stands, read from Claude's file now.

    state: `connected` (our entry, as it should be), `moved` (our entry, but the program or the data folder is not
    the current one: offer a repair), `other` (an entry with our name that we did not write), `not_connected`
    (not there, also when it was there before: Claude rewrote its file), `invalid` (the file cannot be used)."""
    path = claude_config_path()
    want = entry(Path(home))
    out: dict[str, Any] = {
        "config": str(path),
        "claude_found": path.parent.is_dir(),
        "proposed": {NAME: want},
        "current": None,
        "problem": unsafe_location(want["command"]),
        "backup": str(path.with_name(BACKUP_FILE)) if path.with_name(BACKUP_FILE).exists() else None,
    }
    try:
        data = _read(path)
    except ConnectError as e:
        return {**out, "state": "invalid", "problem": str(e)}
    current = ((data or {}).get("mcpServers") or {}).get(NAME)
    out["current"] = {NAME: current} if current is not None else None
    if current is None:
        state = "not_connected"
    elif not is_ours(current):
        state = "other"
    elif current == want and Path(current["command"]).exists():
        state = "connected"
    else:
        state = "moved"
    return {**out, "state": state}


def connect(home: Path | str, replace_other: bool = False) -> dict[str, Any]:
    """Add (or repair) our entry. Everything else in the file keeps its keys, values and order."""
    path = claude_config_path()
    want = entry(Path(home))
    problem = unsafe_location(want["command"])
    if problem:
        raise ConnectError(problem)
    data = _read(path)
    data = {} if data is None else data
    servers = data.get("mcpServers")
    current = (servers or {}).get(NAME)
    if current is not None and not is_ours(current) and not replace_other:
        raise NotOurs(
            f"Claude already has a connection called {NAME} that this app did not make. "
            "Replace it with this app's connection?"
        )
    if current == want:
        return status(home)
    if servers is None:
        data["mcpServers"] = {NAME: want}
    else:
        servers[NAME] = want  # an existing key keeps its place; a new one goes last
    _write(path, data)
    return status(home)


def disconnect(home: Path | str) -> dict[str, Any]:
    """Remove our entry and nothing else. An entry with our name that we did not write is left alone."""
    path = claude_config_path()
    data = _read(path)
    servers = (data or {}).get("mcpServers") or {}
    current = servers.get(NAME)
    if current is None:
        return status(home)
    if not is_ours(current):
        raise ConnectError(f"The connection called {NAME} in Claude was not made by this app, so it was left as it is.")
    del servers[NAME]
    _write(path, data)
    return status(home)


class ConnectBody(BaseModel):
    replace: bool = False  # replace an entry with our name that this app did not write


def build_router(home: Path) -> APIRouter:
    """GET shows where it stands and the exact entry that would be written; POST connects; DELETE disconnects."""
    r = APIRouter()

    def run(fn):
        try:
            return fn()
        except NotOurs as e:
            raise HTTPException(409, str(e)) from e
        except ConnectError as e:
            raise HTTPException(400, str(e)) from e

    @r.get("/api/v1/connect/claude")
    def claude_status() -> dict:
        return status(home)

    @r.post("/api/v1/connect/claude")
    def claude_connect(body: ConnectBody) -> dict:
        return run(lambda: connect(home, body.replace))

    @r.get("/api/v1/ai/activity")
    def activity(limit: int = 50) -> dict:
        """The latest tool calls of AI apps (never their SQL or results), and the `mcp` processes running now."""
        from . import ai_activity

        return {
            "latest": ai_activity.latest(home, limit),
            "running": ai_activity.running(home),
            "old_running": ai_activity.old_processes(home),
        }

    @r.delete("/api/v1/connect/claude")
    def claude_disconnect() -> dict:
        return run(lambda: disconnect(home))

    return r
