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


def _watch_stdin() -> None:
    try:
        while sys.stdin.buffer.read(65536):
            pass
    except Exception:
        pass
    # the shell is gone: stop gracefully, then for sure
    threading.Timer(5.0, lambda: os._exit(0)).start()
    if os.name == "posix":
        import signal

        os.kill(os.getpid(), signal.SIGTERM)
    else:  # Windows: no SIGTERM to self; the OS releases the catalog lock when the process ends
        os._exit(0)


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

    t_import = time.perf_counter() - t0
    with tempfile.TemporaryDirectory() as d:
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
    if argv[:1] == ["serve"] and os.environ.get("RESINK_DESKTOP_STDIN_WATCH") == "1":
        threading.Thread(target=_watch_stdin, name="stdin-watch", daemon=True).start()
    from resink_catalog.cli import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.exit(main())
