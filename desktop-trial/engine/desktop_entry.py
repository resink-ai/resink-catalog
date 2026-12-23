"""Entry point of the packaged engine (PyInstaller onedir, or a relocatable Python with the wheel installed).

It is `resink-catalog` (the product CLI, unchanged) plus two things the desktop shell needs and the product does not
have yet:

* `RESINK_DESKTOP_STDIN_WATCH=1` (set by the shell for `serve` only): the shell keeps our stdin open for its whole
  life. When stdin reaches end of file, because the shell quit, crashed or was killed with SIGKILL, the engine shuts
  down: gracefully first (SIGTERM, so uvicorn stops and `serve` releases the catalog lock in its `finally`), and hard
  after 5 seconds. This works the same on Linux, macOS and Windows, which have no common "die with your parent"
  mechanism. Not used for `mcp`, where stdin is the MCP transport.
* `desktop-selfcheck`: imports DuckDB, PyArrow and PyIceberg from the package and does a small round trip with each,
  so a broken bundle (a missing native library, hidden import or data file) is found without the UI.
"""

from __future__ import annotations

import os
import sys
import threading


def _wait_for_stdin_eof() -> None:
    if os.name == "nt":
        # A thread blocked in ReadFile on a synchronous pipe stalls every other call on that handle (isatty,
        # GetFileType), and the server then never finishes starting. Poll the pipe instead: PeekNamedPipe fails
        # with ERROR_BROKEN_PIPE once the shell's end is closed.
        import ctypes
        import msvcrt
        import time
        from ctypes import wintypes

        handle = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
        avail = wintypes.DWORD()
        peek = ctypes.windll.kernel32.PeekNamedPipe
        while peek(handle, None, 0, None, ctypes.byref(avail), None):
            time.sleep(0.25)
        return
    try:
        while sys.stdin.buffer.read(65536):
            pass
    except Exception:
        pass


def _watch_stdin() -> None:
    _wait_for_stdin_eof()
    # the shell is gone: stop gracefully (uvicorn handles the signal, `serve` releases the lock), then for sure
    threading.Timer(5.0, lambda: os._exit(0)).start()
    import signal

    if os.name == "posix":
        os.kill(os.getpid(), signal.SIGTERM)
    else:
        signal.raise_signal(signal.SIGINT)


def selfcheck() -> int:
    import tempfile
    import time

    t0 = time.perf_counter()
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq
    import pyiceberg
    from pyiceberg.catalog.sql import SqlCatalog

    import resink_catalog
    import resink_catalog.app  # noqa: F401 - the whole server: FastAPI, uvicorn, MCP (and through it cryptography)

    t_import = time.perf_counter() - t0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:  # Windows: SQLite may still hold c.db
        tbl = pa.table({"id": pa.array([1, 2, 3], pa.int64()), "name": ["a", "b", "c"]})
        pq.write_table(tbl, os.path.join(d, "x.parquet"))
        back = pq.read_table(os.path.join(d, "x.parquet"))
        assert back.num_rows == 3
        cat = SqlCatalog("t", uri=f"sqlite:///{d}/c.db", warehouse=f"file://{d}/wh")
        cat.create_namespace("ns")
        t = cat.create_table("ns.t", schema=tbl.schema)
        t.append(tbl)
        n = cat.load_table("ns.t").scan().to_arrow().num_rows
        assert n == 3, n
        con = duckdb.connect()
        con.register("t", back)
        s = con.execute("select sum(id) from t").fetchone()[0]
        assert s == 6, s
        con.close()
        cat.engine.dispose()
    print(
        f"ok resink_catalog {resink_catalog.__version__}, duckdb {duckdb.__version__}, pyarrow {pa.__version__}, "
        f"pyiceberg {pyiceberg.__version__}; imports took {t_import:.2f}s",
        flush=True,
    )
    return 0


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["desktop-selfcheck"]:
        return selfcheck()
    from resink_catalog.cli import main as cli_main

    if not (argv[:1] == ["serve"] and os.environ.get("RESINK_DESKTOP_STDIN_WATCH") == "1"):
        return cli_main(argv)
    threading.Thread(target=_watch_stdin, name="stdin-watch", daemon=True).start()
    # The watcher sits in a blocking read of stdin; a normal interpreter shutdown would then die with "could not
    # acquire lock for <stdin>". Leave with os._exit after the server returned (its `finally` has run by then).
    try:
        code = cli_main(argv)
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else (print(e.code, file=sys.stderr) or 1))
    except BaseException:
        import traceback

        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.exit(main())
