"""Two requests at the same time (two previews in the web UI) each read their file with a DuckDB connection of
their own: DuckDB's module-level functions share one connection, which fails with "connection is busy"."""

import threading

import duckdb
import pytest

from resink_catalog import readers
from resink_catalog.readers import ReadError, read_csv_notes


def test_two_simultaneous_previews_both_read(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    rows = "".join(f'{i},"{i},234.50",2026-08-{1 + i % 28:02d}\n' for i in range(3000))
    for name in ("thousands_a.csv", "thousands_b.csv"):
        (d / name).write_text("id,amount,day\n" + rows)
    catalog.add_folder(d)
    ids = [s["id"] for s in catalog.sources()]
    start = threading.Barrier(len(ids))
    errors, done = [], []

    def preview(sid):
        start.wait()
        for _ in range(5):
            try:
                p = catalog.preview(sid)
                assert p["error"] is None, p["error"]
                done.append(sid)
            except Exception as e:  # noqa: BLE001 - every failure is the finding
                errors.append(repr(e))

    threads = [threading.Thread(target=preview, args=(i,)) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(done) == 10


def test_an_internal_error_is_not_called_an_unreadable_csv(tmp_path, monkeypatch):
    p = tmp_path / "f.csv"
    p.write_text("a,b\n1,2\n")

    class Busy(duckdb.Error):  # like ResourceInUseException, which not every DuckDB version has
        pass

    def busy(path, **options):
        raise Busy("connection is busy with another call")

    monkeypatch.setattr(readers, "_duck_csv", busy)
    with pytest.raises(ReadError) as e:
        read_csv_notes(p)
    assert "could not be read as a CSV" not in str(e.value) and "internal error, not a fault in the file" in str(
        e.value
    )
