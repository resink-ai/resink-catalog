"""One namespace per database: a folder of databases is not flattened, and a name clash is shown, never renamed away."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from resink_catalog.app import create_app
from resink_catalog.cli import main


def csv(path, rows=("1,a",), head="id,name"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + "\n" + "\n".join(rows) + "\n")
    return path


def tables(catalog):
    return sorted(t["name"] for t in catalog.list_tables())


def test_each_subfolder_is_a_database_with_its_own_namespace(tmp_path, catalog):
    root = tmp_path / "myexports"
    for db in ("Pagila", "sqlite-sakila", "chinook"):
        csv(root / db / "customer.csv", [f"1,{db}"])
        csv(root / db / "actor.csv", [f"1,{db}"])
    proposal = catalog.add_folder(root)
    assert sorted(s["target_table"] for s in proposal) == sorted(
        f"{ns}.{t}" for ns in ("pagila", "sqlite_sakila", "chinook") for t in ("actor", "customer")
    )
    assert all(s["status"] == "proposed" for s in proposal)  # no actor_2, customer_3
    catalog.import_folder(root)
    assert "myexports" not in {t.split(".")[0] for t in tables(catalog)}
    assert catalog.query("select name from customer", namespace="pagila")["name"].tolist() == ["Pagila"]
    assert catalog.query("select name from chinook.customer")["name"].tolist() == ["chinook"]


def test_files_directly_in_the_folder_use_the_folders_name_and_subfolders_their_own(tmp_path, catalog):
    root = tmp_path / "Shop Data"
    csv(root / "orders.csv")
    csv(root / "archive" / "orders.csv")
    proposal = {Path(s["path"]).relative_to(root).as_posix(): s["target_table"] for s in catalog.add_folder(root)}
    assert proposal == {"orders.csv": "shop_data.orders", "archive/orders.csv": "archive.orders"}


def test_the_namespace_name_is_sanitized(tmp_path, catalog):
    root = tmp_path / "exports"
    csv(root / "My DB (v2)" / "t.csv")
    csv(root / "2024" / "t.csv")
    names = sorted(s["target_table"] for s in catalog.add_folder(root))
    assert names == ["my_db_v2.t", "t_2024.t"]


def test_nested_folders_belong_to_the_database_of_their_first_level_subfolder(tmp_path, catalog):
    root = tmp_path / "exports"
    csv(root / "db1" / "part" / "a.csv")
    assert [s["target_table"] for s in catalog.add_folder(root)] == ["db1.a"]


def test_a_clash_inside_one_namespace_is_shown_and_nothing_is_renamed(tmp_path, catalog):
    root = tmp_path / "exports"
    csv(root / "db" / "orders.csv", ["1,top"])
    csv(root / "db" / "old" / "orders.csv", ["1,old"])
    csv(root / "db" / "other.csv")
    proposal = {Path(s["path"]).relative_to(root).as_posix(): s for s in catalog.add_folder(root)}
    for p in ("db/orders.csv", "db/old/orders.csv"):
        assert proposal[p]["status"] == "clash" and proposal[p]["target_table"] == "db.orders"
        assert "wanted by more than one file" in proposal[p]["error"]
    assert proposal["db/other.csv"]["status"] == "proposed"
    out = catalog.import_folder(root)  # only the one that is not in a clash
    assert [r.table for r in out] == ["db.other"]
    assert tables(catalog) == ["db.other"]


def test_the_user_chooses_a_table_name_and_the_other_file_is_free(tmp_path, catalog):
    root = tmp_path / "exports"
    top = csv(root / "db" / "orders.csv", ["1,top"])
    old = csv(root / "db" / "old" / "orders.csv", ["1,old"])
    catalog.add_folder(root)
    ids = {s["path"]: s["id"] for s in catalog.sources()}
    with pytest.raises(Exception, match="not a table name"):
        catalog.set_table(ids[str(old)], "bad name!")
    changed = catalog.set_table(ids[str(old)], "db.orders_old")
    assert changed["status"] == "proposed" and changed["error"] is None
    assert {s["path"]: s["status"] for s in catalog.sources()}[str(top)] == "proposed"  # the clash is gone for it
    catalog.import_folder(root)
    assert tables(catalog) == ["db.orders", "db.orders_old"]
    assert catalog.query("select name from db.orders_old")["name"].tolist() == ["old"]
    with pytest.raises(Exception, match="already imported"):
        catalog.set_table(ids[str(old)], "db.again")


def test_choosing_a_name_another_file_has_is_refused(tmp_path, catalog):
    root = tmp_path / "exports"
    csv(root / "db" / "a.csv")
    b = csv(root / "db" / "b.csv")
    catalog.add_folder(root)
    ids = {s["path"]: s["id"] for s in catalog.sources()}
    with pytest.raises(Exception, match="already the table of"):
        catalog.set_table(ids[str(b)], "db.a")


def test_a_second_folder_cannot_silently_take_an_existing_table(tmp_path, catalog):
    one = tmp_path / "one"
    csv(one / "db" / "t.csv", ["1,first"])
    catalog.add_folder(one)
    catalog.import_folder(one)
    two = tmp_path / "two"
    csv(two / "db" / "t.csv", ["1,second"])
    (s,) = catalog.add_folder(two)
    assert s["status"] == "clash" and s["target_table"] == "db.t"
    catalog.import_folder(two)
    assert catalog.read_table("db.t")["name"].tolist() == ["first"]  # not overwritten


def test_a_rescan_does_not_make_a_source_clash_with_itself(tmp_path, catalog):
    root = tmp_path / "exports"
    csv(root / "db" / "t.csv")
    catalog.add_folder(root)
    catalog.import_folder(root)
    assert [s["status"] for s in catalog.add_folder(root)] == ["imported"]
    assert catalog.scan()["unchanged"]


def test_the_http_api_chooses_a_table_name(tmp_path, home):
    root = tmp_path / "exports"
    csv(root / "db" / "orders.csv")
    csv(root / "db" / "x" / "orders.csv")
    api = TestClient(create_app("t", home), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"})
    found = api.post("/api/v1/roots", json={"path": str(root)}).json()
    assert [s["status"] for s in found] == ["clash", "clash"]
    r = api.post(f"/api/v1/sources/{found[1]['id']}/table", json={"table": "db.orders_x"})
    assert r.status_code == 200 and r.json()["status"] == "proposed"
    assert api.post(f"/api/v1/sources/{found[0]['id']}/table", json={"table": "no good"}).status_code == 400


def test_the_cli_lists_clashes_and_fails_the_folder_import(tmp_path, capsys):
    root = tmp_path / "exports"
    csv(root / "db" / "orders.csv")
    csv(root / "db" / "x" / "orders.csv")
    home = str(tmp_path / "h")
    assert main(["add-folder", str(root), "--home", home]) == 0
    out = capsys.readouterr().out
    assert "clash" in out and "choose a table name" in out
    assert main(["import", str(root), "--home", home]) == 1
    assert "not imported (name clash)" in capsys.readouterr().err


def test_add_folder_reads_only_the_start_of_a_large_csv(tmp_path, catalog, monkeypatch):
    from resink_catalog import readers

    big = tmp_path / "exports" / "db" / "big.csv"
    big.parent.mkdir(parents=True)
    big.write_text("id,name\n" + "\n".join(f"{i},name number {i}" for i in range(120_000)) + "\n")
    assert big.stat().st_size > 2 * readers.HEAD_BYTES
    sizes = []
    real = readers.duckdb.read_csv

    def spy(path, *a, **k):
        sizes.append(__import__("os").path.getsize(path))
        return real(path, *a, **k)

    monkeypatch.setattr(readers.duckdb, "read_csv", spy)
    (s,) = catalog.add_folder(tmp_path / "exports")
    assert s["status"] == "proposed" and s["target_table"] == "db.big"
    assert sizes and max(sizes) <= readers.HEAD_BYTES  # a piece of the file, never all of it
    sizes.clear()
    catalog.import_folder(tmp_path / "exports")
    assert max(sizes) > readers.HEAD_BYTES  # the import does read it all
    assert catalog.query("select count(*) as n from big", namespace="db")["n"].tolist() == [120_000]


def test_columns_are_found_when_the_first_lines_cannot_tell(tmp_path):
    from resink_catalog.readers import HEAD_BYTES, csv_columns

    f = tmp_path / "q.csv"  # one quoted value spanning past the first part of the file
    f.write_text('id,note\n1,"' + "x" * (HEAD_BYTES * 2) + '"\n2,b\n')
    assert csv_columns(f) == ["id", "note"]
