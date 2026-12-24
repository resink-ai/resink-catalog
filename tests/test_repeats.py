"""Records repeated across the files of one export are kept once when the data proves it; otherwise the file asks.
Corrected copies saved beside their original ask whether they replace it."""

import sqlite3
from pathlib import Path

import pytest

from resink_catalog import repeats as rp
from resink_catalog.catalog import Catalog
from resink_catalog.cli import _question_lines

HEAD = "Name,Created at,Fulfillment Status,Lineitem name,Lineitem quantity,Total\n"


def order(name, created="2026-09-30", status="", items=(("Tea", 1),), total="10.00"):
    rows = [f"{name},{created},{status},{items[0][0]},{items[0][1]},{total}"]
    rows += [f"{name},,,{n},{q}," for n, q in items[1:]]
    return "\n".join(rows) + "\n"


def put(d: Path, name: str, *orders: str) -> None:
    (d / name).write_text(HEAD + "".join(orders))


@pytest.fixture
def d(tmp_path):
    p = tmp_path / "exports"
    p.mkdir()
    return p


def load(cat, d):
    cat.add_folder(d)
    return {Path(r.path).name: r for r in cat.import_folder(d)}


def rows(cat, sql="SELECT Name, count(*) FROM exports.orders GROUP BY 1 ORDER BY 1"):
    return cat.query_json(sql)["rows"]


def test_an_order_in_two_monthly_files_is_kept_once_with_all_its_lines(catalog, d):
    two_lines = (("Tea", 1), ("Cup", 2))
    put(d, "orders_2026-09.csv", order("#1137"), order("#1138", items=two_lines))
    put(d, "orders_2026-10.csv", order("#1138", items=two_lines, status="fulfilled"), order("#1139"))
    res = load(catalog, d)
    assert rows(catalog) == [["#1137", 1], ["#1138", 2], ["#1139", 1]]
    assert rows(
        catalog,
        "SELECT _source_file, \"Fulfillment Status\" FROM exports.orders WHERE Name = '#1138' "
        "AND \"Lineitem name\" = 'Tea'",
    ) == [["orders_2026-10.csv", "fulfilled"]]
    note = " ".join(res["orders_2026-10.csv"].notes)
    assert "1 record (Name #1138) in more than one file" in note and "its file is the latest export" in note
    assert catalog.push_blockers("exports.orders") == []


def test_an_order_in_three_files(catalog, d):
    put(d, "orders_2026-09.csv", order("#1137"), order("#1138"))
    put(d, "orders_2026-10.csv", order("#1138", status="partial"), order("#1139"))
    put(d, "orders_2026-11.csv", order("#1138", status="fulfilled"), order("#1140"))
    load(catalog, d)
    assert rows(catalog) == [["#1137", 1], ["#1138", 1], ["#1139", 1], ["#1140", 1]]
    assert rows(catalog, "SELECT _source_file FROM exports.orders WHERE Name = '#1138'") == [["orders_2026-11.csv"]]


@pytest.mark.parametrize("last", [0, 1, 2])
def test_the_order_of_import_does_not_change_the_result(tmp_path, last):
    files = [
        ("orders_2026-09.csv", [order("#1137"), order("#1138")]),
        ("orders_2026-10.csv", [order("#1138", status="fulfilled"), order("#1139")]),
        ("orders_2026-11.csv", [order("#1139"), order("#1140")]),
    ]
    d = tmp_path / "exports"
    d.mkdir()
    with Catalog(tmp_path / "h") as cat:
        for i in [i for i in range(3) if i != last]:
            put(d, files[i][0], *files[i][1])
        load(cat, d)
        put(d, files[last][0], *files[last][1])  # one file arrives later
        load(cat, d)
        got = rows(cat, 'SELECT Name, _source_file, "Fulfillment Status" FROM exports.orders ORDER BY 1')
    assert got == [
        ["#1137", "orders_2026-09.csv", None],
        ["#1138", "orders_2026-10.csv", "fulfilled"],
        ["#1139", "orders_2026-11.csv", None],
        ["#1140", "orders_2026-11.csv", None],
    ]


def test_an_order_number_reused_for_a_different_order_asks(catalog, d):
    put(d, "orders_2025-10.csv", order("#1000"), order("#1001", created="2025-10-02", total="10.00"))
    put(d, "orders_2026-10.csv", order("#1001", created="2026-10-02", total="99.00"), order("#1002"))  # restarted
    res = load(catalog, d)
    waiting = [r for r in res.values() if r.outcome == "waiting"]
    assert len(waiting) == 1
    q = waiting[0].question
    assert q["kind"] == "repeat" and "the copies differ" in q["text"]
    assert any("99.00" in e or "99.0" in e for e in q["examples"])
    assert rows(catalog) == [["#1000", 1], ["#1001", 1]]  # the table keeps its content while the file waits
    catalog.answer(waiting[0].source_id, "both")
    assert rows(catalog) == [["#1000", 1], ["#1001", 2], ["#1002", 1]]


def test_a_different_number_of_lines_is_a_conflict(catalog, d):
    put(d, "orders_2026-09.csv", order("#1137"), order("#1138"))
    put(d, "orders_2026-10.csv", order("#1138", items=(("Tea", 1), ("Cup", 1))), order("#1139"))
    res = load(catalog, d)
    assert [r.outcome for r in res.values()].count("waiting") == 1


def test_a_created_time_or_digits_in_names_prove_nothing(catalog, d):
    put(d, "orders_1.csv", order("#1137"), order("#1138"))
    put(d, "orders_2.csv", order("#1138", status="fulfilled"), order("#1139"))
    res = load(catalog, d)
    waiting = [r for r in res.values() if r.outcome == "waiting"]
    assert len(waiting) == 1 and "nothing shows which copy is newer" in waiting[0].question["text"]


def test_an_updated_time_proves_which_copy_is_newer(catalog, d):
    head = "Order ID,Status,Updated at,Total\n"
    (d / "sales_1.csv").write_text(head + "A-17,open,2026-10-02 10:00:00,5\nA-18,open,2026-10-02 11:00:00,6\n")
    (d / "sales_2.csv").write_text(head + "A-17,paid,2026-10-05 09:00:00,5\n")
    load(catalog, d)
    assert rows(catalog, 'SELECT "Order ID", Status FROM exports.sales ORDER BY 1') == [
        ["A-17", "paid"],
        ["A-18", "open"],
    ]


def test_identical_copies_are_kept_once_without_proof(catalog, d):
    put(d, "orders_1.csv", order("#1138"), order("#1137"))
    put(d, "orders_2.csv", order("#1138"), order("#1139"))
    load(catalog, d)
    assert rows(catalog) == [["#1137", 1], ["#1138", 1], ["#1139", 1]]


def test_names_dates_money_and_constants_are_never_keys():
    people = [{"Name": "Ada Lovelace", "Total": 1}, {"Name": "Bo Diddley", "Total": 2}]
    assert rp.key_columns(people, {"Name": {"Ada Lovelace"}}) == (None, None)
    import datetime as dt

    days = [{"Day": dt.date(2026, 10, 1), "Amount": 1}, {"Day": dt.date(2026, 10, 2), "Amount": 1}]
    assert rp.key_columns(days, {"Day": {dt.date(2026, 10, 1)}}) == (None, None)
    money = [{"Transaction ID": "$1.00"}, {"Transaction ID": "$2.00"}]
    assert rp.key_columns(money, {}) == (None, None)
    const = [{"Id": "X"}, {"Id": "X"}]
    assert rp.key_columns(const, {"Id": {"X"}}) == (None, None)
    assert rp.key_columns([{"Order ID": "A-1"}, {"Order ID": "A-2"}], {}) == ("Order ID", None)


def test_periods_need_a_real_year_and_month():
    assert rp.period("bank_1234.csv") is None and rp.period("bank_5678.csv") is None
    assert rp.period("orders_export_2026-10.csv") == (2026, 10, 0)
    assert rp.period("sales_2026-08-01_2026-10-31.csv") == (2026, 10, 31)
    assert rp.period("orders_2026-13.csv") is None


def test_a_key_only_the_data_suggests_asks(catalog, d):
    head = "Code,Qty\n"
    (d / "moves_2026-09.csv").write_text(head + "K17,1\nK18,2\n")
    (d / "moves_2026-10.csv").write_text(head + "K18,2\nK19,3\n")
    res = load(catalog, d)
    waiting = [r for r in res.values() if r.outcome == "waiting"]
    assert len(waiting) == 1 and waiting[0].question["kind"] == "key"
    assert waiting[0].question["recommended"] is None
    [done] = catalog.answer(waiting[0].source_id, "none")  # remembered for the export: every row is kept
    assert "repeats are not checked for this export" in " ".join(done.notes)
    assert catalog.query_json("SELECT count(*) FROM exports.moves")["rows"] == [[4]]
    # every later file that overlaps says so
    (d / "moves_2026-11.csv").write_text(head + "K19,3\nK20,4\n")
    res = load(catalog, d)
    assert "repeats are not checked for this export" in " ".join(res["moves_2026-11.csv"].notes)
    assert all(s["repeats_unchecked"] for s in catalog.sources())
    # and the answer can be taken back: the export is read again with its repeats checked
    results = catalog.answer(res["moves_2026-11.csv"].source_id, "recheck")
    assert any(r.outcome == "waiting" and r.question["kind"] == "key" for r in results)
    while catalog.questions():
        catalog.answer(catalog.questions()[0]["id"], "key")
    assert catalog.query_json("SELECT Code, count(*) FROM exports.moves GROUP BY 1 ORDER BY 1")["rows"] == [
        ["K17", 1],
        ["K18", 1],
        ["K19", 1],
        ["K20", 1],
    ]
    assert not any(s["repeats_unchecked"] for s in catalog.sources())


def test_a_corrected_copy_with_the_same_rows_is_kept_once(catalog, d):
    put(d, "orders_2026-10.csv", order("#1201"), order("#1202"))
    put(d, "orders_2026-10_corrected.csv", order("#1201"), order("#1202"))
    res = load(catalog, d)
    assert "the same rows as orders_2026-10.csv" in " ".join(res["orders_2026-10_corrected.csv"].notes)
    assert rows(catalog) == [["#1201", 1], ["#1202", 1]]
    assert rows(catalog, "SELECT DISTINCT _source_file FROM exports.orders") == [["orders_2026-10.csv"]]


@pytest.mark.parametrize(
    "copy_name", ["orders_2026-10_corrected.csv", "orders_2026-10 (1).csv", "orders_2026-10-copy.csv"]
)
def test_a_copy_that_differs_asks_whether_it_replaces_the_original(catalog, d, copy_name):
    put(d, "orders_2026-10.csv", order("#1201"), order("#1202"))
    put(d, copy_name, order("#1201"), order("#1209"))
    res = load(catalog, d)
    [asking] = [r for r in res.values() if r.outcome == "waiting"]  # the one imported second
    q = asking.question
    assert q["kind"] == "correction" and q["recommended"] is None and "counts the rows they share twice" in q["why"]
    assert f"Does {copy_name} replace orders_2026-10.csv?" in q["text"]
    [done] = catalog.answer(asking.source_id, "replace")
    assert done.outcome == "updated"
    assert rows(catalog, "SELECT Name, _source_file FROM exports.orders ORDER BY 1") == [
        ["#1201", copy_name],
        ["#1209", copy_name],
    ]
    assert catalog.push_blockers("exports.orders") == []
    # the original changes later: it stays replaced
    put(d, "orders_2026-10.csv", order("#1201"), order("#1202"), order("#1203"))
    catalog.scan(apply=True)
    assert rows(catalog, "SELECT count(*) FROM exports.orders") == [[2]]


def test_a_record_whose_other_copy_is_in_a_missing_file_is_not_lost_silently(catalog, d):
    put(d, "orders_2026-09.csv", order("#1137"), order("#1138"))
    put(d, "orders_2026-10.csv", order("#1138", status="fulfilled"), order("#1139"))
    load(catalog, d)  # #1138 kept from October; September's copy left out
    (d / "orders_2026-09.csv").unlink()
    catalog.scan()
    put(d, "orders_2026-10.csv", order("#1139"))  # October no longer has #1138
    catalog.scan()
    res = load(catalog, d)
    r = res["orders_2026-10.csv"]
    assert r.outcome == "waiting" and r.question["kind"] == "lost" and "#1138" in r.question["text"]
    assert rows(catalog) == [["#1137", 1], ["#1138", 1], ["#1139", 1]]
    catalog.answer(r.source_id, "keep")
    assert rows(catalog) == [["#1137", 1], ["#1138", 1], ["#1139", 1]]


def test_a_record_won_by_a_file_that_drops_it_comes_back_from_the_other_file(catalog, d):
    put(d, "orders_2026-09.csv", order("#1137"), order("#1138"))
    put(d, "orders_2026-10.csv", order("#1138", status="fulfilled"), order("#1139"))
    load(catalog, d)
    put(d, "orders_2026-10.csv", order("#1139"))
    catalog.scan(apply=True)
    assert rows(catalog, "SELECT Name, _source_file FROM exports.orders ORDER BY 1") == [
        ["#1137", "orders_2026-09.csv"],
        ["#1138", "orders_2026-09.csv"],
        ["#1139", "orders_2026-10.csv"],
    ]


def test_an_existing_table_asks_before_its_first_change(tmp_path, d):
    home = tmp_path / "h"
    put(d, "orders_2026-09.csv", order("#1137"), order("#1138"))
    put(d, "orders_2026-10.csv", order("#1138"), order("#1139"))
    with Catalog(home) as cat:
        load(cat, d)
    db = sqlite3.connect(home / "catalog.db")  # as if built before repeats were recognised (schema 8)
    with db:
        db.execute("ALTER TABLE data_sources DROP COLUMN repeats")
        db.execute("DROP TABLE repeats_unconfirmed")
    db.close()
    with Catalog(home) as cat:
        put(d, "orders_2026-11.csv", order("#1139"), order("#1140"))
        res = load(cat, d)
        r = res["orders_2026-11.csv"]
        assert r.outcome == "waiting" and r.question["kind"] == "first_change"
        cat.answer(r.source_id, "keep")  # remembered: this table keeps every row
        assert rows(cat) == [["#1137", 1], ["#1138", 1], ["#1139", 2], ["#1140", 1]]


ASKING = {
    "correction": [
        ("orders_2026-10.csv", [order("#1201"), order("#1202")]),
        ("orders_2026-10_corrected.csv", [order("#1201"), order("#1209")]),
    ],
    "repeat": [
        ("orders_2025-10.csv", [order("#1000"), order("#1001", total="10.00")]),
        ("orders_2026-10.csv", [order("#1001", total="99.00"), order("#1002")]),
    ],
    "key": [("moves_2026-09.csv", None), ("moves_2026-10.csv", None)],
}


@pytest.mark.parametrize("kind", list(ASKING))
def test_every_choice_of_every_repeat_question_ends_the_waiting(tmp_path, kind):
    choices = None
    for n in range(4):
        d = tmp_path / f"d{n}"
        d.mkdir()
        if kind == "key":
            (d / "moves_2026-09.csv").write_text("Code,Qty\nK17,1\nK18,2\n")
            (d / "moves_2026-10.csv").write_text("Code,Qty\nK18,2\nK19,3\n")
        else:
            for name, orders in ASKING[kind]:
                put(d, name, *orders)
        with Catalog(tmp_path / f"h{n}") as cat:
            [w] = [r for r in load(cat, d).values() if r.outcome == "waiting"]
            assert w.question["kind"] == kind
            choices = choices or [c["id"] for c in w.question["choices"]]
            if n >= len(choices):
                break
            results = cat.answer(w.source_id, choices[n])
            assert all(r.outcome != "waiting" for r in results), choices[n]
            assert cat.questions() == []
            assert cat.push_blockers(f"{d.name}." + ("orders" if kind != "key" else "moves")) == []


def test_keep_both_holds_for_the_conflicting_records_only(catalog, d):
    put(d, "orders_2026-09.csv", order("#1"), order("#2"), order("#3"), order("#4", total="40.00"))
    put(d, "orders_2026-10.csv", order("#2"), order("#3"), order("#4", total="99.00"), order("#5"))
    res = load(catalog, d)
    [w] = [r for r in res.values() if r.outcome == "waiting"]
    assert w.question["records"] == ["#4"] and w.question["recommended"] is None
    assert "no choice is recommended" in "\n".join(_question_lines(w.source_id, w.question))
    [done] = catalog.answer(w.source_id, "both")
    assert rows(catalog) == [["#1", 1], ["#2", 1], ["#3", 1], ["#4", 2], ["#5", 1]]  # only #4 has two copies
    assert "every copy is kept, as you answered" in " ".join(done.notes)
    # the next month: its repeats are still removed, without a question
    put(d, "orders_2026-11.csv", order("#5"), order("#6"))
    res = load(catalog, d)
    assert res["orders_2026-11.csv"].outcome == "updated" and "kept once" in " ".join(res["orders_2026-11.csv"].notes)
    assert rows(catalog) == [["#1", 1], ["#2", 1], ["#3", 1], ["#4", 2], ["#5", 1], ["#6", 1]]


def test_an_answer_about_some_records_does_not_cover_a_new_conflict(catalog, d):
    put(d, "orders_2026-09.csv", order("#1"), order("#4", total="40.00"))
    put(d, "orders_2026-10.csv", order("#4", total="99.00"), order("#5"))
    res = load(catalog, d)
    [w] = [r for r in res.values() if r.outcome == "waiting"]
    catalog.answer(w.source_id, "both")
    # the older file changes: a new conflict on #1 is asked, #4's answer stays with October's file
    put(d, "orders_2026-09.csv", order("#1"), order("#4", total="40.00"), order("#5", total="77.00"))
    catalog.scan()
    res = load(catalog, d)
    [w2] = [r for r in res.values() if r.outcome == "waiting"]
    assert w2.question["records"] == ["#5"]


def test_question_wording_counts_and_does_not_repeat_itself():
    from resink_catalog.catalog import _lost_question, _repeat_question

    one = _repeat_question("b.csv", "Name", [("#4", {"a.csv": [], "b.csv": []}, "the copies differ")])
    assert one["text"].startswith("1 record of b.csv is also in other files of this export, and the copies differ;")
    assert "(the copies differ)" not in one["text"]
    two = _repeat_question(
        "b.csv", "Name", [(k, {"a.csv": [], "b.csv": []}, "nothing shows which copy is newer") for k in ("#4", "#5")]
    )
    assert two["text"].startswith("2 records of b.csv are also in other files")
    assert "(nothing shows which copy is newer); first: Name #4" in two["text"]
    day = _repeat_question("s.csv", "Booking date", [("2026-10-30", {"a": [], "s.csv": []}, "the copies differ")], True)
    assert day["text"].startswith("1 day that s.csv and other files of this export both cover has different rows;")
    assert _lost_question("b.csv", "Name", ["#4"])["text"].startswith("1 record (Name #4) is no longer in b.csv.")
