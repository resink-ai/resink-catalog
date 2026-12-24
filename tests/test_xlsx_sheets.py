"""Sheets as a whole: a header in two rows under merged cells, a cover sheet. Every workbook is built in the test
(tests/xlsx_book.py); no real data."""

from __future__ import annotations

from pathlib import Path

import pytest
from xlsx_book import Book, rows

from resink_catalog.readers import Decisions, NeedsAnswer
from resink_catalog.xlsx_read import read_sheet_notes


def merged(body: str, *refs: str) -> str:
    return (
        body + f'<mergeCells count="{len(refs)}">' + "".join(f'<mergeCell ref="{r}"/>' for r in refs) + "</mergeCells>"
    )


def read(path: Path, member: str = "S", answers: dict | None = None):
    return read_sheet_notes(path, member, Decisions(answers=answers or {}))


GROUPED = [
    ["Order", "Customer", None, "Amount", None],
    [None, "Name", "City", "Net", "Gross"],
    ["1", "Ann", "Oslo", 10.0, 12.5],
    ["2", "Bob", "Rome", 20.0, 25.0],
]


def test_a_merged_header_over_a_second_header_row_waits_and_each_choice_ends_the_waiting(tmp_path):
    path = Book().sheet("S", merged(rows(GROUPED), "A1:A2", "B1:C1", "D1:E1")).write(tmp_path / "orders.xlsx")
    with pytest.raises(NeedsAnswer) as e:
        read(path)
    q = e.value.question
    assert (q["kind"], q["recommended"]) == ("merged_header", None)
    assert "B1:C1 (Customer)" in q["text"] and "D1:E1 (Amount)" in q["text"]
    t, notes = read(path, answers={("merged_header", ""): "combine"})
    assert t.schema.names == ["Order", "Customer Name", "Customer City", "Amount Net", "Amount Gross"]
    assert t.num_rows == 2 and t.column("Amount Gross").to_pylist() == [12.5, 25.0]
    assert any("the header is rows 1 and 2" in n and "each name keeps its group" in n for n in notes)
    t, notes = read(path, answers={("merged_header", ""): "lower"})
    assert t.schema.names == ["Order", "Name", "City", "Net", "Gross"]
    assert t.num_rows == 2
    assert any("the names are those of the lower row" in n for n in notes)


def test_a_merged_header_whose_lower_row_repeats_a_name_keeps_the_groups_with_a_note(tmp_path):
    data = [
        ["Item", "This year", None, "Last year", None],
        [None, "Units", "Value", "Units", "Value"],
        ["tea", 3, 9.0, 2, 6.0],
    ]
    path = Book().sheet("S", merged(rows(data), "B1:C1", "D1:E1")).write(tmp_path / "years.xlsx")
    t, notes = read(path)  # the lower row alone would name two columns Units: the groups keep them apart
    assert t.schema.names == ["Item", "This year Units", "This year Value", "Last year Units", "Last year Value"]
    assert any("The lower row alone repeats Units, Value, so each name keeps its group" in n for n in notes)


def test_a_title_merged_across_the_whole_width_is_a_title_not_a_group(tmp_path):
    data = [["Sales report", None, None], [None, None, None], ["item", "units", "price"], ["tea", 3, 2.5]]
    data += [["cake", 1, 4.0]]
    path = Book().sheet("S", merged(rows(data), "A1:C1")).write(tmp_path / "report.xlsx")
    t, notes = read(path)
    assert t.schema.names == ["item", "units", "price"] and t.num_rows == 2


def test_a_title_row_above_a_merged_header_is_left_out_with_it(tmp_path):
    data = [["Orders, November", None, None, None, None], *GROUPED]
    body = merged(rows(data), "A1:E1", "A2:A3", "B2:C2", "D2:E2")
    path = Book().sheet("S", body).write(tmp_path / "orders.xlsx")
    t, notes = read(path, answers={("merged_header", ""): "combine"})
    assert t.schema.names == ["Order", "Customer Name", "Customer City", "Amount Net", "Amount Gross"]
    assert t.num_rows == 2
    assert any("the header is rows 2 and 3" in n and "'Orders, November'" in n for n in notes)


def test_a_cover_sheet_is_no_table_and_a_list_of_one_column_is_one(tmp_path):
    from resink_catalog.xlsx_scan import scan, sheet_members

    cover = merged(
        rows([["Shop report 2026", None, None], [None], ["Prepared for the example shop"], [None, "Contents: Orders"]]),
        "A1:C1",
    )
    two = rows([["Notes"], ["see the Orders sheet"]])
    names = rows([["name"], ["Ann"], ["Bob"], ["Cid"]])
    numbers = rows([["Year"], [2026]])  # a number: not text only
    book = Book().sheet("Cover", cover).sheet("Notes", two).sheet("Names", names).sheet("Year", numbers)
    m = dict(sheet_members(scan(book.write(tmp_path / "book.xlsx"))))
    assert m["Cover"] == "no table: 3 cells of text and no rows of data (a cover or notes sheet)"
    assert m["Notes"] == "no table: 2 cells of text and no rows of data (a cover or notes sheet)"
    assert m["Names"] is None and m["Year"] is None


def test_a_numbers_file_and_a_numbers_package_are_one_skipped_source_each(tmp_path, catalog):
    root = tmp_path / "data"
    root.mkdir()
    (root / "Budget.numbers").write_bytes(b"PK\x03\x04 a Numbers file, as one zip")
    package = root / "Stock.numbers"  # on a Mac a Numbers document can be a folder
    (package / "Data").mkdir(parents=True)
    (package / "Index.zip").write_bytes(b"PK\x03\x04")
    (package / "Data" / "inside.csv").write_text("a,b\n1,2\n", encoding="utf-8")  # never read as a source
    (package / "Metadata.plist").write_text("<plist/>", encoding="utf-8")
    (root / "plain.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    report = catalog.add_folder_report(root)
    by = {Path(s["path"]).name: s for s in report["sources"]}
    assert set(by) == {"Budget.numbers", "Stock.numbers", "plain.csv"}
    reason = "a Numbers spreadsheet: in Numbers, choose File > Export To > Excel (.xlsx)"
    for name in ("Budget.numbers", "Stock.numbers"):
        assert (by[name]["status"], by[name]["error"]) == ("skipped", reason)
    assert report["ignored"] == {}  # nothing inside the package was looked at
    assert [r.table for r in catalog.import_folder(root)] == ["data.plain"]
    assert catalog.scan(apply=True) is not None  # a later scan of the folder keeps it so
    assert {Path(s["path"]).name for s in catalog.add_folder_report(root)["sources"]} == set(by)
