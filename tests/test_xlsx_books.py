"""A workbook per month (`sales_2026-08.xlsx`, `sales_2026-09.xlsx`): the most common Excel export. Workbooks whose
names differ only by the period are an export, as CSV files are: one table, each sheet appended, with the CSV rules
(half of the columns, repeats, Total rows). Every workbook is built in the test (tests/xlsx_book.py); no real data."""

from __future__ import annotations

from pathlib import Path

from xlsx_book import Book, rows

HEAD = ["order", "shop", "amount"]


def month(tag: str, n: int = 3, start: int = 0) -> list[list]:
    return [HEAD] + [[f"{tag}{i}", "Main", 10.5 + i] for i in range(start, start + n)]


def book(path: Path, **sheets: list[list]) -> Path:
    b = Book()
    for name, data in sheets.items():
        b.sheet(name.replace("_", " "), rows(data))
    return b.write(path)


def planned(catalog, root: Path) -> dict:
    return {(Path(s["path"]).name, s["member"]): (s["target_table"], s["mode"]) for s in catalog.add_folder(root)}


def imported(catalog, root: Path) -> list:
    results = catalog.import_folder(root)
    assert all(r.outcome in ("created", "updated", "unchanged") for r in results), [
        (r.source, r.outcome, r.error) for r in results
    ]
    return results


def test_a_workbook_per_month_with_one_sheet_is_one_table_named_after_the_files(tmp_path, catalog):
    root = tmp_path / "data"
    for m in ("08", "09", "10"):
        book(root / f"sales_2026-{m}.xlsx", Sheet1=month(f"m{m}-"))
    assert set(planned(catalog, root).values()) == {("sales.sales", "append")}
    imported(catalog, root)
    got = catalog.query_json("SELECT _source_file, count(*) FROM sales.sales GROUP BY 1 ORDER BY 1")["rows"]
    assert got == [[f"sales_2026-{m}.xlsx#Sheet1", 3] for m in ("08", "09", "10")]


def test_a_single_workbook_with_one_sheet_of_data_is_named_after_the_file(tmp_path, catalog):
    root = tmp_path / "data"
    book(root / "sales_2026.xlsx", Sheet1=month("a"))
    Book().sheet("Cover", rows([["Fernhill"], ["Sales"]])).sheet("Data", rows(month("b"))).write(root / "report.xlsx")
    plan = planned(catalog, root)
    assert plan[("sales_2026.xlsx", "Sheet1")] == ("sales_2026.sales_2026", "overwrite")
    assert plan[("report.xlsx", "Data")] == ("report.report", "overwrite")


def test_a_workbook_per_month_with_two_sheets_gives_a_table_per_sheet(tmp_path, catalog):
    root = tmp_path / "data"
    for m in ("08", "09"):
        items = [["order", "sku", "qty"], [f"m{m}-0", "00412", 2], [f"m{m}-1", "00418", 1]]
        book(root / f"sales_2026-{m}.xlsx", Orders=month(f"m{m}-"), Items=items)
    assert planned(catalog, root) == {
        ("sales_2026-08.xlsx", "Orders"): ("sales.orders", "append"),
        ("sales_2026-09.xlsx", "Orders"): ("sales.orders", "append"),
        ("sales_2026-08.xlsx", "Items"): ("sales.items", "append"),
        ("sales_2026-09.xlsx", "Items"): ("sales.items", "append"),
    }
    imported(catalog, root)
    assert catalog.query_json("SELECT count(*) FROM sales.orders")["rows"] == [[6]]
    assert catalog.query_json("SELECT count(DISTINCT _source_file) FROM sales.items")["rows"] == [[2]]


def test_a_sheet_named_by_its_month_matches_the_next_months_sheet(tmp_path, catalog):
    root = tmp_path / "data"
    book(root / "sales_2026-08.xlsx", Aug_2026=month("a"), Notes=[["note"], ["x"], ["y"]])
    book(root / "sales_2026-09.xlsx", Sep_2026=month("s"), Notes=[["note"], ["z"], ["w"]])
    plan = planned(catalog, root)
    assert plan[("sales_2026-08.xlsx", "Aug 2026")] == ("sales.sales", "append")
    assert plan[("sales_2026-09.xlsx", "Sep 2026")] == ("sales.sales", "append")
    assert plan[("sales_2026-08.xlsx", "Notes")] == ("sales.notes", "append")


def test_the_csv_rules_hold_repeats_total_rows_and_half_of_the_columns(tmp_path, catalog):
    root = tmp_path / "data"
    aug = month("o", 3) + [["Total", None, 34.5]]  # a Total row: its sum proves it
    sep = [[*HEAD, "note"]] + [[f"o{i}", "Main", 10.5 + i, "gift" if i == 3 else None] for i in (2, 3, 4)]
    book(root / "sales_2026-08.xlsx", Sheet1=aug)
    book(root / "sales_2026-09.xlsx", Sheet1=sep)  # o2 in both months; a column more
    catalog.add_folder(root)
    imported(catalog, root)
    got = catalog.query_json('SELECT "order", note FROM sales.sales ORDER BY 1')["rows"]
    assert got == [["o0", None], ["o1", None], ["o2", None], ["o3", "gift"], ["o4", None]]  # o2 once, no Total


def test_a_new_month_arriving_later_by_a_scan_is_appended(tmp_path, catalog):
    root = tmp_path / "data"
    for m in ("08", "09"):
        book(root / f"sales_2026-{m}.xlsx", Sheet1=month(f"m{m}-"))
    catalog.add_folder(root)
    imported(catalog, root)
    book(root / "sales_2026-10.xlsx", Sheet1=month("m10-"))
    report = catalog.scan(apply=True)
    assert any("sales_2026-10.xlsx" in n for n in report["new"])
    [r] = [r for r in imported(catalog, root) if r.outcome != "unchanged"]
    assert (r.table, r.outcome) == ("sales.sales", "updated")
    assert catalog.query_json("SELECT count(*) FROM sales.sales")["rows"] == [[9]]


def test_the_first_month_imported_alone_is_asked_to_join_when_the_second_arrives(tmp_path, catalog):
    root = tmp_path / "data"
    book(root / "sales_2026-08.xlsx", Sheet1=month("a"))
    catalog.add_folder(root)
    imported(catalog, root)
    assert catalog.query_json("SELECT count(*) FROM sales_2026_08.sales_2026_08")["rows"] == [[3]]
    book(root / "sales_2026-09.xlsx", Sheet1=month("s"))
    catalog.scan(apply=True)
    catalog.import_folder(root)
    catalog.add_folder(root)
    [r] = [r for r in catalog.import_folder(root) if r.outcome == "waiting"]
    assert (r.question["kind"], r.question["recommended"]) == ("join", None)
    assert r.question["text"] == (
        "sales_2026-08.xlsx#Sheet1 is a data set of its own, and sales_2026-09.xlsx#Sheet1 looks like its next month. "
        "Put them together in one data set (sales.sales)?"
    )
    assert [c["id"] for c in r.question["choices"]] == ["join", "separate"]
    [res] = catalog.answer(r.source_id, "join")
    assert (res.table, res.outcome) == ("sales.sales", "updated")
    got = catalog.query_json("SELECT _source_file, count(*) FROM sales.sales GROUP BY 1 ORDER BY 1")["rows"]
    assert got == [["sales_2026-08.xlsx#Sheet1", 3], ["sales_2026-09.xlsx#Sheet1", 3]]


def test_a_csv_month_and_an_excel_month_of_one_export_are_one_table(tmp_path, catalog):
    root = tmp_path / "data"
    root.mkdir()
    (root / "sales_2026-08.csv").write_text("order,shop,amount\na0,Main,10.50\na1,Main,11.50\n", encoding="utf-8")
    book(root / "sales_2026-09.xlsx", Sheet1=month("s"))
    plan = planned(catalog, root)
    assert plan[("sales_2026-08.csv", "")] == plan[("sales_2026-09.xlsx", "Sheet1")] == ("data.sales", "append")
    imported(catalog, root)
    got = catalog.query_json("SELECT _source_file, count(*), sum(amount) FROM data.sales GROUP BY 1 ORDER BY 1")
    assert got["rows"] == [["sales_2026-08.csv", 2, "22.00"], ["sales_2026-09.xlsx#Sheet1", 3, "34.50"]]


def test_a_csv_month_and_an_excel_month_with_other_columns_stay_apart_with_a_note(tmp_path, catalog):
    root = tmp_path / "data"
    root.mkdir()
    for m in ("07", "08"):
        (root / f"sales_2026-{m}.csv").write_text(f"order,shop,amount\nc{m},Main,10.50\n", encoding="utf-8")
    book(root / "sales_2026-09.xlsx", Sheet1=[["sku", "stock", "bin", "weight"], ["00412", 4, "A1", 0.1]])
    plan = planned(catalog, root)
    assert plan[("sales_2026-07.csv", "")] == ("data.sales", "append")
    assert plan[("sales_2026-09.xlsx", "Sheet1")] == ("sales_2026_09.sales_2026_09", "overwrite")
    results = imported(catalog, root)
    [r] = [r for r in results if r.table == "sales_2026_09.sales_2026_09"]
    assert any("not added to the export data.sales" in n for n in r.notes), r.notes


def csv(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def test_file_names_with_a_month_name_are_an_export_for_csv_and_excel(tmp_path, catalog):
    root = tmp_path / "data"
    csv(root / "sales Aug 2026.csv", "order,amount\na1,1.50\n")
    csv(root / "sales Sep 2026.csv", "order,amount\ns1,2.50\n")
    csv(root / "may_orders.csv", "order,amount\nm1,1.00\n")
    csv(root / "june_orders.csv", "order,amount\nj1,2.00\n")
    book(root / "stock_Aug.xlsx", Sheet1=month("a"))
    book(root / "stock_Sep.xlsx", Sheet1=month("s"))
    plan = planned(catalog, root)
    assert plan[("sales Aug 2026.csv", "")] == plan[("sales Sep 2026.csv", "")] == ("data.sales", "append")
    assert plan[("may_orders.csv", "")] == plan[("june_orders.csv", "")] == ("data.orders", "append")
    assert plan[("stock_Aug.xlsx", "Sheet1")] == plan[("stock_Sep.xlsx", "Sheet1")] == ("stock.stock", "append")
    imported(catalog, root)
    got = catalog.query_json('SELECT _source_file, "order" FROM data.sales ORDER BY 2')["rows"]
    assert got == [["sales Aug 2026.csv", "a1"], ["sales Sep 2026.csv", "s1"]]


def test_month_words_count_only_as_whole_words_and_a_single_file_keeps_its_name(tmp_path, catalog):
    root = tmp_path / "data"
    csv(root / "mark.csv", "order,amount\nx,1.00\n")
    csv(root / "marketing.csv", "order,amount\ny,2.00\n")
    csv(root / "report Aug 2026.csv", "order,amount\nr,3.00\n")  # alone: its own name, as today
    csv(root / "notes_Aug.csv", "order,amount\nn,4.00\n")
    csv(root / "notes_Sep.csv", "sku,stock,bin\n00412,4,A1\n")  # other columns: no export
    plan = planned(catalog, root)
    assert plan[("mark.csv", "")] == ("data.mark", "overwrite")
    assert plan[("marketing.csv", "")] == ("data.marketing", "overwrite")
    assert plan[("report Aug 2026.csv", "")] == ("data.report_aug_2026", "overwrite")
    assert plan[("notes_Aug.csv", "")] == ("data.notes_aug", "overwrite")
    assert plan[("notes_Sep.csv", "")] == ("data.notes_sep", "overwrite")


def test_the_period_of_a_file_named_by_a_month_alone():
    from datetime import date

    from resink_catalog import repeats as rp

    assert rp.period("sales Aug 2026.csv") == (2026, 8, 0)
    assert rp.period("may_orders.csv") is None  # no year: unknown, never guessed
    assert rp.period("may_orders.csv", 2026) == (2026, 5, 0)
    rows_of = {"may_orders.csv": [{"day": date(2026, 5, 3)}], "june_orders.csv": [{"day": date(2026, 6, 1)}]}
    assert rp.name_years(rows_of) == {"may_orders.csv": 2026, "june_orders.csv": 2026}
    assert rp.name_years({"mark.csv": [{"day": date(2026, 5, 3)}]}) == {}
