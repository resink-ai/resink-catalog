"""`serve --exit-with-parent`: stop when the program that started the catalog goes away.

The parent (the desktop app) starts `serve` with stdin a pipe and keeps its end open for its whole life. When the
parent quits, crashes or is killed, the operating system closes that end and we read end of file. Linux, macOS and
Windows have no common "exit with your parent" mechanism; an open pipe behaves the same on all three.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable

HARD_STOP_SECONDS = 5.0  # after asking the server to stop, leave for sure this much later


def wait_for_stdin_close() -> None:
    """Return once stdin is closed by the other side (or is not open at all)."""
    try:
        fd = sys.stdin.fileno() if sys.stdin is not None else 0
    except (OSError, ValueError):
        return
    if os.name == "nt" and _is_pipe_windows(fd):  # pragma: no cover - exercised on the Windows runners
        _poll_pipe_windows(fd)
        return
    # os.read, not sys.stdin: a thread blocked inside the buffered reader holds its lock, and the interpreter's
    # shutdown would then fail with "could not acquire lock for <stdin>".
    try:
        while os.read(fd, 65536):
            pass
    except OSError:
        pass


def _is_pipe_windows(fd: int) -> bool:  # pragma: no cover - Windows only
    import ctypes
    import msvcrt

    file_type_pipe = 3
    try:
        return ctypes.windll.kernel32.GetFileType(msvcrt.get_osfhandle(fd)) == file_type_pipe
    except OSError:
        return False


def _poll_pipe_windows(fd: int) -> None:  # pragma: no cover - Windows only
    # A thread blocked in ReadFile on a synchronous pipe stalls every other call on that handle (GetFileType,
    # isatty, ...), and the server then never finishes starting. Poll instead: PeekNamedPipe fails once the
    # parent's end is closed.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
    avail = wintypes.DWORD()
    peek = ctypes.windll.kernel32.PeekNamedPipe
    while peek(handle, None, 0, None, ctypes.byref(avail), None):
        time.sleep(0.25)


def watch_parent(stop: Callable[[], None], hard_stop_seconds: float = HARD_STOP_SECONDS) -> threading.Thread:
    """In a background thread: wait until stdin closes, then call `stop` (a graceful stop) and, should the process
    still be running `hard_stop_seconds` later, leave with exit code 0."""

    def run() -> None:
        wait_for_stdin_close()
        timer = threading.Timer(hard_stop_seconds, lambda: os._exit(0))
        timer.daemon = True
        timer.start()
        try:
            stop()
        finally:
            # A parent that was killed took the other end of our stderr with it: writing may fail, so it comes last.
            try:
                print(
                    "stdin closed: the program that started the catalog is gone; stopping", file=sys.stderr, flush=True
                )
            except Exception:
                pass

    t = threading.Thread(target=run, name="exit-with-parent", daemon=True)
    t.start()
    return t
