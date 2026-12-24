"""One workbook chosen or dropped on its own (`import FILE`, POST /api/v1/sources/import {file}): all of its sheets,
as adding a folder with only that file would, and never its neighbours. Every workbook is built in the test
(tests/xlsx_book.py); no real data."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from xlsx_book import Book, E, rows

from resink_catalog.app import create_app
from resink_catalog.catalog import Catalog
from resink_catalog.cli import WAITING, main

HEAD = ["order", "shop", "amount"]


def month(tag: str, n: int = 3) -> list[list]:
    return [HEAD] + [[f"{tag}{i}", "Main", 10.5 + i] for i in range(n)]


def orders_book(path: Path) -> Path:
    """Two sheets that import, one that waits (an Excel error in a number column), one hidden (left aside)."""
    return (
        Book()
        .sheet("Orders", rows(month("o")))
        .sheet("Items", rows([["order", "sku", "qty"], ["o0", "00412", 2], ["o1", "00418", 1]]))
        .sheet("Refunds", rows([["order", "amount"], ["o0", E("#REF!")], ["o1", 2.25]]))
        .sheet("Old", rows([["a"], [1]]), state="hidden")
        .write(path)
    )


def outcomes(results) -> dict[str, tuple[str, str]]:
    return {r.member: (r.table, r.outcome) for r in results}


def test_a_workbook_alone_imports_all_its_sheets_as_its_folder_would(tmp_path, catalog):
    path = orders_book(tmp_path / "data" / "orders_2026-10.xlsx")
    results = catalog.import_workbook(path)
    got = outcomes(results)
    assert got == {
        "Orders": ("orders_2026_10.orders", "created"),
        "Items": ("orders_2026_10.items", "created"),
        "Refunds": ("orders_2026_10.refunds", "waiting"),
        "Old": ("orders_2026_10.old", "skipped"),
    }
    by = {r.member: r for r in results}
    assert "hidden in Excel" in by["Old"].error
    assert by["Refunds"].question["kind"] == "sheet_errors"
    assert catalog.query_json("SELECT count(*) FROM orders_2026_10.orders")["rows"] == [[3]]
    # the same names and outcomes as adding a folder with only this file
    alone = tmp_path / "alone"
    alone.mkdir()
    shutil.copy(path, alone / path.name)
    other = Catalog(tmp_path / "h2")
    other.add_folder(alone)
    assert outcomes(other.import_folder(alone)) == {k: v for k, v in got.items() if k != "Old"}
    assert {s["member"]: s["error"] for s in other.sources("skipped")} == {"Old": by["Old"].error}


def test_its_neighbours_in_the_folder_are_not_taken_in(tmp_path, catalog):
    root = tmp_path / "data"
    path = Book().sheet("Sheet1", rows(month("a"))).write(root / "report.xlsx")
    Book().sheet("Sheet1", rows(month("b"))).write(root / "other.xlsx")
    (root / "notes.csv").write_text("a,b\n1,2\n")
    Book().sheet("Sheet1", rows(month("c"))).write(root / "report_2026-09.xlsx")  # its name pattern, but not tracked
    [r] = catalog.import_workbook(path)
    assert (r.table, r.outcome, r.member) == ("report.report", "created", "Sheet1")
    assert {Path(s["path"]).name for s in catalog.sources()} == {"report.xlsx"}
    assert [t["name"] for t in catalog.list_tables()] == ["report.report"]


def test_the_next_month_alone_goes_into_the_export_its_folder_made(tmp_path, catalog):
    root = tmp_path / "data"
    for m in ("08", "09"):
        Book().sheet("Sheet1", rows(month(f"m{m}-"))).write(root / f"sales_2026-{m}.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    new = Book().sheet("Sheet1", rows(month("m10-"))).write(root / "sales_2026-10.xlsx")
    [r] = catalog.import_workbook(new)
    assert (r.table, r.outcome) == ("sales.sales", "updated")
    got = catalog.query_json("SELECT _source_file, count(*) FROM sales.sales GROUP BY 1 ORDER BY 1")["rows"]
    assert got == [[f"sales_2026-{m}.xlsx#Sheet1", 3] for m in ("08", "09", "10")]
    assert [t["name"] for t in catalog.list_tables()] == ["sales.sales"]


def test_the_next_month_alone_after_a_month_alone_asks_to_join_as_the_folder_does(tmp_path, catalog):
    root = tmp_path / "data"
    first = Book().sheet("Sheet1", rows(month("m08-"))).write(root / "sales_2026-08.xlsx")
    [r] = catalog.import_workbook(first)
    assert (r.table, r.outcome) == ("sales_2026_08.sales_2026_08", "created")
    second = Book().sheet("Sheet1", rows(month("m09-"))).write(root / "sales_2026-09.xlsx")
    r, asked = catalog.import_workbook(second)
    assert (r.table, r.outcome) == ("sales.sales", "created")
    assert (asked.path, asked.outcome, asked.question["kind"]) == (
        str(first),
        "waiting",
        "join",
    )  # never merged unasked
    assert "sales_2026-09.xlsx#Sheet1 looks like its next month" in asked.question["text"]
    assert [w["id"] for w in catalog.questions()] == [asked.source_id]
    [res] = catalog.answer(asked.source_id, "join")
    assert (res.table, res.outcome) == ("sales.sales", "updated")


def test_a_workbook_alone_then_its_folder_is_one_source_per_sheet(tmp_path, catalog):
    root = tmp_path / "data"
    path = orders_book(root / "orders.xlsx")
    db = root / "shop.sqlite"
    with sqlite3.connect(db) as c:
        c.executescript("create table a (x integer); insert into a values (1); create table b (y text);")
    catalog.import_workbook(path)
    catalog.import_database(db)
    before = {(s["path"], s["member"]): (s["id"], s["target_table"]) for s in catalog.sources()}
    found = catalog.add_folder(root)
    assert {(s["path"], s["member"]): (s["id"], s["target_table"]) for s in found} == before
    assert len(catalog.sources()) == len(before) == 6
    again = outcomes(catalog.import_folder(root))  # nothing is read twice; the waiting sheet still waits
    assert again == {"Refunds": ("orders.refunds", "waiting")}
    assert sorted(t["name"] for t in catalog.list_tables()) == ["orders.items", "orders.orders", "shop.a", "shop.b"]


def test_a_folder_then_one_of_its_workbooks_alone_is_not_imported_twice(tmp_path, catalog):
    root = tmp_path / "data"
    path = orders_book(root / "orders.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    before = {(s["path"], s["member"]): s["id"] for s in catalog.sources()}
    got = outcomes(catalog.import_workbook(path))
    assert got == {
        "Orders": ("orders.orders", "unchanged"),
        "Items": ("orders.items", "unchanged"),
        "Refunds": ("orders.refunds", "waiting"),
        "Old": ("orders.old", "skipped"),
    }
    assert {(s["path"], s["member"]): s["id"] for s in catalog.sources()} == before
    assert {s["root_id"] for s in catalog.sources()} != {None}


def test_the_http_api_gives_one_result_per_sheet_and_keeps_the_single_result(tmp_path, home):
    api = TestClient(create_app("t", home), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"})
    path = orders_book(tmp_path / "data" / "orders.xlsx")
    res = api.post("/api/v1/sources/import", json={"file": str(path)}).json()
    assert [(r["member"], r["outcome"]) for r in res] == [
        ("Orders", "created"),
        ("Items", "created"),
        ("Refunds", "waiting"),
        ("Old", "skipped"),
    ]
    assert api.post("/api/v1/sources/import", json={"file": str(path), "table": "a.b"}).status_code == 400
    (tmp_path / "one.csv").write_text("a,b\n1,2\n")
    [one] = api.post("/api/v1/sources/import", json={"file": str(tmp_path / "one.csv")}).json()
    assert set(one) == {"source_id", "path", "table", "outcome", "rows", "error", "notes", "question", "member"}
    assert (one["table"], one["outcome"], one["rows"], one["member"]) == ("main.one", "created", 1, "")


def test_the_cli_imports_a_workbook_and_says_what_became_of_each_sheet(tmp_path, capsys):
    path = orders_book(tmp_path / "data" / "orders.xlsx")
    home = str(tmp_path / "h")
    assert main(["import", str(path), "--home", home]) == WAITING
    out = capsys.readouterr().out
    assert "created   orders.orders" in out and f"{path} (Orders)" in out
    assert "skipped   orders.old" in out and "hidden in Excel" in out
    assert "orders.xlsx: 2 sheets imported, 1 sheet waits for your answer, 1 sheet left aside (see above why)" in out
    assert main(["import", str(path), "--table", "x.y", "--home", home]) == 2
