"""Sign in and push from the web UI, against the fake cloud (no network): the CLI's flows run by the local server."""

import json
import time

import pytest
from fake_cloud import ACCOUNTS, PUSH, browser
from fastapi.testclient import TestClient
from push_helpers import rows

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.cloud import ui as cloud_ui

H = {"Authorization": "Bearer t0k"}


@pytest.fixture
def web(home, cloud, store, cred_dir, invited, monkeypatch):
    monkeypatch.setenv("RESINK_ACCOUNTS_URL", ACCOUNTS)
    monkeypatch.setenv("RESINK_PUSH_URL", PUSH)
    monkeypatch.setattr(cloud_ui, "CLOUD_TRANSPORT", cloud.transport())
    monkeypatch.setattr(cloud_ui, "STORE", store)
    cat = Catalog(home)
    cat.write_table("shop.orders", rows(30))
    app = create_app("t0k", home)
    client = TestClient(app, base_url="http://127.0.0.1:8765", headers=H)
    client.cat = cat
    return client


def wait(fn, what, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def sign_in(web, cloud):
    r = web.post("/api/v1/cloud/login").json()
    assert r["state"] == "waiting" and r["url"].startswith(ACCOUNTS)
    browser(cloud)(r["url"])  # the user finishes in the browser tab
    return wait(lambda: (s := web.get("/api/v1/cloud").json())["signed_in"] and s, "sign-in")


def job(web, table="shop.orders", states=("done", "error", "needs_confirmation")):
    return wait(
        lambda: (j := web.get(f"/api/v1/tables/{table}/push").json()["job"]) and j["state"] in states and j, "the push"
    )


def test_signed_out_by_default_and_a_push_is_refused_with_the_reason(web):
    s = web.get("/api/v1/cloud").json()
    assert s["signed_in"] is False and "not signed in" in s["reason"]
    r = web.post("/api/v1/tables/shop.orders/push")
    assert r.status_code == 400 and "not signed in" in r.json()["detail"]
    assert web.get("/api/v1/tables/shop.orders/push").json()["targets"] == []


def test_sign_in_through_the_page_uses_the_cli_flow_and_keeps_tokens_off_the_page(web, cloud, store, cred_dir):
    s = sign_in(web, cloud)
    assert s["device_id"] == "dev_1" and s["target_workspace_id"] == "ws_main"
    assert [w["id"] for w in s["workspaces"]][0] == "ws_main"
    assert store.get("access_token") in cloud.access  # the tokens are where the CLI keeps them
    assert (cred_dir / "device.json").exists()
    seen = json.dumps(s) + json.dumps(web.get("/api/v1/cloud").json())
    assert store.get("access_token") not in seen and store.get("refresh_token") not in seen


def test_a_refused_sign_in_shows_why(web, cloud):
    r = web.post("/api/v1/cloud/login").json()
    browser(cloud, error="access_denied")(r["url"])
    s = wait(lambda: (x := web.get("/api/v1/cloud").json())["login"]["state"] == "error" and x, "the refusal")
    assert "access_denied" in " ".join(s["login"]["error"]) and s["signed_in"] is False


def test_push_shows_progress_then_the_pushed_state_and_then_an_earlier_version(web, cloud):
    sign_in(web, cloud)
    assert web.post("/api/v1/tables/shop.orders/push").json()["state"] in ("running", "done")
    j = job(web)
    assert j["state"] == "done" and j["error"] is None
    p = j["progress"]
    assert p["snapshots"] == 1 and p["files_uploaded"] >= 1 and p["bytes_uploaded"] > 0 and p["cloud_name"]
    st = web.get("/api/v1/tables/shop.orders/push").json()
    (t,) = st["targets"]
    assert t["up_to_date"] is True and t["earlier"] is False
    assert t["last_pushed_snapshot_id"] == st["current_snapshot_id"]
    assert isinstance(st["current_snapshot_id"], str)
    web.cat.write_table("shop.orders", rows(5, start=100), mode="append")  # new local snapshot
    t = web.get("/api/v1/tables/shop.orders/push").json()["targets"][0]
    assert t["up_to_date"] is False and t["earlier"] is True  # the cloud has an earlier version
    web.post("/api/v1/tables/shop.orders/push")
    wait(lambda: web.get("/api/v1/tables/shop.orders/push").json()["targets"][0]["up_to_date"], "catching up")


def test_a_push_over_the_included_storage_waits_for_the_price_answer(web, cloud):
    cloud.over_included = True
    sign_in(web, cloud)
    web.post("/api/v1/tables/shop.orders/push")
    j = job(web, states=("needs_confirmation", "done", "error"))
    assert j["state"] == "needs_confirmation"
    assert j["admission"]["estimated_extra_monthly_cost"] == {"amount": "0.02", "currency": "USD"}
    assert j["admission"]["over_included_bytes"] > 0
    assert web.get("/api/v1/tables/shop.orders/push").json()["targets"] == []  # nothing sent yet
    web.post("/api/v1/tables/shop.orders/push/confirm", json={"accept": True})
    j = job(web, states=("done", "error"))
    assert j["state"] == "done" and j["progress"]["snapshots"] == 1


def test_declining_the_price_sends_nothing_and_says_so(web, cloud):
    cloud.over_included = True
    sign_in(web, cloud)
    web.post("/api/v1/tables/shop.orders/push")
    job(web)
    web.post("/api/v1/tables/shop.orders/push/confirm", json={"accept": False})
    j = job(web, states=("done", "error"))
    assert j["state"] == "error" and j["error"]
    assert web.get("/api/v1/tables/shop.orders/push").json()["targets"] == []


def test_answering_when_nothing_waits_is_refused(web, cloud):
    sign_in(web, cloud)
    assert web.post("/api/v1/tables/shop.orders/push/confirm", json={"accept": True}).status_code == 400


def test_a_failed_push_shows_the_clouds_reason(web, cloud):
    sign_in(web, cloud)
    web.post("/api/v1/tables/shop.orders/push", json={"workspace": "ws_nope"})
    j = job(web)
    assert j["state"] == "error" and j["error"]


def test_only_one_push_of_a_table_at_a_time(web, cloud):
    cloud.over_included = True
    sign_in(web, cloud)
    web.post("/api/v1/tables/shop.orders/push")
    job(web)
    r = web.post("/api/v1/tables/shop.orders/push")
    assert r.status_code == 400 and "already running" in r.json()["detail"]
    web.post("/api/v1/tables/shop.orders/push/confirm", json={"accept": False})
    job(web, states=("error", "done"))


def test_sign_out_revokes_the_device_and_deletes_the_tokens(web, cloud, store):
    sign_in(web, cloud)
    assert web.post("/api/v1/cloud/logout").json() == {"signed_out": True}
    s = web.get("/api/v1/cloud").json()
    assert s["signed_in"] is False
    assert store.get("access_token") is None and store.get("refresh_token") is None
    assert cloud.calls("POST", "/v1/device/revoke")  # the device was revoked at accounts
    assert web.post("/api/v1/tables/shop.orders/push").status_code == 400


def test_sign_in_and_push_need_the_page_token(web):
    bare = TestClient(web.app, base_url="http://127.0.0.1:8765")
    for method, path in (
        ("get", "/api/v1/cloud"),
        ("post", "/api/v1/cloud/login"),
        ("post", "/api/v1/tables/shop.orders/push"),
    ):
        assert getattr(bare, method)(path).status_code == 401


def test_a_table_that_does_not_exist_is_404(web):
    assert web.get("/api/v1/tables/no.such/push").status_code == 404
