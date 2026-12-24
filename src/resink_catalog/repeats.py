"""Records repeated across the files of one export (an order in two monthly Shopify exports), and corrected copies.

Pure functions on rows (lists of dicts); the catalog reads and writes the tables. The rules:

- A key is a column with an id-like name (`Name` with code-like values, `Id`, `Order ID`, `invoice_no`, ...) that is
  never empty, never a date or money column, not constant, and whose rows sharing one value are contiguous in the
  file. A record is all rows sharing one key value in one file (an order with three line items is one record).
- Copies of one record in several files must be identical, apart from the columns in `MAY_CHANGE` (status,
  refunds, fulfilment, payment, cancelling, update time). Any other difference, or a different number of lines,
  is a conflict: the file asks.
- Which copy is newer is proven only by an "updated" time in the record, or by a real period (year and month, or a
  date) in the names of both files. Identical copies need no proof: the one kept is chosen by a fixed rule, so
  the order of import does not change the result.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from pathlib import Path

# Columns a later copy of a record may legitimately change. Kept here, in one place.
MAY_CHANGE = re.compile(
    r"status|refund|fulfil|payment|paid|cancel|outstanding|updated|modified",
    re.IGNORECASE,
)
UPDATED = re.compile(r"^(updated|modified|last[ _]?(updated|modified))([ _]?(at|on|date|time))?$", re.IGNORECASE)

ID_NAME = re.compile(
    r"^(name|id|number|no\.?|#|ref|reference|(order|invoice|transaction|receipt|ticket|booking|payment|charge)"
    r"[ _-]?(id|number|no\.?|#|name|ref)?|.*[ _-](id|number|no\.?|#))$",
    re.IGNORECASE,
)
CODE = re.compile(
    r"^#?(?=[A-Za-z0-9_.\-/]*\d)[A-Za-z0-9][A-Za-z0-9_.\-/]*$"
)  # one word holding a digit: `#1138`, `INV-2026-0042`
MONEY_TEXT = re.compile(r"^\(?-?[$€£]")

# A copy of a file, by its name: `orders (1).csv`, `orders-copy.csv`, `orders_2026-10_corrected.csv`, `orders_v2.csv`
SUFFIX = re.compile(
    r"(?:\s*\(\d+\)|[ _-](?:corrected|correction|fixed|copy|final|new|updated|v\d+))$",
    re.IGNORECASE,
)
PERIOD = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])(?:[-_.]?(0[1-9]|[12]\d|3[01]))?(?!\d)")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?"
    r"|nov(?:ember)?|dec(?:ember)?)"
)
# a month by its English name and a year, either way round: `Aug 2026`, `August-2026`, `2026 Aug` (a sheet's name)
NAMED_PERIOD = re.compile(
    rf"(?<![a-z]){_MONTH}[ _.-]?((?:19|20)\d{{2}})(?!\d)|(?<!\d)((?:19|20)\d{{2}})[ _.-]?{_MONTH}(?![a-z])",
    re.IGNORECASE,
)
SHEET_NAME = re.compile(r"\.xls[xm]#", re.IGNORECASE)  # `book.xlsx#Aug 2026`: a sheet of a workbook


def base_stem(stem: str) -> str:
    """The name without copy or correction suffixes: 'orders_2026-10_corrected' -> 'orders_2026-10'."""
    while True:
        shorter = SUFFIX.sub("", stem)
        if shorter == stem or not shorter:
            return stem
        stem = shorter


def has_suffix(name: str) -> bool:
    stem = stem_of(name)
    return base_stem(stem) != stem


def stem_of(name: str) -> str:
    """A file's name without its extension; for a sheet of a workbook (`book.xlsx#Aug 2026`), the sheet's name."""
    m = SHEET_NAME.search(name)
    return name[m.end() :] if m else Path(name).stem


def period(name: str) -> tuple[int, int, int] | None:
    """The period a file name (or a sheet's) states (the last date in it), or None: digits alone are not a period.
    A sheet is often named by its month: `Aug 2026`."""
    stem = base_stem(stem_of(name))
    named = list(NAMED_PERIOD.finditer(stem))
    if named:
        m = named[-1]
        month, year = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        return int(year), MONTHS.index(month[:3].lower()) + 1, 0
    found = None
    for m in PERIOD.finditer(stem):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if d:
            try:
                dt.date(y, mo, d)
            except ValueError:
                continue
        found = (y, mo, d)
    return found


def _is_key_values(values: list) -> bool:
    if any(v is None or (isinstance(v, str) and not v.strip()) for v in values):
        return False
    if any(isinstance(v, bool | float | dt.date | dt.datetime) for v in values):
        return False
    if any(isinstance(v, str) and MONEY_TEXT.match(v.strip()) for v in values):
        return False
    return True


def _contiguous(values: list) -> bool:
    seen, last = set(), object()
    for v in values:
        if v != last:
            if v in seen:
                return False
            seen.add(v)
            last = v
    return True


def key_columns(rows: list[dict], other_values: dict[str, set]) -> tuple[str | None, str | None]:
    """(the key column, None), or (None, a column only the data suggests), or (None, None).

    `other_values`: for each column, the values the other files of the export have in it."""
    if not rows:
        return None, None
    named, suggested = None, None
    for col in rows[0]:
        values = [r[col] for r in rows]
        if not _is_key_values(values) or not _contiguous(values):
            continue
        if len(set(values) | other_values.get(col, set())) < 2:  # constant: not a key
            continue
        if ID_NAME.match(col.strip()):
            if col.strip().lower() == "name" and not all(isinstance(v, int) or CODE.match(str(v)) for v in values):
                continue  # a column called Name holding people's or products' names
            named = named or col
        elif suggested is None and all(
            isinstance(v, str) and CODE.match(v) and re.search("[A-Za-z#]", v) for v in values
        ):
            # only the data suggests it: code-like text (`K17`, `INV-0042`), never plain numbers (quantities)
            if other_values.get(col, set()) & set(values):
                suggested = col
    return named, (None if named else suggested)


def records(rows: list[dict], key: str) -> dict:
    """{key value as text: [rows]} in file order."""
    out: dict = defaultdict(list)
    for r in rows:
        out[str(r[key])].append(r)
    return out


def _comparable(row: dict, ignore: set[str]) -> tuple:
    return tuple((c, str(v)) for c, v in sorted(row.items()) if c not in ignore and not MAY_CHANGE.search(c))


def _full(row: dict, ignore: set[str]) -> tuple:
    return tuple((c, str(v)) for c, v in sorted(row.items()) if c not in ignore)


def same_record(a: list[dict], b: list[dict], ignore: set[str]) -> str:
    """'identical', 'may differ' (only in MAY_CHANGE columns) or 'conflict'."""
    if len(a) != len(b):
        return "conflict"
    if [_full(r, ignore) for r in a] == [_full(r, ignore) for r in b]:
        return "identical"
    if [_comparable(r, ignore) for r in a] == [_comparable(r, ignore) for r in b]:
        return "may differ"
    return "conflict"


def _updated(block: list[dict]) -> object | None:
    times = [v for r in block for c, v in r.items() if UPDATED.match(c.strip()) and v not in (None, "")]
    return max(times, key=str) if times else None


def choose(copies: dict[str, list[dict]], ignore: set[str]) -> tuple[str | None, str]:
    """The file whose copy of a record is kept, and why; (None, reason) when nothing proves it (a conflict, or
    copies that differ with no proof of which is newer)."""
    files = sorted(copies)
    first = copies[files[0]]
    verdicts = {same_record(first, copies[f], ignore) for f in files[1:]}
    if "conflict" in verdicts or any(
        same_record(copies[a], copies[b], ignore) == "conflict" for a in files for b in files if a < b
    ):
        return None, "the copies differ"
    if verdicts == {"identical"}:  # any fixed rule will do: the newest period, then the name
        return max(files, key=lambda f: (period(f) or (0, 0, 0), f)), "identical copies"
    times = {f: _updated(copies[f]) for f in files}
    if all(t is not None for t in times.values()) and len({str(t) for t in times.values()}) == len(files):
        best = max(files, key=lambda f: str(times[f]))
        return best, f"its update time is the latest ({times[best]})"
    periods = {f: period(f) for f in files}
    if all(periods.values()) and len(set(periods.values())) == len(files):
        best = max(files, key=lambda f: periods[f])
        return best, "its file is the latest export"
    return None, "nothing shows which copy is newer"


def multiset(rows: list[dict], ignore: set[str]) -> dict:
    out: dict = defaultdict(int)
    for r in rows:
        out[_full(r, ignore)] += 1
    return dict(out)
