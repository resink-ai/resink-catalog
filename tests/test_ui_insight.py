"""The overview, data profile, snapshot comparison, queries as of a snapshot, and saved queries (also via MCP)."""

import os
import time

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog, insight
from resink_catalog.app import create_app

H = {"Authorization": "Bearer t0k"}


@pytest.fixture
def cat(home):
    c = Catalog(home)
    yield c
    c.close()


@pytest.fixture
def api(home, cat):
    return TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "exports"
    d.mkdir()
    (d / "sales.csv").write_text("id,amount\n1,2\n3,4\n")
    (d / "bad.csv").write_bytes(b"")
    return d


# ---- overview


def test_overview_counts_recent_imports_and_problems_with_links(api, cat, folder):
    cat.add_folder(folder)
    cat.import_folder(folder)
    cat.write_table("hr.people", pd.DataFrame({"n": ["a", "b", "c"]}))
    ov = api.get("/api/v1/overview").json()
    c = ov["counts"]
    assert c["namespaces"] == 2 and c["tables"] == 2 and c["rows"] == 5 and c["size_bytes"] > 0
    assert ov["recent_imports"][0]["table"] == "exports.sales" and ov["recent_imports"][0]["rows"] == 2
    kinds = {p["kind"]: p for p in ov["problems"]}
    assert "error" in kinds  # bad.csv is empty: it failed to import
    assert kinds["error"]["count"] == 1 and kinds["error"]["link"] == "/folders"
    assert kinds["error"]["items"][0]["path"].endswith("bad.csv") and kinds["error"]["items"][0]["why"]


def test_overview_finds_files_changed_since_the_import_and_dropped_tables(api, cat, folder):
    cat.add_folder(folder)
    cat.import_folder(folder)
    f = folder / "sales.csv"
    f.write_text(f.read_text() + f.read_text().splitlines()[-1] + "\n")  # its content changed after the import
    later = time.time() + 3600
    os.utime(f, (later, later))
    kinds = {p["kind"]: p for p in api.get("/api/v1/overview").json()["problems"]}
    assert "changed" in kinds and kinds["changed"]["items"][0]["why"].startswith("the file was modified")
    cat.drop_table("exports.sales")
    kinds = {p["kind"] for p in api.get("/api/v1/overview").json()["problems"]}
    assert "dropped" in kinds


def test_overview_of_an_empty_catalog(api):
    ov = api.get("/api/v1/overview").json()
    assert ov["counts"] == {"namespaces": 0, "tables": 0, "rows": 0, "size_bytes": 0, "sources": 0}
    assert ov["problems"] == [] and ov["recent_imports"] == [] and ov["recent_pushes"] == []


# ---- profile


def test_profile_gives_nulls_distinct_min_max_and_top_values(api, cat):
    df = pd.DataFrame({"n": [1, 2, 3, None, 5], "s": ["a", "a", "b", None, "c"], "b": [True, False, True, True, None]})
    cat.write_table("shop.t", df)
    p = api.get("/api/v1/tables/shop.t/profile").json()
    assert p["rows_total"] == 5 and p["rows_profiled"] == 5 and p["sampled"] is False and p["timed_out"] is False
    cols = {c["name"]: c for c in p["columns"]}
    assert cols["n"]["nulls"] == 1 and cols["n"]["null_share"] == pytest.approx(0.2) and cols["n"]["distinct"] == 4
    assert (cols["n"]["min"], cols["n"]["max"]) == ("1.0", "5.0") or (cols["n"]["min"], cols["n"]["max"]) == ("1", "5")
    assert cols["s"]["top"][0] == {"value": "a", "count": 2} and cols["s"]["distinct"] == 3
    assert cols["b"]["top"] == [] and cols["b"]["nulls"] == 1


def test_profile_of_a_big_table_reads_a_sample_and_says_so(api, cat):
    cat.write_table("big.t", pd.DataFrame({"x": range(1000)}))
    p = api.get("/api/v1/tables/big.t/profile", params={"sample": 100}).json()
    assert p["rows_total"] == 1000 and p["rows_profiled"] == 100 and p["sampled"] is True and p["sample_limit"] == 100


def test_profile_of_an_empty_table_and_a_missing_one(api, cat):
    cat.write_table("e.t", pd.DataFrame({"x": pd.Series([], dtype="int64")}))
    p = api.get("/api/v1/tables/e.t/profile").json()
    assert p["rows_profiled"] == 0 and p["columns"][0]["nulls"] == 0
    assert api.get("/api/v1/tables/no.such/profile").status_code == 404


class _Never:
    """A profile timer that never fires: each test below decides itself when time is up."""

    def __init__(self, seconds, fn):
        self.fn = fn

    def start(self):
        pass

    def cancel(self):
        pass


class _InterruptAt:
    """A DuckDB connection whose `register` or n-th `execute` is interrupted, as the timer does when time runs out."""

    def __init__(self, con, where):
        self.con, self.where, self.calls = con, where, 0

    def register(self, *a):
        if self.where == "register":
            raise duckdb.InterruptException("INTERRUPT Error: Interrupted!")
        return self.con.register(*a)

    def execute(self, *a):
        if str(a[0]).lstrip().upper().startswith("SET "):  # a setting, not one of the profile's queries
            return self.con.execute(*a)
        self.calls += 1
        if self.where == self.calls:
            raise duckdb.InterruptException("INTERRUPT Error: Interrupted!")
        return self.con.execute(*a)

    def interrupt(self):
        self.con.interrupt()

    def close(self):
        self.con.close()


@pytest.fixture
def three_columns(cat, monkeypatch):
    monkeypatch.setattr(insight, "_Timer", _Never)
    monkeypatch.setattr(insight, "_clock", lambda: 0.0)  # time stands still unless a test moves it
    cat.write_table("big.t", pd.DataFrame({"a": range(2000), "b": range(2000), "c": range(2000)}))
    return cat


def _interrupt_at(monkeypatch, where):
    connect = duckdb.connect
    monkeypatch.setattr(insight.duckdb, "connect", lambda **kw: _InterruptAt(connect(**kw), where))


def test_profile_within_its_time_covers_every_column(three_columns):
    out = insight.profile(three_columns, "big.t", seconds=7)
    assert out["seconds_limit"] == 7 and out["timed_out"] is False
    assert [c["name"] for c in out["columns"]] == ["a", "b", "c"] and not any(
        c.get("unfinished") for c in out["columns"]
    )


def test_profile_stops_at_the_deadline_between_two_columns(three_columns, monkeypatch):
    now = iter([0.0, 0.0, 5.0])  # the start, column a (in time), column b (after the 1 s deadline)
    monkeypatch.setattr(insight, "_clock", lambda: next(now))
    out = insight.profile(three_columns, "big.t", seconds=1)
    assert out["timed_out"] is True and [c["name"] for c in out["columns"]] == ["a"]


def test_profile_interrupted_in_a_query_marks_that_column_unfinished(three_columns, monkeypatch):
    _interrupt_at(monkeypatch, 3)  # column a runs two queries (nulls/distinct, min/max); b is interrupted in its first
    out = insight.profile(three_columns, "big.t")
    assert out["timed_out"] is True and [(c["name"], c.get("unfinished")) for c in out["columns"]] == [
        ("a", None),
        ("b", True),
    ]


def test_profile_interrupted_before_the_first_column_answers_with_no_columns(three_columns, monkeypatch):
    """The timer can fire while the sample is registered; that is a timed-out profile, not an error (CI on macOS)."""
    _interrupt_at(monkeypatch, "register")
    out = insight.profile(three_columns, "big.t")
    assert out["timed_out"] is True and out["columns"] == [] and out["rows_profiled"] == 2000


# ---- versions


@pytest.fixture
def versions(cat):
    cat.write_table("shop.orders", pd.DataFrame({"id": [1, 2, 3], "v": ["a", "b", "c"]}))
    cat.write_table("shop.orders", pd.DataFrame({"id": [4], "v": ["d"]}), mode="append")
    cat.write_table("shop.orders", pd.DataFrame({"id": [1, 2, 4, 9], "v": ["a", "B", "d", "z"]}))
    return [int(v["snapshot_id"]) for v in cat.table_info("shop.orders")["snapshots"]]  # the step inside is none


def test_sample_and_query_as_of_a_snapshot(api, versions):
    first = versions[0]
    s = api.get("/api/v1/tables/shop.orders/sample", params={"snapshot_id": first}).json()
    assert [r[0] for r in s["rows"]] == [1, 2, 3] and s["snapshot_id"] == str(first)
    now = api.get("/api/v1/tables/shop.orders/sample").json()
    assert len(now["rows"]) == 4
    q = api.post(
        "/api/v1/query", json={"sql": "select count(*) n from shop.orders", "as_of": {"shop.orders": str(first)}}
    ).json()
    assert q["rows"] == [[3]]
    assert api.post("/api/v1/query", json={"sql": "select count(*) n from shop.orders"}).json()["rows"] == [[4]]
    bad = api.post("/api/v1/query", json={"sql": "select 1 from shop.orders", "as_of": {"shop.orders": 12345}})
    assert bad.status_code == 400 and "no snapshot 12345" in bad.json()["detail"]
    assert api.get("/api/v1/tables/shop.orders/sample", params={"snapshot_id": 12345}).status_code == 400


def test_as_of_applies_to_plain_names_in_the_default_namespace_too(api, versions):
    q = api.post(
        "/api/v1/query",
        json={"sql": "select count(*) n from orders", "namespace": "shop", "as_of": {"Shop.Orders": versions[0]}},
    ).json()
    assert q["rows"] == [[3]]


def test_diff_counts_rows_added_and_deleted_between_snapshots(api, versions):
    d = api.get(
        "/api/v1/tables/shop.orders/diff", params={"from_snapshot": versions[0], "to_snapshot": versions[-1]}
    ).json()
    assert d["exact"] is True and d["rows_from"] == 3 and d["rows_to"] == 4
    # from {1a,2b,3c} to {1a,2B,4d,9z}: added 2B,4d,9z; deleted 2b,3c
    assert d["added"] == 3 and d["deleted"] == 2
    assert sorted(r[0] for r in d["added_sample"]) == ["2", "4", "9"] and sorted(r[0] for r in d["deleted_sample"]) == [
        "2",
        "3",
    ]
    same = api.get(
        "/api/v1/tables/shop.orders/diff", params={"from_snapshot": versions[0], "to_snapshot": versions[0]}
    ).json()
    assert same["added"] == 0 and same["deleted"] == 0
    assert (
        api.get("/api/v1/tables/shop.orders/diff", params={"from_snapshot": 1, "to_snapshot": versions[0]}).status_code
        == 400
    )


def test_diff_reports_a_schema_change(api, cat):
    cat.write_table("s.t", pd.DataFrame({"a": [1, 2]}))
    t = cat.iceberg.load_table(("s", "t"))
    first = t.metadata.snapshots[0].snapshot_id
    cat.write_table("s.t", pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}))
    t = cat.iceberg.load_table(("s", "t"))
    last = t.metadata.snapshots[-1].snapshot_id
    d = api.get("/api/v1/tables/s.t/diff", params={"from_snapshot": first, "to_snapshot": last}).json()
    assert [c["name"] for c in d["schema"]["added"]] == ["b"] and d["schema"]["dropped"] == []
    assert d["columns"] == ["a"] and d["added"] == 0 and d["deleted"] == 0  # compared on the columns both have
    assert "columns both snapshots have" in d["note"]


def test_diff_of_a_huge_table_says_it_did_not_compare_rows(cat, monkeypatch):
    cat.write_table("s.t", pd.DataFrame({"a": range(10)}))
    cat.write_table("s.t", pd.DataFrame({"a": range(10, 25)}), mode="append")
    ids = [s.snapshot_id for s in cat.iceberg.load_table(("s", "t")).metadata.snapshots]
    monkeypatch.setattr(insight, "DIFF_MAX_ROWS", 12)
    d = insight.diff(cat, "s.t", ids[0], ids[-1])
    assert d["exact"] is False and d["added"] == 15 and d["deleted"] == 0 and "not compared one by one" in d["note"]


# ---- saved queries


def test_saved_queries_save_open_replace_and_delete(api):
    r = api.post("/api/v1/queries", json={"name": "Top orders", "sql": "select 1", "namespace": "shop"}).json()
    assert r["id"] and r["name"] == "Top orders" and r["namespace"] == "shop"
    assert [q["name"] for q in api.get("/api/v1/queries").json()] == ["Top orders"]
    again = api.post("/api/v1/queries", json={"name": "Top orders", "sql": "select 2"})
    assert again.status_code == 400 and "exists already" in again.json()["detail"]
    assert api.get("/api/v1/queries").json()[0]["sql"] == "select 1"  # nothing was lost
    api.post("/api/v1/queries", json={"name": "Top orders", "sql": "select 2", "overwrite": True})
    assert api.get("/api/v1/queries").json()[0]["sql"] == "select 2"
    assert api.post("/api/v1/queries", json={"name": " ", "sql": "x"}).status_code == 400
    assert api.post("/api/v1/queries", json={"name": "n", "sql": " "}).status_code == 400
    assert api.delete(f"/api/v1/queries/{r['id']}").json() == {"deleted": r["id"]}
    assert api.get("/api/v1/queries").json() == []
    assert api.delete(f"/api/v1/queries/{r['id']}").status_code == 400


def test_saved_queries_survive_reopening_the_catalog(home, tmp_path):
    c = Catalog(home)
    insight.save_query(c, "keep", "select 1")
    c.close()
    c = Catalog(home)
    assert [q["name"] for q in insight.list_saved(c)] == ["keep"]
    c.close()


@pytest.mark.anyio
async def test_saved_queries_are_readable_over_mcp(home, cat):
    insight.save_query(cat, "weekly", "select 7", "shop")
    from resink_catalog.mcp_server import build_server

    server = build_server(lambda: cat)
    names = {t.name for t in (await server.list_tools())}
    assert {"list_saved_queries", "get_saved_query"} <= names
    listed = await server.call_tool("list_saved_queries", {})
    assert "weekly" in str(listed)
    got = await server.call_tool("get_saved_query", {"name": "weekly"})
    assert "select 7" in str(got)


def test_diff_counts_duplicate_rows_by_multiplicity(api, cat):
    cat.write_table("d.t", pd.DataFrame({"a": [1, 1, 2]}))
    cat.write_table("d.t", pd.DataFrame({"a": [1, 2]}))
    ids = [s.snapshot_id for s in cat.iceberg.load_table(("d", "t")).metadata.snapshots]
    d = api.get("/api/v1/tables/d.t/diff", params={"from_snapshot": ids[0], "to_snapshot": ids[-1]}).json()
    assert d["deleted"] == 1 and d["added"] == 0  # one of the two identical rows is gone


def test_snapshot_ids_reach_the_browser_as_text_so_no_digit_is_lost(api, versions):
    """Snapshot ids are 64-bit; a browser reads JSON numbers as doubles and rounds them past 2**53 (found by the
    Playwright run: 'the table has no snapshot 4761878058162376000')."""
    assert max(versions) > 2**53
    info = api.get("/api/v1/tables/shop.orders").json()
    assert [s["snapshot_id"] for s in info["snapshots"]] == [str(i) for i in versions]
    d = api.get(
        "/api/v1/tables/shop.orders/diff", params={"from_snapshot": str(versions[0]), "to_snapshot": str(versions[-1])}
    ).json()
    assert d["from"] == str(versions[0]) and d["to"] == str(versions[-1])
    listed = api.get("/api/v1/tables").json()
    assert isinstance(listed[0]["current_snapshot_id"], str)
    assert api.get("/api/v1/tables/shop.orders/sample", params={"snapshot_id": str(versions[1])}).json()[
        "snapshot_id"
    ] == str(versions[1])
