"""Entry point of the packaged engine (a PyInstaller folder inside the desktop app).

It is the `resink-catalog` command line, unchanged, plus `desktop-selfcheck`: it imports DuckDB, PyArrow and
PyIceberg from the package and does a small round trip with each, so a broken package (a missing native library,
hidden import or data file) is found without the window. The app starts the engine with
`serve --port 0 --no-browser --exit-with-parent`.
"""

from __future__ import annotations

import os
import sys


def selfcheck() -> int:
    import tempfile
    import time

    t0 = time.perf_counter()
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq
    import pyiceberg
    import zstandard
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
    # the C backend: the cffi one is left out of the package (desktop/engine/engine.spec)
    assert zstandard.backend == "cext", zstandard.backend
    assert zstandard.decompress(zstandard.compress(b"x" * 100)) == b"x" * 100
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

    return cli_main(argv)


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.exit(main())
