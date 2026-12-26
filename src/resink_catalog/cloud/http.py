"""HTTP to the cloud: problem documents shown verbatim, and retries of 429 and 503 (push protocol section 8).

Client behaviour from the design: retry `429` and `503` with exponential backoff, up to 5 minutes in total, honouring
`Retry-After`; never retry another 4xx (the callers handle `409 offset_mismatch` themselves); print the problem's
`title`, `detail` and first `resolution` verbatim. A lost connection is retried within the same budget: every push call
is safe to repeat (sessions are idempotent on their key, a repeated chunk gets `409 offset_mismatch`, commit is
idempotent). Token exchanges are not: they are retried only when the connection could not be made at all.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpcore2
import httpx2

# 503 and 429 from the service; 502 and 520-524 from Cloudflare in front of it (the preview): retried alike
RETRY_STATUSES = (429, 502, 503, 520, 521, 522, 523, 524)
GATEWAY_STATUSES = (502, 520, 521, 522, 523, 524)  # at the commit: the cloud may have saved; ask, never "Not sent"
FINAL_CODES = ("daily_limit",)  # a 429 that waiting a few minutes does not change: decided by code, never retried
FINAL_REASONS = ("disk_space",)  # a 503 that is no outage: the service is short of disk space; said, never retried
RETRY_BUDGET_SECONDS = 300.0
MAX_DELAY_SECONDS = 60.0
TIMEOUT = httpx2.Timeout(60.0, connect=15.0)


class CloudError(Exception):
    """A refusal the user must read. `problem` is the RFC 9457 document (or an equivalent built by the client)."""

    def __init__(self, message: str, problem: dict | None = None, status: int | None = None):
        super().__init__(message)
        self.problem = problem or {}
        self.status = status

    @property
    def code(self) -> str | None:
        return self.problem.get("code")

    def lines(self) -> list[str]:
        return problem_lines(self.problem) if self.problem.get("title") else [f"error: {self}"]


class RequestMaybeSent(CloudError):
    """The request may have reached the server, but no complete answer came back: its outcome is unknown."""


class Unreachable(CloudError):
    """An answer that is not the service's: an HTML page (Cloudflare, a captive portal, a proxy) or a redirect,
    whatever its status. Its body is never shown, and a 403 page is not a refusal of the role."""

    def __init__(self, status: int):
        super().__init__(
            "the cloud could not be reached", {"title": "Cloud not reached", "code": "unreachable"}, status
        )


def not_the_service(r: httpx2.Response) -> bool:
    ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
    return 300 <= r.status_code < 400 or ctype in ("text/html", "application/xhtml+xml")


def problem_lines(problem: dict) -> list[str]:
    """`title`, `detail` and the first `resolution`, verbatim."""
    lines = [f"error: {problem.get('title', 'error')}" + (f" ({problem['code']})" if problem.get("code") else "")]
    if problem.get("detail"):
        lines.append(str(problem["detail"]))
    resolutions = problem.get("resolution") or []
    if resolutions:
        r = resolutions[0]
        lines.append("resolution: " + " ".join(str(r[k]) for k in ("action", "detail", "url") if r.get(k)))
    return lines


def problem_of(r: httpx2.Response) -> dict:
    """The problem document of an error response. Accounts' token endpoint answers OAuth errors
    (`{"error", "error_description"}`, RFC 6749 section 5.2); they are mapped onto the same fields."""
    if not_the_service(r):
        return {"title": "Cloud not reached", "code": "unreachable", "status": r.status_code}  # never the page
    try:
        body = r.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and "title" in body:
        return body
    if isinstance(body, dict) and "error" in body:
        return {
            "title": body["error"],
            "code": body["error"],
            "detail": body.get("error_description", ""),
            "status": r.status_code,
        }
    return {"title": f"HTTP {r.status_code}", "status": r.status_code, "detail": r.text[:500]}


def fail(r: httpx2.Response, context: str = "") -> CloudError:
    p = problem_of(r)
    return CloudError(f"{context}{p.get('title')}: {p.get('detail', '')}", p, r.status_code)


def is_final(r: httpx2.Response) -> bool:
    try:
        body = r.json()
    except ValueError:
        return False
    return isinstance(body, dict) and (body.get("code") in FINAL_CODES or body.get("reason") in FINAL_REASONS)


def retry_after(r: httpx2.Response) -> float | None:
    try:
        return max(0.0, float(r.headers["Retry-After"]))
    except (KeyError, ValueError):
        return None


LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def check_url(url: str) -> str:
    """Credentials only travel over https; plain http is allowed to a loopback host only (tests, local development)."""
    u = urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return url.rstrip("/")
    if u.scheme == "http" and u.hostname in LOOPBACK_HOSTS:
        return url.rstrip("/")
    raise CloudError(f"refusing cloud address {url!r}: it must be https:// (http:// only to 127.0.0.1 or localhost)")


class Backoff:
    """Exponential backoff (1, 2, 4 ... 60 seconds, or the server's Retry-After if longer) within a deadline that
    also counts the time spent in requests (`clock` is monotonic)."""

    def __init__(
        self, sleep: Callable[[float], None], clock: Callable[[], float], budget: float = RETRY_BUDGET_SECONDS
    ):
        self.sleep, self.clock, self.n, self.budget = sleep, clock, 0, budget
        self.deadline = clock() + budget

    def remaining(self) -> float:
        return self.deadline - self.clock()

    def wait(self, server_delay: float | None) -> bool:
        delay = max(server_delay or 0.0, min(2.0**self.n, MAX_DELAY_SECONDS))
        if delay >= self.remaining():
            return False
        self.sleep(delay)
        self.n += 1
        return self.remaining() > 0


class _Cuttable(httpcore2.NetworkStream):
    """A connection the owner can shut down from another thread, at any point after the TCP connect: it keeps a
    duplicate of the raw socket, so a cut reaches the same connection while start_tls is still handshaking (the TLS
    socket takes over the original socket object, which a cut could no longer use) and after it."""

    def __init__(self, inner: httpcore2.NetworkStream, backend: _CuttingBackend, handle: socket.socket):
        self._inner, self._backend, self._handle = inner, backend, handle

    def read(self, max_bytes, timeout=None):
        data = self._inner.read(max_bytes, timeout)
        if self._backend.cancelled:  # bytes that arrive after the cut (an OS may still deliver them) end the read
            raise httpcore2.ReadError("the request was cancelled at its deadline")
        return data

    def write(self, buffer, timeout=None):
        self._inner.write(buffer, timeout)

    def close(self):
        self._backend.forget(self)
        try:
            self._inner.close()
        finally:
            _close_quietly(self._handle)

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        # this stream stays registered (and cuttable) through the handshake
        try:
            tls = self._inner.start_tls(ssl_context, server_hostname, timeout)
        except BaseException:
            self.close()
            raise
        new = _Cuttable(tls, self._backend, self._handle)
        self._backend.replace(self, new)  # raises, after closing it, if the client was cancelled meanwhile
        return new

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)

    def cut(self) -> None:
        try:
            self._handle.shutdown(socket.SHUT_RDWR)  # wakes a read or handshake blocked in another thread
        except OSError:
            pass


def _close_client(client: httpx2.Client) -> None:
    try:
        client.close()
    except Exception:  # noqa: BLE001 - closing under a failed request may raise; the client is discarded
        pass


def _close_quietly(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:
        pass


class _CuttingBackend(httpcore2.NetworkBackend):
    """httpcore's own blocking backend, keeping track of every open connection so that `cut_all` can stop them.
    Cancellation is sticky: a connection that finishes connecting, or finishes its TLS handshake, after `cut_all`
    is closed at once and the call raises, so nothing is ever sent on a cancelled client."""

    def __init__(self):
        self._inner = httpcore2.SyncBackend()
        self._lock = threading.Lock()
        self._streams: set[_Cuttable] = set()
        self.cancelled = False

    def _cancelled_error(self) -> httpcore2.ConnectError:
        return httpcore2.ConnectError("the request was cancelled at its deadline")

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if self.cancelled:
            raise self._cancelled_error()
        raw = self._inner.connect_tcp(host, port, timeout, local_address, socket_options)
        try:
            handle = raw.get_extra_info("socket").dup()
        except BaseException:
            raw.close()
            raise
        stream = _Cuttable(raw, self, handle)
        with self._lock:
            if not self.cancelled:
                self._streams.add(stream)
                return stream
        stream.close()
        raise self._cancelled_error()

    def replace(self, old: _Cuttable, new: _Cuttable) -> None:
        with self._lock:
            self._streams.discard(old)
            if not self.cancelled:
                self._streams.add(new)
                return
        new.close()
        raise self._cancelled_error()

    def forget(self, stream: _Cuttable) -> None:
        with self._lock:
            self._streams.discard(stream)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):  # pragma: no cover - not used
        raise httpcore2.ConnectError("unix sockets are not used by this client")

    def sleep(self, seconds):  # pragma: no cover - used by httpcore retries only
        self._inner.sleep(seconds)

    def cut_all(self) -> None:
        with self._lock:
            self.cancelled = True
            streams = list(self._streams)
        for stream in streams:
            stream.cut()


class Api:
    """One cloud service. `token` gives the current bearer token; `refresh` gets a new one after a 401 (once)."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx2.BaseTransport | None = None,
        token: Callable[[], str] | None = None,
        refresh: Callable[[str], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        budget: float = RETRY_BUDGET_SECONDS,
    ):
        self.base_url = check_url(base_url)
        self._transport = transport
        self.token, self.refresh, self.sleep, self.clock = token, refresh, sleep, clock
        self.budget = budget
        self._closing = threading.Lock()
        self._close_after: dict[int, httpx2.Client] = {}  # clients of abandoned requests, closed by their worker
        self._new_client()

    def _new_client(self) -> None:
        """A client whose connections can be cut from another thread (network transport only; a transport passed
        in by a caller, such as a test's fake, is reused as it is)."""
        self._backend: _CuttingBackend | None = None
        transport = self._transport
        if transport is None:
            transport = httpx2.HTTPTransport()
            pool = getattr(transport, "_pool", None)
            if pool is not None and hasattr(pool, "_network_backend"):  # httpcore's ConnectionPool
                self._backend = _CuttingBackend()
                pool._network_backend = self._backend
        self.client = httpx2.Client(base_url=self.base_url, transport=transport, timeout=TIMEOUT)

    def _abandon(self, worker: threading.Thread, done: threading.Event) -> None:
        """Cancel a request that ran past its deadline: shut its sockets down (so the worker's blocked read fails
        and the thread exits) and use a fresh client for later calls. The old client is closed by the worker when
        its request returns, not here: closing it here would close the socket's file descriptor while the worker's
        read may still be waiting on it, and a descriptor closed under a waiting read, then reused by the next file
        or socket opened, is not one the OS wakes the read for."""
        old, backend = self.client, self._backend
        if backend is not None:
            backend.cut_all()
        self._new_client()
        with self._closing:
            # without a cutting backend (a transport passed in), closing the client is the only cut there is
            if done.is_set() or backend is None:
                _close_client(old)
            else:
                self._close_after[id(done)] = old
        worker.join(0.2)  # usually enough for the cut read to fail; never wait long on a transport that cannot be cut

    def _send(self, limit: float, method: str, path: str, **kw) -> httpx2.Response:
        """One request, headers and body read in full, within an absolute `limit` in seconds. Per-read timeouts
        alone do not bound a response that trickles bytes, so the request runs in a worker thread; when the limit
        passes, its connection is cut and the client replaced (`_abandon`)."""
        out: dict = {}
        client, done = self.client, threading.Event()

        def run() -> None:
            try:
                out["response"] = client.request(method, path, **kw)  # .request reads the whole body
            except BaseException as e:  # noqa: BLE001 - re-raised in the caller's thread
                out["error"] = e
            finally:
                with self._closing:
                    done.set()
                    old = self._close_after.pop(id(done), None)
                if old is not None:  # abandoned at its deadline: this thread closes the client it used
                    _close_client(old)

        worker = threading.Thread(target=run, daemon=True, name="resink-catalog-http")
        worker.start()
        worker.join(max(limit, 0.0))
        if worker.is_alive():
            self._abandon(worker, done)
            raise RequestMaybeSent(f"no complete answer from {self.base_url} within the time limit")
        if "error" in out:
            raise out["error"]
        return out["response"]

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Api:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict | None = None,
        once: bool = False,
        budget: float | None = None,
        **kw,
    ) -> httpx2.Response:
        """`once`: for requests that must not be repeated after they may have reached the server (token exchanges:
        a code is single use, and a resent refresh token counts as reuse and revokes the device). Only a failure to
        connect, where nothing was sent, is retried. `budget`: seconds for this request and its retries (default the
        client's 5 minutes)."""
        backoff = Backoff(self.sleep, self.clock, self.budget if budget is None else budget)
        refreshed = False
        while True:
            h = dict(headers or {})
            sent_token = None
            if self.token is not None:
                sent_token = self.token()
                h["Authorization"] = f"Bearer {sent_token}"
            remaining = backoff.remaining()
            if remaining <= 0:
                raise CloudError(f"gave up on {self.base_url} after {backoff.budget:.0f} seconds")
            timeout = httpx2.Timeout(min(TIMEOUT.read, remaining), connect=min(TIMEOUT.connect, remaining))
            try:
                r = self._send(remaining, method, path, headers=h, timeout=timeout, **kw)
            except (httpx2.ConnectError, httpx2.ConnectTimeout) as e:
                if backoff.wait(None):
                    continue
                raise CloudError(f"cannot reach {self.base_url}: {e}") from e
            except httpx2.TransportError as e:
                if not once and backoff.wait(None):
                    continue
                raise RequestMaybeSent(f"lost the connection to {self.base_url}: {e}") from e
            if not once and r.status_code in RETRY_STATUSES and not is_final(r) and backoff.wait(retry_after(r)):
                continue
            if not_the_service(r):
                raise Unreachable(r.status_code)
            if r.status_code == 401 and self.refresh is not None and not refreshed:
                refreshed = True
                self.refresh(sent_token)
                continue
            return r
