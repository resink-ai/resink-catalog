"""What an import says when a value does not fit, when a file cannot be read, and when a data set has no rows.
All data is made up here."""

from __future__ import annotations

from pathlib import Path

from resink_catalog import Catalog

A = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,2.00\n103,2,3.00\n"
BAD = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,abc\n103,2,3.00\n"


def shop(tmp_path: Path, catalog: Catalog, orders: str = A) -> tuple[Path, int]:
    root = tmp_path / "shop"
    root.mkdir()
    (root / "orders.csv").write_text(orders)
    catalog.add_folder(root)
    catalog.import_folder(root)
    sid = next(s["id"] for s in catalog.sources() if s["path"].endswith("orders.csv"))
    return root, sid


def test_a_value_that_does_not_fit_names_the_line_and_keeps_the_data_set(tmp_path, catalog):
    root, sid = shop(tmp_path, catalog)
    (root / "orders.csv").write_text(BAD)
    r = catalog.import_source(sid)
    assert r.outcome == "error"
    assert r.error == (
        'orders.csv, line 3: "abc" is not an amount (amount_usd). shop.orders is kept as it was. '
        "Correct the file and import again."
    )
    assert catalog.query_json("select count(*), sum(amount_usd) from shop.orders")["rows"][0] == [3, "6.00"]


def test_no_error_advises_deleting_a_data_set():
    words = (Path(__file__).parent.parent / "src" / "resink_catalog").glob("*.py")
    for f in words:
        text = f.read_text(encoding="utf-8")
        assert "drop the table and import" not in text, f.name
        assert "delete the table and import" not in text, f.name


def test_an_unreadable_file_says_so_and_keeps_the_engine_words_under_details(tmp_path, catalog):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "orders.csv").write_bytes(bytes(range(256)) * 40)  # no text at all
    catalog.add_folder(root)
    [r] = catalog.import_folder(root)
    assert r.outcome == "error"
    head, _, details = r.error.partition("\nDetails: ")
    assert head == "orders.csv could not be read as a CSV file."
    assert details  # the engine's own words, for a question to support


def test_a_query_says_which_data_sets_have_no_rows_at_all(tmp_path, catalog):
    shop(tmp_path, catalog, "order_id,customer_id,amount_usd\n")
    empty = catalog.query_json("select * from shop.orders", with_empty=True)
    assert empty["rows"] == [] and empty["empty_tables"] == ["shop.orders"]
    root, sid = tmp_path / "shop", catalog.sources()[0]["id"]
    (root / "orders.csv").write_text(A)
    r = catalog.import_source(sid)
    assert r.outcome == "updated", r.error  # written in the second it was imported: its content counts
    miss = catalog.query_json("select * from shop.orders where order_id = 999", with_empty=True)
    assert miss["rows"] == [] and miss["empty_tables"] == []
