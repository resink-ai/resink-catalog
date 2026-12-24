"""Sheets as a whole: a header in two rows under merged cells, a cover sheet. Every workbook is built in the test
(tests/xlsx_book.py); no real data."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from xlsx_book import Book, F, rows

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


def test_a_row_written_directly_is_the_same_as_the_csv_writer_writes_it():
    from resink_catalog.xlsx_read import _csv, _line

    for values in (
        ["a", "b"],
        ["", "x"],
        ["x", ""],
        ["", ""],
        ["one"],
        ["a,b", "c"],
        ['say "hi"', "d"],
        ["two\nlines", "e"],
        ["cr\r", "f"],
        [" lead", "trail "],
        ["\u2028", "\x0c"],
        ["#N/A", "27:30"],
        ["1,234.50", "x"],
    ):
        assert _line(values) == _csv([values]), values


def month(rows_: list[list]) -> str:
    return rows([["order", "day", "amount"], *rows_])


def test_a_sheet_per_month_is_one_table_and_a_new_month_is_appended(tmp_path, catalog):
    from xlsx_book import F

    day = "yyyy-mm-dd"
    from datetime import date

    root = tmp_path / "data"
    aug = [["A1", F(date(2026, 8, 3), day), F(10.5, "0.00")], ["A2", F(date(2026, 8, 9), day), F(4, "0.00")]]
    sep = [["S1", F(date(2026, 9, 1), day), F(7.25, "0.00")]]
    summary = rows([["month", "total"], ["Aug", 14.5]])
    Book().sheet("Aug 2026", month(aug)).sheet("Sep 2026", month(sep)).sheet("Summary", summary).write(
        root / "shop.xlsx"
    )
    report = catalog.add_folder_report(root)
    by = {s["member"]: s for s in report["sources"]}
    assert {m: (s["target_table"], s["mode"]) for m, s in by.items()} == {
        "Aug 2026": ("shop.shop", "append"),
        "Sep 2026": ("shop.shop", "append"),
        "Summary": ("shop.summary", "overwrite"),
    }
    results = catalog.import_folder(root)
    assert all(r.outcome in ("created", "updated") for r in results), [(r.source, r.outcome, r.error) for r in results]
    got = catalog.query_json('SELECT _source_file, "order", amount FROM shop.shop ORDER BY "order"')["rows"]
    assert got == [
        ["shop.xlsx#Aug 2026", "A1", "10.50"],
        ["shop.xlsx#Aug 2026", "A2", "4.00"],
        ["shop.xlsx#Sep 2026", "S1", "7.25"],
    ]

    # next month the workbook is saved again with a sheet more, and the sheets in another order
    octo = [["O1", F(date(2026, 10, 2), day), F(3, "0.00")]]
    Book().sheet("Oct 2026", month(octo)).sheet("Summary", summary).sheet("Aug 2026", month(aug)).sheet(
        "Sep 2026", month(sep)
    ).write(root / "shop.xlsx")
    report = catalog.scan(apply=True)
    assert len(report["unchanged"]) == 3 and len(report["new"]) == 1  # moved sheets change nothing
    [r] = catalog.import_folder(root)
    assert (r.outcome, r.table) == ("updated", "shop.shop")
    rows_now = catalog.query_json('SELECT _source_file, "order" FROM shop.shop ORDER BY "order"')["rows"]
    assert [r[1] for r in rows_now] == ["A1", "A2", "O1", "S1"]
    assert ["shop.xlsx#Oct 2026", "O1"] in rows_now

    # a month removed from the workbook keeps its rows; the folder view says the sheet is missing
    Book().sheet("Oct 2026", month(octo)).sheet("Aug 2026", month(aug)).sheet("Summary", summary).write(
        root / "shop.xlsx"
    )
    report = catalog.scan(apply=True)
    assert any("Sep 2026" in m for m in report["missing"])
    assert catalog.query_json("SELECT count(*) FROM shop.shop")["rows"] == [[4]]


STOCK = [["sku", "on hand"], ["T-1", 4], ["T-2", 9], ["C-1", 2], ["C-2", 0]]


def test_a_renamed_sheet_goes_on_in_its_table_when_its_rows_prove_it(tmp_path, catalog):
    root = tmp_path / "data"
    Book().sheet("Stock", rows(STOCK)).sheet("Notes", rows([["note"], ["x"], ["y"]])).write(root / "shop.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    Book().sheet("Notes", rows([["note"], ["x"], ["y"]])).sheet("Inventory", rows([*STOCK, ["M-1", 5]])).write(
        root / "shop.xlsx"
    )
    report = catalog.scan(apply=True)
    assert any("Stock" in m for m in report["missing"]) and any("Inventory" in n for n in report["new"])
    [r] = catalog.import_folder(root)
    assert (r.table, r.outcome) == ("shop.stock", "updated")
    assert any("sheet Stock is now called Inventory (4 of its rows are the same)" in n for n in r.notes)
    assert catalog.query_json("SELECT count(*) FROM shop.stock")["rows"] == [[5]]
    assert "shop.inventory" not in {s["target_table"] for s in catalog.sources()}  # no second table
    assert {s["member"]: s["status"] for s in catalog.sources()}["Stock"] == "forgotten"


@pytest.mark.parametrize("choice", ["same", "new"])
def test_a_renamed_sheet_without_proof_waits_and_each_choice_ends_the_waiting(tmp_path, catalog, choice):
    root = tmp_path / "data"
    Book().sheet("Stock", rows(STOCK)).write(root / "shop.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    counted = [["sku", "on hand"], ["T-1", 5], ["T-2", 8], ["C-1", 2]]  # a new count: one row the same
    Book().sheet("Count", rows(counted)).write(root / "shop.xlsx")
    catalog.scan(apply=True)
    [r] = catalog.import_folder(root)
    assert (r.outcome, r.question["kind"], r.question["recommended"]) == ("waiting", "sheet_renamed", None)
    [res] = catalog.answer(r.source_id, choice)
    assert res.outcome in ("created", "updated")
    if choice == "same":
        assert res.table == "shop.stock" and catalog.query_json("SELECT count(*) FROM shop.stock")["rows"] == [[3]]
    else:
        assert res.table == "shop.count" and catalog.query_json("SELECT count(*) FROM shop.stock")["rows"] == [[4]]


def test_a_sheet_with_several_tables_is_not_read_as_one_and_names_them(tmp_path):
    from resink_catalog.readers import ReadError

    side = [["item", "units", None, "region", "target"], ["tea", 3, None, "East", 10], ["cake", 1, None, None, None]]
    side += [["jam", 2, None, None, None]]
    with pytest.raises(ReadError, match=r"holds 2 tables \(A1:B4, D1:E2\)"):
        read(Book().sheet("S", rows(side)).write(tmp_path / "side.xlsx"))
    stacked = [["item", "units"], ["tea", 3], ["cake", 1], [None, None], ["region", "target"], ["East", 10]]
    with pytest.raises(ReadError, match=r"holds 2 tables \(A1:B3, A5:B6\).*Format as Table"):
        read(Book().sheet("S", rows(stacked)).write(tmp_path / "stacked.xlsx"))


def test_one_table_with_a_blank_row_or_an_empty_column_is_still_one_table(tmp_path):
    gap = [["item", "units"], ["tea", 3], [None, None], ["cake", 1], ["jam", 2]]
    t, _ = read(Book().sheet("S", rows(gap)).write(tmp_path / "gap.xlsx"))
    assert t.num_rows == 3
    spacer = [["Report", None, None, None], [None], ["item", "units", None, "note"], ["tea", 3, None, "x"]]
    spacer += [["cake", 1, None, "y"]]
    t, _ = read(Book().sheet("S", rows(spacer)).write(tmp_path / "spacer.xlsx"))
    assert t.num_rows == 2 and "note" in t.schema.names
    names = [["name", "city"], ["Ann", "Oslo"], [None, None], ["Bob", "Rome"]]  # text only after the gap: data
    t, _ = read(Book().sheet("S", rows(names)).write(tmp_path / "names.xlsx"))
    assert t.num_rows == 2


@pytest.mark.parametrize("first_whole", [True, False])
def test_the_seconds_of_a_duration_keep_one_type_across_months(tmp_path, catalog, first_whole):
    from xlsx_book import F

    root = tmp_path / "data"
    whole = rows([["job", "spent"], ["a", F(1.5 / 24, "[h]:mm:ss")], ["b", F(0.25, "[h]:mm:ss")]])
    parts = rows([["job", "spent"], ["c", F((3600 + 0.5) / 86400, "[h]:mm:ss.000")]])  # half a second more
    first, second = (whole, parts) if first_whole else (parts, whole)  # August is imported first
    Book().sheet("2026-08", first).sheet("2026-09", second).write(root / "jobs.xlsx")
    catalog.add_folder(root)
    results = catalog.import_folder(root)
    assert [r.outcome for r in results] == ["created", "updated"], [(r.outcome, r.error) for r in results]
    got = catalog.query_json('SELECT job, "spent (seconds)" FROM jobs.jobs ORDER BY job')
    assert got["rows"] == [["a", "5400.00"], ["b", "21600.00"], ["c", "3600.50"]]
    assert dict(zip(got["columns"], got["types"], strict=True))["spent (seconds)"].startswith("decimal")  # one type


def test_a_long_code_kept_as_text_next_to_a_date_column(tmp_path):
    """A 16-digit account typed as a number is kept as text; the date check reads the sheet again and must keep it
    text too (it failed with a TypeError: found by the Excel stage of the shop test)."""
    data = [
        ["Supplier account", "Counted"],
        [4000123412341234.0, F(date(2026, 10, 31), "yyyy-mm-dd")],
        [4000567856785678.0, F(date(2026, 10, 30), "yyyy-mm-dd")],
    ]
    t, notes = read(Book().sheet("S", rows(data)).write(tmp_path / "stock.xlsx"))
    assert t.column("Supplier account").to_pylist() == ["4000123412341230", "4000567856785680"]
    assert str(t.schema.field("Counted").type) == "date32[day]"
    assert any("Excel keeps 15 digits" in n and "stored as text" in n for n in notes)
