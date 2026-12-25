"""A column with no value in any row of its table takes the type of the first file that brings values, so the order
the files of an export are imported in does not change the table; not on a table pushed to the cloud."""

import json
import re
import shlex
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fake_cloud import schema_refused
from push_helpers import make_pusher
from pyiceberg.table import Transaction

from resink_catalog.catalog import Catalog
from resink_catalog.cloud.http import CloudError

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
        assert kinds["Discount"] == "decimal(18, 2)"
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


# ------------------------------------------------------------------ one rule: a type change that keeps every value

D2, D4 = pa.decimal128(18, 2), pa.decimal128(18, 4)


def pq_file(d: Path, name: str, ids: list, amounts: list, t) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    pq.write_table(pa.table({"id": pa.array(ids, pa.int64()), "amount": pa.array(amounts, t)}), f)
    return f


def amount_type(cat, table) -> str:
    return str(cat.iceberg.load_table(tuple(table.split("."))).schema().find_field("amount").field_type)


def amounts(cat, table) -> list:
    return [r[0] for r in cat.query_json(f"SELECT CAST(amount AS VARCHAR) FROM {table} ORDER BY id")["rows"]]


def test_whole_amounts_then_cents_become_exact_decimals(catalog, tmp_path):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [10, 25], pa.int64())
    pq_file(d, "pay_2026-09.parquet", [3, 4], [Decimal("7.25"), Decimal("12.50")], D2)
    catalog.add_folder(d)
    res = {Path(r.path).name: r for r in catalog.import_folder(d)}
    r = res["pay_2026-09.parquet"]
    assert r.outcome == "updated", r.error
    (table,) = {x.table for x in res.values()}
    assert amount_type(catalog, table) == "decimal(18, 2)"
    assert amounts(catalog, table) == ["10.00", "25.00", "7.25", "12.50"]
    assert any("is now decimal(18,2) instead of long" in n and "exactly the same" in n for n in r.notes)
    assert catalog.push_blockers(table) == []


def test_more_digits_after_the_point_in_a_later_file_are_kept_exactly(catalog, tmp_path):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [Decimal("10.50"), Decimal("1.25")], D2)
    pq_file(d, "pay_2026-09.parquet", [3, 4], [Decimal("0.0825"), Decimal("3.1000")], D4)
    catalog.add_folder(d)
    res = {Path(r.path).name: r for r in catalog.import_folder(d)}
    (table,) = {x.table for x in res.values()}
    assert amount_type(catalog, table) == "decimal(18, 4)"
    assert amounts(catalog, table) == ["10.5000", "1.2500", "0.0825", "3.1000"]


def test_a_larger_precision_changes_in_place_also_on_a_pushed_table(cloud, device, catalog, tmp_path):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [Decimal("10.50"), Decimal("1.25")], pa.decimal128(10, 2))
    pq_file(d, "pay_2026-09.parquet", [3, 4], [Decimal("5.00"), Decimal("6.00")], pa.decimal128(10, 2))
    catalog.add_folder(d)
    catalog.import_folder(d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    make_pusher(catalog, device, cloud).push(table)
    pq_file(d, "pay_2026-10.parquet", [5, 6], [Decimal("123456789012345.10"), Decimal("1.00")], pa.decimal128(20, 2))
    catalog.add_folder(d)
    r = {Path(x.path).name: x for x in catalog.import_folder(d)}["pay_2026-10.parquet"]
    assert r.outcome == "updated", (r.error, r.question)
    assert amount_type(catalog, table) == "decimal(18, 2)" or amount_type(catalog, table) == "decimal(20, 2)"
    assert "123456789012345.10" in amounts(catalog, table)
    assert catalog.push_blockers(table) == []
    assert make_pusher(catalog, device, cloud).push(table).snapshots >= 1


@pytest.mark.parametrize("choice", ["own_table", "local_only"])
def test_a_pushed_table_that_needs_more_digits_after_the_point_asks(cloud, device, catalog, tmp_path, choice):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [10, 25], pa.int64())
    pq_file(d, "pay_2026-09.parquet", [3, 4], [11, 26], pa.int64())
    catalog.add_folder(d)
    catalog.import_folder(d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    make_pusher(catalog, device, cloud).push(table)
    pq_file(d, "pay_2026-10.parquet", [5, 6], [Decimal("7.25"), Decimal("1.00")], D2)
    catalog.add_folder(d)
    r = {Path(x.path).name: x for x in catalog.import_folder(d)}["pay_2026-10.parquet"]
    assert r.outcome == "waiting" and r.question["kind"] == "type_change"
    assert [c["id"] for c in r.question["choices"]] == ["own_table", "local_only"]
    assert r.question["recommended"] is None and "round" not in json.dumps(r.question["choices"])
    assert amount_type(catalog, table) == "long"  # nothing changed while it waits
    (done,) = catalog.answer(r.source_id, choice)
    assert done.outcome in ("created", "updated"), done.error
    if choice == "own_table":
        assert done.table != table and amount_type(catalog, table) == "long"
        assert catalog.push_blockers(table) == []
    else:
        assert amount_type(catalog, table) == "decimal(18, 2)"
        assert amounts(catalog, table)[-2:] == ["7.25", "1.00"]
        assert any(b.startswith("kept on this computer only since") for b in catalog.push_blockers(table))
        with pytest.raises(CloudError) as e:
            make_pusher(catalog, device, cloud).push(table)
        assert e.value.problem.get("code") == "local_only"
        before = cloud.table_view("ws_main", *table.split("."))
        label = next(c["label"] for c in r.question["choices"] if c["id"] == "local_only")
        # the way back, as the choice, the refusal and the blocker write it: a push under a new name
        for text in (label, e.value.problem["resolution"][0]["detail"], *catalog.push_blockers(table)):
            assert advice(text) == ["resink-catalog", "push", table, "--to", "NAMESPACE.NAME"], text
        follow(catalog, device, cloud, e.value.problem["resolution"][0]["detail"], "copies.pay")
        assert cloud.table_view("ws_main", *table.split(".")) == before  # the old copy stays as it was
        assert catalog._pushed(table)  # the new copy is updated as usual: a change it refuses asks again


ADVICE = re.compile(r"resink-catalog push \S+ --to NAMESPACE\.NAME")


def advice(text: str) -> list[str]:
    m = ADVICE.search(text)
    return shlex.split(m.group(0)) if m else []


def follow(catalog, device, cloud, text: str, new_name: str) -> None:
    """Do what the text advises, exactly as written, with a new name for NAMESPACE.NAME: the push must work, and the
    new cloud table must hold every row of the local one."""
    _, _, local, flag, _ = advice(text)
    assert flag == "--to"
    rep = make_pusher(catalog, device, cloud).push(local, target=new_name)
    assert rep.snapshots > 0
    live = {t.file.file_path for t in catalog.iceberg.load_table(tuple(local.split("."))).scan().plan_files()}
    assert len(cloud.table_view("ws_main", *new_name.split("."))["live"]) == len(live)
    assert make_pusher(catalog, device, cloud).push(local, target=new_name).snapshots == 0
    assert not [b for b in catalog.push_blockers(local) if new_name in b]


def test_a_first_send_after_a_replaced_column_is_the_current_version_only(cloud, device, catalog, tmp_path):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [10, 25], pa.int64())
    pq_file(d, "pay_2026-09.parquet", [3, 4], [11, 26], pa.int64())
    catalog.add_folder(d)
    catalog.import_folder(d)
    pq_file(d, "pay_2026-10.parquet", [5, 6], [Decimal("7.25"), Decimal("1.00")], D2)
    catalog.add_folder(d)
    catalog.import_folder(d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    local = catalog.iceberg.load_table(tuple(table.split(".")))
    history = list(local.snapshots())
    assert catalog.push_blockers(table) == []  # never pushed: the push starts after the change
    rep = make_pusher(catalog, device, cloud).push(table)
    assert rep.snapshots == 1 and len(history) > 1 and rep.version_id == history[-1].snapshot_id
    view = cloud.table_view("ws_main", *table.split("."))
    live = {t.file.file_path for t in local.scan().plan_files()}
    assert len(view["live"]) == len(live)  # the cloud has every row of the table
    assert make_pusher(catalog, device, cloud).push(table).snapshots == 0
    # sending the whole history would have been refused: the replaced column's field id is gone
    first, last = (json.loads(s[3]) for s in [view["snapshots"][0], view["snapshots"][-1]])
    assert schema_refused(json.loads(json.dumps(local.schemas()[history[0].schema_id].model_dump(by_alias=True))), last)


def test_a_change_the_cloud_refuses_after_a_push_is_a_blocker_and_nothing_is_sent(cloud, device, catalog, tmp_path):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [10, 25], pa.int64())
    pq_file(d, "pay_2026-09.parquet", [3, 4], [11, 26], pa.int64())
    catalog.add_folder(d)
    catalog.import_folder(d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    make_pusher(catalog, device, cloud).push(table)
    before = cloud.table_view("ws_main", *table.split("."))
    catalog._replace_column(table, "amount", D2, convert=True)  # what a type change would do, were it allowed
    assert any("which the cloud refuses" in b for b in catalog.push_blockers(table))
    with pytest.raises(CloudError) as e:
        make_pusher(catalog, device, cloud).push(table)
    assert e.value.problem.get("code") == "schema_conflict"
    assert cloud.table_view("ws_main", *table.split(".")) == before
    for text in (e.value.problem["resolution"][0]["detail"], *catalog.push_blockers(table)):
        assert advice(text) == ["resink-catalog", "push", table, "--to", "NAMESPACE.NAME"], text
    follow(catalog, device, cloud, e.value.problem["resolution"][0]["detail"], "copies.pay")
    assert cloud.table_view("ws_main", *table.split(".")) == before


def test_a_replaced_column_is_one_commit_a_stop_half_way_leaves_the_table_as_it_was(catalog, tmp_path, monkeypatch):
    d = tmp_path / "pay"
    pq_file(d, "pay_2026-08.parquet", [1, 2], [10, 25], pa.int64())
    pq_file(d, "pay_2026-09.parquet", [3, 4], [11, 26], pa.int64())
    catalog.add_folder(d)
    catalog.import_folder(d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    ident = tuple(table.split("."))
    t = catalog.iceberg.load_table(ident)
    original, schema, snaps = t.scan().to_arrow().sort_by("id"), t.schema(), len(t.snapshots())

    def stop(*a, **k):
        raise KeyboardInterrupt("the app is stopped after the schema change")

    monkeypatch.setattr(Transaction, "overwrite", stop)
    with pytest.raises(KeyboardInterrupt):
        catalog._replace_column(table, "amount", D2, convert=True)
    monkeypatch.undo()
    catalog.close()
    again = Catalog(tmp_path / "home")
    try:
        t = again.iceberg.load_table(ident)
        assert t.schema() == schema and len(t.snapshots()) == snaps
        assert t.scan().to_arrow().sort_by("id").equals(original)  # every value as it was
        commits = len(t.metadata.metadata_log)
        again._replace_column(table, "amount", D2, convert=True)
        t = again.iceberg.load_table(ident)
        assert t.scan().to_arrow().sort_by("id").column("amount").to_pylist() == [Decimal(v) for v in (10, 25, 11, 26)]
        assert len(t.metadata.metadata_log) == commits + 1  # the schema change and the rows: one commit
    finally:
        again.close()
