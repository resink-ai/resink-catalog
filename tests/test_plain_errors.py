"""The most common query mistakes are said in plain words; DuckDB's own text is kept as the details."""

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.query import QueryError, close_name


@pytest.fixture
def cat(tmp_path):
    c = Catalog(tmp_path / "home")
    c.write_table("shop.orders", pa.table({"id": [1, 2], "amount": [1.5, 2.25], "customer": ["a", "b"]}))
    c.write_table("shop.order_lines", pa.table({"order_id": [1]}))
    yield c
    c.close()


def fails(cat, sql, **kw) -> QueryError:
    with pytest.raises(QueryError) as e:
        cat.query_json(sql, **kw)
    return e.value


@pytest.mark.parametrize(
    "sql, said, details",
    [
        (
            "select amout from shop.orders",
            'There is no column "amout" in this query. Did you mean "amount"?',
            'Binder Error: Referenced column "amout" not found in FROM clause!',
        ),
        ("select xyz from shop.orders", 'There is no column "xyz" in this query.', 'Referenced column "xyz"'),
        ("select * from shop.ordrs", 'There is no data set "ordrs". Did you mean "orders"?', "Catalog Error"),
        ("select * from ordrs", 'There is no data set "ordrs". Did you mean "orders"?', "Catalog Error"),
        ("select * from shop.payments", 'There is no data set "payments".', "Catalog Error"),
        ("select * frm shop.orders", 'The SQL cannot be read at "shop". Did you mean FROM instead of "frm"?', "Parser"),
        ("select * from shop.orders limt 5", 'Did you mean LIMIT instead of "limt"?', "syntax error"),
        # DuckDB 2.0 points at the last word, 1.5 says "at end of input": either sentence names it
        (
            "select id, from shop.orders where",
            ('The SQL cannot be read at "where": a word may be', 'The SQL stops too early, after "where"'),
            "syntax error",
        ),
        ("select 'abc from shop.orders", "A text in quotes is not closed", "unterminated"),
        (
            "select sum(customer) from shop.orders",
            'sum adds up numbers, and "customer" is a text column. If it holds numbers, change them first: '
            "sum(CAST(customer AS DECIMAL(18, 4))).",
            "No function matches the given name and argument types 'sum(VARCHAR)'",
        ),
        ("select avg(customer) from orders", 'avg works on numbers, and "customer" is a text column.', "avg(VARCHAR)"),
    ],
)
def test_common_mistakes_get_a_plain_sentence_and_keep_duckdbs_text(cat, sql, said, details):
    e = fails(cat, sql)
    assert any(x in str(e) for x in (said if isinstance(said, tuple) else (said,))), str(e)
    assert e.details and details in e.details, e.details


def test_a_name_is_suggested_only_when_it_is_close():
    assert close_name("amout", ["id", "amount", "customer"]) == "amount"
    assert close_name("totl", ["total"]) == "total"
    assert close_name("xyz", ["id", "amount"]) is None
    assert close_name("cost", ["customer", "count"]) is None  # near in letters, not a likely typo


def test_a_far_name_gets_no_guess(cat):
    assert "Did you mean" not in str(fails(cat, "select xyz from shop.orders"))
    assert "Did you mean" not in str(fails(cat, "select * from shop.payments"))
    assert "Did you mean" not in str(fails(cat, "select id, from shop.orders where"))  # "orders" is a name, not ORDER


def test_the_sentence_still_points_at_the_mistake(cat):
    assert fails(cat, "select amout from shop.orders").position == 7
    assert fails(cat, "select id, sum(customer) from shop.orders group by 1").position == 11


def test_the_api_sends_the_sentence_with_the_details(cat, tmp_path):
    cat.close()
    client = TestClient(
        create_app("t", tmp_path / "home"), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"}
    )
    r = client.post("/api/v1/query", json={"sql": "select amout from shop.orders"})
    body = r.json()
    assert r.status_code == 400 and body["position"] == 7
    assert body["detail"] == 'There is no column "amout" in this query. Did you mean "amount"?'
    assert body["details"].startswith('Binder Error: Referenced column "amout" not found in FROM clause!')
    r = client.post("/api/v1/query", json={"sql": "select 1; select 2"})  # a refusal of ours: nothing more to say
    assert r.status_code == 400 and "details" not in r.json()


@pytest.fixture
def texts(tmp_path):
    c = Catalog(tmp_path / "texts")
    c.write_table(
        "shop.prices",
        pa.table(
            {"id": [1, 2, 3], "ok": ["1.5", "1.239", "2"], "comma": ["1.5", "1,234.50", "2"], "na": ["1.5", "n/a", "2"]}
        ),
    )
    yield c
    c.close()


def test_the_advice_for_adding_up_text_is_exact_and_never_skips_a_value(texts):
    said = str(fails(texts, "select sum(ok) from shop.prices"))
    advice = said.rsplit("change them first: ", 1)[1].rstrip(".")
    assert advice == "sum(CAST(ok AS DECIMAL(18, 4)))" and "TRY_CAST" not in said
    # followed to the letter: 1.239 is not rounded
    # an exact amount (a decimal) comes as text, exactly (#57): 1.239 is not rounded
    assert texts.query_json(f"select {advice} as s from shop.prices")["rows"] == [["4.7390"]]  # not 4.74


@pytest.mark.parametrize("column, value", [("comma", "1,234.50"), ("na", "n/a")])
def test_a_value_that_is_not_a_number_stops_the_sum_and_is_named(texts, column, value):
    e = fails(texts, f"select sum(CAST({column} AS DECIMAL(18, 4))) from shop.prices")
    assert str(e).startswith(f'"{value}" in the column "{column}" cannot be read as a number, so the query stopped'), (
        str(e)
    )
    assert e.details and "Conversion Error" in e.details and value in e.details
