"""Files of one export whose columns differ: the same column written differently, columns added or missing, and
renamed columns.

Pure functions on rows (lists of dicts) and column names; the catalog reads the files and the tables. The rules:

- Names that are equal apart from case and spaces (around them, or repeated inside) are one column, if that is
  unique on both sides.
- A file joins its export only when it shares at least half of the export's columns; otherwise it gets its own
  table, and a note says why.
- A renamed column is proven only by the records the file shares with the table: by key (an order in two
  monthly exports), or, for rows without a key, by whole overlapping days. On every shared record the old and the
  new column hold the same values; at least 3 shared records have a filled value, with at least 3 different values
  (a constant such as `Currency = EUR`, or a column of zeros, proves nothing); both columns have the same type;
  and the pairing is one to one in both directions. Position, type and a similar name are hints only: they are
  shown in the question, never acted on.
"""

from __future__ import annotations

import difflib
from collections import Counter, defaultdict
from dataclasses import dataclass, field

MIN_SHARED = 3  # shared records with a filled value, and different values among them, that prove a rename

# names that mean the same thing in bank and shop exports; a hint, never proof
SYNONYMS = [
    {"payee", "counterparty", "beneficiary", "recipient", "name", "party"},
    {"description", "details", "memo", "narrative", "reference", "purpose", "text"},
    {"amount", "value", "sum", "total"},
    {"date", "booking date", "transaction date", "posting date", "value date", "day"},
    {"email", "e-mail", "email address", "mail"},
]


def norm(name: str) -> str:
    """A column name apart from case and spaces: ` Payee`, `payee` and `PAYEE` are one column."""
    return " ".join(name.split()).casefold()


def shared_share(export: list[str], file: list[str]) -> tuple[int, int]:
    """(how many of the export's columns the file has, how many the export has), names compared by `norm`."""
    mine = {norm(c) for c in file}
    return sum(1 for c in export if norm(c) in mine), len(export)


def joins(export: list[str], file: list[str]) -> bool:
    """A file belongs to an export when it has at least half of the export's columns."""
    have, total = shared_share(export, file)
    return total > 0 and have * 2 >= total


def same_names(table: list[str], file: list[str]) -> dict[str, str]:
    """{file column: table column} for names that differ only in case or spaces, where that is unique."""
    by_t, by_f = defaultdict(list), defaultdict(list)
    for c in table:
        by_t[norm(c)].append(c)
    for c in file:
        by_f[norm(c)].append(c)
    out = {}
    for c in file:
        if c in table:
            continue
        t, f = by_t.get(norm(c), []), by_f[norm(c)]
        if len(t) == 1 and len(f) == 1 and t[0] not in file:
            out[c] = t[0]
    return out


def _filled(v) -> bool:
    return v is not None and v != ""


@dataclass
class Evidence:
    """What the shared records say about one (old, new) pair."""

    shared: int = 0  # shared records (or days) where the columns were compared and filled
    values: set = field(default_factory=set)  # the different filled values seen
    disagree: int = 0  # shared records where they differ
    example: str = ""

    @property
    def equal(self) -> bool:
        return self.disagree == 0 and self.shared >= MIN_SHARED and len(self.values) >= MIN_SHARED


def _bag(rows: list[dict], col: str) -> Counter:
    return Counter(repr(r.get(col)) for r in rows)


def compare_by_key(old_rows: list[dict], new_rows: list[dict], key: str, old: str, new: str) -> Evidence:
    """The old column in the table against the new one in the file, on the records both have (by key)."""
    table, file = defaultdict(list), defaultdict(list)
    for r in old_rows:
        table[str(r.get(key))].append(r)
    for r in new_rows:
        file[str(r.get(key))].append(r)
    ev = Evidence()
    for k in file.keys() & table.keys():
        a, b = _bag(table[k], old), _bag(file[k], new)
        filled = [r.get(new) for r in file[k] if _filled(r.get(new))]
        if a != b:
            ev.disagree += 1
            ev.example = ev.example or f"{key} {k}: {old}={table[k][0].get(old)!r}, {new}={file[k][0].get(new)!r}"
        elif filled:
            ev.shared += 1
            ev.values.update(repr(v) for v in filled)
    return ev


class ByDay:
    """Rows grouped by their day once, so that comparing several column pairs day by day does not go through all
    rows again for every day and every pair."""

    def __init__(self, rows: list[dict], day: str):
        self.rows: dict = defaultdict(list)
        for r in rows:
            if r.get(day) is not None:
                self.rows[r.get(day)].append(r)

    def shared(self, other: ByDay) -> list:
        return sorted(self.rows.keys() & other.rows.keys(), key=str)


def _grouped(rows, day: str) -> ByDay:
    return rows if isinstance(rows, ByDay) else ByDay(rows, day)


def days_with_rows(old_rows, new_rows, day: str) -> list:
    return _grouped(old_rows, day).shared(_grouped(new_rows, day))


def compare_by_day(old_rows, new_rows, day: str, old: str, new: str) -> Evidence:
    """Rows without a key: on every day both have rows, the old column's values (with their counts) equal the new
    one's. The rows may be given grouped by day already (`ByDay`)."""
    a_by, b_by = _grouped(old_rows, day), _grouped(new_rows, day)
    ev = Evidence()
    for d in a_by.shared(b_by):
        a, b = a_by.rows[d], b_by.rows[d]
        if _bag(a, old) != _bag(b, new):
            ev.disagree += 1
            ev.example = ev.example or f"{day} {d}"
        else:
            filled = [r.get(new) for r in b if _filled(r.get(new))]
            if filled:
                ev.shared += 1
                ev.values.update(repr(v) for v in filled)
    return ev


def whole_days_equal(old_rows, new_rows, day: str, mapping: dict[str, str], cols) -> bool:
    """With the mapping applied ({new: old}), every overlapping day's rows and their counts are equal."""
    back = {o: n for n, o in mapping.items()}
    a_by, b_by = _grouped(old_rows, day), _grouped(new_rows, day)
    for d in a_by.shared(b_by):
        a = Counter(tuple(repr(r.get(c)) for c in cols) for r in a_by.rows[d])
        b = Counter(tuple(repr(r.get(back.get(c, c))) for c in cols) for r in b_by.rows[d])
        if a != b:
            return False
    return True


def one_to_one(evidence: dict[tuple[str, str], Evidence]) -> dict[str, str]:
    """{new: old} for the pairs that are equal and the only equal pair of both their columns."""
    equal = [p for p, ev in evidence.items() if ev.equal]
    olds, news = Counter(o for o, _ in equal), Counter(n for _, n in equal)
    return {n: o for o, n in equal if olds[o] == 1 and news[n] == 1}


def _similar(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if any(a in s and b in s for s in SYNONYMS):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def hinted_pairs(gone: list[str], new: list[str], types: dict, positions: dict) -> list[tuple[str, str, list[str]]]:
    """The pairing to propose (old, new, why) from hints only: the same type first, then a similar name, then the
    same position. Columns of different types are never proposed as a pair."""
    out, free = [], list(new)
    for g in gone:
        cands = [n for n in free if types[("old", g)] == types[("new", n)]]
        if not cands:
            continue
        best = max(cands, key=lambda n: (_similar(g, n), -abs(positions[("old", g)] - positions[("new", n)])))
        why = ["the same type"]
        if _similar(g, best) >= 0.6:
            why.append("a similar name")
        if positions[("old", g)] == positions[("new", best)]:
            why.append("the same position")
        out.append((g, best, why))
        free.remove(best)
    return out
