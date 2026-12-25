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
