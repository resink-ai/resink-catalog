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
    p.write_text(text)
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
