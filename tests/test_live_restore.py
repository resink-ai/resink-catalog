"""Back up and restore from the app while the engine runs (restore_live.py)."""

import asyncio
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from samples import generate

from resink_catalog import Catalog, ai_activity, restore_live
from resink_catalog.app import create_app
from resink_catalog.home import SCHEMA_VERSION
from resink_catalog.lock import CatalogLock
from resink_catalog.restore_live import LiveRestore, RestoreGate

TOKEN = "t"
H = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def shop(tmp_path, home):
    folder = tmp_path / "exports"
    generate(folder)
    cat = Catalog(home)
    cat.add_folder(folder)
    cat.import_folder(folder)
    cat.close()
    return folder


@pytest.fixture
def client(home, shop):
    app = create_app(TOKEN, home)
    app.state.hold = CatalogLock(home)  # what serve hands over
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=H) as c:
        yield c
    if app.state.hold is not None:
        app.state.hold.release()
    if app.state.catalog is not None:
        app.state.catalog.close()


def totals(client) -> dict:
    out = {}
    for t in client.get("/api/v1/tables").json():
        name = t["name"] if isinstance(t, dict) else t
        r = client.post("/api/v1/query", json={"sql": f"select count(*) from {name}"}).json()
        out[name] = r["rows"][0][0]
    return out


def make_backup(client, tmp_path) -> str:
    dest = tmp_path / "backups"
    dest.mkdir(exist_ok=True)
    r = client.post("/api/v1/backup", json={"path": str(dest)})
    assert r.status_code == 200, r.text
    return r.json()["folder"]


def test_back_up_change_and_restore_gives_the_same_totals(client, tmp_path, home):
    before = totals(client)
    assert len(before) > 3
    folder = make_backup(client, tmp_path)
    assert client.get("/api/v1/backup").json()["last"]["folder"] == folder
    victim = sorted(before)[0]
    assert client.delete(f"/api/v1/tables/{victim}").status_code in (200, 204)
    assert victim not in totals(client)
    check = client.post("/api/v1/restore/check", json={"path": folder}).json()
    assert check["data_sets"] == len(before) and check["files"] > 0
    r = client.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 200, r.text
    assert totals(client) == before
    aside = r.json()["moved_aside"]
    assert aside["data_sets"] == len(before) - 1  # the state before, kept and described
    assert [a["name"] for a in client.get("/api/v1/backup").json()["set_aside"]] == [aside["name"]]
    assert client.get("/api/v1/restore/state").json() == {"state": "open"}


def test_going_back_to_the_state_moved_aside_and_deleting_it(client, tmp_path):
    before = totals(client)
    folder = make_backup(client, tmp_path)
    victim = sorted(before)[0]
    client.delete(f"/api/v1/tables/{victim}")
    without = totals(client)
    aside = client.post("/api/v1/restore", json={"path": folder}).json()["moved_aside"]["name"]
    assert totals(client) == before
    r = client.post(f"/api/v1/restore/set-aside/{aside}")
    assert r.status_code == 200, r.text
    assert totals(client) == without  # back to the state before the restore
    states = client.get("/api/v1/backup").json()["set_aside"]
    assert len(states) == 2  # nothing deleted on its own
    left = client.delete(f"/api/v1/restore/set-aside/{aside}").json()["set_aside"]
    assert [s["name"] for s in left] == [s["name"] for s in states if s["name"] != aside]
    assert client.delete("/api/v1/restore/set-aside/..%2F..%2Fetc").status_code in (404, 405, 409)
    assert client.delete("/api/v1/restore/set-aside/warehouse").status_code == 409  # only states set aside


def test_refused_while_claude_holds_the_catalog_and_nothing_changes(client, tmp_path, home):
    folder = make_backup(client, tmp_path)
    victim = sorted(totals(client))[0]
    client.delete(f"/api/v1/tables/{victim}")
    without = totals(client)
    with CatalogLock(home), ai_activity.Running(home):  # an `mcp` process that Claude started
        r = client.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 409 and r.json()["detail"] == ai_activity.QUIT_CLAUDE
    assert totals(client) == without  # nothing changed, and the app works on
    assert not list(home.glob(".restore-replaced-*"))


def test_refused_while_an_import_runs(client, tmp_path, monkeypatch, home, shop):
    monkeypatch.setattr(restore_live, "WAIT_SECONDS", 1)
    folder = make_backup(client, tmp_path)
    live = client.app.state.restore
    rid = live.enter("/api/v1/sources/import")  # an import that keeps running
    try:
        r = client.post("/api/v1/restore", json={"path": folder})
    finally:
        live.leave(rid)
    assert r.status_code == 409 and r.json()["detail"] == "An import is still running. Try again when it is done."
    assert client.get("/api/v1/tables").status_code == 200  # resumed
    assert not list(home.glob(".restore-replaced-*"))


def test_a_request_waits_for_the_restore_and_new_ones_get_503(client, tmp_path, monkeypatch):
    folder = make_backup(client, tmp_path)
    live = client.app.state.restore
    gate = threading.Event()
    real = live._restore

    def slow(src):
        gate.wait(5)
        return real(src)

    monkeypatch.setattr(live, "_restore", slow)
    t = threading.Thread(target=lambda: client.post("/api/v1/restore", json={"path": folder}))
    t.start()
    for _ in range(50):
        if live.state == "restoring":
            break
        time.sleep(0.05)
    r = client.get("/api/v1/tables")
    assert r.status_code == 503 and r.json()["detail"] == restore_live.RESTORING
    assert client.get("/api/v1/restore/state").json() == {"state": "restoring"}
    gate.set()
    t.join(10)
    assert client.get("/api/v1/tables").status_code == 200


def test_a_damaged_backup_is_refused_and_nothing_changes(client, tmp_path, home):
    folder = make_backup(client, tmp_path)
    before = totals(client)
    data = sorted((tmp_path / "backups").rglob("*.parquet"))[0]
    data.write_bytes(b"not the same")
    r = client.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 409 and "damaged" in r.json()["detail"]
    assert totals(client) == before and not list(home.glob(".restore-replaced-*"))


def test_a_backup_from_another_data_folder_is_restored_and_says_so(client, tmp_path):
    """Ticket E07: the app at another place (another computer) restores the backup with the same totals; the check
    says it comes from elsewhere, so the screen can say to sign in and connect Claude again."""
    folder = make_backup(client, tmp_path)
    before = totals(client)
    assert client.post("/api/v1/restore/check", json={"path": folder}).json()["elsewhere"] is False
    other_home = tmp_path / "another computer" / "data"
    Catalog(other_home).close()  # the app there has started once
    app = create_app(TOKEN, other_home)
    app.state.hold = CatalogLock(other_home)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8765", headers=H) as other:
            check = other.post("/api/v1/restore/check", json={"path": folder})
            assert check.status_code == 200 and check.json()["elsewhere"] is True
            r = other.post("/api/v1/restore", json={"path": folder})
            assert r.status_code == 200, r.text
            assert totals(other) == before
    finally:
        if app.state.hold is not None:
            app.state.hold.release()
        if app.state.catalog is not None:
            app.state.catalog.close()


def test_too_little_free_space_is_refused_before_anything_changes(client, tmp_path, monkeypatch, home):
    folder = make_backup(client, tmp_path)
    monkeypatch.setattr(restore_live.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 10, 1))
    r = client.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 409 and "not enough free space" in r.json()["detail"]
    assert client.get("/api/v1/tables").status_code == 200
    assert not list(home.glob(".restore-replaced-*"))


def test_restore_needs_the_apps_own_page(client, tmp_path):
    folder = make_backup(client, tmp_path)
    r = client.post("/api/v1/restore", json={"path": folder}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    bare = TestClient(client.app, base_url="http://127.0.0.1:8765")
    assert bare.post("/api/v1/restore", json={"path": folder}).status_code == 401


def test_the_restored_state_that_does_not_open_is_put_back(client, tmp_path, monkeypatch):
    folder = make_backup(client, tmp_path)
    victim = sorted(totals(client))[0]
    client.delete(f"/api/v1/tables/{victim}")
    without = totals(client)
    live = client.app.state.restore
    real = live._open
    calls = {"n": 0}

    def open_once_broken():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("the restored catalog does not open")
        real()

    monkeypatch.setattr(live, "_open", open_once_broken)
    r = client.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 409 and "put back" in r.json()["detail"]
    assert totals(client) == without


def test_when_putting_back_fails_too_the_app_says_restart(client, tmp_path, monkeypatch):
    folder = make_backup(client, tmp_path)
    live = client.app.state.restore

    def never():
        raise RuntimeError("does not open")

    monkeypatch.setattr(live, "_open", never)
    client.post("/api/v1/restore", json={"path": folder})
    r = client.get("/api/v1/tables")
    assert r.status_code == 503 and r.json()["detail"] == restore_live.BROKEN


KILL = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
from resink_catalog import backup as b
from resink_catalog.restore_live import LiveRestore
src, home = sys.argv[1], Path(sys.argv[2])
count = {"n": 0}
real = b._rename
def rename(a, c):
    count["n"] += 1
    if count["n"] == 3:
        os._exit(9)  # killed in the middle of the replace: no rollback code runs
    real(a, c)
b._rename = rename
app = SimpleNamespace(state=SimpleNamespace(catalog=None, hold=None, cloud_jobs=lambda: {}))
LiveRestore(app, home).run(src)
"""


def test_a_kill_in_the_middle_of_the_replace_is_undone_at_the_next_start(client, tmp_path, home):
    folder = make_backup(client, tmp_path)
    victim = sorted(totals(client))[0]
    client.delete(f"/api/v1/tables/{victim}")
    without = totals(client)
    app = client.app
    app.state.catalog.close()
    app.state.catalog = None
    app.state.hold.release()
    app.state.hold = None
    proc = subprocess.run([sys.executable, "-c", KILL, folder, str(home)], capture_output=True)
    assert proc.returncode == 9, proc.stderr.decode()[-600:]
    app.state.hold = CatalogLock(home)  # the next start (recovery runs when the catalog opens)
    assert totals(client) == without
    assert not (home / ".restore-journal.json").exists()


# ---- review: streamed answers, the log and the version of a state set aside, a put-back cut off half-way

PREFIXES = ("/api/", "/iceberg/", "/mcp")


# ---- 1. a request counts until its whole answer is out


def _gate(tmp_path):
    return LiveRestore(SimpleNamespace(state=SimpleNamespace(catalog=None, hold=None, cloud_jobs=lambda: {})), tmp_path)


def _request(method, path):
    """One request's scope, receive and send, and the list of what was sent."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": []}
    return scope, receive, send, sent


def test_a_streamed_answer_counts_until_its_last_part_is_sent(tmp_path):
    live = _gate(tmp_path)
    seen = {}

    async def streaming(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"a,b\n", "more_body": True})
        seen["while_streaming"] = dict(live._running)  # the CSV is still being read from the catalog here
        await send({"type": "http.response.body", "body": b"1,2\n", "more_body": False})
        seen["after_last_part"] = dict(live._running)

    gate = RestoreGate(streaming, live, PREFIXES)
    scope, receive, send, sent = _request("POST", "/api/v1/query/csv")
    asyncio.run(gate(scope, receive, send))
    assert list(seen["while_streaming"].values()) == ["/api/v1/query/csv"]
    assert seen["after_last_part"] == {} and live._running == {}
    assert live._busy() is None


def test_a_request_whose_answer_fails_half_way_is_not_counted_forever(tmp_path):
    live = _gate(tmp_path)

    async def broken(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"x", "more_body": True})
        raise ConnectionResetError("the client went away")

    gate = RestoreGate(broken, live, PREFIXES)
    scope, receive, send, _ = _request("POST", "/api/v1/query/csv")
    with pytest.raises(ConnectionResetError):
        asyncio.run(gate(scope, receive, send))
    assert live._running == {}


def test_mcp_listening_stream_is_not_counted_but_an_mcp_question_is(tmp_path):
    live = _gate(tmp_path)
    seen = {}

    async def mcp(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"event: message\n", "more_body": True})
        seen[scope["method"]] = dict(live._running)
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    gate = RestoreGate(mcp, live, PREFIXES)
    for method in ("GET", "POST"):
        scope, receive, send, _ = _request(method, "/mcp/")
        asyncio.run(gate(scope, receive, send))
    assert seen["GET"] == {}  # a client may keep it open for hours: a restore must not wait for it
    assert list(seen["POST"].values()) == ["/mcp/"]  # a question over MCP reads the catalog until its answer is out
    assert live._running == {}


def test_while_restoring_a_new_request_gets_503_from_the_gate(tmp_path):
    live = _gate(tmp_path)
    live.state = "restoring"
    called = []

    async def inner(scope, receive, send):
        called.append(scope["path"])

    gate = RestoreGate(inner, live, PREFIXES)
    scope, receive, send, sent = _request("POST", "/api/v1/query/csv")
    asyncio.run(gate(scope, receive, send))
    assert called == [] and sent[0]["status"] == 503
    scope, receive, send, sent = _request("GET", "/")  # the page itself still loads
    asyncio.run(gate(scope, receive, send))
    assert called == ["/"]


# ---- 2 and 3. going back to a state set aside


def _restored_once(client, tmp_path):
    """Back up, drop a data set, restore: the state without it is now set aside. Returns its folder and name."""
    folder = make_backup(client, tmp_path)
    victim = sorted(totals(client))[0]
    client.delete(f"/api/v1/tables/{victim}")
    r = client.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 200, r.text
    name = r.json()["moved_aside"]["name"]
    return client.app.state.restore.home / name, name, victim


def test_going_back_keeps_the_last_changes_that_were_still_in_the_log(client, tmp_path):
    aside, name, _ = _restored_once(client, tmp_path)
    db, wal = aside / "catalog.db", aside / "catalog.db-wal"
    # A committed change that is only in the write-ahead log, as after a crash: copy the files while it is open.
    c = sqlite3.connect(db)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA wal_autocheckpoint=0")
    with c:
        c.execute(
            "INSERT INTO saved_queries (name, sql, namespace, created_at, updated_at) VALUES ('from the log', 'select 1', '', 'x', 'x')"
        )
    keep = tmp_path / "crashed"
    keep.mkdir()
    shutil.copy2(db, keep / "catalog.db")
    shutil.copy2(wal, keep / "catalog.db-wal")
    c.close()
    shutil.copy2(keep / "catalog.db", db)
    shutil.copy2(keep / "catalog.db-wal", wal)
    with closing(sqlite3.connect(f"file:{db}?immutable=1", uri=True)) as only_db:  # not in the database file itself
        assert only_db.execute("SELECT count(*) FROM saved_queries WHERE name = 'from the log'").fetchone()[0] == 0
    assert wal.stat().st_size > 0
    r = client.post(f"/api/v1/restore/set-aside/{name}")
    assert r.status_code == 200, r.text
    assert "from the log" in [q["name"] for q in client.get("/api/v1/queries").json()]


def test_going_back_to_a_state_from_an_older_app_upgrades_it(client, tmp_path):
    aside, name, victim = _restored_once(client, tmp_path)
    with closing(sqlite3.connect(aside / "catalog.db")) as c, c:
        c.execute("UPDATE meta SET value = '8' WHERE key = 'schema_version'")
        c.execute("ALTER TABLE data_sources DROP COLUMN repeats")  # what version 8 did not have yet
    r = client.post(f"/api/v1/restore/set-aside/{name}")
    assert r.status_code == 200, r.text
    assert json.loads((aside / "manifest.json").read_text())["schema_version"] == 8  # its own, not the app's
    assert victim not in totals(client)  # it is that state
    home = client.app.state.restore.home
    with closing(sqlite3.connect(home / "catalog.db")) as c:
        assert c.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION)
        assert "repeats" in {r[1] for r in c.execute("PRAGMA table_info(data_sources)")}


def test_a_state_from_a_newer_app_is_refused_in_plain_words(client, tmp_path):
    aside, name, _ = _restored_once(client, tmp_path)
    with closing(sqlite3.connect(aside / "catalog.db")) as c, c:
        c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
    before = totals(client)
    r = client.post(f"/api/v1/restore/set-aside/{name}")
    assert r.status_code == 409 and "newer version of the app" in r.json()["detail"]
    assert totals(client) == before


# ---- 4. a put-back cut off half-way


PUT_BACK_KILLED = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
from resink_catalog import restore_journal
from resink_catalog.restore_live import LiveRestore
src, home = sys.argv[1], Path(sys.argv[2])
def hook(point):
    # between the two renames: the restored copy is out, the state before not yet back in
    if point.startswith("undo-rename") and point.endswith("before") and not (home / "catalog.db").exists():
        os._exit(9)
restore_journal._hook = hook
app = SimpleNamespace(state=SimpleNamespace(catalog=None, hold=None, cloud_jobs=lambda: {}))
live = LiveRestore(app, home)
def broken():
    raise RuntimeError("the restored catalog does not open")
live._open = broken
live.run(src)
"""


def test_a_put_back_cut_off_between_its_renames_is_finished_at_the_next_start(client, tmp_path):
    folder = make_backup(client, tmp_path)
    victim = sorted(totals(client))[0]
    client.delete(f"/api/v1/tables/{victim}")
    without = totals(client)
    app = client.app
    home = app.state.restore.home
    app.state.catalog.close()
    app.state.catalog = None
    app.state.hold.release()
    app.state.hold = None
    proc = subprocess.run([sys.executable, "-c", PUT_BACK_KILLED, folder, str(home)], capture_output=True)
    assert proc.returncode == 9, proc.stderr.decode()[-600:]
    assert not (home / "catalog.db").exists() and (home / ".restore-journal.json").exists()
    app.state.hold = CatalogLock(home)  # the next start: recovery runs before the catalog opens
    assert totals(client) == without  # the state before, not a new empty catalog
    assert not (home / ".restore-journal.json").exists()
    assert list(home.glob(".restore-failed-*"))  # the restored copy is kept, not deleted


def test_back_up_now_into_a_folder_that_does_not_exist_yet_asks_first_and_then_makes_it(client, tmp_path):
    new = tmp_path / "a new place" / "backups"
    r = client.post("/api/v1/backup", json={"path": str(new)})
    assert r.status_code == 404 and "does not exist yet" in r.json()["detail"]
    assert not new.exists()  # nothing made before the person confirms
    r = client.post("/api/v1/backup", json={"path": str(new), "make": True})
    assert r.status_code == 200, r.text
    assert Path(r.json()["folder"]).parent == new and (Path(r.json()["folder"]) / "manifest.json").is_file()
    a_file = tmp_path / "a file"
    a_file.write_text("x")
    r = client.post("/api/v1/backup", json={"path": str(a_file), "make": True})
    assert r.status_code == 409 and "not a folder" in r.json()["detail"]


def test_folders_not_on_this_computer_are_one_count_on_home_not_a_warning_per_file(client, shop, tmp_path):
    before = totals(client)
    shutil.rmtree(shop)  # as after a restore on another computer
    client.post("/api/v1/sources/scan", json={"apply": False})
    ov = client.get("/api/v1/overview").json()
    assert ov["folders_not_here"] == 1
    assert not [p for p in ov["problems"] if p["kind"] == "missing"]
    assert totals(client) == before  # the data sets are complete
