"""The activity record of AI apps, the record of running `mcp` processes, and what they make the app say."""

import json
import os
import sys
from datetime import datetime, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp_types import Implementation

from resink_catalog import Catalog, ai_activity
from resink_catalog.app import create_app
from resink_catalog.lock import CatalogLock
from resink_catalog.maintenance import CleanupRefused, cleanup
from resink_catalog.mcp_server import build_server

pytestmark = pytest.mark.anyio
SECRET = "literal-7f1e-never-stored"


@pytest.fixture
def cat(home):
    c = Catalog(home)
    c.write_table("shop.orders", pd.DataFrame({"id": [1, 2], "customer": ["a", "b"]}))
    c.write_table("shop.customers", pd.DataFrame({"id": [1]}))
    return c


def claude(cat):
    return Client(build_server(lambda: cat), client_info=Implementation(name="claude-ai", version="1"))


async def test_each_call_records_the_app_the_tool_and_the_data_sets_never_the_sql_or_results(cat, home):
    async with claude(cat) as c:
        await c.call_tool("list_tables", {})
        await c.call_tool("describe_table", {"table": "shop.orders"})
        await c.call_tool("write_note", {"target": "shop.orders.customer", "text": "a note"})
        await c.call_tool("query_sql", {"sql": f"select * from orders where customer <> '{SECRET}'"})
        await c.call_tool("query_sql", {"sql": "drop table shop.orders"})
    got = ai_activity.latest(home)
    assert [(a["client"], a["tool"], a["tables"], a["ok"]) for a in reversed(got)] == [
        ("claude-ai", "list_tables", [], True),
        ("claude-ai", "describe_table", ["shop.orders"], True),
        ("claude-ai", "write_note", ["shop.orders"], True),
        ("claude-ai", "query_sql", ["shop.orders"], True),
        ("claude-ai", "query_sql", ["shop.orders"], False),
    ]
    assert datetime.fromisoformat(got[0]["at"]).tzinfo is not None
    stored = (home / ai_activity.DB_FILE).read_bytes()
    assert SECRET.encode() not in stored and b"select" not in stored.lower()  # neither SQL nor values
    assert b"a note" not in stored


def test_the_last_thousand_are_kept(home):
    home.mkdir(parents=True, exist_ok=True)
    for i in range(ai_activity.KEEP + 5):
        ai_activity.record(home, "claude-ai", f"tool{i}", [], True)
    got = ai_activity.latest(home, 5000)
    assert len(got) == ai_activity.KEEP and got[0]["tool"] == f"tool{ai_activity.KEEP + 4}"


def test_no_record_yet_means_no_activity(home):
    home.mkdir(parents=True, exist_ok=True)
    assert ai_activity.latest(home) == []


async def test_an_older_process_after_an_update_answers_only_quit_claude(cat, home):
    (home / ai_activity.VERSION_FILE).write_text("999.0.0")
    async with claude(cat) as c:
        r = await c.call_tool("list_tables", {})
    assert r.is_error and "Quit Claude completely and open it again" in r.content[0].text
    ai_activity.mark_version(home)  # this (older) version never lowers the mark
    assert (home / ai_activity.VERSION_FILE).read_text() == "999.0.0"


def test_serve_marks_its_version(home):
    home.mkdir(parents=True, exist_ok=True)
    ai_activity.mark_version(home)
    assert not ai_activity.out_of_date(home)


def test_a_running_process_is_written_down_and_removed_when_it_stops(home):
    home.mkdir(parents=True, exist_ok=True)
    with ai_activity.Running(home) as run:
        run.seen("claude-ai")
        [me] = ai_activity.running(home)
        assert me["pid"] == os.getpid() and me["client"] == "claude-ai"
        assert ai_activity.in_use_message(home) == ai_activity.QUIT_CLAUDE
    assert ai_activity.running(home) == [] and ai_activity.in_use_message(home) is None


def test_a_record_of_a_process_that_is_gone_is_cleaned_up(home):
    (home / ai_activity.RUN_DIR).mkdir(parents=True)
    stale = home / ai_activity.RUN_DIR / "mcp-999999.json"
    stale.write_text(json.dumps({"pid": 2**22 + 12345, "version": "0.0.1"}))
    assert ai_activity.running(home) == [] and not stale.exists()


def test_cleanup_refused_because_of_claude_says_quit_claude(cat, home):
    with CatalogLock(home), ai_activity.Running(home):  # what an `mcp` process holds while Claude runs it
        with pytest.raises(CleanupRefused) as e:
            cleanup(home)
    assert str(e.value) == ai_activity.QUIT_CLAUDE


def test_old_processes_are_listed_for_the_connect_screen(home):
    (home / ai_activity.RUN_DIR).mkdir(parents=True)
    (home / ai_activity.RUN_DIR / f"mcp-{os.getpid()}.json").write_text(
        json.dumps({"pid": os.getpid(), "version": "0.0.0"})
    )
    assert [p["version"] for p in ai_activity.old_processes(home)] == ["0.0.0"]


def test_the_api_shows_activity_and_running_processes(cat, home):
    ai_activity.record(home, "claude-ai", "list_tables", [], True, at=datetime(2026, 12, 24, 10, tzinfo=timezone.utc))
    client = TestClient(create_app("t", home), base_url="http://127.0.0.1")
    got = client.get("/api/v1/ai/activity", headers={"Authorization": "Bearer t"}).json()
    assert got["latest"] == [
        {"at": "2026-12-24T10:00:00+00:00", "client": "claude-ai", "tool": "list_tables", "tables": [], "ok": True}
    ]
    assert got["running"] == [] and got["old_running"] == []


async def test_over_stdio_the_process_writes_itself_down_and_records_calls(cat, home):
    """What the Claude app does: start the configured command and talk on stdin and stdout."""
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "resink_catalog.cli", "mcp", "--home", str(home)]
    )
    async with Client(params, client_info=Implementation(name="claude-ai", version="1")) as c:
        await c.call_tool("list_tables", {})
        assert [p["client"] for p in ai_activity.running(home)] == ["claude-ai"]
    assert ai_activity.latest(home)[0]["tool"] == "list_tables"
    assert ai_activity.running(home) == []
