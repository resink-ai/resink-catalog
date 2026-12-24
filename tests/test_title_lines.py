"""Title lines above a table (a stock list saved from a spreadsheet): a later row is the header only when the data
proves it; otherwise the file asks, and a file whose first line is its header reads as before."""

from pathlib import Path

import duckdb
import pytest

from resink_catalog.readers import NeedsAnswer, csv_columns, read_csv_notes

STOCK = (
    "\ufeffStock count – 31 Oct 2026,,,\r\n"
    "Counted by: R. Ashdown,,,\r\n"
    ",,,\r\n"
    "SKU,Product,On hand,Unit cost\r\n"
    "00412,Sencha Green Tea 100g,24,$4.10\r\n"
    "00413,Rooibos 100g,7,$3.20\r\n"
    "Total,,31,\r\n"
)


def write(tmp_path: Path, text: str, name: str = "f.csv") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8", newline="")
    return p


def test_title_lines_are_left_out_quoted_and_the_total_is_checked(tmp_path):
    table, notes = read_csv_notes(write(tmp_path, STOCK))
    assert table.schema.names == ["SKU", "Product", "On hand", "Unit cost"]
    assert table.column("SKU").to_pylist() == ["00412", "00413"]  # codes keep their zeros
    assert table.column("On hand").to_pylist() == [24, 7]
    header = next(n for n in notes if n.startswith("the header is line 4"))
    assert "'Stock count – 31 Oct 2026'; 'Counted by: R. Ashdown'" in header and "3 lines above it" in header
    assert any(n.startswith("the last row, labelled Total, was left out") for n in notes)


@pytest.mark.parametrize(
    "text",
    [
        "SKU,Product,On hand\n00412,Tea,24\n00413,Mug,7\n",  # the header is the first line
        "a,b\n1,2\n3,4\n",
        "Name,City,Note\nAda,London,\nBo,Paris,x\n",  # text only
        "x,,\n1,2,3\n4,5,6\n",  # a single filled cell above rows of numbers only: no header below it
        "\n\nSKU,On hand\nA1,3\nB2,4\n",  # empty lines only above: left to the reader, as before
    ],
)
def test_a_file_without_title_lines_reads_exactly_as_before(tmp_path, text):
    p = write(tmp_path, text)
    table, notes = read_csv_notes(p)
    plain = duckdb.read_csv(str(p), sample_size=-1).to_arrow_table()
    assert not any(n.startswith("the header is line") for n in notes)
    assert table.num_rows == plain.num_rows and table.num_columns == plain.num_columns


def test_a_title_line_with_several_cells_filled_is_not_skipped(tmp_path):
    text = "Report,Shop,October,2026\nSKU,Product,On hand,Cost\nA1,Tea,24,4.1\n"
    _, notes = read_csv_notes(write(tmp_path, text))
    assert not any(n.startswith("the header is line") for n in notes)


def test_rows_of_another_width_below_do_not_make_a_header(tmp_path):
    text = "Stock,,\nSKU,Product,On hand\nA1,Tea,24\nB2,Mug,7,extra\n"
    try:
        _, notes = read_csv_notes(write(tmp_path, text))
    except Exception:
        return  # refused as before: not read with a header guessed from the data
    assert not any(n.startswith("the header is line") for n in notes)


TEXT_ONLY = "Customers,,\n,,\nName,City,Tag\nAda,London,vip\nBo,Paris,new\n"


def test_two_rows_that_could_be_the_header_ask(tmp_path):
    p = write(tmp_path, TEXT_ONLY)
    with pytest.raises(NeedsAnswer) as e:
        read_csv_notes(p)
    q = e.value.question
    assert q["kind"] == "header" and q["recommended"] is None and q["why"]
    assert [c["id"] for c in q["choices"]] == ["below", "first"]
    assert csv_columns(p)  # reading the column names never asks


@pytest.mark.parametrize("choice,names", [("below", ["Name", "City", "Tag"]), ("first", None)])
def test_every_choice_ends_the_waiting(catalog, tmp_path, choice, names):
    d = tmp_path / "crm"
    d.mkdir()
    write(d, TEXT_ONLY, "customers.csv")
    catalog.add_folder(d)
    [r] = catalog.import_folder(d)
    assert r.outcome == "waiting" and r.question["kind"] == "header"
    [res] = catalog.answer(r.source_id, choice)
    assert res.outcome == "created" and catalog.questions() == []
    cols = [c for c in catalog.query_json(f"SELECT * FROM {res.table} LIMIT 0")["columns"] if c != "_source_file"]
    if names:
        assert cols == names and "as you answered" in " ".join(res.notes)
    else:
        assert cols[0] == "Customers"  # read as it is, as before
