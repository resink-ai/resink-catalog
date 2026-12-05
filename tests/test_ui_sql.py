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


def test_a_running_query_can_be_cancelled(api):
    out = {}

    def run():
        out["r"] = api.post("/api/v1/query", json={"sql": SLOW, "query_id": "q1"})

    t = threading.Thread(target=run)
    t0 = time.time()
    t.start()
    for _ in range(100):  # the query is running once it is registered
        time.sleep(0.1)
        if api.post("/api/v1/query/q1/cancel").json()["cancelled"]:
            break
    t.join(10)
    assert not t.is_alive(), "the query did not stop"
    assert out["r"].status_code == 400 and "cancelled" in out["r"].json()["detail"]
    assert time.time() - t0 < 10
    # the server is fine afterwards
    assert api.post("/api/v1/query", json={"sql": "select 1 as x"}).json()["rows"] == [[1]]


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
