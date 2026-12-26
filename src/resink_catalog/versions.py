"""The versions of a data set as a person sees them: one per import or change. Iceberg records a replacement as two
snapshots (the old rows deleted, the new rows added); the step between is no version and cannot be chosen, by the
page, the HTTP API or an AI tool. Every write of the app marks its snapshots with one id (`one_write`), so the
snapshots of one write become one version; snapshots written before that mark are grouped by their shape."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

WRITE_KEY = "resink.write"  # the same id on every snapshot of one write
KIND_KEY = "resink.kind"  # what the write did, when its operations do not say it ("types": a column changed type)
OLD_STEP_MS = 60_000  # before the mark: a delete followed this soon by an append was one replacement


def one_write(kind: str | None = None) -> dict[str, str]:
    """Snapshot properties for one write: pass them to each overwrite, delete and append of it."""
    return {WRITE_KEY: uuid.uuid4().hex, **({KIND_KEY: kind} if kind else {})}


def _props(s) -> dict[str, str]:
    return dict(s.summary.additional_properties) if s.summary else {}


def _op(s) -> str:
    return s.summary.operation.value if s.summary else "append"


def _groups(table) -> list[list[Any]]:
    """The snapshots in the order they were written, the snapshots of one write together."""
    snaps = list(table.metadata.snapshots)
    out: list[list[Any]] = []
    for s in snaps:
        if out:
            last = out[-1][-1]
            key, prev = _props(s).get(WRITE_KEY), _props(last).get(WRITE_KEY)
            follows = s.parent_snapshot_id == last.snapshot_id
            same = follows and key is not None and key == prev
            old = (
                follows
                and key is None
                and prev is None
                and _op(last) in ("delete", "overwrite")
                and _op(s) == "append"
                and s.timestamp_ms - last.timestamp_ms < OLD_STEP_MS
            )
            if same or old:
                out[-1].append(s)
                continue
        out.append([s])
    return out


def _count(props: dict[str, str], key: str) -> int:
    return int(props.get(key, 0) or 0)


def versions(table, extra: Callable[[Any], dict] | None = None) -> list[dict]:
    """One entry per version, oldest first: the id of its last snapshot (what a query of it reads), when, what it
    did (`operation`: `overwrite` for a replacement, `replace` for a change of types, else Iceberg's), and the rows
    it added, removed and holds. `extra(snapshot)` adds what the version's last snapshot records (its files)."""
    out = []
    for group in _groups(table):
        last = group[-1]
        props = [_props(s) for s in group]
        ops = {_op(s) for s in group}
        kind = props[-1].get(KIND_KEY)
        if kind == "types":
            op = "replace"
        elif len(group) > 1 and "append" in ops and ops & {"delete", "overwrite"}:
            op = "overwrite"
        else:
            op = _op(last)
        out.append(
            {
                "snapshot_id": last.snapshot_id,
                "timestamp_ms": last.timestamp_ms,
                "operation": op,
                "added_records": sum(_count(p, "added-records") for p in props),
                "deleted_records": sum(_count(p, "deleted-records") for p in props),
                "total_records": _count(props[-1], "total-records"),
                **(extra(last) if extra else {}),
            }
        )
    return out


def steps(table) -> set[int]:
    """The snapshots that are a step inside a write: no version, so not to be read or compared."""
    return {s.snapshot_id for group in _groups(table) for s in group[:-1]}


def step_words(name: str, snapshot_id: int | str) -> str:
    return (
        f"{snapshot_id} is not a version of {name}: it is a step inside one import, between its old and new rows. "
        "Choose a version from the data set's Versions (or the snapshots its details list)."
    )
