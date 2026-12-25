"""A file that replaces its data set and no longer has one of its columns waits and asks; the data set stays as it is
until the answer. A column that held values keeps its type, also when it is empty now. All data is made up here."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from xlsx_book import Book, rows

from resink_catalog import Catalog
from resink_catalog.cli import WAITING, main

A = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,2.00\n103,2,3.00\n"
NO_AMOUNT = "order_id,customer_id\n101,1\n102,1\n103,2\n"
BAD = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,abc\n103,2,3.00\n"


def shop(tmp_path: Path, catalog: Catalog) -> tuple[Path, int]:
    root = tmp_path / "shop"
    root.mkdir()
    (root / "customers.csv").write_text("customer_id,name\n1,North\n2,South\n")
    (root / "orders.csv").write_text(A)
    catalog.add_folder(root)
    catalog.import_folder(root)
    sid = next(s["id"] for s in catalog.sources() if s["path"].endswith("orders.csv"))
    return root, sid


def total(catalog: Catalog, table: str = "shop.orders") -> list:
    return catalog.query_json(f"select count(*), sum(amount_usd) from {table}")["rows"][0]


def test_a_replacement_without_a_column_waits_and_the_data_set_stays(tmp_path, catalog):
    root, sid = shop(tmp_path, catalog)
    (root / "orders.csv").write_text(NO_AMOUNT)
    r = catalog.import_source(sid)
    assert r.outcome == "waiting"
    assert r.question["text"] == "orders.csv no longer has the column amount_usd, which shop.orders has."
    assert [c["label"] for c in r.question["choices"]] == [
        "Keep the data set as it is",
        "Import it; amount_usd will be empty for these rows",
    ]
    assert r.question["recommended"] is None
    assert total(catalog) == [3, "6.00"]  # the good table stays until the answer
    [k] = catalog.answer(sid, "keep")
    assert k.outcome == "kept" and "shop.orders is kept as it was" in k.notes[0]
    assert total(catalog) == [3, "6.00"]
    assert catalog.import_source(sid).outcome == "unchanged"  # the answer holds for this content


def test_the_answer_holds_for_that_content_only(tmp_path, catalog):
    root, sid = shop(tmp_path, catalog)
    (root / "orders.csv").write_text(NO_AMOUNT)
    catalog.import_source(sid)
    [r] = catalog.answer(sid, "empty")
    assert r.outcome == "updated"
    assert r.notes == ["The column amount_usd of shop.orders is not in orders.csv: empty for its rows, as you answered"]
    assert total(catalog) == [3, None]
    (root / "orders.csv").write_text(A)
    assert catalog.import_source(sid).outcome == "updated"
    (root / "orders.csv").write_text(NO_AMOUNT + "104,2\n")  # other content: asked again
    assert catalog.import_source(sid).outcome == "waiting"
    assert total(catalog) == [3, "6.00"]


def test_missing_column_then_abc_then_the_good_file_again(tmp_path, catalog):
    """The chain of the acceptance check: the column emptied by an answer keeps its type, so "abc" cannot make it
    text, and the good file goes in again."""
    root, sid = shop(tmp_path, catalog)
    (root / "orders.csv").write_text(NO_AMOUNT)
    catalog.import_source(sid)
    catalog.answer(sid, "empty")
    (root / "orders.csv").write_text(BAD)
    r = catalog.import_source(sid)
    assert r.outcome == "error"
    types = catalog.query_json("select * from shop.orders")["types"]
    assert types == ["long", "long", "decimal(18,2)"]  # still an amount
    (root / "orders.csv").write_text(A)
    assert catalog.import_source(sid).outcome == "updated"
    assert total(catalog) == [3, "6.00"]


def test_an_empty_column_that_never_had_a_value_still_takes_the_first_values_type(tmp_path, catalog):
    root = tmp_path / "exports"
    root.mkdir()
    (root / "orders_2026-08.csv").write_text("id,day,cancelled\n1,2026-08-01,\n2,2026-08-02,\n")
    (root / "orders_2026-09.csv").write_text("id,day,cancelled\n3,2026-09-01,2026-09-03\n4,2026-09-02,\n")
    catalog.add_folder(root)
    results = catalog.import_folder(root)
    assert all(r.outcome in ("created", "updated") for r in results), [(r.outcome, r.error) for r in results]
    got = catalog.query_json("select * from exports.orders")
    assert dict(zip(got["columns"], got["types"], strict=True))["cancelled"] == "date"


def test_a_month_of_an_export_without_a_column_is_appended_with_the_note_in_its_result(tmp_path, catalog):
    root = tmp_path / "exports"
    root.mkdir()
    head = "order,shop,amount,channel\n"
    (root / "sales_2026-08.csv").write_text(head + "a1,Main,1.50,web\na2,Main,2.50,shop\n")
    (root / "sales_2026-09.csv").write_text(head + "b1,Main,3.50,web\nb2,Park,4.50,web\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    (root / "sales_2026-10.csv").write_text("order,shop,amount\nc1,Main,5.50\nc2,Park,6.50\n")
    catalog.add_folder(root)
    [r] = catalog.import_folder(root)
    assert r.outcome == "updated"
    assert "column channel of exports.sales is not in sales_2026-10.csv: its rows have it empty" in r.notes
    assert catalog.query_json("select count(*) from exports.sales")["rows"] == [[6]]


def test_an_excel_sheet_that_replaces_its_table_without_a_column_waits(tmp_path, catalog):
    root = tmp_path / "books"
    path = Book().sheet("Orders", rows([["order", "amount"], ["o1", 1.5], ["o2", 2.5]])).write(root / "orders.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    Book().sheet("Orders", rows([["order"], ["o1"], ["o2"], ["o3"]])).write(path)
    [s] = catalog.sources()
    r = catalog.import_source(s["id"])
    assert r.outcome == "waiting" and r.question["kind"] == "lost_columns"
    assert r.question["text"] == "orders.xlsx#Orders no longer has the column amount, which orders.orders has."
    assert catalog.query_json("select count(*) from orders.orders")["rows"] == [[2]]


def test_a_sqlite_table_that_lost_a_column_waits(tmp_path, catalog):
    db = tmp_path / "shop.sqlite"
    with sqlite3.connect(db) as c:
        c.executescript("create table orders (id integer, amount real); insert into orders values (1, 1.5), (2, 2.5);")
    catalog.import_database(db)
    with sqlite3.connect(db) as c:
        c.executescript("drop table orders; create table orders (id integer); insert into orders values (1), (2), (3);")
    [r] = catalog.import_database(db)
    assert r.outcome == "waiting"
    assert r.question["text"] == "shop.sqlite#orders no longer has the column amount, which shop.orders has."
    assert catalog.query_json("select count(*), sum(amount) from shop.orders")["rows"] == [[2, 4.0]]


def test_a_parquet_file_without_a_column_waits(tmp_path, catalog):
    root = tmp_path / "pq"
    root.mkdir()
    pq.write_table(pa.table({"id": [1, 2], "amount": [1.5, 2.5]}), root / "orders.parquet")
    catalog.add_folder(root)
    catalog.import_folder(root)
    pq.write_table(pa.table({"id": [1, 2, 3]}), root / "orders.parquet")
    [s] = catalog.sources()
    r = catalog.import_source(s["id"])
    assert r.outcome == "waiting" and r.question["kind"] == "lost_columns"
    assert catalog.query_json("select count(*) from pq.orders")["rows"] == [[2]]


@pytest.mark.parametrize("choice", ["keep", "empty"])
def test_the_command_line_asks_and_takes_either_answer(tmp_path, capsys, choice):
    home = str(tmp_path / "h")
    f = tmp_path / "orders.csv"
    f.write_text(A)
    assert main(["import", str(f), "--home", home]) == 0
    f.write_text(NO_AMOUNT)
    capsys.readouterr()
    assert main(["import", str(f), "--home", home]) == WAITING
    out = capsys.readouterr().out
    assert "orders.csv no longer has the column amount_usd, which main.orders has." in out
    assert f"resink-catalog answer {f} keep" in out or "keep" in out
    assert main(["answer", str(f), choice, "--home", home]) == 0
    rows = Catalog(Path(home)).query_json("select sum(amount_usd) from main.orders")["rows"]
    assert rows == ([["6.00"]] if choice == "keep" else [[None]])


def test_a_data_set_whose_file_had_only_column_names_takes_the_next_files_values(tmp_path, catalog):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "orders.csv").write_text("order_id,customer_id,amount_usd\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    sid = catalog.sources()[0]["id"]
    (root / "orders.csv").write_text(A)
    r = catalog.import_source(sid)
    assert r.outcome == "updated", r.error
    assert total(catalog) == [3, "6.00"]
