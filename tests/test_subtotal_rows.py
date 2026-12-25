"""Subtotal rows between groups in a CSV report (`Subtotal East`, `Total for March`): left out when their numbers
prove it, with a note; otherwise the file waits, and either answer ends the waiting. The same check runs for sheets
(tests/test_xlsx_read.py)."""

from __future__ import annotations

import decimal
from pathlib import Path

import pytest

from resink_catalog.readers import Decisions, NeedsAnswer, read_csv_notes

GROUPS = """region,day,amount,qty
East,2026-03-01,500.00,2
East,2026-03-02,250.50,1
Subtotal East,,750.50,3
West,2026-03-01,100.00,4
West,2026-03-03,20.25,1
Subtotal West,,120.25,5
Total,,870.75,8
"""


def write(tmp_path: Path, text: str, name: str = "report.csv") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8", newline="")  # the text exactly: UTF-8, its own line breaks
    return p


def test_subtotals_that_add_up_their_groups_are_left_out_and_the_grand_total_too(tmp_path):
    t, notes = read_csv_notes(write(tmp_path, GROUPS))
    assert t.column("region").to_pylist() == ["East", "East", "West", "West"]
    assert str(t.schema.field("day").type) == "date32[day]"  # the labels no longer make it text
    assert sum(t.column("amount").to_pylist()) == decimal.Decimal("870.75")
    joined = " ".join(notes)
    assert "2 rows labelled as subtotals (Subtotal East, Subtotal West) were left out" in joined
    assert "each one's numbers equal the sums of the rows of its group above it" in joined
    assert "the last row, labelled Total, was left out" in joined


def test_a_label_in_the_date_column_and_a_total_per_month(tmp_path):
    text = (
        "day,amount\n2026-03-01,10.00\n2026-03-02,15.00\nTotal for March,25.00\n2026-04-01,7.00\nTotal for April,7.00\n"
    )
    t, notes = read_csv_notes(write(tmp_path, text))
    assert str(t.schema.field("day").type) == "date32[day]" and t.num_rows == 3
    assert "(Total for March, Total for April) were left out" in " ".join(notes)


def test_a_subtotal_that_does_not_add_up_waits_and_each_answer_ends_the_waiting(tmp_path, catalog):
    d = tmp_path / "exports"
    d.mkdir()
    write(d, GROUPS.replace("Subtotal West,,120.25", "Subtotal West,,120.00"))
    catalog.add_folder(d)
    [r] = catalog.import_folder(d)
    assert r.outcome == "waiting"
    q = r.question
    assert q["kind"] == "subtotal_rows" and [c["id"] for c in q["choices"]] == ["drop", "keep"]
    assert q["recommended"] is None  # nothing proves either
    assert "Subtotal West: amount 120.0 in the row, 120.25 in the rows of its group" in q["text"]
    [res] = catalog.answer(r.source_id, "keep")
    # kept as data, the subtotals are in the grand total's rows above, so it no longer adds up: that is asked next
    assert res.outcome == "waiting" and res.question["kind"] == "total_row"
    [res] = catalog.answer(r.source_id, "drop")
    assert res.outcome == "created" and catalog.questions() == []
    assert "kept as data, as you answered" in " ".join(res.notes)
    assert len(catalog.read_table(res.table)) == 6


@pytest.mark.parametrize(
    "row",
    [
        "Total Wine & More,2026-03-04,12.00,1",  # a shop of that name, with a date: data
        "Subtotal East,see notes,750.50,3",  # other text in the row: data
    ],
)
def test_a_row_with_other_text_is_data(tmp_path, row):
    text = f"region,day,amount,qty\nEast,2026-03-01,500.00,2\nEast,2026-03-02,250.50,1\n{row}\nWest,2026-03-05,1.00,1\n"
    t, notes = read_csv_notes(write(tmp_path, text))
    assert row.split(",")[0] in t.column("region").to_pylist() and t.num_rows == 4
    assert not any("subtotal" in n for n in notes)


def test_reading_column_names_never_asks(tmp_path):
    p = write(tmp_path, GROUPS.replace("Subtotal West,,120.25", "Subtotal West,,1.00"))
    with pytest.raises(NeedsAnswer):
        read_csv_notes(p)
    t, _ = read_csv_notes(p, decisions=Decisions(ask=False))
    assert t.num_rows == 7 or t.num_rows == 6  # read as it is (the Total row has its own rule)


def test_rows_not_lines_quoted_line_breaks_and_other_breaks_inside_values(tmp_path):
    text = (
        'day,ship to,amount\n2026-03-01,"1 Main St\nFlat 2",10.00\n2026-03-02,9 Elm Rd\u2028Back door,15.00\n'
        'Total for March,,25.00\n2026-04-01,"4 Oak Ave\r\nUnit 7",7.00\n'
    )
    t, notes = read_csv_notes(write(tmp_path, text))
    assert str(t.schema.field("day").type) == "date32[day]"  # read again without the row, by its record
    assert t.column("ship to").to_pylist() == ["1 Main St\nFlat 2", "9 Elm Rd\u2028Back door", "4 Oak Ave\r\nUnit 7"]
    assert "1 row labelled as a subtotal (Total for March) was left out" in " ".join(notes)


def test_long_digit_codes_in_a_csv_file_keep_every_digit(tmp_path):
    text = "parcel,tracking\na,1234567890123456\nb,123456789012345678901\n"
    t, _ = read_csv_notes(write(tmp_path, text))
    assert [str(v) for v in t.column("tracking").to_pylist()] == ["1234567890123456", "123456789012345678901"]
    assert str(t.schema.field("tracking").type) == "decimal128(38, 0)"  # DuckDB 1.5 (Python 3.10) read a double
    most = "1" * 38
    t, _ = read_csv_notes(write(tmp_path, f"n\n{most}\n-{'9' * 38}\n", "most.csv"))
    assert [str(v) for v in t.column("n").to_pylist()] == [most, "-" + "9" * 38]
    forty = "9876543210987654321098765432109876543210"
    t, notes = read_csv_notes(write(tmp_path, f"code\n{forty}\n1{forty[1:]}\n", "wide.csv"))
    assert t.column("code").to_pylist() == [forty, "1" + forty[1:]]  # DuckDB alone gives an opaque bignum
    assert "column code: numbers of more than 38 digits, which no number type holds: kept as text" in notes
