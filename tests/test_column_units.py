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
from resink_catalog.catalog import UNIT_NOTE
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


def test_files_of_one_table_that_disagree_give_no_unit(home, tmp_path):
    cat = Catalog(home)
    f = tmp_path / "a.csv"
    f.write_text("day,fee\n2026-08-01,$1.00\n")
    cat.import_file(f, "bank.fees")
    usd = "column fee: read as numbers (decimal point; the currency $ removed), for example '$1.00'"
    eur = "column fee: read as numbers (decimal point; the currency € removed), for example '€1.00'"
    with closing(cat._conn()) as conn, conn:
        [(path, fmt, target, mode)] = conn.execute("SELECT path, format, target_table, mode FROM data_sources")
        conn.execute(
            "INSERT INTO data_sources (path, member, format, target_table, mode, status, last_notes) "
            "VALUES (?, 'x', ?, ?, ?, 'imported', ?)",
            (path, fmt, target, mode, json.dumps([eur])),
        )
        conn.execute("UPDATE data_sources SET last_notes = ? WHERE member = ''", (json.dumps([usd]),))
    assert units_of(cat, "bank.fees") == {}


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
