"""The catalog listens on 127.0.0.1 only; no setting makes it listen on another interface."""

from resink_catalog.cli import _bind


def test_the_socket_is_bound_to_loopback_even_with_the_old_container_switch(monkeypatch):
    monkeypatch.setenv("RESINK_CATALOG_IN_CONTAINER", "1")  # the dropped Docker image's switch has no effect
    sock = _bind(0)
    try:
        assert sock.getsockname()[0] == "127.0.0.1"
    finally:
        sock.close()
