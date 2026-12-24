"""A failed query says where in the SQL the problem is, so the editor can point at it."""

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.query import QueryError


@pytest.fixture
def cat(tmp_path):
    c = Catalog(tmp_path / "home")
    c.write_table("shop.orders", pa.table({"id": [1, 2], "total": [1.5, 2.25]}))
    yield c
    c.close()


def where(cat, sql, **kw):
    with pytest.raises(QueryError) as e:
        cat.query_json(sql, **kw)
    return e.value.position, str(e.value)


@pytest.mark.parametrize(
    "sql, at",
    [
        ("select * frm shop.orders", "shop.orders"),  # a syntax error: DuckDB's own position
        ("select id,\n  totl\nfrom shop.orders", "totl"),  # an unknown column, on the second line
        ("select id >< 1 from shop.orders", ("id ><", "><")),  # an unknown operator: its expression, or itself
        ("select id from shop.order_lines", "shop.order_lines"),  # an unknown table
        ("  use shop;\nselect nope from orders", "nope"),  # after a leading USE, counted in what was sent
    ],
)
def test_the_position_points_at_the_problem_in_what_was_sent(cat, sql, at):
    position, _ = where(cat, sql)
    # DuckDB builds differ on where an operator's expression starts: either place points at the problem
    assert position in {sql.index(a) for a in (at if isinstance(at, tuple) else (at,))}, (sql, position)


def test_a_refusal_without_a_place_has_none(cat):
    assert where(cat, "select 1; select 2")[0] is None
    assert where(cat, "delete from shop.orders")[0] is None


def test_the_api_sends_the_position_with_the_message(cat, tmp_path):
    cat.close()
    client = TestClient(
        create_app("t", tmp_path / "home"), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"}
    )
    r = client.post("/api/v1/query", json={"sql": "select id,\n  totl\nfrom shop.orders"})
    assert r.status_code == 400 and r.json()["position"] == 13 and "totl" in r.json()["detail"]
    r = client.post("/api/v1/query", json={"sql": "select 1; select 2"})
    assert r.status_code == 400 and "position" not in r.json()
