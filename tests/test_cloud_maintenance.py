"""Maintenance (the nightly backup: the service refuses every write for one to two minutes, 503 with reason
maintenance and Retry-After 60). A data set sent during a normal backup goes through by waiting. When maintenance
lasts longer than the client waits, before or at the commit, the app says so in its own sentence. The abort after a
refusal is sent once, as best effort: it never keeps the person waiting, and an abort that never arrives changes
nothing in what the app says or in the next send."""

import httpx2
import test_cloud_send
import test_cloud_send_truth
from fake_cloud import problem
from push_helpers import Sleeps
from test_cloud_send import done, no_table_byte, send

web = test_cloud_send.web  # the fixture: the app, signed in to the fake cloud
through = test_cloud_send_truth.through
MAINTENANCE = (
    "Not sent: the cloud is in maintenance right now. Send again in a few minutes. Nothing changed in the cloud."
)


def maintenance():
    return problem(503, "unavailable", "unavailable", "in maintenance", reason="maintenance", retry_after=60)


def test_a_data_set_sent_during_a_normal_backup_goes_through_by_waiting(web, cloud, monkeypatch):
    cloud.maintenance = 2  # the first two writes meet the backup
    sleeps = Sleeps()
    through(monkeypatch, cloud, lambda req, inner: inner.handle_request(req), sleeps)
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "sent" and 60 in sleeps


def test_maintenance_longer_than_the_wait_before_the_commit_has_its_own_sentence(web, cloud, monkeypatch):
    cloud.maintenance = 10_000  # every write, for longer than the client waits
    through(monkeypatch, cloud, lambda req, inner: inner.handle_request(req))
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent" and item["reason"] == MAINTENANCE
    assert no_table_byte(cloud)


def test_maintenance_at_the_commit_has_its_own_sentence(web, cloud, monkeypatch):
    for _ in range(40):
        cloud.faults.append(("POST", r"/commit$", maintenance()))
    through(monkeypatch, cloud, lambda req, inner: inner.handle_request(req))
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent" and item["reason"] == MAINTENANCE
    assert no_table_byte(cloud)


def test_the_abort_after_a_refusal_is_sent_once_and_the_next_send_works(web, cloud, monkeypatch):
    cloud.faults.append(("POST", r"/commit$", problem(423, "workspace_paused", "Workspace paused", "admin")))
    for _ in range(40):  # the abort meets maintenance: it is not waited out
        cloud.faults.append(("DELETE", r"/pushes/", maintenance()))
    sleeps = Sleeps()
    through(monkeypatch, cloud, lambda req, inner: inner.handle_request(req), sleeps)
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent" and item["reason"].startswith("Not sent: the workspace Main is paused.")
    assert len(cloud.calls("DELETE")) == 1 and sum(sleeps) == 0  # once, and no wait for it
    assert cloud.sessions["push_1"].state == "open"  # the abort did not arrive: the session is still open
    cloud.faults.clear()
    send(web)  # the same data set again, while the old session is still open
    (item,) = done(web)["items"]
    assert item["state"] == "sent" and item["receipt"]["cloud_table"] == "shop__orders"


def test_an_abort_that_never_arrives_still_ends_not_sent(web, cloud, monkeypatch):
    cloud.faults.append(("POST", r"/commit$", problem(423, "workspace_paused", "Workspace paused", "admin")))
    sleeps = Sleeps()

    def no_abort(req, inner):
        if req.method == "DELETE":
            raise httpx2.ConnectError("no connection")
        return inner.handle_request(req)

    through(monkeypatch, cloud, no_abort, sleeps)
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent" and item["reason"].startswith("Not sent: the workspace Main is paused.")
    assert sum(sleeps) < 15  # tried for a few seconds at most, never the 5 minutes of a send


def test_the_command_line_says_the_same_for_maintenance():
    from resink_catalog.cloud.http import CloudError
    from resink_catalog.cloud.words import and_nothing_changed, refused

    e = CloudError("unavailable", {"title": "unavailable", "code": "unavailable", "reason": "maintenance"}, 503)
    assert and_nothing_changed(refused(e, where="cli")) == MAINTENANCE
