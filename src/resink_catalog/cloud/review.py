"""The review before sending: what will be sent, where, how big, and the use of the limits. Nothing is stored in the
cloud by a review: it reads the cloud's capabilities, table state and limits only.

One review covers one or more data sets. Each is planned (`Pusher.plan`): its version is pinned here, so Send sends
what the review showed even if the data set changes meanwhile. What the review already knows will be refused (a name
the cloud has for another data set, a limit it would cross) is said here, and Send is off."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..store import split_name
from .http import CloudError, fail
from .push import Plan, Pusher, PushReport, cloud_table_name, id_text, note_push_state
from .words import (
    A_COPY,
    CHECK_FIRST,
    FREE,
    NOTHING_CHANGED,
    NOTHING_FIRST,
    NOTHING_FIRST_CLI,
    PREVIEW,
    SAME,
    and_nothing_changed,
    bad_name,
    blocked,
    choose_name,
    limits_line,
    part_saved,
    refused,
    rows,
    size,
    went_wrong,
    when,
)

log = logging.getLogger(__name__)

NAME_CODES = frozenset({"name_taken", "table_exists"})  # the data set needs another name before anything is sent
PART = r"[A-Za-z_][A-Za-z0-9_]{0,127}"
VALID_NAME = re.compile(rf"(?:{PART}\.)?{PART}")


@dataclass
class Item:
    table: str
    target: str
    cloud_name: str
    version_id: int | None = None
    version_ms: int | None = None
    rows: int | None = None
    size_bytes: int = 0
    state: str = "send"  # send | same | refused
    reason: str | None = None
    code: str | None = None
    cloud: dict | None = None  # the cloud's version: committed_at, rows, bytes
    not_complete: dict | None = None  # a file's rows are missing from this data set (the same line as Queries)
    suggest: str | None = None  # a free name in the cloud, when this one needs another name
    plan: Plan | None = field(default=None, repr=False)

    def as_dict(self) -> dict:
        return {
            "table": self.table,
            "target": self.target,
            "cloud_name": self.cloud_name,
            "version_id": None if self.version_id is None else str(self.version_id),
            "version_ms": self.version_ms,
            "rows": self.rows,
            "size_bytes": self.size_bytes,
            "state": self.state,
            "reason": self.reason,
            "code": self.code,
            "cloud": self.cloud,
            "not_complete": self.not_complete,
            "suggest": self.suggest,
        }


@dataclass
class Review:
    workspace_id: str
    workspace_name: str | None
    organisation_name: str | None
    items: list[Item]
    limits: dict | None
    query_page_url: str | None = None

    @property
    def to_send(self) -> list[Item]:
        return [i for i in self.items if i.state == "send"]

    @property
    def uses_bytes(self) -> int:
        return sum(i.size_bytes for i in self.to_send)

    @property
    def blocked(self) -> list[str]:
        return blocked({i.table: i.size_bytes for i in self.to_send}, self.limits)

    @property
    def not_complete(self) -> list[str]:
        """The "Not complete" line of each data set to be sent that misses a file's rows. It does not stop Send."""
        return [i.not_complete["sentence"] for i in self.to_send if i.not_complete]

    @property
    def needs_name(self) -> bool:
        return any(i.state == "refused" and i.code in NAME_CODES for i in self.items)

    @property
    def can_send(self) -> bool:
        """Off while a data set needs another name: every chosen data set has a free name before anything is sent."""
        return bool(self.to_send) and not self.blocked and not self.needs_name

    def destination(self) -> str:
        return (
            f"To: organisation {self.organisation_name or 'not known'}, workspace {self.workspace_name or 'not known'}."
        )

    def limits_line(self) -> str:
        return limits_line(self.uses_bytes, self.limits)

    def lines(self, asks: bool = True) -> list[str]:
        """The review as the command line prints it; the app shows the same sentences, but starts with Send's own
        (NOTHING_FIRST). `asks`: the command line asks before it sends (not with --yes)."""
        out = [NOTHING_FIRST_CLI if asks else CHECK_FIRST, ""]
        for i in self.items:
            out.append(item_line(i))
        out += ["", A_COPY, self.destination(), self.limits_line(), *self.blocked, *self.not_complete, FREE, PREVIEW]
        return out

    def as_dict(self) -> dict:
        return {
            "workspace_id": self.workspace_id,
            "workspace_name": self.workspace_name,
            "organisation_name": self.organisation_name,
            "items": [i.as_dict() for i in self.items],
            "uses_bytes": self.uses_bytes,
            "limits": self.limits,
            "query_page_url": self.query_page_url,
            "words": {
                "first": NOTHING_FIRST,
                "copy": A_COPY,
                "destination": self.destination(),
                "limits": self.limits_line(),
                "blocked": self.blocked,
                "not_complete": self.not_complete,
                "free": FREE,
                "preview": PREVIEW,
            },
            "can_send": self.can_send,
        }


def item_line(i: Item) -> str:
    version = f"version of {when(i.version_ms)}" if i.version_ms else "no version"
    head = f"{i.table} · {version} · {rows(i.rows)}"
    if i.state == "same":
        return f"{head} · {SAME}"
    if i.state == "refused":
        return f"{head} · {i.reason}"
    return f"{head} · {size(i.size_bytes)} · in the cloud as {i.cloud_name}"


def limits(pusher: Pusher, workspace: str) -> dict | None:
    """The service's limits answer; None when it gives none (an older service, or a workspace it does not show)."""
    r = pusher.api.request("GET", "/push/v0/limits", params={"workspace_id": workspace})
    if r.status_code != 200:
        if r.status_code == 404:
            return None
        raise fail(r)
    return r.json()


def review(
    pusher: Pusher,
    tables: list[str],
    *,
    workspace: str | None = None,
    targets: dict[str, str] | None = None,
    where: str = "app",
) -> Review:
    targets = targets or {}
    ws = workspace or pusher.device.default_workspace()
    known = limits(pusher, ws)
    names = {w.get("id"): w.get("name") for w in pusher.device.info.get("workspaces", [])}
    out = Review(
        ws,
        (known or {}).get("workspace_name") or names.get(ws),
        (known or {}).get("organisation_name"),
        [],
        known,
        (known or {}).get("query_page_url"),
    )
    taken: dict[str, str] = {}  # cloud name -> the data set of this review that takes it
    for name in tables:
        target = targets.get(name)
        try:
            local = ".".join(split_name(name))
        except ValueError:
            local = name
        if target is not None and not VALID_NAME.fullmatch(target):
            out.items.append(Item(local, target, target, state="refused", code="bad_name", reason=bad_name(target)))
            continue
        try:
            plan = pusher.plan(name, workspace=ws, target=target)
        except CloudError as e:
            try:
                tns, tname = split_name(target or name)
            except ValueError:
                tns, tname = "", name
            cloud = cloud_table_name(tns, tname) if tns else name
            item = Item(local, target or local, cloud, state="refused", code=e.code)
            if e.code in NAME_CODES:
                item.reason = choose_name(e, cloud=cloud, local=local, where=where)
            else:
                item.reason = refused(e, where=where, workspace=out.workspace_name or ws, cloud=cloud, local=local)
            out.items.append(item)
            continue
        r, st = plan.report, plan.state
        item = Item(r.table, r.target, r.cloud_name, r.version_id, r.version_ms, r.rows, r.bytes_total, plan=plan)
        if st.get("exists"):
            item.cloud = {
                "version_id": None
                if st.get("last_pushed_source_snapshot_id") is None
                else str(st["last_pushed_source_snapshot_id"]),
                "cloud_snapshot_id": id_text(st, "cloud_snapshot_id"),
                "committed_at": st.get("cloud_snapshot_committed_at"),
                "rows": st.get("cloud_rows"),
                "bytes": st.get("cloud_bytes"),
            }
            if plan.cloud_last is not None:  # a version of this data set the cloud has: noted, for its page
                at = st.get("cloud_snapshot_committed_at")
                note_push_state(pusher.cat, r.table, ws, r.target, plan.cloud_last, r.cloud_table_id, at=at)
        if plan.delta is None:
            item.state = "same"
        elif r.cloud_name in taken:  # main.x and default.x both become x: the second needs a name, before sending
            item.state, item.code = "refused", "name_taken"
            taken_by = {"title": "Name taken", "code": "name_taken", "first": taken[r.cloud_name]}
            item.reason = choose_name(
                CloudError("name taken", taken_by), cloud=r.cloud_name, local=r.table, where=where
            )
        else:
            taken[r.cloud_name] = r.table
        out.items.append(item)
    for i in out.items:
        if i.state == "send":
            try:
                i.not_complete = pusher.cat.not_complete([i.table])
            except Exception:  # a review never fails on this line: it is information
                i.not_complete = None
    used = {i.cloud_name for i in out.items}
    for i in out.items:
        if i.state == "refused" and i.code in NAME_CODES:
            i.suggest = free_name(i.cloud_name, used)
            used.add(i.suggest)
    return out


def free_name(cloud_name: str, used: set[str]) -> str:
    """x -> x_2 (or x_3 if this review already uses x_2): a name the cloud accepts as a table name."""
    base = re.sub(r"[^A-Za-z0-9_]", "_", cloud_name) or "table"
    n = 2
    while f"{base}_{n}" in used:
        n += 1
    return f"{base}_{n}"


UNKNOWN = "We do not know yet whether the cloud saved {table}. Check again before you send."
# the command line has no Check again: the same command again is the check. If the cloud saved the version, the review
# says it is already there; if it is still saving, the same session is found again and waited for, without sending
# a file again; if the commit never arrived, the version is sent, which is what the person asked for.
UNKNOWN_CLI = (
    "We do not know yet whether the cloud saved {table}. Run the same command again to check; it sends nothing if the "
    "cloud has it."
)


def send_outcome(
    report: PushReport, e: BaseException, *, where: str = "app", workspace: str = "", cloud: str = "", local: str = ""
) -> tuple[str, str | None]:
    """(sent | not_sent | unknown, what to say) after a send that raised `e`. Sent when the cloud answered
    "committed" (whatever failed after it here). Not known when the commit was asked for and no clear answer came.
    Not sent only before the commit, or when the service itself said no. An error of this computer is said plainly,
    never by its name or a path: its detail goes to the log."""
    local = local or report.table
    if not isinstance(e, CloudError):
        log.error("sending %s failed", local, exc_info=e)
    if report.committed:
        return "sent", None
    if report.commit_sent and not report.refused:
        return "unknown", (UNKNOWN_CLI if where == "cli" else UNKNOWN).format(table=local)
    if not isinstance(e, CloudError):
        return "not_sent", f"{went_wrong(local)} {NOTHING_CHANGED}"
    why = refused(e, where=where, workspace=workspace, cloud=cloud or report.cloud_name, local=local)
    if report.committed_through is not None:
        return "not_sent", part_saved(why, local)
    return "not_sent", and_nothing_changed(why)


def query_for(cloud_table: str) -> str:
    plain = cloud_table.replace("_", "a").isalnum() and not cloud_table[:1].isdigit()
    name = cloud_table if plain else '"' + cloud_table.replace('"', '""') + '"'
    return f"SELECT * FROM {name} LIMIT 100"


def receipt(pusher: Pusher | None, item: Item, rev: Review) -> dict:
    """What was sent and where, from the cloud's own table state after the send (`pusher` None: what is known here
    only). What the service does not give is left out, never shown as 0."""
    r = item.plan.report if item.plan else None
    tns, tname = item.target.split(".", 1) if "." in item.target else ("main", item.target)
    try:
        st = (
            pusher._get(
                "/push/v0/table-state", params={"workspace_id": rev.workspace_id, "namespace": [tns], "name": tname}
            )
            if pusher is not None
            else {}
        )
    except Exception as e:  # the data set is sent: the receipt says what is known without the cloud's figures
        if not isinstance(e, CloudError):
            log.warning("the cloud's table state after sending %s cannot be read", item.table, exc_info=e)
        st = {}
    if not isinstance(st, dict):
        st = {}
    cloud_table = st.get("cloud_table") or item.cloud_name
    out = {
        "table": item.table,
        "workspace_name": rev.workspace_name,
        "organisation_name": rev.organisation_name,
        "cloud_table": cloud_table,
        "version_ms": item.version_ms,
        "version_id": None if item.version_id is None else str(item.version_id),
        "cloud_committed_at": st.get("cloud_snapshot_committed_at"),
        "cloud_snapshot_id": id_text(st, "cloud_snapshot_id"),
        "rows": st.get("cloud_rows") if st.get("cloud_rows") is not None else item.rows,
        "size_bytes": st.get("cloud_bytes"),
        "sent_bytes": r.bytes_uploaded if r else 0,
        "query": query_for(cloud_table),
        "query_page_url": rev.query_page_url,
    }
    return out


def receipt_lines(rc: dict) -> list[str]:
    where = f"workspace {rc['workspace_name'] or 'not known'}"
    if rc["organisation_name"]:
        where += f", organisation {rc['organisation_name']}"
    version = f"Version here: {when(rc['version_ms'])}."
    if rc["cloud_committed_at"]:
        version += f" Saved in the cloud: {when(iso=rc['cloud_committed_at'])}."
    facts = [f"Rows: {rc['rows']:,}." if rc["rows"] is not None else ""]
    if rc["size_bytes"] is not None:
        facts.append(f"Size: {size(rc['size_bytes'])}.")
    out = [
        f"Sent {rc['table']} to {where}.",
        f"  Name in the cloud: {rc['cloud_table']}",
        f"  {version}",
    ]
    if " ".join(f for f in facts if f):
        out.append("  " + " ".join(f for f in facts if f))
    out.append(f"  Query: {rc['query']}")
    if rc["query_page_url"]:
        out.append(f"  Query page: {rc['query_page_url']}")
    return out
