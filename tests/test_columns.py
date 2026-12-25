"""Files of one export whose columns differ: never a silent table of their own. The same name written differently,
new and missing columns, renames proven by shared records or asked, and old separate tables joining an export."""

from pathlib import Path

import pytest

from resink_catalog.catalog import Catalog
from resink_catalog.cli import main

ORDERS = "Name,Email,Total,Note\n"


def put(d: Path, name: str, head: str, *rows: str) -> None:
    (d / name).write_text(head + "".join(r + "\n" for r in rows))


def load(cat, d):
    cat.add_folder(d)
    return {Path(r.path).name: r for r in cat.import_folder(d)}


def q(cat, sql):
    return cat.query_json(sql)["rows"]


@pytest.fixture
def shop(tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    put(d, "orders_2026-08.csv", ORDERS, "#1001,a@example.com,10.0,x", "#1002,b@example.com,20.0,y")
    put(d, "orders_2026-09.csv", ORDERS, "#1003,c@example.com,30.0,x", "#1004,d@example.com,40.0,z")
    return d


def test_the_same_name_apart_from_case_and_spaces_is_the_same_column(catalog, shop):
    load(catalog, shop)
    put(shop, "orders_2026-10.csv", " name ,EMAIL,Total,Note\n", "#1005,e@example.com,50.0,x")
    r = load(catalog, shop)["orders_2026-10.csv"]
    assert r.outcome == "updated" and r.table == "shop.orders"
    assert "column 'name' of orders_2026-10.csv is the table's column 'Name'" in " ".join(r.notes)
    assert q(catalog, "SELECT Name, Email FROM shop.orders WHERE Name = '#1005'") == [["#1005", "e@example.com"]]


def test_only_new_columns_are_added_and_the_older_rows_have_them_empty(catalog, shop):
    load(catalog, shop)
    put(shop, "orders_2026-10.csv", "Name,Email,Total,Note,Tip\n", "#1005,e@example.com,50.0,x,2.5")
    r = load(catalog, shop)["orders_2026-10.csv"]
    assert r.outcome == "updated" and any(
        "column Tip of orders_2026-10.csv is new: added to shop.orders" in n for n in r.notes
    )
    assert q(catalog, "SELECT Name, Tip FROM shop.orders WHERE Name IN ('#1001', '#1005') ORDER BY 1") == [
        ["#1001", None],
        ["#1005", "2.50"],
    ]
    assert catalog.push_blockers("shop.orders") == []


def test_only_missing_columns_import_empty_with_a_note_naming_them(catalog, shop):
    load(catalog, shop)
    put(shop, "orders_2026-10.csv", "Name,Email,Total\n", "#1005,e@example.com,50.0")
    r = load(catalog, shop)["orders_2026-10.csv"]
    assert r.outcome == "updated"
    assert "column Note of shop.orders is not in orders_2026-10.csv: its rows have it empty" in " ".join(r.notes)


@pytest.mark.parametrize("choice", ["empty", "own_table"])
def test_a_missing_key_asks_and_every_choice_ends_the_waiting(catalog, shop, choice):
    load(catalog, shop)
    put(shop, "orders_2026-10.csv", "Email,Total,Note\n", "e@example.com,50.0,x", "f@example.com,60.0,y")
    r = load(catalog, shop)["orders_2026-10.csv"]
    assert r.outcome == "waiting" and "Name" in r.question["text"] and r.question["recommended"] is None
    [res] = catalog.answer(r.source_id, choice)
    assert catalog.questions() == [] and res.outcome in ("updated", "created")
    assert res.table == ("shop.orders" if choice == "empty" else "shop.orders_2026_10")


def test_a_missing_date_column_of_rows_without_a_key_asks(catalog, tmp_path):
    d = tmp_path / "bank"
    d.mkdir()
    head = "Booking date;Payee;Amount\n"
    put(d, "bank_2026-09.csv", head, "2026-09-05;Rent;-850", "2026-09-20;Shop;12")
    put(d, "bank_2026-10.csv", head, "2026-10-05;Rent;-850", "2026-10-20;Shop;12")
    load(catalog, d)
    put(d, "bank_2026-11.csv", "Payee;Amount\n", "Rent;-850", "Shop;13")
    r = load(catalog, d)["bank_2026-11.csv"]
    assert r.outcome == "waiting" and "Booking date" in r.question["text"]


# ------------------------------------------------------------------ renames proven by shared records (keyed)

OLD = "Name,Email,Total\n"
NEW = "Name,E-mail,Total\n"


def keyed(d: Path, shared: list[str]) -> None:
    put(d, "orders_2026-08.csv", OLD, "#1001,a@example.com,10.0", "#1002,b@example.com,20.0")
    put(d, "orders_2026-09.csv", OLD, *shared, "#1009,z@example.com,90.0")


def test_a_rename_proven_by_three_shared_records_with_different_values(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    shared = ["#1003,c@example.com,30.0", "#1004,d@example.com,40.0", "#1005,e@example.com,50.0"]
    keyed(d, shared)
    load(catalog, d)
    put(d, "orders_2026-10.csv", NEW, *shared, "#1010,y@example.com,100.0")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "updated" and catalog.questions() == []
    said = " ".join(r.notes)
    assert "column E-mail of orders_2026-10.csv is stored as Email (proven: 3 shared records" in said
    assert q(catalog, "SELECT Email FROM shop.orders WHERE Name = '#1010'") == [["y@example.com"]]
    assert "E-mail" not in [c for c in catalog.list_tables()[0]["columns"]]
    assert catalog.push_blockers("shop.orders") == []
    # remembered: the next month with the new name asks nothing, and so does a month back on the old name
    put(d, "orders_2026-11.csv", NEW, "#1011,x@example.com,1.0")
    put(d, "orders_2026-12.csv", OLD, "#1012,w@example.com,2.0")
    res = load(catalog, d)
    assert res["orders_2026-11.csv"].outcome == "updated" and res["orders_2026-12.csv"].outcome == "updated"
    assert "proven earlier for this export" in " ".join(res["orders_2026-11.csv"].notes)
    assert catalog.questions() == []


@pytest.mark.parametrize(
    "case",
    ["two shared records", "a constant", "another type", "one new column equal to two old ones", "the key renamed"],
)
def test_a_rename_without_proof_asks(catalog, tmp_path, case):
    d = tmp_path / "shop"
    d.mkdir()
    old, new = OLD, NEW
    shared = ["#1003,c@example.com,30.0", "#1004,d@example.com,40.0", "#1005,e@example.com,50.0"]
    newrows = list(shared)
    if case == "two shared records":
        shared, newrows = shared[:2], shared[:2]
    elif case == "a constant":
        old, new = "Name,Currency,Total\n", "Name,Curr,Total\n"
        shared = newrows = ["#1003,EUR,30.0", "#1004,EUR,40.0", "#1005,EUR,50.0"]
    elif case == "another type":
        old, new = "Name,Code,Total\n", "Name,Ref,Total\n"
        shared = ["#1003,A1,30.0", "#1004,B2,40.0", "#1005,C3,50.0"]
        newrows = ["#1003,1,30.0", "#1004,2,40.0", "#1005,3,50.0"]
    elif case == "one new column equal to two old ones":
        old, new = "Name,Email,Contact,Total\n", "Name,Mail,Total\n"
        shared = [f"#100{i},{c}@example.com,{c}@example.com,{i}0.0" for i, c in ((3, "c"), (4, "d"), (5, "e"))]
        newrows = [f"#100{i},{c}@example.com,{i}0.0" for i, c in ((3, "c"), (4, "d"), (5, "e"))]
    elif case == "the key renamed":
        new = "Order,Email,Total\n"
    put(d, "orders_2026-08.csv", old, *[r.replace("#100", "#200") for r in shared])
    put(d, "orders_2026-09.csv", old, *shared)
    load(catalog, d)
    put(d, "orders_2026-10.csv", new, *newrows)
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "waiting" and r.question["kind"] == "columns" and r.question["recommended"] is None
    if case == "another type":
        assert "rename" not in [c["id"] for c in r.question["choices"]]  # never proposed across types


def test_a_remembered_rename_that_the_shared_records_contradict_asks_again(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    shared = ["#1003,c@example.com,30.0", "#1004,d@example.com,40.0", "#1005,e@example.com,50.0"]
    keyed(d, shared)
    load(catalog, d)
    put(d, "orders_2026-10.csv", NEW, *shared)
    assert load(catalog, d)["orders_2026-10.csv"].outcome == "updated"
    put(d, "orders_2026-11.csv", NEW, "#1003,other@example.com,30.0", "#1011,x@example.com,1.0")
    r = load(catalog, d)["orders_2026-11.csv"]
    assert r.outcome == "waiting" and "A remembered rename does not hold here" in r.question["text"]


def test_a_file_with_both_names_is_not_that_rename(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    shared = ["#1003,c@example.com,30.0", "#1004,d@example.com,40.0", "#1005,e@example.com,50.0"]
    keyed(d, shared)
    load(catalog, d)
    put(d, "orders_2026-10.csv", NEW, *shared)
    load(catalog, d)
    put(d, "orders_2026-11.csv", "Name,Email,E-mail,Total\n", "#1011,x@example.com,y@example.com,1.0")
    r = load(catalog, d)["orders_2026-11.csv"]
    assert r.outcome == "waiting" and "has both Email and E-mail" in r.question["text"]


# ------------------------------------------------------------------ rows without a key: whole days

HEAD = "Booking date;Payee;Amount\n"
RENAMED = "Booking date;Counterparty;Amount\n"
DAYS = ["2026-10-05;Stripe;531", "2026-10-20;Rent;-850", "2026-10-21;Shop;12"]


def bank(tmp_path):
    d = tmp_path / "bank"
    d.mkdir()
    put(d, "bank_2026-09.csv", HEAD, "2026-09-05;Stripe;500", "2026-09-20;Rent;-850")
    put(d, "bank_2026-10.csv", HEAD, *DAYS)
    return d


def test_a_rename_proven_by_whole_overlapping_days(catalog, tmp_path):
    d = bank(tmp_path)
    load(catalog, d)
    put(d, "bank_2026-11.csv", RENAMED, *DAYS, "2026-11-02;Stripe;610")
    r = load(catalog, d)["bank_2026-11.csv"]
    assert r.outcome == "updated", r.question
    assert "column Counterparty of bank_2026-11.csv is stored as Payee (proven: 3 shared days" in " ".join(r.notes)
    assert q(catalog, "SELECT count(*) FROM bank.bank WHERE \"Booking date\" = DATE '2026-10-20'") == [[1]]
    assert catalog.push_blockers("bank.bank") == []


def test_a_day_that_differs_with_the_mapping_applied_asks(catalog, tmp_path):
    d = bank(tmp_path)
    load(catalog, d)
    put(d, "bank_2026-11.csv", RENAMED, *DAYS[:2], "2026-10-21;Shop;13", "2026-11-02;Stripe;610")
    assert load(catalog, d)["bank_2026-11.csv"].outcome == "waiting"


# ------------------------------------------------------------------ the question, and its answers


@pytest.mark.parametrize("choice", ["rename", "different", "own_table"])
def test_every_choice_of_a_rename_question_ends_the_waiting(catalog, tmp_path, choice):
    d = bank(tmp_path)
    load(catalog, d)
    put(d, "bank_2026-11.csv", RENAMED, "2026-11-02;Stripe;610", "2026-11-05;Rent;-850")
    r = load(catalog, d)["bank_2026-11.csv"]
    assert r.outcome == "waiting" and r.question["pairs"] == [["Payee", "Counterparty"]]
    assert "a similar name" in r.question["examples"][0]  # a hint, shown, not acted on
    [res] = catalog.answer(r.source_id, choice)
    assert catalog.questions() == []
    if choice == "rename":
        assert q(catalog, "SELECT Payee FROM bank.bank WHERE _source_file = 'bank_2026-11.csv' ORDER BY 1") == [
            ["Rent"],
            ["Stripe"],
        ]
    elif choice == "different":
        cols = next(t["columns"] for t in catalog.list_tables() if t["name"] == "bank.bank")
        assert "Payee" in cols and "Counterparty" in cols
        assert catalog.push_blockers("bank.bank") == []
    else:
        assert res.table == "bank.bank_2026_11"


def test_a_remembered_mapping_can_be_checked_again(catalog, tmp_path):
    d = bank(tmp_path)
    load(catalog, d)
    put(d, "bank_2026-11.csv", RENAMED, "2026-11-02;Stripe;610", "2026-11-05;Rent;-850")
    r = load(catalog, d)["bank_2026-11.csv"]
    catalog.answer(r.source_id, "rename")
    nov = next(s for s in catalog.sources() if s["path"].endswith("11.csv"))
    assert nov["columns_remembered"] == ["Counterparty is Payee"]
    catalog.answer(nov["id"], "recheck_columns")  # forgotten: the file is read again and asks again
    assert [s["question"]["kind"] for s in catalog.questions()] == ["columns"]
    assert all(s["columns_remembered"] == [] for s in catalog.sources())


def test_a_file_with_too_little_in_common_gets_its_own_table_with_a_note(catalog, shop):
    load(catalog, shop)
    put(shop, "orders_2026-10.csv", "Sku,Qty,Warehouse,Name\n", "A1,2,North,#1")
    r = load(catalog, shop)["orders_2026-10.csv"]
    assert r.table == "shop.orders_2026_10"
    assert "not added to the export shop.orders: orders_2026-10.csv has only 1 of its 4 columns" in " ".join(r.notes)


@pytest.mark.parametrize("first", ["bank_2026-10.csv", "bank_2026-11.csv"])
def test_the_order_of_import_does_not_change_a_proven_rename(tmp_path, first):
    d = tmp_path / "bank"
    d.mkdir()
    files = {"bank_2026-10.csv": (HEAD, DAYS), "bank_2026-11.csv": (RENAMED, [*DAYS, "2026-11-02;Stripe;610"])}
    with Catalog(tmp_path / "h") as cat:
        put(d, "bank_2026-09.csv", HEAD, "2026-09-05;Stripe;500")
        put(d, first, files[first][0], *files[first][1])
        load(cat, d)
        other = next(f for f in files if f != first)
        put(d, other, files[other][0], *files[other][1])
        load(cat, d)
        assert cat.questions() == []
        got = sorted(
            map(
                tuple,
                q(
                    cat,
                    'SELECT CAST("Booking date" AS VARCHAR), * EXCLUDE ("Booking date", _source_file) FROM bank.bank',
                ),
            )
        )
    assert [g[0] for g in got] == ["2026-09-05", "2026-10-05", "2026-10-20", "2026-10-21", "2026-11-02"]


# ------------------------------------------------------------------ separate tables made by a past rename


def old_separate(cat, d):
    """What an older version did: the renamed month went to a table of its own."""
    put(d, "bank_2026-09.csv", HEAD, "2026-09-05;Stripe;500")
    put(d, "bank_2026-10.csv", HEAD, "2026-10-05;Stripe;531")
    load(cat, d)
    put(d, "bank_2026-11.csv", RENAMED, "2026-11-02;Stripe;610")
    put(d, "bank_2026-12.csv", RENAMED, "2026-12-02;Stripe;620")
    cat.import_file(d / "bank_2026-11.csv", table="bank.bank_2026_11")
    cat.import_file(d / "bank_2026-12.csv", table="bank.bank_2026_12")


def test_old_separate_tables_ask_once_per_export_and_join_marked(catalog, tmp_path, capsys):
    d = tmp_path / "bank"
    d.mkdir()
    old_separate(catalog, d)
    catalog.add_folder(d)
    [w] = catalog.questions()  # one question for the export, not one per table
    assert w["question"]["kind"] == "join" and len(w["question"]["sources"]) == 2
    assert catalog.scan(apply=True)["waiting"]  # a scan leaves it waiting, its table untouched
    catalog.answer(w["id"], "join")
    while qs := catalog.questions():  # the rename is asked once, for the export
        catalog.answer(qs[0]["id"], "rename")
    assert q(catalog, "SELECT count(*) FROM bank.bank") == [[4]]
    stale = {t["name"]: t["superseded"] for t in catalog.list_tables()}
    assert stale["bank.bank_2026_11"].startswith("no longer updated since ")
    assert stale["bank.bank_2026_11"].endswith("its files now go to bank.bank") and stale["bank.bank"] is None
    assert catalog.details("bank.bank_2026_12")["superseded"] == stale["bank.bank_2026_12"]
    main(["tables", "--home", str(catalog.home)])
    assert "(no longer updated since" in capsys.readouterr().out
    catalog.add_folder(d)
    assert catalog.questions() == []  # not asked again


def test_old_separate_tables_can_stay_separate(catalog, tmp_path):
    d = tmp_path / "bank"
    d.mkdir()
    old_separate(catalog, d)
    catalog.add_folder(d)
    [w] = catalog.questions()
    catalog.answer(w["id"], "separate")
    assert catalog.questions() == [] and all(t["superseded"] is None for t in catalog.list_tables())
    catalog.add_folder(d)
    assert catalog.questions() == []


# ------------------------------------------------------------------ a rename answered although a shared value changed

STATUS_OLD = "Name,Status,Total\n"
STATUS_NEW = "Name,Fulfilment,Total\n"
SEPT = ["#1003,pending,30.0", "#1004,fulfilled,40.0", "#1005,fulfilled,50.0"]
OCT = ["#1003,fulfilled,30.0", "#1004,fulfilled,40.0", "#1005,fulfilled,50.0", "#1006,pending,60.0"]


def status_export(tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    put(d, "orders_2026-08.csv", STATUS_OLD, "#1001,fulfilled,10.0", "#1002,fulfilled,20.0")
    put(d, "orders_2026-09.csv", STATUS_OLD, *SEPT)
    return d


def answer_all(cat, choice, limit=5):
    """Answer every waiting question; fails when a question keeps coming back."""
    asked = []
    while qs := cat.questions():
        assert len(asked) < limit, f"asked again and again: {asked}"
        asked.append(qs[0]["question"]["kind"])
        cat.answer(
            qs[0]["id"], choice if qs[0]["question"]["kind"] == "columns" else qs[0]["question"]["choices"][0]["id"]
        )
    return asked


def test_a_rename_answered_for_a_file_holds_although_a_shared_value_changed(catalog, tmp_path):
    d = status_export(tmp_path)
    load(catalog, d)
    put(d, "orders_2026-10.csv", STATUS_NEW, *OCT)
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "waiting" and "Name #1003" in " ".join(r.question["examples"])  # the differing example
    [res] = catalog.answer(r.source_id, "rename")
    assert catalog.questions() == [] and res.outcome == "updated"  # not asked again
    notes = " ".join(res.notes)
    assert "as you answered for this file" in notes and "1 shared record differs" in notes and "#1003" in notes
    assert q(catalog, "SELECT Status FROM shop.orders WHERE Name = '#1006'") == [["pending"]]
    # a later file of the export whose shared records differ asks again, once
    put(d, "orders_2026-11.csv", STATUS_NEW, "#1006,fulfilled,60.0", "#1007,pending,70.0")
    r = load(catalog, d)["orders_2026-11.csv"]
    assert r.outcome == "waiting" and "does not hold here" in r.question["text"] and "#1006" in r.question["text"]
    assert answer_all(catalog, "rename") == ["columns"]


@pytest.mark.parametrize("choice", ["rename", "different", "own_table"])
def test_every_choice_ends_the_waiting_when_a_remembered_rename_is_contradicted(catalog, tmp_path, choice):
    d = status_export(tmp_path)
    load(catalog, d)
    put(d, "orders_2026-10.csv", STATUS_NEW, *OCT)
    load(catalog, d)
    assert answer_all(catalog, "rename") == ["columns"]
    put(d, "orders_2026-11.csv", STATUS_NEW, "#1006,fulfilled,60.0", "#1007,pending,70.0")
    assert load(catalog, d)["orders_2026-11.csv"].outcome == "waiting"
    assert answer_all(catalog, choice) == ["columns"]


def test_a_rename_answered_by_day_holds_although_a_pending_row_changed(catalog, tmp_path):
    d = bank(tmp_path)
    load(catalog, d)
    put(
        d,
        "bank_2026-11.csv",
        RENAMED,
        "2026-10-05;Stripe;531",
        "2026-10-20;Rent;-850",
        "2026-10-21;PENDING Shop;12",
        "2026-11-02;Stripe;610",
    )
    r = load(catalog, d)["bank_2026-11.csv"]
    assert r.outcome == "waiting"
    asked = answer_all(catalog, "rename")
    assert asked[0] == "columns" and asked.count("columns") == 1
    assert q(catalog, "SELECT count(*) FROM bank.bank WHERE _source_file = 'bank_2026-11.csv'")[0][0] >= 1
