"""Rename and drop are tracked: the files a table was imported from follow a rename, show a drop, and scan offers to
import them again or to forget them. The same holds when it is done through the Iceberg REST catalog."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from resink_catalog.app import create_app
from resink_catalog.cli import main

H = {"Authorization": "Bearer t"}


def csv(path, rows, head="id,name"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + "\n" + "\n".join(rows) + "\n")
    return path


@pytest.fixture
def folder(tmp_path, catalog):
    root = tmp_path / "shop"
    csv(root / "customers.csv", ["1,a", "2,b"])
    csv(root / "orders.csv", ["10,x"])
    catalog.add_folder(root)
    catalog.import_folder(root)
    return root


def status(catalog):
    return {s["target_table"]: s["status"] for s in catalog.sources()}


def test_a_rename_is_followed_by_the_source_and_the_next_import_updates_the_renamed_table(folder, catalog):
    catalog.add_tags("shop.customers", ["people"])
    catalog.write_note("shop.customers", "who buys", author="user")
    catalog.write_note("shop.customers.name", "display name", author="user")
    done = catalog.rename_table("shop.customers", "crm.clients")
    assert done == {"renamed": "shop.customers", "to": "crm.clients", "sources": 1}
    assert status(catalog) == {"crm.clients": "imported", "shop.orders": "imported"}
    assert catalog.list_tables()[0]["tags"][0]["tag"] == "people"
    assert [n["target"] for n in catalog.table_info("crm.clients")["notes"]] == ["crm.clients", "crm.clients.name"]
    csv(folder / "customers.csv", ["1,a", "2,b", "3,c"])  # the file changes
    report = catalog.scan(apply=True)
    assert [r["table"] for r in report["imported"]] == ["crm.clients"]
    assert catalog.read_table("crm.clients")["id"].tolist() == [1, 2, 3]
    assert [t["name"] for t in catalog.list_tables()] == ["crm.clients", "shop.orders"]  # no shop.customers again


def test_a_rename_that_would_collide_is_refused(folder, catalog):
    with pytest.raises(Exception, match="no such table"):
        catalog.rename_table("shop.nope", "shop.x")
    with pytest.raises(Exception, match="exists already"):
        catalog.rename_table("shop.customers", "shop.orders")
    with pytest.raises(Exception, match="not a table name"):
        catalog.rename_table("shop.customers", "bad name")
    with pytest.raises(Exception, match="already has that name"):
        catalog.rename_table("shop.customers", "shop.customers")
    catalog.drop_table("shop.orders")  # a dropped source still claims its table name
    with pytest.raises(Exception, match="the table a file would be imported into"):
        catalog.rename_table("shop.customers", "shop.orders")
    assert status(catalog)["shop.customers"] == "imported"


def test_a_drop_shows_on_the_source_and_scan_offers_a_way_out(folder, catalog):
    catalog.add_tags("shop.orders", ["sales"])
    done = catalog.drop_table("shop.orders")
    assert done == {"dropped": "shop.orders", "sources": 1}
    assert [t["name"] for t in catalog.list_tables()] == ["shop.customers"]
    orders = next(s for s in catalog.sources() if s["target_table"] == "shop.orders")
    assert orders["status"] == "dropped" and "dropped" in orders["error"] and orders["rows"] is None
    report = catalog.scan()
    assert report["dropped"] == [f"{folder / 'orders.csv'} -> shop.orders"]
    assert not any("orders" in p for p in report["unchanged"])  # it is not "unchanged": the table is gone
    assert catalog.import_folder(folder) == []  # nor is it quietly imported again


def test_scan_can_import_the_dropped_files_again_or_forget_them(folder, catalog):
    catalog.drop_table("shop.orders")
    report = catalog.scan(apply=True, dropped="reimport")
    assert [r["outcome"] for r in report["imported"]] == ["created"]
    assert status(catalog)["shop.orders"] == "imported" and catalog.read_table("shop.orders")["id"].tolist() == [10]
    catalog.drop_table("shop.orders")
    report = catalog.scan(dropped="forget")
    assert report["forgotten"] == [str(folder / "orders.csv")]
    assert status(catalog)["shop.orders"] == "forgotten"
    catalog.scan()  # not proposed again, not dropped again
    assert catalog.add_folder(folder) and status(catalog)["shop.orders"] == "forgotten"
    assert catalog.scan()["dropped"] == [] and catalog.scan()["new"] == []
    with pytest.raises(Exception, match="dropped must be"):
        catalog.scan(dropped="x")
    # importing the file by name brings it back
    r = catalog.import_file(folder / "orders.csv", "shop.orders")
    assert r.outcome == "created" and status(catalog)["shop.orders"] == "imported"


def test_a_table_dropped_behind_our_back_is_found_by_scan(folder, catalog):
    catalog.iceberg.drop_table(("shop", "customers"))  # the Python API, not the catalog's own drop
    report = catalog.scan()
    assert report["dropped"] == [f"{folder / 'customers.csv'} -> shop.customers"]
    assert status(catalog)["shop.customers"] == "dropped"


def test_the_data_of_a_dropped_table_is_deleted(folder, catalog):
    location = catalog.iceberg.load_table(("shop", "orders")).location().removeprefix("file://")
    from pathlib import Path

    assert any(Path(location).rglob("*.parquet"))
    catalog.drop_table("shop.orders")
    assert not any(Path(location).rglob("*.parquet"))


def test_rename_and_drop_through_the_iceberg_rest_catalog_update_the_same_state(tmp_path, home, folder):
    api = TestClient(create_app("t", home), base_url="http://127.0.0.1:8765", headers=H)
    api.app.state.catalog = None  # the app opens its own handle on the same home
    r = api.post(
        "/iceberg/v1/tables/rename",
        json={
            "source": {"namespace": ["shop"], "name": "customers"},
            "destination": {"namespace": ["shop"], "name": "clients"},
        },
    )
    assert r.status_code == 204
    assert {s["target_table"]: s["status"] for s in api.get("/api/v1/sources").json()} == {
        "shop.clients": "imported",
        "shop.orders": "imported",
    }
    assert api.delete("/iceberg/v1/namespaces/shop/tables/orders").status_code == 204
    assert {s["target_table"]: s["status"] for s in api.get("/api/v1/sources").json()}["shop.orders"] == "dropped"
    assert api.post("/api/v1/sources/scan", json={}).json()["dropped"] == [f"{folder / 'orders.csv'} -> shop.orders"]
    again = api.post("/api/v1/sources/scan", json={"apply": True, "dropped": "reimport"}).json()
    assert [x["outcome"] for x in again["imported"]] == ["created"]


def test_the_http_api_renames_drops_and_forgets(folder, home, catalog):
    catalog.close()
    api = TestClient(create_app("t", home), base_url="http://127.0.0.1:8765", headers=H)
    assert api.post("/api/v1/tables/shop.orders/rename", json={"to": "shop.sales"}).json()["sources"] == 1
    assert api.post("/api/v1/tables/shop.sales/rename", json={"to": "bad name"}).status_code == 400
    assert api.delete("/api/v1/tables/shop.sales").json() == {"dropped": "shop.sales", "sources": 1}
    assert api.delete("/api/v1/tables/shop.sales").status_code == 400  # already gone
    dropped = next(s for s in api.get("/api/v1/sources").json() if s["status"] == "dropped")
    assert api.delete(f"/api/v1/sources/{dropped['id']}").json()["status"] == "forgotten"


def test_a_sqlite_table_follows_a_rename_and_shows_a_drop(tmp_path, catalog):
    db = tmp_path / "d" / "shop.sqlite"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.executescript(
        "create table a (x integer); create table b (y integer); insert into a values (1); insert into b values (2);"
    )
    con.commit()
    catalog.add_folder(db.parent)
    catalog.import_folder(db.parent)
    catalog.rename_table("shop.a", "shop.alpha")
    catalog.drop_table("shop.b")
    assert {s["member"]: (s["target_table"], s["status"]) for s in catalog.sources()} == {
        "a": ("shop.alpha", "imported"),
        "b": ("shop.b", "dropped"),
    }
    con.execute("insert into a values (5)")
    con.commit()
    report = catalog.scan(apply=True, dropped="reimport")
    assert {r["table"]: r["outcome"] for r in report["imported"]} == {"shop.alpha": "updated", "shop.b": "created"}
    assert catalog.read_table("shop.alpha")["x"].tolist() == [1, 5]


def test_the_cli_renames_drops_forgets_and_scan_offers_the_choice(folder, tmp_path, capsys, monkeypatch):
    home = str(tmp_path / "h")
    main(["add-folder", str(folder), "--home", home])
    main(["import", str(folder), "--home", home])
    capsys.readouterr()
    assert main(["rename", "shop.orders", "shop.sales", "--home", home]) == 0
    assert "renamed shop.orders to shop.sales (1 source files follow)" in capsys.readouterr().out
    assert main(["drop", "shop.sales", "--home", home]) == 2  # no terminal to ask: it will not guess
    assert "run again with --yes" in capsys.readouterr().err
    assert main(["drop", "shop.sales", "--yes", "--home", home]) == 0
    assert "1 source files stay, marked dropped" in capsys.readouterr().out
    assert main(["scan", "--home", home]) == 0
    out = capsys.readouterr().out
    assert (
        "dropped: 1" in out
        and "orders.csv -> shop.sales" in out
        and "--reimport-dropped" in out
        and "--forget-dropped" in out
    )
    assert main(["scan", "--reimport-dropped", "--forget-dropped", "--home", home]) == 2
    capsys.readouterr()
    assert main(["forget", "shop.sales", "--home", home]) == 0
    assert "forgot 1 source files" in capsys.readouterr().out
    assert main(["forget", "shop.sales", "--home", home]) == 2
    assert main(["scan", "--reimport-dropped", "--home", home]) == 0
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda self: True, "readline": lambda self: "n\n"})())
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert main(["drop", "shop.customers", "--home", home]) == 1  # asked, answered no
    assert "not dropped" in capsys.readouterr().out


def test_a_forgotten_file_stays_forgotten_when_its_table_is_dropped_later(folder, catalog):
    source = next(s for s in catalog.sources() if s["target_table"] == "shop.orders")
    assert catalog.forget_source(source["id"])["was"] == "imported"
    assert [t["name"] for t in catalog.list_tables()] == ["shop.customers", "shop.orders"]  # the table is not touched
    catalog.drop_table("shop.orders")
    assert status(catalog)["shop.orders"] == "forgotten" and catalog.scan()["dropped"] == []
