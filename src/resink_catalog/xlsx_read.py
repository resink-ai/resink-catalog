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

import csv
import decimal
import functools
import io
import re
import warnings
from collections.abc import Callable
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
    _title_lines,
    read_text_notes,
)
from .xlsx_scan import SheetScan, WorkbookScan, column_letters, range_of, scan

LONG_ID_NAME = re.compile(r"card|account|iban", re.IGNORECASE)
MAX_DIGITS = 15  # Excel keeps 15 significant digits of a number


@dataclass(slots=True)
class Cell:
    kind: str  # number, date, time, duration, text, bool, error
    value: object
    fmt: str = "General"
    exact: decimal.Decimal | None = None  # a number's value, once computed


def value_of(cell: Cell) -> decimal.Decimal:
    """A number cell's exact value (computed once per cell)."""
    if cell.exact is None:
        cell.exact = exact(cell.value)
    return cell.exact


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
    low = _plain(fmt).lower()
    seconds = "s" in low.replace("[s", "")
    if "[h" in low:
        h, rest = divmod(total if seconds else round(total / 60) * 60, 3600)
        m, s = divmod(rest, 60)
        return f"{sign}{h}:{m:02d}" + (f":{s:02d}" if seconds else "")
    if "[m" in low:
        m, s = divmod(total, 60)
        return f"{sign}{m}:{s:02d}"
    return f"{sign}{total}"


def _cells(ws) -> dict[tuple[int, int], Cell]:
    out: dict[tuple[int, int], Cell] = {}
    for row in ws.iter_rows():
        for c in row:
            v = getattr(c, "value", None)
            if v is None or v == "" or not hasattr(c, "row"):
                continue
            fmt = c.number_format or "General"
            if c.data_type == "e":
                kind = "error"
            elif isinstance(v, bool):
                kind = "bool"
            elif isinstance(v, timedelta):
                kind = "duration"
            elif isinstance(v, datetime):
                kind, v = "date", _ms(v)
            elif isinstance(v, time):
                kind, v = "time", _ms(v)
            elif isinstance(v, date):
                kind, v = "date", datetime(v.year, v.month, v.day)
            elif isinstance(v, int | float):
                kind = "number"
            else:
                kind, v = "text", str(v)
            out[(c.row, c.column)] = Cell(kind, v, fmt)
    return out


def _check_counts(s: SheetScan, cells: dict) -> None:
    """The cell reader must find what the pre-scan counted, row by row and cell by cell: a program that writes the
    sheet's stored size wrong makes a reader that trusts it drop rows without a word."""
    rows = len({r for r, _ in cells})
    if rows != s.rows or len(cells) != s.cells:
        raise ReadError(
            f"sheet {s.name} could not be read completely ({s.rows} rows and {s.cells} filled cells in the file, "
            f"{rows} and {len(cells)} read): open the file in Excel or LibreOffice, save it, and import it again"
        )


def read_sheet_notes(path: Path, member: str, decisions: Decisions | None = None) -> tuple[pa.Table, list[str]]:
    """The sheet `member` of the workbook (or `Sheet/Table`, one Excel Table of a sheet with several) as an Arrow
    table, and notes. Raises ReadError when it cannot be read, NeedsAnswer when it waits for an answer."""
    import openpyxl

    decisions = decisions or Decisions()
    book = scan(path)
    sheet_name, _, table_name = member.partition("/")
    s = next((x for x in book.sheets if x.name == sheet_name), None)
    if s is None:
        raise ReadError(f"{path.name} has no sheet {sheet_name} any more")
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
        cells = _cells(ws)
    finally:
        wb.close()
    _check_counts(s, cells)
    area = None
    if table_name:
        t = next((t for t in s.tables if t.name == table_name), None)
        if t is None:
            raise ReadError(f"sheet {sheet_name} has no Excel Table {table_name} any more")
        area = range_of(t.ref)
    elif len(s.tables) == 1:
        area = None  # the sheet is the source: its title lines above the table are read as such
    notes: list[str] = []
    _book_notes(path, book, notes)
    return _read_cells(path, s, cells, area, decisions, notes)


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
    path: Path, s: SheetScan, cells: dict, area, decisions: Decisions, notes: list[str]
) -> tuple[pa.Table, list[str]]:
    if area is not None:
        r1, c1, r2, c2 = area
        cells = {k: v for k, v in cells.items() if r1 <= k[0] <= r2 and c1 <= k[1] <= c2}
    if not cells:
        raise ReadError(f"sheet {s.name} is empty")
    _merged(s, cells, area, notes)
    rows = sorted({r for r, _ in cells})
    cols = sorted({c for _, c in cells})
    first_row, last_row, first_col, last_col = rows[0], rows[-1], cols[0], cols[-1]

    def grid(render, last: int) -> list[list[str]]:
        return [[render(cells.get((r, c))) for c in range(first_col, last_col + 1)] for r in range(first_row, last + 1)]

    def plain(cell: Cell | None) -> str:
        if cell is None:
            return ""
        if cell.kind == "number":
            return _text(value_of(cell))
        if cell.kind == "date":
            return _moment_text(cell.value, True)
        return str(cell.value)

    # where the header is: the same rule as for a CSV file, on the cells as written
    scratch: list[str] = []
    rough = _csv(grid(plain, min(last_row, first_row + LOOK_LINES)))  # the header is looked for in these rows
    cut, has_header = _title_lines(rough, scratch, decisions, first_row, "row")
    top = len(rough.splitlines()) - len(cut.splitlines())
    head_row = first_row + top if has_header or top == 0 else None
    data_from = (head_row + 1) if head_row is not None else first_row
    header = {c: plain(cells.get((head_row, c))).strip() for c in cols} if head_row is not None else {}

    # each column: what its cells are, below the header
    by_col: dict[int, list[tuple[int, Cell]]] = {c: [] for c in range(first_col, last_col + 1)}
    for (r, c), cell in sorted(cells.items()):
        if r >= data_from:
            by_col[c].append((r, cell))
    errors = _errors(by_col, header, decisions, notes)
    render: dict[int, Callable[[Cell], str]] = {}
    text_cols: set[int] = set()
    extra: dict[int, tuple[str, dict[int, str]]] = {}  # column -> (added column name, {row: value})
    for c, items in by_col.items():
        name = header.get(c) or f"column {c}"
        render[c], is_text, added = _column(name, items, errors, notes)
        if is_text:
            text_cols.add(c)
        if added:
            extra[c] = added

    # the sheet as text: one line per row, an empty row an empty line; added columns right after their column
    order: list[tuple[int, str | None]] = []
    for c in range(first_col, last_col + 1):
        order.append((c, None))
        if c in extra:
            order.append((c, extra[c][0]))
    lines: list[list[str]] = []
    for r in range(first_row, last_row + 1):
        line = []
        for c, added in order:
            cell = cells.get((r, c))
            if added is None:
                if (r, c) in errors.get("empty", set()):
                    line.append("")
                elif r < data_from:
                    line.append(plain(cell))
                else:
                    line.append(render[c](cell) if cell is not None else "")
            elif r == head_row:
                line.append(added)
            else:
                line.append(extra[c][1].get(r, "") if r >= data_from else "")
        lines.append(line)
    positions = {k: i for i, k in enumerate(order)}
    facts = SheetFacts(
        text_columns={positions[(c, None)] for c in text_cols},
        hidden_lines={r - first_row for r in s.hidden_rows if first_row <= r <= last_row},
        first_row=first_row,
    )
    for c, (added, _) in extra.items():
        if added.endswith("(currency)"):
            facts.text_columns.add(positions[(c, added)])
    _hidden_notes(s, data_from, last_row, first_col, last_col, header, notes)
    table, more = read_text_notes(_csv(lines), path, decisions, facts)
    notes.extend(more)
    _digit_notes(table, by_col, header, notes)
    return table, notes


def _csv(rows: list[list[str]]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    for r in rows:
        if any(v != "" for v in r):
            w.writerow(r)
        else:
            out.write("\n")
    return out.getvalue()


def _merged(s: SheetScan, cells: dict, area, notes: list[str]) -> None:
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
        anchor = cells.get((r1, c1))
        if anchor is None or r2 == r1:
            continue
        if anchor.kind in ("text", "date"):
            for r in range(r1 + 1, r2 + 1):
                cells[(r, c1)] = anchor
            filled.append(ref)
        elif anchor.kind == "number":
            kept.append(ref)
    if filled:
        notes.append(
            f"merged cells {_list(filled)}: their label fills each row of the merge, in its own column, as Excel "
            "shows it"
        )
    if kept:
        notes.append(
            f"merged cells {_list(kept)} hold a number: it stays in the first row of the merge only, as Excel stores "
            "it once and adds it up once; the other rows are empty"
        )


def _list(xs: list[str], n: int = 5) -> str:
    return ", ".join(xs[:n]) + (f" and {len(xs) - n} more" if len(xs) > n else "")


def _ref(r: int, c: int) -> str:
    return f"{column_letters(c)}{r}"


def _errors(by_col: dict, header: dict, decisions: Decisions, notes: list[str]) -> dict[str, set]:
    """`#N/A` in a column of text or dates becomes empty, with a note. Any other error, or `#N/A` among numbers,
    makes the sheet wait: a total would be too low without anyone seeing it (Excel itself refuses such a sum).
    Returns {"empty": cells to leave empty, "text": cells to keep as their code}."""
    empty, doubt = set(), []
    for c, items in by_col.items():
        kinds = {cell.kind for _, cell in items if cell.kind != "error"}
        for r, cell in items:
            if cell.kind != "error":
                continue
            if cell.value == "#N/A" and kinds <= {"text", "date"}:
                empty.add((r, c))
            else:
                doubt.append((r, c, cell.value, header.get(c) or f"column {c}"))
    if empty:
        refs = [_ref(r, c) for r, c in sorted(empty)]
        notes.append(f"{_list(refs)} hold #N/A (not available): left empty")
    if not doubt:
        return {"empty": empty, "text": set()}
    answer = decisions.answers.get(("sheet_errors", ""))
    refs = [f"{_ref(r, c)} ({v})" for r, c, v, _ in doubt]
    if answer == "empty":
        notes.append(f"{_list(refs)} hold Excel errors: left empty, as you answered")
        return {"empty": empty | {(r, c) for r, c, _, _ in doubt}, "text": set()}
    if answer == "text":
        notes.append(f"{_list(refs)} hold Excel errors: kept as their code, as you answered")
        return {"empty": empty, "text": {(r, c) for r, c, _, _ in doubt}}
    if not decisions.ask:
        return {"empty": empty | {(r, c) for r, c, _, _ in doubt}, "text": set()}
    columns = sorted({name for *_, name in doubt})
    raise NeedsAnswer(
        {
            "kind": "sheet_errors",
            "column": None,
            "text": f"{_list(refs, 3)} hold Excel errors, so their values are not in the file"
            + (f" (in {', '.join(columns[:3])})" if columns else "")
            + ". A sum over them would be too low without anyone seeing it, and Excel itself refuses it. "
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


def _column(name: str, items: list[tuple[int, Cell]], errors: dict, notes: list[str]):
    """How the column's cells are written: (render, read as text, an added column or None)."""
    kinds = {cell.kind for r, cell in items if cell.kind != "error"}

    def base(cell: Cell) -> str:
        return cell.value if cell.kind == "error" else str(cell.value)

    if kinds == {"date"}:
        with_time = any(parse_format(cell.fmt).time for _, cell in items if cell.kind == "date") or any(
            cell.value.time() != time(0) for _, cell in items if cell.kind == "date"
        )
        return (lambda cell: _moment_text(cell.value, with_time) if cell.kind == "date" else base(cell)), False, None
    if kinds == {"time"}:
        return (lambda cell: _clock_text(cell.value) if cell.kind == "time" else base(cell)), False, None
    if kinds == {"duration"}:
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
    # text, or a mix: each cell as written; the CSV checks decide (number text, dates as text, codes)
    return (lambda cell: plain_text(cell)), False, None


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


def _digit_notes(table: pa.Table, by_col: dict, header: dict, notes: list[str]) -> None:
    """A format that shows fewer digits after the point than the values have: they are stored as they are, never
    as shown. With more than 4 (a price times a tax rate) the column is a double, under the rule for amounts."""
    names = dict(zip(_clean_names(list(header.values())), header.values(), strict=False)) if header else {}
    for c, items in by_col.items():
        nums = [(cell, value_of(cell), parse_format(cell.fmt)) for _, cell in items if cell.kind == "number"]
        fixed = [(cell, d, f) for cell, d, f in nums if f.digits is not None and not f.percent and not f.zeros]
        more = [(cell, d, f) for cell, d, f in fixed if -min(d.as_tuple().exponent, 0) > f.digits]
        if not more:
            continue
        name = header.get(c) or f"column {c}"
        cleaned = next((k for k, v in names.items() if v == name), name)
        kind = table.schema.field(cleaned).type if cleaned in table.schema.names else None
        cell, d, f = more[0]
        most = max(-min(x.as_tuple().exponent, 0) for _, x, _ in nums)
        shown = d.quantize(decimal.Decimal(1).scaleb(-f.digits), rounding=decimal.ROUND_HALF_UP)
        if kind is not None and pa.types.is_floating(kind):
            notes.append(
                f"column {name}: the sheet shows {f.digits} digits after the point, but values have up to {most} "
                f"({_text(d)} is shown as {_text(shown)}), more than an amount has; stored as a double, as Excel "
                "holds them, not as shown, so a sum agrees with Excel's"
            )
        else:
            notes.append(
                f"column {name}: the sheet shows {f.digits} digits after the point, but {len(more)} values have "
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
