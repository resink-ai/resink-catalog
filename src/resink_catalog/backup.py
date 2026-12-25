"""Consistent backup and restore (design section 5).

`backup` takes the catalog's write lock (a SQLite `BEGIN IMMEDIATE`, so imports, REST commits and snapshot expiry
wait), copies `catalog.db` with SQLite's online backup API, then copies exactly the warehouse files the catalog
references: metadata files, manifest lists, manifests and data files of every snapshot. Files nobody references (the
leftovers of an interrupted import) are not copied. The access token and any credentials are never included.

`restore` validates the manifest (relative paths under `warehouse/` only, no symlinks), checks every file against its
checksum while staging a full copy inside the home directory, then swaps the staged files in with renames and moves
the old ones aside. A backup made in another place (another folder, user name or drive, or another kind of computer)
has the locations its Iceberg files record rewritten in the staged copy (relocate.py); the backup itself is only read.
The staged copy is opened and every snapshot of every table counted before the swap, and again after it, before the
old state is let go: a difference puts the old state back. It holds the catalog's exclusive lock (so it refuses
while a server or any other process has the catalog open), and any failure during the swap or the final checks
renames everything back.
"""

from __future__ import annotations

import gc
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

from .ai_activity import in_use_message
from .catalog import Catalog
from .home import SCHEMA_VERSION
from .lock import OPEN_ELSEWHERE, CatalogInUse, CatalogLock
from .relocate import Move, Moves, RelocateError, plan_move, recorded_forms, relocate, staged_counts, table_counts
from .restore_journal import (
    JOURNAL,
    cleanup,
    durable_rename,
    fsync_dir,
    fsync_tree,
    holders,
    recover,
    rollback,
    write_journal,
)

BACKUP_FORMAT = 1
MANIFEST = "manifest.json"
LOCK_WAIT_SECONDS = 60


class BackupError(Exception):
    """A backup or restore that cannot proceed; the message says what to do."""


_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def _local_path(uri: str, *, windows: bool | None = None) -> Path:
    """The local path of a stored location: a `file:` URI (`file:///C:/x` or `file:///home/x`) or a plain path
    (`C:\\x` on Windows, where PyIceberg's warehouse is one). The drive form is only read as a drive on Windows; on
    POSIX `file:///C:/x` is the absolute path `/C:/x`."""
    windows = os.name == "nt" if windows is None else windows
    if windows and _DRIVE.match(uri):  # `C:\x`: urlparse would take `C` for a scheme
        return Path(uri)
    parsed = urlparse(uri)
    if parsed.scheme not in ("", "file"):
        raise BackupError(f"cannot back up {uri}: only local files are supported")
    path = unquote(parsed.path)
    if windows and re.match(r"^/[A-Za-z]:[\\/]", path):  # file:///C:/x -> C:/x
        path = path[1:]
    return Path(path)


def _encoded_folder(uri: str) -> str | None:
    """Earlier versions gave PyIceberg a `file:` URI for every warehouse, and PyIceberg does not percent-decode one:
    a catalog in a folder whose name has a space or an accent got its tables written into a sibling folder named,
    say, `Jan%C3%A9%20Doe`. The name of that folder when `uri` is such a file, else None."""
    parsed = urlparse(uri)
    if parsed.scheme != "file" or unquote(parsed.path) == parsed.path or not Path(parsed.path).is_file():
        return None
    for raw, plain in zip(PurePosixPath(parsed.path).parts, PurePosixPath(unquote(parsed.path)).parts, strict=False):
        if raw != plain:
            return raw
    return None


def referenced_files(cat: Catalog) -> set[Path]:
    """Every file any snapshot of any table needs, as absolute paths (all must be under <home>/warehouse)."""
    files: set[Path] = set()
    for namespace in cat.iceberg.list_namespaces():
        for ident in cat.iceberg.list_tables(namespace):
            table = cat.iceberg.load_table(ident)
            uris = {table.metadata_location, *(m.metadata_file for m in table.metadata.metadata_log)}
            for snap in table.metadata.snapshots:
                uris.add(snap.manifest_list)
                for manifest in snap.manifests(table.io):
                    uris.add(manifest.manifest_path)
                    for entry in manifest.fetch_manifest_entry(table.io, discard_deleted=False):
                        uris.add(entry.data_file.file_path)
            for u in uris:
                folder = _encoded_folder(u)
                if folder is not None:
                    raise BackupError(
                        f"this catalog's tables are in the folder {folder!r} next to it (an earlier version "
                        "mishandled the space or accent in the folder name), so it cannot be backed up yet; "
                        "its data is complete and nothing was changed"
                    )
            files |= {_local_path(u) for u in uris}
    warehouse = (cat.home / "warehouse").resolve()
    for f in files:
        if warehouse not in f.resolve().parents:
            raise BackupError(f"{f} is outside {warehouse}; backup copies only the catalog's own warehouse")
    return files


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backup(home: Path | str, dest: Path | str) -> dict:
    """Copy the catalog at `home` into the new or empty directory `dest`. Returns the manifest."""
    home, dest = Path(home).resolve(), Path(dest).resolve()
    if dest.exists() and any(dest.iterdir()):
        raise BackupError(f"{dest} is not empty; choose a new directory")
    if dest == home or home in dest.parents:
        raise BackupError("the backup directory must be outside the catalog's own directory")
    cat = Catalog(home)  # shared lock: a restore cannot start while we copy
    dest.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(cat.db_path, timeout=LOCK_WAIT_SECONDS, isolation_level=None)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")  # the write lock: other writers wait until we roll back
        except sqlite3.OperationalError as e:
            raise BackupError(f"could not get the write lock within {LOCK_WAIT_SECONDS}s: {e}") from e
        with closing(sqlite3.connect(cat.db_path)) as src, closing(sqlite3.connect(dest / "catalog.db")) as out:
            src.backup(out)  # SQLite's online backup API, a consistent copy
        entries = []
        warehouse = home / "warehouse"
        for f in sorted(referenced_files(cat)):
            rel = f.resolve().relative_to(warehouse.resolve())
            target = dest / "warehouse" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not f.is_file():
                raise BackupError(f"the table file {rel.as_posix()} is missing from the data folder")
            shutil.copy2(f, target)
            entries.append({"path": f"warehouse/{rel.as_posix()}", "size": target.stat().st_size})
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)  # never leave a backup that looks complete
        raise
    finally:
        lock.rollback() if lock.in_transaction else None
        lock.close()
        cat.close()
    for e in entries:
        e["sha256"] = _sha256(dest / e["path"])
    manifest = {
        "format": BACKUP_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "home": str(home),
        "catalog_db_sha256": _sha256(dest / "catalog.db"),
        "files": entries,
    }
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=2))  # last: its presence marks a complete backup
    return manifest


def _safe_relpath(rel: object) -> PurePosixPath:
    """A manifest path must be a plain relative POSIX path of at least two parts under `warehouse/`."""
    if not isinstance(rel, str) or not rel or "\\" in rel or "\0" in rel or ":" in rel.split("/")[0]:
        raise BackupError(f"unsafe path in the backup manifest: {rel!r}")
    p = PurePosixPath(rel)
    if p.is_absolute() or len(p.parts) < 2 or p.parts[0] != "warehouse" or any(x in ("", ".", "..") for x in p.parts):
        raise BackupError(f"unsafe path in the backup manifest: {rel!r} (only files under warehouse/ are allowed)")
    return p


def verify_backup(src: Path | str) -> dict:
    """Check a backup directory: manifest present, paths safe and unique, every file there and matching its checksum.
    Nothing is read from outside the backup directory and symlinks are refused."""
    src = Path(src)
    root = src.resolve()
    try:
        manifest = json.loads((src / MANIFEST).read_text())
    except (OSError, ValueError) as e:
        raise BackupError(f"{src} is not a complete backup (no readable {MANIFEST}): {e}") from e
    if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
        raise BackupError(f"unknown backup format {manifest.get('format') if isinstance(manifest, dict) else None!r}")
    try:
        schema, home_rec, db_sha, files = (
            manifest["schema_version"],
            manifest["home"],
            manifest["catalog_db_sha256"],
            manifest["files"],
        )
        if not (isinstance(schema, int) and isinstance(home_rec, str) and isinstance(db_sha, str)):
            raise TypeError
        if not isinstance(files, list):
            raise TypeError
    except (KeyError, TypeError) as e:
        raise BackupError(f"the backup manifest is malformed ({type(e).__name__})") from e
    if schema > SCHEMA_VERSION:
        raise BackupError(f"backup has schema version {schema}; upgrade resink-catalog first")
    db = src / "catalog.db"
    if db.is_symlink() or not db.is_file() or _sha256(db) != db_sha:
        raise BackupError("catalog.db in the backup is missing or does not match its checksum")
    seen: set[str] = set()  # without regard to case: one place on Windows and on a Mac
    for e in files:
        if not isinstance(e, dict) or not isinstance(e.get("size"), int) or not isinstance(e.get("sha256"), str):
            raise BackupError(f"malformed file entry in the backup manifest: {e!r}")
        rel = _safe_relpath(e.get("path"))
        if rel.as_posix().lower() in seen:
            raise BackupError(f"{rel} is listed twice in the backup manifest")
        seen.add(rel.as_posix().lower())
        f = src / rel
        cur = src
        for part in rel.parts:  # no component of the path may be a symbolic link
            cur = cur / part
            if cur.is_symlink():
                raise BackupError(f"{rel} contains a symbolic link; backups made by this program contain none")
        if root not in f.resolve().parents:
            raise BackupError(f"{rel} resolves outside the backup directory")
        if not f.is_file():
            raise BackupError(f"backup is missing {rel}")
        if f.stat().st_size != e["size"] or _sha256(f) != e["sha256"]:
            raise BackupError(f"{rel} does not match its checksum; the backup is damaged")
    return manifest


def _held_by(path: Path) -> str:
    """Who has `path` (or a file under it) open, as far as Windows says: this app itself, or the programs by name."""
    files = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()][:500]
    found = holders(files)
    if not found:
        return "another program"
    names = sorted({"this app itself" if pid == os.getpid() else name for name, pid in found})
    return ", ".join(names)


def _rename(a: Path, b: Path) -> None:
    """The one place the swap renames (durably: both parent directories are fsynced); tests make it fail part-way."""
    durable_rename(a, b)


WINDOWS_MAX_PATH = 259  # MAX_PATH (260) less the terminating character


def _check_room(src: Path, home: Path, manifest: dict, stage_name: str, windows: bool | None = None) -> None:
    """Before anything is written: enough free space, and on Windows no path longer than Windows allows."""
    windows = os.name == "nt" if windows is None else windows
    need = (src / "catalog.db").stat().st_size + sum(e["size"] for e in manifest["files"])
    there = next(p for p in (home, *home.parents) if p.exists())  # the disk the data folder is (or will be) on
    free = shutil.disk_usage(there).free
    if free < need:
        raise BackupError(
            f"there is not enough free space: the restore needs about {need // 2**20 + 1} MB and "
            f"{free // 2**20} MB are free"
        )
    if windows and manifest["files"]:
        longest = max(len(str(home / stage_name / e["path"])) for e in manifest["files"])
        if longest > WINDOWS_MAX_PATH:
            raise BackupError(
                f"the data folder {home} is too deep for Windows: a restored file would have a path of {longest} "
                f"characters, and Windows allows {WINDOWS_MAX_PATH}. Choose a data folder with a shorter path"
            )


def _stage(src: Path, stage: Path, manifest: dict, home: Path | None = None) -> dict:
    """Copy and re-check everything into the existing, empty `stage` directory (inside home, so the final renames stay
    on one filesystem). A backup from another place is moved to `home` in the staged copy. Returns the rows of every
    snapshot of every table, read from the staged copy as it will be read in `home`."""
    home = stage.parent if home is None else home
    stage_root = stage.resolve()
    for e in manifest["files"]:
        rel = _safe_relpath(e["path"])
        target = stage / rel
        if stage_root / "warehouse" not in target.resolve().parents:
            raise BackupError(f"{rel} would be written outside the restore directory")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, target)
        if _sha256(target) != e["sha256"]:  # the backup changed between verify and copy
            raise BackupError(f"{rel} does not match its checksum; the backup is damaged")
    (stage / "warehouse").mkdir(exist_ok=True)
    shutil.copy2(src / "catalog.db", stage / "catalog.db")
    if (
        _sha256(stage / "catalog.db") != manifest["catalog_db_sha256"]
    ):  # before SQLite opens it, before it is swapped in
        raise BackupError("catalog.db does not match its checksum; the backup is damaged")
    with closing(sqlite3.connect(stage / "catalog.db")) as c:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("the restored catalog.db failed SQLite's integrity check")
        try:
            current = {r[0] for r in c.execute("SELECT metadata_location FROM iceberg_tables")}
        except sqlite3.OperationalError:
            current = set()  # a catalog without tables yet
    try:
        with closing(sqlite3.connect(stage / "catalog.db")) as c:
            previous = [r[0] for r in c.execute("SELECT previous_metadata_location FROM iceberg_tables") if r[0]]
    except sqlite3.OperationalError:
        previous = []
    # Every table's metadata file is in the backup: each location, relative to the warehouse it names, is listed.
    fold = (lambda x: x.lower()) if os.name == "nt" else (lambda x: x)
    where = Moves(tuple(Move(f, "") for f in recorded_forms(manifest["home"], sorted(current) + previous)))
    have = {fold(e["path"]) for e in manifest["files"]}
    listed = set()
    for u in current:
        rest = where.rest(u)
        if rest is None:
            raise BackupError(
                f"the tables in this backup are not in the data folder it records ({manifest['home']}); it cannot be "
                "restored here"
            )
        listed.add(fold("warehouse" + rest))
    missing = sorted(listed - have)
    if missing:
        raise BackupError(f"the backup does not contain {len(missing)} table metadata file(s), e.g. {missing[0]}")
    try:
        move = plan_move(manifest["home"], home, sorted(current) + previous)
        if move is not None:
            relocate(stage, move)  # only the staged copy is written
    except RelocateError as e:
        raise BackupError(str(e)) from e
    try:
        return staged_counts(stage, home)
    except BackupError:
        raise
    except Exception as e:
        raise BackupError(f"the restored copy does not open ({type(e).__name__}: {str(e)[:200]})") from e


def restore(src: Path | str, home: Path | str, replace: bool = False, locked: bool = False) -> dict:
    """Restore the backup `src` into `home`. Refuses a home that already has a catalog unless `replace` is set, in which
    case the old catalog.db (with its -wal/-shm/-journal files) and warehouse are moved into a new
    `.restore-replaced-*` directory, never deleted. Refuses while any process has the catalog open. All-or-nothing:
    on a failure the previous state is put back, and if the process is killed the restore journal lets the next start
    (see restore_journal.py) finish or undo it. The returned manifest has `moved_aside` (that directory or None)."""
    src, home = Path(src).resolve(), Path(home).resolve()
    manifest = verify_backup(src)
    home.mkdir(parents=True, exist_ok=True)
    if (home / "catalog.db").exists() and not replace:
        raise BackupError(f"{home} already has a catalog; pass --replace to move it aside and restore")
    try:
        lock = None if locked else CatalogLock(home, exclusive=True)  # `locked`: the caller holds it (live restore)
    except CatalogInUse:
        raise BackupError(
            in_use_message(home)
            or f"the catalog at {home} {OPEN_ELSEWHERE}. Close it (quit the app) and run restore again"
        ) from None
    try:
        recover(home)  # an earlier restore that was killed: undo or finish it first. If this raises, its journal stays.
        if (home / "catalog.db").exists() and not replace:
            raise BackupError(f"{home} already has a catalog; pass --replace to move it aside and restore")
        manifest = _swap_in(src, home, manifest)
    finally:
        if lock is not None:
            lock.release()
    return manifest


def _swap_in(src: Path, home: Path, manifest: dict) -> dict:
    """Stage, journal, swap, check, commit. Holds the exclusive lock (the caller's)."""
    sidecars = [home / f"catalog.db{x}" for x in ("-wal", "-shm", "-journal")]  # leftovers: nobody has it open
    existing = [p for p in (home / "catalog.db", *sidecars, home / "warehouse") if p.exists()]
    # exclusively created, never reused: mkdtemp fails rather than return a name that exists
    _check_room(src, home, manifest, ".restore-stage-" + "x" * 8)  # mkdtemp adds 8 characters
    stage = Path(tempfile.mkdtemp(prefix=".restore-stage-", dir=home))
    replaced = Path(tempfile.mkdtemp(prefix=".restore-replaced-", dir=home))
    journal: dict | None = None  # set once this invocation has written its journal
    try:
        counts = _stage(src, stage, manifest, home)  # nothing in `home` has changed yet
        fsync_tree(stage)  # the staged data is on disk before any journal says it may be swapped in
        fsync_dir(home)  # the staging and replaced directories exist durably
        moves = [[str(p), str(replaced / p.name)] for p in existing]
        moves += [[str(stage / name), str(home / name)] for name in ("warehouse", "catalog.db")]
        journal = {"format": 1, "state": "swapping", "stage": str(stage), "replaced": str(replaced), "moves": moves}
        write_journal(home, journal)  # durable BEFORE the first rename
        # Catalogs closed earlier can still sit in reference cycles, their SQLAlchemy engines with a pooled SQLite
        # connection to catalog.db. POSIX renames an open file; Windows refuses until the garbage is collected (the
        # installed app had five such engines before a restore). Collect it now, not when Python gets round to it.
        gc.collect()
        for a, b in moves:
            try:
                _rename(Path(a), Path(b))
            except PermissionError as e:  # Windows: another program has a file in it open
                raise BackupError(
                    f"{Path(a).name} could not be moved into place because {_held_by(Path(a))} has a file in it "
                    f"open ({e.strerror or e}); the earlier state is back. Try again in a moment"
                ) from e
        with closing(Catalog(home, lock=False)) as cat:  # we hold the exclusive lock ourselves
            missing = [str(f) for f in referenced_files(cat) if not f.is_file()]
            if missing:
                raise BackupError(
                    f"restored catalog references {len(missing)} missing file(s), for example {missing[0]}"
                )
            try:
                again = table_counts(cat.iceberg)
            except Exception as e:
                raise BackupError(
                    f"the restored data does not open ({type(e).__name__}); the earlier state is back"
                ) from e
        if again != counts:
            raise BackupError("the restored data does not read back as the backup holds it; the earlier state is back")
        committed = {**journal, "state": "committed"}
        # From here the outcome is uncertain: the marker may be on disk even if this call raises (for example when the
        # directory fsync after the replace fails). Drop our own record so the handler never undoes moves in-process;
        # the journal stays and the next start decides from what is on disk (`committed` completes, `swapping` undoes).
        journal = None
        _commit_marker(home, committed)  # the swap renames are durable (fsynced parents) before this marker is
        journal = committed
        had_old = any(replaced.iterdir())
        cleanup(home, journal, keep_replaced=had_old)
        manifest["moved_aside"] = str(replaced) if had_old else None
    except BaseException:
        if journal is not None and journal["state"] == "swapping":
            rollback(home, journal)  # durable; if it raises, the journal stays for the next start
        elif journal is None and not (home / JOURNAL).exists():  # failed while staging: nothing moved, no journal
            shutil.rmtree(stage, ignore_errors=True)
            try:
                replaced.rmdir()
            except OSError:
                pass
        raise
    return manifest


def _commit_marker(home: Path, journal: dict) -> None:
    """The last step of a restore; a test kills the process right before and after it."""
    write_journal(home, journal)
