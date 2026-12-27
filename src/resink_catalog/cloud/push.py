"""`resink-catalog push <table>`: send one version of a data set, whole (push protocol sections 4, 5, 7).

capabilities -> table-state -> the version to send (the one reviewed, else the current one; pinned) -> refuse
unsupported tables before anything is sent -> one delta from the cloud's version to it (the files it reads that the
cloud's version did not, and the other way round, and its schema; the versions in between stay here) -> session with
an Idempotency-Key -> upload what the session says is missing, in chunks with Content-Range -> commit -> poll until
committed or failed -> `push_state` in catalog.db, a cache only (the cloud's table-state is the truth).

Resuming needs no local state. The Idempotency-Key is derived from the device id and the request body, so a rerun
over the same local table sends the same key and gets the same session back, whose `GET /pushes/{id}` lists how many
bytes of each file the receiver already has. If that session ended (expired, aborted, failed) the next key in a chain
derived from its push_id opens a new one.

Choices where the contract and the design are silent (L5a):
- No new local snapshot: no session is created (no `POST /pushes`); the receiver's `200 up_to_date` is still handled.
- History divergence the client can see (the cloud's last pushed snapshot is not in the local history) is refused
  locally with the same code and resolution the receiver would give.
- `409 push_in_progress` carrying a push_id of this device whose session is `open` (made from an older local state):
  the client aborts it and opens its own, once. Anything else is shown to the user.
- A version with more files than `/capabilities` allows in one session is refused before anything is sent.
- `422 checksum_mismatch`: the file is sent once more from 0, then the push fails.
- A lost connection is retried like 429/503, within the same 5-minute budget (every push call is safe to repeat).
- The idempotency chain's position (the last ended session) is kept in catalog.db (`push_chain`), so it keeps
  advancing across reruns; it is only an optimisation: without it the chain is walked from the start.
- push_id has no format in the contract: the client accepts unreserved URL characters only (one path segment).
- A first send is the version's every file, so earlier versions removed here do not matter.
- `over_included` admission (above the included storage): the preview is free and has fixed limits, so the session
  is aborted and nothing is sent; the review before sending says the same from the limits answer.
- The commit is polled every second for up to 15 minutes (a commit runs at most 10).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote

from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError
from pyiceberg.manifest import DataFileContent, FileFormat, ManifestContent

from ..catalog import Catalog
from ..schema_rules import last_refused, push_under_new_name
from ..store import split_name
from .http import GATEWAY_STATUSES, Api, CloudError, fail, retry_after
from .signin import Device

PROTOCOL_VERSION = "0"
DEFAULT_CHUNK_BYTES = 8 * 1024 * 1024  # section 7: default 8 MiB, within the bounds of /capabilities
HASH_BLOCK = 1024 * 1024
POLL_SECONDS = 1.0
COMMIT_WAIT_SECONDS = 15 * 60  # a commit runs at most 10 minutes (section 7)
SESSION_ATTEMPTS = 20  # ended sessions walked per run; the chain position is kept in catalog.db, so reruns go on
MAX_STALLS = 3  # upload answers per file that bring it no further than it has already been
# The contract gives push_id no format: accept only unreserved URL characters, so it is always one path segment.
PUSH_ID = re.compile(r"^[A-Za-z0-9._~-]{1,128}$")
FILE_ID = re.compile(r"^[0-9a-f]{64}$")  # the contract's FileId
ENDED = ("expired", "aborted", "failed")
log = logging.getLogger(__name__)
ABORT_SECONDS = 10.0  # the abort is best effort: never the 5 minutes of a send


class Cancelled(CloudError):
    """The person pressed Cancel before the cloud started saving: the session is aborted, nothing changed there."""

    def __init__(self) -> None:
        super().__init__("cancelled", {"title": "Cancelled", "code": "cancelled"})


@dataclass
class LocalFile:
    file_id: str
    path: str
    size: int
    record_count: int
    io: object


@dataclass
class PushReport:
    table: str
    target: str
    workspace_id: str
    snapshots: int = 0
    files_uploaded: int = 0
    bytes_uploaded: int = 0
    last_pushed_snapshot_id: int | None = None
    cloud_table_id: str | None = None
    cloud_name: str = ""  # the table's name in the cloud workspace, as the receiver names it
    sessions: list[str] = field(default_factory=list)
    planned_snapshots: int = 0  # 1 when a version is to be sent, 0 when the cloud already has it
    version_id: int | None = None  # the version sent (pinned at the start)
    version_ms: int | None = None  # when that version was made here
    rows: int | None = None  # its rows
    bytes_total: int = 0  # the bytes of the files to send (files the cloud has are skipped by the receiver)
    cloud_snapshot_id: object = None  # the cloud's id for the version, as the receiver gave it
    commit_sent: bool = False  # the commit was asked for: the cloud may have saved the version
    committed: bool = False  # the cloud answered "committed": the version is saved there
    refused: bool = False  # after the commit was asked for, the service itself said no: nothing (or part) saved
    committed_through: int | None = None  # a failed session's last saved version: part of it is in the cloud


def id_text(answer: dict, name: str) -> str | None:
    """A version id from the service, as text: its `<name>_text` twin (agreed 2026-12-25), else, from an older
    service, the number."""
    if f"{name}_text" in answer:
        return answer[f"{name}_text"]
    value = answer.get(name)
    return None if value is None else str(value)


@dataclass
class Plan:
    """What one send will do, worked out before anything is stored (`Pusher.plan`)."""

    report: PushReport
    table: object
    snapshot: object
    caps: dict
    state: dict  # the cloud's table-state answer
    cloud_last: int | None = None
    delta: dict | None = None  # None: the cloud has this version
    files: list = field(default_factory=list)


DEFAULT_NAMESPACES = ("main", "default")  # dropped from cloud names: `main` is ours, `default` PyIceberg's/Spark's


def cloud_table_name(namespace: str, name: str) -> str:
    """The receiver's naming (push_core `cloud_table_name`): the workspace is the cloud schema, so the local namespace
    becomes a prefix, `<namespace>__<name>`, except for `main` and `default`, which are dropped. So `main.x` and
    `default.x` share the cloud name `x`; the second one pushed is refused (see `other_source_problem`)."""
    return name if namespace in DEFAULT_NAMESPACES else f"{namespace}__{name}"


def other_source_problem(local: str, cloud_name: str, sent_from: str | None = None) -> CloudError:
    if sent_from:  # the service's own refusal for this case (push_core): another data set here has the name
        return CloudError(
            "name taken",
            {"title": "Name taken", "code": "name_taken", "first": sent_from, "cloud_table": cloud_name},
        )
    return CloudError(
        "pushed from another table",
        {
            "title": "History diverged",
            "code": "history_diverged",
            "detail": f"the cloud table {cloud_name} was pushed from another local table, not from {local} (for "
            "example `main.x` and `default.x` both become `x` in the cloud). Nothing was sent.",
            "resolution": [{"action": "use_new_table_name", "detail": "push to a new name with --to NAMESPACE.NAME"}],
        },
    )


def table_exists_problem(target: str) -> CloudError:
    return CloudError(
        "table exists",
        {
            "title": "Table exists",
            "code": "table_exists",
            "detail": f"the cloud workspace already has a table {target} that was not created by a push "
            "(or a push from another local table took that name); "
            "a push never writes into it. Nothing was sent.",
            "resolution": [{"action": "use_new_table_name", "detail": "push to a new name with --to NAMESPACE.NAME"}],
        },
    )


# ----------------------------------------------------------------------------------------------- local planning


def history_diverged_problem(cloud_last: int) -> CloudError:
    return CloudError(
        "history diverged",
        {
            "title": "History diverged",
            "code": "history_diverged",
            "detail": f"the cloud's version {cloud_last} is not an earlier version of this data set here "
            "(its earlier versions were removed, the data set was deleted and made again, or an older backup was "
            "restored). Nothing was sent and the cloud keeps what it has.",
            "resolution": [{"action": "use_new_table_name", "detail": "send it under a new name"}],
        },
    )


def earlier_versions(snap, table) -> list[int]:
    """The ids of `snap` and every version before it here, newest first (the main branch's parents)."""
    out = []
    while snap is not None:
        out.append(snap.snapshot_id)
        snap = table.snapshot_by_id(snap.parent_snapshot_id) if snap.parent_snapshot_id is not None else None
    return out


def check_follows(table, snap, cloud_last: int | None, local: str = "") -> object | None:
    """The cloud's version as a snapshot here, when the version to send follows it; None for a first send. Refuses a
    cloud version that is not an earlier version of `snap`, and a column change between the two the cloud refuses."""
    if cloud_last is None:
        return None
    if cloud_last not in earlier_versions(snap, table):
        raise history_diverged_problem(cloud_last)
    base = table.snapshot_by_id(cloud_last)
    refused = last_refused(table, [base, snap])
    if refused is not None:
        raise schema_conflict_problem(local or ".".join(table.name()[-2:]), refused[1])
    return base


def local_only_problem(local: str, cloud: str, since: str) -> CloudError:
    return CloudError(
        "kept on this computer only",
        {
            "title": "Kept on this computer only",
            "code": "local_only",
            "detail": f"{local} is kept on this computer only since {since}, as answered for one of its files: its "
            f"copy in the cloud, {cloud}, stays as it was when last sent and is no longer updated. Nothing was sent.",
            "resolution": [{"action": "use_new_table_name", "detail": push_under_new_name(local)}],
        },
    )


def schema_conflict_problem(local: str, why: str) -> CloudError:
    return CloudError(
        "schema conflict",
        {
            "title": "A column changed in a way the cloud refuses",
            "code": "schema_conflict",
            "detail": f"since it was last sent, {why}; the copy in the cloud cannot follow. Nothing was sent.",
            "resolution": [{"action": "use_new_table_name", "detail": push_under_new_name(local)}],
        },
    )


def unsupported_features(table, snapshots) -> list[str]:
    """Section 4, rule 7: format version 1 or 2, Parquet only, unpartitioned, no delete files. Checked over every
    manifest of every snapshot to be pushed, so nothing is uploaded for a table the receiver would refuse."""
    found: list[str] = []

    def note(feature: str) -> None:
        if feature not in found:
            found.append(feature)

    if table.metadata.format_version not in (1, 2):
        note(f"format version {table.metadata.format_version}")
    specs = table.specs()
    if not table.spec().is_unpartitioned():
        note("partitioned")
    for snap in snapshots:
        for manifest in snap.manifests(table.io):
            if manifest.content != ManifestContent.DATA:
                note("delete files")
                continue
            if not specs[manifest.partition_spec_id].is_unpartitioned():
                note("partitioned")
            for entry in manifest.fetch_manifest_entry(table.io, discard_deleted=True):
                f = entry.data_file
                if f.content != DataFileContent.DATA:
                    note("delete files")
                elif f.file_format != FileFormat.PARQUET:
                    note("non-Parquet data files")
    return found


def unsupported_problem(features: list[str]) -> CloudError:
    return CloudError(
        "unsupported table",
        {
            "title": "Unsupported table feature",
            "code": "unsupported_table_feature",
            "feature": ", ".join(features),
            "detail": f"push v0 cannot send this table: {', '.join(features)}. Supported: Iceberg format version 1 "
            "or 2, Parquet data files, unpartitioned, no delete files.",
        },
    )


class Hasher:
    """SHA-256 of a data file's bytes (its `file_id`), streamed in 1 MiB blocks; each file is read once per run."""

    def __init__(self, io):
        self.io, self.cache = io, {}

    def __call__(self, path: str, record_count: int = 0) -> LocalFile:
        if path not in self.cache:
            inp = self.io.new_input(path)
            h, size = hashlib.sha256(), 0
            with inp.open() as stream:
                while block := stream.read(HASH_BLOCK):
                    h.update(block)
                    size += len(block)
            self.cache[path] = LocalFile(h.hexdigest(), path, size, record_count, self.io)
        return self.cache[path]


def live_files(table, snap) -> dict[str, int]:
    """The data files a reader of version `snap` reads: path -> rows."""
    return {t.file.file_path: t.file.record_count for t in table.scan(snapshot_id=snap.snapshot_id).plan_files()}


def version_delta(table, snap, base, hasher: Hasher) -> tuple[dict, list[LocalFile], int]:
    """One version, whole: what turns the cloud's version `base` (None: nothing yet) into `snap`. Added are the files
    `snap` reads that `base` did not, removed those `base` read that `snap` does not. Versions in between are not
    sent. Returns the delta, the files to upload and the version's rows."""
    now = live_files(table, snap)
    before = live_files(table, base) if base is not None else {}
    added = [hasher(path, rows) for path, rows in sorted(now.items()) if path not in before]
    removed = sorted({hasher(path).file_id for path in before if path not in now})
    rows = sum(now.values())
    schemas = table.schemas()
    schema = schemas.get(snap.schema_id) if snap.schema_id is not None else None
    delta = {
        "snapshot_id": snap.snapshot_id,
        "parent_snapshot_id": base.snapshot_id if base is not None else None,
        "sequence_number": snap.sequence_number or 0,
        "timestamp_ms": snap.timestamp_ms,
        "operation": "overwrite" if removed else "append",
        "summary": {
            "added-data-files": str(len(added)),
            "deleted-data-files": str(len(removed)),
            "total-data-files": str(len(now)),
            "total-records": str(rows),
        },
        "schema": json.loads((schema or table.schema()).model_dump_json()),
        "added_files": [
            {"file_id": f.file_id, "size_bytes": f.size, "record_count": f.record_count, "format": "PARQUET"}
            for f in added
        ],
        "removed_file_ids": removed,
    }
    return delta, added, rows


# ----------------------------------------------------------------------------------------------- push_state cache


def record_push_state(
    cat: Catalog,
    table: str,
    workspace: str,
    target: str,
    last: int | None,
    cloud_id: str | None,
    at: str | None = None,
):
    """`at`: when the cloud saved it, when known (a review that finds the version there); else now."""
    with closing(sqlite3.connect(cat.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO push_state (table_name, workspace_id, target, cloud_table_id, last_pushed_snapshot_id, "
            "pushed_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (table_name, workspace_id, target) DO UPDATE SET "
            "cloud_table_id = coalesce(excluded.cloud_table_id, push_state.cloud_table_id), "
            "last_pushed_snapshot_id = excluded.last_pushed_snapshot_id, "
            # a push that sent nothing does not move "last pushed at"
            "pushed_at = CASE WHEN push_state.last_pushed_snapshot_id IS excluded.last_pushed_snapshot_id "
            "THEN push_state.pushed_at ELSE excluded.pushed_at END",
            (table, workspace, target, cloud_id, last, at or datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )


def note_push_state(cat: Catalog, *args, **kw) -> None:
    """`record_push_state`, for a note that is only a cache: a catalog.db that cannot be written (locked, read-only)
    never changes what the cloud did. The detail goes to the log."""
    try:
        record_push_state(cat, *args, **kw)
    except Exception:  # noqa: BLE001 - the cloud is the truth; the next review reads it again
        log.warning("could not note what the cloud has for %s", args[0] if args else "?", exc_info=True)


def push_state(cat: Catalog, table: str | None = None) -> list[dict]:
    with closing(sqlite3.connect(cat.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        q = "SELECT * FROM push_state" + (" WHERE table_name = ?" if table else "") + " ORDER BY table_name, target"
        return [dict(r) for r in conn.execute(q, (table,) if table else ())]


def load_chain(cat: Catalog, table: str, workspace: str, target: str, digest: str) -> str:
    with closing(sqlite3.connect(cat.db_path)) as conn:
        row = conn.execute(
            "SELECT body_digest, previous FROM push_chain WHERE table_name = ? AND workspace_id = ? AND target = ?",
            (table, workspace, target),
        ).fetchone()
    return row[1] if row and row[0] == digest else ""


def save_chain(cat: Catalog, table: str, workspace: str, target: str, digest: str, previous: str) -> None:
    with closing(sqlite3.connect(cat.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO push_chain (table_name, workspace_id, target, body_digest, previous) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (table_name, workspace_id, target) DO UPDATE SET body_digest = excluded.body_digest, "
            "previous = excluded.previous",
            (table, workspace, target, digest, previous),
        )


def push_path(push_id: object, *rest: str) -> str:
    """/push/v0/pushes/{push_id}[/...]: a server-supplied push_id must be one plain path segment."""
    if not isinstance(push_id, str) or not PUSH_ID.match(push_id) or set(push_id) <= {"."}:
        raise CloudError(f"the receiver sent an invalid push_id {push_id!r}")
    return "/".join(["/push/v0/pushes", quote(push_id, safe=""), *rest])


def file_path(push_id: object, file_id: object) -> str:
    if not isinstance(file_id, str) or not FILE_ID.match(file_id):
        raise CloudError(f"the receiver sent an invalid file_id {file_id!r}")
    return push_path(push_id, "files", file_id)


def _received(value: object, f: LocalFile) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= f.size:
        raise CloudError(f"the receiver reported {value!r} bytes received for a file of {f.size} bytes ({f.file_id})")
    return value


def _check_status(status: dict, f: LocalFile) -> int:
    """The receiver's view of one file must be consistent: within bounds, and complete only when every byte is in."""
    received = _received(status.get("received_bytes"), f)
    state = status.get("state")
    if (state == "complete" and received != f.size) or (state in ("needed", "partial") and received >= f.size):
        raise CloudError(f"the receiver reported file {f.file_id} as {state!r} with {received} of {f.size} bytes")
    return received


# ----------------------------------------------------------------------------------------------- the protocol


def _canonical(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def idempotency_key(device_id: str, body: dict, previous: str = "") -> str:
    """Same device, same body: the same key, so a rerun finds its session. `previous` (an ended session's push_id)
    moves the chain on to a fresh session."""
    digest = hashlib.sha256(_canonical(body)).hexdigest()
    return hashlib.sha256(f"resink-catalog/push/v0\n{device_id}\n{digest}\n{previous}".encode()).hexdigest()


class Pusher:
    def __init__(
        self,
        cat: Catalog,
        device: Device,
        *,
        push_url: str | None = None,
        transport=None,
        out: Callable[[str], None] = print,
        on_report: Callable[[PushReport], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        cancel: threading.Event | None = None,
    ):
        self.cat, self.device, self.out, self.sleep = cat, device, out, sleep
        self.clock = clock
        self.on_report = on_report  # told of the report as soon as it exists, so a UI can show progress
        self.chunk_bytes = chunk_bytes
        self.cancel = cancel or threading.Event()  # set by Cancel: checked before each chunk and before the commit
        self._commit_asked = False  # from the commit on, Cancel no longer ends a wait
        self.api = Api(
            push_url or device.push_url,
            transport=transport,
            token=device.access_token,
            refresh=device.refresh,
            sleep=self._wait,
            clock=clock,
        )

    def close(self) -> None:
        self.api.close()

    def _get(self, path: str, **kw) -> dict:
        r = self.api.request("GET", path, **kw)
        if r.status_code != 200:
            raise fail(r)
        return r.json()

    def capabilities(self) -> dict:
        caps = self._get("/push/v0/capabilities")
        if PROTOCOL_VERSION not in caps.get("protocol_versions", []):
            raise CloudError(
                f"the cloud speaks push protocol {caps.get('protocol_versions')}, this client speaks "
                f"{PROTOCOL_VERSION}: upgrade resink-catalog"
            )
        return caps

    def plan(
        self, name: str, *, workspace: str | None = None, target: str | None = None, version: int | None = None
    ) -> Plan:
        """Everything up to the first request that would store anything: which version, what the cloud has, what to
        send and how big it is. Reads the cloud's capabilities and table state only. Raises the refusal the cloud
        would give (a name taken, an earlier history, a column change it refuses) before anything is sent."""
        try:
            ns, tbl = split_name(name)
            tns, tname = split_name(target) if target else (ns, tbl)
        except ValueError as e:
            raise CloudError(str(e)) from None
        local = f"{ns}.{tbl}"
        ws = workspace or self.device.default_workspace()
        report = PushReport(local, f"{tns}.{tname}", ws, cloud_name=cloud_table_name(tns, tname))
        if self.on_report:
            self.on_report(report)
        try:
            table = self.cat.iceberg.load_table((ns, tbl))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise CloudError(f"no such table: {local}") from None
        snap = table.snapshot_by_id(version) if version is not None else table.current_snapshot()
        if snap is None:
            raise CloudError(f"{local} has no version {version}" if version is not None else f"{local} has no data yet")
        report.version_id, report.version_ms = snap.snapshot_id, snap.timestamp_ms
        caps = self.capabilities()
        state = self._get("/push/v0/table-state", params={"workspace_id": ws, "namespace": [tns], "name": tname})
        plan = Plan(report, table, snap, caps, state)
        report.cloud_name = state.get("cloud_table") or report.cloud_name  # the service's own name, when it says
        if state.get("exists") and not state.get("push_managed"):  # before any scan or hash of the local table
            raise table_exists_problem(report.cloud_name)
        source = state.get("source_table_uuid")
        if state.get("exists") and source and source.lower() != str(table.metadata.table_uuid).lower():
            raise other_source_problem(local, report.cloud_name, self._local_named(source))
        cloud_last = id_text(state, "last_pushed_source_snapshot_id") if state.get("exists") else None
        plan.cloud_last = int(cloud_last) if cloud_last is not None else None
        report.cloud_table_id = state.get("cloud_table_id")
        if since := self.cat.local_only(local, ws, report.target):  # this copy is left as it was; a new name is not
            raise local_only_problem(local, report.target, since)
        if plan.cloud_last == snap.snapshot_id:  # already there: no session, no data
            report.rows = sum(live_files(table, snap).values())
            return plan
        base = check_follows(table, snap, plan.cloud_last, local)
        features = unsupported_features(table, [snap])
        if features:
            raise unsupported_problem(features)
        report.planned_snapshots = 1
        plan.delta, plan.files, report.rows = version_delta(table, snap, base, Hasher(table.io))
        report.bytes_total = sum(f.size for f in plan.files)
        too_big = [f for f in plan.files if f.size > caps["max_file_bytes"]]
        if too_big:
            raise CloudError(
                f"{len(too_big)} data file(s) exceed the cloud's limit of {caps['max_file_bytes']} bytes per file "
                f"(largest {max(f.size for f in too_big)} bytes); rewrite the table with smaller files"
            )
        max_files = caps.get("max_files_per_push")
        if max_files and len(plan.files) > max_files:
            raise CloudError(
                f"this version of {local} has {len(plan.files)} files to send; the cloud takes at most {max_files} "
                "at once"
            )
        return plan

    def _local_named(self, uuid: str) -> str | None:
        """The local data set a cloud table was sent from, when it is here (main.x and default.x both become x)."""
        try:
            for ns in self.cat.iceberg.list_namespaces():
                for ident in self.cat.iceberg.list_tables(ns):
                    t = self.cat.iceberg.load_table(ident)
                    if str(t.metadata.table_uuid).lower() == uuid.lower():
                        return ".".join(ident[-2:])
        except Exception:  # only a better sentence: never a reason to fail
            return None
        return None

    def push(
        self, name: str, *, workspace: str | None = None, target: str | None = None, version: int | None = None
    ) -> PushReport:
        """Send one version of the data set, whole: `version` (the one the person reviewed), else the current one.
        Later versions are never sent by this call, and a write to the data set while it runs does not change what
        is sent: the version is pinned, and its files are never changed. The same version again sends nothing."""
        return self.send(self.plan(name, workspace=workspace, target=target, version=version))

    def send(self, plan: Plan) -> PushReport:
        report, table, snap = plan.report, plan.table, plan.snapshot
        self._commit_asked = False
        local, ws = report.table, report.workspace_id
        if plan.delta is None:  # the cloud has this version
            if plan.state.get("exists"):
                note_push_state(self.cat, local, ws, report.target, plan.cloud_last, report.cloud_table_id)
            report.last_pushed_snapshot_id = plan.cloud_last
            return report
        tns, tname = split_name(report.target)
        body = {
            "target_workspace_id": ws,
            "table": {"namespace": [tns], "name": tname},
            "source_table_uuid": str(table.metadata.table_uuid),
            "format_version": table.metadata.format_version,
            "base_snapshot_id": plan.cloud_last,
            "snapshots": [plan.delta],
        }
        session = self._open_session(body, report)
        if session is None:  # the receiver says nothing is new
            report.last_pushed_snapshot_id = plan.cloud_last
            return report
        report.sessions.append(session["push_id"])
        result = self._finish_session(session, {f.file_id: f for f in plan.files}, plan.caps, report)
        report.snapshots = 1
        report.last_pushed_snapshot_id = snap.snapshot_id
        try:  # the cloud's ids, for the receipt; an answer without them does not change that it saved
            report.cloud_table_id = result.get("cloud_table_id")
            mapped = [
                m for m in result.get("snapshots", []) if id_text(m, "source_snapshot_id") == str(snap.snapshot_id)
            ]
            report.cloud_snapshot_id = id_text(mapped[0], "cloud_snapshot_id") if mapped else None
        except (AttributeError, TypeError):
            log.warning("the cloud's result for %s cannot be read: %r", local, result)
        report.last_pushed_snapshot_id = snap.snapshot_id
        note_push_state(self.cat, local, ws, report.target, snap.snapshot_id, report.cloud_table_id)
        return report

    def _open_session(self, body: dict, report: PushReport) -> dict | None:
        digest = hashlib.sha256(_canonical(body)).hexdigest()
        where = (self.cat, report.table, report.workspace_id, report.target)
        previous, aborted = load_chain(*where, digest), False
        for _ in range(SESSION_ATTEMPTS):
            key = idempotency_key(self.device.info["device_id"], body, previous)
            r = self.api.request("POST", "/push/v0/pushes", json=body, headers={"Idempotency-Key": key})
            if r.status_code == 200:
                return None
            if r.status_code == 201:
                s = r.json()
                push_path(s["push_id"])
                if s["state"] in ENDED:
                    previous = s["push_id"]
                    save_chain(*where, digest, previous)  # the next attempt, here or in a rerun, starts after it
                    continue
                return s
            err = fail(r)
            if err.code == "push_in_progress" and err.problem.get("push_id") and not aborted:
                # an unfinished session of this device for the same table, made from an older local state
                other = self.api.request("GET", push_path(err.problem["push_id"]))
                if other.status_code == 200 and other.json()["state"] == "open":
                    d = self.api.request("DELETE", push_path(err.problem["push_id"]))
                    if d.status_code == 204:
                        self.out("stopped an unfinished earlier transfer of this data set")
                        aborted = True
                        continue
                    if d.status_code == 409 and fail(d).code == "session_not_open":
                        aborted = True  # it ended (committed or failed) meanwhile: nothing to abort; try again
                        continue
            raise err
        raise CloudError(
            f"could not open a push session: {SESSION_ATTEMPTS} ended sessions in a row; run push again to continue"
        )

    def _finish_session(self, session: dict, files: dict[str, LocalFile], caps: dict, report: PushReport) -> dict:
        push_id = session["push_id"]
        try:
            session = self._get(push_path(push_id))  # the receiver's current byte counts: resume from them
        except Cancelled:
            self._abort(push_id)
            raise
        admission = session["admission"]
        if session["state"] == "open":
            if admission["outcome"] == "over_included":  # never accepted: the preview has fixed limits
                self.api.request("DELETE", push_path(push_id))
                ws = admission.get("workspace") or {}
                raise CloudError(
                    "over the storage limit",
                    {
                        "title": "Storage ceiling",
                        "code": "storage_ceiling",
                        "ceiling_bytes": ws.get("ceiling_bytes"),
                        "used_bytes": (ws.get("committed_bytes") or 0) + (ws.get("staged_bytes") or 0),
                        "incoming_bytes": admission.get("incoming_bytes") or 0,
                    },
                )
            chunk = max(caps["chunk_bytes_min"], min(self.chunk_bytes, caps["chunk_bytes_max"]))
            try:
                for status in session["files"]:
                    f = files.get(status.get("file_id"))
                    if f is None:
                        raise CloudError(
                            f"the receiver listed a file this push did not declare: {status.get('file_id')!r}"
                        )
                    offset = _check_status(status, f)
                    if status["state"] in ("needed", "partial"):
                        self._upload(push_id, f, offset, chunk, report)
                self._check_cancel()
            except Cancelled:
                self._abort(push_id)
                raise
            report.commit_sent = self._commit_asked = True  # from here a broken connection leaves it unknown
            try:
                r = self.api.request("POST", push_path(push_id, "commit"), once=True)
            except CloudError as e:
                if e.code in ("unauthenticated", "invalid_grant"):  # the sign-in ended: the cloud saved nothing
                    report.refused = True
                    raise
                r = None  # the connection broke, or a page that is not the service's: ask for the status
            if r is None or r.status_code in GATEWAY_STATUSES:
                # whether the cloud saved is not known: ask for the status; a session still open never got the
                # commit, so it is asked for once more (a commit is idempotent)
                session = self._get(push_path(push_id))
                if session["state"] == "open":
                    r = self.api.request("POST", push_path(push_id, "commit"))
                    session = self._commit_answer(push_id, r, report)
            else:
                if r.status_code == 503:  # the service's own refusal (maintenance, an outage): nothing was done,
                    self.sleep(min(retry_after(r) or 1.0, 300.0))  # so it is asked again after the wait it gave
                    r = self.api.request("POST", push_path(push_id, "commit"))
                session = self._commit_answer(push_id, r, report)
        deadline = self.clock() + COMMIT_WAIT_SECONDS
        while session["state"] in ("open", "committing"):
            if self.clock() > deadline:
                raise CloudError(f"the commit of push {push_id} is still running; run push again later to see it end")
            self.sleep(POLL_SECONDS)
            session = self._get(push_path(push_id))
        if session["state"] == "committed":
            report.committed = True
            return session.get("result") or {}
        # the session ended without saving (failed, aborted, expired): the outcome is known, with the service's reason
        report.refused = report.commit_sent
        problem = session.get("error") or {"title": f"push {session['state']}", "code": "not_saved"}
        through = session.get("committed_through")
        if through is not None:  # part of it was saved: never "Nothing changed in the cloud"
            report.committed_through = through
            note_push_state(self.cat, report.table, report.workspace_id, report.target, through, None)
        raise CloudError(f"push {session['state']}", problem)

    def _commit_answer(self, push_id: str, r, report: PushReport) -> dict:
        """The session after the commit's answer. A problem from the service itself (a 4xx, or a 503 after its
        wait) is a clear no: nothing was saved, the session is aborted while it is open and `report.refused` is
        set. A session that ended meanwhile is read again. Any other answer leaves the outcome unknown."""
        if r.status_code in (200, 202):
            return r.json()
        err = fail(r)
        if err.code in ("session_not_open", "push_in_progress"):  # it ended, or is saving: its state says how
            return self._get(push_path(push_id))
        if 400 <= r.status_code < 500 or r.status_code == 503:
            report.refused = True
            self._abort(push_id)
        raise err

    def _wait(self, seconds: float) -> None:
        """The wait between retries. Before the commit, Cancel ends it, and the transfer with it. After the commit
        was asked for it never does: the cloud may be saving, and only its answer says how it ended."""
        if self._commit_asked:
            self.sleep(seconds)
            return
        if self.sleep is time.sleep:
            self.cancel.wait(seconds)
        else:
            self.sleep(seconds)
        self._check_cancel()

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def _abort(self, push_id: str) -> None:
        """End the session so the cloud keeps nothing of it (the contract's abort: staged files are dropped). Best
        effort: sent once, never waited out (a refused or lost abort changes nothing in what is said; the session
        expires by itself, and the next send of the data set finds it again by its key). Only a connection that
        cannot be made, where nothing was sent, is tried again, for a few seconds."""
        try:
            self.api.request("DELETE", push_path(push_id), once=True, budget=ABORT_SECONDS)
        except CloudError:
            pass  # nothing of it was committed

    def _upload(self, push_id: str, f: LocalFile, offset: int, chunk: int, report: PushReport) -> None:
        """Chunks from the receiver's offset. Memory stays at one chunk whatever the file size. Every offset the
        receiver reports is checked (0 <= offset <= size, `complete` only with every byte). Progress is measured
        against the highest offset reached so far, so a receiver that moves the offset back and forth cannot keep
        the client busy: after MAX_STALLS answers that bring no new progress the upload stops. One explicit
        checksum restart (back to 0) is allowed on top."""
        path = file_path(push_id, f.file_id)
        restarted, stalls, high = False, 0, offset
        with f.io.new_input(f.path).open() as stream:
            while offset < f.size:
                self._check_cancel()
                stream.seek(offset)
                data = stream.read(min(chunk, f.size - offset))
                headers = {
                    "Content-Range": f"bytes {offset}-{offset + len(data) - 1}/{f.size}",
                    "Content-Type": "application/octet-stream",
                }
                r = self.api.request("PATCH", path, content=data, headers=headers)
                if r.status_code == 200:
                    status = r.json()
                    report.bytes_uploaded += len(data)
                    offset = _check_status(status, f)
                    if status["state"] in ("complete", "present"):
                        break
                else:
                    err = fail(r)
                    if err.code == "offset_mismatch" and "received_bytes" in err.problem:
                        offset = _received(err.problem["received_bytes"], f)
                    elif err.code == "checksum_mismatch" and not restarted:
                        restarted, offset, high = True, 0, 0  # the receiver reset the file; send it once more
                        continue
                    else:
                        raise err
                if offset > high:
                    high = offset
                else:
                    stalls += 1
                if stalls >= MAX_STALLS:
                    raise CloudError(
                        f"the upload of {f.file_id} makes no progress (the receiver stays at {offset} of {f.size} "
                        "bytes); run push again later"
                    )
        report.files_uploaded += 1
