"""Columns filled only on the first line of each order (Created at, Total in a Shopify export): the import says so in a
note and describe_table names them with the column; no value is filled in or changed. The rule is checked on the
acceptance shop's exports, on a table whose columns are simply often empty, and on one-line orders. No network."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pyarrow as pa
import pytest

from resink_catalog import Catalog
from resink_catalog.first_lines import first_line_columns, note, read_note

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))


def orders(lines_per_order: list[int], seed: int = 1) -> pa.Table:
    """An export with one line per item: the order's fields on its first line only."""
    rng = random.Random(seed)
    rows = []
    for i, lines in enumerate(lines_per_order):
        for j in range(lines):
            first = j == 0
            rows.append(
                {
                    "Name": f"#{1001 + i}",
                    "Email": f"c{i}@example.com",  # Shopify repeats it on every line
                    "Created at": f"2026-08-{1 + i % 28:02d} 10:00:00" if first else None,
                    "Total": f"{10 + i}.50" if first else None,
                    "Discount Code": ("SAVE" if rng.random() < 0.3 else None) if first else None,
                    "Notes": None,
                    "Lineitem name": f"item {j}",
                    "Lineitem quantity": rng.randint(1, 3),
                }
            )
    return pa.Table.from_pylist(rows)


def test_a_shopify_style_export_names_the_order_fields():
    key, cols = first_line_columns(orders([1, 2, 3, 1, 2, 2, 1, 3, 2, 2] * 3))
    assert key == "Name"
    assert {"Created at", "Total"} <= set(cols)
    assert not {"Email", "Notes", "Lineitem name", "Lineitem quantity"} & set(cols)  # on every line, or never filled


def test_one_line_orders_give_no_note():
    assert first_line_columns(orders([1] * 40)) is None  # no following lines: nothing to prove


def test_a_few_following_lines_prove_nothing():
    assert first_line_columns(orders([1] * 20 + [2, 2])) is None  # 2 following lines: fewer than 3


def test_a_column_simply_often_empty_gives_no_note():
    rng = random.Random(3)
    rows = [
        {"day": f"2026-08-{1 + i // 4:02d}", "sku": f"S{i % 4}", "note": "late" if rng.random() < 0.3 else None}
        for i in range(80)
    ]
    assert first_line_columns(pa.Table.from_pylist(rows)) is None  # empty on first and following lines alike
    rows = [{"id": i, "reference": "x" if i % 3 else None, "amount": 1.0} for i in range(60)]
    assert first_line_columns(pa.Table.from_pylist(rows)) is None  # one line per id: no groups


def test_a_rarely_filled_column_is_not_named_from_too_few_lines():
    t = orders([2] * 10).to_pylist()
    for r in t:
        r["Cancelled at"] = None
    t[0]["Cancelled at"] = "2026-08-02"  # 1 order of 10: 10 empty following lines are no proof
    _, cols = first_line_columns(pa.Table.from_pylist(t))
    assert "Cancelled at" not in cols and "Total" in cols


def test_the_note_names_the_columns_and_the_key_and_reads_back():
    text = note("Name", ["Created at", "Total, net"])
    assert text.startswith("Created at, Total, net are filled only on the first line of each Name;")
    assert "nothing was filled in" in text and text.endswith("Use Name to join the lines.")
    assert read_note(text, ["Name", "Created at", "Total, net", "Total"]) == {
        "Created at": "Name",
        "Total, net": "Name",
    }
    assert note("Name", ["Created at"]).startswith("Created at is filled only on the first line of each Name;")


def test_the_import_notes_it_and_describe_names_it_and_no_value_changes(home, tmp_path):
    cat = Catalog(home)
    f = tmp_path / "orders_export.csv"
    data = orders([1, 2, 3, 1, 2, 2, 1, 3, 2, 2])
    import pyarrow.csv as pc

    pc.write_csv(data, f)
    r = cat.import_file(f, "shop.orders")
    [n] = [n for n in r.notes if "filled only on the first line" in n]
    assert "Created at" in n and "Total" in n and "Use Name to join the lines." in n
    schema = {c["name"]: c for c in cat.table_info("shop.orders")["schema"]}
    assert schema["Total"]["only_on_first_line_of"] == "Name" and "only_on_first_line_of" not in schema["Email"]
    stored = cat.query_json('SELECT count("Total") AS t, count(*) AS n FROM shop.orders')["rows"]
    assert stored == [[10, 19]]  # 10 orders, 19 lines: nothing filled in


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    from shop.exports import write_stage
    from shop.ledger import build

    out = tmp_path_factory.mktemp("shop")
    write_stage(build(), out, 2)
    return out


def test_the_acceptance_shop_only_its_order_exports(shop, tmp_path):
    cat = Catalog(tmp_path / "home")
    cat.add_folder(shop)
    noted = {}
    for r in cat.import_folder(shop):
        for n in r.notes:
            if "filled only on the first line" in n:
                noted.setdefault(r.table, []).append(n)
    assert set(noted) == {"shopify.orders_export"} and len(noted["shopify.orders_export"]) == 4  # every month
    schema = {c["name"]: c.get("only_on_first_line_of") for c in cat.table_info("shopify.orders_export")["schema"]}
    assert all(schema[c] == "Name" for c in ("Created at", "Total", "Subtotal", "Financial Status", "Created at (UTC)"))
    assert not any(schema[c] for c in ("Name", "Email", "Lineitem name", "Lineitem quantity", "Lineitem price"))
    assert not any(schema[c] for c in ("Notes", "Tags", "Billing Company"))  # empty everywhere: no proof
