"""Plain table names work: a default namespace per request (HTTP, MCP, `USE ns;`), a clear error when a name is
ambiguous, and only the tables a query names are read."""

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.mcp_server import build_server

TOKEN = "t0k"
H = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def two_dbs(home):
    cat = Catalog(home)
    cat.write_table("pagila.customer", pd.DataFrame({"id": [1, 2], "who": ["pa", "pb"]}))
    cat.write_table("pagila.actor", pd.DataFrame({"id": [1], "name": ["x"]}))
    cat.write_table("chinook.customer", pd.DataFrame({"id": [7], "who": ["ch"]}))
    cat.write_table("chinook.track", pd.DataFrame({"id": [1, 2, 3]}))
    return cat


@pytest.fixture
def api(home, two_dbs):
    return TestClient(create_app(TOKEN, home), base_url="http://127.0.0.1:8765", headers=H)


def q(api, sql, **kw):
    return api.post("/api/v1/query", json={"sql": sql, **kw})


def test_a_plain_name_resolves_in_the_default_namespace(api):
    assert q(api, "select who from customer order by id", namespace="pagila").json()["rows"] == [["pa"], ["pb"]]
    assert q(api, "select who from customer", namespace="chinook").json()["rows"] == [["ch"]]
    assert q(api, "select count(*) from track", namespace="chinook").json()["rows"] == [[3]]


def test_a_qualified_name_ignores_the_default_and_both_can_be_joined(api):
    sql = "select c.who, p.who from customer c join pagila.customer p on p.id = c.id + 6"
    r = q(api, sql, namespace="chinook").json()
    assert r["rows"] == []  # ch id 7 has no pagila id 13; the join ran with both tables
    r = q(api, "select count(*) from customer, pagila.customer", namespace="chinook").json()
    assert r["rows"] == [[2]]


def test_use_selects_the_default_namespace(api):
    assert q(api, "USE pagila; select count(*) from customer").json()["rows"] == [[2]]
    assert q(api, 'use "chinook";\nselect count(*) from customer').json()["rows"] == [[1]]
    r = q(api, "use nope; select 1")
    assert r.status_code == 400 and "unknown namespace 'nope'" in r.json()["detail"]
    assert q(api, "use pagila; drop table customer").status_code == 400  # still read-only


def test_an_ambiguous_name_is_refused_with_the_choices(api):
    r = q(api, "select * from customer")
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "ambiguous" in detail and "chinook.customer" in detail and "pagila.customer" in detail
    assert "namespace" in detail


def test_a_name_that_exists_once_resolves_without_a_default(api):
    assert q(api, "select count(*) from track").json()["rows"] == [[3]]
    assert q(api, "select count(*) from actor").json()["rows"] == [[1]]


def test_main_wins_when_no_default_is_given(api, home):
    Catalog(home).write_table("customer", pd.DataFrame({"id": [9], "who": ["main"]}))  # main.customer
    assert q(api, "select who from customer").json()["rows"] == [["main"]]
    assert q(api, "select who from customer", namespace="pagila").json()["rows"] != [
        ["main"]
    ]  # an explicit default wins


def test_a_name_missing_from_the_default_says_where_it_is(api):
    r = q(api, "select * from track", namespace="pagila")
    assert r.status_code == 400
    d = r.json()["detail"]
    assert "'track'" in d and "'pagila'" in d and "chinook.track" in d


def test_an_unknown_namespace_is_refused_with_the_known_ones(api):
    r = q(api, "select 1", namespace="nope")
    assert r.status_code == 400
    assert "chinook" in r.json()["detail"] and "pagila" in r.json()["detail"]
    assert "namespace 'nope' not found" in q(api, "select * from nope.customer").json()["detail"]


def test_a_cte_named_like_a_table_is_not_a_table(api):
    sql = "with customer as (select 5 as id) select id from customer"
    assert q(api, sql).json()["rows"] == [[5]]  # no ambiguity error: it is the query's own name


def test_only_the_tables_a_query_names_are_loaded(api, monkeypatch):
    loaded = []
    real = Catalog.query_json

    from pyiceberg.catalog.sql import SqlCatalog

    orig = SqlCatalog.load_table

    def spy(self, identifier):
        loaded.append(tuple(identifier))
        return orig(self, identifier)

    monkeypatch.setattr(SqlCatalog, "load_table", spy)
    assert real is not None
    r = q(api, "select 1 as customer, 2 as actor, 'track' as t")
    assert r.json()["rows"] == [[1, 2, "track"]]
    assert loaded == []  # aliases and string literals name no table
    q(api, "select count(*) from track", namespace="chinook")
    assert loaded == [("chinook", "track")]


def test_the_python_api_takes_a_namespace_too(home, two_dbs):
    assert two_dbs.query("select count(*) as n from customer", namespace="pagila")["n"].tolist() == [2]


def test_mcp_query_sql_takes_a_namespace(home, two_dbs):
    import asyncio
    import json

    server = build_server(lambda: two_dbs)
    out = asyncio.run(server.call_tool("query_sql", {"sql": "select count(*) from customer", "namespace": "pagila"}))
    text = json.dumps(out, default=str)
    assert "2" in text
    with pytest.raises(Exception, match="ambiguous"):
        asyncio.run(server.call_tool("query_sql", {"sql": "select * from customer"}))
