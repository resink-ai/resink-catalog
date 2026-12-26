"""The sample that comes with the app: it works offline, makes its own data set folder, follows the three steps and
is removed without touching the person's own data. The sample files are made up."""

from __future__ import annotations

import shutil
from pathlib import Path

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog, sample
from resink_catalog.app import create_app

TOTAL = "select count(*), sum(amount_usd) from sample_orders.orders"
BY_CUSTOMER = (
    "select c.name, sum(o.amount_usd) from sample_orders.orders o join sample_orders.customers c using (customer_id) "
    "group by c.name order by c.name"
)


def rows(catalog: Catalog, sql: str, as_of=None) -> list:
    return catalog.query_json(sql, as_of=as_of)["rows"]


def test_the_three_steps_and_remove(catalog: Catalog):
    s = sample.add(catalog)
    assert (s["namespace"], s["name"], s["tables"]) == (
        "sample_orders",
        "Sample orders",
        ["sample_orders.customers", "sample_orders.orders"],
    )
    assert rows(catalog, TOTAL) == [[3, "6.00"]]
    assert rows(catalog, BY_CUSTOMER) == [["North", "3.00"], ["South", "3.00"]]
    assert all(t.get("about") == sample.ABOUT for t in catalog.list_tables())  # Claude reads that it is sample data
    assert catalog.table_info("sample_orders.orders")["about"] == sample.ABOUT
    assert not [s for s in catalog.sources() if s["status"] != "imported"]  # nothing needs attention

    r = sample.load_next(catalog)
    assert r.outcome == "updated"
    assert rows(catalog, TOTAL) == [[4, "10.00"]]
    assert rows(catalog, BY_CUSTOMER) == [["North", "3.00"], ["South", "7.00"]]
    versions = catalog.table_info("sample_orders.orders")["snapshots"]
    assert [(v["operation"], v["deleted_records"], v["total_records"]) for v in versions] == [
        ("append", 0, 3),
        ("overwrite", 3, 4),
    ]
    assert rows(catalog, TOTAL, {"sample_orders.orders": versions[0]["snapshot_id"]}) == [[3, "6.00"]]

    gone = sample.remove(catalog)
    assert gone == {"removed": ["sample_orders.customers", "sample_orders.orders"], "kept": [], "name": "Sample orders"}
    assert catalog.list_tables() == [] and catalog.sources() == [] and catalog.roots() == []
    assert not sample.folder_of(catalog.home).joinpath("sample_orders").exists()
    assert sample.state(catalog) == {"present": False}


def test_a_folder_sample_orders_of_ones_own_is_not_touched(catalog: Catalog):
    catalog.write_table("sample_orders.mine", pa.table({"id": [1]}))
    s = sample.add(catalog)
    assert (s["namespace"], s["name"]) == ("sample_orders_2", "Sample orders 2")
    sample.remove(catalog)
    assert [t["name"] for t in catalog.list_tables()] == ["sample_orders.mine"]


def test_remove_keeps_a_data_set_the_person_put_into_the_sample_folder_and_their_queries(catalog: Catalog):
    sample.add(catalog)
    catalog.write_table("sample_orders.notes", pa.table({"id": [1]}))
    gone = sample.remove(catalog)
    assert gone["kept"] == ["sample_orders.notes"]
    assert [t["name"] for t in catalog.list_tables()] == ["sample_orders.notes"]


def test_the_http_api_offers_the_sample(home):
    c = TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t0k"})
    assert c.get("/api/v1/sample").json() == {"present": False}
    assert c.post("/api/v1/sample/next").status_code == 409
    assert c.post("/api/v1/sample").json()["name"] == "Sample orders"
    assert c.post("/api/v1/sample/next").json()[0]["outcome"] == "updated"
    assert c.delete("/api/v1/sample").json()["kept"] == []


def test_remove_deletes_only_the_tables_the_sample_made(catalog: Catalog):
    sample.add(catalog)
    catalog.rename_table("sample_orders.orders", "sample_orders.my_orders")  # renamed by the person: theirs now
    catalog.write_table("sample_orders.orders", pa.table({"id": [7]}))  # and a table of their own under the old name
    gone = sample.remove(catalog)
    assert gone["removed"] == ["sample_orders.customers"]
    assert gone["kept"] == ["sample_orders.my_orders", "sample_orders.orders"]
    assert rows(catalog, "select id from sample_orders.orders") == [[7]]


def test_remove_deletes_files_only_inside_the_samples_folder(catalog: Catalog, tmp_path):
    sample.add(catalog)
    outside = tmp_path / "mine"
    outside.mkdir()
    (outside / "keep.csv").write_text("a\n1\n")
    st = sample._read(catalog)
    sample._write(catalog, {**st, "folder": "../" * 8 + str(outside).lstrip("/")})  # a stored path gone wrong
    sample.remove(catalog)
    assert (outside / "keep.csv").exists()


def test_the_sample_survives_a_backup_and_a_restore(catalog: Catalog, home, tmp_path):
    from resink_catalog.backup import backup, restore

    sample.add(catalog)
    sample.load_next(catalog)
    first = catalog.table_info("sample_orders.orders")["snapshots"][0]["snapshot_id"]
    backup(home, tmp_path / "backup")
    shutil.rmtree(sample.folder_of(home))  # a backup holds catalog.db and the warehouse, not the sample's files
    catalog.close()
    restore(tmp_path / "backup", home, replace=True)
    again = Catalog(home)
    st = sample.state(again)
    assert st["present"] and st["next_loaded"] and (Path(st["folder"]) / "orders.csv").exists()
    assert rows(again, TOTAL) == [[4, "10.00"]]
    assert rows(again, TOTAL, {"sample_orders.orders": first}) == [[3, "6.00"]]
    assert not [s for s in again.sources() if s["status"] != "imported"]  # its files are not "changed"
    from resink_catalog.insight import modified_since_import

    assert not any(modified_since_import(s) for s in again.sources())
    assert sample.remove(again)["removed"] == ["sample_orders.customers", "sample_orders.orders"]


def test_the_sample_survives_a_restore_into_another_folder(catalog: Catalog, home, tmp_path):
    pytest.importorskip("resink_catalog.relocate")  # restore into another place (#90)
    from resink_catalog.backup import backup, restore

    sample.add(catalog)
    sample.load_next(catalog)
    first = catalog.table_info("sample_orders.orders")["snapshots"][0]["snapshot_id"]
    backup(home, tmp_path / "backup")
    other = tmp_path / "elsewhere" / "home"
    restore(tmp_path / "backup", other)
    there = Catalog(other)
    assert all(Path(r["path"]).is_relative_to(other) for r in there.roots())  # from the start: not the old home
    st = sample.state(there)
    assert Path(st["folder"]).is_relative_to(other)
    assert rows(there, TOTAL, {"sample_orders.orders": first}) == [[3, "6.00"]]
    assert [s["path"] for s in there.sources()] == sorted(
        str(Path(st["folder"]) / n) for n in ("customers.csv", "orders.csv")
    )
    assert sample.remove(there)["removed"] == ["sample_orders.customers", "sample_orders.orders"]
    assert sample.state(catalog)["present"]  # the original is not touched
