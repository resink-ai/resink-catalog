"""Parquet from pandas: a column with no values (and every column of an empty table) has the Arrow type `null`, which
Iceberg cannot store. It becomes a nullable string, and the import result says so."""

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from resink_catalog.app import create_app
from resink_catalog.cli import main


def write(path, df):
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return path


def test_an_all_null_column_imports_as_a_nullable_string_and_says_so(tmp_path, catalog):
    f = write(
        tmp_path / "film.parquet", pd.DataFrame({"id": [1, 2], "original_language_id": [None, None], "t": ["a", "b"]})
    )
    assert str(pq.read_schema(f).field("original_language_id").type) == "null"  # what pandas wrote
    r = catalog.import_file(f, "d.film")
    assert r.outcome == "created" and r.rows == 2
    t = catalog.iceberg.load_table(("d", "film"))
    assert str(t.schema().find_field("original_language_id").field_type) == "string"
    assert t.schema().find_field("original_language_id").required is False  # nullable
    assert catalog.read_table("d.film")["original_language_id"].isna().all()
    assert len(r.notes) == 1
    assert (
        "original_language_id" in r.notes[0] and "nullable string" in r.notes[0] and "every value is null" in r.notes[0]
    )


def test_an_empty_table_imports_with_every_column_a_nullable_string(tmp_path, catalog):
    f = write(
        tmp_path / "orders.parquet",
        pd.DataFrame({"id": pd.Series([], dtype=object), "who": pd.Series([], dtype=object)}),
    )
    r = catalog.import_file(f, "d.orders")
    assert r.outcome == "created" and r.rows == 0 and r.error is None
    assert [n.split(":")[0] for n in r.notes] == ["column id", "column who"]
    assert all("the file has no rows" in n for n in r.notes)
    assert catalog.list_tables()[0]["rows"] == 0


def test_typed_columns_are_left_alone_and_have_no_note(tmp_path, catalog):
    r = catalog.import_file(write(tmp_path / "t.parquet", pd.DataFrame({"id": [1], "x": [1.5]})), "d.t")
    assert r.notes == [] and r.outcome == "created"


def test_a_null_inside_a_list_is_typed_too(tmp_path, catalog):
    table = pa.table({"id": [1, 2], "tags": pa.array([[], []], pa.list_(pa.null()))})
    f = tmp_path / "n.parquet"
    pq.write_table(table, f)
    r = catalog.import_file(f, "d.n")
    assert r.outcome == "created", r.error
    assert any("tags" in n for n in r.notes)


def test_a_later_file_with_real_values_for_that_column_gives_it_their_type(tmp_path, catalog):
    catalog.import_file(write(tmp_path / "a.parquet", pd.DataFrame({"id": [1], "v": [None]})), "d.t")
    r = catalog.import_file(write(tmp_path / "b.parquet", pd.DataFrame({"id": [2], "v": [5]})), "d.t")
    assert r.outcome == "updated", r.error  # the column had no value: nothing to convert, so it takes the type
    assert any("column v of d.t had no value in any row" in n for n in r.notes)
    t = catalog.iceberg.load_table(("d", "t"))
    assert str(t.schema().find_field("v").field_type) == "long"
    assert catalog.read_table("d.t")["v"].dropna().tolist() == [5]


def test_every_table_of_a_folder_of_pandas_exports_imports(tmp_path, catalog):
    root = tmp_path / "db"
    write(root / "film.parquet", pd.DataFrame({"id": [1], "x": [None]}))
    write(root / "empty.parquet", pd.DataFrame({"a": pd.Series([], dtype=object)}))
    write(root / "ok.parquet", pd.DataFrame({"a": [1]}))
    catalog.add_folder(root)
    out = catalog.import_folder(root)
    assert sorted(r.outcome for r in out) == ["created", "created", "created"]
    assert sorted(r.table for r in out if r.notes) == ["db.empty", "db.film"]


def test_the_cli_prints_the_notes(tmp_path, capsys):
    f = write(tmp_path / "film.parquet", pd.DataFrame({"id": [1], "x": [None]}))
    assert main(["import", str(f), "--table", "d.film", "--home", str(tmp_path / "h")]) == 0
    out = capsys.readouterr().out
    assert "created" in out and "note: column x" in out and "nullable string" in out


def test_the_api_returns_the_notes_with_the_result_and_the_preview(tmp_path, home):
    write(tmp_path / "film.parquet", pd.DataFrame({"id": [1], "x": [None]}))
    api = TestClient(create_app("t", home), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"})
    (source,) = api.post("/api/v1/roots", json={"path": str(tmp_path)}).json()
    prev = api.get(f"/api/v1/sources/{source['id']}/preview").json()
    assert prev["error"] is None and [c["type"] for c in prev["columns"]] == ["long", "string"]
    assert "column x" in prev["notes"][0]
    res = api.post("/api/v1/sources/import", json={"source_id": source["id"]}).json()
    assert res[0]["outcome"] == "created" and "column x" in res[0]["notes"][0]
