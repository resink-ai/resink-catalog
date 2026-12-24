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
# Month names, by the month they name: English, German, French, Spanish, Italian and Dutch, full and as shops
# shorten them (`Aug`, `Okt`, `févr`, `Mrt`). Italian `set` and `mag` are left out: they are words of their own.
MONTH_NAMES = {
    1: "jan january januar janvier janv enero ene gennaio gen januari",
    2: "feb february februar février fevrier févr fevr febrero febbraio februari",
    3: "mar march märz maerz mär mrz mars marzo maart mrt",
    4: "apr april avril avr abril abr aprile",
    5: "may mai mayo maggio mei",
    6: "jun june juni juin junio giugno giu",
    7: "jul july juli juillet juil julio luglio lug",
    8: "aug august août aout agosto ago augustus",
    9: "sep sept september septembre septiembre setiembre settembre",
    10: "oct october oktober okt octobre octubre ottobre ott",
    11: "nov november novembre noviembre",
    12: "dec december dezember dez décembre decembre déc diciembre dic dicembre",
}
MONTH_OF = {w: m for m, words in MONTH_NAMES.items() for w in words.split()}
_MONTH = "(" + "|".join(sorted(MONTH_OF, key=len, reverse=True)) + ")"
_YEAR = r"((?:19|20)\d{2})"
_ALONE = r"(?<![^\W\d_])", r"(?![^\W\d_])"  # not inside a word (letters of any script)
# a month by its name and a year, either way round: `Aug 2026`, `August-2026`, `2026 Aug` (a sheet's name)
NAMED_PERIOD = re.compile(
    rf"{_ALONE[0]}{_MONTH}{_ALONE[1]}[ _.-]?{_YEAR}(?!\d)|(?<!\d){_YEAR}[ _.-]?{_ALONE[0]}{_MONTH}{_ALONE[1]}",
    re.IGNORECASE,
)
# a period without its year: a month by name, `8月` or `八月`, a quarter `Q3`, a week `Week 32`, `KW 32`, `wk32`
_CN = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
PERIOD_WORD = re.compile(
    rf"{_ALONE[0]}(?:{_MONTH}|q(?P<q>[1-4])|(?:week|wk|kw)[ _.-]?(?P<w>[1-9]|[1-4]\d|5[0-3])){_ALONE[1]}(?!\d)"
    rf"|(?<!\d)(?P<cm>1[0-2]|[1-9])月|(?P<cn>十[一二]?|[一二三四五六七八九])月",
    re.IGNORECASE,
)
YEAR = re.compile(rf"(?<!\d){_YEAR}(?!\d)")


def _word_period(m: re.Match, year: int) -> tuple[int, int, int] | None:
    """The period of a PERIOD_WORD match in `year`: a month (y, m, 0), a quarter as its first month (y, m, 0), a
    week as its Monday (y, m, d)."""
    if m.group("q"):
        return year, 3 * int(m.group("q")) - 2, 0
    if m.group("w"):
        try:
            d = dt.date.fromisocalendar(year, int(m.group("w")), 1)
        except ValueError:
            return None
        return d.year, d.month, d.day
    if m.group("cm"):
        return year, int(m.group("cm")), 0
    if m.group("cn"):
        return year, _CN.index(m.group("cn")) + 1, 0
    return year, MONTH_OF[m.group(1).lower()], 0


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


def period(name: str, year: int | None = None) -> tuple[int, int, int] | None:
    """The period a file name (or a sheet's) states (the last date in it), or None: digits alone are not a period.
    A file may be named by its month as well (`sales Aug 2026.csv`, `may_orders.csv`).
    A sheet is often named by its month, with its year (`Aug 2026`) or without (`Aug`, `8月`, `Q3`, `Week 32`); one
    that names none has its workbook's period (`sales_2026-08.xlsx#Sheet1` is August 2026). The
    year of such a sheet comes from the workbook's name (`sales_2026.xlsx#Aug`), otherwise from `year` (the one year
    of the dates in the sheet, when the caller knows it); otherwise the period is unknown (None), never guessed."""
    stem = base_stem(stem_of(name))
    named = list(NAMED_PERIOD.finditer(stem))
    if named:
        m = named[-1]
        month, y = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        return int(y), MONTH_OF[month.lower()], 0
    found = None
    for m in PERIOD.finditer(stem):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if d:
            try:
                dt.date(y, mo, d)
            except ValueError:
                continue
        found = (y, mo, d)
    if found:
        return found
    words = list(PERIOD_WORD.finditer(stem))
    sheet = SHEET_NAME.search(name)
    if not words:  # a sheet that names no period (`Sheet1`) has its workbook's: `sales_2026-08.xlsx`
        return period(name[: sheet.end() - 1]) if sheet else None
    own = [int(y) for y in YEAR.findall(stem)]
    book = [int(y) for y in YEAR.findall(Path(name[: sheet.start()]).stem)] if sheet else []
    years = own or book or ([year] if year else [])
    if len(set(years)) != 1:
        return None
    return _word_period(words[-1], years[0])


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


def name_years(rows_of: dict[str, list[dict]]) -> dict[str, int]:
    """{file: year} for the files and sheets named by a period without its year (`may_orders.csv`, `book.xlsx#Aug`)
    whose name (and workbook's name) states none: the one year of all dates in its rows, when they all fall in one
    year. Others are left out: their period is unknown, never guessed."""
    out = {}
    for f, rows in rows_of.items():
        if period(f) is not None or not PERIOD_WORD.search(stem_of(f)):
            continue
        years = {v.year for r in rows for v in r.values() if isinstance(v, dt.date)}
        if len(years) == 1:
            out[f] = years.pop()
    return out


def choose(copies: dict[str, list[dict]], ignore: set[str], years: dict | None = None) -> tuple[str | None, str]:
    """The file whose copy of a record is kept, and why; (None, reason) when nothing proves it (a conflict, or
    copies that differ with no proof of which is newer). `years`: the year of a sheet named by its month alone, from
    its dates (`name_years`)."""
    years = years or {}
    files = sorted(copies)
    first = copies[files[0]]
    verdicts = {same_record(first, copies[f], ignore) for f in files[1:]}
    if "conflict" in verdicts or any(
        same_record(copies[a], copies[b], ignore) == "conflict" for a in files for b in files if a < b
    ):
        return None, "the copies differ"
    if verdicts == {"identical"}:  # any fixed rule will do: the newest period, then the name
        return max(files, key=lambda f: (period(f, years.get(f)) or (0, 0, 0), f)), "identical copies"
    times = {f: _updated(copies[f]) for f in files}
    if all(t is not None for t in times.values()) and len({str(t) for t in times.values()}) == len(files):
        best = max(files, key=lambda f: str(times[f]))
        return best, f"its update time is the latest ({times[best]})"
    periods = {f: period(f, years.get(f)) for f in files}
    if all(periods.values()) and len(set(periods.values())) == len(files):
        best = max(files, key=lambda f: periods[f])
        return best, "its file is the latest export"
    return None, "nothing shows which copy is newer"


def multiset(rows: list[dict], ignore: set[str]) -> dict:
    out: dict = defaultdict(int)
    for r in rows:
        out[_full(r, ignore)] += 1
    return dict(out)
