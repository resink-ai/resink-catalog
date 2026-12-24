"""Numbers written for people: currency signs, brackets for negatives, thousands separators, a decimal comma. A
column is converted only when every value fits one format; `1,234` is settled by proof or asked; codes never change."""

from decimal import Decimal as D
from pathlib import Path

import pytest

from resink_catalog.readers import NeedsAnswer, read_csv_notes


def read(tmp_path: Path, text: str, name: str = "f.csv"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return read_csv_notes(p)


def note(notes, column):
    return " ".join(n for n in notes if n.startswith(f"column {column}:"))


def test_currency_and_thousands_with_values_under_a_thousand(tmp_path):
    t, notes = read(tmp_path, 'sku,amount\nA1,$12.50\nB2,"$1,234.50"\n')
    assert t.column("amount").to_pylist() == [12.5, 1234.5]
    assert "the currency $ removed" in note(notes, "amount")


def test_brackets_and_a_trailing_minus_are_negative(tmp_path):
    t, notes = read(tmp_path, "day,amount,fee\n2026-08-01,12.50,1.00-\n2026-08-02,($4.50),2.00\n")
    assert t.column("amount").to_pylist() == [12.5, -4.5] and t.column("fee").to_pylist() == [-1.0, 2.0]
    assert "brackets read as minus" in note(notes, "amount")


def test_decimal_comma_and_a_currency_after_the_number(tmp_path):
    t, notes = read(tmp_path, "Booking date;Amount;Fee\n03/08/2026;-850,00;1,50 €\n17/08/2026;1.240,63;12,00 €\n")
    assert t.column("Amount").to_pylist() == [D("-850.00"), D("1240.63")] and t.column("Fee").to_pylist() == [
        D("1.50"),
        D("12.00"),
    ]
    assert "decimal comma" in note(notes, "Amount") and "the currency € removed" in note(notes, "Fee")


def test_two_groups_prove_a_thousands_separator(tmp_path):
    t, _ = read(tmp_path, 'day,visits\n2026-08-01,"1,204"\n2026-08-02,"1,204,330"\n')  # two groups: a separator
    assert t.column("visits").to_pylist() == [1204.0, 1204330.0]


@pytest.mark.parametrize(
    "rows,said",
    [
        (['"1,234.50"', '"1.234,50"'], "more than one format ('1,234.50', '1.234,50')"),
        (['"1,234.50"', '"2,000.00"', "n/a"], "not all ('n/a')"),
        (["$12.00", "€5.00"], "more than one currency ($, €; for example '€5.00')"),
        (['"1 234,50"', '"1.234,50"'], "more than one format ('1 234,50', '1.234,50')"),
    ],
)
def test_a_mixed_column_stays_text_with_a_note_naming_an_example(tmp_path, rows, said):
    t, notes = read(tmp_path, "id,amount\n" + "".join(f"K{i},{r}\n" for i, r in enumerate(rows)))
    assert str(t.column("amount").type) == "string"
    assert "kept as text" in note(notes, "amount") and said in note(notes, "amount")


@pytest.mark.parametrize(
    "header,values",
    [
        ("sku", ["00412", '"1,234"']),  # a leading zero: a code
        ("contact", ["+44 20 7946 0958", "+1 212 555 0100"]),  # phone numbers
        ("Postcode", ["12 345", "75 001"]),  # postcodes written with a space
        ("Order number", ['"1,001"', '"1,002"']),
        ("Account number", ['"123,456"', '"654,321"']),
    ],
)
def test_identifiers_are_never_converted(tmp_path, header, values):
    t, notes = read(tmp_path, f"x,{header}\n" + "".join(f"a{i},{v}\n" for i, v in enumerate(values)))
    assert str(t.column(header).type) == "string" and not note(notes, header)


def test_a_balance_is_not_an_identifier(tmp_path):
    t, _ = read(tmp_path, 'day,Account balance\n2026-08-01,"$1,204.10"\n2026-08-02,$12.00\n')
    assert t.column("Account balance").to_pylist() == [D("1204.10"), D("12.00")]


def test_plain_numbers_read_as_before(tmp_path):
    t, notes = read(tmp_path, "id,amount\n1,12.50\n2,4.00\n")
    assert str(t.column("amount").type) == "decimal128(18, 2)" and notes == [
        "column amount: exact amounts, stored as decimal(18,2)"
    ]


AMBIGUOUS = 'id,amount\nK1,"1,234"\nK2,"2,500"\n'


def test_one_comma_and_three_digits_asks_without_a_recommendation(tmp_path):
    with pytest.raises(NeedsAnswer) as e:
        read(tmp_path, AMBIGUOUS)
    q = e.value.question
    assert q["kind"] == "decimal_mark" and q["recommended"] is None and "language settings" in q["why"]
    assert [c["id"] for c in q["choices"]] == ["point", "comma", "text"]
    assert "1 234" in q["text"] and "1.234" in q["text"]


def test_the_column_s_own_values_decide(tmp_path):
    t, _ = read(tmp_path, 'id,amount\nK1,"1,234"\nK2,"12,5"\n')  # 12,5 has a decimal comma
    assert t.column("amount").to_pylist() == [D("1.234"), D("12.500")]


def test_another_number_column_of_the_file_decides(tmp_path):
    t, notes = read(tmp_path, 'id,amount,fee\nK1,"1,234","1,234.50"\nK2,"2,500",$3.10\n')
    assert t.column("amount").to_pylist() == [1234.0, 2500.0]
    assert "the file's other number columns" in note(notes, "amount")


def put(d: Path, name: str, text: str) -> None:
    (d / name).write_text(text, encoding="utf-8")


def test_another_file_of_the_export_decides(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    put(d, "sales_2026-09.csv", 'id,amount\nJ1,"1,234.50"\nJ2,"2,000.00"\n')
    put(d, "sales_2026-10.csv", AMBIGUOUS)
    catalog.add_folder(d)
    res = {Path(r.path).name: r for r in catalog.import_folder(d)}
    r = res["sales_2026-10.csv"]
    assert r.outcome == "updated" and "as sales_2026-09.csv of the same export shows" in " ".join(r.notes)
    got = catalog.query_json("SELECT amount FROM shop.sales WHERE id IN ('J1', 'K1') ORDER BY 1")["rows"]
    assert got == [["1234.00"], ["1234.50"]]  # exact amounts come back as text


@pytest.mark.parametrize("choice,first", [("point", 1234), ("comma", "1.234"), ("text", "1,234")])
def test_every_choice_ends_the_waiting_and_holds_for_the_export(catalog, tmp_path, choice, first):
    d = tmp_path / "shop"
    d.mkdir()
    put(d, "sales_2026-09.csv", AMBIGUOUS)
    put(d, "sales_2026-10.csv", AMBIGUOUS.replace("K1", "K3").replace("K2", "K4"))
    catalog.add_folder(d)
    results = catalog.import_folder(d)
    assert [r.outcome for r in results].count("waiting") == 2
    catalog.answer(results[0].source_id, choice)  # one answer: both files of the export are read with it
    assert catalog.questions() == []
    got = catalog.query_json("SELECT amount FROM shop.sales ORDER BY id")["rows"]
    assert got[0] == [first] and len(got) == 4


def test_a_column_that_is_text_in_the_table_stays_text_with_a_note(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    put(d, "sales_2026-09.csv", "id,amount\nK1,n/a\nK2,12.00\n")  # text: n/a is not a number
    put(d, "sales_2026-10.csv", "id,amount\nK3,x\nK4,13.00\n")
    catalog.add_folder(d)
    catalog.import_folder(d)
    put(d, "sales_2026-11.csv", 'id,amount\nK5,"$1,234.50"\nK6,$12.00\n')
    catalog.add_folder(d)  # finds the new file
    [r] = [r for r in catalog.import_folder(d) if r.path.endswith("11.csv")]
    assert r.outcome == "updated"
    assert "kept as text, as it is in the table shop.sales" in " ".join(r.notes)
    got = catalog.query_json("SELECT amount FROM shop.sales WHERE id = 'K5'")["rows"]
    assert got == [["$1,234.50"]]  # exactly as in the file, not a number turned back into text
