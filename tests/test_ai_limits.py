"""Questions from AI tools: a time and memory limit that really stops the work, and no paths of the computer."""

import json
import time

import pytest
from mcp import Client

from resink_catalog import Catalog, mcp_server
from resink_catalog.mcp_server import build_server, hide_paths
from resink_catalog.query import QueryError

pytestmark = pytest.mark.anyio


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "Users" / "anna" / "exports"
    f.mkdir(parents=True)
    (f / "orders.csv").write_text("id,amount\n1,10\n2,20\n")
    (f / "broken.csv").write_bytes(b"\x00\x01\x02" * 50)
    return f


@pytest.fixture
def cat(home, folder):
    c = Catalog(home)
    c.add_folder(folder)
    c.import_folder(folder)
    yield c
    c.close()


def text_of(result) -> str:
    return json.dumps([getattr(c, "text", "") for c in result.content]) + json.dumps(result.structured_content or {})


async def test_a_long_query_from_an_ai_tool_is_stopped_with_a_plain_sentence(cat, monkeypatch):
    monkeypatch.setattr(mcp_server, "AI_QUERY_SECONDS", 0.5)
    async with Client(build_server(lambda: cat)) as c:
        start = time.monotonic()
        r = await c.call_tool("query_sql", {"sql": "select count(*) from range(1000000000000) a"})
        took = time.monotonic() - start
    assert r.is_error and "stopped after 0.5 seconds" in r.content[0].text
    assert took < 5  # the work really stopped: counting to 10^12 takes many minutes


def test_the_limit_is_only_for_ai_tools(cat):
    assert cat.query_json("select count(*) as n from range(3000000)")["rows"] == [[3000000]]


def test_memory_is_limited_for_ai_tools(cat):
    with pytest.raises(QueryError, match="needed more than 50MB of memory"):
        cat.query_json("select max(length(x)) from (select list(range) x from range(100000000))", memory_limit="50MB")


async def test_the_ai_query_uses_the_limits(cat):
    async with Client(build_server(lambda: cat)) as c:
        r = await c.call_tool(
            "query_sql",
            {"sql": "select name, value from duckdb_settings() where name in ('memory_limit', 'threads')"},
        )
    rows = (
        dict(json.loads(r.content[0].text)["rows"])
        if r.structured_content is None
        else dict(r.structured_content["rows"])
    )
    assert rows["memory_limit"].startswith("1.8") or "GiB" in rows["memory_limit"]  # 2GB, as DuckDB shows it
    assert rows["threads"] == "4"


async def test_no_path_of_the_computer_reaches_the_ai(cat, folder, home):
    async with Client(build_server(lambda: cat)) as c:
        refused = await c.call_tool("query_sql", {"sql": f"select * from read_text('{folder}/orders.csv')"})
        described = await c.call_tool("describe_table", {"table": "exports.orders"})
        sources = await c.call_tool("list_sources", {})
    for r in (refused, described, sources):
        out = text_of(r)
        assert "anna" not in out and str(home) not in out and str(folder.parent) not in out, out
    assert refused.is_error and "orders.csv" in refused.content[0].text  # the file's name stays
    shown = {s["path"] for s in sources.structured_content["result"]}
    assert shown == {"exports/orders.csv", "exports/broken.csv"}
    assert "location" not in json.dumps(described.structured_content)


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ('Cannot access file "/Users/anna/.duckdb/extensions/v2" - disabled', 'Cannot access file "v2" - disabled'),
        ("see file:///home/anna/warehouse/shop/orders/metadata/1.json", "see 1.json"),
        (r"C:\Users\Anna Lee\exports\a.csv is missing", "a.csv is missing"),
        ("not found: ~/exports/a.csv", "not found: a.csv"),
        (r"\\server\share\a.csv", "a.csv"),
        ("ratio 1/2 and 10/20/30 stay", "ratio 1/2 and 10/20/30 stay"),
        ("in /Users/Anna Lee/exports/a.csv here", "in a.csv here"),
        ("table shop.orders has no column x", "table shop.orders has no column x"),
    ],
)
def test_hide_paths(text, shown):
    assert hide_paths(text) == shown
