"""Read one sheet of an Excel workbook (or one Excel Table of it) into an Arrow table, with notes.

The pre-scan (`xlsx_scan`) checks the file first. openpyxl then reads the cells in read-only mode with their saved
results (formulas are never computed). Each cell is written as text that holds its exact value, the way a careful
"Save as CSV" would, and that text goes through the same checks as a CSV file (`readers.read_text_notes`): title
lines, subtotal and Total rows, dates, number text, exact amounts. What only a sheet knows is used before that:

- a number is the double written with 15 significant digits, Excel's own precision, so `=0.1+0.2` is 0.3; it is
  written with at least the digits its format shows, so 10 shown as `10.00` is an amount;
- a date cell is a date, or a timestamp when its format shows a time or a value has one; never by one month's values;
- a duration (`[h]:mm`) keeps the text as shown (`27:30`), with an added column `<name> (seconds)`;
- a code shown with leading zeros (format `00000`) is the text shown, `00042`;
- `#N/A` in a text or date column is empty; any other error, or `#N/A` among numbers, makes the sheet wait;
- a merged number stays in the first row (Excel stores and sums it once); a merged label (text or a date) fills its
  rows, in its own column only;
- two currencies in one column add a column `<name> (currency)`.
"""

from __future__ import annotations

import bisect
import csv
import decimal
import functools
import io
import re
import warnings
from array import array
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pyarrow as pa

from .readers import (
    IDENTIFIER_NAME,
    LOOK_LINES,
    Decisions,
    NeedsAnswer,
    ReadError,
    SheetFacts,
    _clean_names,
    file_hash,
    grid_header,
    read_text_notes,
)
from .xlsx_scan import SheetScan, WorkbookScan, column_letters, range_of, scan

LONG_ID_NAME = re.compile(r"card|account|iban", re.IGNORECASE)
MAX_DIGITS = 15  # Excel keeps 15 significant digits of a number
LONG_DIGITS = re.compile(r"[-+]?\d{16,}")


@dataclass(slots=True)
class Cell:
    kind: str  # number, date, time, duration, text, bool, error; clock: a value of a day or more under `h:mm`
    value: object
    fmt: str = "General"
    exact: decimal.Decimal | None = None  # a number's value, once computed


def value_of(cell: Cell) -> decimal.Decimal:
    """A number cell's exact value (computed once per cell)."""
    if cell.exact is None:
        cell.exact = exact(cell.value)
    return cell.exact


class Grid:
    """The filled cells of a sheet, column by column: per column the row numbers, kinds, values and formats, in
    lists. An object per cell would take more than three times the memory (100,000 rows of 7 columns: 150 MB
    instead of 43). A cell becomes a `Cell` only while its column is read (`column`). Rows are added in order."""

    def __init__(self) -> None:
        self.cols: dict[int, tuple[array, list[str], list, list[str]]] = {}
        self.filled: dict[tuple[int, int], Cell] = {}  # merged labels filled down their column (`_merged`)

    def add(self, r: int, c: int, kind: str, value, fmt: str) -> None:
        col = self.cols.get(c)
        if col is None:
            col = self.cols[c] = (array("l"), [], [], [])
        col[0].append(r)
        col[1].append(kind)
        col[2].append(value)
        col[3].append(fmt)

    def __len__(self) -> int:
        return sum(len(col[0]) for col in self.cols.values()) + len(self.filled)

    def rows(self) -> list[int]:
        out: set[int] = {r for r, _ in self.filled}
        for col in self.cols.values():
            out.update(col[0])
        return sorted(out)

    def columns(self) -> list[int]:
        return sorted(set(self.cols) | {c for _, c in self.filled})

    def get(self, r: int, c: int) -> Cell | None:
        if (r, c) in self.filled:
            return self.filled[(r, c)]
        col = self.cols.get(c)
        if col is None:
            return None
        i = bisect.bisect_left(col[0], r)
        return Cell(col[1][i], col[2][i], col[3][i]) if i < len(col[0]) and col[0][i] == r else None

    def kinds(self, c: int, from_row: int = 0) -> tuple[set[str], list[tuple[int, object]]]:
        """The kinds of the column's cells from `from_row` on (errors left out), and its errors as (row, code)."""
        kinds = {cell.kind for (r, cc), cell in self.filled.items() if cc == c and r >= from_row}
        errors = []
        col = self.cols.get(c)
        if col is not None:
            rows, ks, values, _ = col
            i = bisect.bisect_left(rows, from_row)
            kinds.update(ks[i:])
            if "error" in kinds:
                errors = [(rows[j], values[j]) for j in range(i, len(rows)) if ks[j] == "error"]
        kinds.discard("error")
        return kinds, errors

    def column(self, c: int, from_row: int = 0) -> list[tuple[int, Cell]]:
        """The column's cells from `from_row` on, in order, as `Cell`s (made for this column only)."""
        col = self.cols.get(c)
        out: list[tuple[int, Cell]] = []
        if col is not None:
            rows, kinds, values, fmts = col
            i = bisect.bisect_left(rows, from_row)
            out = list(zip(rows[i:], map(Cell, kinds[i:], values[i:], fmts[i:]), strict=True))
        filled = [(r, cell) for (r, cc), cell in self.filled.items() if cc == c and r >= from_row]
        return sorted(out + filled, key=lambda x: x[0]) if filled else out

    def within(self, area) -> Grid:
        """The cells inside (first row, first column, last row, last column)."""
        r1, c1, r2, c2 = area
        out = Grid()
        for c, (rows, kinds, values, fmts) in self.cols.items():
            if c1 <= c <= c2:
                i, j = bisect.bisect_left(rows, r1), bisect.bisect_right(rows, r2)
                if j > i:
                    out.cols[c] = (rows[i:j], kinds[i:j], values[i:j], fmts[i:j])
        return out

    def release(self) -> None:
        """The cells are no longer needed: their memory is given back before the text is read."""
        self.cols.clear()
        self.filled.clear()


@dataclass
class Format:
    """What a number format shows."""

    digits: int | None = None  # digits after the point it shows, for a fixed format like `0.00`
    percent: bool = False
    zeros: int = 0  # a format of only zeros (`00000`): the width of the code it shows
    currency: str | None = None
    time: bool = False  # a date format that shows a time of day
    date: bool = False  # it shows a date (day, month or year)


def _plain(fmt: str) -> str:
    """The first section of a format, without quoted text, escapes, colours and fill characters."""
    section = re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', fmt, maxsplit=1)[0]
    section = re.sub(r'"[^"]*"', "", section)
    section = re.sub(r"\\.|_.|\*.", "", section)
    return re.sub(r"\[[^\]]*\]", lambda m: m.group(0) if m.group(0)[1:2] in "hHmMsS" else "", section)


CURRENCY_SIGNS = "$€£¥₹₩₽₺₪₫"


@functools.lru_cache(maxsize=1024)
def parse_format(fmt: str) -> Format:
    f = Format()
    if not fmt or fmt == "General":
        return f
    code = re.search(r"\[\$([^\]-]+)", fmt)
    if code and code.group(1).strip():
        f.currency = code.group(1).strip()
    else:
        quoted = "".join(re.findall(r'"([^"]*)"', fmt)) + "".join(re.findall(r"\\(.)", fmt))
        bare = _plain(fmt)
        sign = next((c for c in quoted + bare if c in CURRENCY_SIGNS), None)
        if sign:
            f.currency = sign
    plain = _plain(fmt)
    low = plain.lower()
    f.percent = "%" in plain
    f.date = "y" in low or "d" in low
    f.time = "h" in low or "s" in low or "am/pm" in low
    if re.fullmatch(r"0{2,}", plain.strip()):
        f.zeros = len(plain.strip())
    m = re.search(r"[0#?]\.([0#?]+)", plain)
    if m:
        f.digits = len(m.group(1))
    elif re.search(r"[0#?]", plain) and not f.date and not f.time:
        f.digits = 0
    return f


def exact(v) -> decimal.Decimal:
    """The value of a number cell: the double with Excel's 15 significant digits."""
    if isinstance(v, int):
        return decimal.Decimal(v)
    return decimal.Decimal(format(v, f".{MAX_DIGITS}g"))


def _text(d: decimal.Decimal) -> str:
    t = format(d, "f")
    return "0" if t in ("-0", "") else t


def _ms(v):
    """A date and time, or a time, to the millisecond (Excel's precision; the double's last bits are not a time)."""
    if isinstance(v, datetime):
        base = v.replace(microsecond=0)
        return base + timedelta(milliseconds=round(v.microsecond / 1000))
    if isinstance(v, time):
        whole = datetime.combine(date(2000, 1, 1), v)
        return _ms(whole).time()
    return v


def _moment_text(v: datetime, with_time: bool) -> str:
    if not with_time:
        return v.date().isoformat()
    t = v.strftime("%Y-%m-%d %H:%M:%S")
    return t + (f".{v.microsecond // 1000:03d}" if v.microsecond else "")


def _clock_text(v: time) -> str:
    t = v.strftime("%H:%M:%S")
    return t + (f".{v.microsecond // 1000:03d}" if v.microsecond else "")


def duration_text(d: timedelta, fmt: str) -> str:
    """A duration as a format like `[h]:mm`, `[h]:mm:ss` or `[mm]:ss` shows it."""
    ms = round(d / timedelta(milliseconds=1))
    sign, ms = ("-", -ms) if ms < 0 else ("", ms)
    total = round(ms / 1000)
    low = _plain(fmt).lower().replace("am/pm", "").replace("a/p", "")
    if "[" not in low:  # a time-of-day format (`h:mm`) on a duration: shown in full, as `[h]:mm` would
        low = re.sub(r"h+", "[h]", low, count=1) if "h" in low else re.sub(r"m+", "[m]", low, count=1)
    seconds = "s" in low.replace("[s", "")
    if "[h" in low:
        h, rest = divmod(total if seconds else round(total / 60) * 60, 3600)
        m, s = divmod(rest, 60)
        return f"{sign}{h}:{m:02d}" + (f":{s:02d}" if seconds else "")
    if "[m" in low:
        m, s = divmod(total, 60)
        return f"{sign}{m}:{s:02d}"
    return f"{sign}{total}"


def _wrapped(cell: Cell) -> str:
    """What a time-of-day format shows for a duration: the hours past the last whole day."""
    total = round(cell.value / timedelta(seconds=1)) % 86400
    h, rest = divmod(total, 3600)
    return f"{h}:{rest // 60:02d}"


def _cells(ws, epoch: datetime, max_row: int | None = None) -> Grid:
    from openpyxl.utils.datetime import to_excel

    out = Grid()
    formats: dict[int, str] = {}  # a cell's number format is its style's: looked up once per style

    def format_of(c) -> str:
        sid = getattr(c, "_style_id", None)  # openpyxl's read-only cell; without it, ask the cell each time
        if sid is None:
            return c.number_format or "General"
        fmt = formats.get(sid)
        if fmt is None:
            fmt = formats[sid] = c.number_format or "General"
        return fmt

    for row in ws.iter_rows(max_row=max_row):
        for c in row:
            v = c.value
            if v is None or v == "":
                continue
            fmt = format_of(c)
            kind_of = type(v)
            if kind_of is float or kind_of is int:  # most cells: tested first
                kind = "number"
            elif c.data_type == "e":
                kind = "error"
            elif kind_of is bool:
                kind = "bool"
            elif kind_of is timedelta:
                kind = "duration"
            elif kind_of is datetime and parse_format(fmt).time and not parse_format(fmt).date:
                # a time-of-day format (`h:mm`) on a value of one day or more: a date and time Excel shows as a time
                # only, or a duration (openpyxl makes that a day of 1900). The column decides (`_clock`)
                kind, v = "clock", to_excel(v, epoch)
            elif kind_of is datetime:
                kind, v = "date", _ms(v)
            elif kind_of is time:
                kind, v = "time", _ms(v)
            elif kind_of is date:
                kind, v = "date", datetime(v.year, v.month, v.day)
            else:
                kind, v = "text", str(v)
            out.add(c.row, c.column, kind, v, fmt)
    return out


def _check_counts(s: SheetScan, cells: Grid) -> None:
    """The cell reader must find what the pre-scan counted, row by row and cell by cell: a program that writes the
    sheet's stored size wrong makes a reader that trusts it drop rows without a word."""
    rows = len(cells.rows())
    if rows != s.rows or len(cells) != s.cells:
        raise ReadError(
            f"sheet {s.name} could not be read completely ({s.rows} rows and {s.cells} filled cells in the file, "
            f"{rows} and {len(cells)} read): open the file in Excel or LibreOffice, save it, and import it again"
        )


def read_sheet_notes(path: Path, member: str, decisions: Decisions | None = None) -> tuple[pa.Table, list[str]]:
    """The sheet `member` of the workbook (or `Sheet/Table`, one Excel Table of a sheet with several) as an Arrow
    table, and notes. Raises ReadError when it cannot be read, NeedsAnswer when it waits for an answer."""
    decisions = decisions or Decisions()
    for attempt in range(2):  # a workbook saved while it was read is read once more
        before = _identity(path)
        book, s, cells, epoch = _read_once(path, member)
        if _identity(path) == before:
            break
        if attempt:
            raise ReadError(
                f"{path.name} changed while it was read (it is being saved or copied): import it again when it is saved"
            )
    sheet_name, _, table_name = member.partition("/")
    area = None
    if table_name:
        t = next((t for t in s.tables if t.name == table_name), None)
        if t is None:
            raise ReadError(f"sheet {sheet_name} has no Excel Table {table_name} any more")
        area = range_of(t.ref)
    notes: list[str] = []
    _book_notes(path, book, notes)
    if area is not None:
        cells = cells.within(area)  # the other cells of the sheet are let go
    return _read_cells(path, s, cells, area, decisions, notes, epoch)


def _identity(path: Path) -> tuple:
    """What tells one saved version of a file from the next: its size, modification time and content hash."""
    try:
        st = path.stat()
        return st.st_size, st.st_mtime_ns, file_hash(path)
    except OSError as e:
        raise ReadError(f"cannot read file: {e}") from e


def _read_once(path: Path, member: str):
    """The pre-scan, and the cells of the sheet as openpyxl reads them, checked against each other."""
    import openpyxl

    book = scan(path)
    sheet_name, _, table_name = member.partition("/")
    s = next((x for x in book.sheets if x.name == sheet_name), None)
    if s is None:
        raise ReadError(f"{path.name} has no sheet {sheet_name} any more")
    if s.missing:
        raise ReadError(
            f"sheet {sheet_name} is listed in {path.name}, but its cells are not in the file (it is damaged)"
        )
    if s.kind != "worksheet":
        raise ReadError(f"{sheet_name} is a {s.kind}, not a sheet of data")
    if s.no_result:
        shown = ", ".join(s.no_result[:5]) + (f" and {len(s.no_result) - 5} more" if len(s.no_result) > 5 else "")
        raise ReadError(
            f"{shown} on sheet {sheet_name} {'is a formula' if len(s.no_result) == 1 else 'are formulas'} without a "
            "saved result, so the value is not in the file: open the file in Excel or LibreOffice, save it, and "
            "import it again"
        )
    try:
        with warnings.catch_warnings():  # a style it does not know is not a fault in the data
            warnings.simplefilter("ignore")
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except Exception as e:  # openpyxl raises many kinds; the pre-scan has already refused what is unsafe
        raise ReadError(f"{path.name} could not be read as an Excel workbook ({type(e).__name__}: {e})") from e
    try:
        ws = wb[sheet_name]
        ws.reset_dimensions()  # never trust the stored size: read every row there is
        epoch = wb.epoch
        cells = _cells(ws, epoch)
    finally:
        wb.close()
    _check_counts(s, cells)
    return book, s, cells, epoch


def _book_notes(path: Path, book: WorkbookScan, notes: list[str]) -> None:
    lock = [path.with_name("~$" + path.name), path.with_name("~$" + path.name[2:])]
    if any(p.exists() for p in lock):
        notes.append(f"{path.name} is open in Excel; this import has its last saved version")
    if book.macros:
        notes.append("the workbook has macros; they were not run, and the values are as last saved")
    if book.links:
        names = ", ".join(sorted({Path(x.replace("\\", "/")).name for x in book.links})[:3])
        notes.append(f"values from other workbooks ({names}) are as last saved; they are not updated from those files")


def _read_cells(
    path: Path, s: SheetScan, cells: Grid, area, decisions: Decisions, notes: list[str], epoch: datetime
) -> tuple[pa.Table, list[str]]:
    if not len(cells):
        raise ReadError(f"sheet {s.name} is empty")
    _merged(s, cells, area, notes)
    rows = cells.rows()
    cols = cells.columns()
    last_row, first_col, last_col = rows[-1], cols[0], cols[-1]
    head_row, header, top, raw, named = _header(s, cells, rows, cols, area, decisions, notes)
    data_from = head_row + 1
    if area is None and (blocks := _blocks(cells, rows, cols, head_row, data_from)):
        raise ReadError(
            f"sheet {s.name} holds {len(blocks)} tables ({_list(blocks, 4)}), so it is not read as one: make each "
            "an Excel Table (select it, then Home > Format as Table), or put each on a sheet of its own"
        )
    broken = [v for v in raw.values() if named and len(v.split()) > 1 and " ".join(v.split()) != v.strip()]
    if broken:
        notes.append(
            f"column names with a line break ({_list([repr(b) for b in broken], 3)}) are written on one line "
            f"({_list([' '.join(b.split()) for b in broken], 3)})"
        )

    # each column: what its cells are, below the header; then written as text, one column at a time
    every = range(first_col, last_col + 1)
    errors = _errors({c: cells.kinds(c, data_from) for c in every}, header, decisions, notes)
    text_cols: set[int] = set()
    extra: dict[int, tuple[str, dict[int, str]]] = {}  # column -> (added column name, {row: value})
    digits: dict[int, tuple] = {}
    empty = errors.get("empty", set())
    sheet_rows = [r for r in rows if r >= data_from]
    index = {r: i for i, r in enumerate(sheet_rows)}
    grid = [[""] * len(every) for _ in sheet_rows]  # the text of each cell, row by row
    for at, c in enumerate(every):
        items = cells.column(c, data_from)
        name = header.get(c) or f"column {c}"
        render, is_text, added = _column(name, items, errors, notes, decisions, epoch)
        if is_text:
            text_cols.add(c)
        if added:
            extra[c] = added
        for r, cell in items:
            if (r, c) not in empty:
                grid[index[r]][at] = render(cell)
        if (fact := _digit_fact(items)) is not None:
            digits[c] = fact
        del items
    cells.release()

    # the sheet as text: one line per row, empty rows left out; added columns right after their column
    order: list[tuple[int, str | None]] = []
    for c in every:
        order.append((c, None))
        if c in extra:
            order.append((c, extra[c][0]))
    positions = {k: i for i, k in enumerate(order)}
    lines: dict[int, str] = {}
    head = [added if added is not None else header.get(c, "") for c, added in order]
    if any(head):
        lines[head_row] = _line(head)
    for r, own in zip(sheet_rows, grid, strict=True):
        values = [own[c - first_col] if added is None else extra[c][1].get(r, "") for c, added in order]
        if any(v != "" for v in values):
            lines[r] = _line(values)
    del grid
    facts = SheetFacts(
        text_columns={positions[(c, None)] for c in text_cols},
        rows=list(lines),
        hidden=set(s.hidden_rows),
        render=lambda gone: "".join(v for r, v in lines.items() if r not in gone),
        header=top > 0,
    )
    for c, (added, _) in extra.items():
        if added.endswith("(currency)"):
            facts.text_columns.add(positions[(c, added)])
    _hidden_notes(s, data_from, last_row, first_col, last_col, header, notes)
    table, more = read_text_notes("".join(lines.values()), path, decisions, facts)
    notes.extend(more)
    _digit_notes(table, digits, header, notes)
    return table, notes


def _blocks(cells: Grid, rows: list[int], cols: list[int], head_row: int, data_from: int) -> list[str]:
    """Several tables on one sheet, as ranges (`A1:C5`), or [] for one. Side by side: an empty column between
    them, and they do not cover the same rows (from the header down: a title above is not a table). One above the
    other: an empty row, then a row of names only, with numbers or dates below it (one table with a blank row in
    it goes on with data, not with names)."""
    parts: list[list[int]] = [[cols[0]]]
    for c in cols[1:]:
        (parts[-1].append(c) if c == parts[-1][-1] + 1 else parts.append([c]))
    if len(parts) > 1:
        spans = []
        for part in parts:
            own = [r for c in part for r in (cells.cols[c][0] if c in cells.cols else []) if r >= head_row]
            spans.append((min(own), max(own)) if own else (0, 0))
        if len(set(spans)) > 1:
            return [f"{_ref(r1, p[0])}:{_ref(r2, p[-1])}" for (r1, r2), p in zip(spans, parts, strict=True)]
    below = [r for r in rows if r >= data_from]
    starts = [head_row] + [b for a, b in zip(below, below[1:], strict=False) if b > a + 1]
    heads = []
    for i, start in enumerate(starts[1:], 1):
        names = [cells.get(start, c) for c in cols]
        filled = [x for x in names if x is not None]
        if len(filled) < 2 or any(x.kind != "text" for x in filled):
            continue
        end = next((b for b in starts[i + 1 :]), rows[-1] + 1)
        under = [cells.get(r, c) for r in below if start < r < end for c in cols if names[cols.index(c)] is not None]
        if any(x is not None and x.kind in ("number", "date") for x in under):
            heads.append(start)
    if not heads:
        return []
    edges = [head_row, *heads, rows[-1] + 1]
    out = []
    for a, b in zip(edges, edges[1:], strict=False):
        last = max(r for r in rows if a <= r < b)
        out.append(f"{_ref(a, cols[0])}:{_ref(last, cols[-1])}")
    return out


def _plain_cell(cell: Cell | None) -> str:
    """A cell as plain text, to find the header (its exact text comes later, by column)."""
    if cell is None:
        return ""
    if cell.kind == "number":
        return _text(value_of(cell))
    if cell.kind == "date":
        return _moment_text(cell.value, True)
    if cell.kind == "clock":
        return duration_text(timedelta(days=cell.value), "[h]:mm")
    return str(cell.value)


def _header(s: SheetScan, cells: Grid, rows: list[int], cols: list[int], area, decisions: Decisions, notes: list[str]):
    """Where the header is: the same rule as for a CSV file, on the cells as written (rows, never lines). Returns
    (the header row, {column: name}, the title rows above it, {column: name as written}, whether the row names)."""
    first_row, last_row, first_col, last_col = rows[0], rows[-1], cols[0], cols[-1]
    grouped = None if area is not None else _group_header(s, cells, rows, first_col, last_col, decisions, notes)
    if grouped is not None:  # a merged header over several columns, with the names in the row below
        head_row, header = grouped
        return head_row, header, head_row - first_row, header, True
    look = range(first_row, min(last_row, first_row + LOOK_LINES) + 1)
    top = grid_header(  # columns with no cell at all (a spacer) are left out: they name nothing
        [[_plain_cell(cells.get(r, c)) for c in cols] for r in look],
        notes,
        decisions,
        first_row,
    )
    head_row = first_row + top
    raw = {c: _plain_cell(cells.get(head_row, c)) for c in cols}
    named = top > 0 or all(x.kind == "text" for x in (cells.get(head_row, c) for c in cols) if x is not None)
    header = {c: " ".join(v.split()) if named else v.strip() for c, v in raw.items()}  # `Order⏎ID` is `Order ID`
    return head_row, header, top, raw, named


def sheet_columns(path: Path, members: list[str]) -> dict[str, list[str] | None]:
    """The column names of some sheets of a workbook, from their first rows only, without asking anything (to
    group the sheets of an export when the folder is added). None for a sheet that cannot be read."""
    import openpyxl

    out: dict[str, list[str] | None] = dict.fromkeys(members)
    try:
        book = scan(path)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except Exception:  # reported when the sheet is imported
        return out
    try:
        for member in members:
            s = next((x for x in book.sheets if x.name == member and x.kind == "worksheet"), None)
            if s is None or member not in wb.sheetnames:
                continue
            try:
                ws = wb[member]
                ws.reset_dimensions()
                cells = _cells(ws, wb.epoch, max_row=FIRST_ROWS)
                if not len(cells):
                    continue
                _merged(s, cells, None, [])
                rows, cols = cells.rows()[:FIRST_ROWS], cells.columns()
                _, header, *_ = _header(s, cells, rows, cols, None, Decisions(ask=False), [])
                out[member] = [header.get(c) or "" for c in range(cols[0], cols[-1] + 1)]
            except Exception:  # one sheet that cannot be read is alone; the others are still grouped
                continue
    finally:
        wb.close()
    return out


FIRST_ROWS = 200  # the rows read to find a sheet's column names when its folder is added


def _group_header(
    s: SheetScan, cells: Grid, rows: list[int], first_col: int, last_col: int, decisions: Decisions, notes: list[str]
) -> tuple[int, dict[int, str]] | None:
    """A header in two rows: cells merged across several columns (`Customer` over B1:C1) name a group, and the row
    below names each column (`Name`, `City`). Title rows (one cell each) may be above. Returns (the lower row, the
    column names) or None. Nothing in the file shows whether the names should keep their group, so the sheet waits,
    unless the lower row alone repeats a name: then only the combined names keep the columns apart."""

    def text(r: int, c: int) -> str:
        cell = cells.get(r, c)
        return " ".join(str(cell.value).split()) if cell is not None and cell.kind == "text" else ""

    def filled(r: int) -> list[Cell]:
        return [x for x in (cells.get(r, c) for c in range(first_col, last_col + 1)) if x is not None]

    spans = [x for x in (range_of(ref) for ref in s.merged) if x and x[3] > x[1] and x[0] == x[2]]
    titles: list[int] = []
    for upper in rows[:LOOK_LINES]:
        groups = [g for g in spans if g[0] == upper and first_col <= g[1] and g[3] <= last_col and text(upper, g[1])]
        groups = [g for g in groups if not (g[1] == first_col and g[3] == last_col)]  # across all: a title
        if not groups:
            if len(filled(upper)) > 1:
                return None
            titles.append(upper)
            continue
        lower = upper + 1
        body = [r for r in rows if r > lower]
        if not body or not filled(lower) or any(c.kind != "text" for r in (upper, lower) for c in filled(r)):
            return None
        if not all(text(lower, c) for g in groups for c in range(g[1], g[3] + 1)):
            return None
        break
    else:
        return None
    group_of = {c: text(upper, g[1]) for g in groups for c in range(g[1], g[3] + 1)}
    cols = range(first_col, last_col + 1)
    up = {c: group_of.get(c) or text(upper, c) for c in cols}
    low = {c: text(lower, c) for c in cols}
    combined = {c: f"{up[c]} {low[c]}" if up[c] and low[c] and up[c] != low[c] else (up[c] or low[c]) for c in cols}
    below = {c: low[c] or up[c] for c in cols}
    merged = [f"{_ref(g[0], g[1])}:{_ref(g[2], g[3])} ({text(upper, g[1])})" for g in groups]
    names = [n for n in below.values() if n]
    repeated = sorted({n for n in names if names.count(n) > 1})
    left_out = [", ".join(str(c.value) for c in filled(r)) for r in titles if filled(r)]
    above = f"; the {len(titles)} rows above were left out: {'; '.join(map(repr, left_out))}" if left_out else ""
    if repeated:
        notes.append(
            f"the header is rows {upper} and {lower}: the merged cells {_list(merged, 3)} name groups of the columns "
            f"below. The lower row alone repeats {_list(repeated, 3)}, so each name keeps its group "
            f"({_list([combined[c] for c in cols if group_of.get(c)], 3)}){above}"
        )
        return lower, combined
    answer = decisions.answers.get(("merged_header", ""))
    if answer not in ("combine", "lower"):
        if not decisions.ask:
            return lower, combined
        raise NeedsAnswer(
            {
                "kind": "merged_header",
                "column": None,
                "text": f"The header is in two rows ({upper} and {lower}): the merged cells {_list(merged, 3)} name "
                "groups of the columns below them. Should each column name keep its group, or be the name in the "
                "lower row only?",
                "examples": [", ".join(up.values()), ", ".join(low.values())],
                "choices": [
                    {"id": "combine", "label": "keep the group: " + ", ".join(combined.values())},
                    {"id": "lower", "label": "the lower row only: " + ", ".join(below.values())},
                ],
                "recommended": None,
                "why": "both readings name every column apart; nothing in the file favours one",
            }
        )
    chosen = combined if answer == "combine" else below
    how = "each name keeps its group" if answer == "combine" else "the names are those of the lower row"
    notes.append(
        f"the header is rows {upper} and {lower}: the merged cells {_list(merged, 3)} name groups of the columns "
        f"below; {how} ({_list([chosen[c] for c in cols if group_of.get(c)], 3)}), as you answered{above}"
    )
    return lower, chosen


def _csv(rows: list[list[str]]) -> str:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue()


def _line(values: list[str]) -> str:
    """One row as `_csv` writes it; most rows need no quotes, and are joined directly (100,000 rows: 0.4 s less)."""
    joined = ",".join(values)
    if '"' in joined or "\n" in joined or "\r" in joined or joined.count(",") != len(values) - 1 or not joined:
        return _csv([values])
    return joined + "\n"


def _merged(s: SheetScan, cells: Grid, area, notes: list[str]) -> None:
    """A merged label (text or a date) fills the rows of its range, in its own column; a merged number stays in the
    first row, as Excel stores it once and SUM counts it once. Never across columns."""
    filled, kept = [], []
    for ref in s.merged:
        rg = range_of(ref)
        if rg is None:
            continue
        r1, c1, r2, c2 = rg
        if area is not None and not (area[0] <= r1 <= area[2] and area[1] <= c1 <= area[3]):
            continue
        anchor = cells.get(r1, c1)
        if anchor is None or r2 == r1:
            continue
        if anchor.kind in ("text", "date"):
            for r in range(r1 + 1, r2 + 1):
                cells.filled[(r, c1)] = anchor
            filled.append(ref)
        else:  # a number, a time, a duration, true or false, an error: stored once, as Excel does
            kept.append((ref, "time" if anchor.kind == "clock" else anchor.kind))
    if filled:
        notes.append(
            f"merged cells {_list(filled)}: their label fills each row of the merge, in its own column, as Excel "
            "shows it"
        )
    words = {"number": "a number", "time": "a time", "duration": "a duration", "bool": "true or false"}
    words["error"] = "an error"
    for kind in ("number", "time", "duration", "bool", "error"):
        refs = [ref for ref, k in kept if k == kind]
        if refs:
            notes.append(
                f"merged cells {_list(refs)} hold {words[kind]}: it stays in the first row of the merge only, as "
                "Excel stores it once"
                + (" and adds it up once" if kind in ("number", "duration") else "")
                + "; the other rows are empty"
            )


def _list(xs: list[str], n: int = 5) -> str:
    return ", ".join(xs[:n]) + (f" and {len(xs) - n} more" if len(xs) > n else "")


def _ref(r: int, c: int) -> str:
    return f"{column_letters(c)}{r}"


def _errors(by_col: dict[int, tuple], header: dict, decisions: Decisions, notes: list[str]) -> dict[str, set]:
    """`#N/A` in a column of text or dates becomes empty, with a note. Any other error, or `#N/A` among numbers,
    makes the sheet wait: a total would be too low without anyone seeing it (Excel itself refuses such a sum).
    `by_col` holds each column's kinds below the header and its errors (`Grid.kinds`).
    Returns {"empty": cells to leave empty, "text": cells to keep as their code}."""
    empty, doubt = set(), []
    for c, (kinds, errs) in by_col.items():
        for r, value in errs:
            if value == "#N/A" and kinds <= {"text", "date"}:
                empty.add((r, c))
            else:
                doubt.append((r, c, value, header.get(c) or f"column {c}"))
    if empty:
        refs = [_ref(r, c) for r, c in sorted(empty)]
        notes.append(f"{_list(refs)} hold #N/A (not available): left empty")
    if not doubt:
        return {"empty": empty, "text": set()}
    # an answer holds for the column it was given for (and the file as it is now): a new column asks again
    out = {"empty": set(empty), "text": set()}
    by_name: dict[str, list] = {}
    for d in doubt:
        by_name.setdefault(d[3], []).append(d)
    for name, cells in by_name.items():
        answer = decisions.answers.get(("sheet_errors", name))
        refs = [f"{_ref(r, c)} ({v})" for r, c, v, _ in cells]
        if answer in ("empty", "text"):
            out[answer] |= {(r, c) for r, c, _, _ in cells}
            what = "left empty" if answer == "empty" else "kept as their code"
            notes.append(f"column {name}: {_list(refs)} hold Excel errors: {what}, as you answered")
        elif not decisions.ask:
            out["empty"] |= {(r, c) for r, c, _, _ in cells}
        else:
            raise NeedsAnswer(
                {
                    "kind": "sheet_errors",
                    "column": name,
                    "text": f"Column {name}: {_list(refs, 3)} hold Excel errors, so their values are not in the "
                    "file. A sum over them would be too low without anyone seeing it, and Excel itself refuses it. "
                    "Leave them empty, or keep the error codes as text (the column becomes text)?",
                    "examples": refs[:5],
                    "choices": [
                        {"id": "empty", "label": "leave these cells empty"},
                        {"id": "text", "label": "keep the error codes as text"},
                    ],
                    "recommended": None,
                    "why": "nothing in the file shows what the values should be",
                }
            )
    return out


def _column(name: str, items: list[tuple[int, Cell]], errors: dict, notes: list[str], decisions, epoch: datetime):
    """How the column's cells are written: (render, read as text, an added column or None)."""
    kinds = {cell.kind for r, cell in items if cell.kind != "error"}
    if "clock" in kinds and kinds <= {"time", "clock"}:
        kinds = _clock(name, items, notes, decisions, epoch)
        if kinds == {"text"}:  # as Excel shows it, as you answered: text, never read again as times
            return (lambda cell: plain_text(cell)), True, None

    def base(cell: Cell) -> str:
        return cell.value if cell.kind == "error" else str(cell.value)

    if kinds == {"date"}:
        with_time = any(parse_format(cell.fmt).time for _, cell in items if cell.kind == "date") or any(
            cell.value.time() != time(0) for _, cell in items if cell.kind == "date"
        )
        return (lambda cell: _moment_text(cell.value, with_time) if cell.kind == "date" else base(cell)), False, None
    if kinds == {"time"}:
        return (lambda cell: _clock_text(cell.value) if cell.kind == "time" else base(cell)), False, None
    if kinds == {"time", "duration"}:  # times of day, and values of 24 hours or more: all are durations
        wrapped = [cell for _, cell in items if cell.kind == "duration"]
        for _, cell in items:
            if cell.kind == "time":
                t = cell.value
                cell.kind = "duration"
                cell.value = timedelta(hours=t.hour, minutes=t.minute, seconds=t.second, microseconds=t.microsecond)
        notes.append(
            f"column {name}: the format shows times of day ({wrapped[0].fmt}), but {len(wrapped)} "
            f"{'value is' if len(wrapped) == 1 else 'values are'} 24 hours or more (Excel shows "
            f"{_wrapped(wrapped[0])} for {duration_text(wrapped[0].value, wrapped[0].fmt)}), so the column holds "
            "durations"
        )
        kinds = {"duration"}
    if kinds == {"duration"}:
        if any("[" not in cell.fmt for _, cell in items if cell.kind == "duration") and not any(
            "durations" in n and f"column {name}:" in n for n in notes
        ):
            first = next(cell for _, cell in items if cell.kind == "duration" and "[" not in cell.fmt)
            notes.append(
                f"column {name}: the format shows times of day ({first.fmt}), but values are 24 hours or more "
                f"(Excel shows {_wrapped(first)} for {duration_text(first.value, first.fmt)}), so the column holds "
                "durations"
            )
        added = f"{name} (seconds)"
        secs = {}
        whole = True
        for r, cell in items:
            if cell.kind == "duration":
                ms = round(cell.value / timedelta(milliseconds=1))
                whole = whole and ms % 1000 == 0
                secs[r] = ms
        values = {r: str(ms // 1000) if whole else _text(decimal.Decimal(ms) / 1000) for r, ms in secs.items()}
        fmt = next(cell.fmt for _, cell in items if cell.kind == "duration")
        notes.append(
            f"column {name}: durations, kept as shown ({duration_text(items[0][1].value, fmt)}); the added column "
            f"{added} holds each one in {'whole seconds' if whole else 'seconds'}, to add up"
        )
        return (
            (lambda cell: duration_text(cell.value, cell.fmt) if cell.kind == "duration" else base(cell)),
            True,
            (
                added,
                values,
            ),
        )
    if kinds == {"bool"}:
        return (lambda cell: ("true" if cell.value else "false") if cell.kind == "bool" else base(cell)), False, None
    if kinds == {"number"}:
        return _numbers(name, items, notes)
    # text, or a mix: each cell as written; the CSV checks decide (number text, dates as text, codes). A code
    # Excel holds as text with more than 15 digits (a tracking number) stays text: as a number it would lose digits
    long = [cell.value for _, cell in items if cell.kind == "text" and LONG_DIGITS.fullmatch(cell.value.strip())]
    if long:
        notes.append(
            f"column {name}: codes of more than {MAX_DIGITS} digits, held as text in Excel ({long[0].strip()}): "
            "kept as text"
        )
    return (lambda cell: plain_text(cell)), bool(long), None


PLAUSIBLE_DATE = 20000  # a serial of 20000 or more is a day in 1954 or later (1958 in a 1904 workbook)
LONGEST_DURATION = 1000  # days: a duration under a time-of-day format is shorter than this


def _clock(name: str, items: list[tuple[int, Cell]], notes: list[str], decisions, epoch: datetime) -> set[str]:
    """A time-of-day format (`h:mm`) on values of one day or more. Values that are all plausible dates are dates
    with times Excel shows as times only (a till or booking export); values all under 1000 days, with times of day,
    are durations; any other mix waits. Changes the cells' kinds; returns the column's kinds."""
    from openpyxl.utils.datetime import from_excel

    clocks = [cell for _, cell in items if cell.kind == "clock"]
    times = [cell for _, cell in items if cell.kind == "time"]
    if not times and all(cell.value >= PLAUSIBLE_DATE for cell in clocks):
        answer = "dates"
    elif all(cell.value < LONGEST_DURATION for cell in clocks):
        answer = "durations"
    else:
        answer = decisions.answers.get(("sheet_clock", name))
        if answer not in ("dates", "durations", "text"):
            if not decisions.ask:
                answer = "text"
            else:
                big = next(c for c in clocks if c.value >= LONGEST_DURATION)
                small = next((c for c in clocks if c.value < LONGEST_DURATION), None)
                shown = [_wrapped_time(c) for c in times[:1]] + ([_days(small)] if small else []) + [_days(big)]
                raise NeedsAnswer(
                    {
                        "kind": "sheet_clock",
                        "column": name,
                        "text": f"Column {name}: the format shows times of day ({big.fmt}), but the cells hold "
                        f"values of different sizes ({'; '.join(shown)}). Some look like dates with times, others "
                        "like times or lengths of time, so nothing shows what the column holds. Which is it?",
                        "examples": shown,
                        "choices": [
                            {
                                "id": "dates",
                                "label": "dates with times (a value under one day is a time on Excel's first day)",
                            },
                            {"id": "durations", "label": "lengths of time (a date becomes its hours since 1900)"},
                            {"id": "text", "label": "text as Excel shows it (12:00; the dates are not kept)"},
                        ],
                        "recommended": None,
                        "why": "the values hold dates and smaller values in one column",
                    }
                )
        notes.append(
            f"column {name}: the format shows times of day, and the values are of different sizes: "
            f"read as {'text as Excel shows it' if answer == 'text' else answer}, as you answered"
        )
    if answer == "dates":
        for _, cell in items:
            if cell.kind == "clock":
                cell.kind, cell.value = "date", _ms(from_excel(cell.value, epoch))
            elif cell.kind == "time":
                t = cell.value
                cell.kind, cell.value = (
                    "date",
                    epoch.replace(hour=t.hour, minute=t.minute, second=t.second, microsecond=t.microsecond),
                )
        if not times:
            notes.append(
                f"column {name}: Excel shows only the time ({clocks[0].fmt}), but the cells hold the date as well "
                f"({_moment_text(items[0][1].value, True)}): kept as dates with times"
            )
        return {"date"}
    if answer == "text":
        for _, cell in items:
            if cell.kind == "clock":
                cell.kind, cell.value = "text", _wrapped(Cell("duration", timedelta(days=cell.value)))
            elif cell.kind == "time":
                cell.kind, cell.value = "text", _wrapped_time(cell)
        return {"text"}
    for _, cell in items:
        if cell.kind == "clock":
            cell.kind, cell.value = "duration", timedelta(days=cell.value)
    return {k for k in ("time", "duration") if any(c.kind == k for _, c in items)}


def _days(cell: Cell) -> str:
    return f"{cell.value:g} days"


def _wrapped_time(cell: Cell) -> str:
    t = cell.value
    return f"{t.hour}:{t.minute:02d}"


def plain_text(cell: Cell) -> str:
    if cell.kind == "number":
        return _text(_shown_digits(value_of(cell), parse_format(cell.fmt)))
    if cell.kind == "date":
        return _moment_text(cell.value, cell.value.time() != time(0) or parse_format(cell.fmt).time)
    if cell.kind == "time":
        return _clock_text(cell.value)
    if cell.kind == "duration":
        return duration_text(cell.value, cell.fmt)
    if cell.kind == "bool":
        return "true" if cell.value else "false"
    return str(cell.value)


def _shown_digits(d: decimal.Decimal, f: Format) -> decimal.Decimal:
    """The value with at least the digits after the point its format shows (10 shown as 10.00): the same value."""
    shown = f.digits
    if shown is None:
        return d
    if f.percent:
        shown += 2
    if 0 < shown <= 4 and -d.as_tuple().exponent < shown:
        return d.quantize(decimal.Decimal(1).scaleb(-shown))
    return d


def _numbers(name: str, items: list[tuple[int, Cell]], notes: list[str]):
    nums = [(r, cell, value_of(cell), parse_format(cell.fmt)) for r, cell in items if cell.kind == "number"]
    formats = [f for *_, f in nums]
    if formats and all(f.zeros for f in formats) and all(d == d.to_integral_value() and d >= 0 for _, _, d, _ in nums):
        width = formats[0].zeros
        notes.append(
            f"column {name}: codes shown with leading zeros (format {'0' * width}), kept as text as shown "
            f"({str(int(nums[0][2])).zfill(width)})"
        )
        return (lambda cell: str(int(value_of(cell))).zfill(parse_format(cell.fmt).zeros)), True, None
    long = [  # a whole number written as a double: Excel kept 15 of its digits (an integer in the file is whole)
        d
        for _, cell, d, _ in nums
        if isinstance(cell.value, float) and d == d.to_integral_value() and len(str(abs(int(d)))) > MAX_DIGITS
    ]
    as_text = False
    if long:
        as_text = bool(IDENTIFIER_NAME.search(name) or LONG_ID_NAME.search(name))
        notes.append(
            f"column {name}: Excel keeps {MAX_DIGITS} digits, so the last digits of values like {_text(long[0])} "
            "were lost in the file itself; in Excel, type such numbers as text"
            + ("; stored as text, as Excel shows them, since they are codes" if as_text else "")
        )
    if any(f.percent for f in formats):
        example = next(d for _, _, d, f in nums if f.percent)
        notes.append(
            f"column {name}: percentages, stored as fractions ({_text((example * 100).normalize())}% is "
            f"{_text(example)})"
        )
    signs = sorted({f.currency for f in formats if f.currency})
    added = None
    if len(signs) == 1:
        notes.append(f"column {name}: amounts in {signs[0]}, from the cell format")
    elif len(signs) > 1:
        cname = f"{name} (currency)"
        added = (cname, {r: (f.currency or "") for r, _, _, f in nums})
        notes.append(
            f"column {name}: amounts in {' and '.join(signs)}, from the cell formats; they are never added up as one "
            f"number, so the added column {cname} says each row's currency"
        )

    def render(cell: Cell) -> str:
        if cell.kind != "number":
            return cell.value if cell.kind == "error" else str(cell.value)
        return _text(_shown_digits(value_of(cell), parse_format(cell.fmt)))

    return render, as_text, added


def _digit_fact(items: list[tuple[int, Cell]]) -> tuple | None:
    """For `_digit_notes`: (how many values have more digits than their format shows, the first of them, its
    format, the most digits in the column), or None when no value has more."""
    fixed = {}  # the column's formats that show a fixed number of digits
    for fmt in {cell.fmt for _, cell in items if cell.kind == "number"}:
        f = parse_format(fmt)
        if f.digits is not None and not f.percent and not f.zeros:
            fixed[fmt] = f
    if not fixed:
        return None
    more = [
        (d, fixed[cell.fmt])
        for _, cell in items
        if cell.kind == "number" and cell.fmt in fixed
        for d in (value_of(cell),)
        if -min(d.as_tuple().exponent, 0) > fixed[cell.fmt].digits
    ]
    if not more:
        return None
    nums = [value_of(cell) for _, cell in items if cell.kind == "number"]
    return len(more), more[0][0], more[0][1], max(-min(d.as_tuple().exponent, 0) for d in nums)


def _digit_notes(table: pa.Table, facts: dict[int, tuple], header: dict, notes: list[str]) -> None:
    """A format that shows fewer digits after the point than the values have: they are stored as they are, never
    as shown. With more than 4 (a price times a tax rate) the column is a double, under the rule for amounts."""
    names = dict(zip(_clean_names(list(header.values())), header.values(), strict=False)) if header else {}
    for c, (count, d, f, most) in facts.items():
        name = header.get(c) or f"column {c}"
        cleaned = next((k for k, v in names.items() if v == name), name)
        kind = table.schema.field(cleaned).type if cleaned in table.schema.names else None
        shown = d.quantize(decimal.Decimal(1).scaleb(-f.digits), rounding=decimal.ROUND_HALF_UP)
        if kind is not None and pa.types.is_floating(kind):
            notes.append(
                f"column {name}: the sheet shows {f.digits} digits after the point, but values have up to {most} "
                f"({_text(d)} is shown as {_text(shown)}), more than an amount has; stored as a double, as Excel "
                "holds them, not as shown, so a sum agrees with Excel's"
            )
        else:
            notes.append(
                f"column {name}: the sheet shows {f.digits} digits after the point, but {count} values have "
                f"more ({_text(d)} is shown as {_text(shown)}); they are stored as they are, not as shown"
            )


def _hidden_notes(
    s: SheetScan, data_from: int, last_row: int, first_col: int, last_col: int, header: dict, notes: list[str]
) -> None:
    rows = [r for r in s.hidden_rows if data_from <= r <= last_row]
    if rows:
        notes.append(
            ("row " if len(rows) == 1 else "rows ")
            + _list([str(r) for r in rows], 8)
            + (" is" if len(rows) == 1 else " are")
            + " hidden in Excel: imported, as hiding is only a view"
        )
    cols = sorted({c for a, b in s.hidden_cols for c in range(a, b + 1) if first_col <= c <= last_col})
    if cols:
        shown = [header.get(c) or column_letters(c) for c in cols]
        notes.append(
            f"{'column' if len(cols) == 1 else 'columns'} {_list(shown)} {'is' if len(cols) == 1 else 'are'} hidden "
            "in Excel: imported, as hiding is only a view"
        )
