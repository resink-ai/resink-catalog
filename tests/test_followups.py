"""Follow-ups after the Spider2 checks: '' in a numeric SQLite column is null, scan counts only tables that got a
snapshot, forget names the table, CTE scope, comments before USE, and a folder stays in one namespace."""

import sqlite3
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest

from resink_catalog import Catalog
from resink_catalog.query import QueryError, query_arrow

TOKEN = "t0k"
H = {"Authorization": f"Bearer {TOKEN}"}


def make_db(path, script):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(script)
    con.commit()
    con.close()
    return path


def read(cat, name):
    return cat.iceberg.load_table(tuple(name.split("."))).scan().to_arrow()


# ---- '' in a numeric column


def test_numbers_with_empty_strings_import_as_numbers_and_the_empties_are_null(tmp_path, catalog):
    db = make_db(
        tmp_path / "bb.sqlite",
        """create table batting (id integer, ab numeric, avg real, sal decimal(8,2), name text, code integer);
        insert into batting values (1, 10, 0.5, 10.25, '', 5), (2, '', '', '', '', 6), (3, 7, 0.25, 3, 'x', 7),
                                   (4, null, null, null, null, 8);
        update batting set code = 'abc' where id = 4;""",
    )
    r = {x.table: x for x in catalog.import_database(db)}["bb.batting"]
    t = read(catalog, "bb.batting")
    assert t.schema.field("ab").type == pa.int64()
    assert t.schema.field("avg").type == pa.float64()
    assert str(t.schema.field("sal").type) == "decimal128(8, 2)"
    assert t.column("ab").to_pylist() == [10, None, 7, None]
    assert t.column("avg").to_pylist() == [0.5, None, 0.25, None]
    assert str(t.column("sal").to_pylist()[2]) == "3.00" and t.column("sal").to_pylist()[1] is None
    notes = " ".join(r.notes)
    assert "column ab" in notes and "1 empty-string" in notes and "read as null" in notes
    assert "column avg" in notes and "column sal" in notes
    # a text column keeps its '' as text; an integer column with a word is not numbers-and-empties: falls back
    assert t.column("name").to_pylist() == ["", "", "x", None]
    assert t.schema.field("code").type == pa.string()
    assert "column code" in notes and "mixed values" in notes


def test_a_column_with_other_text_besides_empties_still_falls_back(tmp_path, catalog):
    db = make_db(tmp_path / "m.sqlite", "create table t (a integer); insert into t values (1), (''), ('n/a'), (3);")
    r = catalog.import_database(db)[0]
    t = read(catalog, "m.t")
    assert t.schema.field("a").type == pa.string()
    assert t.column("a").to_pylist() == ["1", "", "n/a", "3"]
    assert "mixed values" in " ".join(r.notes)


# ---- scan counts


def test_scan_apply_counts_only_the_tables_that_changed(tmp_path, catalog):
    db = make_db(
        tmp_path / "d" / "shop.sqlite",
        "create table a (x integer); create table b (x integer); create table c (x integer);"
        "insert into a values (1); insert into b values (1); insert into c values (1);",
    )
    catalog.add_folder(tmp_path / "d")
    catalog.import_folder(tmp_path / "d")
    con = sqlite3.connect(db)
    con.execute("insert into b values (2)")
    con.commit()
    con.close()
    snaps = {n: len(catalog.iceberg.load_table(("shop", n)).snapshots()) for n in "abc"}
    rep = catalog.scan(apply=True)
    assert [x for x in rep["changed"]] == [f"{db} (b)"]
    assert len(rep["imported"]) == 1 and rep["imported"][0]["table"] == "shop.b"
    assert len(rep["unchanged"]) == 2
    after = {n: len(catalog.iceberg.load_table(("shop", n)).snapshots()) for n in "abc"}
    assert after["b"] > snaps["b"] and after["a"] == snaps["a"] and after["c"] == snaps["c"]


# ---- forget names the table


def test_forget_one_table_of_a_database_says_which(tmp_path, catalog, capsys):

    db = make_db(tmp_path / "d" / "chinook.sqlite", "create table a (x integer); create table b (x integer);")
    catalog.add_folder(tmp_path / "d")
    out = catalog.forget("chinook.a")
    assert out["forgotten"] == [f"{db} (a)"]
    assert catalog.source([s for s in catalog.sources() if s["member"] == "b"][0]["id"])["status"] == "proposed"


# ---- query: CTE scope and comments before USE


@pytest.fixture
def ns(home):
    cat = Catalog(home)
    cat.write_table("a.t", pd.DataFrame({"id": [1, 2, 3]}))
    return cat


def test_a_cte_name_hides_a_table_only_inside_its_own_scope(ns):
    sql = "select count(*) from t, (with t as (select 1 as id) select * from t) q"
    assert query_arrow(ns.iceberg, sql, namespace="a").to_pylist() == [{"count_star()": 3}]
    # the outer t is the CTE here, so no table is read and nothing is missing
    assert query_arrow(ns.iceberg, "with t as (select 5 as v) select v from t", namespace="a").to_pylist() == [{"v": 5}]
    # a CTE that reads the table of its own name (not recursive) means the real table
    sql2 = "with t as (select id from t where id > 1) select count(*) as n from t"
    assert query_arrow(ns.iceberg, sql2, namespace="a").to_pylist() == [{"n": 2}]
    with pytest.raises(QueryError):
        query_arrow(ns.iceberg, "select * from nope", namespace="a")


def test_comments_before_use_are_ignored(ns):
    for sql in (
        "-- pick a\nUSE a; select count(*) as n from t",
        "/* x */ use a; select count(*) as n from t",
        "  -- one\n -- two\n\nUSE a;\nselect count(*) as n from t",
    ):
        assert query_arrow(ns.iceberg, sql).to_pylist() == [{"n": 3}], sql
    with pytest.raises(QueryError):  # two statements are still refused
        query_arrow(ns.iceberg, "-- c\nselect 1; select 2", namespace="a")


# ---- upgraded home: one folder, one namespace


def test_a_new_file_in_a_folder_goes_where_the_folders_tables_are(tmp_path, catalog):
    root = tmp_path / "data"
    (root / "music").mkdir(parents=True)
    (root / "music" / "albums.csv").write_text("id,t\n1,x\n")
    (root / "music" / "genres.csv").write_text("id,g\n1,rock\n")
    (root / "top.csv").write_text("k\n1\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    # a catalog from an older version had these tables under another namespace
    for s in catalog.sources():
        if "music" in s["path"]:
            catalog.rename_table(s["target_table"], f"data.{s['target_table'].split('.')[1]}")
    (root / "music" / "artists.csv").write_text("id,n\n1,a\n")
    (root / "extra.csv").write_text("k\n2\n")
    catalog.add_folder(root)
    got = {Path(s["path"]).name: s["target_table"] for s in catalog.sources()}
    assert got["artists.csv"] == "data.artists"  # with its neighbours
    assert got["albums.csv"] == "data.albums"
    assert got["extra.csv"].split(".")[0] == got["top.csv"].split(".")[0]  # top level: the usual rule


def test_folders_with_files_in_several_namespaces_use_the_usual_rule(tmp_path, catalog):
    root = tmp_path / "db"
    root.mkdir()
    (root / "a.csv").write_text("x\n1\n")
    (root / "b.csv").write_text("x\n1\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    catalog.rename_table("db.a", "other.a")
    (root / "c.csv").write_text("x\n1\n")
    catalog.add_folder(root)
    assert {Path(s["path"]).name: s["target_table"] for s in catalog.sources()}["c.csv"] == "db.c"


# ---- "" in a CSV


def test_empty_quoted_cells_in_a_file_with_no_other_quotes_are_null(tmp_path, catalog):
    p = tmp_path / "w.csv"
    p.write_text(
        "words\n"
        + "\n".join([f"w{i}" for i in range(50000)] + ['""'] + [f"x{i}" for i in range(50000)] + ['""'])
        + "\n"
    )
    r = catalog.import_file(p)
    t = catalog.read_table(catalog.sources()[0]["target_table"])
    assert t["words"].isna().sum() == 2 and '""' not in set(t["words"].dropna())
    assert any('exactly ""' in n and "read as null" in n for n in r.notes)
    # real quoted values are not touched
    q = tmp_path / "q.csv"
    q.write_text('id,s\n1,"a, b"\n2,""\n3,"say ""hi"""\n')
    from resink_catalog.readers import read_csv

    assert read_csv(q).column("s").to_pylist() == ["a, b", None, 'say "hi"']


# ---- inf and nan in numeric columns


def test_infinity_and_nan_text_in_a_numeric_column_are_floats(tmp_path, catalog):
    import math

    db = make_db(
        tmp_path / "pp.sqlite",
        """create table t (era numeric, n integer, only_int integer, w text, bad numeric);
        insert into t values (1, 1, 1, 'inf', 1), ('', 2, 2, 'x', 2), ('INF', 3, 3, 'y', 3), ('-Infinity', 4, 4, 'z', 'inf'),
                             (2.5, 5, 5, 'v', 'oops'), ('nan', 6, 'NaN', 'u', 7);""",
    )
    r = catalog.import_database(db)[0]
    t = read(catalog, "pp.t")
    assert t.schema.field("era").type == pa.float64()
    era = t.column("era").to_pylist()
    assert era[0] == 1.0 and era[1] is None and era[2] == math.inf and era[3] == -math.inf and era[4] == 2.5
    assert math.isnan(era[5])
    assert t.schema.field("only_int").type == pa.float64()  # integers and one 'NaN': double
    assert math.isnan(t.column("only_int").to_pylist()[5])
    assert t.schema.field("n").type == pa.int64()  # untouched
    assert t.schema.field("w").type == pa.string() and t.column("w").to_pylist()[0] == "inf"  # a text column
    assert t.schema.field("bad").type == pa.string()  # 'oops' is not one of them: falls back as before
    assert t.column("bad").to_pylist()[3] == "inf"
    notes = "\n".join(r.notes)
    assert "column era: declared numeric; 1 empty-string" in notes
    assert "column era: declared numeric; 3 text values spell infinity or not-a-number (for example" in notes
    assert "column only_int" in notes and "1 text values spell" in notes
    assert "column bad" in notes and "mixed values" in notes
