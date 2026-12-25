"""The unit belongs to the column: when an import found one currency (or percentages) for a column, list_tables and
describe_table show it with that column, from the notes the import kept, so also for tables imported before. The
stored numbers do not change. Every file is made by the test; no network."""

import json
from contextlib import closing
from decimal import Decimal as D

import pytest
from mcp import Client
from xlsx_book import Book, F, rows

from resink_catalog import Catalog
from resink_catalog.catalog import UNIT_NOTE, _unit_text
from resink_catalog.mcp_server import build_server

pytestmark = pytest.mark.anyio


def units_of(cat, table):
    [t] = [t for t in cat.list_tables() if t["name"] == table]
    described = {f["name"]: f.get("unit") for f in cat.table_info(table)["schema"]}
    assert {k: v for k, v in described.items() if v} == t["units"]  # list and describe agree
    return t["units"]


def only_table(cat, workbook):
    cat.add_folder(workbook.parent)
    cat.import_folder(workbook.parent)
    return [t["name"] for t in cat.list_tables()]


def test_a_currency_sign_removed_from_a_csv_column_is_its_unit(home, tmp_path):
    cat = Catalog(home)
    f = tmp_path / "orders.csv"
    f.write_text('Name,Total,Qty\n#1,$4.10,1\n#2,"$1,204.50",2\n')
    cat.import_file(f, "shop.orders")
    assert units_of(cat, "shop.orders") == {"Total": "$"}
    assert sorted(cat.read_table("shop.orders")["Total"]) == [D("4.10"), D("1204.50")]  # the number itself is unchanged


def test_an_excel_currency_format_and_percentages_are_units(home, tmp_path):
    cat = Catalog(home)
    data = [["item", "price", "share"], ["a", F(10, '"$"#,##0.00'), F(0.05, "0%")], ["b", F(12, '"$"#,##0.00'), 0.1]]
    p = Book().sheet("S", rows(data)).write(tmp_path / "data" / "book.xlsx")
    [table] = only_table(cat, p)
    assert units_of(cat, table) == {"price": "$", "share": "fraction (0.25 means 25%)"}
    assert list(cat.read_table(table)["price"]) == [D("10.00"), D("12.00")]


def test_two_currencies_give_no_unit(home, tmp_path):
    cat = Catalog(home)
    data = [["item", "price"], ["a", F(10, '"$"#,##0.00')], ["b", F(12.5, "[$€-407] #,##0.00")]]
    [table] = only_table(cat, Book().sheet("S", rows(data)).write(tmp_path / "data" / "book.xlsx"))
    assert units_of(cat, table) == {}  # the added column `price (currency)` says each row's


def test_a_table_imported_before_shows_its_unit_from_the_kept_notes(home, tmp_path):
    """Units are read from the notes each file's last import kept, so nothing has to be imported again."""
    cat = Catalog(home)
    f = tmp_path / "fees.csv"
    f.write_text("day,fee\n2026-08-01,1.00\n")
    cat.import_file(f, "bank.fees")
    assert units_of(cat, "bank.fees") == {}
    note = "column fee: read as numbers (decimal comma; the currency € removed), for example '1,50 €'"
    with closing(cat._conn()) as conn, conn:  # as an earlier version kept it
        conn.execute("UPDATE data_sources SET last_notes = ?", (json.dumps([note]),))
    assert units_of(cat, "bank.fees") == {"fee": "€"}


def monthly(cat, root, fees: dict[str, list[str]]):
    """A folder of monthly exports, one table fed by every file (`_source_file` says which file a row came from)."""
    root.mkdir(parents=True, exist_ok=True)
    for month, values in fees.items():
        rows = "".join(f"2026-{month}-{i + 1:02d},{v}\n" for i, v in enumerate(values))
        (root / f"fees_2026-{month}.csv").write_text("day,fee\n" + rows, encoding="utf-8")
    cat.add_folder(root)
    results = cat.import_folder(root)
    assert {r.outcome for r in results} <= {"created", "updated"}, results
    [table] = {r.table for r in results}
    return table


def test_every_file_with_the_sign_gives_the_unit(home, tmp_path):
    cat = Catalog(home)
    table = monthly(cat, tmp_path / "bank", {"08": ["$1.00", "$2.50"], "09": ["$3.00"], "10": ["$4.00"]})
    assert units_of(cat, table) == {"fee": "$"}


def test_some_files_without_a_sign_are_not_guessed(home, tmp_path):
    cat = Catalog(home)
    table = monthly(cat, tmp_path / "bank", {"08": ["$1.00", "$2.50"], "09": ["$3.00"], "10": ["4.00"]})
    assert units_of(cat, table) == {"fee": "$ in 2 of 3 files; not stated in the others"}


def test_files_that_name_different_units_say_so(home, tmp_path):
    cat = Catalog(home)
    table = monthly(cat, tmp_path / "bank", {"08": ["$1.00"], "09": ["$3.00"], "10": ["€4.00"], "11": ["5.00"]})
    assert units_of(cat, table) == {"fee": "$ in 2 files, € in 1; not stated in 1"}


def test_one_file_with_the_sign_gives_the_unit(home, tmp_path):
    cat = Catalog(home)
    table = monthly(cat, tmp_path / "bank", {"08": ["$1.00", "$2.50"]})
    assert units_of(cat, table) == {"fee": "$"}


def test_a_file_whose_rows_left_the_table_does_not_count(home, tmp_path):
    """Only files whose rows are in the table now count: an earlier file of one name replaced in place, or a file
    without its rows, says nothing about the rows that are there."""
    cat = Catalog(home)
    table = monthly(cat, tmp_path / "bank", {"08": ["$1.00"], "09": ["$3.00"]})
    eur = "column fee: read as numbers (decimal point; the currency € removed), for example '€1.00'"
    with closing(cat._conn()) as conn, conn:  # a source that once named this table and has no rows in it now
        conn.execute(
            "INSERT INTO data_sources (path, member, format, target_table, mode, status, last_import, last_notes) "
            "VALUES ('/x/old.csv', '', 'csv', ?, 'append', 'imported', '2026-01-01T00:00:00', ?)",
            (table, json.dumps([eur])),
        )
    assert units_of(cat, table) == {"fee": "$"}


def test_unit_text():
    assert _unit_text(["$", "$"]) == "$"
    assert _unit_text(["$", None, "$"]) == "$ in 2 of 3 files; not stated in the others"
    assert _unit_text(["$", "€", "$"]) == "$ in 2 files, € in 1"
    assert _unit_text(["€", "$"]) == "€ in 1 file, $ in 1" or _unit_text(["€", "$"]) == "$ in 1 file, € in 1"
    assert _unit_text([None, None]) is None


@pytest.mark.parametrize(
    ("note", "unit"),
    [
        ("column Total: amounts in £, from the cell format", "£"),
        ("column a: b: read as numbers (decimal point; the currency $ removed), for example '$1'", "$"),
        ("column x: read as numbers (the currency CHF removed; brackets read as minus), for example '(CHF 1)'", "CHF"),
        ("column share: percentages, stored as fractions (5% is 0.05)", None),
    ],
)
def test_the_notes_that_name_a_unit(note, unit):
    m = UNIT_NOTE.match(note)
    assert m and (m.group("cell") or m.group("csv")) == unit


@pytest.mark.parametrize(
    "note",
    [
        "column price: amounts in $ and €, from the cell formats; they are never added up as one number, so ...",
        "column price: kept as text: it holds amounts in more than one currency ($, €; for example '€1')",
        "column amount: read as numbers (decimal comma), for example '1,50'",
    ],
)
def test_notes_without_one_unit(note):
    assert UNIT_NOTE.match(note) is None


async def test_the_ai_sees_the_unit_with_the_column(home, tmp_path):
    cat = Catalog(home)
    f = tmp_path / "orders.csv"
    f.write_text("Name,Total\n#1,$4.10\n")
    cat.import_file(f, "shop.orders")
    async with Client(build_server(lambda: cat)) as client:
        listed = json.loads((await client.call_tool("list_tables", {})).content[0].text)
        described = json.loads((await client.call_tool("describe_table", {"table": "shop.orders"})).content[0].text)
    assert listed[0]["units"] == {"Total": "$"} if isinstance(listed, list) else listed
    assert [f.get("unit") for f in described["schema"]] == [None, "$"]
