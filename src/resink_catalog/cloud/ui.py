"""Sign in and push from the web UI: the same flows as `resink-catalog login` and `push`, run by the local server.

Sign-in is the CLI's: authorization code with PKCE and a loopback redirect. The server starts it, hands the sign-in
address to the page (which opens it in a new tab), listens on 127.0.0.1 for the redirect, exchanges the code and keeps
the tokens where the CLI keeps them (the OS credential store and device.json). Tokens never reach the page.

A send runs in a background thread; the page polls its state. The preview is free with fixed limits: nothing is
ever asked about a price."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from ..catalog import Catalog
from ..store import split_name
from .http import CloudError
from .invitation import invited_address, remove_invitation, require_invitation, save_invitation
from .push import (
    ENDED,
    Cancelled,
    Pusher,
    cloud_table_name,
    earlier_versions,
    live_files,
    note_push_state,
    push_path,
    push_state,
)
from .review import UNKNOWN, receipt, review, send_outcome
from .signin import Device, cloud_urls, login, logout
from .words import CANCELLED, and_nothing_changed, part_saved, refused

log = logging.getLogger(__name__)

CLOUD_TRANSPORT = None  # tests put a fake cloud (an httpx transport) here; None is the network
STORE = None  # tests put a file-based token store here; None is the OS credential store
REVIEW_SECONDS = 3600  # a review older than this is refused at Send: review again


def _problem_lines(e: CloudError) -> list[str]:
    return [line.removeprefix("error: ") for line in e.lines()]


class CloudUi:
    def __init__(self, catalog) -> None:
        self.catalog = catalog  # a callable giving the Catalog
        self.login_state: dict = {"state": "idle"}
        self._generation = 0
        self._stop: threading.Event | None = None
        self.jobs: dict[str, SendJob] = {}  # for the live restore: it waits while one runs
        self.job: SendJob | None = None
        self.reviews: dict[str, tuple[float, object, object]] = {}  # id -> (made at, review, the catalog it read)
        self._reviews = 0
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
        """Where a data set stands in the cloud, from what this computer last sent (the cloud is the truth; Send
        reviews against it)."""
        require_invitation()
        cat: Catalog = self.catalog()
        ns, tbl = split_name(table)
        t = cat.iceberg.load_table((ns, tbl))
        current = t.current_snapshot()
        names = self._workspace_names()
        out = []
        for r in push_state(cat, f"{ns}.{tbl}"):
            last = r["last_pushed_snapshot_id"]
            snap = t.snapshot_by_id(last) if last is not None else None
            tns, tname = split_name(r["target"])
            out.append(
                {
                    "workspace_id": r["workspace_id"],
                    "workspace_name": names.get(r["workspace_id"]),
                    "target": r["target"],
                    "cloud_name": cloud_table_name(tns, tname),
                    "last_pushed_snapshot_id": last,
                    "version_ms": snap.timestamp_ms if snap else None,
                    "rows": sum(live_files(t, snap).values()) if snap else None,
                    "pushed_at": r["pushed_at"],
                    # the cloud has an earlier version of this one: a send would replace it with the current one
                    "earlier": current is not None
                    and last != current.snapshot_id
                    and last in earlier_versions(current, t),
                    "up_to_date": current is not None and last == current.snapshot_id,
                }
            )
        return {
            "table": f"{ns}.{tbl}",
            "current_snapshot_id": current.snapshot_id if current else None,
            "targets": out,
            "sending": self.job is not None and self.job.state == "running" and f"{ns}.{tbl}" in self.job.tables(),
        }

    def _workspace_names(self) -> dict:
        try:
            info = Device.load(store=STORE, transport=CLOUD_TRANSPORT).info
        except CloudError:
            return {}
        return {w.get("id"): w.get("name") for w in info.get("workspaces", [])}

    # ------------------------------------------------------------------ review, send, cancel, check again

    def review(self, tables: list[str], targets: dict[str, str] | None = None, workspace: str | None = None) -> dict:
        """What Send would send, pinned: the answer's review_id is what Send sends. Nothing is stored in the cloud."""
        require_invitation()
        try:
            device = Device.load(store=STORE, transport=CLOUD_TRANSPORT)
        except CloudError as e:
            raise CloudError(refused(e, where="app")) from None
        cat = self.catalog()
        pusher = Pusher(cat, device, transport=CLOUD_TRANSPORT, out=lambda s: None)
        try:
            rev = review(pusher, tables, workspace=workspace, targets=targets, where="app")
        except CloudError as e:
            pusher.close()
            raise CloudError(refused(e, where="app")) from None
        pusher.close()
        with self._lock:
            self._keep_current(cat)
            self._reviews += 1
            rid = f"r{self._reviews}"
            self.reviews[rid] = (time.monotonic(), rev, cat)
        return {"review_id": rid, **rev.as_dict()}

    def _keep_current(self, cat) -> None:
        """Reviews younger than an hour, made on the catalog open now. A restore replaces the catalog: a review
        made before it pins versions and files of the data that was replaced, so it is dropped (review again)."""
        now = time.monotonic()
        self.reviews = {k: v for k, v in self.reviews.items() if now - v[0] < REVIEW_SECONDS and v[2] is cat}

    def send(self, review_id: str) -> dict:
        require_invitation()
        with self._lock:
            if self.job is not None and self.job.state == "running":
                raise CloudError("Data sets are being sent now. Wait until that has finished.")
            self._keep_current(self.catalog())
            entry = self.reviews.pop(review_id, None)
            if entry is None:
                raise CloudError("This review is too old. Review again, then send.")
            rev = entry[1]
            if not rev.can_send:
                raise CloudError(" ".join(rev.blocked) or "Nothing to send.")
            device = Device.load(store=STORE, transport=CLOUD_TRANSPORT)
            job = SendJob(rev)
            self.job = job
            self.jobs["send"] = job
        threading.Thread(target=job.run, args=(self.catalog(), device), daemon=True, name="ui-send").start()
        return job.view()

    def about(self) -> dict:
        """For Settings: the organisation and workspace by name, from the limits call, asked once without retries.
        A name the cloud does not give, or a cloud that does not answer, is None: Settings then leaves it out."""
        require_invitation()
        out: dict = {"organisation_name": None, "workspace_name": None}
        try:
            device = Device.load(store=STORE, transport=CLOUD_TRANSPORT)
        except CloudError:
            return out
        pusher = Pusher(self.catalog(), device, transport=CLOUD_TRANSPORT, out=lambda s: None)
        try:
            ws = device.default_workspace()
            r = pusher.api.request("GET", "/push/v0/limits", params={"workspace_id": ws}, once=True)
            body = r.json() if r.status_code == 200 else {}
        except (CloudError, ValueError):
            body = {}
        finally:
            pusher.close()
        if isinstance(body, dict):
            for k in out:
                v = body.get(k)
                out[k] = v if isinstance(v, str) and v else None
        return out

    def sending(self) -> dict:
        require_invitation()
        return {"job": self.job.view() if self.job else None}

    def cancel(self) -> dict:
        require_invitation()
        if self.job is None or self.job.state != "running":
            raise CloudError("Nothing is being sent.")
        self.job.cancel.set()
        return self.job.view()

    def check_again(self) -> dict:
        """Ask the cloud about every data set whose outcome is not known yet, and say Sent or Not sent."""
        require_invitation()
        job = self.job
        if job is None or job.state == "running":
            raise CloudError("Nothing to check.")
        device = Device.load(store=STORE, transport=CLOUD_TRANSPORT)
        job.check_again(self.catalog(), device)
        return job.view()


@dataclass
class Sent:
    item: object  # review.Item
    state: str = "waiting"  # waiting | sending | sent | not_sent | unknown | cancelled
    reason: str | None = None
    too_late: bool = False  # Cancel came after the cloud had started saving: it saved this version
    receipt: dict | None = None
    push_id: str | None = None

    def view(self) -> dict:
        i = self.item
        r = i.plan.report if i.plan else None
        return {
            "table": i.table,
            "state": self.state,
            "reason": self.reason,
            "too_late": self.too_late,
            "sent_bytes": r.bytes_uploaded if r else 0,
            "total_bytes": i.size_bytes,
            "receipt": self.receipt,
        }


class SendJob:
    """One Send: the reviewed data sets, one after another. Cancel ends the transfer of the one being sent (its
    session is aborted, so the cloud keeps nothing of it) and the ones after it are not sent."""

    def __init__(self, rev) -> None:
        self.review = rev
        self.items = [Sent(i) for i in rev.to_send]
        self.cancel = threading.Event()
        self.state = "running"  # running | done

    def tables(self) -> list[str]:
        return [s.item.table for s in self.items]

    def run(self, cat_factory, device) -> None:
        cat = cat_factory
        pusher = Pusher(cat, device, transport=CLOUD_TRANSPORT, out=lambda s: None, cancel=self.cancel)
        try:
            for s in self.items:
                if self.cancel.is_set():
                    s.state, s.reason = "cancelled", CANCELLED
                    continue
                s.state = "sending"
                try:
                    self._send_one(pusher, s)
                except Exception:  # noqa: BLE001 - never leave the page waiting; the next data sets go on
                    log.exception("sending %s", s.item.table)
                    if s.state == "sending":
                        s.state, s.reason = "unknown", UNKNOWN.format(table=s.item.table)
        finally:
            pusher.close()
            self.state = "done"

    def _send_one(self, pusher: Pusher, s: Sent) -> None:
        rev, item = self.review, s.item
        report = item.plan.report
        try:
            pusher.send(item.plan)
        except Cancelled:
            s.state, s.reason = "cancelled", CANCELLED
            return
        except Exception as e:  # a refusal, an answer that cannot be read, an error here: said as what it means
            s.push_id = report.sessions[-1] if report.sessions else None
            how, said = send_outcome(
                report, e, where="app", workspace=rev.workspace_name or "", cloud=item.cloud_name, local=item.table
            )
            if how != "sent":
                s.state, s.reason = how, said
                return
        s.state, s.too_late = "sent", self.cancel.is_set()
        s.receipt = self._receipt(pusher, s)

    def _receipt(self, pusher: Pusher, s: Sent) -> dict:
        """The receipt, or what is known without the cloud's figures: a receipt that fails never unsends."""
        try:
            return receipt(pusher, s.item, self.review)
        except Exception:  # noqa: BLE001 - the cloud saved it; the receipt is information
            log.exception("the receipt of %s", s.item.table)
            return receipt(None, s.item, self.review)

    def check_again(self, cat, device) -> None:
        pusher = Pusher(cat, device, transport=CLOUD_TRANSPORT, out=lambda s: None)
        try:
            for s in self.items:
                if s.state == "unknown" and s.push_id:
                    try:
                        self._check_one(pusher, cat, s)
                    except Exception:  # noqa: BLE001 - no clear answer: it stays not known, with the same sentence
                        log.warning("checking %s again", s.item.table, exc_info=True)
        finally:
            pusher.close()

    def _check_one(self, pusher: Pusher, cat, s: Sent) -> None:
        """Ask the cloud how the session ended. Still open: the commit never arrived, so nothing was saved; it is
        aborted (an abort refused because it ended meanwhile reads its state again). Committing: not known yet."""
        item, path = s.item, push_path(s.push_id)
        session = pusher._get(path)
        if session.get("state") == "open":
            d = pusher.api.request("DELETE", path)
            if d.status_code == 204:
                s.state, s.reason = "not_sent", and_nothing_changed(f"Not sent: the cloud did not save {item.table}.")
                return
            if d.status_code != 409:
                return
            session = pusher._get(path)
        state = session.get("state")
        if state == "committed":
            s.state, s.reason = "sent", None
            note_push_state(cat, item.table, self.review.workspace_id, item.target, item.version_id, None)
            s.receipt = self._receipt(pusher, s)
        elif state in ENDED:
            e = CloudError(f"push {state}", session.get("error") or {"title": f"push {state}", "code": "not_saved"})
            why = refused(
                e, where="app", workspace=self.review.workspace_name or "", cloud=item.cloud_name, local=item.table
            )
            through = session.get("committed_through")
            if through is not None:  # part of it was saved
                note_push_state(cat, item.table, self.review.workspace_id, item.target, through, None)
                s.state, s.reason = "not_sent", part_saved(why, item.table)
            else:
                s.state, s.reason = "not_sent", and_nothing_changed(why)

    def summary(self) -> dict:
        n = len(self.items)
        sent = [s.item.table for s in self.items if s.state == "sent"]
        unknown = [s.item.table for s in self.items if s.state == "unknown"]
        failed = [s.item.table for s in self.items if s.state in ("not_sent", "cancelled")]
        if self.state == "running":
            return {"kind": "running", "text": ""}
        if len(sent) == n:
            return {"kind": "sent", "text": "Sent." if n == 1 else f"Sent: {n} data sets."}
        if not sent and not unknown and all(s.state == "cancelled" for s in self.items):
            return {"kind": "cancelled", "text": CANCELLED}
        if not sent and not unknown:
            return {"kind": "not_sent", "text": "Not sent." if n == 1 else f"Not sent: none of {n} data sets."}
        if not sent and len(unknown) == n:
            return {"kind": "unknown", "text": "Not known yet."}
        parts = [f"Partly sent: {len(sent)} of {n} data sets."]
        if sent:
            parts.append(f"Sent: {', '.join(sent)}.")
        if failed:
            parts.append(f"Not sent: {', '.join(failed)}.")
        if unknown:
            parts.append(f"Not known yet: {', '.join(unknown)}.")
        return {"kind": "partly", "text": " ".join(parts)}

    def view(self) -> dict:
        current = next((s for s in self.items if s.state == "sending"), None)
        return {
            "state": self.state,
            "cancelling": self.cancel.is_set() and self.state == "running",
            "current": current.item.table if current else None,
            "items": [s.view() for s in self.items],
            "summary": self.summary(),
            "destination": self.review.destination(),
        }
