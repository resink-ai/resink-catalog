"""Send to cloud from the app: review, Send, progress, Cancel, results and the receipt, against the fake cloud.

For every refusal (denied, cancelled, expired, wrong role, over the limit) no byte reaches a cloud table, and the
data set here keeps its versions and rows."""

import re
import time

import httpx2
import pytest
from fake_cloud import browser, problem
from fastapi.testclient import TestClient
from push_helpers import rows

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.cloud import ui as cloud_ui

H = {"Authorization": "Bearer t0k"}
T = "shop.orders"


@pytest.fixture
def web(home, cloud, store, cred_dir, invited, monkeypatch):
    monkeypatch.setattr(cloud_ui, "CLOUD_TRANSPORT", cloud.transport())
    monkeypatch.setattr(cloud_ui, "STORE", store)
    cat = Catalog(home)
    cat.write_table(T, rows(300))
    cat.write_table("shop.items", rows(40))
    client = TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)
    client.cat = cat
    r = client.post("/api/v1/cloud/login").json()
    browser(cloud)(r["url"])
    wait(lambda: client.get("/api/v1/cloud").json().get("signed_in"), "sign-in")
    return client


def wait(fn, what, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if v := fn():
            return v
        time.sleep(0.03)
    raise AssertionError(f"timed out waiting for {what}")


def local(web, name=T):
    t = web.cat.iceberg.load_table(tuple(name.split(".")))
    return [s.snapshot_id for s in t.snapshots()], web.cat.query_json(f"SELECT count(*) FROM {name}")["rows"][0][0]


def send(web, tables=(T,), **review):
    rev = web.post("/api/v1/cloud/review", json={"tables": list(tables), **review}).json()
    assert "review_id" in rev, rev
    r = web.post("/api/v1/cloud/send", json={"review_id": rev["review_id"]})
    assert r.status_code == 200, r.text
    return rev


def done(web):
    return wait(lambda: (j := web.get("/api/v1/cloud/send").json()["job"]) and j["state"] == "done" and j, "the send")


def no_table_byte(cloud, ns="shop", name="orders"):
    t = cloud.table("ws_main", [ns], name)
    return t is None or not t.live


def test_the_review_shows_everything_before_send_and_sends_nothing(web, cloud):
    rev = web.post("/api/v1/cloud/review", json={"tables": [T, "shop.items"]}).json()
    assert [i["table"] for i in rev["items"]] == [T, "shop.items"]
    a = rev["items"][0]
    assert a["state"] == "send" and a["rows"] == 300 and a["size_bytes"] > 0 and a["cloud_name"] == "shop__orders"
    assert isinstance(a["version_id"], str) and a["version_ms"] > 0
    w = rev["words"]
    assert w["first"] == "Check what will be sent. Nothing is sent before you press Send."
    assert w["copy"] == "A copy goes to the cloud. Later changes are not sent unless you send again."
    assert w["destination"] == "To: organisation North Tea, workspace Main."
    assert re.fullmatch(r"This uses [\d.]+ KB\. Storage: 0 of 5 GB used\. Sent today: 0 of 1 GB\.", w["limits"])
    assert w["preview"] == "This is a preview. It can be offline at times. Do not send confidential data."
    assert w["free"] == "Free during the preview." and w["blocked"] == [] and rev["can_send"]
    assert cloud.calls("POST", r"/pushes$") == [] and cloud.patch_bytes == 0


def test_send_two_data_sets_lists_each_with_a_receipt(web, cloud):
    before = local(web)
    send(web, (T, "shop.items"))
    j = done(web)
    assert j["summary"] == {"kind": "sent", "text": "Sent: 2 data sets."}
    assert [i["state"] for i in j["items"]] == ["sent", "sent"]
    rc = j["items"][0]["receipt"]
    assert (
        rc["cloud_table"] == "shop__orders"
        and rc["workspace_name"] == "Main"
        and rc["organisation_name"] == "North Tea"
    )
    assert rc["rows"] == 300 and rc["size_bytes"] > 0 and rc["cloud_committed_at"] and rc["cloud_snapshot_id"] == "1"
    assert rc["query"] == "SELECT * FROM shop__orders LIMIT 100" and rc["query_page_url"] == "https://cloud.test/query"
    assert rc["version_id"] == str(before[0][-1])
    assert local(web) == before  # sending changes nothing here


def test_cancel_ends_the_transfer_and_nothing_changed_in_the_cloud(web, cloud):
    before = local(web)
    cloud.on_patch = lambda: web.app.state.cloud_jobs()["send"].cancel.set()
    send(web)
    j = done(web)
    assert j["summary"] == {"kind": "cancelled", "text": "Not sent. Nothing changed in the cloud."}
    assert j["items"][0]["state"] == "cancelled"
    assert cloud.sessions["push_1"].state == "aborted" and no_table_byte(cloud)
    assert local(web) == before


def test_cancel_after_the_cloud_started_saving_says_too_late_and_sent(web, cloud):
    cloud.on_commit = lambda: web.app.state.cloud_jobs()["send"].cancel.set()
    send(web)
    j = done(web)
    (item,) = j["items"]
    assert item["state"] == "sent" and item["too_late"] is True and j["summary"]["kind"] == "sent"


def test_cancel_during_the_first_of_two_does_not_send_the_second(web, cloud):
    cloud.on_patch = lambda: web.app.state.cloud_jobs()["send"].cancel.set()
    send(web, (T, "shop.items"))
    j = done(web)
    assert [i["state"] for i in j["items"]] == ["cancelled", "cancelled"]
    assert no_table_byte(cloud) and no_table_byte(cloud, name="items")


@pytest.mark.parametrize(
    "how, said",
    [
        ("denied", "Not sent: the cloud refused this computer. Sign in again under Settings."),
        (
            "wrong_role",
            "Not sent: your role in this organisation may not send data. Ask an owner of the organisation for that "
            "right.",
        ),
        (
            "expired",
            "Not sent: the cloud stopped waiting for this transfer. Send again; parts already sent are not sent twice.",
        ),
        ("over_storage", "Not sent. Your workspace is full (5 GB). To free space, write to contact@resink.ai."),
        ("over_today", "Not sent: this would go over today's sending limit (1 GB, 1 GB sent today). Try again after"),
        ("sign_in_expired", "Not sent: your sign-in has expired. Sign in again under Settings, then send again."),
    ],
)
def test_a_refused_send_puts_no_byte_in_a_cloud_table_and_changes_nothing_here(web, cloud, how, said):
    before = local(web)
    rev = web.post("/api/v1/cloud/review", json={"tables": [T]}).json()  # the review fits: the cloud refuses at Send
    if how == "denied":
        cloud.faults.append(("POST", r"/pushes$", problem(403, "forbidden", "Forbidden", "", reason="device_revoked")))
    elif how == "wrong_role":
        cloud.role = "viewer"
    elif how == "expired":
        cloud.expire_after_chunks = 1
    elif how == "over_storage":
        cloud.storage_used_before = cloud.storage_limit
    elif how == "over_today":
        cloud.received_today = 10**9 - 10
    elif how == "sign_in_expired":
        cloud.access.clear()
        for r in cloud.refresh.values():
            r["rotated"] = True
    assert web.post("/api/v1/cloud/send", json={"review_id": rev["review_id"]}).status_code == 200
    j = done(web)
    (item,) = j["items"]
    assert item["state"] == "not_sent" and item["reason"].startswith(said), item["reason"]
    assert item["reason"].endswith("Nothing changed in the cloud.")
    assert j["summary"] == {"kind": "not_sent", "text": "Not sent."}
    assert no_table_byte(cloud)
    if how not in ("expired",):
        assert cloud.patch_bytes == 0  # refused before any file byte was sent
    assert not re.search(r"price|cost|pay|credit|billing|snapshot|\bpush", item["reason"], re.I)
    assert local(web) == before


def test_partly_sent_is_never_success_and_names_which(web, cloud):
    cloud.faults.append(("POST", r"/pushes$", problem(403, "forbidden", "Forbidden", "", reason="role")))
    send(web, (T, "shop.items"))
    j = done(web)
    assert j["summary"] == {
        "kind": "partly",
        "text": "Partly sent: 1 of 2 data sets. Sent: shop.items. Not sent: shop.orders.",
    }
    assert [i["state"] for i in j["items"]] == ["not_sent", "sent"]


def test_a_conflict_in_the_cloud_is_shown_in_the_review_and_never_overwritten(web, cloud):
    from fake_cloud import CloudTable

    cloud.tables[("ws_main", "shop__orders")] = CloudTable("cid", "00000000-0000-0000-0000-000000000000", False)
    rev = web.post("/api/v1/cloud/review", json={"tables": [T]}).json()
    (item,) = rev["items"]
    assert item["state"] == "refused" and item["reason"] == (
        "The cloud already has a different data set named shop__orders. Choose another name for shop.orders."
    )
    assert item["suggest"] == "shop__orders_2"
    assert not rev["can_send"]
    assert web.post("/api/v1/cloud/send", json={"review_id": rev["review_id"]}).status_code == 400
    renamed = web.post("/api/v1/cloud/review", json={"tables": [T], "targets": {T: "shop.orders2"}}).json()
    assert renamed["items"][0]["state"] == "send" and renamed["items"][0]["cloud_name"] == "shop__orders2"
    assert cloud.tables[("ws_main", "shop__orders")].live == set()


def test_a_broken_connection_while_the_cloud_saves_is_not_known_until_checked(web, cloud, monkeypatch):
    inner = cloud.transport()
    down = []

    def down_after_commit(req):  # the commit reaches the cloud, then the connection stays down
        if down and down[0]:
            raise httpx2.ConnectError("no connection")
        resp = inner.handle_request(req)
        if req.method == "POST" and req.url.path.endswith("/commit") and not down:
            down.append(True)
            raise httpx2.ReadError("connection reset")
        return resp

    monkeypatch.setattr(cloud_ui, "CLOUD_TRANSPORT", httpx2.MockTransport(down_after_commit))
    from push_helpers import Sleeps

    from resink_catalog.cloud.push import Pusher

    t = Sleeps()  # the client's 5 minutes of retries, on a clock that moves only when it waits
    monkeypatch.setattr(cloud_ui, "Pusher", lambda *a, **kw: Pusher(*a, sleep=t.append, clock=t.clock, **kw))
    send(web)
    j = done(web)
    (item,) = j["items"]
    assert item["state"] == "unknown"
    assert item["reason"] == "We do not know yet whether the cloud saved shop.orders. Check again before you send."
    assert j["summary"] == {"kind": "unknown", "text": "Not known yet."}
    down[0] = False  # the connection is back
    j = web.post("/api/v1/cloud/send/check").json()
    assert j["items"][0]["state"] == "sent" and j["items"][0]["receipt"]["cloud_table"] == "shop__orders"
    assert j["summary"]["kind"] == "sent"


def test_a_write_while_sending_from_the_app_does_not_change_what_is_sent(web, cloud):
    rev = web.post("/api/v1/cloud/review", json={"tables": [T]}).json()
    web.cat.write_table(T, rows(5, 1000), mode="append")  # after the review, before Send
    cloud.on_patch = lambda: cloud.__dict__.setdefault("wrote", web.cat.write_table(T, rows(5, 2000), mode="append"))
    web.post("/api/v1/cloud/send", json={"review_id": rev["review_id"]})
    j = done(web)
    rc = j["items"][0]["receipt"]
    assert rc["version_id"] == rev["items"][0]["version_id"] and rc["rows"] == 300  # what the review showed


def test_the_data_set_page_says_where_its_copy_stands(web, cloud):
    st = web.get(f"/api/v1/tables/{T}/push").json()
    assert st["targets"] == []
    send(web)
    done(web)
    (t,) = web.get(f"/api/v1/tables/{T}/push").json()["targets"]
    assert t["up_to_date"] and t["cloud_name"] == "shop__orders" and t["workspace_name"] == "Main" and t["rows"] == 300
    web.cat.write_table(T, rows(5, 1000), mode="append")
    (t,) = web.get(f"/api/v1/tables/{T}/push").json()["targets"]
    assert t["earlier"] and not t["up_to_date"]


def test_settings_reads_the_organisation_from_the_limits_call_and_says_nothing_when_it_cannot(web, cloud):
    assert web.get("/api/v1/cloud/about").json() == {"organisation_name": "North Tea", "workspace_name": "Main"}
    cloud.limits_path = False  # an older service
    assert web.get("/api/v1/cloud/about").json() == {"organisation_name": None, "workspace_name": None}
    cloud.limits_path = True
    cloud.faults.append(("GET", r"/limits", problem(503, "unavailable", "Unavailable")))
    assert web.get("/api/v1/cloud/about").json() == {"organisation_name": None, "workspace_name": None}
    assert len(cloud.calls("GET", r"/limits")) == 3  # asked once each time, never retried


def test_short_of_disk_space_in_the_app_is_not_sent_never_not_known(web, cloud):
    before = local(web)
    cloud.disk_full = True
    send(web)
    j = done(web)
    (item,) = j["items"]
    assert item["state"] == "not_sent" and j["summary"]["kind"] == "not_sent"
    assert item["reason"].startswith("Not sent: the cloud is short of disk space right now")
    assert item["reason"].count("Nothing changed in the cloud.") == 1  # said once
    assert cloud.patch_bytes == 0 and no_table_byte(cloud) and local(web) == before
