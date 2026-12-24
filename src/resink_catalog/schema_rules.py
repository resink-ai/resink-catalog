"""Which schema changes the cloud accepts from one pushed snapshot to the next (push_core `schema_change`): a new
optional column, a rename, a wider type (int to long, float to double, a decimal's precision with the same scale), a
required column becoming optional. A dropped or replaced column (its field id gone) or any other type change is
refused as `schema_conflict`. Checked here before anything is sent, and by `push_blockers`."""

from __future__ import annotations

import re

from pyiceberg.schema import Schema

WIDEN = {("int", "long"), ("float", "double")}
DECIMAL = re.compile(r"decimal\((\d+),\s*(\d+)\)")


def _decimal(t: str) -> tuple[int, int] | None:
    m = DECIMAL.fullmatch(t)
    return (int(m[1]), int(m[2])) if m else None


def type_accepted(old: str, new: str) -> bool:
    """Whether the cloud accepts a column of type `old` becoming `new` (types as Iceberg writes them)."""
    if old == new or (old, new) in WIDEN:
        return True
    a, b = _decimal(old), _decimal(new)
    return bool(a and b and a[1] == b[1] and b[0] >= a[0])


def refused_change(old: Schema, new: Schema) -> str | None:
    """Why the cloud would refuse `new` after `old`, or None when it accepts it."""
    now = {f.field_id: f for f in new.fields}
    for f in old.fields:
        g = now.get(f.field_id)
        if g is None:
            return f"column {f.name} was dropped or replaced"
        if not type_accepted(str(f.field_type), str(g.field_type)):
            return f"column {g.name} changed from {f.field_type} to {g.field_type}"
        if g.required and not f.required:
            return f"column {g.name} became required"
    for f in new.fields:
        if f.field_id not in {x.field_id for x in old.fields} and f.required:
            return f"the new column {f.name} is required"
    return None


def last_refused(table, snapshots: list) -> tuple[int, str] | None:
    """The index in `snapshots` (oldest first) of the last snapshot whose schema the cloud would refuse after the
    one before it, and why; None when every step is accepted."""
    schemas = table.schemas()
    found = None
    for i in range(1, len(snapshots)):
        a, b = schemas.get(snapshots[i - 1].schema_id), schemas.get(snapshots[i].schema_id)
        if a is not None and b is not None and (why := refused_change(a, b)):
            found = (i, why)
    return found


def push_under_new_name(local: str) -> str:
    """The advice that works when a cloud copy cannot follow the table: a push under a new name is a first push, and a
    first push starts at the last change the cloud refuses (`last_refused`)."""
    return f"to push the table, push it under a new name: resink-catalog push {local} --to NAMESPACE.NAME"
