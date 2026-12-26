"""Amounts are stored exactly: a number column with a fraction of at most 4 digits becomes a decimal, its scale the
most digits in the export (at least 2); sums are exact and come back as text with the column's type."""

from decimal import Decimal as D
from pathlib import Path

import pytest

from resink_catalog import readers
from resink_catalog.catalog import Catalog
from resink_catalog.readers import read_csv_notes


@pytest.fixture
def catalog(tmp_path):
    c = Catalog(tmp_path / "home")
    yield c
    c.close()


def put(d: Path, name: str, text: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")
    return d / name


def load(cat, d):
    cat.add_folder(d)
    return {Path(r.path).name: r for r in cat.import_folder(d)}


def types(cat, table):
    return {f["name"]: f["type"] for f in cat.table_info(table)["schema"]}


def test_amounts_are_exact_and_a_sum_has_no_binary_noise(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders.csv", "Name,Total,Qty\n#1,0.10,1\n#2,0.20,2\n#3,10,3\n")
    (r,) = load(catalog, d).values()
    assert r.outcome == "created" and "column Total: exact amounts, stored as decimal(18,2)" in r.notes
    assert types(catalog, r.table)["Total"] == "decimal(18, 2)" and types(catalog, r.table)["Qty"] == "long"
    res = catalog.query_json(f'SELECT sum("Total") AS s, sum("Total") = 10.30 AS same, sum("Qty") AS n FROM {r.table}')
    assert res["types"] == ["decimal(38,2)", "boolean", "decimal(38,0)"]
    assert res["rows"] == [["10.30", True, 6]]  # text, exactly; a double would give 10.299999999999999


def test_whole_numbers_stay_whole_and_five_fraction_digits_stay_a_double(tmp_path):
    p = put(tmp_path, "f.csv", "units,rate\n3,0.123456\n4,1.5\n")
    t, notes = read_csv_notes(p)
    assert str(t.column("units").type) == "int64" and str(t.column("rate").type) == "double"
    assert not [n for n in notes if "exact" in n]


def test_the_scale_is_the_most_digits_in_the_export(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-08.csv", "Name,Total,Rate\n#1,10,0.5\n#2,25,0.25\n")
    put(d, "orders_2026-09.csv", "Name,Total,Rate\n#3,7.25,0.0825\n")
    res = load(catalog, d)
    assert {r.outcome for r in res.values()} == {"created", "updated"}, [r.error for r in res.values()]
    (table,) = {r.table for r in res.values()}
    assert types(catalog, table) | {"_source_file": ""} == {
        "Name": "string",
        "Total": "decimal(18, 2)",
        "Rate": "decimal(18, 4)",
        "_source_file": "",
    }
    assert not [n for r in res.values() for n in r.notes if "instead of" in n]  # no column had to change
    rows = catalog.query_json(f'SELECT "Total", "Rate" FROM {table} ORDER BY "Name"')["rows"]
    assert rows == [["10.00", "0.5000"], ["25.00", "0.2500"], ["7.25", "0.0825"]]


def test_more_digits_later_change_the_decimal_exactly(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "prices_2026-07.csv", "sku,price\nA0,1.00\n")
    put(d, "prices_2026-08.csv", "sku,price\nA1,12.50\nB2,3.99\n")
    load(catalog, d)
    put(d, "prices_2026-09.csv", "sku,price\nC3,0.12345\n")
    res = load(catalog, d)
    r = res["prices_2026-09.csv"]
    assert r.outcome == "updated", r.error
    assert any("decimal(18,5) instead of decimal(18,2)" in n and "exactly the same" in n for n in r.notes)
    got = catalog.query_json(f"SELECT price FROM {r.table} ORDER BY sku")["rows"]
    assert got == [["1.00000"], ["12.50000"], ["3.99000"], ["0.12345"]]


def test_a_table_of_doubles_from_an_earlier_version_keeps_them_with_a_note(catalog, tmp_path, monkeypatch):
    d = tmp_path / "shop"
    put(d, "orders_2026-07.csv", "Name,Total\n#0,1.25\n")
    put(d, "orders_2026-08.csv", "Name,Total\n#1,10.50\n")
    monkeypatch.setattr(readers, "DECIMAL_DIGITS", -1)  # as an earlier version read amounts: doubles
    load(catalog, d)
    monkeypatch.undo()
    put(d, "orders_2026-09.csv", "Name,Total\n#2,7.25\n")
    r = load(catalog, d)["orders_2026-09.csv"]
    assert r.outcome == "updated", r.error
    assert types(catalog, r.table)["Total"] == "double"
    assert any("column Total: stored as an approximate number" in n and "into a new data set" in n for n in r.notes)


def test_shop_arithmetic_on_amounts_is_exact_and_does_not_overflow(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "lines.csv", "sku,Quantity,Price\nA1,3,19.99\nB2,1200,1999999.99\n")
    (r,) = load(catalog, d).values()
    res = catalog.query_json(
        f'SELECT sum("Quantity" * "Price") AS v, sum("Price" * 0.0825) AS tax, avg("Price") AS a FROM {r.table}'
    )
    v, tax, _ = res["rows"][0]
    assert D(v) == 3 * D("19.99") + 1200 * D("1999999.99")  # 2400000047.97, exactly
    assert D(tax) == (D("19.99") + D("1999999.99")) * D("0.0825")
    assert res["types"][0].startswith("decimal") and res["types"][2] == "double"  # an average is approximate


@pytest.mark.parametrize("first", ["rates_2026-08.csv", "rates_2026-09.csv"])
def test_five_digits_in_another_file_of_the_export_keep_the_column_as_before_in_any_order(tmp_path, first):
    cat = Catalog(tmp_path / "home")
    try:
        d = tmp_path / "shop"
        put(d, "rates_2026-08.csv", "day,rate\n2026-08-01,0.25\n")
        put(d, "rates_2026-09.csv", "day,rate\n2026-09-01,0.12345\n")
        cat.add_folder(d)
        ids = {Path(s["path"]).name: s["id"] for s in cat.sources()}
        for name in sorted(ids, key=lambda n: n != first):
            r = cat.import_source(ids[name])
            assert r.outcome in ("created", "updated"), r.error
        assert types(cat, r.table)["rate"] == "double"
    finally:
        cat.close()


def test_a_total_row_and_title_lines_keep_the_amounts_exact(tmp_path):
    t, notes = read_csv_notes(put(tmp_path, "total.csv", "sku,amount,qty\nA1,12.50,1\nB2,7.25,2\nTotal,19.75,3\n"))
    assert any("labelled Total, was left out" in n for n in notes)
    assert t.column("amount").to_pylist() == [D("12.50"), D("7.25")]
    title = "Stock count - 31 Oct 2026,,\n,,\nsku,amount,qty\nA1,12.50,1\nB2,7.25,2\n\n"
    t, notes = read_csv_notes(put(tmp_path, "title.csv", title))
    assert any("the header is line 3" in n for n in notes)
    assert t.column("amount").to_pylist() == [D("12.50"), D("7.25")]


def test_a_file_whose_values_as_written_cannot_be_read_again_says_its_amounts_are_approximate(tmp_path, monkeypatch):
    real = readers._duck_csv

    def fewer(path, **options):  # the second read, as text, gives another number of rows
        t = real(path, **options)
        return t.slice(1) if options.get("all_varchar") else t

    monkeypatch.setattr(readers, "_duck_csv", fewer)
    t, notes = read_csv_notes(put(tmp_path, "f.csv", "sku,amount\nA1,12.50\nB2,7.25\n"))
    assert str(t.column("amount").type) == "double"
    assert any(n.startswith("column amount: stored as an approximate number (a double), not exactly") for n in notes)


def test_a_leading_or_trailing_point_is_a_plain_number(tmp_path):
    t, notes = read_csv_notes(put(tmp_path, "f.csv", "x,y\n.99,5.\n1.50,1.25\n"))
    assert t.column("x").to_pylist() == [D(".99"), D("1.50")] and str(t.column("x").type) == "decimal128(18, 2)"
    assert t.column("y").to_pylist() == [D("5"), D("1.25")] and str(t.column("y").type) == "decimal128(18, 2)"


@pytest.mark.parametrize("value,stored", [("1E-3", "0.001"), ("1.5E3", "1500.000")])
def test_an_exponent_into_a_decimal_column_is_its_exact_value(catalog, tmp_path, value, stored):
    d = tmp_path / "shop"
    put(d, "prices_2026-07.csv", "sku,price\nA0,1.00\n")
    put(d, "prices_2026-08.csv", "sku,price\nA1,12.125\n")
    load(catalog, d)
    put(d, "prices_2026-09.csv", f"sku,price\nC3,{value}\n")
    r = load(catalog, d)["prices_2026-09.csv"]
    assert r.outcome == "updated", r.error
    assert catalog.query_json(f"SELECT price FROM {r.table} WHERE sku = 'C3'")["rows"] == [[stored]]


def test_a_value_no_decimal_holds_into_a_decimal_column_waits_and_is_never_rounded(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "prices_2026-07.csv", "sku,price\nA0,1.00\n")
    put(d, "prices_2026-08.csv", "sku,price\nA1,12.50\n")
    load(catalog, d)
    put(d, "prices_2026-09.csv", "sku,price\nC3,1234567890123456789012345678901234567.5\n")
    r = load(catalog, d)["prices_2026-09.csv"]
    assert r.outcome == "waiting" and r.question["kind"] == "type_change", r.error
    assert [c["id"] for c in r.question["choices"]] == ["own_table"] and r.question["recommended"] is None
    table = "shop.prices"
    assert catalog.query_json(f"SELECT price FROM {table} ORDER BY sku")["rows"] == [["1.00"], ["12.50"]]
    (done,) = catalog.answer(r.source_id, "own_table")
    assert done.outcome == "created" and done.table != table, done.error
    assert types(catalog, done.table)["price"] == "double" and types(catalog, table)["price"] == "decimal(18, 2)"
    assert catalog.questions() == []
