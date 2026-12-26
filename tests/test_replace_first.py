"""An import says first what it does to its data set: a new data set, or the rows it replaces (the earlier version
kept). Type changes in a preview are not saved: only an import saves them. All data is made up here."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from resink_catalog import Catalog
from resink_catalog.app import create_app

A = "order_id,customer_id,amount_usd\n101,1,1.00\n102,1,2.00\n103,2,3.00\n"
B = A + "104,2,4.00\n"


def shop(tmp_path: Path, catalog: Catalog) -> tuple[Path, int]:
    root = tmp_path / "shop"
    root.mkdir()
    (root / "orders.csv").write_text(A)
    catalog.add_folder(root)
    sid = catalog.sources()[0]["id"]
    return root, sid


def test_the_preview_says_new_then_replaces_and_the_folder_lists_what_it_replaces(tmp_path, catalog):
    root, sid = shop(tmp_path, catalog)
    assert catalog.preview(sid)["into"] == {"table": "shop.orders", "mode": "overwrite", "exists": False, "rows": 0}
    assert catalog.replacements(root=root) == []  # a new data set needs no extra click
    catalog.import_folder(root)
    (root / "orders.csv").write_text(B)
    catalog.scan()
    p = catalog.preview(sid)
    assert p["into"] == {"table": "shop.orders", "mode": "overwrite", "exists": True, "rows": 3}
    assert p["total_rows"] == 4
    [r] = catalog.replacements(root=root)
    assert (r["source_id"], r["table"], r["rows"], r["member"]) == (sid, "shop.orders", 3, "")
    assert catalog.replacements(source_ids=[sid]) == [r]


def test_an_appended_month_is_not_a_replacement(tmp_path, catalog):
    root = tmp_path / "exports"
    root.mkdir()
    (root / "sales_2026-09.csv").write_text("day,amount\n2026-09-01,1.00\n")
    (root / "sales_2026-10.csv").write_text("day,amount\n2026-10-01,2.00\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    (root / "sales_2026-11.csv").write_text("day,amount\n2026-11-01,3.00\n")
    catalog.scan()
    assert catalog.replacements(root=root) == []


def test_types_in_a_preview_are_not_saved_until_the_import(tmp_path, catalog):
    _, sid = shop(tmp_path, catalog)
    p = catalog.preview(sid, column_types={"customer_id": "string"})
    assert next(c for c in p["columns"] if c["name"] == "customer_id")["type"] == "string"
    assert p["rows"][0]["customer_id"] == "1"
    assert catalog.source(sid)["column_types"] in (None, {})  # Close or Cancel throws it away
    assert next(c for c in catalog.preview(sid)["columns"] if c["name"] == "customer_id")["type"] == "long"


def test_the_http_api_previews_with_types_and_lists_replacements(tmp_path, catalog, home):
    root, sid = shop(tmp_path, catalog)
    client = TestClient(
        create_app("t0k", home), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t0k"}
    )
    r = client.post(f"/api/v1/sources/{sid}/preview", json={"column_types": {"customer_id": "string"}})
    assert r.status_code == 200 and r.json()["into"]["exists"] is False
    assert client.post("/api/v1/sources/replacements", json={"root": str(root)}).json() == []
    assert client.post("/api/v1/sources/replacements", json={}).status_code == 400


def test_a_single_file_says_what_it_would_replace_before_it_is_imported(tmp_path, catalog):
    f = tmp_path / "orders.csv"
    f.write_text(A)
    assert catalog.file_replacements(f) == []  # new: no extra click
    catalog.import_file(f)
    assert catalog.file_replacements(f) == []  # the same content again replaces nothing
    f.write_text(B)
    [r] = catalog.file_replacements(f)
    assert (r["table"], r["rows"], r["member"]) == ("main.orders", 3, "")
    other = tmp_path / "elsewhere" / "orders.csv"  # another file whose data set would be main.orders too
    other.parent.mkdir()
    other.write_text(B)
    assert [x["table"] for x in catalog.file_replacements(other)] == ["main.orders"]


def test_a_database_file_says_which_of_its_tables_it_would_replace(tmp_path, catalog):
    import sqlite3

    db = tmp_path / "shop.sqlite"
    with sqlite3.connect(db) as c:
        c.execute("create table orders (id integer, amount real)")
        c.execute("insert into orders values (1, 1.5), (2, 2.5)")
    assert catalog.file_replacements(db) == []
    catalog.import_database(db)
    with sqlite3.connect(db) as c:
        c.execute("insert into orders values (3, 3.5)")
    assert [(r["table"], r["rows"], r["member"]) for r in catalog.file_replacements(db)] == [
        ("shop.orders", 2, "orders")
    ]


def _book(path: Path, rows: list[list], sheet: str = "Sheet1") -> None:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for r in rows:
        ws.append(r)
    wb.save(path)


HEAD = ["order_id", "customer_id", "amount_usd"]


def test_a_new_workbook_whose_name_leads_to_another_files_data_set_is_refused_not_imported_over_it(tmp_path, catalog):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _book(a / "orders.xlsx", [HEAD, [101, 1, 1.0], [102, 1, 2.0], [103, 2, 3.0]])
    catalog.import_workbook(a / "orders.xlsx")  # orders.orders, 3 rows
    _book(b / "orders.xlsx", [HEAD, [201, 1, 9.0]])  # another workbook, chosen or dropped: it wants orders.orders too
    assert catalog.file_replacements(b / "orders.xlsx") == []  # nothing to replace: it is refused, not asked
    [r] = catalog.import_workbook(b / "orders.xlsx")
    assert r.outcome == "error"
    assert r.error == (
        f"orders.xlsx (sheet Sheet1) is not imported: its data set would be orders.orders, which holds the rows of "
        f"{a / 'orders.xlsx'}. Add its folder in Folders and choose another name for it there."
    )
    assert catalog.query_json("select count(*) from orders.orders")["rows"] == [[3]]  # the other file's rows stay
    catalog.add_folder(b)  # the way out: in its folder it waits for a name
    [s] = [s for s in catalog.sources() if s["path"] == str(b / "orders.xlsx")]
    assert s["status"] == "clash"
    catalog.set_table(s["id"], "orders.orders_b")
    assert catalog.import_source(s["id"]).outcome == "created"
    assert catalog.query_json("select count(*) from orders.orders")["rows"] == [[3]]


def test_a_new_workbook_beside_a_csv_of_the_same_name_gets_its_own_data_set(tmp_path, catalog):
    root, _ = shop(tmp_path, catalog)
    catalog.import_folder(root)
    _book(root / "orders.xlsx", [HEAD, [201, 1, 9.0]], sheet="orders")
    assert catalog.file_replacements(root / "orders.xlsx") == []
    assert [(r.table, r.outcome) for r in catalog.import_workbook(root / "orders.xlsx")] == [
        ("orders.orders", "created")
    ]
    assert catalog.query_json("select count(*) from shop.orders")["rows"] == [[3]]


def test_the_next_month_of_a_workbook_export_asks_before_it_joins(tmp_path, catalog):
    root = tmp_path / "shop"
    root.mkdir()
    _book(root / "orders_2026-09.xlsx", [HEAD, [101, 1, 1.0], [102, 1, 2.0], [103, 2, 3.0]])
    catalog.add_folder(root)
    catalog.import_folder(root)
    _book(root / "orders_2026-10.xlsx", [HEAD, [103, 2, 3.0], [104, 2, 4.0]])
    assert catalog.file_replacements(root / "orders_2026-10.xlsx") == []
    results = catalog.import_workbook(root / "orders_2026-10.xlsx")
    assert [r.outcome for r in results] == ["created", "waiting"]  # its own data set, and a question: join them?
    assert results[1].question["text"].endswith("Put them together in one data set (orders.orders)?")
    assert catalog.query_json("select count(*) from orders_2026_09.orders_2026_09")["rows"] == [[3]]
