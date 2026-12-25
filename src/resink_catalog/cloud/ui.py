"""Sign in and push from the web UI: the same flows as `resink-catalog login` and `push`, run by the local server.

Sign-in is the CLI's: authorization code with PKCE and a loopback redirect. The server starts it, hands the sign-in
address to the page (which opens it in a new tab), listens on 127.0.0.1 for the redirect, exchanges the code and keeps
the tokens where the CLI keeps them (the OS credential store and device.json). Tokens never reach the page.

A push runs in a background thread; the page polls its state. When the cloud says a push goes over the organization's
included storage, the job stops at `needs_confirmation` with the price, as the CLI asks, until the page answers."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from ..catalog import Catalog
from ..store import split_name
from .http import CloudError
from .invitation import invited_address, remove_invitation, require_invitation, save_invitation
from .push import Pusher, earlier_versions, push_state
from .signin import Device, cloud_urls, login, logout

CLOUD_TRANSPORT = None  # tests put a fake cloud (an httpx transport) here; None is the network
STORE = None  # tests put a file-based token store here; None is the OS credential store
CONFIRM_SECONDS = 600  # a push waiting for the price answer gives up after this long


def _words(line: str) -> str:
    """The CLI's lines, said for a page: no `error:` prefix, no `--yes`."""
    line = line.removeprefix("error: ")
    return line.replace(
        "; rerun with --yes to accept", ". Nothing was sent; push again and continue to accept the price"
    )


def _problem_lines(e: CloudError) -> list[str]:
    return [_words(line) for line in e.lines()]


@dataclass
class PushJob:
    table: str
    state: str = "running"  # running | needs_confirmation | done | error
    started: float = field(default_factory=time.time)
    admission: dict | None = None
    error: list[str] | None = None
    report: object | None = None
    lines: list[str] = field(default_factory=list)
    answer: bool | None = None
    event: threading.Event = field(default_factory=threading.Event)

    def view(self) -> dict:
        r = self.report
        return {
            "table": self.table,
            "state": self.state,
            "admission": self.admission if self.state == "needs_confirmation" else None,
            "error": self.error,
            "lines": self.lines[-20:],
            "progress": None
            if r is None
            else {
                "planned_snapshots": r.planned_snapshots,
                "snapshots": r.snapshots,
                "files_uploaded": r.files_uploaded,
                "bytes_uploaded": r.bytes_uploaded,
                "workspace_id": r.workspace_id,
                "cloud_name": r.cloud_name,
                "last_pushed_snapshot_id": r.last_pushed_snapshot_id,
            },
        }


class CloudUi:
    def __init__(self, catalog) -> None:
        self.catalog = catalog  # a callable giving the Catalog
        self.login_state: dict = {"state": "idle"}
        self._generation = 0
        self._stop: threading.Event | None = None
        self.jobs: dict[str, PushJob] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ sign-in

    def status(self) -> dict:
        """Without an invitation this says only that, and reads nothing else: the cloud is off."""
        invited = invited_address()
        if invited is None:
            return {"invited": False, "signed_in": False}
        return {"invited": True, "invitation": invited, **self._status()}

    def _signed_in(self) -> bool:
        try:
            Device.load(store=STORE, transport=CLOUD_TRANSPORT)
        except CloudError:
            return False
        return True

    def add_invitation(self, url: str) -> dict:
        if invited_address() is not None and self._signed_in():
            raise CloudError("Sign out before you change the invitation.")
        save_invitation(url)
        return self.status()

    def remove_invitation(self) -> dict:
        if self._signed_in():
            raise CloudError("Sign out before you remove the invitation.")
        remove_invitation()
        self.login_state = {"state": "idle"}
        return self.status()

    def _status(self) -> dict:
        try:
            accounts, push = cloud_urls()
        except CloudError as e:
            accounts = push = None
            problem = "; ".join(_problem_lines(e))
        else:
            problem = None
        try:
            d = Device.load(store=STORE, transport=CLOUD_TRANSPORT)
        except CloudError as e:
            return {
                "signed_in": False,
                "reason": str(e),
                "problem": problem,
                "login": self.login_state,
                "accounts_url": accounts,
                "push_url": push,
            }
        info = d.info
        return {
            "signed_in": True,
            "device_id": info.get("device_id"),
            "org_id": info.get("org_id"),
            "workspaces": info.get("workspaces", []),
            "target_workspace_id": info.get("target_workspace_id"),
            "accounts_url": info.get("accounts_url") or accounts,
            "push_url": info.get("push_url") or push,
            "problem": problem,
            "login": self.login_state,
        }

    def start_login(self, workspace: str | None = None) -> dict:
        require_invitation()
        if self._stop is not None:
            self._stop.set()  # the earlier attempt closes its listener and cannot complete
        self._stop = stop = threading.Event()
        self._generation += 1
        gen = self._generation
        self.login_state = {"state": "waiting", "url": None}
        state = self.login_state

        def opened(url: str) -> None:
            state["url"] = url

        def run() -> None:
            try:
                login(
                    workspace=workspace,
                    store=STORE,
                    transport=CLOUD_TRANSPORT,
                    open_browser=opened,
                    out=lambda s: None,
                    stop=stop,
                )
                result = {"state": "done"}
            except CloudError as e:
                result = {"state": "error", "error": _problem_lines(e)}
            except Exception as e:  # never leave the page waiting for a thread that died
                result = {"state": "error", "error": [f"{type(e).__name__}: {e}"]}
            if gen == self._generation:  # a newer sign-in attempt replaced this one
                state.update(result)

        threading.Thread(target=run, daemon=True, name="ui-login").start()
        deadline = time.monotonic() + 5
        while state.get("url") is None and state["state"] == "waiting" and time.monotonic() < deadline:
            time.sleep(0.02)  # the address is known as soon as the listener is up
        return dict(state)

    def logout(self, local_only: bool = False) -> dict:
        require_invitation()
        try:
            logout(Device.load(store=STORE, transport=CLOUD_TRANSPORT), local_only=local_only)
        except CloudError as e:
            raise CloudError(str(e), e.problem, e.status) from None
        self.login_state = {"state": "idle"}
        return {"signed_out": True}

    # ------------------------------------------------------------------ push

    def state(self, table: str) -> dict:
        """Where a table stands in the cloud, from the push state the CLI keeps, and the job the UI started."""
        require_invitation()
        cat: Catalog = self.catalog()
        ns, tbl = split_name(table)
        t = cat.iceberg.load_table((ns, tbl))
        current = t.current_snapshot()
        rows = push_state(cat, f"{ns}.{tbl}")
        out = []
        for r in rows:
            last = r["last_pushed_snapshot_id"]
            # the cloud has an earlier version of this one: a send would replace it with the current one
            earlier = current is not None and last != current.snapshot_id and last in earlier_versions(current, t)
            out.append(
                {
                    "workspace_id": r["workspace_id"],
                    "target": r["target"],
                    "last_pushed_snapshot_id": last,
                    "pushed_at": r["pushed_at"],
                    "earlier": earlier,
                    "up_to_date": current is not None and last == current.snapshot_id,
                }
            )
        job = self.jobs.get(f"{ns}.{tbl}")
        return {
            "table": f"{ns}.{tbl}",
            "current_snapshot_id": current.snapshot_id if current else None,
            "targets": out,
            "job": job.view() if job else None,
        }

    def start_push(self, table: str, workspace: str | None = None, target: str | None = None) -> dict:
        require_invitation()
        cat: Catalog = self.catalog()
        ns, tbl = split_name(table)
        name = f"{ns}.{tbl}"
        with self._lock:
            old = self.jobs.get(name)
            if old and old.state in ("running", "needs_confirmation"):
                raise CloudError(f"a push of {name} is already running")
            device = Device.load(
                store=STORE, transport=CLOUD_TRANSPORT
            )  # not signed in: refused before a thread starts
            job = PushJob(name)
            self.jobs[name] = job

        def confirm(admission: dict) -> bool:
            job.admission = admission
            job.state = "needs_confirmation"
            job.event.wait(CONFIRM_SECONDS)
            ok = bool(job.answer)
            job.state = "running"
            return ok

        def run() -> None:
            pusher = None
            try:
                pusher = Pusher(
                    cat,
                    device,
                    transport=CLOUD_TRANSPORT,
                    confirm=confirm,
                    out=job.lines.append,
                    on_report=lambda r: setattr(job, "report", r),
                )
                job.report = pusher.push(name, workspace=workspace, target=target)
                job.state = "done"
            except CloudError as e:
                job.error = _problem_lines(e)
                job.state = "error"
            except Exception as e:
                job.error = [f"{type(e).__name__}: {e}"]
                job.state = "error"
            finally:
                if pusher is not None:
                    pusher.close()

        threading.Thread(target=run, daemon=True, name=f"ui-push-{name}").start()
        return job.view()

    def answer(self, table: str, accept: bool) -> dict:
        require_invitation()
        ns, tbl = split_name(table)
        job = self.jobs.get(f"{ns}.{tbl}")
        if job is None or job.state != "needs_confirmation":
            raise CloudError("this push is not waiting for an answer")
        job.answer = accept
        job.event.set()
        return job.view()
