"""Times with a UTC offset: the column keeps the clock as written in the file (the shop's day), the moment goes into
`<column> (UTC)` beside it, and the moment never changes silently. Shopify's own format, daylight saving changes,
several time zones, times without an offset, older tables, renames, the order of import, the query session's time
zone and push."""

import json
import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from push_helpers import make_pusher

from resink_catalog.catalog import Catalog
from resink_catalog.readers import read_csv_notes

HEAD = "Name,Created at,Total\n"


def put(d: Path, name: str, head: str, *rows: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(head + "".join(r + "\n" for r in rows))
    return d / name


def load(cat, d):
    cat.add_folder(d)
    return {Path(r.path).name: r for r in cat.import_folder(d)}


def q(cat, sql):
    return cat.query_json(sql)["rows"]


def types(cat, table):
    t = cat.iceberg.load_table(tuple(table.split(".")))
    return {f.name: str(f.field_type) for f in t.schema().fields}


def test_shopify_times_keep_the_shops_clock_and_add_the_moment(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1068,2026-10-01 23:30:00 -0400,10.00", "#1069,2026-10-02 08:00:00 -0400,5.00")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "created", r.error
    t = types(catalog, r.table)
    assert t["Created at"] == "timestamp" and t["Created at (UTC)"] == "timestamptz"
    assert list(t)[:3] == ["Name", "Created at", "Created at (UTC)"]  # the moment stands beside its column
    rows = q(catalog, f'SELECT CAST("Created at" AS VARCHAR), CAST("Created at (UTC)" AS VARCHAR) FROM {r.table}')
    assert rows[0] == ["2026-10-01 23:30:00", "2026-10-02 03:30:00+00"]
    # the obvious query gives the shop's day: the 23:30 sale is a sale of 1 October
    days = q(catalog, f'SELECT CAST("Created at" AS DATE) AS d, sum("Total") FROM {r.table} GROUP BY 1 ORDER BY 1')
    assert [(str(a), b) for a, b in days] == [("2026-10-01", "10.00"), ("2026-10-02", "5.00")]
    (note,) = [n for n in r.notes if "Created at" in n]
    assert "-04:00" in note and "Created at (UTC) holds the exact moment" in note and "shop's day" in note


def test_iso_offsets_and_the_text_can_be_rebuilt_from_the_two_columns(tmp_path):
    f = put(tmp_path, "t.csv", "id,at\n", "1,2026-10-01T23:30:00-04:00", "2,2026-10-02T00:15:00.5+05:30")
    table, notes = read_csv_notes(f)
    walls, moments = table.column("at").to_pylist(), table.column("at (UTC)").to_pylist()
    assert walls == [datetime(2026, 10, 1, 23, 30), datetime(2026, 10, 2, 0, 15, 0, 500000)]
    assert [m.astimezone(timezone.utc).replace(tzinfo=None) for m in moments] == [
        datetime(2026, 10, 2, 3, 30),
        datetime(2026, 10, 1, 18, 45, 0, 500000),
    ]
    offsets = [w - m.replace(tzinfo=None) for w, m in zip(walls, moments, strict=True)]
    assert [o.total_seconds() / 3600 for o in offsets] == [-4.0, 5.5]
    assert "more than one time zone" in notes[0]


def test_the_repeated_hour_in_november_sorts_by_the_utc_column(catalog, tmp_path):
    d = tmp_path / "shop"
    # 1 November 2026 in New York: 01:00-02:00 happens twice, first at -04:00, then at -05:00
    put(
        d,
        "orders_2026-11.csv",
        HEAD,
        "#1,2026-11-01 01:40:00 -0400,1.00",
        "#2,2026-11-01 01:10:00 -0500,2.00",
        "#3,2026-11-01 01:50:00 -0500,3.00",
    )
    r = load(catalog, d)["orders_2026-11.csv"]
    order = q(catalog, f'SELECT "Name" FROM {r.table} ORDER BY "Created at (UTC)"')
    assert [x[0] for x in order] == ["#1", "#2", "#3"]  # 05:40, 06:10, 06:50 UTC
    hours = q(catalog, f'SELECT hour("Created at"), count(*) FROM {r.table} GROUP BY 1')
    assert hours == [[1, 3]]  # the shop's clock: all three at one o'clock
    (note,) = [n for n in r.notes if "Created at" in n]
    assert "-05:00 and -04:00" in note and "more than one time zone" not in note  # one zone: summer and winter


def test_times_from_several_zones_get_a_note_and_no_question(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 09:00:00 +0900,2.00")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "created" and r.question is None
    note = next(n for n in r.notes if "Created at" in n)
    assert "times from more than one time zone; each day is the day where the sale was written down" in note
    days = q(catalog, f'SELECT CAST("Created at" AS DATE) FROM {r.table} ORDER BY "Name"')
    assert [str(x[0]) for x in days] == ["2026-10-01", "2026-10-02"]


def test_a_column_with_some_offsets_missing_stays_text_with_a_note(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 09:00:00,2.00")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert types(catalog, r.table)["Created at"] == "string" and "Created at (UTC)" not in types(catalog, r.table)
    assert q(catalog, f'SELECT "Created at" FROM {r.table} ORDER BY 1') == [
        ["2026-10-01 23:30:00 -0400"],
        ["2026-10-02 09:00:00"],
    ]
    note = next(n for n in r.notes if "Created at" in n)
    assert "1 of 2 times carry a UTC offset" in note and "stored as text" in note


def test_times_in_utc_with_z_stay_one_moment_column(catalog, tmp_path):
    d = tmp_path / "pay"
    put(d, "payouts_2026-10.csv", "id,at\n", "1,2026-10-01T23:30:00Z", "2,2026-10-02T01:00:00Z")
    r = load(catalog, d)["payouts_2026-10.csv"]
    assert types(catalog, r.table) == {"id": "long", "at": "timestamptz"}
    assert not [n for n in r.notes if "offset" in n]


def test_london_in_january_then_july_gives_one_kind_of_column(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-01.csv", HEAD, "#1,2026-01-10 23:30:00 +0000,1.00", "#2,2026-01-11 10:00:00 +0000,2.00")
    put(d, "orders_2026-07.csv", HEAD, "#3,2026-07-10 23:30:00 +0100,3.00", "#4,2026-07-11 10:00:00 +0100,4.00")
    res = load(catalog, d)
    assert {r.outcome for r in res.values()} == {"created", "updated"}, [r.error for r in res.values()]
    (table,) = {r.table for r in res.values()}
    assert types(catalog, table) == {
        "Name": "string",
        "Created at": "timestamp",
        "Created at (UTC)": "timestamptz",
        "Total": "decimal(18, 2)",
        "_source_file": "string",
    }
    rows = q(catalog, f'SELECT CAST("Created at" AS DATE), CAST("Created at (UTC)" AS DATE) FROM {table} ORDER BY 1')
    assert [[str(a), str(b)] for a, b in rows] == [
        ["2026-01-10", "2026-01-10"],
        ["2026-01-11", "2026-01-11"],
        ["2026-07-10", "2026-07-10"],  # 23:30 in London in July is 22:30 UTC
        ["2026-07-11", "2026-07-11"],
    ]


@pytest.mark.parametrize("first", ["older", "newer"])
def test_importing_the_months_in_the_other_order_gives_the_same_table(tmp_path, first):
    def build(home: Path, order: list[str]) -> list:
        cat = Catalog(home)
        try:
            d = tmp_path / f"shop-{home.name}"
            files = {
                "orders_2026-10.csv": ["#1,2026-10-31 23:30:00 -0400,1.00", "#2,2026-10-31 08:00:00 -0400,2.00"],
                "orders_2026-11.csv": ["#2,2026-10-31 08:00:00 -0400,2.00", "#3,2026-11-01 01:30:00 -0500,3.00"],
            }
            for name in order:
                put(d, name, HEAD, *files[name])
            cat.add_folder(d)
            ids = {Path(s["path"]).name: s["id"] for s in cat.sources()}
            for name in order:  # the files of the export imported one by one, in this order
                r = cat.import_source(ids[name])
                assert r.outcome in ("created", "updated"), (r.error, r.question)
            (table,) = {s["target_table"] for s in cat.sources()}
            return [
                types(cat, table),
                q(
                    cat,
                    f'SELECT "Name", CAST("Created at" AS VARCHAR), CAST("Created at (UTC)" AS VARCHAR), "Total" '
                    f"FROM {table} ORDER BY 1",
                ),
            ]
        finally:
            cat.close()

    order = ["orders_2026-10.csv", "orders_2026-11.csv"]
    a = build(tmp_path / "a", order)
    b = build(tmp_path / "b", order[::-1] if first == "newer" else order)
    assert a == b
    assert [r[0] for r in a[1]] == ["#1", "#2", "#3"]  # the repeated order is kept once


def test_times_in_utc_going_into_a_table_with_both_columns_fill_both(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-09.csv", HEAD, "#7,2026-09-01 10:00:00 -0400,7.00", "#8,2026-09-02 10:00:00 -0400,8.00")
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 08:00:00 -0400,2.00")
    load(catalog, d)
    put(d, "orders_2026-11.csv", HEAD, "#3,2026-11-02T10:00:00Z,3.00", "#4,2026-11-03T11:00:00Z,4.00")
    r = load(catalog, d)["orders_2026-11.csv"]
    assert r.outcome == "updated", r.error
    rows = q(
        catalog,
        f'SELECT CAST("Created at" AS VARCHAR), CAST("Created at (UTC)" AS VARCHAR) FROM {r.table} '
        "WHERE \"Name\" = '#3'",
    )
    assert rows == [["2026-11-02 10:00:00", "2026-11-02 10:00:00+00"]]
    note = next(n for n in r.notes if "in UTC" in n)
    assert "these times are in UTC, not in the shop's time" in note
    assert r.question is None


def test_an_earlier_moment_column_keeps_the_moment_and_gets_the_local_clock(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-08.csv", HEAD, "#7,2026-08-01T10:00:00Z,7.00", "#8,2026-08-02T10:00:00Z,8.00")
    put(d, "orders_2026-09.csv", HEAD, "#1,2026-09-30T23:00:00Z,1.00", "#2,2026-09-30T12:00:00Z,2.00")
    load(catalog, d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    assert types(catalog, table)["Created at"] == "timestamptz"
    put(d, "orders_2026-10.csv", HEAD, "#3,2026-10-01 23:30:00 -0400,3.00", "#4,2026-10-02 08:00:00 -0400,4.00")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "updated", r.error
    t = types(catalog, table)
    assert t["Created at"] == "timestamptz" and t["Created at (local)"] == "timestamp"  # no type change
    assert "Created at (UTC)" not in t
    rows = q(
        catalog,
        f'SELECT "Name", CAST("Created at" AS VARCHAR), CAST("Created at (local)" AS VARCHAR) FROM {table} ORDER BY 1',
    )
    assert rows == [
        ["#1", "2026-09-30 23:00:00+00", "2026-09-30 23:00:00"],  # older rows: their clock in UTC
        ["#2", "2026-09-30 12:00:00+00", "2026-09-30 12:00:00"],
        ["#3", "2026-10-02 03:30:00+00", "2026-10-01 23:30:00"],
        ["#4", "2026-10-02 12:00:00+00", "2026-10-02 08:00:00"],
        ["#7", "2026-08-01 10:00:00+00", "2026-08-01 10:00:00"],
        ["#8", "2026-08-02 10:00:00+00", "2026-08-02 10:00:00"],
    ]
    note = next(n for n in r.notes if "Created at (local)" in n)
    assert "holds the exact moment" in note and "shop's day" in note


def test_a_text_column_of_an_existing_table_stays_text_with_a_note(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-08.csv", HEAD, "#7,none,7.00", "#8,none,8.00")
    put(d, "orders_2026-09.csv", HEAD, "#1,see notes,1.00", "#2,later,2.00")  # text in the table
    load(catalog, d)
    put(d, "orders_2026-10.csv", HEAD, "#3,2026-10-01 23:30:00 -0400,3.00", "#4,2026-10-02 08:00:00 -0400,4.00")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "updated", r.error
    t = types(catalog, r.table)
    assert t["Created at"] == "string" and "Created at (UTC)" not in t
    assert q(catalog, f'SELECT "Created at" FROM {r.table} WHERE "Name" = \'#3\'') == [["2026-10-01 23:30:00 -0400"]]
    assert any("kept as text, as it is in the table" in n and "UTC offset" in n for n in r.notes)


def test_a_file_with_its_own_utc_column_gets_a_free_name(tmp_path):
    f = put(tmp_path, "t.csv", "id,at,at (UTC)\n", "1,2026-10-01 23:30:00 -0400,x", "2,2026-10-02 08:00:00 -0400,y")
    table, notes = read_csv_notes(f)
    assert table.schema.names == ["id", "at", "at (UTC, added)", "at (UTC)"]
    assert any("the file already has a column at (UTC), so the exact moment is in at (UTC, added)" in n for n in notes)


def test_the_added_column_is_left_out_when_files_are_matched(catalog, tmp_path):
    d = tmp_path / "shop"
    # the first file's times are in UTC (one column), the later one's carry offsets (two): still one export
    put(d, "orders_2026-09.csv", "Name,Created at\n", "#1,2026-09-30T23:00:00Z", "#2,2026-09-30T12:00:00Z")
    put(d, "orders_2026-10.csv", "Name,Created at\n", "#3,2026-10-01 23:30:00 -0400", "#4,2026-10-02 08:00:00 -0400")
    res = load(catalog, d)
    assert len({r.table for r in res.values()}) == 1
    assert not [n for r in res.values() for n in r.notes if "new: added" in n or "not in" in n]


def test_a_renamed_time_column_takes_the_tables_utc_column(catalog, tmp_path):
    d = tmp_path / "shop"
    rows = [f"#{i},2026-10-0{i} 10:00:00 -0400,{i}.00" for i in range(1, 5)]
    put(d, "orders_2026-09.csv", HEAD, "#7,2026-09-01 10:00:00 -0400,7.00", "#8,2026-09-02 10:00:00 -0400,8.00")
    put(d, "orders_2026-10.csv", HEAD, *rows)
    load(catalog, d)
    put(d, "orders_2026-11.csv", "Name,Placed at,Total\n", *rows[1:], "#9,2026-11-01 23:30:00 -0400,9.00")
    r = load(catalog, d)["orders_2026-11.csv"]
    assert r.outcome == "updated", (r.error, r.question)
    t = types(catalog, r.table)
    assert "Placed at" not in t and "Placed at (UTC)" not in t
    assert q(catalog, f'SELECT CAST("Created at (UTC)" AS VARCHAR) FROM {r.table} WHERE "Name" = \'#9\'') == [
        ["2026-11-02 03:30:00+00"]
    ]
    assert any("Placed at (UTC)" in n and "stored as Created at (UTC)" in n for n in r.notes)


def test_the_query_session_shows_moments_in_utc_under_another_computer_time_zone(catalog, tmp_path, home):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 08:00:00 -0400,2.00")
    (table,) = {r.table for r in load(catalog, d).values()}
    catalog.close()
    code = (
        "import json, sys\n"
        "from resink_catalog.catalog import Catalog\n"
        "c = Catalog(sys.argv[1])\n"
        "r = c.query_json(sys.argv[2])\n"
        "print(json.dumps([[str(v) for v in row] for row in r['rows']]))\n"
        "c.close()\n"
    )
    sql = f'SELECT "Created at (UTC)", hour("Created at (UTC)"), "Created at" FROM {table} ORDER BY "Name"'
    for zone in ("Asia/Tokyo", "America/Los_Angeles"):
        p = subprocess.run(
            [sys.executable, "-c", code, str(home), sql],
            env={**os.environ, "TZ": zone},
            capture_output=True,
            text=True,
            check=True,
        )
        first = json.loads(p.stdout)[0]
        assert first == ["2026-10-02T03:30:00+00:00", "3", "2026-10-01T23:30:00"], (zone, first)


def test_the_schema_says_what_the_added_column_holds(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 08:00:00 -0400,2.00")
    (table,) = {r.table for r in load(catalog, d).values()}
    about = {c["name"]: c["about"] for c in catalog.table_info(table)["schema"]}
    assert about["Created at"] is None
    assert about["Created at (UTC)"].startswith("the exact moment, in UTC, of the time in Created at")
    assert about["Created at (UTC)"].endswith("(added by the import)")
    tree = {c["name"]: c["about"] for ns in catalog.explore()["namespaces"] for t in ns["tables"] for c in t["columns"]}
    assert tree["Created at (UTC)"] == about["Created at (UTC)"]


def test_a_table_with_both_columns_can_be_pushed(cloud, device, catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-09.csv", HEAD, "#7,2026-09-01 10:00:00 -0400,7.00", "#8,2026-09-02 10:00:00 -0400,8.00")
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 08:00:00 -0400,2.00")
    load(catalog, d)
    put(d, "orders_2026-11.csv", HEAD, "#3,2026-11-01 01:30:00 -0500,3.00", "#4,2026-11-02 08:00:00 -0500,4.00")
    load(catalog, d)
    (table,) = {s["target_table"] for s in catalog.sources()}
    assert catalog.push_blockers(table) == []
    rep = make_pusher(catalog, device, cloud).push(table)
    assert rep.snapshots == 1 and rep.rows == 6  # one version, whole
    ns, name = table.split(".")
    schema = cloud.table_view("ws_main", ns, name)["snapshots"][-1][3]
    while isinstance(schema, str):
        schema = json.loads(schema)
    fields = {f["name"]: f["type"] for f in schema["fields"]}
    assert fields["Created at"] == "timestamp" and fields["Created at (UTC)"] == "timestamptz"


def test_a_sale_late_in_the_evening_is_on_the_shops_day(catalog, tmp_path):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-31 23:59:59 -0400,1.00", "#2,2026-11-01 00:00:01 -0400,2.00")
    (table,) = {r.table for r in load(catalog, d).values()}
    by_month = q(catalog, f"SELECT strftime(\"Created at\", '%Y-%m'), count(*) FROM {table} GROUP BY 1 ORDER BY 1")
    assert by_month == [["2026-10", 1], ["2026-11", 1]]
    assert (
        date(2026, 10, 31) == datetime.fromisoformat(q(catalog, f'SELECT min("Created at") FROM {table}')[0][0]).date()
    )


def test_a_later_file_with_an_empty_time_column_takes_the_tables_type(catalog, tmp_path):
    d = tmp_path / "shop"
    head = "Name,Created at,Cancelled at\n"
    put(
        d,
        "orders_2026-09.csv",
        head,
        "#1,2026-09-01 10:00:00 -0400,2026-09-02 10:00:00 -0400",
        "#2,2026-09-03 10:00:00 -0400,",
    )
    put(d, "orders_2026-10.csv", head, "#3,2026-10-01 10:00:00 -0400,", "#4,2026-10-02 10:00:00 -0400,")
    res = load(catalog, d)
    assert {r.outcome for r in res.values()} == {"created", "updated"}, [r.error for r in res.values()]
    (table,) = {r.table for r in res.values()}
    assert types(catalog, table)["Cancelled at"] == "timestamp"
    assert q(
        catalog, f'SELECT count(*) FROM {table} WHERE "Cancelled at" IS NULL AND "Cancelled at (UTC)" IS NULL'
    ) == [[3]]


@pytest.mark.parametrize(
    "bad",
    [
        "2026-02-30 10:00:00 -0400",
        "2026-10-01 10:00:60 -0400",
        "2026-10-01 10:00:00 +99:00",
        "2026-10-01 24:00:00 -0400",
    ],
)
def test_a_time_that_is_not_real_keeps_the_column_as_text_with_a_note(catalog, tmp_path, bad):
    d = tmp_path / "shop"
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", f"#2,{bad},2.00")
    r = load(catalog, d)["orders_2026-10.csv"]
    assert r.outcome == "created", r.error
    assert types(catalog, r.table)["Created at"] == "string" and "Created at (UTC)" not in types(catalog, r.table)
    assert q(catalog, f'SELECT "Created at" FROM {r.table} WHERE "Name" = \'#2\'') == [[bad]]
    note = next(n for n in r.notes if "Created at" in n)
    assert repr(bad) in note and "not a real one" in note


def test_the_notes_of_each_files_last_import_are_kept_with_the_table(catalog, tmp_path, home):
    d = tmp_path / "shop"
    put(d, "orders_2026-09.csv", HEAD, "#7,2026-09-01 10:00:00 -0400,7.00", "#8,2026-09-02 10:00:00 -0400,8.00")
    put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00", "#2,2026-10-02 08:00:00 -0400,2.00")
    res = load(catalog, d)
    (table,) = {r.table for r in res.values()}
    catalog.close()
    again = Catalog(home)  # kept in catalog.db, not in the process
    try:
        kept = again.details(table)["last_import_notes"]
        assert sorted(x["file"] for x in kept) == ["orders_2026-09.csv", "orders_2026-10.csv"]
        oct_ = next(x for x in kept if x["file"] == "orders_2026-10.csv")
        assert oct_["notes"] == res["orders_2026-10.csv"].notes and oct_["at"] and oct_["source_id"]
        assert "last_notes" not in again.details(table)["sources"][0]
        put(d, "orders_2026-10.csv", HEAD, "#1,2026-10-01 23:30:00 -0400,1.00")  # changed: the last import's notes
        r = again.import_source(oct_["source_id"])
        assert r.outcome == "updated", r.error
        oct_ = next(x for x in again.details(table)["last_import_notes"] if x["file"] == "orders_2026-10.csv")
        assert oct_["notes"] == r.notes
    finally:
        again.close()
