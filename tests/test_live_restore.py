"""Back up and restore from the app while the engine runs (restore_live.py)."""

import json
import shutil
import subprocess
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient
from samples import generate

from resink_catalog import Catalog, ai_activity, restore_live
from resink_catalog.app import create_app
from resink_catalog.lock import CatalogLock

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


def test_a_backup_for_another_data_folder_is_refused_in_plain_words(client, tmp_path):
    folder = make_backup(client, tmp_path)
    moved = tmp_path / "copy"
    shutil.copytree(folder, moved)
    manifest = moved / "manifest.json"
    data = json.loads(manifest.read_text())  # JSON, so a Windows path's backslashes are escaped in the text
    data["home"] = str(tmp_path / "elsewhere")
    manifest.write_text(json.dumps(data))
    r = client.post("/api/v1/restore/check", json={"path": str(moved)})
    assert r.status_code == 409 and "same location" in r.json()["detail"]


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
