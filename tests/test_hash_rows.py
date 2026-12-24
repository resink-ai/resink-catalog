"""Rows that start with `#` are data, never comments. DuckDB's sniffer may take `#` for a comment sign when many lines
start with it (Shopify's order names: `#1001`), and then drops those rows without a word: an orders file with an empty
cell in its Total row came back as the Total row alone. Found by the Excel stage of the shop test."""

from __future__ import annotations

import decimal
from pathlib import Path

import openpyxl

from resink_catalog.readers import read_csv_notes
from resink_catalog.xlsx_read import read_sheet_notes

ORDERS = "Name,Email,Total\n#1001,a@example.com,10.00\n#1002,b@example.com,5.50\n#1003,,1.25\nTotal,,16.75\n"


def test_csv_rows_starting_with_a_hash_are_kept(tmp_path: Path):
    p = tmp_path / "orders.csv"
    p.write_text(ORDERS, encoding="utf-8", newline="")
    t, notes = read_csv_notes(p)
    assert t.column("Name").to_pylist() == ["#1001", "#1002", "#1003"]
    assert sum(t.column("Total").to_pylist()) == decimal.Decimal("16.75")
    assert any("the last row, labelled Total, was left out" in n for n in notes)


def test_csv_hash_rows_without_a_total_and_with_only_hash_rows(tmp_path: Path):
    p = tmp_path / "notes.csv"
    p.write_text("Name,Note\n#1,\n#2,gift\n#3,\n", encoding="utf-8", newline="")
    t, _ = read_csv_notes(p)
    assert t.column("Name").to_pylist() == ["#1", "#2", "#3"]
    assert t.column("Note").to_pylist() == [None, "gift", None]


def test_sheet_rows_starting_with_a_hash_are_kept(tmp_path: Path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append(["Name", "Email", "Total"])
    for i in range(30):
        ws.append([f"#{1001 + i}", f"c{i}@example.com", 2.5])
    ws.append(["Total", None, 75])
    p = tmp_path / "orders.xlsx"
    wb.save(p)
    t, notes = read_sheet_notes(p, "Orders")
    assert t.column("Name").to_pylist() == [f"#{1001 + i}" for i in range(30)]
    assert any("the last row, labelled Total, was left out" in n for n in notes)
