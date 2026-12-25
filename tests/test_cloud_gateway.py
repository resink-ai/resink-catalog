"""Cloudflare stands in front of the service in the preview. Its answers are HTML, never a problem document: they are
never shown. While the cloud saves (the commit), 502 and 520-524 mean "not known": the client asks for the status and
never says "Not sent". File parts are retried like 503. An HTML page or a redirect, even with 200 or 403, is "the
cloud could not be reached", not a refusal of the role."""

import httpx2
import pytest
from push_helpers import Sleeps, rows

from resink_catalog.cloud.http import CloudError
from resink_catalog.cloud.review import review
from resink_catalog.cloud.words import refused

T = "shop.orders"
PAGE = b"<!DOCTYPE html><html><title>Error 524: A timeout occurred</title><body>cloudflare ray id</body></html>"
UNREACHABLE = "Not sent: the cloud could not be reached. Check the connection and send again."


def html(status: int) -> httpx2.Response:
    return httpx2.Response(status, content=PAGE, headers={"Content-Type": "text/html; charset=UTF-8"})


@pytest.fixture
def table(cloud, catalog):
    cloud.check_fault_responses = False  # these answers are not the service's: the contract does not describe them
    catalog.write_table(T, rows(300))


def pusher_with(catalog, device, cloud, change, sleeps=None):
    """A pusher whose transport passes every request to the fake, then lets `change` replace the answer."""
    inner = cloud.transport()

    def handle(req):
        return change(req, inner.handle_request(req))

    from resink_catalog.cloud.push import Pusher

    t = sleeps or Sleeps()
    return Pusher(
        catalog, device, transport=httpx2.MockTransport(handle), out=lambda s: None, sleep=t.append, clock=t.clock
    )


def test_a_gateway_answer_to_the_commit_asks_for_the_status_and_finds_it_saved(table, cloud, device, catalog):
    seen = []

    def commit_answered_by_cloudflare(req, resp):
        if req.method == "POST" and req.url.path.endswith("/commit") and not seen:
            seen.append(resp.status_code)  # the cloud got the commit; the answer is lost on the way back
            return html(524)
        return resp

    p = pusher_with(catalog, device, cloud, commit_answered_by_cloudflare)
    rep = p.send(review(p, [T]).items[0].plan)
    assert seen == [202] and rep.snapshots == 1 and cloud.table("ws_main", ["shop"], "orders").live
    assert len(cloud.calls("POST", r"/commit$")) == 1  # it asked for the status, it did not commit twice


def test_a_gateway_answer_to_the_commit_when_the_status_cannot_be_asked_is_not_known(table, cloud, device, catalog):
    after_commit = []

    def gateway_from_the_commit_on(req, resp):
        if req.method == "POST" and req.url.path.endswith("/commit"):
            after_commit.append(True)
        return html(522) if after_commit else resp

    p = pusher_with(catalog, device, cloud, gateway_from_the_commit_on)
    plan = review(p, [T]).items[0].plan
    with pytest.raises(CloudError) as e:
        p.send(plan)
    assert plan.report.commit_sent  # the app and the command line then say "We do not know yet whether ..."
    assert "cloudflare" not in str(e.value).lower() and b"html" not in str(e.value.problem).encode()


def test_a_gateway_answer_to_a_file_part_is_retried_like_503(table, cloud, device, catalog):
    failed = []

    def one_part_fails(req, resp):
        if req.method == "PATCH" and not failed:
            failed.append(True)
            return html(502)
        return resp

    p = pusher_with(catalog, device, cloud, one_part_fails)
    rep = p.send(review(p, [T]).items[0].plan)
    assert failed and rep.snapshots == 1


@pytest.mark.parametrize(
    "where, status",
    [("GET", 200), ("POST", 403), ("GET", 302)],
    ids=["an HTML page with 200", "an HTML page with 403", "a redirect"],
)
def test_a_page_that_is_not_the_service_is_could_not_be_reached_never_a_refusal(
    table, cloud, device, catalog, where, status
):
    def not_the_service(req, resp):
        if req.method == where and req.url.path in ("/push/v0/table-state", "/push/v0/pushes"):
            if status == 302:
                return httpx2.Response(302, headers={"Location": "https://login.example/"})
            return html(status)
        return resp

    p = pusher_with(catalog, device, cloud, not_the_service)
    rev = review(p, [T])
    if where == "GET":
        (item,) = rev.items
        assert item.state == "refused" and item.reason == UNREACHABLE
    else:
        with pytest.raises(CloudError) as e:
            p.send(rev.items[0].plan)
        assert refused(e.value) == UNREACHABLE  # not "your role in this organisation may not send data"
    assert cloud.patch_bytes == 0


def test_maintenance_at_the_commit_is_waited_out_and_the_data_set_is_saved(table, cloud, device, catalog):
    """The service's own 503 (the nightly backup) means it did nothing: the commit is asked again after the wait."""
    from fake_cloud import problem

    from resink_catalog.cloud.push import Pusher

    inner, refused_once = cloud.transport(), []

    def handle(req):
        if req.method == "POST" and req.url.path.endswith("/commit") and not refused_once:
            refused_once.append(True)
            return problem(503, "unavailable", "unavailable", "in maintenance", reason="maintenance", retry_after=60)
        return inner.handle_request(req)

    t = Sleeps()
    p = Pusher(
        catalog, device, transport=httpx2.MockTransport(handle), out=lambda s: None, sleep=t.append, clock=t.clock
    )
    rep = p.send(review(p, [T]).items[0].plan)
    assert rep.snapshots == 1 and cloud.table("ws_main", ["shop"], "orders").live and 60 in t
