"""The acceptance steps L2 to L4 with a small shop: its first export (A), the next one (B) and bad files. A value is
right or clearly flagged, never silently wrong. All data is made up here."""

from __future__ import annotations

from pathlib import Path

import pytest

from resink_catalog import Catalog
from resink_catalog.insight import InsightError, diff, modified_since_import, sample_at
from resink_catalog.query import QueryError

CUSTOMERS = "customer_id,name\n1,North\n2,South\n"
A = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,2.00\n103,2,3.00\n"
B = A + "104,2,4.00\n"
NO_AMOUNT = "order_id,customer_id\n101,1\n102,1\n103,2\n"
ABC = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,abc\n103,2,3.00\n"
HEADER_ONLY = "order_id,customer_id,amount_usd\n"

TOTAL = "select count(*), sum(amount_usd) from shop.orders"
BY_CUSTOMER = (
    "select c.name, sum(o.amount_usd) from shop.orders o join shop.customers c using (customer_id) "
    "group by c.name order by c.name"
)


@pytest.fixture
def shop(tmp_path: Path, catalog: Catalog):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "customers.csv").write_text(CUSTOMERS)
    (root / "orders.csv").write_text(A)
    catalog.add_folder(root)
    sid = next(s["id"] for s in catalog.sources() if s["path"].endswith("orders.csv"))
    return root, sid


def rows(catalog: Catalog, sql: str, as_of: dict | None = None) -> list:
    return catalog.query_json(sql, as_of=as_of)["rows"]


def write(root: Path, text: str) -> None:
    (root / "orders.csv").write_text(text)


def test_l2_preview_cancel_and_the_bad_files(shop, catalog):
    root, sid = shop
    p = catalog.preview(sid, column_types={"customer_id": "string"})  # a type changed in the panel, then Cancel
    assert p["into"]["exists"] is False and p["total_rows"] == 3
    assert not catalog.source(sid)["column_types"]
    catalog.import_folder(root)
    assert rows(catalog, TOTAL) == [[3, "6.00"]]

    write(root, NO_AMOUNT)  # waits, the good table stays
    r = catalog.import_source(sid)
    assert r.outcome == "waiting"
    assert r.question["text"] == "orders.csv no longer has the column amount_usd, which shop.orders has."
    assert rows(catalog, TOTAL) == [[3, "6.00"]]

    write(root, ABC)  # refused with the line and the value
    r = catalog.import_source(sid)
    assert r.outcome == "error" and r.error.startswith('orders.csv, line 3: "abc" is not an amount (amount_usd).')
    assert rows(catalog, TOTAL) == [[3, "6.00"]]

    (root / "orders.csv").write_bytes(bytes(range(256)) * 40)  # unreadable
    r = catalog.import_source(sid)
    assert r.outcome == "error" and r.error.startswith("orders.csv could not be read as a CSV file.")
    assert rows(catalog, TOTAL) == [[3, "6.00"]]

    write(root, A)  # back to the content the data set holds: "Already up to date", no new version, no error left
    r = catalog.import_source(sid)
    assert r.outcome == "unchanged"
    assert catalog.source(sid)["status"] == "imported" and not catalog.source(sid)["error"]
    assert len(catalog.table_info("shop.orders")["snapshots"]) == 1

    write(root, ABC)  # and when the folder is looked at before any import: nothing needs attention any more
    assert catalog.import_source(sid).outcome == "error"
    write(root, A)
    assert any("orders.csv" in str(x) for x in catalog.scan()["unchanged"])
    assert catalog.source(sid)["status"] == "imported" and not catalog.source(sid)["error"]
    assert len(catalog.table_info("shop.orders")["snapshots"]) == 1


def test_l2_the_chain_missing_column_then_abc_then_the_good_file(shop, catalog):
    root, sid = shop
    catalog.import_folder(root)
    write(root, NO_AMOUNT)
    assert catalog.import_source(sid).outcome == "waiting"
    assert catalog.answer(sid, "empty")[0].outcome == "updated"  # the person chose: amount_usd empty for these rows
    assert rows(catalog, TOTAL) == [[3, None]]
    write(root, ABC)  # the emptied column keeps its type: "abc" is refused, not taken as text
    r = catalog.import_source(sid)
    assert r.outcome == "error" and '"abc" is not an amount' in r.error
    write(root, A)  # and the good file goes in again
    assert catalog.import_source(sid).outcome == "updated"
    assert rows(catalog, TOTAL) == [[3, "6.00"]]
    assert [f["type"] for f in catalog.table_info("shop.orders")["schema"] if f["name"] == "amount_usd"] == [
        "decimal(18, 2)"
    ]


def test_l3_totals_joins_and_no_rows(shop, catalog, tmp_path):
    root, sid = shop
    catalog.import_folder(root)
    assert rows(catalog, TOTAL) == [[3, "6.00"]]
    assert rows(catalog, BY_CUSTOMER) == [["North", "3.00"], ["South", "3.00"]]
    miss = catalog.query_json("select * from shop.orders where order_id = 999", with_empty=True)
    assert miss["rows"] == [] and miss["empty_tables"] == []  # "No row matches."
    other = tmp_path / "empty"
    other.mkdir()
    (other / "orders.csv").write_text(HEADER_ONLY)
    catalog.add_folder(other)
    catalog.import_folder(other)
    empty = catalog.query_json("select * from empty.orders", with_empty=True)
    assert empty["rows"] == [] and empty["empty_tables"] == ["empty.orders"]  # "This data set has no rows. ..."


def test_l4_the_same_file_then_the_next_export_then_the_earlier_version(shop, catalog, home):
    root, sid = shop
    catalog.import_folder(root)
    write(root, A)  # the same content saved again: no new version, not "changed"
    assert not modified_since_import(catalog.source(sid))
    assert catalog.import_source(sid).outcome == "unchanged"
    assert len(catalog.table_info("shop.orders")["snapshots"]) == 1

    write(root, B)  # the replacement is shown first
    catalog.scan()  # marks it changed: "Import 1 file" of the folder replaces it
    [rep] = catalog.replacements(root=root)
    assert catalog.replacements(source_ids=[sid]) == [rep]  # and "Import again" of the file
    assert (rep["table"], rep["rows"]) == ("shop.orders", 3)
    assert catalog.import_source(sid).outcome == "updated"
    assert rows(catalog, TOTAL) == [[4, "10.00"]]
    assert rows(catalog, BY_CUSTOMER) == [["North", "3.00"], ["South", "7.00"]]

    versions = catalog.table_info("shop.orders")["snapshots"]  # one line per import: "Replaced: 3 rows, now 4"
    assert [(v["operation"], v["deleted_records"], v["total_records"]) for v in versions] == [
        ("append", 0, 3),
        ("overwrite", 3, 4),
    ]
    first = {"shop.orders": versions[0]["snapshot_id"]}
    assert rows(catalog, TOTAL, first) == [[3, "6.00"]]
    assert rows(catalog, TOTAL) == [[4, "10.00"]]  # the current data stays as it is

    t = catalog.iceberg.load_table(("shop", "orders"))
    [step] = {s.snapshot_id for s in t.metadata.snapshots} - {v["snapshot_id"] for v in versions}
    with pytest.raises(QueryError, match="not a version of shop.orders"):
        rows(catalog, TOTAL, {"shop.orders": step})  # also not for an AI tool, which queries the same way
    with pytest.raises(InsightError, match="not a version"):
        sample_at(catalog, "shop.orders", step)
    with pytest.raises(InsightError, match="not a version"):
        diff(catalog, "shop.orders", versions[0]["snapshot_id"], step)

    again = Catalog(home)  # the same after a restart
    assert rows(again, TOTAL, first) == [[3, "6.00"]]
