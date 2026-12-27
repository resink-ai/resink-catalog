"""What the app says after Send is true. Sent when the cloud answered "committed". Not known when the commit was
asked for and no clear answer came. Not sent, with the reason, before the commit or when the service itself said no.
Check again settles a commit that never arrived. Cancel ends a wait between retries before the commit, never after.
No Python exception name or local path is shown."""

import gc
import re
import time
from pathlib import Path

import httpx2
import pytest
import test_cloud_send
from fake_cloud import problem
from push_helpers import Sleeps, rows
from test_cloud_send import T, done, no_table_byte, send, wait

from resink_catalog.cloud import push as push_mod
from resink_catalog.cloud import ui as cloud_ui
from resink_catalog.cloud.push import Pusher

web = test_cloud_send.web  # the fixture: the app, signed in to the fake cloud
ENGINE = re.compile(r"Error\b|Exception\b|Traceback|/tmp/|/home/")
UNKNOWN = "We do not know yet whether the cloud saved shop.orders. Check again before you send."


def through(monkeypatch, cloud, change, sleeps=None):
    """The app's cloud passes every request to the fake, then lets `change` replace the answer (or raise)."""
    inner = cloud.transport()
    monkeypatch.setattr(cloud_ui, "CLOUD_TRANSPORT", httpx2.MockTransport(lambda req: change(req, inner)))
    t = sleeps if sleeps is not None else Sleeps()  # the client's retries, on a clock that moves only when it waits
    monkeypatch.setattr(cloud_ui, "Pusher", lambda *a, **kw: Pusher(*a, sleep=t.append, clock=t.clock, **kw))


def test_an_answer_to_the_commit_that_cannot_be_read_is_not_known(web, cloud, monkeypatch):
    cloud.check_fault_responses = False

    def garbled(req, inner):
        resp = inner.handle_request(req)
        if req.method == "POST" and req.url.path.endswith("/commit"):
            return httpx2.Response(202, content=b"{not json", headers={"Content-Type": "application/json"})
        return resp

    through(monkeypatch, cloud, garbled)
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "unknown" and item["reason"] == UNKNOWN


def test_an_error_here_before_the_commit_is_not_sent_in_plain_words(web, cloud, monkeypatch, caplog):
    def broken(self, *a, **kw):
        raise OSError(f"[Errno 5] Input/output error: '{web.cat.home}/warehouse/x.parquet'")

    monkeypatch.setattr(push_mod.Pusher, "_upload", broken)
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent"
    assert item["reason"] == (
        "Not sent: something went wrong on this computer while sending shop.orders. Send again. "
        "Nothing changed in the cloud."
    )
    assert not ENGINE.search(item["reason"])
    assert "Input/output error" in caplog.text  # the detail is in the log


def test_a_failure_after_the_cloud_saved_leaves_it_sent_and_the_next_one_goes_on(web, cloud, monkeypatch):
    real = cloud_ui.receipt

    def no_receipt(pusher, item, rev):
        if pusher is not None:
            raise RuntimeError("receipt broke")
        return real(pusher, item, rev)

    monkeypatch.setattr(cloud_ui, "receipt", no_receipt)
    send(web, (T, "shop.items"))
    j = done(web)
    assert [i["state"] for i in j["items"]] == ["sent", "sent"]
    assert j["items"][0]["receipt"]["cloud_table"] == "shop__orders"  # what is known, without the cloud's figures
    assert j["summary"]["kind"] == "sent"


def test_a_refusal_at_the_commit_is_not_sent_with_its_reason(web, cloud):
    cloud.faults.append(("POST", r"/commit$", problem(423, "workspace_paused", "Workspace paused", "admin")))
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent"
    assert item["reason"] == (
        "Not sent: the workspace Main is paused. Ask an owner of the organisation. Nothing changed in the cloud."
    )
    assert cloud.sessions["push_1"].state == "aborted" and no_table_byte(cloud)


def test_the_services_own_503_twice_at_the_commit_is_not_sent(web, cloud, monkeypatch):
    for _ in range(30):  # the first answer, its wait, then every retry within the 5 minutes
        cloud.faults.append(("POST", r"/commit$", problem(503, "unavailable", "Unavailable", "", reason="maintenance")))
    through(monkeypatch, cloud, lambda req, inner: inner.handle_request(req))
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent" and item["reason"].startswith("Not sent: the cloud is in maintenance right now.")
    assert cloud.sessions["push_1"].state == "aborted"


def test_a_session_that_ended_failed_is_not_sent_with_the_services_reason(web, cloud):
    cloud.commit_fails = {"type": "about:blank", "status": 423, "title": "Workspace paused", "code": "workspace_paused"}
    send(web)
    (item,) = done(web)["items"]
    assert item["state"] == "not_sent" and item["reason"].startswith("Not sent: the workspace Main is paused.")


def lost_after(cloud, monkeypatch, *, reach: bool):
    """The commit is asked for; its answer is lost (`reach`: the cloud got it) and the connection stays down."""
    down = []

    def change(req, inner):
        if down and down[0]:
            raise httpx2.ConnectError("no connection")
        if req.method == "POST" and req.url.path.endswith("/commit") and not down:
            down.append(True)
            if reach:
                inner.handle_request(req)
            raise httpx2.ReadError("connection reset")
        return inner.handle_request(req)

    through(monkeypatch, cloud, change)
    return down


def test_check_again_keeps_the_reason_of_a_session_that_failed(web, cloud, monkeypatch):
    down = lost_after(cloud, monkeypatch, reach=False)
    send(web)
    assert done(web)["items"][0]["state"] == "unknown"
    s = cloud.sessions["push_1"]
    s.state, s.error = "failed", {"type": "about:blank", "status": 423, "title": "Paused", "code": "workspace_paused"}
    down[0] = False
    (item,) = web.post("/api/v1/cloud/send/check").json()["items"]
    assert item["state"] == "not_sent"
    assert item["reason"] == (
        "Not sent: the workspace Main is paused. Ask an owner of the organisation. Nothing changed in the cloud."
    )


def test_check_again_for_a_commit_that_never_arrived_aborts_and_says_not_sent(web, cloud, monkeypatch):
    down = lost_after(cloud, monkeypatch, reach=False)
    send(web)
    assert done(web)["items"][0]["state"] == "unknown"
    assert cloud.sessions["push_1"].state == "open"
    down[0] = False
    j = web.post("/api/v1/cloud/send/check").json()
    (item,) = j["items"]
    assert item["state"] == "not_sent"
    assert item["reason"] == "Not sent: the cloud did not save shop.orders. Nothing changed in the cloud."
    assert cloud.sessions["push_1"].state == "aborted" and no_table_byte(cloud)


def test_check_again_while_the_cloud_saves_stays_not_known(web, cloud, monkeypatch):
    down = lost_after(cloud, monkeypatch, reach=True)
    send(web)
    assert done(web)["items"][0]["state"] == "unknown"
    cloud.sessions["push_1"].polls_left = 99  # still committing
    down[0] = False
    (item,) = web.post("/api/v1/cloud/send/check").json()["items"]
    assert item["state"] == "unknown" and item["reason"] == UNKNOWN


def test_check_again_when_the_session_ends_while_aborting_reads_its_state(web, cloud, monkeypatch):
    down = lost_after(cloud, monkeypatch, reach=False)
    send(web)
    assert done(web)["items"][0]["state"] == "unknown"
    s = cloud.sessions["push_1"]
    real = cloud._route

    def committed_meanwhile(req):  # the commit got through after all: the abort comes too late
        if req.method == "DELETE" and s.state == "open":
            s.state, s.result = "committed", {"cloud_table_id": "cid", "snapshots": []}
        return real(req)

    cloud._route = committed_meanwhile
    down[0] = False
    (item,) = web.post("/api/v1/cloud/send/check").json()["items"]
    assert item["state"] == "sent"


def test_cancel_ends_a_wait_between_retries_before_the_commit(web, cloud):
    cloud.faults.append(("PATCH", r"/files/", problem(503, "unavailable", "Unavailable", "", retry_after=30)))
    send(web)
    wait(lambda: cloud.calls("PATCH"), "the refused file part")
    time.sleep(0.2)  # the client is in its 30 seconds' wait now
    start = time.monotonic()
    web.post("/api/v1/cloud/send/cancel")
    j = done(web)
    assert time.monotonic() - start < 5  # not the 30 seconds the cloud asked to wait
    assert j["items"][0]["state"] == "cancelled" and cloud.sessions["push_1"].state == "aborted"


class CancelInTheWait(Sleeps):
    def __init__(self, web):
        super().__init__()
        self.web = web

    def append(self, seconds):
        self.web.app.state.cloud_jobs()["send"].cancel.set()  # Cancel pressed during the wait
        super().append(seconds)


def test_cancel_does_not_end_the_wait_after_the_commit_was_asked_for(web, cloud, monkeypatch):
    cloud.faults.append(("POST", r"/commit$", problem(503, "unavailable", "Unavailable", "", reason="maintenance")))
    sleeps = CancelInTheWait(web)
    through(monkeypatch, cloud, lambda req, inner: inner.handle_request(req), sleeps)
    send(web)
    (item,) = done(web)["items"]
    assert sleeps and item["state"] == "sent" and item["too_late"] is True


def open_files(path):
    """The descriptors this process has open on `path` (Linux: /proc/self/fd)."""
    import os

    fds = Path("/proc/self/fd")
    out = []
    for fd in fds.iterdir():
        try:
            if os.readlink(fd) == str(path):
                out.append(fd.name)
        except OSError:
            pass
    return out


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc to list open files")
def test_a_review_a_finished_send_and_check_again_keep_no_catalog_open(web, cloud, monkeypatch, home):
    """Windows cannot move catalog.db while anything has it open: a restore closes the app's catalog, and nothing the
    cloud screens keep (reviews for an hour, the last send with its plans) may hold it open after that."""
    send(web)
    assert done(web)["items"][0]["state"] == "sent"
    down = lost_after(cloud, monkeypatch, reach=True)
    web.cat.write_table(T, rows(5, 1000), mode="append")
    send(web)
    assert done(web)["items"][0]["state"] == "unknown"
    down[0] = False
    assert web.post("/api/v1/cloud/send/check").json()["items"][0]["state"] == "sent"
    assert web.post("/api/v1/cloud/review", json={"tables": [T, "shop.items"]}).json()["review_id"]
    web.cat.close()  # the test's own catalog
    web.app.state.restore._close_handles()  # what a restore does first
    gc.collect()  # what the restore does before the swap
    assert open_files(home / "catalog.db") == []


def test_a_restore_after_a_review_works_and_that_review_is_not_sent(web, cloud, tmp_path):
    rev = web.post("/api/v1/cloud/review", json={"tables": [T]}).json()
    dest = tmp_path / "backups"
    dest.mkdir()
    folder = web.post("/api/v1/backup", json={"path": str(dest)}).json()["folder"]
    web.cat.close()
    r = web.post("/api/v1/restore", json={"path": folder})
    assert r.status_code == 200, r.text
    r = web.post("/api/v1/cloud/send", json={"review_id": rev["review_id"]})  # made before the restore
    assert r.status_code == 400 and "Review again" in r.text
    assert cloud.calls("POST", r"/pushes$") == []
    again = web.post("/api/v1/cloud/review", json={"tables": [T]}).json()
    assert web.post("/api/v1/cloud/send", json={"review_id": again["review_id"]}).status_code == 200
    assert done(web)["items"][0]["state"] == "sent"
