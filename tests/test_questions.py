"""A file the importer is unsure about waits and asks; the files around it still import; an answer is remembered.

The first question: dates like 08/01/2026 when every day and month in the column is 12 or less."""

import datetime as dt
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from resink_catalog.app import create_app
from resink_catalog.catalog import Catalog, ImportErrorForUser
from resink_catalog.cli import WAITING, main
from resink_catalog.home import SCHEMA_VERSION

TOKEN = "test-token-value"
AMBIGUOUS = "Day,Orders\n08/01/2026,5\n08/05/2026,3\n"  # 1 and 5 August (month first), or 8 January and 8 May


def rows(cat, sql):
    return cat.query_json(sql)["rows"]


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "exports"
    d.mkdir()
    return d


def test_an_ambiguous_date_column_waits_and_the_other_files_import(catalog, folder):
    (folder / "sales_2026-08.csv").write_text(AMBIGUOUS)
    (folder / "orders.csv").write_text("id,day\n1,2026-08-01\n")
    catalog.add_folder(folder)
    results = {Path(r.path).name: r for r in catalog.import_folder(folder)}
    assert results["orders.csv"].outcome == "created"
    waiting = results["sales_2026-08.csv"]
    assert waiting.outcome == "waiting"
    q = waiting.question
    assert (q["kind"], q["column"]) == ("date_order", "Day")
    assert "08/01/2026 is 8 January 2026 or 1 August 2026" in q["text"]
    assert [c["id"] for c in q["choices"]] == ["day_first", "month_first", "text"]
    assert q["examples"] == ["08/01/2026", "08/05/2026"]
    assert q["recommended"] == "month_first"  # 4 days apart instead of 120: a hint, said not to be proof
    assert "not proof" in q["why"]
    [s] = catalog.questions()
    assert (s["status"], s["question"]) == ("waiting", q)
    assert not catalog._exists("exports.sales")  # nothing guessed, nothing written


def test_the_answer_imports_the_files_and_holds_for_the_next_monthly_file(catalog, folder):
    (folder / "sales_2026-07.csv").write_text("Day,Orders\n07/01/2026,2\n")
    (folder / "sales_2026-08.csv").write_text(AMBIGUOUS)
    catalog.add_folder(folder)
    first, second = catalog.import_folder(folder)
    assert (first.outcome, second.outcome) == ("waiting", "waiting")
    done = catalog.answer(first.source_id, "month_first")  # one answer for both files of the export
    assert [d.outcome for d in done] == ["created", "updated"]
    assert any("read month first, as you answered" in n for n in done[0].notes)
    assert rows(catalog, 'SELECT CAST("Day" AS VARCHAR) FROM exports.sales ORDER BY 1') == [
        ["2026-07-01"],
        ["2026-08-01"],
        ["2026-08-05"],
    ]
    (folder / "sales_2026-09.csv").write_text("Day,Orders\n09/02/2026,4\n")  # 2 September; also readable as 9 Feb
    catalog.add_folder(folder)
    [nxt] = catalog.import_folder(folder)
    assert nxt.outcome == "updated", nxt
    assert rows(catalog, "SELECT CAST(\"Day\" AS VARCHAR) FROM exports.sales WHERE _source_file LIKE '%09%'") == [
        ["2026-09-02"]
    ]
    assert catalog.questions() == []


def test_another_file_of_the_export_proves_the_order(catalog, folder):
    (folder / "bank_2026-10.csv").write_text("Booking date;Amount\n05/10/2026;531\n")  # ambiguous alone
    (folder / "bank_2026-09.csv").write_text("Booking date;Amount\n28/09/2026;12\n")  # 28: day first
    catalog.add_folder(folder)
    results = {Path(r.path).name: r for r in catalog.import_folder(folder)}
    assert {r.outcome for r in results.values()} <= {"created", "updated"}
    [note] = [n for n in results["bank_2026-10.csv"].notes if "Booking date" in n]
    assert "read day first, as bank_2026-09.csv shows (28/09/2026)" in note
    assert rows(catalog, 'SELECT CAST("Booking date" AS VARCHAR) FROM exports.bank ORDER BY 1') == [
        ["2026-09-28"],
        ["2026-10-05"],
    ]


def test_another_date_column_of_the_file_proves_the_order(catalog, folder):
    (folder / "orders.csv").write_text("Ordered,Shipped\n03/04/2026,03/14/2026\n05/06/2026,05/07/2026\n")
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    assert r.outcome == "created"
    assert any("column Ordered" in n and "as column Shipped shows (03/14/2026)" in n for n in r.notes)
    assert rows(catalog, 'SELECT CAST("Ordered" AS VARCHAR) FROM exports.orders ORDER BY 1') == [
        ["2026-03-04"],
        ["2026-05-06"],
    ]


def test_proofs_that_disagree_ask(catalog, folder):
    (folder / "pay_2026-10.csv").write_text("Day,Amount\n05/10/2026,1\n")
    (folder / "pay_2026-08.csv").write_text("Day,Amount\n28/08/2026,1\n")  # day first
    (folder / "pay_2026-09.csv").write_text("Day,Amount\n09/15/2026,1\n")  # month first
    catalog.add_folder(folder)
    results = {Path(r.path).name: r for r in catalog.import_folder(folder)}
    q = results["pay_2026-10.csv"].question
    assert results["pay_2026-10.csv"].outcome == "waiting"
    assert "disagrees" in q["text"] and "28/08/2026" in q["text"] and "09/15/2026" in q["text"]


def test_a_column_that_proves_its_order_is_read_that_way_without_a_question(catalog, folder):
    (folder / "bank.csv").write_text("Day,Amount\n05/10/2026,1\n28/10/2026,2\n")
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    assert (r.outcome, r.question) == ("created", None)
    assert rows(catalog, 'SELECT CAST("Day" AS VARCHAR) FROM exports.bank ORDER BY 1') == [
        ["2026-10-05"],
        ["2026-10-28"],
    ]


def test_keeping_the_column_as_text(catalog, folder):
    (folder / "w.csv").write_text(AMBIGUOUS)
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    [done] = catalog.answer(r.source_id, "text")
    assert done.outcome == "created"
    assert rows(catalog, 'SELECT typeof("Day"), "Day" FROM exports.w ORDER BY 2') == [
        ["VARCHAR", "08/01/2026"],
        ["VARCHAR", "08/05/2026"],
    ]


def test_timestamps_are_settled_too(catalog, folder):
    (folder / "t.csv").write_text("At,x\n08/01/2026 14:05:00,1\n08/05/2026 09:00:30,2\n")
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    assert r.outcome == "waiting"
    catalog.answer(r.source_id, "day_first")
    assert rows(catalog, 'SELECT CAST("At" AS VARCHAR) FROM exports.t ORDER BY 1') == [
        ["2026-01-08 14:05:00"],
        ["2026-05-08 09:00:30"],
    ]


def test_a_wrong_answer_is_refused(catalog, folder):
    (folder / "w.csv").write_text(AMBIGUOUS)
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    with pytest.raises(ImportErrorForUser, match="choose one of day_first, month_first, text"):
        catalog.answer(r.source_id, "yes")
    (folder / "ok.csv").write_text("a\n1\n")
    catalog.add_folder(folder)
    ok = [s for s in catalog.sources() if s["path"].endswith("ok.csv")][0]
    with pytest.raises(ImportErrorForUser, match="not waiting"):
        catalog.answer(ok["id"], "text")


def test_scan_and_preview_show_the_question(catalog, folder):
    (folder / "w.csv").write_text(AMBIGUOUS)
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    report = catalog.scan()
    assert [w["question"]["kind"] for w in report["waiting"]] == ["date_order"]
    view = catalog.preview(r.source_id)
    assert view["question"]["column"] == "Day" and view["error"] is None
    assert len(view["rows"]) == 2  # the data, as read before the answer


def test_cli_exit_codes_and_json(tmp_path, folder, capsys):
    (folder / "w.csv").write_text(AMBIGUOUS)
    (folder / "ok.csv").write_text("a\n1\n")
    h = str(tmp_path / "h")
    assert main(["add-folder", str(folder), "--home", h]) == 0
    capsys.readouterr()
    assert main(["import", str(folder), "--home", h, "--json"]) == WAITING
    out = json.loads(capsys.readouterr().out)
    assert sorted(r["outcome"] for r in out) == ["created", "waiting"]
    [w] = [r for r in out if r["outcome"] == "waiting"]
    assert w["question"]["recommended"] == "month_first"
    assert main(["add-folder", str(folder), "--home", h]) == WAITING
    assert "resink-catalog answer" in capsys.readouterr().out
    assert main(["scan", "--home", h, "--json"]) == WAITING
    assert json.loads(capsys.readouterr().out)["waiting"][0]["question"]["column"] == "Day"
    assert main(["questions", "--home", h]) == WAITING
    text = capsys.readouterr().out
    assert f"resink-catalog answer {w['source_id']} month_first" in text and "(recommended" in text
    assert main(["answer", str(folder / "w.csv"), "nope", "--home", h]) == 2
    assert main(["answer", str(folder / "w.csv"), "month_first", "--home", h]) == 0
    assert "created" in capsys.readouterr().out
    assert main(["questions", "--home", h]) == 0


def test_http_api(tmp_path, folder):
    (folder / "w.csv").write_text(AMBIGUOUS)
    home = tmp_path / "h"
    c = TestClient(
        create_app(TOKEN, home), base_url="http://127.0.0.1:8765", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    c.post("/api/v1/roots", json={"path": str(folder)}).raise_for_status()
    [r] = c.post("/api/v1/sources/import", json={"root": str(folder)}).json()
    assert r["outcome"] == "waiting"
    [q] = c.get("/api/v1/questions").json()
    assert q["question"]["column"] == "Day"
    [s] = c.get("/api/v1/sources").json()
    assert s["status"] == "waiting" and s["question"]["kind"] == "date_order"
    assert c.post(f"/api/v1/sources/{q['id']}/answer", json={"choice": "maybe"}).status_code == 400
    [done] = c.post(f"/api/v1/sources/{q['id']}/answer", json={"choice": "day_first"}).json()
    assert done["outcome"] == "created"
    assert c.get("/api/v1/questions").json() == []


def test_upgrade_from_schema_7(tmp_path, folder):
    """A catalog made before questions (schema 7, the release before) opens, keeps its tables and can ask."""
    home = tmp_path / "h"
    (folder / "old.csv").write_text("a,b\n1,x\n")
    with Catalog(home) as cat:
        cat.add_folder(folder)
        cat.import_folder(folder)
    db = sqlite3.connect(home / "catalog.db")
    with db:
        db.execute("DROP TABLE answers")
        db.execute("ALTER TABLE data_sources DROP COLUMN question")
        db.execute("ALTER TABLE data_sources DROP COLUMN date_basis")
        db.execute("UPDATE meta SET value = '7' WHERE key = 'schema_version'")
    db.close()
    (folder / "w.csv").write_text(AMBIGUOUS)
    with Catalog(home) as cat:
        assert rows(cat, "SELECT a, b FROM exports.old") == [[1, "x"]]
        cat.add_folder(folder)
        [r] = cat.import_folder(folder)
        assert r.outcome == "waiting"
        [done] = cat.answer(r.source_id, "month_first")
        assert done.outcome == "created"
    db = sqlite3.connect(home / "catalog.db")
    assert db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() == (str(SCHEMA_VERSION),)
    db.close()


def test_dates_the_text_proves_are_unchanged(catalog, folder):
    """Year-first dates, and columns with a day over 12, never ask."""
    (folder / "a.csv").write_text("d,e\n2026-08-01,13/01/2026\n2026-08-05,14/02/2026\n")
    (folder / "b.csv").write_text("e\n13/01/2026\n14/02/2026\n")
    catalog.add_folder(folder)
    results = catalog.import_folder(folder)
    assert [(r.outcome, r.notes) for r in results] == [("created", []), ("created", [])]
    assert rows(catalog, "SELECT CAST(min(d) AS VARCHAR) FROM exports.a") == [[str(dt.date(2026, 8, 1))]]
    assert rows(catalog, "SELECT CAST(min(e) AS VARCHAR) FROM exports.b") == [[str(dt.date(2026, 1, 13))]]


# ---------------------------------------------------------------- a column's own proof, and answers that change


def by_name(results):
    return {Path(r.path).name: r for r in results}


def test_a_column_proving_its_order_next_to_one_proving_the_other_imports(catalog, folder):
    """Each column's own values decide it; a column that proves nothing itself is never a dead end."""
    (folder / "two.csv").write_text("A,B\n28/09/2026,09/28/2026\n01/09/2026,09/01/2026\n")
    catalog.add_folder(folder)
    [r] = catalog.import_folder(folder)
    assert (r.outcome, r.question) == ("created", None)
    assert rows(catalog, 'SELECT CAST("A" AS VARCHAR) FROM exports.two ORDER BY 1') == [
        ["2026-09-01"],
        ["2026-09-28"],
    ]


QUESTIONS = {  # files whose import asks; each choice of each question must end the waiting
    "date ambiguous": {"w.csv": AMBIGUOUS},
    "date proofs disagree": {
        "pay_2026-10.csv": "Day,Amount\n05/10/2026,1\n",
        "pay_2026-08.csv": "Day,Amount\n28/08/2026,1\n",
        "pay_2026-09.csv": "Day,Amount\n09/15/2026,1\n",
    },
    "date columns disagree": {"c.csv": "A,B,C\n05/10/2026,28/09/2026,09/28/2026\n06/10/2026,01/09/2026,09/01/2026\n"},
    "total mismatch": {"t.csv": "Region,Units\nNorth,4\nSouth,6\nTotal,11\n"},
    "total unchecked": {"u.csv": "Region,Units\nNorth,4\nSouth,n/a\nTotal,4\n"},
}


@pytest.mark.parametrize("case", list(QUESTIONS))
def test_every_choice_of_every_question_ends_the_waiting(tmp_path, case):
    first = None
    for n, choice in enumerate(["probe", *range(5)]):
        home, d = tmp_path / f"h{n}", tmp_path / f"d{n}"
        d.mkdir()
        for name, text in QUESTIONS[case].items():
            (d / name).write_text(text)
        with Catalog(home) as cat:
            cat.add_folder(d)
            waiting = [r for r in cat.import_folder(d) if r.outcome == "waiting"]
            assert len(waiting) == 1, case
            q = waiting[0].question
            if choice == "probe":
                first = [c["id"] for c in q["choices"]]
                continue
            if choice >= len(first):
                break
            results = cat.answer(waiting[0].source_id, first[choice])
            assert [r.outcome for r in results if r.outcome == "waiting"] == [], (case, first[choice])
            assert cat.questions() == []


def test_a_later_file_that_proves_the_other_order_reads_the_earlier_ones_again(catalog, folder):
    (folder / "pay_2026-09.csv").write_text("Day,Amount\n05/09/2026,1\n")
    (folder / "pay_2026-10.csv").write_text("Day,Amount\n06/10/2026,2\n")
    catalog.add_folder(folder)
    _, oct_ = catalog.import_folder(folder)
    catalog.answer(oct_.source_id, "month_first")  # wrong: 9 May and 10 June
    assert rows(catalog, 'SELECT CAST(min("Day") AS VARCHAR) FROM exports.pay') == [["2026-05-09"]]
    (folder / "pay_2026-11.csv").write_text("Day,Amount\n28/11/2026,3\n")  # proves day first
    catalog.add_folder(folder)
    [nov] = catalog.import_folder(folder)
    assert nov.outcome == "updated"
    assert any("your earlier answer for this export is replaced" in n for n in nov.notes)
    assert any("pay_2026-09.csv was read again with column Day day first" in n for n in nov.notes)
    assert any("pay_2026-10.csv was read again with column Day day first" in n for n in nov.notes)
    assert rows(catalog, 'SELECT CAST("Day" AS VARCHAR) FROM exports.pay ORDER BY 1') == [
        ["2026-09-05"],
        ["2026-10-06"],
        ["2026-11-28"],
    ]
    oct_src = catalog.source(oct_.source_id)
    assert oct_src["status"] == "imported" and oct_src["date_basis"]["Day"]["basis"] == "file"


def test_an_order_taken_from_another_file_and_then_disproved_asks_again(catalog, folder):
    (folder / "pay_2026-09.csv").write_text("Day,Amount\n28/09/2026,1\n")  # day first
    (folder / "pay_2026-10.csv").write_text("Day,Amount\n05/10/2026,2\n")  # read day first from September
    catalog.add_folder(folder)
    catalog.import_folder(folder)
    (folder / "pay_2026-11.csv").write_text("Day,Amount\n11/15/2026,3\n")  # month first: the files disagree now
    catalog.add_folder(folder)
    catalog.import_folder(folder)
    [waiting] = catalog.questions()
    assert Path(waiting["path"]).name == "pay_2026-10.csv"
    assert "disagrees" in waiting["question"]["text"]


def test_changing_an_answer_reads_every_file_that_used_it_again(catalog, folder):
    (folder / "pay_2026-09.csv").write_text("Day,Amount\n05/09/2026,1\n")
    (folder / "pay_2026-10.csv").write_text("Day,Amount\n05/10/2026,2\n")
    catalog.add_folder(folder)
    first, _ = catalog.import_folder(folder)
    catalog.answer(first.source_id, "month_first")
    assert rows(catalog, 'SELECT CAST("Day" AS VARCHAR) FROM exports.pay ORDER BY 1') == [
        ["2026-05-09"],
        ["2026-05-10"],
    ]
    done = catalog.answer(first.source_id, "day_first")  # the user corrects the answer
    assert [r.outcome for r in done] == ["updated", "updated"]
    assert all(any("changed to day first" in n for n in r.notes) for r in done)
    assert rows(catalog, 'SELECT CAST("Day" AS VARCHAR) FROM exports.pay ORDER BY 1') == [
        ["2026-09-05"],
        ["2026-10-05"],
    ]
    with pytest.raises(ImportErrorForUser, match="cannot change between text and dates"):
        catalog.answer(first.source_id, "text")


def test_an_answer_the_data_contradicts_is_refused(catalog, folder):
    (folder / "pay_2026-09.csv").write_text("Day,Amount\n05/09/2026,1\n")
    (folder / "pay_2026-10.csv").write_text("Day,Amount\n05/10/2026,2\n")
    catalog.add_folder(folder)
    _, r = catalog.import_folder(folder)
    catalog.answer(r.source_id, "month_first")
    (folder / "pay_2026-11.csv").write_text("Day,Amount\n28/11/2026,3\n")
    catalog.add_folder(folder)
    catalog.import_folder(folder)  # October is read day first again, from November
    with pytest.raises(ImportErrorForUser, match="no date order"):
        catalog.answer(r.source_id, "month_first")


def test_text_chosen_then_a_later_file_proves_an_order_the_column_stays_text(catalog, folder):
    (folder / "pay_2026-09.csv").write_text("Day,Amount\n05/09/2026,1\n")
    (folder / "pay_2026-10.csv").write_text("Day,Amount\n05/10/2026,1\n")
    catalog.add_folder(folder)
    r, _ = catalog.import_folder(folder)
    catalog.answer(r.source_id, "text")
    (folder / "pay_2026-11.csv").write_text("Day,Amount\n28/11/2026,2\n")
    catalog.add_folder(folder)
    [nov] = catalog.import_folder(folder)
    assert nov.outcome == "updated"
    assert any(
        "kept as text, as you chose for this export, although this file's dates show day first" in n for n in nov.notes
    )
    assert rows(catalog, 'SELECT typeof("Day"), "Day" FROM exports.pay ORDER BY 2') == [
        ["VARCHAR", "05/09/2026"],
        ["VARCHAR", "05/10/2026"],
        ["VARCHAR", "28/11/2026"],
    ]
