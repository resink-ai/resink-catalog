"""A report's last row labelled Total is not data: left out when its numbers prove it, asked about otherwise.
A normal row is never dropped, also when a customer or product is really called Total."""

import pytest

from resink_catalog.readers import Decisions, NeedsAnswer, read_csv_notes

REPORT = (
    'Day,Orders,Net sales\n08/01/2026,5,$217.00\n08/13/2026,3,"$1,114.10"\n08/14/2026,2,($8.00)\nTotal,10,"$1,323.10"\n'
)


def read(tmp_path, text, **kw):
    f = tmp_path / "r.csv"
    f.write_text(text)
    return read_csv_notes(f, decisions=Decisions(**kw))


def test_a_total_whose_numbers_add_up_is_left_out_and_the_date_column_is_typed(tmp_path):
    table, notes = read(tmp_path, REPORT)
    assert table.num_rows == 3
    assert str(table.schema.field("Day").type) == "date32[day]"  # the label no longer makes it text
    assert table.column("Orders").to_pylist() == [5, 3, 2]
    [note] = [n for n in notes if "Total" in n]
    assert "left out" in note and "Orders 10" in note and "Net sales $1,323.10" in note


@pytest.mark.parametrize("label", ["TOTAL", "Totals", "Grand total", "Sum", "Total:"])
def test_total_labels(tmp_path, label):
    table, _ = read(tmp_path, f"Region,Units\nNorth,4\nSouth,6\n{label},10\n")
    assert table.column("Region").to_pylist() == ["North", "South"]


def test_a_total_that_does_not_add_up_asks(tmp_path):
    with pytest.raises(NeedsAnswer) as e:
        read(tmp_path, "Region,Units\nNorth,4\nSouth,6\nTotal,11\n")
    q = e.value.question
    assert (q["kind"], q["column"], q["recommended"]) == ("total_row", "Region", "keep")
    assert "Units: 11 in the row, 10 in the rows above" in q["text"]
    assert q["examples"] == ["Total,11"]
    assert [c["id"] for c in q["choices"]] == ["drop", "keep"]


def test_a_total_that_cannot_be_checked_asks(tmp_path):
    with pytest.raises(NeedsAnswer, match="cannot be checked"):
        read(tmp_path, "Region,Units\nNorth,4\nSouth,n/a\nTotal,4\n")
    with pytest.raises(NeedsAnswer, match="no numbers to check"):
        read(tmp_path, "Region,Units\nNorth,4\nSouth,6\nTotal,\n")


def test_the_answer_is_used(tmp_path):
    text = "Region,Units\nNorth,4\nSouth,6\nTotal,11\n"
    table, notes = read(tmp_path, text, answers={("total_row", "Region"): "drop"})
    assert table.num_rows == 2 and "as you answered" in notes[-1]
    table, notes = read(tmp_path, text, answers={("total_row", "Region"): "keep"})
    assert table.num_rows == 3 and "kept as data" in notes[-1]


def test_a_customer_or_product_called_total_is_kept(tmp_path):
    # a real customer: the row has an e-mail address, so it is data
    customers = "Name,Email,Orders\nAda,ada@example.com,2\nBo,bo@example.com,1\nTotal,total@example.com,3\n"
    table, notes = read(tmp_path, customers)
    assert table.column("Name").to_pylist() == ["Ada", "Bo", "Total"] and notes == []
    # a product called Total, not in the first column
    products = "SKU,Product,Units\n00412,Tea,4\n00418,Total,6\n"
    table, _ = read(tmp_path, products)
    assert table.num_rows == 2
    # in the first column and not the last row
    table, _ = read(tmp_path, "Product,Units\nTotal,4\nTea,6\nCups,1\n")
    assert table.num_rows == 3


def test_two_rows_prove_nothing(tmp_path):
    table, _ = read(tmp_path, "Product,Units\nTea,4\nTotal,4\n")
    assert table.num_rows == 2


def test_reading_column_names_never_asks(tmp_path):
    table, _ = read(tmp_path, "Region,Units\nNorth,4\nSouth,6\nTotal,11\n", ask=False)
    assert table.num_rows == 3


def test_through_the_catalog_an_answer_holds_for_that_file_only(catalog, tmp_path):
    """A total that does not add up may be a cut-off file: each one is asked, an answer is not reused."""
    d = tmp_path / "exports"
    d.mkdir()
    (d / "units_2026-08.csv").write_text("Region,Units\nNorth,4\nSouth,6\nTotal,11\n")
    (d / "units_2026-09.csv").write_text("Region,Units\nNorth,1\nSouth,2\nTotal,4\n")
    catalog.add_folder(d)
    aug, sep = catalog.import_folder(d)
    assert (aug.outcome, sep.outcome) == ("waiting", "waiting")
    [done] = catalog.answer(aug.source_id, "drop")
    assert done.outcome == "created"
    [still] = catalog.questions()
    assert still["id"] == sep.source_id
    [kept] = catalog.answer(sep.source_id, "keep")
    assert kept.outcome == "updated"
    assert catalog.query_json("SELECT count(*), sum(Units) FROM exports.units")["rows"] == [[5, 17]]
    # the same file, changed: the answer about its old content does not hold
    (d / "units_2026-09.csv").write_text("Region,Units\nNorth,1\nSouth,2\nTotal,5\n")
    catalog.scan()
    [again] = catalog.import_folder(d)
    assert again.outcome == "waiting"
