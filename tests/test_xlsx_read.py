"""Reading the cells of a sheet: Excel's own precision for numbers, what the number formats prove, dates by their
format, durations, codes with leading zeros, errors, formulas, merged cells, hidden rows, subtotal rows. Every
workbook is built by the test (tests/xlsx_book.py); none holds real data."""

from __future__ import annotations

import decimal
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from xlsx_book import Book, E, F, rows

from resink_catalog import xlsx_read, xlsx_scan
from resink_catalog.readers import Decisions, NeedsAnswer, ReadError
from resink_catalog.xlsx_read import duration_text, parse_format, read_sheet_notes

MONEY = '"$"#,##0.00'
DAY = "d mmm yyyy"


def sheet(tmp_path: Path, data: list[list], name: str = "S", **kw) -> Path:
    return Book().sheet(name, rows(data, hidden=kw.pop("hidden", frozenset())), **kw).write(tmp_path / "book.xlsx")


def read(path: Path, member: str = "S", answers: dict | None = None):
    return read_sheet_notes(path, member, Decisions(answers=answers or {}))


def column(t, name):
    return t.column(name).to_pylist()


def test_a_number_is_the_double_with_excels_15_digits(tmp_path):
    p = sheet(tmp_path, [["item", "amount"], ["a", 19.99], ["b", 0.1 + 0.2], ["c", 5]])
    t, notes = read(p)
    assert str(t.schema.field("amount").type) == "decimal128(18, 2)"
    assert column(t, "amount") == [decimal.Decimal("19.99"), decimal.Decimal("0.30"), decimal.Decimal("5.00")]
    third = sheet(tmp_path, [["item", "ratio"], ["a", 1 / 3], ["b", 0.5]])
    t, _ = read(third)
    assert str(t.schema.field("ratio").type) == "double"  # 15 digits after the point: not an amount


def test_two_digits_shown_make_whole_numbers_an_amount(tmp_path):
    p = sheet(tmp_path, [["item", "price"], ["a", F(10, MONEY)], ["b", F(12, MONEY)]])
    t, notes = read(p)
    assert str(t.schema.field("price").type) == "decimal128(18, 2)"
    assert column(t, "price") == [decimal.Decimal("10.00"), decimal.Decimal("12.00")]
    assert any("amounts in $, from the cell format" in n for n in notes)


def test_fewer_digits_shown_than_a_value_has_stores_the_value_not_what_is_shown(tmp_path):
    p = sheet(tmp_path, [["item", "price"], ["a", F(12.345, "0.00")], ["b", F(3.5, "0.00")]])
    t, notes = read(p)
    assert column(t, "price") == [decimal.Decimal("12.345"), decimal.Decimal("3.500")]
    assert any("shows 2 digits after the point, but 1 values have more (12.345 is shown as 12.35)" in n for n in notes)


def test_a_price_times_a_tax_rate_is_a_double_and_its_sum_agrees_with_excel_to_the_cent(tmp_path):
    prices = [19.99, 5.49, 120.0, 0.99, 33.33, 7.77, 1499.95]
    with_tax = [p * 1.0825 for p in prices]  # what =B2*1.0825 saves: a double, shown with 2 digits
    excel_sum = sum(with_tax)  # what =SUM(C2:C8) saves
    data = [["item", "price", "with tax"]]
    data += [[f"i{i}", F(p, "0.00"), F(v, "0.00")] for i, (p, v) in enumerate(zip(prices, with_tax, strict=True))]
    data += [["Total", F(sum(prices), "0.00"), F(excel_sum, "0.00")]]
    t, notes = read(sheet(tmp_path, data))
    assert str(t.schema.field("with tax").type) == "double"
    assert any(
        "column with tax: the sheet shows 2 digits after the point, but values have up to" in n
        and "stored as a double" in n
        for n in notes
    )
    assert any("the last row, labelled Total, was left out" in n for n in notes)
    ours = decimal.Decimal(repr(sum(column(t, "with tax")))).quantize(decimal.Decimal("0.01"))
    assert ours == decimal.Decimal(repr(excel_sum)).quantize(decimal.Decimal("0.01"))
    assert str(t.schema.field("price").type) == "decimal128(18, 2)"


def test_a_date_column_is_a_date_or_a_timestamp_by_its_format_never_by_the_values(tmp_path):
    midnight = [datetime(2026, 10, 1), datetime(2026, 10, 2)]
    by_format = sheet(tmp_path, [["day", "at"], *[[F(d, DAY), F(d, "d mmm yyyy hh:mm")] for d in midnight]])
    t, _ = read(by_format)
    assert str(t.schema.field("day").type) == "date32[day]"
    assert str(t.schema.field("at").type) == "timestamp[us]"  # all at midnight, but the format shows a time
    assert column(t, "at") == midnight
    with_time = sheet(tmp_path, [["day"], [F(datetime(2026, 10, 1), DAY)], [F(datetime(2026, 10, 2, 14, 30), DAY)]])
    t, _ = read(with_time)
    assert column(t, "day") == [datetime(2026, 10, 1), datetime(2026, 10, 2, 14, 30)]  # a real time part


def test_a_1904_workbook_gives_the_same_dates(tmp_path):
    days = 1462  # 1904-01-01 is day 0 there, 1462 days after 1899-12-30
    book = Book(date1904=True).sheet("S", rows([["day"], [F(46326 - days, DAY)]]))
    t, _ = read(book.write(tmp_path / "b.xlsx"))
    assert column(t, "day") == [date(2026, 10, 31)]


@pytest.mark.parametrize("first,second", [("dates", "times"), ("times", "dates")])
def test_a_date_column_meeting_times_becomes_a_timestamp_in_either_order(tmp_path, catalog, first, second):
    values = {
        "dates": [F(datetime(2026, 10, 1), DAY), F(datetime(2026, 10, 2), DAY)],
        "times": [F(datetime(2026, 10, 3, 9, 15), DAY), F(datetime(2026, 10, 4), DAY)],
    }
    root = tmp_path / "data"

    def save(which):
        Book().sheet(
            "Orders", rows([["order", "at"], *[[f"{which}{i}", v] for i, v in enumerate(values[which])]])
        ).write(root / "shop.xlsx")

    save(first)
    catalog.add_folder(root)
    [r] = catalog.import_folder(root)
    assert r.outcome == "created" and r.table == "shop.shop"
    save(second)
    report = catalog.scan(apply=True)
    assert report["changed"], report
    got = catalog.read_table("shop.shop")
    assert str(catalog.iceberg.load_table(("shop", "shop")).schema().find_field("at").field_type) == "timestamp"
    expected = [datetime(2026, 10, 3, 9, 15), datetime(2026, 10, 4)] if second == "times" else None
    if expected:
        assert list(got["at"]) == expected
    else:
        assert list(got["at"]) == [datetime(2026, 10, 1), datetime(2026, 10, 2)]


def test_a_duration_keeps_its_text_and_adds_whole_seconds(tmp_path):
    data = [
        ["task", "time"],
        ["a", F(timedelta(hours=27, minutes=30), "[h]:mm")],
        ["b", F(timedelta(minutes=45), "[h]:mm")],
    ]
    t, notes = read(sheet(tmp_path, data))
    assert column(t, "time") == ["27:30", "0:45"]
    assert column(t, "time (seconds)") == [99000, 2700]
    assert str(t.schema.field("time").type) == "string"  # also in a month where every value is under 24 hours
    short = sheet(tmp_path, [["task", "time"], ["a", F(timedelta(hours=2), "[h]:mm")]])
    t, _ = read(short)
    assert str(t.schema.field("time").type) == "string" and column(t, "time (seconds)") == [7200]
    assert any("the added column time (seconds) holds each one in whole seconds" in n for n in notes)
    assert duration_text(timedelta(minutes=61, seconds=5), "[mm]:ss") == "61:05"


def test_percentages_codes_with_leading_zeros_and_long_numbers(tmp_path):
    data = [
        ["Postcode", "share", "card"],
        [F(42, "00000"), F(0.05, "0%"), 1234567890123456789.0],  # Excel saves a double: 1.23456789012346E+18
        [F(1234, "00000"), F(0.125, "0.0%"), 1234567890123456000.0],
    ]
    t, notes = read(sheet(tmp_path, data))
    assert column(t, "Postcode") == ["00042", "01234"]
    assert column(t, "share") == [decimal.Decimal("0.050"), decimal.Decimal("0.125")]
    assert column(t, "card") == ["1234567890123460000", "1234567890123460000"]  # a code: text, as Excel has it
    joined = " ".join(notes)
    assert "codes shown with leading zeros (format 00000)" in joined
    assert "percentages, stored as fractions (5% is 0.05)" in joined
    assert "Excel keeps 15 digits, so the last digits of values like 1234567890123460000 were lost" in joined


def test_two_currencies_in_one_column_add_a_currency_column(tmp_path):
    data = [["item", "price"], ["a", F(10, MONEY)], ["b", F(12.5, "[$€-407] #,##0.00")]]
    t, notes = read(sheet(tmp_path, data))
    assert column(t, "price (currency)") == ["$", "€"]
    assert column(t, "price") == [decimal.Decimal("10.00"), decimal.Decimal("12.50")]
    assert any("amounts in $ and €" in n and "never added up as one number" in n for n in notes)
    assert parse_format('#,##0.00 "EUR"').currency is None and parse_format("£#,##0.00").currency == "£"


def test_na_in_a_text_or_date_column_is_empty_with_a_note(tmp_path):
    data = [["item", "note", "day"], ["a", "x", F(date(2026, 1, 1), DAY)], ["b", E("#N/A"), E("#N/A")]]
    t, notes = read(sheet(tmp_path, data))
    assert column(t, "note") == ["x", None] and column(t, "day") == [date(2026, 1, 1), None]
    assert any("B3, C3 hold #N/A (not available): left empty" in n for n in notes)


@pytest.mark.parametrize("error", ["#N/A", "#REF!", "#DIV/0!"])
def test_an_error_among_numbers_makes_the_sheet_wait_and_each_choice_ends_it(tmp_path, error):
    p = sheet(tmp_path, [["item", "amount"], ["a", 5.5], ["b", E(error)], ["c", 2.25]])
    with pytest.raises(NeedsAnswer) as e:
        read(p)
    q = e.value.question
    assert q["kind"] == "sheet_errors" and q["recommended"] is None and f"B3 ({error})" in q["text"]
    t, notes = read(p, answers={("sheet_errors", "amount"): "empty"})
    assert column(t, "amount") == [decimal.Decimal("5.50"), None, decimal.Decimal("2.25")]
    t, _ = read(p, answers={("sheet_errors", "amount"): "text"})
    assert column(t, "amount") == ["5.5", error, "2.25"]


def test_a_formula_returning_empty_text_is_a_value_and_one_without_a_result_stops_only_its_sheet(tmp_path, catalog):
    root = tmp_path / "data"
    book = (
        Book()
        .sheet(
            "Fine", rows([["a", "b"], [1, ("str", '<f>IF(A2=1,"",A2)</f><v></v>')], [2, ("str", "<f>A3</f><v>2</v>")]])
        )
        .sheet("Unsaved", rows([["a", "b"], [1, ("", "<f>SUM(A1:A2)</f>")]]))
    )
    book.write(root / "calc.xlsx")
    catalog.add_folder(root)
    by = {r.table: r for r in catalog.import_folder(root)}
    assert by["calc.fine"].outcome == "created"
    fine = catalog.query_json("SELECT b FROM calc.fine")["rows"]
    assert fine == [[None], [2]]  # the empty text is an empty cell, not a missing result
    assert by["calc.unsaved"].outcome == "error"
    assert "B2 on sheet Unsaved is a formula without a saved result" in by["calc.unsaved"].error


def test_a_merged_number_stays_in_its_first_row_and_a_label_fills_down_its_own_column_only(tmp_path):
    body = rows(
        [["region", "note", "amount"], ["East", "x", 500], [None, None, None], [None, None, None], ["West", "y", 7]]
    )
    body += '<mergeCells count="2"><mergeCell ref="A2:B4"/><mergeCell ref="C2:C4"/></mergeCells>'
    t, notes = read(Book().sheet("S", body).write(tmp_path / "m.xlsx"))
    assert column(t, "region") == ["East", "East", "East", "West"]
    assert column(t, "note") == ["x", None, None, "y"]  # never across columns
    assert column(t, "amount")[:3] == [500, None, None]  # a sum stays 507, as in Excel
    assert sum(v for v in column(t, "amount") if v) == 507
    joined = " ".join(notes)
    assert "merged cells A2:B4: their label fills each row of the merge, in its own column" in joined
    assert "merged cells C2:C4 hold a number: it stays in the first row of the merge only" in joined


def test_merged_times_durations_and_true_or_false_stay_in_their_first_row_with_a_note(tmp_path):
    data = [
        ["slot", "start", "spent", "done"],
        ["a", F(0.375, "h:mm"), F(timedelta(hours=2), "[h]:mm"), True],
        ["b", None, None, None],
        ["c", F(0.5, "h:mm"), F(timedelta(hours=1), "[h]:mm"), False],
    ]
    body = (
        rows(data)
        + '<mergeCells count="3"><mergeCell ref="B2:B3"/><mergeCell ref="C2:C3"/><mergeCell ref="D2:D3"/></mergeCells>'
    )
    t, notes = read(Book().sheet("S", body).write(tmp_path / "m.xlsx"))
    assert column(t, "spent (seconds)") == [7200, None, 3600]  # a sum stays 3 hours
    assert column(t, "done") == [True, None, False]
    joined = " ".join(notes)
    assert "merged cells B2:B3 hold a time: it stays in the first row of the merge only" in joined
    assert "merged cells C2:C3 hold a duration: it stays in the first row of the merge only" in joined
    assert "merged cells D2:D3 hold true or false: it stays in the first row of the merge only" in joined


def test_hidden_rows_and_columns_are_imported_with_a_note(tmp_path):
    body = '<cols><col min="2" max="2" hidden="1"/></cols>' + rows(
        [["item", "cost", "qty"], ["a", 1.5, 2], ["b", 2.5, 3]], hidden={3}
    )
    t, notes = read(Book().sheet("S", body).write(tmp_path / "h.xlsx"))
    assert t.num_rows == 2
    assert "row 3 is hidden in Excel: imported" in " ".join(notes)
    assert "column cost is hidden in Excel: imported" in " ".join(notes)


def test_rows_beyond_the_stored_size_are_read_and_a_count_that_differs_refuses_the_sheet(tmp_path, monkeypatch):
    data = [["item", "qty"], *[[f"i{i}", i] for i in range(50)]]
    p = sheet(tmp_path, data, dimension="A1:B3")  # a program wrote the size wrong
    t, _ = read(p)
    assert t.num_rows == 50
    real = xlsx_scan._scan_sheet

    def one_more(r, s, empty):
        real(r, s, empty)
        s.cells += 1

    monkeypatch.setattr(xlsx_scan, "_scan_sheet", one_more)
    with pytest.raises(
        ReadError, match=r"could not be read completely \(51 rows and 103 filled cells in the file, 51 and 102"
    ):
        read(p)


def test_subtotal_rows_between_groups_are_left_out_with_proof(tmp_path):
    data = [
        ["region", "day", "amount"],
        ["East", F(date(2026, 3, 1), DAY), F(500, MONEY)],
        ["East", F(date(2026, 3, 2), DAY), F(250.5, MONEY)],
        ["Subtotal East", None, ("", "<f>SUBTOTAL(9,C2:C3)</f><v>750.5</v>")],
        ["West", F(date(2026, 3, 1), DAY), F(100, MONEY)],
        ["Total for West", None, ("", "<f>SUBTOTAL(9,C5:C5)</f><v>100</v>")],
        ["Total", None, ("", "<f>SUBTOTAL(9,C2:C6)</f><v>850.5</v>")],
    ]
    t, notes = read(sheet(tmp_path, data))
    assert column(t, "region") == ["East", "East", "West"]
    assert str(t.schema.field("day").type) == "date32[day]"
    joined = " ".join(notes)
    assert "2 rows labelled as subtotals (Subtotal East, Total for West) were left out" in joined
    assert "the last row, labelled Total, was left out" in joined


def test_a_subtotal_over_filtered_rows_adds_up_only_the_rows_shown(tmp_path):
    data = [
        ["region", "amount"],
        ["East", F(500, MONEY)],
        ["East (returned)", F(40, MONEY)],  # hidden by a filter
        ["East", F(250.5, MONEY)],
        ["Subtotal East", ("", "<f>SUBTOTAL(109,B2:B4)</f><v>750.5</v>")],
        ["West", F(100, MONEY)],
        ["Subtotal West", ("", "<f>SUBTOTAL(109,B6:B6)</f><v>100</v>")],
    ]
    t, notes = read(sheet(tmp_path, data, hidden={3}))
    assert column(t, "region") == ["East", "East (returned)", "East", "West"]  # the hidden row is data
    assert "1 of them add up only the rows shown in Excel" in " ".join(notes)


def test_the_same_report_saved_as_csv_waits_since_the_hidden_row_is_not_in_it(tmp_path, catalog):
    d = tmp_path / "csv"
    d.mkdir()
    (d / "report.csv").write_text(
        "region,amount\nEast,500.00\nEast (returned),40.00\nEast,250.50\nSubtotal East,750.50\nWest,100.00\n"
        "Subtotal West,100.00\n"
    )
    catalog.add_folder(d)
    [r] = catalog.import_folder(d)
    assert r.outcome == "waiting" and r.question["kind"] == "subtotal_rows"
    assert "Subtotal East: amount 750.5 in the row, 790.5 in the rows of its group" in r.question["text"]
    [res] = catalog.answer(r.source_id, "drop")
    assert res.outcome == "created" and len(catalog.read_table(res.table)) == 4


def test_an_excel_table_member_reads_only_its_range(tmp_path):
    data = [["sku", "qty", None, "city", "n"], ["A1", 3, None, "Oslo", 1], ["B2", 4, None, "Rome", 2]]
    p = Book().sheet("S", rows(data), tables=[("Stock", "A1:B3"), ("Cities", "D1:E3")]).write(tmp_path / "t.xlsx")
    t, _ = read(p, "S/Cities")
    assert t.schema.names == ["city", "n"] and column(t, "city") == ["Oslo", "Rome"]


def test_add_folder_imports_each_sheet_as_a_table_of_the_workbooks_namespace(tmp_path, catalog):
    root = tmp_path / "data"
    book = (
        Book()
        .sheet("Sales", rows([["region", "amount"], ["East", F(5, MONEY)], ["West", F(7.5, MONEY)]]))
        .sheet("Old", rows([["a"], [1]]), state="hidden")
    )
    book.write(root / "Shop Book.xlsx")
    (root / "~$Shop Book.xlsx").write_bytes(b"\x00" * 165)
    catalog.add_folder(root)
    [r] = catalog.import_folder(root)
    assert (r.table, r.outcome) == ("shop_book.shop_book", "created")
    assert "Shop Book.xlsx is open in Excel; this import has its last saved version" in r.notes
    got = catalog.read_table("shop_book.shop_book")
    assert got["amount"].tolist() == [decimal.Decimal("5.00"), decimal.Decimal("7.50")]
    # a sheet that did not change is not written again when another one did
    before = len(catalog.iceberg.load_table(("shop_book", "shop_book")).snapshots())
    book.sheet("New", rows([["x"], [1]]))
    book.write(root / "Shop Book.xlsx")
    catalog.scan(apply=True)
    assert len(catalog.iceberg.load_table(("shop_book", "shop_book")).snapshots()) == before
    catalog.add_folder(root)
    assert {x.table: x.outcome for x in catalog.import_folder(root)} == {"shop_book.new": "created"}


def test_a_sheet_removed_from_the_workbook_is_missing(tmp_path, catalog):
    root = tmp_path / "data"
    Book().sheet("A", rows([["x"], [1]])).sheet("B", rows([["y"], [2]])).write(root / "w.xlsx")
    catalog.add_folder(root)
    catalog.import_folder(root)
    Book().sheet("A", rows([["x"], [1]])).write(root / "w.xlsx")
    report = catalog.scan()
    assert any("B" in x for x in report["missing"])


def test_line_breaks_inside_cells_are_counted_as_rows_not_lines(tmp_path):
    data = [
        ["Orders report\nOctober 2026"],  # a title cell with a break
        [],
        ["Order\nID", "Ship to", "amount"],  # a header with a break
        ["1001", "1 Main St\nFlat 2\nSpringfield", F(500, MONEY)],
        ["1002", "9 Elm Rd\u2028Back door", F(40, MONEY)],  # hidden by a filter; U+2028 is no line end
        ["1003", "4 Oak Ave\r\nUnit 7", F(250.5, MONEY)],
        ["Subtotal October", None, ("", "<f>SUBTOTAL(109,C4:C6)</f><v>750.5</v>")],
        ["1004", "2 Pine Ct\nRear", F(100, MONEY)],
    ]
    t, notes = read(sheet(tmp_path, data, hidden={5}))
    assert t.schema.names == ["Order ID", "Ship to", "amount"]
    assert column(t, "Order ID") == [1001, 1002, 1003, 1004]
    assert t.column("Ship to").to_pylist()[0] == "1 Main St\nFlat 2\nSpringfield"
    assert t.column("Ship to").to_pylist()[1] == "9 Elm Rd\u2028Back door"
    joined = " ".join(notes)
    assert "the header is row 3" in joined and "the 2 rows above it were left out" in joined
    assert "1 row labelled as a subtotal (Subtotal October) was left out" in joined
    assert "add up only the rows shown in Excel" in joined
    assert "row 5 is hidden in Excel" in joined
    assert "column names with a line break ('Order\\nID') are written on one line (Order ID)" in joined


def test_a_time_of_day_format_on_24_hours_or_more_is_a_duration_never_a_day_of_1900(tmp_path):
    data = [
        ["task", "spent", "starts"],
        ["a", F(0.5, "h:mm"), F(0.5, "h:mm")],
        ["b", F(1.15, "h:mm"), F(0.25, "h:mm")],  # 27:36, shown by Excel as 3:36
        ["c", F(1, "h:mm"), F(0, "h:mm")],  # exactly 24 hours; and midnight
        ["d", F(0, "h:mm"), F(0.75, "h:mm")],
    ]
    t, notes = read(sheet(tmp_path, data))
    assert column(t, "spent") == ["12:00", "27:36", "24:00", "0:00"]
    assert column(t, "spent (seconds)") == [43200, 99360, 86400, 0]
    assert "1900" not in " ".join(str(v) for v in column(t, "spent"))
    assert any(
        "column spent: the format shows times of day (h:mm), but 2 values are 24 hours or more (Excel shows 3:36 "
        "for 27:36), so the column holds durations" in n
        for n in notes
    )
    assert str(t.schema.field("starts").type) == "time64[us]"  # all under 24 hours: times of day


@pytest.mark.parametrize("date1904", [False, True])
def test_a_date_and_time_shown_as_a_time_only_is_a_date_with_its_time(tmp_path, date1904):
    # a till export: the cells hold the date and time, the format shows the time only
    shift = 1462 if date1904 else 0  # the same days in a 1904 workbook
    data = [["sale", "at"], ["a", F(46000.5 - shift, "h:mm")], ["b", F(46001.25 - shift, "h:mm")]]
    path = tmp_path / "till.xlsx"
    Book(date1904=date1904).sheet("S", rows(data)).write(path)
    t, notes = read(path)
    assert column(t, "at") == [datetime(2025, 12, 9, 12, 0), datetime(2025, 12, 10, 6, 0)]
    assert "at (seconds)" not in t.schema.names
    assert any(
        "column at: Excel shows only the time (h:mm), but the cells hold the date as well (2025-12-09 12:00:00): "
        "kept as dates with times" in n
        for n in notes
    )


@pytest.mark.parametrize("date1904", [False, True])
def test_under_a_time_format_small_values_are_durations_and_a_mix_with_dates_waits(tmp_path, date1904):
    times = [["shift", "length"], ["a", F(0.5, "h:mm")], ["b", F(1.15, "h:mm")], ["c", F(999.5, "h:mm")]]
    path = tmp_path / "shifts.xlsx"
    Book(date1904=date1904).sheet("S", rows(times)).write(path)
    t, _ = read(path)
    assert column(t, "length") == ["12:00", "27:36", "23988:00"]  # under 1000 days: lengths of time
    assert column(t, "length (seconds)") == [43200, 99360, 86356800]

    for mixed in (
        [["x", "at"], ["a", F(0.5, "h:mm")], ["b", F(46000.5, "h:mm")]],  # a time of day and a full date
        [["x", "at"], ["a", F(5000.5, "h:mm")], ["b", F(6000.25, "h:mm")]],  # between the two limits
        [["x", "at"], ["a", F(2.5, "h:mm")], ["b", F(46000.5, "h:mm")]],  # a duration and a full date
    ):
        Book(date1904=date1904).sheet("S", rows(mixed)).write(path)
        with pytest.raises(NeedsAnswer) as e:
            read(path)
        q = e.value.question
        assert (q["kind"], q["column"], q["recommended"]) == ("sheet_clock", "at", None)
        assert {c["id"] for c in q["choices"]} == {"dates", "durations", "text"}
        for choice in ("dates", "durations", "text"):  # every choice ends the waiting
            t, notes = read(path, answers={("sheet_clock", "at"): choice})
            assert any("as you answered" in n and "column at:" in n for n in notes)
            kind = str(t.schema.field("at").type)
            assert kind == {"dates": "timestamp[us]", "durations": "string", "text": "string"}[choice]
    t, _ = read(path, answers={("sheet_clock", "at"): "text"})
    assert column(t, "at") == ["12:00", "12:00"]


def test_a_bracket_duration_format_stays_a_duration_whatever_its_size(tmp_path):
    data = [["job", "spent"], ["a", F(46000.5, "[h]:mm")], ["b", F(0.25, "[h]:mm")]]
    t, _ = read(sheet(tmp_path, data))
    assert column(t, "spent") == ["1104012:00", "6:00"]
    assert column(t, "spent (seconds)") == [46000.5 * 86400, 21600]


def test_an_error_answer_holds_for_its_column_and_a_new_column_asks_again(tmp_path, catalog):
    root = tmp_path / "data"
    week1 = [["item", "amount", "cost"], ["a", E("#REF!"), 1.5], ["b", 2.25, 3.5]]
    Book().sheet("S", rows(week1)).write(root / "week.xlsx")
    catalog.add_folder(root)
    [r] = catalog.import_folder(root)
    assert (r.outcome, r.question["kind"], r.question["column"]) == ("waiting", "sheet_errors", "amount")
    [res] = catalog.answer(r.source_id, "empty")
    assert res.outcome == "created"
    assert catalog.import_source(r.source_id).outcome == "unchanged"  # the same file: the answer holds
    week2 = [["item", "amount", "cost"], ["a", E("#REF!"), E("#DIV/0!")], ["b", 2.25, 3.5]]
    Book().sheet("S", rows(week2)).write(root / "week.xlsx")
    catalog.scan(apply=True)
    src = catalog.source(r.source_id)
    assert src["status"] == "waiting" and src["question"]["column"] in ("amount", "cost")
    asked = {src["question"]["column"]}
    [res] = catalog.answer(r.source_id, "empty")
    if res.outcome == "waiting":  # the file changed, so each column is asked for again, one at a time
        asked.add(res.question["column"])
        [res] = catalog.answer(r.source_id, "empty")
    assert asked == {"amount", "cost"} and res.outcome in ("updated", "created")
    assert catalog.query_json("SELECT cost FROM week.week ORDER BY item")["rows"] == [
        [None],
        ["3.50"],
    ]  # an exact amount


def test_a_code_held_as_text_with_more_than_15_digits_stays_text(tmp_path):
    data = [
        ["parcel", "tracking"],
        ["a", "123456789012345678901"],  # 21 digits, a text cell in Excel
        ["b", "1234567890123456"],
        ["c", "9876543210987654321098765432109876543210"],  # 40 digits
    ]
    t, notes = read(sheet(tmp_path, data))
    assert str(t.schema.field("tracking").type) == "string"
    assert column(t, "tracking") == [r[1] for r in data[1:]]
    assert any("column tracking: codes of more than 15 digits, held as text in Excel" in n for n in notes)


def test_a_workbook_saved_while_it_is_read_is_read_again_or_refused(tmp_path, monkeypatch):
    p = sheet(tmp_path, [["item", "qty"], ["a", 1]])
    newer = Book().sheet("S", rows([["item", "qty"], ["a", 1], ["b", 2]]))
    real = xlsx_read._cells
    saves = []

    def saved_meanwhile(ws, epoch):
        out = real(ws, epoch)
        if len(saves) < times:
            saves.append(1)
            newer.sheets[0].body = rows([["item", "qty"], ["a", 1], ["b", 2 + len(saves)]])
            newer.write(p)  # Excel saves the file while it is read
        return out

    monkeypatch.setattr(xlsx_read, "_cells", saved_meanwhile)
    times = 1
    t, _ = read(p)
    assert column(t, "qty") == [1, 3]  # the version saved meanwhile, read whole
    saves.clear()
    times = 2
    with pytest.raises(ReadError, match="changed while it was read .*import it again when it is saved"):
        read(p)
