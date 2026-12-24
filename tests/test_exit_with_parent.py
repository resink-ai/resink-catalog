"""`serve --exit-with-parent`: the server stops, cleanly, when the program that started it goes away."""

import os
import re
import signal
import subprocess
import sys
import textwrap
import time
import urllib.request

import pytest

from resink_catalog.lock import CatalogInUse, CatalogLock


def _serve(home, *extra, stdin=subprocess.PIPE):
    return subprocess.Popen(
        [sys.executable, "-m", "resink_catalog.cli", "serve", "--port", "0", "--no-browser", "--home", str(home)]
        + list(extra),
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _port(proc) -> int:
    line = proc.stdout.readline()
    m = re.search(r"http://127\.0\.0\.1:(\d+)/#token=", line)
    assert m, line + proc.stderr.read()
    return int(m.group(1))


def _healthy(port: int) -> bool:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
        return r.status == 200


def _lock_free(home) -> bool:
    try:
        CatalogLock(home, exclusive=True).release()
        return True
    except CatalogInUse:
        return False


def test_stops_cleanly_when_stdin_closes(tmp_path):
    proc = _serve(tmp_path, "--exit-with-parent")
    port = _port(proc)
    assert _healthy(port)
    assert not _lock_free(tmp_path)
    t = time.monotonic()
    proc.stdin.close()
    assert proc.wait(timeout=15) == 0  # a graceful stop, not the hard stop's os._exit after 5 s
    assert time.monotonic() - t < 4.5
    assert "stdin closed" in proc.stderr.read()
    assert _lock_free(tmp_path)


def test_without_the_option_stdin_does_not_matter(tmp_path):
    proc = _serve(tmp_path)
    try:
        port = _port(proc)
        proc.stdin.close()
        time.sleep(1.5)
        assert proc.poll() is None
        assert _healthy(port)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_stops_when_the_parent_is_killed(tmp_path):
    """A parent that is killed outright (SIGKILL / TerminateProcess) cannot close anything itself: the OS closes its
    end of the pipes, and the server stops on its own, although its stdout and stderr now lead nowhere."""
    parent_code = textwrap.dedent(
        f"""
        import subprocess, sys
        p = subprocess.Popen(
            [sys.executable, "-m", "resink_catalog.cli", "serve", "--port", "0", "--no-browser",
             "--home", {str(tmp_path)!r}, "--exit-with-parent"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        print(p.pid, p.stdout.readline(), flush=True)
        sys.stdin.read()  # wait to be killed
        """
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", parent_code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    line = parent.stdout.readline()
    m = re.match(r"(\d+) .*127\.0\.0\.1:(\d+)/", line)
    assert m, line
    child_pid, port = int(m.group(1)), int(m.group(2))
    stopped = False
    try:
        assert _healthy(port)
        parent.kill()
        parent.wait(timeout=10)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not _lock_free(tmp_path):
            time.sleep(0.1)
        assert _lock_free(tmp_path), f"server {child_pid} still holds the catalog after its parent was killed"
        stopped = True
        with pytest.raises(OSError):
            _healthy(port)
    finally:
        if not stopped:  # never leave the server behind when the test fails
            try:
                os.kill(child_pid, signal.SIGTERM)
            except OSError:
                pass
