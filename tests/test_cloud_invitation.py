"""The cloud preview is off until an invitation is added: no cloud words, routes or connections without one."""

import socket
import threading
import time

import httpx2
import pytest
from fake_cloud import INVITED, browser
from fastapi.testclient import TestClient
from push_helpers import rows

from resink_catalog import Catalog
from resink_catalog.app import create_app
from resink_catalog.cli import main
from resink_catalog.cloud import ui as cloud_ui
from resink_catalog.cloud.invitation import HTTPS_ONLY, NO_INVITATION, invited_address, save_invitation

H = {"Authorization": "Bearer t0k"}
T = "shop.orders"


@pytest.fixture
def no_network(monkeypatch):
    """Records every attempt to reach another machine: a socket connect, a name lookup, or a request on the
    transport the cloud client would use."""
    seen: list = []
    real_connect, real_pair, inside = socket.socket.connect, socket.socketpair, threading.local()

    def pair(*a, **kw):  # on Windows the event loop makes its wake-up pair over 127.0.0.1: that one is let through
        inside.pair = True
        try:
            return real_pair(*a, **kw)
        finally:
            inside.pair = False

    def connect(self, address):
        if getattr(inside, "pair", False) and isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return real_connect(self, address)
        seen.append(("connect", address))
        raise OSError("no network in this test")

    def lookup(*a, **kw):
        seen.append(("getaddrinfo", a[:2]))
        raise OSError("no network in this test")

    def handler(req):
        seen.append(("request", str(req.url)))
        return httpx2.Response(599)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "socketpair", pair)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    transport = httpx2.MockTransport(handler)
    monkeypatch.setattr(cloud_ui, "CLOUD_TRANSPORT", transport)
    monkeypatch.setattr("resink_catalog.cli.CLOUD_TRANSPORT", transport)
    return seen


def windows_socketpair(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0):
    """The socket pair as Python makes it on Windows (no AF_UNIX pairs): a listener on 127.0.0.1 and a connect."""
    with socket.socket(family, type, proto) as lsock:
        lsock.bind(("127.0.0.1", 0))
        lsock.listen()
        csock = socket.socket(family, type, proto)
        csock.connect(lsock.getsockname())
        ssock, _ = lsock.accept()
    return ssock, csock


@pytest.fixture
def windows_pair(monkeypatch):
    monkeypatch.setattr(socket, "socketpair", windows_socketpair)


@pytest.fixture
def web(home, store, cred_dir, monkeypatch):
    monkeypatch.setattr(cloud_ui, "STORE", store)
    cat = Catalog(home)
    cat.write_table(T, rows(30))
    client = TestClient(create_app("t0k", home), base_url="http://127.0.0.1:8765", headers=H)
    client.cat = cat
    return client


def test_without_an_invitation_the_app_says_nothing_of_the_cloud_and_connects_nowhere(web, no_network):
    assert web.get("/api/v1/cloud").json() == {"invited": False, "signed_in": False}
    assert web.get("/api/v1/overview").json()["recent_pushes"] == []
    for method, path in [
        ("GET", f"/api/v1/tables/{T}/push"),
        ("POST", "/api/v1/cloud/review"),
        ("POST", "/api/v1/cloud/send"),
        ("GET", "/api/v1/cloud/send"),
        ("POST", "/api/v1/cloud/send/cancel"),
        ("POST", "/api/v1/cloud/send/check"),
        ("POST", "/api/v1/cloud/login"),
        ("POST", "/api/v1/cloud/logout"),
    ]:
        body = {"tables": [T]} if path.endswith("review") else {"review_id": "r1"} if path.endswith("send") else None
        r = web.request(method, path, json=body if method == "POST" else None)
        assert r.status_code == 404, (path, r.text)
        assert r.json()["detail"] == NO_INVITATION
    for path in ("/api/v1/tables", f"/api/v1/tables/{T}", "/api/v1/sources", "/api/v1/questions", "/api/v1/meta"):
        web.get(path)  # the pages the app opens; none of them reaches out
    assert no_network == []


def test_an_earlier_sign_in_without_an_invitation_stays_off(web, cloud, store, cred_dir, request):
    from fake_cloud import ACCOUNTS, PUSH

    from resink_catalog.cloud.signin import login

    login(ACCOUNTS, PUSH, store=store, transport=cloud.transport(), open_browser=browser(cloud), out=lambda s: None)
    assert (cred_dir / "device.json").exists()
    seen = request.getfixturevalue("no_network")
    assert web.get("/api/v1/cloud").json() == {"invited": False, "signed_in": False}
    assert web.get(f"/api/v1/tables/{T}/push").status_code == 404
    assert web.post("/api/v1/cloud/review", json={"tables": [T]}).status_code == 404
    assert seen == []


def test_the_command_line_without_an_invitation_says_so_and_connects_nowhere(home, cred_dir, no_network, capsys):
    Catalog(home).close()
    for argv in (["login", "--no-browser"], ["logout"], ["push", T, "--home", str(home)]):
        assert main(argv) == 1
        assert capsys.readouterr().err.strip() == f"error: {NO_INVITATION}"
    assert no_network == []


@pytest.mark.parametrize(
    "url",
    ["http://cloud.test", "http://127.0.0.1:8080", "ftp://cloud.test", "cloud.test", "https://", "https://a/?x=1"],
)
def test_only_an_https_address_is_an_invitation(web, url, no_network):
    r = web.post("/api/v1/cloud/invitation", json={"url": url})
    assert r.status_code == 400 and r.json()["detail"] == HTTPS_ONLY
    assert web.get("/api/v1/cloud").json() == {"invited": False, "signed_in": False}
    assert no_network == []


def test_adding_and_removing_the_invitation(web, no_network):
    s = web.post("/api/v1/cloud/invitation", json={"url": INVITED + "/"}).json()
    assert s["invited"] is True and s["invitation"] == INVITED and s["signed_in"] is False
    assert no_network == []  # adding it reaches nothing: the address is used at sign-in
    assert web.delete("/api/v1/cloud/invitation").json() == {"invited": False, "signed_in": False}
    assert invited_address() is None


def test_the_invitation_cannot_be_removed_while_signed_in(web, cloud, store, monkeypatch):
    save_invitation(INVITED)
    monkeypatch.setattr(cloud_ui, "CLOUD_TRANSPORT", cloud.transport())
    r = web.post("/api/v1/cloud/login").json()
    browser(cloud)(r["url"])
    end = time.time() + 15
    while not web.get("/api/v1/cloud").json().get("signed_in") and time.time() < end:
        time.sleep(0.05)
    r = web.delete("/api/v1/cloud/invitation")
    assert r.status_code == 400 and "Sign out" in r.json()["detail"]
    assert web.post("/api/v1/cloud/logout").json() == {"signed_out": True}
    assert web.delete("/api/v1/cloud/invitation").json() == {"invited": False, "signed_in": False}


def test_the_invitation_command(cred_dir, capsys):
    assert main(["invitation"]) == 0 and capsys.readouterr().out.strip() == "no invitation"
    assert main(["invitation", "http://cloud.test"]) == 1
    assert HTTPS_ONLY in capsys.readouterr().err
    assert main(["invitation", INVITED]) == 0
    assert main(["invitation"]) == 0 and INVITED in capsys.readouterr().out
    assert main(["invitation", "--remove"]) == 0 and invited_address() is None


def test_the_guard_lets_the_event_loop_make_its_loopback_pair_and_still_refuses_every_other_connection(
    windows_pair, web, no_network
):
    a, b = socket.socketpair()  # what asyncio does on Windows when the app starts its event loop
    a.close(), b.close()
    assert no_network == []
    assert web.get("/api/v1/cloud").json() == {"invited": False, "signed_in": False}
    assert no_network == []
    with socket.socket() as other, pytest.raises(OSError, match="no network in this test"):
        other.connect(("127.0.0.1", 9))  # loopback, but not the event loop's pair: refused and written down
    with socket.socket() as other, pytest.raises(OSError, match="no network in this test"):
        other.connect(("192.0.2.1", 443))
    assert [k for k, _ in no_network] == ["connect", "connect"]
