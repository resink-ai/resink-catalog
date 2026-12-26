"""A query result says when a file's rows are missing from a data set it read: the file waits for an answer, could
not be imported, has changed since its import, or is not imported yet. Checked on the acceptance shop's bank
questions (November's statement renamed Payee to Counterparty and waits until that is answered), on a data set with
no missing file, and on a query over two data sets. No network; all data is made up."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from resink_catalog import Catalog

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))

# the shop's four bank questions (acceptance/run.py: bank_months, bank_deposits, payouts_in_bank, bank_nov)
BANK_MONTHS = "SELECT strftime(\"Booking date\", '%Y-%m') AS m, count(*) FROM bank.bank_statement GROUP BY 1 ORDER BY 1"
BANK_DEPOSITS = (
    'SELECT strftime("Booking date", \'%Y-%m\') AS m, sum("Amount") FROM bank.bank_statement '
    "WHERE \"Payee\" = 'STRIPE' GROUP BY 1 ORDER BY 1"
)
PAYOUTS_IN_BANK = (
    "SELECT count(DISTINCT s.automatic_payout_id) FROM stripe.payout_reconciliation s JOIN "
    "bank.bank_statement b ON b.\"Description\" = 'STRIPE PAYOUTS ' || s.automatic_payout_id"
)
BANK_NOV = "SELECT count(*) FROM bank.bank_statement WHERE \"Booking date\" >= DATE '2026-11-01'"
NOV = "bank_statement_2026-11.csv"
WAITS = f"Not complete: {NOV} waits for your answer, so its rows are not in bank.bank_statement."


@pytest.fixture(scope="module")
def exports(tmp_path_factory):
    from shop.exports import write_stage
    from shop.ledger import build

    out = tmp_path_factory.mktemp("shop")
    write_stage(build(), out, 2)
    return out


def _shop(exports: Path, tmp_path: Path) -> tuple[Catalog, Path]:
    """Bank statements August to October and Stripe August to November imported; then November's statement."""
    root = tmp_path / "exports"
    for part in ("bank", "stripe"):
        (root / part).mkdir(parents=True)
    for f in sorted((exports / "bank").glob("*.csv")):
        if f.name != NOV:
            shutil.copy(f, root / "bank" / f.name)
    for f in sorted((exports / "stripe").glob("*.csv")):
        shutil.copy(f, root / "stripe" / f.name)
    cat = Catalog(tmp_path / "home")
    cat.add_folder(root)
    assert all(r.outcome in ("created", "updated") for r in cat.import_folder(root))
    shutil.copy(exports / "bank" / NOV, root / "bank" / NOV)
    cat.scan()
    [nov] = [r for r in cat.import_folder(root) if r.path.endswith(NOV)]
    assert nov.outcome == "waiting"
    return cat, root


def test_the_four_bank_questions_say_november_is_missing_until_it_is_answered(exports, tmp_path):
    cat, _ = _shop(exports, tmp_path)
    [sid] = [s["id"] for s in cat.sources() if s["path"].endswith(NOV)]
    before = {q: cat.query_json(q) for q in (BANK_MONTHS, BANK_DEPOSITS, PAYOUTS_IN_BANK, BANK_NOV)}
    for q, r in before.items():
        nc = r["not_complete"]
        assert nc["sentence"] == WAITS, q
        assert nc["files"] == [
            {"source_id": sid, "file": NOV, "table": "bank.bank_statement", "reason": "waits for your answer"}
        ]
        assert nc["more"] == 0
    assert [m for m, _ in before[BANK_MONTHS]["rows"]] == ["2026-08", "2026-09", "2026-10"]
    assert before[BANK_NOV]["rows"] == [[0]]
    # the same line on the data set's page, and for an AI tool's list of tables
    assert cat.table_info("bank.bank_statement")["not_complete"]["sentence"] == WAITS
    listed = {t["name"]: t for t in cat.list_tables()}
    assert listed["bank.bank_statement"]["not_complete"]["sentence"] == WAITS
    assert "not_complete" not in listed["stripe.payout_reconciliation"]

    cat.answer(sid, "rename")  # the bank renamed Payee to Counterparty in November
    after = {q: cat.query_json(q) for q in before}
    assert all("not_complete" not in r for r in after.values())
    assert [m for m, _ in after[BANK_MONTHS]["rows"]] == ["2026-08", "2026-09", "2026-10", "2026-11"]
    assert after[BANK_NOV]["rows"] == [[12]]
    assert after[PAYOUTS_IN_BANK]["rows"] == [[18]]
    assert "not_complete" not in cat.table_info("bank.bank_statement")


def test_a_data_set_without_missing_files_and_an_earlier_version_show_nothing(exports, tmp_path):
    cat, _ = _shop(exports, tmp_path)
    stripe = "SELECT count(*) FROM stripe.payout_reconciliation"
    assert "not_complete" not in cat.query_json(stripe)
    assert "not_complete" not in cat.table_info("stripe.payout_reconciliation")
    first = cat.table_info("bank.bank_statement")["snapshots"][0]["snapshot_id"]
    earlier = cat.query_json(BANK_MONTHS, as_of={"bank.bank_statement": first})
    assert "not_complete" not in earlier  # a version is what it was; no file is missing from it


def test_a_query_over_two_data_sets_names_the_one_with_the_missing_file(exports, tmp_path):
    cat, _ = _shop(exports, tmp_path)
    r = cat.query_json(PAYOUTS_IN_BANK)
    assert [f["table"] for f in r["not_complete"]["files"]] == ["bank.bank_statement"]


def test_each_reason_has_its_own_words(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    head = "order_id,customer_id,amount_usd\n"
    (root / "orders_2026-07.csv").write_text(head + "0,1,1.00\n")
    (root / "orders_2026-08.csv").write_text(head + "1,1,1.00\n")  # two months: one export, shop.orders
    cat = Catalog(tmp_path / "home")
    cat.add_folder(root)
    cat.import_folder(root)
    q = "SELECT count(*) FROM shop.orders"
    assert "not_complete" not in cat.query_json(q)

    (root / "orders_2026-08.csv").write_text(head + "1,1,1.00\n2,1,2.00\n")  # changed since its import
    r = cat.query_json(q)["not_complete"]
    assert r["sentence"] == (
        "Not complete: orders_2026-08.csv has changed since it was imported, so its rows are not in shop.orders."
    )
    (root / "orders_2026-09.csv").write_text(head + "3,2,abc\n")  # cannot be imported
    cat.scan()
    cat.import_folder(root)
    reasons = {f["file"]: f["reason"] for f in cat.query_json(q)["not_complete"]["files"]}
    assert reasons == {"orders_2026-09.csv": "could not be imported"}  # the changed one went in

    (root / "orders_2026-10.csv").write_text(head + "4,2,4.00\n")  # found, not imported yet
    cat.scan()
    nc = cat.query_json(q)["not_complete"]
    assert {f["reason"] for f in nc["files"]} == {"could not be imported", "is not imported yet"}
    assert nc["sentence"].endswith(", and 1 more.")


def test_many_missing_files_keep_the_result_small(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    head = "order_id,customer_id,amount_usd\n"
    (root / "orders_2026-01-01.csv").write_text(head + "1,1,1.00\n")
    (root / "orders_2026-01-02.csv").write_text(head + "2,1,1.00\n")
    cat = Catalog(tmp_path / "home")
    cat.add_folder(root)
    cat.import_folder(root)
    for i in range(3, 41):  # 38 more days, found and not imported
        (root / f"orders_2026-01-{i:02d}.csv").write_text(head + f"{i},1,1.00\n")
    cat.scan()
    nc = cat.query_json("SELECT count(*) FROM shop.orders")["not_complete"]
    assert len(nc["files"]) == 3 and nc["more"] == 35
    assert nc["sentence"].endswith(", and 37 more.")


def test_a_file_answered_keep_the_data_set_as_it_is_does_not_count(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "orders.csv").write_text("order_id,customer_id,amount_usd\n1,1,1.00\n")
    cat = Catalog(tmp_path / "home")
    cat.add_folder(root)
    cat.import_folder(root)
    [sid] = [s["id"] for s in cat.sources()]
    (root / "orders.csv").write_text("order_id,customer_id\n1,1\n2,1\n")  # lost a column: waits
    assert cat.import_source(sid).outcome == "waiting"
    q = "SELECT count(*) FROM shop.orders"
    assert cat.query_json(q)["not_complete"]["files"][0]["reason"] == "waits for your answer"
    assert cat.answer(sid, "keep")[0].outcome == "kept"  # the person chose: the data set stays as it is
    assert "not_complete" not in cat.query_json(q)


@pytest.mark.anyio
async def test_claude_gets_the_same_through_query_sql_describe_table_and_list_tables(exports, tmp_path):
    import json

    from mcp import Client

    from resink_catalog.mcp_server import build_server

    cat, _ = _shop(exports, tmp_path)

    def data(result):
        assert not result.is_error, result.content
        if result.structured_content is not None:
            return result.structured_content.get("result", result.structured_content)
        return json.loads(result.content[0].text)

    async with Client(build_server(lambda: cat)) as mcp:
        assert "If a result says not_complete, tell the person which file is missing before you give a total." in (
            mcp.instructions
        )
        q = data(await mcp.call_tool("query_sql", {"sql": BANK_DEPOSITS}))
        d = data(await mcp.call_tool("describe_table", {"table": "bank.bank_statement"}))
        listed = {t["name"]: t for t in data(await mcp.call_tool("list_tables", {}))}
    for got in (q, d, listed["bank.bank_statement"]):
        assert got["not_complete"]["sentence"] == WAITS
        assert got["not_complete"]["files"][0]["file"] == NOV  # a file name, not a path on this computer
    assert "not_complete" not in listed["stripe.payout_reconciliation"]
