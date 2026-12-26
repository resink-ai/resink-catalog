"""The restore journal: a restore that is killed half-way is finished or undone the next time the catalog opens.

`restore` writes `<home>/.restore-journal.json` (atomically, flushed to disk) BEFORE it moves anything. It lists every
rename of the swap, in order: first the old files going into a fresh `.restore-replaced-*` directory, then the staged
files coming in. Its state is `swapping` until the restored catalog has passed its final check, then `committed`;
an undo ends with `rolled_back`.

`recover(home)` runs before any catalog initialisation (Catalog.__init__, `serve`, restore itself):
- `swapping`: undo. Every rename is reversed newest first; a rename is only reversed when its target exists and its
  source does not, so recovery can itself be killed and re-run.
- `rolled_back`: the old catalog is back (and durably so); only the staging directory and the journal are left to
  remove. Recovery of this state never moves a file: the old files are in place, and the journal's moves would be
  misread as forward moves.
- `committed`: the new catalog is in place; only the staging directory and the journal are left to remove.

Durability order (every step is fsynced before the next begins): staged files and directories, then the journal
`swapping`, then each rename together with BOTH of its parent directories, then the marker (`committed` or
`rolled_back`), then the removal of the staging directory, then the removal of the journal. A journal is removed only
after the recovery it describes has completed; if recovery fails it stays, so the next start retries.
On Windows a directory cannot be opened for fsync. Renames (the swap, its undo, the journal's own replace) are done
with MoveFileExW and MOVEFILE_WRITE_THROUGH, which returns once the move is on disk, so the order above holds for them.
What write-through does not cover is the creation of the staging directories and the removals in `cleanup`; their
directory fsyncs are skipped. A lost creation leaves recovery nothing to move (it only moves what exists), and a lost
removal leaves garbage behind: neither can make recovery act on a marker whose renames are missing.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .lock import recovery_guard

JOURNAL = ".restore-journal.json"


class RestoreRecoveryError(Exception):
    """The journal cannot be read or names paths outside the catalog directory; nothing was touched."""


def _hook(point: str) -> None:
    """Named points in recovery and rollback; tests replace this to kill the process at each of them."""


_POSIX = os.name == "posix"


def fsync_file(path: Path) -> None:
    """Flush a file's data to disk. Windows only flushes a handle that was opened for writing (`fsync` on a read-only
    one fails with EBADF), so it gets one. If that cannot be opened, the error is raised: not being able to flush a
    file is not evidence that it is already durable, and restore must stop rather than carry on without it."""
    flags = os.O_RDONLY if _POSIX else os.O_RDWR | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_dir(path: Path) -> None:
    """Make a directory's entries (creations, renames, removals) durable. A directory cannot be opened for fsync on
    Windows: skipped there (renames use write-through in `_move`), kept on POSIX."""
    if not _POSIX:
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_tree(path: Path) -> None:
    """fsync every file and every directory under `path`, and `path`'s own parent entry."""
    for root, _dirs, files in os.walk(path):
        for name in files:
            fsync_file(Path(root) / name)
        fsync_dir(Path(root))
    fsync_dir(Path(path).parent)


MOVEFILE_REPLACE_EXISTING = 0x1
MOVEFILE_WRITE_THROUGH = 0x8


IN_USE_WINERRORS = (5, 32)  # access denied, sharing violation: a virus scanner or the indexer has a file open
IN_USE_WAITS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 3.0)  # about 6 s in all, then the error stands


def _move_file_ex(src: str, dst: str, flags: int) -> None:
    """Windows `MoveFileExW`; with MOVEFILE_WRITE_THROUGH it returns only once the move has been flushed to disk.
    Files just written are often opened for a moment by a virus scanner, which makes the move fail with a sharing
    violation: it is tried again for a few seconds before the error is raised."""
    import ctypes
    import time

    for wait in (*IN_USE_WAITS, None):
        if ctypes.windll.kernel32.MoveFileExW(src, dst, flags):  # type: ignore[attr-defined]
            return
        err = ctypes.WinError()  # type: ignore[attr-defined]
        if wait is None or err.winerror not in IN_USE_WINERRORS:
            raise err
        time.sleep(wait)


def holders(paths: list[Path]) -> list[tuple[str, int]]:
    """Windows: the programs that have one of the files `paths` open, as (name, process id), from the Restart
    Manager. Empty elsewhere, and when Windows does not say."""
    if _POSIX or not paths:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class _Unique(ctypes.Structure):
            _fields_ = [("pid", wintypes.DWORD), ("start", wintypes.FILETIME)]

        class _Info(ctypes.Structure):
            _fields_ = [
                ("process", _Unique),
                ("app", wintypes.WCHAR * 256),
                ("service", wintypes.WCHAR * 64),
                ("kind", ctypes.c_int),
                ("status", wintypes.ULONG),
                ("session", wintypes.DWORD),
                ("restartable", wintypes.BOOL),
            ]

        rm = ctypes.WinDLL("rstrtmgr")
        session, key = wintypes.DWORD(), ctypes.create_unicode_buffer(33)
        if rm.RmStartSession(ctypes.byref(session), 0, key):
            return []
        try:
            names = (wintypes.LPCWSTR * len(paths))(*[str(p) for p in paths])
            if rm.RmRegisterResources(session, len(paths), names, 0, None, 0, None):
                return []
            needed, count, why = wintypes.UINT(), wintypes.UINT(0), wintypes.DWORD()
            rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(why))
            if rc not in (0, 234) or not needed.value:  # 234: ERROR_MORE_DATA, the list follows
                return []
            infos, count = (_Info * needed.value)(), wintypes.UINT(needed.value)
            if rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(why)):
                return []
            return [(infos[i].app, int(infos[i].process.pid)) for i in range(count.value)]
        finally:
            rm.RmEndSession(session)
    except Exception:  # only ever a better message: never a reason to fail
        return []


def _move(src: Path, dst: Path, replace: bool) -> None:
    """Rename `src` to `dst` and return only when that is on disk. POSIX: the rename, then both parent directories
    are fsynced (they may differ). Windows: a directory cannot be fsynced, so the move is done write-through instead,
    which makes the rename durable before it returns. `replace` allows an existing file at `dst` (not a directory)."""
    if _POSIX:
        (os.replace if replace else os.rename)(src, dst)
        fsync_dir(Path(dst).parent)
        if Path(src).parent != Path(dst).parent:
            fsync_dir(Path(src).parent)
    else:
        _move_file_ex(str(src), str(dst), MOVEFILE_WRITE_THROUGH | (MOVEFILE_REPLACE_EXISTING if replace else 0))


def durable_rename(src: Path, dst: Path) -> None:
    """A rename (it fails if `dst` exists) that is on disk when it returns."""
    _move(src, dst, replace=False)


def write_journal(home: Path, data: dict) -> None:
    tmp = home / (JOURNAL + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    _move(tmp, home / JOURNAL, replace=True)  # the rename itself is durable when this returns


def read_journal(home: Path) -> dict | None:
    try:
        return json.loads((home / JOURNAL).read_text())
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise RestoreRecoveryError(f"{home / JOURNAL} is unreadable ({e}); fix or remove it by hand") from e


def _inside(home: Path, p: str) -> Path:
    path = Path(p)
    if home.resolve() not in path.resolve().parents:
        raise RestoreRecoveryError(f"the restore journal names {p}, which is outside {home}")
    return path


def undo(moves: list[list[str]]) -> None:
    """Reverse the renames, newest first, each durably, skipping any that did not happen or were already reversed."""
    n = 0  # counts the renames actually reversed, for the hook names
    for src, dst in reversed(moves):
        s, d = Path(src), Path(dst)
        if os.path.lexists(d) and not os.path.lexists(s):
            n += 1
            _hook(f"undo-rename-{n}-before")
            durable_rename(d, s)
            _hook(f"undo-rename-{n}-after")


def cleanup(home: Path, journal: dict, keep_replaced: bool) -> None:
    """Remove the staging directory, then the (empty) replaced directory, then the journal, in that order."""
    shutil.rmtree(journal["stage"], ignore_errors=True)
    fsync_dir(home)
    _hook("cleanup-after-stage")
    replaced = Path(journal["replaced"])
    if not keep_replaced:
        try:
            replaced.rmdir()  # only when empty: the old catalog is never deleted
        except OSError:
            pass
        fsync_dir(home)
    _hook("journal-unlink-before")
    try:
        (home / JOURNAL).unlink()
    except FileNotFoundError:
        pass
    fsync_dir(home)


def rollback(home: Path, journal: dict) -> None:
    """Undo a `swapping` journal durably, record `rolled_back`, then clean up. If anything raises, the journal stays."""
    undo(journal["moves"])
    journal = {**journal, "state": "rolled_back"}
    _hook("rolled-back-marker-before")
    write_journal(home, journal)  # after the undo renames are durable; before anything is deleted
    _hook("rolled-back-marker-after")
    cleanup(home, journal, keep_replaced=False)


def recover(home: Path) -> str | None:
    """Finish or undo an interrupted restore. Returns "rolled back", "completed" or None (nothing to do).
    A failure leaves the journal exactly where it was."""
    home = Path(home)
    if not (home / JOURNAL).exists():
        return None
    with recovery_guard(home):  # several processes may start at once; one recovers, the others find it done
        journal = read_journal(home)
        if journal is None:
            return None
        for key in ("stage", "replaced"):
            _inside(home, journal[key])
        for src, dst in journal["moves"]:
            _inside(home, src)
            _inside(home, dst)
        if journal["state"] == "committed":
            cleanup(home, journal, keep_replaced=True)
            return "completed"
        if journal["state"] == "rolled_back":
            cleanup(home, journal, keep_replaced=False)  # cleanup only: never replay the moves
            return "rolled back"
        rollback(home, journal)
        return "rolled back"
