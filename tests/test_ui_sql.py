"""The SQL editor's server side: cancel a running query, and download the whole result as CSV."""

import threading
import time

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog
from resink_catalog.app import create_app

H = {"Authorization": "Bearer t0k"}
SLOW = "select count(*) from range(3000000000) a, range(3000000000) b"


@pytest.fixture
def api(home):
    cat = Catalog(home)
    cat.write_table("shop.orders", pd.DataFrame({"id": list(range(2500)), "name": ["a,b"] * 2500}))
    cat.close()
    return TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)


def cancel_once_running(api) -> None:
    """Start a long query, wait until it is registered, press Cancel once: what a person waits for is the time from
    Cancel to the answer, and that is measured. Waiting for the registration (the app's first query also opens the
    catalog) is not part of it, and is allowed more time on a slow machine. The test looks at the registry itself and
    presses Cancel only then: a Cancel that arrives before the registration refuses the query (see
    test_cancelling_before_the_query_starts_refuses_it), so pressing it again and again until it says "cancelled"
    would end the query early and then wait for a registration that never comes."""
    from resink_catalog import query

    out = {}

    def run():
        out["r"] = api.post("/api/v1/query", json={"sql": SLOW, "query_id": "q1"})
        out["answered"] = time.monotonic()

    t = threading.Thread(target=run)
    t0 = time.monotonic()
    t.start()
    while time.monotonic() - t0 < 30:  # the query is running once it is registered
        time.sleep(0.05)
        with query._registry:
            if "q1" in query._running:
                break
        assert t.is_alive(), f"the query ended before it was registered: {out['r'].status_code} {out['r'].text}"
    else:
        pytest.fail("the query was not registered within 30 seconds")
    pressed = time.monotonic()
    assert api.post("/api/v1/query/q1/cancel").json()["cancelled"]
    t.join(10)
    assert not t.is_alive(), "the query did not stop"
    assert out["r"].status_code == 400 and "cancelled" in out["r"].json()["detail"]
    waited = out["answered"] - pressed
    assert waited < 3, f"Cancel took {waited:.2f} s to answer (registered after {pressed - t0:.2f} s)"
    # the server is fine afterwards
    assert api.post("/api/v1/query", json={"sql": "select 1 as x"}).json()["rows"] == [[1]]


def test_a_running_query_can_be_cancelled(api):
    cancel_once_running(api)


def test_a_query_slow_to_start_can_be_cancelled_once_running(api, monkeypatch):
    """On a busy machine the query reaches its registration later than the first look (CI, once: "not registered
    within 30 seconds"). Here it is 0.3 s late every time."""
    import duckdb

    from resink_catalog import query

    real = duckdb.connect

    def slow_connect(*args, **kwargs):
        time.sleep(0.3)
        return real(*args, **kwargs)

    monkeypatch.setattr(query.duckdb, "connect", slow_connect)
    cancel_once_running(api)


def test_a_cancel_just_before_the_statement_starts_is_not_lost():
    """DuckDB forgets an interrupt that arrives while no statement runs: the cancel repeats it until the query ends."""
    import duckdb

    from resink_catalog import query

    con = duckdb.connect()
    with query._registry:
        query._running["gap"] = con
    try:
        assert query.cancel_query("gap")  # nothing runs on the connection yet: this first interrupt is forgotten
        t0 = time.monotonic()
        with pytest.raises(duckdb.InterruptException):
            con.sql(SLOW).fetchall()  # the statement starts after the cancel
        assert time.monotonic() - t0 < 3
    finally:
        with query._registry:
            query._running.pop("gap", None)
            query._cancelled.discard("gap")
        con.close()


def test_cancelling_before_the_query_starts_refuses_it(api):
    assert api.post("/api/v1/query/early/cancel").json() == {"cancelled": False}
    r = api.post("/api/v1/query", json={"sql": "select 1", "query_id": "early"})
    assert r.status_code == 400 and "cancelled" in r.json()["detail"]
    assert (
        api.post("/api/v1/query", json={"sql": "select 1", "query_id": "early"}).status_code == 200
    )  # the id is free again


def test_download_is_the_whole_result_not_the_first_page(api):
    page = api.post("/api/v1/query", json={"sql": "select * from shop.orders", "limit": 10}).json()
    assert page["truncated"] and len(page["rows"]) == 10
    r = api.post("/api/v1/query/csv", json={"sql": "select * from shop.orders order by id"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["x-row-count"] == "2500"
    lines = r.text.strip().splitlines()
    assert lines[0] == '"id","name"' and len(lines) == 2501 and lines[1] == '0,"a,b"'
    assert api.post("/api/v1/query/csv", json={"sql": "drop table shop.orders"}).status_code == 400


def test_a_cancel_while_the_tables_are_loading_stops_the_query(api, monkeypatch):
    """M1: `interrupt` does nothing while no statement runs, so a cancel during the (slow) table read was ignored and
    the whole query then ran. Every step now checks the flag."""
    from pyiceberg.table import DataScan

    real = DataScan.to_arrow
    started = threading.Event()

    def slow(self, *a, **k):
        started.set()
        time.sleep(1.5)
        return real(self, *a, **k)

    monkeypatch.setattr(DataScan, "to_arrow", slow)
    out = {}
    t = threading.Thread(
        target=lambda: out.update(
            r=api.post("/api/v1/query", json={"sql": "select count(*) from shop.orders", "query_id": "load1"})
        )
    )
    t.start()
    assert started.wait(5)
    assert api.post("/api/v1/query/load1/cancel").json() == {"cancelled": True}  # it was running, loading
    t.join(10)
    assert out["r"].status_code == 400 and "cancelled" in out["r"].json()["detail"]
    monkeypatch.undo()
    assert api.post("/api/v1/query", json={"sql": "select count(*) from shop.orders", "query_id": "load1"}).json()[
        "rows"
    ] == [[2500]]


def test_a_cancel_at_any_moment_ends_as_cancelled_or_as_the_answer(api):
    """A cancel can land while the tables are read, registered or made into views, while the query is parsed, or while
    it runs: whatever it interrupts, the answer is "query cancelled" (or the result, when the query was done first),
    never a raw error. Cancels at many random moments, spread over the whole length of the query."""
    import random

    sql = "select o.id, count(*) as n from shop.orders o join shop.orders p using (id) group by 1 order by 1"
    lengths = []
    for w in range(3):  # the first run is cold; the query's usual length is the middle one
        t0 = time.monotonic()
        assert api.post("/api/v1/query", json={"sql": sql, "query_id": f"warm{w}"}).status_code == 200
        lengths.append(time.monotonic() - t0)
    length = sorted(lengths)[1]
    rng = random.Random(7)
    seen = {"cancelled": 0, "answered": 0}
    for i in range(150):
        out = {}

        def run(qid=f"any{i}", out=out):
            try:
                out["r"] = api.post("/api/v1/query", json={"sql": sql, "query_id": qid})
            except Exception as e:  # a raw error escaping the app fails the test below, with its text
                out["e"] = e

        t = threading.Thread(target=run)
        t.start()
        time.sleep(rng.uniform(0, length * 1.2))
        api.post(f"/api/v1/query/any{i}/cancel")
        t.join(30)
        assert "e" not in out, f"cancel {i}: {out.get('e')!r}"
        r = out["r"]
        if r.status_code == 200:
            seen["answered"] += 1
        else:
            assert r.status_code == 400 and r.json()["detail"] == "query cancelled", (i, r.status_code, r.text)
            seen["cancelled"] += 1
    assert seen["cancelled"] >= 10, seen  # the moments did reach into the query, not only after it
