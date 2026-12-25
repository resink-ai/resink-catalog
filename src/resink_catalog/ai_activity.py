"""What AI apps did with the catalog, and which of them are running it now.

The activity record: for every tool call over MCP, the app's name (from the MCP handshake), the tool, the data sets
it named and the time. Never the SQL text, the arguments' values or any result. The last 1,000 are kept, in
`<home>/ai_activity.db`, on this computer only. The Connect screen shows "waiting for Claude's first question" until
the first call really arrives.

The running record: the Claude app starts `resink-catalog mcp` itself and keeps it running, also after this app was
closed, upgraded or moved. Each `mcp` process writes `<home>/run/mcp-<pid>.json` (its version and the app that
talks to it) and removes it when it stops. With it:
- cleanup and restore, refused while the catalog is open, can say "Quit Claude" instead of a technical error;
- a `serve` of a newer version marks the catalog (`app-version`), and an older `mcp` process still running then
  answers every tool call with "quit Claude and open it again", instead of working on a catalog it may not know.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__

DB_FILE = "ai_activity.db"
RUN_DIR = "run"
VERSION_FILE = "app-version"
KEEP = 1000

QUIT_CLAUDE = (
    "Claude, or another AI app connected to your data, is using it right now. "
    "Quit Claude completely (also from the menu bar or the taskbar), then try again."
)
UPDATED = (
    "Resink was updated on this computer, and Claude still runs the old version. "
    "Quit Claude completely and open it again, then ask again."
)


# ------------------------------------------------------------------------------------------------ activity


def _db(home: Path) -> sqlite3.Connection:
    con = sqlite3.connect(Path(home) / DB_FILE, timeout=5)
    con.execute(
        "CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY, at TEXT NOT NULL, client TEXT NOT NULL, "
        "tool TEXT NOT NULL, tables TEXT NOT NULL, ok INTEGER NOT NULL)"
    )
    return con


def record(
    home: Path | str, client: str, tool: str, tables: Iterable[str], ok: bool, at: datetime | None = None
) -> None:
    """One tool call. A failure to record never fails the call itself."""
    when = (at or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    try:
        with contextlib.closing(_db(Path(home))) as con, con:
            con.execute(
                "INSERT INTO activity (at, client, tool, tables, ok) VALUES (?, ?, ?, ?, ?)",
                (when, client[:100], tool, json.dumps(sorted(set(tables))[:20]), int(ok)),
            )
            con.execute("DELETE FROM activity WHERE id <= (SELECT max(id) FROM activity) - ?", (KEEP,))
    except sqlite3.Error:
        pass


def latest(home: Path | str, limit: int = 50) -> list[dict[str, Any]]:
    path = Path(home) / DB_FILE
    if not path.exists():
        return []
    with contextlib.closing(_db(Path(home))) as con:
        rows = con.execute(
            "SELECT at, client, tool, tables, ok FROM activity ORDER BY id DESC LIMIT ?", (min(limit, KEEP),)
        ).fetchall()
    return [{"at": a, "client": c, "tool": t, "tables": json.loads(tb), "ok": bool(ok)} for a, c, t, tb, ok in rows]


def tables_named(tool: str, arguments: dict[str, Any], known: Iterable[str]) -> list[str]:
    """The data sets a call names, as far as they are data sets of this catalog. For SQL only the names that
    appear in it are kept, not the SQL itself."""
    known = list(known)
    if tool == "query_sql":
        words = {
            w.lower()
            for w in re.findall(r'[A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)?|"[^"]+"', str(arguments.get("sql", "")))
        }
        words = {re.sub(r"\s+", "", w).strip('"') for w in words}
        return [k for k in known if k.lower() in words or k.lower().split(".", 1)[-1] in words]
    for key in ("table", "target"):
        value = arguments.get(key)
        if isinstance(value, str):
            hit = [k for k in known if value.lower() == k.lower() or value.lower().startswith(k.lower() + ".")]
            hit = hit or [k for k in known if k.lower().split(".", 1)[-1] == value.lower()]
            return hit[:1]
    return []


# ------------------------------------------------------------------------------------------------ running


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        try:
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Running:
    """This `mcp` process, written down while it runs."""

    def __init__(self, home: Path | str):
        self.path = Path(home) / RUN_DIR / f"mcp-{os.getpid()}.json"
        self.client = ""
        self.started = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def write(self) -> None:
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"pid": os.getpid(), "version": __version__, "client": self.client, "started": self.started})
            )
            os.replace(tmp, self.path)

    def seen(self, client: str) -> None:
        if client and client != self.client:
            self.client = client
            self.write()

    def remove(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()

    def __enter__(self) -> Running:
        self.write()
        return self

    def __exit__(self, *exc) -> None:
        self.remove()


def running(home: Path | str) -> list[dict[str, Any]]:
    """The `mcp` processes that run on this catalog now. Records of processes that are gone are removed."""
    out = []
    for f in sorted((Path(home) / RUN_DIR).glob("mcp-*.json")):
        try:
            info = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if _alive(int(info.get("pid", 0))):
            out.append(info)
        else:
            with contextlib.suppress(OSError):
                f.unlink()
    return out


def in_use_message(home: Path | str) -> str | None:
    """For a job refused because the catalog is open: say "quit Claude" when that is the reason."""
    return QUIT_CLAUDE if running(home) else None


# ------------------------------------------------------------------------------------------------ versions


def _parts(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def mark_version(home: Path | str) -> None:
    """`serve` writes its version: an older `mcp` process still running then knows it is out of date."""
    path = Path(home) / VERSION_FILE
    with contextlib.suppress(OSError):
        current = path.read_text().strip() if path.exists() else ""
        if not current or _parts(__version__) > _parts(current):
            path.write_text(__version__)


def out_of_date(home: Path | str) -> bool:
    """This process is older than the app that last opened the catalog."""
    try:
        marked = (Path(home) / VERSION_FILE).read_text().strip()
    except OSError:
        return False
    return bool(marked) and _parts(marked) > _parts(__version__)


def old_processes(home: Path | str) -> list[dict[str, Any]]:
    """`mcp` processes of an older version than this one, still running (for the Connect screen)."""
    return [p for p in running(home) if _parts(str(p.get("version", ""))) < _parts(__version__)]
