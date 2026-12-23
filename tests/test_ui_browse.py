"""The UI's tree (one call: namespaces, tables, columns, tags, notes) and a table's Details."""

from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog
from resink_catalog.app import create_app

H = {"Authorization": "Bearer t0k"}


@pytest.fixture
def api(home):
    cat = Catalog(home)
    cat.write_table("shop.orders", pd.DataFrame({"id": [1, 2, 3], "amount": [1.5, 2.5, 3.5]}))
    cat.write_table("shop.items", pd.DataFrame({"sku": ["a"]}))
    cat.write_table("hr.people", pd.DataFrame({"name": ["x", "y"]}))
    cat.add_tags("shop.orders", ["finance"], source="user")
    cat.write_note("shop.orders.amount", "in euro cents? no, euros", author="user")
    cat.close()
    return TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)


def test_explore_lists_namespaces_with_tables_columns_tags_and_notes(api):
    ex = api.get("/api/v1/explore").json()
    assert [n["name"] for n in ex["namespaces"]] == ["hr", "shop"]
    shop = {t["name"]: t for t in ex["namespaces"][1]["tables"]}
    assert sorted(shop) == ["shop.items", "shop.orders"]
    o = shop["shop.orders"]
    assert o["table"] == "orders" and o["rows"] == 3
    assert [(c["name"], c["type"]) for c in o["columns"]] == [("id", "long"), ("amount", "double")]
    assert o["tags"] == ["finance"] and "euros" in o["notes"][0]  # a column note is searchable from its table


def test_explore_needs_the_token(api):
    assert TestClient(api.app, base_url="http://127.0.0.1:8765").get("/api/v1/explore").status_code == 401


def test_details_say_where_a_table_lives_and_what_it_came_from(home, tmp_path):
    d = tmp_path / "exports"
    d.mkdir()
    (d / "sales.csv").write_text("id,amount\n1,2\n3,4\n")
    cat = Catalog(home)
    cat.add_folder(d)
    cat.import_folder(d)
    cat.close()
    api = TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)
    det = api.get("/api/v1/tables/exports.sales").json()["details"]
    assert det["namespace"] == "exports" and det["table"] == "sales"
    assert det["data_files"] == 1 and det["size_bytes"] > 0
    assert det["location"].startswith("file:") or Path(det["location"]).is_absolute()  # a drive path on Windows
    assert "PARQUET" in det["format"] and det["format"].startswith("Iceberg v")
    assert det["created_ms"] > 0 and det["last_import"]
    (src,) = det["sources"]
    assert src["path"].endswith("sales.csv") and src["format"] == "csv" and src["root_id"]
