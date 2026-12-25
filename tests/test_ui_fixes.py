"""Fixes from the TASK-53 verification: abandoned sign-ins, wording, "last pushed at", changed-file marking."""

import os
import socket
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fake_cloud import ACCOUNTS, PUSH, browser
from fastapi.testclient import TestClient
from push_helpers import rows
from test_ui_push import job, sign_in, wait, web  # noqa: F401  (the fixtures and helpers of the push UI tests)

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.cloud.push import push_state
from resink_catalog.cloud.signin import CallbackListener

H = {"Authorization": "Bearer t0k"}


def port_of(authorize_url: str) -> int:
    q = parse_qs(urlsplit(authorize_url).query)
    return urlsplit(q["redirect_uri"][0]).port


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


# ---- L4


def test_a_new_sign_in_closes_the_old_listener_and_the_old_one_cannot_complete(web, cloud):  # noqa: F811
    first = web.post("/api/v1/cloud/login").json()["url"]
    p1 = port_of(first)
    assert listening(p1)
    second = web.post("/api/v1/cloud/login").json()["url"]
    p2 = port_of(second)
    wait(lambda: not listening(p1), "the first listener to close")  # no port left open by the abandoned attempt
    assert listening(p2)
    rec = {}
    browser(cloud, record=rec)(first)  # the user finishes the OLD tab anyway
    rec["thread"].join(5)
    assert "callback_error" in rec  # nothing is listening any more
    assert web.get("/api/v1/cloud").json()["signed_in"] is False
    assert cloud.calls("POST", "/v1/device/token") == []  # its code was never exchanged
    browser(cloud)(second)
    s = wait(lambda: (x := web.get("/api/v1/cloud").json())["signed_in"] and x, "the newer sign-in")
    assert s["device_id"] == "dev_1" and len(cloud.calls("POST", "/v1/device/token")) == 1


def test_a_replaced_attempt_that_got_its_callback_just_in_time_still_does_not_exchange_it():
    stop = threading.Event()
    listener = CallbackListener()
    out = {}

    def run():
        try:
            listener.wait("s", 20, stop)
        except Exception as e:
            out["e"] = e

    t = threading.Thread(target=run)
    t.start()
    stop.set()
    t.join(5)
    assert not t.is_alive() and "replaced by a newer attempt" in str(out["e"])
    assert not listening(listener.port)


# ---- L6


def test_the_sign_in_callback_page_does_not_send_the_user_to_a_terminal():
    listener = CallbackListener()
    got = {}

    def get():
        got["r"] = httpx2.get(f"http://127.0.0.1:{listener.port}/callback?code=c&state=s", timeout=5)

    threading.Thread(target=get).start()
    try:
        listener.wait("s", 5)
    except Exception:
        pass
    time.sleep(0.2)
    assert "terminal" not in got["r"].text and "close this tab" in got["r"].text


def test_declining_the_price_is_worded_for_a_page_not_for_the_cli(web, cloud):  # noqa: F811
    cloud.over_included = True
    sign_in(web, cloud)
    web.post("/api/v1/tables/shop.orders/push")
    job(web)
    web.post("/api/v1/tables/shop.orders/push/confirm", json={"accept": False})
    j = job(web, states=("error",))
    text = " ".join(j["error"])
    assert "--yes" not in text and not j["error"][0].startswith("error:")
    assert "push cancelled" in text and "Nothing was sent" in text


# ---- L9


def test_a_push_that_sends_nothing_does_not_move_last_pushed_at(web, cloud):  # noqa: F811
    sign_in(web, cloud)
    web.post("/api/v1/tables/shop.orders/push")
    job(web, states=("done",))
    cat = web.cat
    before = push_state(cat, "shop.orders")[0]["pushed_at"]
    with sqlite3.connect(cat.db_path) as c:
        c.execute("UPDATE push_state SET pushed_at = '2020-01-01T00:00:00+00:00'")
    web.post("/api/v1/tables/shop.orders/push")
    wait(
        lambda: (
            (j := web.get("/api/v1/tables/shop.orders/push").json()["job"])
            and j["state"] == "done"
            and j["progress"]["snapshots"] == 0
            and j
        ),
        "the empty push",
    )
    assert push_state(cat, "shop.orders")[0]["pushed_at"] == "2020-01-01T00:00:00+00:00"  # nothing was sent: unchanged
    cat.write_table("shop.orders", rows(3, start=500), mode="append")
    web.post("/api/v1/tables/shop.orders/push")
    wait(
        lambda: push_state(cat, "shop.orders")[0]["pushed_at"] != "2020-01-01T00:00:00+00:00", "a real push to move it"
    )
    assert before


# ---- L3


def test_sources_say_which_files_changed_since_the_import(home, tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "a.csv").write_text("x\n1\n")
    (d / "b.csv").write_text("x\n1\n")
    cat = Catalog(home)
    cat.add_folder(d)
    cat.import_folder(d)
    cat.close()
    later = time.time() + 3600
    (d / "b.csv").write_text("x\n2\n")
    os.utime(d / "b.csv", (later, later))
    os.utime(d / "a.csv", (later, later))  # saved again with the same content: not changed
    api = TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)
    by = {Path(s["path"]).name: s for s in api.get("/api/v1/sources").json()}
    assert by["a.csv"]["changed_since_import"] is False and by["b.csv"]["changed_since_import"] is True
    ov = api.get("/api/v1/overview").json()
    item = next(p for p in ov["problems"] if p["kind"] == "changed")["items"][0]
    assert item["id"] == by["b.csv"]["id"]  # the overview and Folders agree on which file


def test_a_file_written_in_the_second_it_was_imported_is_changed_only_when_its_content_is(home, tmp_path):
    """The import time is kept to the second; the file's time is not. So the content decides: a file imported right
    after it was written is not changed, and one saved again within that second with other content is."""
    d = tmp_path / "d"
    d.mkdir()
    (d / "a.csv").write_text("x\n1\n")
    cat = Catalog(home)
    cat.add_folder(d)
    cat.import_folder(d)
    src = cat.sources()[0]
    cat.close()
    stamp = datetime.fromisoformat(src["last_import"]).timestamp()
    api = TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)
    flag = lambda: api.get("/api/v1/sources").json()[0]["changed_since_import"]  # noqa: E731
    os.utime(d / "a.csv", (stamp + 0.9, stamp + 0.9))
    assert flag() is False
    os.utime(d / "a.csv", (stamp + 2, stamp + 2))
    assert flag() is False  # the same content, saved again
    (d / "a.csv").write_text("x\n2\n")
    os.utime(d / "a.csv", (stamp + 0.5, stamp + 0.5))  # other content within the same second
    assert flag() is True


def test_a_callback_that_arrives_as_the_attempt_is_replaced_is_never_exchanged(cloud, store, cred_dir, monkeypatch):  # noqa: F811
    """The listener got its code, then the attempt was replaced: the code must not be traded for tokens."""
    from resink_catalog.cloud.signin import LoginError, login

    real = CallbackListener.wait
    stop = threading.Event()

    def wait_then_replaced(self, state, timeout, stop_event=None):
        code = real(self, state, timeout, stop_event)
        stop.set()  # a newer sign-in started right after the callback came in
        return code

    monkeypatch.setattr(CallbackListener, "wait", wait_then_replaced)
    with pytest.raises(LoginError, match="replaced by a newer attempt"):
        login(
            ACCOUNTS,
            PUSH,
            store=store,
            transport=cloud.transport(),
            open_browser=browser(cloud),
            out=lambda s: None,
            stop=stop,
        )
    assert cloud.calls("POST", "/v1/device/token") == [] and store.get("access_token") is None
