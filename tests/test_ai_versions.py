"""An AI reads earlier versions of a table: query_sql takes as_of (version ids as describe_table shows them), a wrong
id gets a sentence naming the right ones, AT (VERSION ...) points to as_of, and each version names its file. No network.
"""

import pandas as pd
import pytest
from mcp import Client

from resink_catalog import Catalog
from resink_catalog.mcp_server import build_server

pytestmark = pytest.mark.anyio


@pytest.fixture
def cat(home, tmp_path):
    c = Catalog(home)
    f = tmp_path / "orders.csv"
    f.write_text("id,amount\n1,10\n2,20\n")
    c.import_file(f, "shop.orders")
    f.write_text("id,amount\n1,10\n2,20\n3,30\n")  # the corrected file
    c.import_file(f, "shop.orders")
    c.write_table("shop.items", pd.DataFrame({"sku": ["a"]}))
    return c


@pytest.fixture
async def mcp(cat):
    async with Client(build_server(lambda: cat)) as client:
        yield client


def data(result):
    import json

    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


def text(result):
    assert result.is_error
    return result.content[0].text


async def versions(mcp, table):
    return data(await mcp.call_tool("describe_table", {"table": table}))["snapshots"]


async def test_each_version_names_the_file_it_came_from(mcp):
    snaps = await versions(mcp, "shop.orders")
    assert snaps and all(s["files"] == ["orders.csv"] for s in snaps)  # the file's name, never a path
    assert "files" not in (await versions(mcp, "shop.items"))[0]  # written without an import: no file to name


async def test_query_sql_reads_an_earlier_version_by_the_id_describe_shows(mcp):
    snaps = await versions(mcp, "shop.orders")
    first = next(s for s in snaps if s["total_records"] == 2)
    sql = {"sql": "select count(*) as n from shop.orders"}
    assert data(await mcp.call_tool("query_sql", sql))["rows"] == [[3]]
    old = await mcp.call_tool("query_sql", {**sql, "as_of": {"shop.orders": str(first["snapshot_id"])}})
    assert data(old)["rows"] == [[2]]
    both = "select (select count(*) from shop.orders) as o, (select count(*) from items) as i"
    r = await mcp.call_tool("query_sql", {"sql": both, "namespace": "shop", "as_of": {"orders": "x"}})
    assert "shop.orders has no version x" in text(r)  # a name without a namespace is in `namespace`, as in the SQL
    r = await mcp.call_tool("query_sql", {"sql": both, "as_of": {"shop.orders": str(first["snapshot_id"])}})
    assert data(r)["rows"] == [[2, 1]]  # tables not named in as_of are read as they are now


async def test_an_unknown_id_or_another_tables_id_names_the_valid_ones(mcp):
    ids = [str(s["snapshot_id"]) for s in await versions(mcp, "shop.orders")]
    other = str((await versions(mcp, "shop.items"))[0]["snapshot_id"])
    said = text(await mcp.call_tool("query_sql", {"sql": "select 1 from shop.orders", "as_of": {"shop.orders": "1"}}))
    assert "shop.orders has no version 1." in said and ", ".join(ids) in said
    said = text(await mcp.call_tool("query_sql", {"sql": "select 1 from shop.orders", "as_of": {"shop.orders": other}}))
    assert f"{other} is a version of shop.items." in said and ", ".join(ids) in said


@pytest.mark.parametrize("at", ["AT (VERSION => {id})", "AT (TIMESTAMP => now())"])
async def test_sql_time_travel_points_to_as_of(mcp, at):
    sid = (await versions(mcp, "shop.orders"))[0]["snapshot_id"]
    said = text(await mcp.call_tool("query_sql", {"sql": f"select count(*) from shop.orders {at.format(id=sid)}"}))
    assert "pass as_of instead" in said and "Binder Error" not in said


async def test_as_of_keeps_the_ai_limits(mcp, monkeypatch):
    from resink_catalog import catalog as catalog_module

    seen = {}
    real = catalog_module.Catalog.query_json

    def spy(self, *args, **kwargs):
        seen.update(kwargs)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(catalog_module.Catalog, "query_json", spy)
    sid = str((await versions(mcp, "shop.orders"))[0]["snapshot_id"])
    data(await mcp.call_tool("query_sql", {"sql": "select 1 from shop.orders", "as_of": {"shop.orders": sid}}))
    assert seen["timeout"] == 30 and seen["memory_limit"] == "2GB" and seen["as_of"] == {"shop.orders": int(sid)}


async def test_the_instructions_point_to_sources_units_and_as_of(mcp):
    text = mcp.instructions
    assert "SOURCES:" in text and "UNITS:" in text and "HISTORY:" in text and "as_of" in text


async def test_the_versions_an_ai_sees_are_the_pages_and_the_step_inside_a_replacement_is_none(mcp, cat):
    """One replacement is one version, for the page and for the AI alike; the step between cannot be read."""
    page = [str(v["snapshot_id"]) for v in cat.table_info("shop.orders")["snapshots"]]
    ai = await versions(mcp, "shop.orders")
    assert [str(s["snapshot_id"]) for s in ai] == page and len(page) == 2
    assert [s["files"] for s in ai] == [["orders.csv"], ["orders.csv"]]  # each version names its file
    t = cat.iceberg.load_table(("shop", "orders"))
    [step] = {str(s.snapshot_id) for s in t.metadata.snapshots} - set(page)
    said = text(await mcp.call_tool("query_sql", {"sql": "select 1 from shop.orders", "as_of": {"shop.orders": step}}))
    assert f"shop.orders has no version {step}." in said and ", ".join(page) in said
