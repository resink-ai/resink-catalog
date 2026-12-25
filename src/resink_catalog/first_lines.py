"""Columns filled only on the first line of each group: an export with one line per item (a Shopify order export) fills
the order's own fields (Created at, Total) on its first line and leaves them empty on the order's other lines. Summing
Total or counting by Created at over all lines then silently counts each order once and ignores the other lines'
items, or the reverse. The import says so in a note and with the column; it never fills in or changes a value.

The rule, proven by each file's own data:
- the key is the leftmost of the first columns with no empty cell whose equal values always stand together, in at
  least 3 groups, with at least 3 lines after a group's first one (Name: #1001, #1001, #1002, ...);
- a column is named when no following line of a group fills it, and its first lines fill it often enough that this
  is no accident: if the following lines were filled as often as the first lines, the chance that every one of them
  is empty is at most 1 in 1000. A column that is simply often empty is filled on some following lines, or too rarely
  on first lines for the empty following lines to prove anything; one-line groups have no following lines at all.
"""

from __future__ import annotations

import re

import pyarrow as pa
import pyarrow.compute as pc

KEY_CANDIDATES = 5  # the key is one of the first columns (Name, Order ID): an id comes first in an export
MIN_GROUPS = 3
MIN_FOLLOWING = 3
CHANCE = 0.001  # at most this chance that the following lines are all empty by accident


def _filled(col: pa.ChunkedArray) -> pa.ChunkedArray:
    valid = pc.is_valid(col)
    if pa.types.is_string(col.type) or pa.types.is_large_string(col.type):
        valid = pc.and_(valid, pc.not_equal(pc.utf8_trim_whitespace(col), ""))
    return pc.fill_null(valid, False)


def _starts(col: pa.ChunkedArray) -> pa.Array | None:
    """Where each group of equal values starts (True), or None when the column is no key: an empty cell, equal values
    apart, too few groups or too few following lines."""
    n = len(col)
    if n < MIN_GROUPS + MIN_FOLLOWING or pc.sum(pc.invert(_filled(col))).as_py():
        return None
    values = col.combine_chunks()
    changed = pc.not_equal(values.slice(1), values.slice(0, n - 1))
    starts = pa.concat_arrays([pa.array([True]), changed.cast(pa.bool_())])
    groups = pc.sum(starts).as_py()
    if groups < MIN_GROUPS or n - groups < MIN_FOLLOWING or groups != pc.count_distinct(values).as_py():
        return None
    return starts


def first_line_columns(table: pa.Table) -> tuple[str, list[str]] | None:
    """(key, columns filled only on the first line of each key), or None when the file has no such columns."""
    for key in table.column_names[:KEY_CANDIDATES]:
        starts = _starts(table.column(key))
        if starts is not None:
            break
    else:
        return None
    groups = pc.sum(starts).as_py()
    following = table.num_rows - groups
    found = []
    for name in table.column_names:
        if name == key:
            continue
        filled = _filled(table.column(name)).combine_chunks()
        if pc.sum(pc.and_(filled, pc.invert(starts))).as_py():
            continue  # a following line fills it
        on_first = pc.sum(pc.and_(filled, starts)).as_py() or 0
        if on_first and (1 - on_first / groups) ** following <= CHANCE:
            found.append(name)
    return (key, found) if found else None


def note(key: str, columns: list[str]) -> str:
    names = ", ".join(columns)
    verb = "is" if len(columns) == 1 else "are"
    return (
        f"{names} {verb} filled only on the first line of each {key}; the other lines of the same {key} leave "
        f"{'it' if len(columns) == 1 else 'them'} empty (nothing was filled in). Use {key} to join the lines."
    )


NOTE = re.compile(r"(?P<names>.+) (?:is|are) filled only on the first line of each (?P<key>.+?); the other lines ")


def read_note(text: str, columns: list[str]) -> dict[str, str]:
    """The columns a note of `note` names, each with its key: {'Created at': 'Name'}. Names are matched against the
    table's columns (the longest first), so a name with a comma in it is still found."""
    m = NOTE.match(text)
    if not m:
        return {}
    listed, at, found = m.group("names"), 0, {}
    by_length = sorted(columns, key=len, reverse=True)  # "Total, net" before "Total"
    while at < len(listed):
        name = next(
            (c for c in by_length if listed.startswith(c, at) and listed[at + len(c) :][:2] in ("", ", ")), None
        )
        if name is None:  # a column this table no longer has: skip to the next name
            nxt = listed.find(", ", at)
            at = len(listed) if nxt < 0 else nxt + 2
            continue
        found[name] = m.group("key")
        at += len(name) + 2
    return found
