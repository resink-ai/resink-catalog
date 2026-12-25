"""Back up and restore from the app, while the engine runs.

`restore` needs the catalog's exclusive lock, and a running `serve` holds a shared one for its whole life. So the
engine restores in place: it stops taking new requests (503 "Restoring your data"), waits up to 30 seconds for
running requests and pushes, closes every handle it has and gives up its own lock, takes the exclusive lock, checks
the backup again and the free space, replaces the catalog (all-or-nothing, journaled: see backup.py), and opens it
again. If any step before the replace cannot be done (Claude holds the catalog, an import runs, too little space),
everything is resumed as it was and the person is told why. If the restored catalog does not open, the state before
is put back; if that fails too, the engine answers only "restart the app" and never serves a half-open catalog.

The state before a restore is moved aside into `<home>/.restore-replaced-*`, never deleted automatically. The person
can go back to it the same way (a manifest is written into it first) or delete it, after a confirmation.

Only the app's own page can call these routes: they sit behind the token and the same-origin check of every
changing call, and there is no MCP tool for them.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .ai_activity import in_use_message
from .backup import MANIFEST, BackupError, _sha256, backup, restore, verify_backup
from .catalog import Catalog
from .lock import CatalogInUse, CatalogLock
from .relocate import same_place
from .restore_journal import read_journal, rollback, write_journal

WAIT_SECONDS = 30
ASIDE_PREFIX = ".restore-replaced-"
LAST_BACKUP = "last-backup.json"
RESTORING = "Restoring your data, one moment."
BROKEN = "Restoring did not finish, and the data could not be opened. Close the app and open it again."
# while restoring only these answer; everything else behind the token gets 503
OPEN_PATHS = ("/healthz", "/api/v1/info", "/api/v1/restore/state")


CATALOG_FILES = ("catalog.db", "catalog.db-wal", "catalog.db-shm", "catalog.db-journal", "warehouse")


class Refused(Exception):
    """Nothing was changed; the message says why, in plain words."""


def _size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.is_dir() else 0


def _tables_in(db: Path) -> int | None:
    try:
        with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as c:
            return c.execute("SELECT count(*) FROM iceberg_tables").fetchone()[0]
    except sqlite3.Error:
        return None


class LiveRestore:
    """The gate in front of every request, and the restore itself. `app.state.catalog` and `app.state.hold` (the
    serve lock, None in tests that run without one) are what it closes and gives back."""

    def __init__(self, app: Any, home: Path):
        self.app = app
        self.home = Path(home)
        self.state = "open"  # open | restoring | broken
        self._cond = threading.Condition()
        self._running: dict[int, str] = {}  # request id -> path, for "an import is still running"
        self._next = 0

    # ------------------------------------------------------------------------------------------- the gate

    def enter(self, path: str) -> int | None | str:
        """A request may start (returns its id, or None when it is not counted), or the text of the 503."""
        if path in OPEN_PATHS or path.startswith("/api/v1/restore"):
            return None
        with self._cond:
            if self.state == "broken":
                return BROKEN
            if self.state == "restoring":
                return RESTORING
            self._next += 1
            self._running[self._next] = path
            return self._next

    def leave(self, rid: int | None) -> None:
        if rid is None:
            return
        with self._cond:
            self._running.pop(rid, None)
            self._cond.notify_all()

    def _busy(self) -> str | None:
        paths = list(self._running.values())
        if any("/sources" in p or "/roots" in p for p in paths):
            return "An import is still running. Try again when it is done."
        pushes = [
            j
            for j in getattr(self.app.state, "cloud_jobs", lambda: {})().values()
            if j.state in ("running", "needs_confirmation")
        ]
        if pushes or any("/cloud" in p for p in paths):
            return "A push to the cloud is still running. Try again when it is done."
        if paths:
            return "The app is still working on something. Try again in a moment."
        return None

    def _close_gate_and_wait(self) -> None:
        with self._cond:
            if self.state != "open":
                raise Refused("A restore is already running." if self.state == "restoring" else BROKEN)
            self.state = "restoring"
            deadline = time.monotonic() + WAIT_SECONDS
            while (why := self._busy()) and time.monotonic() < deadline:
                self._cond.wait(0.2)
            if why:
                self.state = "open"
                raise Refused(why)

    def _reopen_gate(self) -> None:
        with self._cond:
            if self.state == "restoring":
                self.state = "open"
            self._cond.notify_all()

    # ------------------------------------------------------------------------------------------- handles

    def _close_handles(self) -> None:
        cat = getattr(self.app.state, "catalog", None)
        self.app.state.catalog = None
        if cat is not None:
            cat.close()  # its pooled SQLite connections, then its own shared lock
        hold = getattr(self.app.state, "hold", None)
        if hold is not None:
            hold.release()
            self.app.state.hold = None

    def _hold_shared(self, lock: CatalogLock | None = None) -> None:
        """Back to normal: the serve lock (shared) and a catalog opened on the next request."""
        if lock is not None:
            lock.downgrade()
            self.app.state.hold = lock
        elif getattr(self.app.state, "had_hold", False):
            self.app.state.hold = CatalogLock(self.home)

    # ------------------------------------------------------------------------------------------- checks

    def check(self, src: Path | str) -> dict:
        """What a restore from `src` would do; nothing is changed."""
        src = Path(src)
        try:
            manifest = verify_backup(src)
        except BackupError as e:
            if "upgrade resink-catalog first" in str(e):
                raise Refused(
                    "This was made by a newer version of the app. Update the app first, then try again."
                ) from e
            raise Refused(f"This folder is not a complete backup, or it is damaged: {e}") from e
        size = (src / "catalog.db").stat().st_size + sum(e["size"] for e in manifest["files"])
        return {
            "created_at": manifest["created_at"],
            "data_sets": _tables_in(src / "catalog.db"),
            "files": len(manifest["files"]),
            "size_bytes": size,
            # made on another computer or for another folder: the cloud sign-in and the Claude connection are not in a
            # backup, so the person signs in and connects again (the screen says so after the restore)
            "elsewhere": not same_place(manifest["home"], self.home.resolve()),
        }

    def _space(self, size: int) -> None:
        free = shutil.disk_usage(self.home).free
        need = int(size * 1.1) + 50 * 1024 * 1024  # the backup is copied in; the current state is only moved aside
        if free < need:
            raise Refused(
                f"There is not enough free space on this disk: the restore needs about {need // 2**20} MB and "
                f"{free // 2**20} MB are free. The current state is kept as well, so nothing is lost."
            )

    # ------------------------------------------------------------------------------------------- restore

    def run(self, src: Path | str) -> dict:
        src = Path(src)
        self.check(src)  # quick answer before anything stops
        self._close_gate_and_wait()
        try:
            return self._restore(src)
        finally:
            self._reopen_gate()

    def _restore(self, src: Path) -> dict:
        self.app.state.had_hold = getattr(self.app.state, "hold", None) is not None
        self._close_handles()
        try:
            lock = CatalogLock(self.home, exclusive=True)
        except CatalogInUse:
            self._hold_shared()
            raise Refused(
                in_use_message(self.home) or "Another program has your data open. Close it, then try again."
            ) from None
        try:
            summary = self.check(src)  # again, now that nothing can change: the check on the screen may be old
            self._space(summary["size_bytes"])
            manifest = restore(src, self.home, replace=True, locked=True)
        except (Refused, BackupError) as e:
            self._hold_shared(lock)  # restore() put everything back, or never started
            raise e if isinstance(e, Refused) else Refused(f"The restore did not run: {e}") from e
        except BaseException:
            self._hold_shared(lock)
            raise
        aside = manifest.get("moved_aside")
        try:
            self._hold_shared(lock)
            self._open()
        except Exception:
            self._put_back(aside)
            raise Refused("The restored data could not be opened, so the state before it was put back.") from None
        return {"restored": summary, "moved_aside": self._aside_info(Path(aside)) if aside else None}

    def _open(self) -> None:
        cat = Catalog(self.home)
        try:
            cat.list_tables()
        except Exception:
            cat.close()
            raise
        self.app.state.catalog = cat

    def _put_back(self, aside: str | None) -> None:
        """The restored state did not open: move it aside too, and the state before back. This runs under the restore
        journal, so if the app stops half-way the next start finishes it (`recover` runs before any catalog opens)
        and never finds the data folder without a catalog. If it fails, the engine answers only "restart the app"."""
        try:
            self._close_handles()
            lock = CatalogLock(self.home, exclusive=True)
            if read_journal(self.home) is not None:
                raise RuntimeError("another restore journal is in the way")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            failed = self.home / f".restore-failed-{stamp}"  # the restored copy: kept, the backup itself is elsewhere
            stage = self.home / f".restore-putback-{stamp}"  # empty; the journal format names a staging directory
            failed.mkdir()
            stage.mkdir()
            out = [n for n in CATALOG_FILES if (self.home / n).exists()]
            back = [p.name for p in Path(aside).iterdir() if p.name != MANIFEST] if aside else []
            # Recorded as the moves that would lead from the state wanted to the one in place: undoing them, newest
            # first, moves the failed state out and then the state before back in. `rollback` undoes them now, and
            # `recover` does the same at the next start if this is cut off.
            moves = [[str(self.home / n), str(Path(aside) / n)] for n in back]
            moves += [[str(failed / n), str(self.home / n)] for n in out]
            journal = {"state": "swapping", "stage": str(stage), "replaced": str(failed), "moves": moves}
            write_journal(self.home, journal)
            rollback(self.home, journal)
            if aside and Path(aside).is_dir() and not (Path(aside) / "catalog.db").exists():
                shutil.rmtree(aside, ignore_errors=True)  # emptied: its state is back in place
            self._hold_shared(lock)
            self._open()
        except Exception:
            with self._cond:
                self.state = "broken"

    # ------------------------------------------------------------------------------------------- set aside

    def _aside_info(self, d: Path) -> dict:
        return {
            "name": d.name,
            "replaced_at": datetime.fromtimestamp(d.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "size_bytes": _size(d),
            "data_sets": _tables_in(d / "catalog.db"),
        }

    def asides(self) -> list[dict]:
        found = [d for d in self.home.glob(f"{ASIDE_PREFIX}*") if d.is_dir() and (d / "catalog.db").exists()]
        return sorted((self._aside_info(d) for d in found), key=lambda a: a["replaced_at"], reverse=True)

    def _aside(self, name: str) -> Path:
        d = self.home / name
        if not name.startswith(ASIDE_PREFIX) or "/" in name or "\\" in name or not d.is_dir():
            raise Refused("This earlier state does not exist any more.")
        return d

    def go_back(self, name: str) -> dict:
        """Restore a state that was moved aside, through the same path: it gets a manifest first."""
        d = self._aside(name)
        db = d / "catalog.db"
        try:
            with contextlib.closing(sqlite3.connect(db)) as c:
                # A state set aside after a crash can keep its last changes in the write-ahead log; restore copies
                # catalog.db only, so the log is written into it first.
                busy = c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                row = c.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.Error as e:
            raise Refused(f"This earlier state cannot be read: {e}.") from e
        wal = d / "catalog.db-wal"
        if busy or (wal.exists() and wal.stat().st_size > 0):
            raise Refused("The last changes of this earlier state could not be written into it, so it was not used.")
        try:
            version = int(row[0])  # its own version: the usual upgrade runs when it is opened
        except (TypeError, ValueError):
            raise Refused("This earlier state does not say which version of the app made it.") from None
        files = [
            {"path": f.relative_to(d).as_posix(), "size": f.stat().st_size, "sha256": _sha256(f)}
            for f in sorted((d / "warehouse").rglob("*"))
            if f.is_file() and not f.is_symlink()
        ]
        manifest = {
            "format": 1,
            "schema_version": version,
            "created_at": datetime.fromtimestamp(d.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "home": str(self.home.resolve()),
            "catalog_db_sha256": _sha256(d / "catalog.db"),
            "files": files,
        }
        (d / MANIFEST).write_text(json.dumps(manifest, indent=2))
        return self.run(d)

    def delete_aside(self, name: str) -> None:
        shutil.rmtree(self._aside(name))

    # ------------------------------------------------------------------------------------------- backup

    def backup(self, dest: Path | str, make: bool = False) -> dict:
        """A new folder inside the chosen one, named by the date, so a chosen folder is never required empty. A chosen
        folder that does not exist yet is made only with `make` (the screen says so first: FolderMissing)."""
        base = Path(dest)
        if base.exists() and not base.is_dir():
            raise Refused("This is a file, not a folder. Choose a folder.")
        if not base.exists():
            if not make:
                raise FolderMissing(f"The folder {base} does not exist yet.")
            try:
                base.mkdir(parents=True)
            except OSError as e:
                raise Refused(f"The folder {base} could not be made: {e.strerror or e}.") from e
        target = base / f"Resink Catalog backup {datetime.now():%Y-%m-%d %H.%M.%S}"
        try:
            manifest = backup(self.home, target)
        except BackupError as e:
            raise Refused(f"The backup was not made: {e}") from e
        last = {
            "at": manifest["created_at"],
            "folder": str(target),
            "files": len(manifest["files"]),
            "size_bytes": _size(target),
        }
        (self.home / LAST_BACKUP).write_text(json.dumps(last))
        return last

    def last_backup(self) -> dict | None:
        try:
            return json.loads((self.home / LAST_BACKUP).read_text())
        except (OSError, ValueError):
            return None


class RestoreGate:
    """The gate as plain ASGI middleware, so a request is counted until the last part of its answer has been sent:
    a streamed answer (a CSV download, an MCP answer over HTTP) still reads the catalog after its headers are out.
    MCP's listening stream (a GET that stays open while a client is connected) is not counted: it never reads the
    catalog, and counting it would make every restore wait 30 seconds and give up."""

    def __init__(self, app: Any, live: LiveRestore, prefixes: tuple[str, ...]):
        self.app = app
        self.live = live
        self.prefixes = prefixes

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path + "/").startswith(self.prefixes):
            await self.app(scope, receive, send)
            return
        if path.rstrip("/") == "/mcp" and scope.get("method") == "GET":
            await self.app(scope, receive, send)
            return
        rid = self.live.enter(path)
        if isinstance(rid, str):
            await JSONResponse({"detail": rid}, status_code=503, headers={"Retry-After": "2"})(scope, receive, send)
            return
        left = False

        def leave() -> None:
            nonlocal left
            if not left:
                left = True
                self.live.leave(rid)

        async def counted(message: dict) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                leave()  # the whole answer is out

        try:
            await self.app(scope, receive, counted)
        finally:
            leave()  # also when the answer failed or the client went away


class PathBody(BaseModel):
    path: str


class BackupBody(PathBody):
    make: bool = False  # make the folder when it does not exist yet (after the screen said so)


class FolderMissing(Exception):
    """The chosen backup folder does not exist yet: the screen asks before it is made (404)."""


def build_router(live: LiveRestore) -> APIRouter:
    r = APIRouter()

    def run(fn):
        try:
            return fn()
        except Refused as e:
            raise HTTPException(409, str(e)) from e
        except FolderMissing as e:
            raise HTTPException(404, str(e)) from e

    @r.get("/api/v1/backup")
    def backup_state() -> dict:
        return {"last": live.last_backup(), "set_aside": live.asides(), "home": str(live.home)}

    @r.post("/api/v1/backup")
    def make_backup(body: BackupBody) -> dict:
        return run(lambda: live.backup(body.path, body.make))

    @r.get("/api/v1/restore/state")
    def restore_state() -> dict:
        return {"state": live.state}

    @r.post("/api/v1/restore/check")
    def check(body: PathBody) -> dict:
        return run(lambda: live.check(body.path))

    @r.post("/api/v1/restore")
    def do_restore(body: PathBody) -> dict:
        return run(lambda: live.run(body.path))

    @r.post("/api/v1/restore/set-aside/{name}")
    def go_back(name: str) -> dict:
        return run(lambda: live.go_back(name))

    @r.delete("/api/v1/restore/set-aside/{name}")
    def delete(name: str) -> dict:
        run(lambda: live.delete_aside(name))
        return {"set_aside": live.asides()}

    return r
