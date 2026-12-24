"""SQLite databases import directly: one namespace per database, one table per table, declared types kept where the
values fit and every change reported, views and skipped files listed with a reason, re-import by changed table."""

import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog, sqlite_reader
from resink_catalog.app import create_app
from resink_catalog.cli import main
from resink_catalog.home import init_db


def make_db(path, script):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(script)
    con.commit()
    con.close()
    return path


SHOP = """
create table customer (id integer primary key, name text not null, balance decimal(10,2), vip boolean, born date,
                       seen datetime, note, photo blob);
insert into customer values (1, 'Ann', 19.99, 1, '1990-05-17', '2020-01-02 03:04:05.5', 'x', x'00ff');
insert into customer values (2, 'Bo', 5, 0, '1985-12-01', '2021-06-30 23:59:59', 7, null);
insert into customer values (3, 'Cy', null, null, null, null, null, null);
create table orders (id integer, customer_id integer, total real, placed text);
insert into orders values (1, 1, 10.5, '2020-01-01'), (2, 1, 3, '2020-01-02'), (3, 2, 99.25, '2020-02-01');
create table empty_one (a integer, b text, c date);
create view big_orders as select * from orders where total > 5;
"""


def read(catalog, name):
    return catalog.iceberg.load_table(tuple(name.split("."))).scan().to_arrow()


def test_a_sqlite_file_is_one_namespace_with_one_table_per_table(tmp_path, catalog):
    db = make_db(tmp_path / "Corner Shop.sqlite", SHOP)
    results = catalog.import_database(db)
    by = {r.table: r for r in results}
    assert sorted(by) == [
        "corner_shop.big_orders",
        "corner_shop.customer",
        "corner_shop.empty_one",
        "corner_shop.orders",
    ]
    assert {t: by[t].outcome for t in by} == {
        "corner_shop.customer": "created",
        "corner_shop.orders": "created",
        "corner_shop.empty_one": "created",
        "corner_shop.big_orders": "skipped",
    }
    assert (
        "a view" in by["corner_shop.big_orders"].error
        and "select * from orders where total > 5" in by["corner_shop.big_orders"].error
    )
    assert [t["name"] for t in catalog.list_tables()] == [
        "corner_shop.customer",
        "corner_shop.empty_one",
        "corner_shop.orders",
    ]
    assert catalog.query("select count(*) as n from orders", namespace="corner_shop")["n"].tolist() == [3]


def test_declared_types_are_kept_and_values_are_identical_to_sqlite(tmp_path, catalog):
    db = make_db(tmp_path / "shop.sqlite", SHOP)
    catalog.import_database(db)
    t = read(catalog, "shop.customer")
    assert {f.name: str(f.type) for f in t.schema} == {
        "id": "int64",
        "name": "string",
        "balance": "decimal128(10, 2)",
        "vip": "int64",  # SQLite's BOOLEAN is the integers 0 and 1
        "born": "string",  # dates and times are text in SQLite, and stay text
        "seen": "string",
        "note": "string",  # no declared type, a number and a text: by value
        "photo": "binary",
    }
    rows = {r["id"]: r for r in t.to_pylist()}
    assert rows[1]["balance"] == Decimal("19.99") and rows[2]["balance"] == Decimal("5.00")
    assert [rows[i]["vip"] for i in (1, 2, 3)] == [1, 0, None]
    assert rows[1]["born"] == "1990-05-17" and rows[2]["born"] == "1985-12-01"
    assert rows[1]["seen"] == "2020-01-02 03:04:05.5"
    assert rows[1]["photo"] == b"\x00\xff" and rows[2]["photo"] is None
    assert [rows[i]["note"] for i in (1, 2, 3)] == ["x", "7", None]
    con = sqlite3.connect(db)
    assert [tuple(r[k] for k in ("id", "name")) for r in t.to_pylist()] == con.execute(
        "select id, name from customer"
    ).fetchall()
    assert read(catalog, "shop.orders").to_pylist() == [
        dict(zip(("id", "customer_id", "total", "placed"), r, strict=True)) for r in con.execute("select * from orders")
    ]


def test_every_coercion_is_reported_with_a_value_that_shows_why(tmp_path, catalog):
    db = make_db(
        tmp_path / "loose.sqlite",
        """
        create table t (a integer, b integer, c date, d timestamp with time zone, e real, f numeric, g text, h integer,
                        i date);
        insert into t values (1, 1, '2020-01-01', '2017-09-10 09:50:00+03', 1.5, 1, 'x', 1, '2020-01-01');
        insert into t values (2, '', '31/8/20', '2017-09-10 09:50:00+03', 'n/a', 'z', 'y', 2.5, 2020);
        """,
    )
    (r,) = [x for x in catalog.import_database(db)]
    assert r.outcome == "created"
    types = {f.name: str(f.type) for f in read(catalog, "loose.t").schema}
    assert types == {
        "a": "int64",
        "b": "int64",  # an integer and '' : the '' is read as null
        "c": "string",
        "d": "string",
        "e": "string",
        "f": "string",
        "g": "string",
        "h": "double",
        "i": "string",
    }
    notes = "\n".join(r.notes)
    assert "column b: declared INTEGER; 1 empty-string values ('') were read as null" in notes
    assert "column h: declared INTEGER, but 1 values are not whole numbers; stored as double" in notes
    assert "column i: declared date, 1 of 2 values are not text (for example 2020); stored as string" in notes
    assert "column e: declared REAL" in notes
    # dates and offsets are text in SQLite and stay exactly that: nothing to report, nothing converted
    assert not any(n.startswith(("column a", "column c", "column d", "column g")) for n in r.notes)
    rows = read(catalog, "loose.t").to_pylist()
    assert rows[0]["d"] == "2017-09-10 09:50:00+03" and rows[1]["c"] == "31/8/20" and rows[1]["b"] is None
    assert rows[0]["e"] == "1.5" and rows[1]["f"] == "z" and rows[1]["i"] == "2020"


def test_a_decimal_that_does_not_fit_its_declared_precision_is_a_double(tmp_path, catalog):
    db = make_db(tmp_path / "m.sqlite", "create table t (p decimal(5,2)); insert into t values (1.25), (123.456);")
    (r,) = catalog.import_database(db)
    assert {f.name: str(f.type) for f in read(catalog, "m.t").schema} == {"p": "double"} and r.error is None
    assert read(catalog, "m.t")["p"].to_pylist() == [1.25, 123.456]


def test_tables_larger_than_a_chunk_are_read_whole(tmp_path, catalog, monkeypatch):
    monkeypatch.setattr(sqlite_reader, "CHUNK", 3)
    db = make_db(
        tmp_path / "c.sqlite",
        "create table t (a integer, b text); " + "".join(f"insert into t values ({i}, 'v{i}');" for i in range(10)),
    )
    catalog.import_database(db)
    assert read(catalog, "c.t").to_pylist() == [{"a": i, "b": f"v{i}"} for i in range(10)]


def test_invalid_utf8_is_replaced_and_reported(tmp_path, catalog):
    db = make_db(tmp_path / "u.sqlite", "create table t (s text);")
    con = sqlite3.connect(db)
    con.text_factory = bytes
    con.execute("insert into t values (cast(? as text))", (b"caf\xe9",))
    con.commit()
    con.close()
    (r,) = catalog.import_database(db)
    assert read(catalog, "u.t").to_pylist() == [{"s": "caf�"}]
    assert any("not valid UTF-8" in n for n in r.notes)


def test_add_folder_names_a_namespace_for_each_database_and_reports_what_it_skips(tmp_path, catalog):
    root = tmp_path / "data"
    make_db(root / "pagila.sqlite", "create table actor (id integer); create view v as select * from actor;")
    make_db(root / "sub" / "chinook.db", "create table actor (id integer); create table track (id integer);")
    (root / "sheet.xlsx").write_text("x")
    (root / "archive.zip").write_text("x")
    (root / "fake.db").write_text("this is not sqlite")
    (root / "README.md").write_text("hi")
    (root / "logo.png").write_text("x")
    (root / "plain.csv").parent.mkdir(exist_ok=True)
    (root / "plain.csv").write_text("a,b\n1,2\n")
    report = catalog.add_folder_report(root)
    by = {(Path(s["path"]).relative_to(root).as_posix(), s["member"]): s for s in report["sources"]}
    assert by[("pagila.sqlite", "actor")]["target_table"] == "pagila.actor"
    assert by[("sub/chinook.db", "actor")]["target_table"] == "chinook.actor"  # not pagila.actor_2
    assert by[("sub/chinook.db", "track")]["target_table"] == "chinook.track"
    assert by[("plain.csv", "")]["target_table"] == "data.plain"
    assert {k: v["status"] for k, v in by.items() if v["status"] == "skipped"} == {
        ("pagila.sqlite", "v"): "skipped",
        ("sheet.xlsx", ""): "skipped",
        ("archive.zip", ""): "skipped",
        ("fake.db", ""): "skipped",
    }
    assert (
        "a view" in by[("pagila.sqlite", "v")]["error"] and "select * from actor" in by[("pagila.sqlite", "v")]["error"]
    )
    assert "not a complete Excel file" in by[("sheet.xlsx", "")]["error"]
    assert "unpack it first" in by[("archive.zip", "")]["error"]
    assert "without the SQLite header" in by[("fake.db", "")]["error"]
    assert report["ignored"] == {".md": 1, ".png": 1}
    out = catalog.import_folder(root)
    assert sorted(r.table for r in out) == ["chinook.actor", "chinook.track", "data.plain", "pagila.actor"]
    assert all(r.outcome == "created" for r in out)


def test_two_databases_with_the_same_name_clash_and_nothing_is_renamed(tmp_path, catalog):
    make_db(tmp_path / "a" / "shop.sqlite", "create table t (x integer);")
    make_db(tmp_path / "b" / "shop.sqlite", "create table t (x integer);")
    found = catalog.add_folder(tmp_path)
    assert [s["status"] for s in found] == ["clash", "clash"] and {s["target_table"] for s in found} == {"shop.t"}


def test_reimport_writes_a_new_snapshot_only_for_the_table_that_changed(tmp_path, catalog):
    db = make_db(
        tmp_path / "db" / "s.sqlite",
        "create table a (x integer); create table b (y integer); insert into a values (1); insert into b values (1);",
    )
    catalog.add_folder(tmp_path / "db")
    catalog.import_folder(tmp_path / "db")
    snaps = lambda n: [s["snapshot_id"] for s in catalog.table_info(n)["snapshots"]]  # noqa: E731
    before = {n: snaps(n) for n in ("s.a", "s.b")}
    con = sqlite3.connect(db)
    con.execute("insert into a values (2)")
    con.commit()
    con.close()
    report = catalog.scan(apply=True)
    # the file changed, both tables were looked at, but only the one that changed is counted as changed or imported
    assert [c.endswith("(a)") for c in report["changed"]] == [True] and len(report["unchanged"]) == 1
    assert {r["table"]: r["outcome"] for r in report["imported"]} == {"s.a": "updated"}
    assert len(snaps("s.a")) > len(before["s.a"]) and snaps("s.b") == before["s.b"]
    assert catalog.read_table("s.a")["x"].tolist() == [1, 2]
    assert {s["status"] for s in catalog.sources()} == {"imported"}
    # a table that is gone from the file is reported, not forgotten
    con = sqlite3.connect(db)
    con.execute("drop table b")
    con.commit()
    con.close()
    report = catalog.scan()
    assert any("(b)" in m for m in report["missing"])
    gone = [s for s in catalog.sources() if s["member"] == "b"][0]
    assert gone["status"] == "missing" and "no longer in the database" in gone["error"]


def test_the_catalogs_own_data_is_not_imported_when_its_folder_is_added(tmp_path, home):
    cat = Catalog(home)
    (home / "notes.csv").write_text("a\n1\n")
    report = cat.add_folder_report(home.parent)
    assert not [s for s in report["sources"] if str(home) in s["path"]]
    assert report["ignored"].get("(the catalog's own data)", 0) >= 1


def test_the_cli_imports_a_database_and_lists_what_it_skipped(tmp_path, capsys):
    db = make_db(tmp_path / "Shop.sqlite", SHOP)
    home = str(tmp_path / "h")
    assert main(["import", str(db), "--home", home]) == 0
    out = capsys.readouterr().out
    assert "created" in out and "shop.customer" in out and "skipped" in out and "shop.big_orders" in out
    assert "note: column note" in out
    assert main(["import", str(db), "--table", "x.y", "--home", home]) == 2
    capsys.readouterr()
    other = make_db(tmp_path / "Other.sqlite", "create table orders (id integer);")
    assert main(["import", str(other), "--namespace", "mine", "--home", home]) == 0
    assert "mine.orders" in capsys.readouterr().out
    assert main(["import", str(db), "--namespace", "again", "--home", home]) == 1  # already imported as shop.*
    assert "already imported as shop.customer" in capsys.readouterr().out


def test_add_folder_with_nothing_to_import_fails_and_says_why(tmp_path, capsys):
    root = tmp_path / "d"
    root.mkdir()
    (root / "a.xlsx").write_text("x")
    (root / "b.json").write_text("{}")
    home = str(tmp_path / "h")
    assert main(["add-folder", str(root), "--home", home]) == 1
    out = capsys.readouterr().out
    assert "skipped" in out and "a.xlsx" in out and "nothing to import" in out and "2 data files were skipped" in out
    empty = tmp_path / "e"
    empty.mkdir()
    (empty / "README.md").write_text("x")
    assert main(["add-folder", str(empty), "--home", home]) == 1
    assert "no CSV, Parquet, SQLite or Excel files found" in capsys.readouterr().out


def test_the_http_api_imports_a_database_and_shows_the_member(tmp_path, home):
    db = make_db(tmp_path / "shop.sqlite", SHOP)
    api = TestClient(create_app("t", home), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"})
    found = api.post("/api/v1/roots", json={"path": str(tmp_path)}).json()
    assert {s["member"] for s in found} == {"customer", "orders", "empty_one", "big_orders"}
    pre = api.get(f"/api/v1/sources/{next(s['id'] for s in found if s['member'] == 'customer')}/preview").json()
    assert {c["name"]: c["type"] for c in pre["columns"]}[
        "balance"
    ] == "decimal(10,2)"  # a declared decimal stays exact
    res = api.post("/api/v1/sources/import", json={"file": str(db), "namespace": "mine"}).json()
    assert {r["table"]: r["outcome"] for r in res} == {
        "mine.big_orders": "skipped",
        "mine.customer": "created",
        "mine.empty_one": "created",
        "mine.orders": "created",
    }
    assert api.post("/api/v1/sources/import", json={"file": str(db), "table": "a.b"}).status_code == 400


def test_a_catalog_made_before_databases_upgrades_and_keeps_its_sources(tmp_path):
    home = tmp_path / "old"
    home.mkdir()
    con = sqlite3.connect(home / "catalog.db")
    con.executescript(
        """
        create table data_roots (id integer primary key autoincrement, path text not null unique, name text not null, last_scan text);
        create table data_sources (id integer primary key autoincrement, root_id integer, path text not null unique,
            format text not null, content_hash text, target_table text not null, mode text not null default 'overwrite',
            last_import text, status text not null, error text, rows integer, column_types text);
        insert into data_sources (id, path, format, target_table, status) values (7, '/x/a.csv', 'csv', 'x.a', 'imported');
        """
    )
    con.commit()
    con.close()
    init_db(home)
    con = sqlite3.connect(home / "catalog.db")
    assert con.execute("select id, path, member, target_table, table_digest from data_sources").fetchall() == [
        (7, "/x/a.csv", "", "x.a", None)
    ]
    con.execute(
        "insert into data_sources (path, member, format, target_table, status) values ('/x/a.csv', 't', 'sqlite', 'x.t', 'proposed')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "insert into data_sources (path, member, format, target_table, status) values ('/x/a.csv', 't', 'sqlite', 'x.u', 'proposed')"
        )
