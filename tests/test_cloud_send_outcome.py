"""What the command line says after Send is true: Sent when the cloud answered "committed" (even if our own note in
catalog.db cannot be written: it is a cache), "not known yet" when the commit was asked for and no clear answer came,
and Not sent, with the reason, only before the commit or when the service itself said no. No Python exception name
or local path is shown; the detail goes to the log. The review records the version the cloud has."""

import logging
import re
import sqlite3

import httpx2
import pytest
from fake_cloud import problem
from push_helpers import make_pusher, rows

from resink_catalog.cli import main
from resink_catalog.cloud import push as push_mod
from resink_catalog.cloud.push import push_state
from resink_catalog.cloud.review import review

T = "shop.orders"
UNKNOWN = (
    "We do not know yet whether the cloud saved shop.orders. Run the same command again to check; it sends nothing if "
    "the cloud has it."
)
ENGINE = re.compile(r"Error\b|Exception\b|Traceback|/tmp/|/home/|\\\\")


@pytest.fixture
def cli(cloud, device, catalog, monkeypatch, invited, home):
    def run(*argv, transport=None):
        monkeypatch.setattr("resink_catalog.cli.CLOUD_TRANSPORT", transport or cloud.transport())
        monkeypatch.setattr("resink_catalog.cloud.signin._open_store", lambda: device.store)
        catalog.close()
        return main(["push", *argv, "--home", str(home)])

    return run


def wrap(cloud, change):
    """A transport that passes every request to the fake cloud, then lets `change` replace the answer."""
    inner = cloud.transport()
    return httpx2.MockTransport(lambda req: change(req, inner.handle_request(req)))


def not_json(status=202):
    return httpx2.Response(status, content=b"{not json", headers={"Content-Type": "application/json"})


def test_a_locked_catalog_after_the_cloud_saved_is_still_sent(cloud, catalog, cli, capsys, monkeypatch, caplog):
    catalog.write_table(T, rows(30))
    real = push_mod.record_push_state

    def locked(cat, table, ws, target, last, cloud_id, **kw):
        if last is not None and cloud.table("ws_main", ["shop"], "orders"):  # after the cloud committed
            raise sqlite3.OperationalError("database is locked")
        return real(cat, table, ws, target, last, cloud_id, **kw)

    monkeypatch.setattr(push_mod, "record_push_state", locked)
    with caplog.at_level(logging.WARNING):
        assert cli(T, "--yes") == 0
    out = capsys.readouterr().out
    assert "Sent shop.orders to workspace Main" in out and out.rstrip().endswith("Sent.")
    assert cloud.table("ws_main", ["shop"], "orders").live
    assert "database is locked" in caplog.text  # the detail is in the log, not on the screen
    assert "locked" not in out


def test_an_answer_to_the_commit_that_is_not_json_is_not_known(cloud, catalog, cli, capsys):
    catalog.write_table(T, rows(30))
    cloud.check_fault_responses = False

    def garbled(req, resp):
        if req.method == "POST" and req.url.path.endswith("/commit"):
            return not_json()
        return resp

    assert cli(T, "--yes", transport=wrap(cloud, garbled)) == 1
    out = capsys.readouterr().out
    assert UNKNOWN in out and "Not sent" not in out.split("Sending")[-1]
    assert not ENGINE.search(out), out


def not_known_first(cloud, catalog, cli, capsys, lose):
    """A first send whose commit gets no answer that can be read (`lose` decides whether the cloud got it): not known."""
    catalog.write_table(T, rows(30))
    cloud.check_fault_responses = False

    def answer(req, resp):
        if req.method == "POST" and req.url.path.endswith("/commit"):
            return not_json()
        return resp

    def lost(req):
        if req.method == "POST" and req.url.path.endswith("/commit"):
            return not_json()  # never passed on: the cloud did not get the commit
        return cloud.transport().handle_request(req)

    transport = httpx2.MockTransport(lost) if lose else wrap(cloud, answer)
    assert cli(T, "--yes", transport=transport) == 1
    assert UNKNOWN in capsys.readouterr().out
    return len(cloud.calls("PATCH"))


def test_the_same_command_again_after_not_known_when_the_cloud_saved_sends_nothing(cloud, catalog, cli, capsys):
    uploads = not_known_first(cloud, catalog, cli, capsys, lose=False)
    assert cli(T, "--yes") == 0
    out = capsys.readouterr().out
    assert "shop.orders · " in out and "Already in the cloud: nothing to send." in out
    assert len(cloud.calls("PATCH")) == uploads and len(cloud.calls("POST", r"/pushes$")) == 1


def test_the_same_command_again_while_the_cloud_still_saves_waits_and_sends_nothing(
    cloud, catalog, cli, capsys, monkeypatch
):
    uploads = not_known_first(cloud, catalog, cli, capsys, lose=False)
    cloud.sessions["push_1"].polls_left = 3  # still committing
    monkeypatch.setattr(push_mod, "POLL_SECONDS", 0)

    def saving(req, resp):  # push protocol: while committing, table-state reports the last committed version
        if req.url.path.endswith("/table-state") and cloud.sessions["push_1"].state == "committing":
            return httpx2.Response(200, json={"exists": False, "push_managed": False})
        return resp

    assert cli(T, "--yes", transport=wrap(cloud, saving)) == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith("Sent.")
    assert len(cloud.calls("PATCH")) == uploads and len(cloud.sessions) == 1  # the same session, no file again
    assert (
        cloud.sessions["push_1"].state == "committed" and len(cloud.table("ws_main", ["shop"], "orders").snapshots) == 1
    )


def test_the_same_command_again_when_the_commit_never_arrived_sends_the_version(cloud, catalog, cli, capsys):
    not_known_first(cloud, catalog, cli, capsys, lose=True)
    assert cloud.table("ws_main", ["shop"], "orders") is None
    assert cli(T, "--yes") == 0
    assert capsys.readouterr().out.rstrip().endswith("Sent.")
    assert len(cloud.table("ws_main", ["shop"], "orders").snapshots) == 1


def test_an_unexpected_failure_before_the_commit_is_not_sent_in_plain_words(cloud, catalog, cli, capsys, monkeypatch):
    catalog.write_table(T, rows(30))

    def broken(self, *a, **kw):
        raise OSError(f"[Errno 5] Input/output error: '{catalog.home}/warehouse/x.parquet'")

    monkeypatch.setattr(push_mod.Pusher, "_upload", broken)
    assert cli(T, "--yes") == 1
    out = capsys.readouterr().out
    assert "Not sent: something went wrong on this computer while sending shop.orders. Send again." in out
    assert "Nothing changed in the cloud." in out
    assert not ENGINE.search(out), out
    assert not cloud.table("ws_main", ["shop"], "orders")


def test_a_receipt_that_fails_leaves_the_data_set_sent_and_the_next_one_goes_on(cloud, catalog, cli, capsys):
    catalog.write_table("shop.orders", rows(30))
    catalog.write_table("shop.items", rows(30))
    cloud.check_fault_responses = False
    states = []

    def garbled_after_send(req, resp):  # the receipt's table-state, after the first commit, is not readable
        if req.method == "GET" and req.url.path.endswith("/table-state"):
            states.append(1)
            if cloud.table("ws_main", ["shop"], "orders") and len(states) == 3:
                return not_json(200)
        return resp

    assert cli("shop.orders", "shop.items", "--yes", transport=wrap(cloud, garbled_after_send)) == 0
    out = capsys.readouterr().out
    assert "Sent shop.orders to workspace Main" in out and "Sent shop.items to workspace Main" in out
    assert out.rstrip().endswith("Sent: 2 data sets.")
    assert not ENGINE.search(out), out


@pytest.mark.parametrize(
    "answer, said",
    [
        (
            problem(423, "workspace_paused", "Workspace paused", "paused for admin", pause_reason="admin"),
            "Not sent: the workspace Main is paused. Ask an owner of the organisation.",
        ),
        (
            problem(403, "forbidden", "Forbidden", "", reason="device_revoked"),
            "Not sent: the cloud refused this computer. Sign in again with: resink-catalog login.",
        ),
    ],
)
def test_a_refusal_at_the_commit_is_not_sent_with_its_reason_and_the_session_is_aborted(
    cloud, catalog, cli, capsys, answer, said
):
    catalog.write_table(T, rows(30))
    cloud.faults.append(("POST", r"/commit$", answer))
    assert cli(T, "--yes") == 1
    out = capsys.readouterr().out
    assert f"{said} Nothing changed in the cloud." in out
    assert "We do not know yet" not in out
    assert cloud.sessions["push_1"].state == "aborted"  # the cloud keeps nothing of it
    assert not cloud.table("ws_main", ["shop"], "orders")


def test_a_session_that_ends_failed_at_the_commit_is_not_sent_with_the_services_reason(cloud, catalog, cli, capsys):
    catalog.write_table(T, rows(30))
    cloud.commit_fails = {"type": "about:blank", "status": 423, "title": "Workspace paused", "code": "workspace_paused"}
    assert cli(T, "--yes") == 1
    out = capsys.readouterr().out
    assert (
        "Not sent: the workspace Main is paused. Ask an owner of the organisation. Nothing changed in the cloud." in out
    )
    assert "We do not know yet" not in out


def test_a_session_that_failed_after_saving_part_never_says_nothing_changed(cloud, catalog, device):
    catalog.write_table(T, rows(30))
    cloud.commit_fails = {"type": "about:blank", "status": 423, "title": "Workspace paused", "code": "workspace_paused"}
    pusher = make_pusher(catalog, device, cloud)
    rev = review(pusher, [T])
    item = rev.items[0]

    real_view = cloud._view

    def with_part(s):
        v = real_view(s)
        if s.state == "failed":
            v["committed_through"] = item.version_id
        return v

    cloud._view = with_part
    with pytest.raises(Exception) as e:
        pusher.send(item.plan)
    from resink_catalog.cloud.review import send_outcome

    state, said = send_outcome(item.plan.report, e.value, where="cli", workspace="Main", local=T, cloud="shop__orders")
    assert state == "not_sent"
    assert "Nothing changed in the cloud" not in said and "saved part of shop.orders" in said


def test_a_gateway_answer_twice_at_the_commit_stays_not_known(cloud, catalog, device):
    """A page that is not the service's says nothing about the commit: not known, never Not sent."""
    catalog.write_table(T, rows(30))
    pusher = make_pusher(catalog, device, cloud)
    rev = review(pusher, [T])
    cloud.check_fault_responses = False
    page = httpx2.Response(524, content=b"<html>524</html>", headers={"Content-Type": "text/html"})
    for _ in range(40):
        cloud.faults.append(("POST", r"/commit$", page))
    item = rev.items[0]
    with pytest.raises(Exception) as e:
        pusher.send(item.plan)
    from resink_catalog.cloud.review import send_outcome

    assert send_outcome(item.plan.report, e.value, where="cli", local=T)[0] == "unknown"


def test_the_review_records_the_version_the_cloud_has(cloud, catalog, device):
    """After an app restart the review is the way back: the data set page then says where its copy stands."""
    catalog.write_table(T, rows(30))
    pusher = make_pusher(catalog, device, cloud)
    rev = review(pusher, [T])
    pusher.send(rev.items[0].plan)
    sent = rev.items[0].version_id
    with sqlite3.connect(catalog.db_path) as conn:
        conn.execute("DELETE FROM push_state")  # what this computer knew is lost (a commit whose answer was lost)
    assert push_state(catalog, T) == []
    assert review(pusher, [T]).items[0].state == "same"
    (row,) = push_state(catalog, T)
    assert row["last_pushed_snapshot_id"] == sent and row["pushed_at"].startswith("2026-12-25T10:05")
    catalog.write_table(T, rows(5, 1000), mode="append")
    assert review(pusher, [T]).items[0].state == "send"
    (again,) = push_state(catalog, T)
    assert again == row  # the cloud's earlier version is recorded; "last sent at" does not move for it


def test_the_command_line_review_says_yes_when_it_asks_and_nothing_of_it_with_yes(cloud, catalog, cli, capsys):
    catalog.write_table(T, rows(30))
    assert cli(T) == 1  # not a terminal: it asks nobody and sends nothing
    assert capsys.readouterr().out.startswith("Check what will be sent. Nothing is sent before you say yes.\n\n")
    assert not cloud.calls("POST", r"/pushes$")
    assert cli(T, "--yes") == 0
    out = capsys.readouterr().out
    assert out.startswith("Check what will be sent.\n\n") and "press Send" not in out
