"""Rows without a key (bank statements): the unit is a day both files cover. Equal rows on those days are kept
once, with their counts; any difference asks."""

from pathlib import Path

import pytest

from resink_catalog.catalog import Catalog

HEAD = "Booking date;Payee;Amount\n"


def put(d: Path, name: str, *rows: str) -> None:
    (d / name).write_text(HEAD + "".join(r + "\n" for r in rows))


@pytest.fixture
def d(tmp_path):
    p = tmp_path / "bank"
    p.mkdir()
    return p


def load(cat, d):
    cat.add_folder(d)
    return {Path(r.path).name: r for r in cat.import_folder(d)}


def rows(cat, table="bank.statement"):
    return cat.query_json(f'SELECT CAST("Booking date" AS VARCHAR), Payee, Amount FROM {table} ORDER BY 1, 2, 3')[
        "rows"
    ]


def test_overlapping_days_are_kept_once_and_two_identical_payments_stay_two(catalog, d):
    put(
        d,
        "statement_2026-10.csv",
        "28/10/2026;Rent;-850",
        "30/10/2026;Coffee;-4",
        "30/10/2026;Coffee;-4",
        "31/10/2026;Shop;12",
    )
    put(
        d,
        "statement_2026-11.csv",
        "30/10/2026;Coffee;-4",
        "30/10/2026;Coffee;-4",
        "31/10/2026;Shop;12",
        "02/11/2026;Rent;-850",
    )
    res = load(catalog, d)
    assert rows(catalog) == [
        ["2026-10-28", "Rent", -850],
        ["2026-10-30", "Coffee", -4],
        ["2026-10-30", "Coffee", -4],  # two real payments: both survive, once
        ["2026-10-31", "Shop", 12],
        ["2026-11-02", "Rent", -850],
    ]
    assert "2 days (Booking date 2026-10-30, 2026-10-31)" in " ".join(n for r in res.values() for n in r.notes)
    assert catalog.push_blockers("bank.statement") == []


def test_one_more_identical_payment_in_the_overlap_asks(catalog, d):
    put(d, "statement_2026-10.csv", "28/10/2026;Rent;-850", "30/10/2026;Coffee;-4", "31/10/2026;Shop;12")
    put(
        d,
        "statement_2026-11.csv",
        "30/10/2026;Coffee;-4",
        "30/10/2026;Coffee;-4",
        "31/10/2026;Shop;12",
        "02/11/2026;Rent;-850",
    )
    res = load(catalog, d)
    [w] = [r for r in res.values() if r.outcome == "waiting"]
    q = w.question
    assert q["kind"] == "repeat" and "2026-10-30" in q["text"] and q["recommended"] is None
    assert "accounts" not in [c["id"] for c in q["choices"]]  # 2026-10-31 is equal: the same account
    catalog.answer(w.source_id, "mine")  # the later file is right for that day
    assert [r for r in rows(catalog) if r[0] == "2026-10-30"] == [["2026-10-30", "Coffee", -4]] * 2


def test_a_pending_row_that_later_changes_asks(catalog, d):
    put(d, "statement_2026-10.csv", "28/10/2026;Rent;-850", "31/10/2026;PENDING Shop;12")
    put(d, "statement_2026-11.csv", "31/10/2026;Shop;12", "02/11/2026;Rent;-850")
    res = load(catalog, d)
    assert [r.outcome for r in res.values()].count("waiting") == 1


HALF_OLD = ["28/10/2026;Rent;-850", "31/10/2026;Shop;12"]  # exported at noon on the 31st
HALF_NEW = ["31/10/2026;Shop;12", "31/10/2026;Cafe;-3", "02/11/2026;Rent;-850"]


@pytest.mark.parametrize("first", ["statement_2026-10.csv", "statement_2026-11.csv"])
def test_a_file_exported_halfway_through_its_last_day_keeps_the_newer_copy(tmp_path, first):
    d = tmp_path / "bank"
    d.mkdir()
    files = {"statement_2026-10.csv": HALF_OLD, "statement_2026-11.csv": HALF_NEW}
    with Catalog(tmp_path / "h") as cat:
        put(d, "statement_2026-09.csv", "01/09/2026;Rent;-850")  # so the export is one table from the start
        put(d, first, *files[first])
        load(cat, d)
        other = next(f for f in files if f != first)
        put(d, other, *files[other])
        res = load(cat, d)
        assert res[other].outcome == "updated" and cat.questions() == []
        assert "an older file ends on this day" in " ".join(res[other].notes)
        assert rows(cat) == [
            ["2026-09-01", "Rent", -850],
            ["2026-10-28", "Rent", -850],
            ["2026-10-31", "Cafe", -3],
            ["2026-10-31", "Shop", 12],
            ["2026-11-02", "Rent", -850],
        ]


@pytest.mark.parametrize(
    "case",
    [
        "not the last day",  # the older file goes on after the day
        "no periods",  # the names do not show which file is newer
        # the older file has no row on the day; its days run from its first to its last row, so an empty day is
        # never its last one: this is an empty day inside its range
        "empty day",
        "a row missing",  # a row of the older file is not in the newer one
    ],
)
def test_a_halfway_day_asks_when_one_condition_fails(catalog, d, case):
    old, new = "statement_2026-10.csv", "statement_2026-11.csv"
    old_rows, new_rows = list(HALF_OLD), list(HALF_NEW)
    if case == "not the last day":
        old_rows.append("01/11/2026;Fee;-5")
        new_rows.insert(2, "01/11/2026;Fee;-5")
    elif case == "no periods":
        old, new = "statement_1234.csv", "statement_5678.csv"
    elif case == "empty day":  # 2026-10-31 is in the older file's range, with no row on it
        old_rows = ["28/10/2026;Rent;-850", "01/11/2026;Fee;-5"]
        new_rows = ["31/10/2026;Shop;12", "01/11/2026;Fee;-5", "02/11/2026;Rent;-850"]
    else:
        old_rows[1] = "31/10/2026;PENDING Shop;12"
    put(d, old, *old_rows)
    put(d, new, *new_rows)
    res = load(catalog, d)
    [w] = [r for r in res.values() if r.outcome == "waiting"]
    assert "2026-10-31" in w.question["text"]


def test_two_accounts_are_remembered_noted_and_can_be_checked_again(catalog, d):
    put(d, "statement_1234.csv", "01/10/2026;Rent;-850", "15/10/2026;Shop;12")
    put(d, "statement_5678.csv", "02/10/2026;Wages;-2000", "16/10/2026;Fee;-5")
    res = load(catalog, d)
    [w] = [r for r in res.values() if r.outcome == "waiting"]
    q = w.question
    assert q["recommended"] is None and "accounts" in [c["id"] for c in q["choices"]]
    catalog.answer(w.source_id, "accounts")  # remembered for the export
    assert catalog.questions() == [] and len(rows(catalog)) == 4
    put(d, "statement_9999.csv", "03/10/2026;Tax;-100", "15/10/2026;Shop;12")  # would be a repeat otherwise
    res = load(catalog, d)
    r = res["statement_9999.csv"]
    assert r.outcome == "updated" and len(rows(catalog)) == 6
    assert "repeats are not checked for this export: you answered that the files are different accounts" in (
        " ".join(r.notes)
    )
    assert all(s["repeats_unchecked"] for s in catalog.sources())
    catalog.answer(r.source_id, "recheck")  # changed back: every file is read again and asks
    assert all(s["repeats_unchecked"] is None for s in catalog.sources())
    while qs := catalog.questions():
        catalog.answer(qs[0]["id"], "mine")
    assert [r for r in rows(catalog) if r[0] == "2026-10-15"] == [["2026-10-15", "Shop", 12]]


@pytest.mark.parametrize("first", ["statement_2026-10.csv", "statement_2026-11.csv"])
def test_keep_both_holds_for_the_days_shown_only(tmp_path, first):
    d = tmp_path / "bank"
    d.mkdir()
    files = {
        "statement_2026-10.csv": ["28/10/2026;Rent;-850", "30/10/2026;Coffee;-4", "31/10/2026;Shop;12"],
        "statement_2026-11.csv": ["30/10/2026;Tea;-3", "31/10/2026;Shop;12", "02/11/2026;Rent;-850"],
    }
    with Catalog(tmp_path / "h") as cat:
        put(d, "statement_2026-09.csv", "01/09/2026;Rent;-850")
        put(d, first, *files[first])
        load(cat, d)
        other = next(f for f in files if f != first)
        put(d, other, *files[other])
        res = load(cat, d)
        assert res[other].outcome == "waiting" and res[other].question["records"] == ["2026-10-30"]
        assert res[other].question["recommended"] is None
        cat.answer(res[other].source_id, "both")
        assert rows(cat) == [
            ["2026-09-01", "Rent", -850],
            ["2026-10-28", "Rent", -850],
            ["2026-10-30", "Coffee", -4],
            ["2026-10-30", "Tea", -3],
            ["2026-10-31", "Shop", 12],  # equal: still once
            ["2026-11-02", "Rent", -850],
        ]
        put(d, "statement_2026-12.csv", "02/11/2026;Rent;-850", "03/12/2026;Rent;-850")
        res = load(cat, d)
        assert res["statement_2026-12.csv"].outcome == "updated" and cat.questions() == []
        assert [r for r in rows(cat) if r[0] == "2026-11-02"] == [["2026-11-02", "Rent", -850]]


@pytest.mark.parametrize("choice", ["mine", "theirs", "both", "accounts"])
def test_every_choice_ends_the_waiting(catalog, d, choice):
    put(d, "statement_1234.csv", "01/10/2026;Rent;-850", "15/10/2026;Shop;12")
    put(d, "statement_5678.csv", "02/10/2026;Wages;-2000", "16/10/2026;Fee;-5")
    load(catalog, d)
    [q] = catalog.questions()
    catalog.answer(q["id"], choice)
    assert catalog.questions() == []
    assert all(s["status"] == "imported" for s in catalog.sources())


def test_files_that_do_not_overlap_append_as_before(catalog, d):
    put(d, "statement_2026-09.csv", "01/09/2026;Rent;-850", "28/09/2026;Shop;12")
    put(d, "statement_2026-10.csv", "01/10/2026;Rent;-850", "28/10/2026;Shop;12")
    res = load(catalog, d)
    assert all(r.notes == [] for r in res.values()) and len(rows(catalog)) == 4


@pytest.mark.parametrize("last", [0, 1])
def test_the_order_of_import_does_not_change_the_result(tmp_path, last):
    files = [
        ("statement_2026-10.csv", ["28/10/2026;Rent;-850", "31/10/2026;Shop;12"]),
        ("statement_2026-11.csv", ["31/10/2026;Shop;12", "02/11/2026;Rent;-850"]),
        ("statement_2026-09.csv", ["01/09/2026;Rent;-850", "28/09/2026;Shop;12"]),
    ]
    d = tmp_path / "bank"
    d.mkdir()
    with Catalog(tmp_path / "h") as cat:
        for i in [2, 1 - last]:
            put(d, files[i][0], *files[i][1])
        load(cat, d)
        put(d, files[last][0], *files[last][1])
        load(cat, d)
        got = cat.query_json('SELECT CAST("Booking date" AS VARCHAR), _source_file FROM bank.statement ORDER BY 1')[
            "rows"
        ]
    assert got == [
        ["2026-09-01", "statement_2026-09.csv"],
        ["2026-09-28", "statement_2026-09.csv"],
        ["2026-10-28", "statement_2026-10.csv"],
        ["2026-10-31", "statement_2026-11.csv"],
        ["2026-11-02", "statement_2026-11.csv"],
    ]
