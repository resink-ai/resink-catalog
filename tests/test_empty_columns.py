"""A column with no value in any row of its table takes the type of the first file that brings values, so the order
the files of an export are imported in does not change the table; not on a table pushed to the cloud."""

from pathlib import Path

import pytest
from push_helpers import make_pusher

from resink_catalog.catalog import Catalog

HEAD = "Name,Created at,Cancelled at,Discount\n"
FILES = {
    "orders_2026-08.csv": [
        "#1,2026-08-01 10:00:00 -0400,2026-08-02 09:00:00 -0400,1.50",
        "#2,2026-08-03 23:30:00 -0400,,",
    ],
    "orders_2026-09.csv": ["#3,2026-09-01 10:00:00 -0400,,", "#4,2026-09-02 10:00:00 -0400,,"],
    "orders_2026-11.csv": ["#5,2026-11-01 10:00:00 -0500,,", "#6,2026-11-02 10:00:00 -0500,,"],
}


def build(cat: Catalog, d: Path, order: list[str]) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    for name, rows in FILES.items():
        (d / name).write_text(HEAD + "".join(r + "\n" for r in rows))
    cat.add_folder(d)
    ids = {Path(s["path"]).name: s["id"] for s in cat.sources()}
    results = {}
    for name in order:
        r = cat.import_source(ids[name])
        assert r.outcome in ("created", "updated"), (name, r.error, r.question)
        results[name] = r
    return results


def table_of(cat) -> str:
    (t,) = {s["target_table"] for s in cat.sources()}
    return t


def shape(cat) -> tuple:
    t = table_of(cat)
    tbl = cat.iceberg.load_table(tuple(t.split(".")))
    kinds = [(f.name, str(f.field_type)) for f in tbl.schema().fields]
    cols = ", ".join('CAST("' + n + '" AS VARCHAR)' for n, _ in kinds if n != "_source_file")
    rows = cat.query_json(f"SELECT {cols} FROM {t} ORDER BY 1")["rows"]
    return kinds, rows


@pytest.mark.parametrize("order", [["orders_2026-11.csv", "orders_2026-09.csv", "orders_2026-08.csv"]])
def test_the_order_of_import_does_not_change_an_empty_column(tmp_path, order):
    a, b = Catalog(tmp_path / "a"), Catalog(tmp_path / "b")
    try:
        build(a, tmp_path / "shop-a", sorted(FILES))
        res = build(b, tmp_path / "shop-b", order)
        assert shape(a) == shape(b)
        kinds = dict(shape(b)[0])
        assert kinds["Cancelled at"] == "timestamp" and kinds["Cancelled at (UTC)"] == "timestamptz"
        assert kinds["Discount"] == "double"
        notes = res["orders_2026-08.csv"].notes
        assert any("column Cancelled at of" in n and "had no value in any row" in n and "timestamp" in n for n in notes)
        assert any("column Discount of" in n and "had no value in any row" in n for n in notes)
        names = [n for n, _ in shape(b)[0]]
        assert names.index("Cancelled at") < names.index("Discount")  # the column keeps its place
    finally:
        a.close()
        b.close()


def test_a_text_column_with_one_value_stays_text(catalog, tmp_path):
    d = tmp_path / "shop"
    d.mkdir()
    (d / "orders_2026-09.csv").write_text(
        HEAD + "#3,2026-09-01 10:00:00 -0400,see note,\n#4,2026-09-02 10:00:00 -0400,,\n"
    )
    (d / "orders_2026-10.csv").write_text(HEAD + "#7,2026-10-01 10:00:00 -0400,,\n#8,2026-10-02 10:00:00 -0400,,\n")
    catalog.add_folder(d)
    catalog.import_folder(d)
    (d / "orders_2026-11.csv").write_text(
        HEAD + "#5,2026-11-01 10:00:00 -0500,2026-11-02 10:00:00 -0500,\n#6,2026-11-02 10:00:00 -0500,,\n"
    )
    catalog.add_folder(d)
    r = {Path(x.path).name: x for x in catalog.import_folder(d)}["orders_2026-11.csv"]
    tbl = catalog.iceberg.load_table(tuple(table_of(catalog).split(".")))
    assert str(tbl.schema().find_field("Cancelled at").field_type) == "string"
    assert any("kept as text, as it is in the table" in n for n in r.notes)


def test_a_pushed_table_keeps_its_empty_text_column_with_a_note(cloud, device, catalog, tmp_path):
    d = tmp_path / "shop"
    build(catalog, d, ["orders_2026-11.csv", "orders_2026-09.csv"])
    t = table_of(catalog)
    make_pusher(catalog, device, cloud).push(t)
    r = catalog.import_source({Path(s["path"]).name: s["id"] for s in catalog.sources()}["orders_2026-08.csv"])
    assert r.outcome == "updated", r.error
    tbl = catalog.iceberg.load_table(tuple(t.split(".")))
    assert str(tbl.schema().find_field("Cancelled at").field_type) == "string"
    note = next(n for n in r.notes if "column Cancelled at" in n)
    assert "kept as text" in note and "pushed to the cloud" in note
    assert catalog.query_json(f'SELECT "Cancelled at" FROM {t} WHERE "Name" = \'#1\'')["rows"] == [
        ["2026-08-02 09:00:00 -0400"]
    ]
    assert make_pusher(catalog, device, cloud).push(t).snapshots >= 1  # and it still pushes
