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
    assert any(
        "sheet Stock is now called Inventory (4 of the 4 rows of the smaller sheet are the same)" in n
        and "every row of Stock is in Inventory" in n
        for n in r.notes
    )
    assert catalog.query_json("SELECT count(*) FROM shop.stock")["rows"] == [[5]]
    assert "shop.inventory" not in {s["target_table"] for s in catalog.sources()}  # no second table
    assert {s["member"]: s["status"] for s in catalog.sources()}["Stock"] == "forgotten"


BRANCH = [["item", "shop", "amount"], ["Shipping", "Main", 5], ["Bag", "Main", 0.1], ["Gift", "Main", 1]]


def branch(tag: str, n: int) -> list[list]:
    return [[f"{tag}-{i}", "Main", 10 + i] for i in range(n)]


def renamed(tmp_path, catalog, before: dict, after: dict):
    root = tmp_path / "data"
    book = Book()
    for name, data in before.items():
        book.sheet(name, rows(data))
    book.write(root / "stock.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    book = Book()
    for name, data in after.items():
        book.sheet(name, rows(data))
    book.write(root / "stock.xlsx")
    catalog.scan(apply=True)
    return [r for r in catalog.import_folder(root) if r.outcome != "unchanged"]


def test_three_shared_rows_of_two_hundred_do_not_prove_a_renamed_sheet(tmp_path, catalog):
    """London removed and Paris added, with the same columns and 3 equal rows (Shipping, Bag, Gift): no proof."""
    [r] = renamed(
        tmp_path,
        catalog,
        {"London": BRANCH + branch("l", 200), "Other": [["x"], ["1"]]},
        {"Paris": BRANCH + branch("p", 200), "Other": [["x"], ["1"]]},
    )
    assert (r.outcome, r.question["kind"]) == ("waiting", "sheet_renamed")
    assert "3 of the 203 rows of the smaller sheet are the same" in r.question["text"]
    assert "200 of the 203 rows of London are not in Paris" in r.question["text"]
    assert catalog.query_json("SELECT count(*) FROM stock.london")["rows"] == [[203]]  # nothing written over it
    [res] = catalog.answer(r.source_id, "same")
    assert res.table == "stock.london"
    assert any("200 of the 203 rows of London are not in Paris" in n and "earlier snapshot" in n for n in res.notes)


def test_rows_a_third_sheet_holds_too_prove_nothing(tmp_path, catalog):
    """Half of the rows are shared, but they are the lines every branch's sheet has: no proof."""
    common = BRANCH + [["Box", "Main", 2], ["Card", "Main", 3]]
    [r] = renamed(
        tmp_path,
        catalog,
        {"London": common + branch("l", 4), "Berlin": common + branch("b", 4)},
        {"Paris": common + branch("p", 4), "Berlin": common + branch("b", 4)},
    )
    assert (r.outcome, r.question["kind"]) == ("waiting", "sheet_renamed")


def test_half_of_the_smaller_sheet_and_three_different_rows_prove_a_renamed_sheet(tmp_path, catalog):
    [r] = renamed(
        tmp_path,
        catalog,
        {"London": BRANCH + branch("l", 6)},
        {"Paris": BRANCH + branch("l", 3) + branch("p", 2)},
    )
    assert (r.table, r.outcome) == ("stock.london", "updated")
    assert any(
        "sheet London is now called Paris (6 of the 8 rows of the smaller sheet are the same)" in n
        and "3 of the 9 rows of London are not in Paris" in n
        for n in r.notes
    )


def test_two_gone_sheets_that_both_prove_a_rename_ask(tmp_path, catalog):
    [r] = renamed(
        tmp_path,
        catalog,
        {"London": branch("x", 6), "Leeds": branch("x", 6) + [["y", "Main", 1]]},
        {"Paris": branch("x", 6)},
    )
    assert (r.outcome, r.question["kind"], r.question["recommended"]) == ("waiting", "sheet_renamed", None)
    assert "2 gone sheets" in r.question["text"]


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


def test_sheets_named_by_a_month_alone_are_one_export(tmp_path, catalog):
    """Aug, Sep and Oct in sales_2026.xlsx, as shops name them: one table; a single month sheet stays a table."""
    root = tmp_path / "data"
    sheets = {"Aug": [["A1", 1.5]], "Sep": [["S1", 2.5]], "Oct": [["O1", 3.5]]}
    book = Book()
    for name, data in sheets.items():
        book.sheet(name, rows([["order", "amount"], *data]))
    book.sheet("May notes", rows([["note"], ["x"]])).write(root / "sales_2026.xlsx")
    Book().sheet("Mai", rows([["order", "amount"], ["M1", 1.0]])).write(root / "alone.xlsx")
    by = {(Path(s["path"]).name, s["member"]): (s["target_table"], s["mode"]) for s in catalog.add_folder(root)}
    assert {k: v for k, v in by.items() if k[0] == "sales_2026.xlsx"} == {
        ("sales_2026.xlsx", "Aug"): ("sales_2026.sales_2026", "append"),
        ("sales_2026.xlsx", "Sep"): ("sales_2026.sales_2026", "append"),
        ("sales_2026.xlsx", "Oct"): ("sales_2026.sales_2026", "append"),
        ("sales_2026.xlsx", "May notes"): ("sales_2026.may_notes", "overwrite"),
    }
    assert by[("alone.xlsx", "Mai")] == ("alone.mai", "overwrite")
    catalog.import_folder(root)
    got = catalog.query_json('SELECT _source_file, "order" FROM sales_2026.sales_2026 ORDER BY 2')["rows"]
    assert got == [["sales_2026.xlsx#Aug", "A1"], ["sales_2026.xlsx#Oct", "O1"], ["sales_2026.xlsx#Sep", "S1"]]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("sales_2026.xlsx#Aug", (2026, 8, 0)),
        ("sales_2026.xlsx#August", (2026, 8, 0)),
        ("verkauf_2026.xlsx#Okt", (2026, 10, 0)),
        ("verkauf_2026.xlsx#März", (2026, 3, 0)),
        ("ventes_2026.xlsx#févr", (2026, 2, 0)),
        ("ventes_2026.xlsx#Août", (2026, 8, 0)),
        ("ventas_2026.xlsx#Diciembre", (2026, 12, 0)),
        ("vendite_2026.xlsx#Giugno", (2026, 6, 0)),
        ("verkoop_2026.xlsx#Mrt", (2026, 3, 0)),
        ("销售_2026.xlsx#8月", (2026, 8, 0)),
        ("销售_2026.xlsx#十二月", (2026, 12, 0)),
        ("report_2026.xlsx#Q3", (2026, 7, 0)),
        ("report_2026.xlsx#Week 32", (2026, 8, 3)),
        ("bericht_2026.xlsx#KW 1", (2025, 12, 29)),  # ISO week 1 of 2026 starts on its Monday
        ("book.xlsx#Okt 2025", (2025, 10, 0)),
        ("sales.xlsx#Aug", None),  # no year anywhere: unknown, never guessed
        ("sales_2025_2026.xlsx#Aug", None),  # two years in the name: unknown
        ("report_2026.xlsx#Week 54", None),
        ("report_2026.xlsx#Marketing", None),
        ("report_2026.xlsx#Sheet1", None),
    ],
)
def test_the_period_of_a_sheet_named_without_its_year(name, expected):
    from resink_catalog import repeats as rp

    assert rp.period(name) == expected


def test_the_year_of_a_month_sheet_from_its_dates_or_unknown():
    from resink_catalog import repeats as rp

    rows_of = {
        "sales.xlsx#Aug": [{"day": date(2026, 8, 1)}, {"day": date(2026, 8, 30)}],
        "sales.xlsx#Dec": [{"day": date(2025, 12, 31)}, {"day": date(2026, 1, 2)}],  # two years: unknown
        "sales_2026.xlsx#Sep": [{"day": date(2025, 9, 1)}],  # the workbook's name says: not needed
        "orders.csv": [{"day": date(2026, 8, 1)}],
    }
    assert rp.sheet_years(rows_of) == {"sales.xlsx#Aug": 2026}
    assert rp.period("sales.xlsx#Aug", 2026) == (2026, 8, 0)


def test_a_month_sheet_imported_alone_is_asked_to_join_when_the_next_month_arrives(tmp_path, catalog):
    """One sheet in October (a table of its own), two in November (an export): the join question, as for files."""
    root = tmp_path / "data"
    oct_rows = [["order", "amount"], ["O1", 1.5], ["O2", 2.5]]
    Book().sheet("Oct", rows(oct_rows)).write(root / "sales.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    assert catalog.query_json("SELECT count(*) FROM sales.oct")["rows"] == [[2]]
    Book().sheet("Oct", rows(oct_rows)).sheet("Nov", rows([["order", "amount"], ["N1", 4.0]])).write(
        root / "sales.xlsx"
    )
    catalog.scan(apply=True)
    catalog.import_folder(root)
    catalog.add_folder(root)
    [r] = [r for r in catalog.import_folder(root) if r.outcome == "waiting"]
    assert (r.question["kind"], r.question["recommended"]) == ("join", None)
    assert "sales.xlsx#Oct in sales.oct" in r.question["text"]
    [res] = catalog.answer(r.source_id, "join")
    assert res.table == "sales.sales" and res.outcome == "updated"
    got = catalog.query_json("SELECT _source_file, count(*) FROM sales.sales GROUP BY 1 ORDER BY 1")["rows"]
    assert got == [["sales.xlsx#Nov", 1], ["sales.xlsx#Oct", 2]]
    assert catalog.query_json("SELECT count(*) FROM sales.oct")["rows"] == [[2]]  # the old table stays
