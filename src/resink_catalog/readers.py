"""Turn a data file into an Arrow table. CSV goes through DuckDB's sniffer; Parquet is read directly."""

from __future__ import annotations

import codecs
import csv
import decimal
import hashlib
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

CSV_SUFFIXES = {".csv", ".tsv", ".txt"}
PARQUET_SUFFIXES = {".parquet"}
SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".db3"}
SQLITE_MAGIC = b"SQLite format 3\x00"
THOUSANDS = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$")
GENERATED = re.compile(r"^column\d+$")


class ReadError(Exception):
    """The file could not be turned into a table; the message is shown to the user."""


class NeedsAnswer(Exception):
    """The file can be read, but not without a guess: it waits for the user's answer to `question`.

    `question` is a dict: kind, column, text, examples (values from the file), choices (each an `id` and a
    `label`), recommended (a choice id) and why (the reason for the recommendation)."""

    def __init__(self, question: dict):
        super().__init__(question["text"])
        self.question = question


@dataclass
class Decisions:
    """What the importer may use to settle a doubt without asking.

    answers: the user's earlier answers for this source and its group, {(kind, column): choice id}.
    siblings: the other files of the same repeated export (newest name first), read only when needed.
    ask: False to never raise NeedsAnswer (reading column names only): the file is read as DuckDB reads it."""

    answers: dict = dc_field(default_factory=dict)
    siblings: Callable[[], list[Path]] = lambda: []
    ask: bool = True
    used: dict = dc_field(default_factory=dict)  # filled while reading: {column: how its date order was decided}


def is_sqlite_file(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def detect_format(path: Path) -> str | None:
    """csv, parquet or sqlite (by suffix; a `.db` file must also carry the SQLite header), else None."""
    suffix = path.suffix.lower()
    if suffix in CSV_SUFFIXES:
        return "csv"
    if suffix in PARQUET_SUFFIXES:
        return "parquet"
    if suffix in SQLITE_SUFFIXES and is_sqlite_file(path):
        return "sqlite"
    return None


# What a user may expect add-folder to import but it does not (yet): reported as skipped, with the reason.
SKIP_REASONS = {
    ".xlsx": "spreadsheet: export it as CSV",
    ".xlsm": "spreadsheet: export it as CSV",
    ".xls": "spreadsheet: export it as CSV",
    ".ods": "spreadsheet: export it as CSV",
    ".json": "JSON is not supported yet: export it as CSV or Parquet",
    ".jsonl": "JSON lines are not supported yet: export them as CSV or Parquet",
    ".ndjson": "JSON lines are not supported yet: export them as CSV or Parquet",
    ".avro": "Avro is not supported yet: export it as Parquet",
    ".orc": "ORC is not supported yet: export it as Parquet",
    ".feather": "Feather is not supported yet: export it as Parquet",
    ".arrow": "Arrow files are not supported yet: export them as Parquet",
    ".duckdb": "a DuckDB database is not supported (SQLite and Parquet are)",
    ".mdb": "an Access database is not supported: export its tables as CSV",
    ".accdb": "an Access database is not supported: export its tables as CSV",
    ".sql": "an SQL dump is not read: load it into SQLite and add that file",
    ".xml": "XML is not supported: export it as CSV",
    ".gz": "compressed: unpack it first",
    ".zip": "an archive: unpack it first",
    ".bz2": "compressed: unpack it first",
    ".xz": "compressed: unpack it first",
    ".zst": "compressed: unpack it first",
    ".7z": "an archive: unpack it first",
    ".tar": "an archive: unpack it first",
    ".tgz": "an archive: unpack it first",
}


def skip_reason(path: Path) -> str | None:
    """Why add-folder does not import this file, or None when it is not a data file at all (a README, an image)."""
    suffix = path.suffix.lower()
    if suffix in SQLITE_SUFFIXES:
        return f"a {suffix} file without the SQLite header: not a SQLite database"
    return SKIP_REASONS.get(suffix)


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode(raw: bytes) -> str:
    """Text of a file in an unknown encoding: BOMs first, then UTF-8, else Windows-1252 (a Latin-1 superset)."""
    if raw.startswith(codecs.BOM_UTF8):
        return raw[len(codecs.BOM_UTF8) :].decode("utf-8")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1252")
        except UnicodeDecodeError:
            return raw.decode("latin-1")


def _clean_names(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for i, n in enumerate(names):
        n = n.strip() or f"column_{i + 1}"
        if n in seen:
            seen[n] += 1
            n = f"{n}_{seen[n]}"
        else:
            seen[n] = 1
        out.append(n)
    return out


HEAD_BYTES = 256 * 1024  # what add-folder reads of a CSV to learn its columns


def csv_columns(path: Path) -> list[str]:
    """The column names of a CSV, from its first lines only (add-folder and scan must not read every file in full).
    A file whose first lines cannot tell is read in full."""
    try:
        with path.open("rb") as f:
            raw = f.read(HEAD_BYTES + 1)
    except OSError as e:
        raise ReadError(f"cannot read file: {e}") from e
    if len(raw) > HEAD_BYTES:  # cut at the last whole line (a decoding error in the cut part is ignored)
        raw = raw[: raw.rfind(b"\n") + 1] or raw[:HEAD_BYTES]
        try:
            return read_csv_notes(path, _raw=raw, decisions=Decisions(ask=False))[0].schema.names
        except ReadError:
            pass
    return read_csv_notes(path, decisions=Decisions(ask=False))[0].schema.names


# DuckDB errors that are about the file's content; any other (a busy connection, memory) is not the file's fault
DATA_ERRORS = (
    duckdb.InvalidInputException,
    duckdb.ConversionException,
    duckdb.ParserException,
    duckdb.OutOfRangeException,
    duckdb.InvalidTypeException,
    duckdb.TypeMismatchException,
)


def _duck_csv(path: Path, **options) -> pa.Table:
    """Read a CSV with a connection of its own: DuckDB's module-level functions share one default connection, and
    two reads at the same time (two requests of the web UI) would fail with "connection is busy"."""
    con = duckdb.connect()
    try:
        return con.read_csv(str(path), **options).to_arrow_table()
    finally:
        con.close()


ZERO_OFFSET = re.compile(r"(\+00(:?00)?|Z)\s*$")


def read_csv(path: Path, _raw: bytes | None = None, decisions: Decisions | None = None) -> pa.Table:
    return read_csv_notes(path, _raw, decisions)[0]


def read_csv_notes(
    path: Path, _raw: bytes | None = None, decisions: Decisions | None = None
) -> tuple[pa.Table, list[str]]:
    """The CSV as an Arrow table, and notes on what was changed to make it importable. Raises NeedsAnswer when the
    file cannot be read without a guess (see `Decisions`)."""
    decisions = decisions or Decisions()
    notes: list[str] = []
    try:
        text = _decode(path.read_bytes() if _raw is None else _raw)
    except OSError as e:
        raise ReadError(f"cannot read file: {e}") from e
    if not text.strip():
        raise ReadError("the file is empty")
    with tempfile.TemporaryDirectory() as tmp:
        utf8 = Path(tmp) / "data.csv"  # DuckDB reads UTF-8 only without extensions; transcode once

        def parse(content: str) -> pa.Table:
            utf8.write_text(content, encoding="utf-8", newline="")
            return _duck_csv(utf8, sample_size=-1, ignore_errors=False)

        text, header = _title_lines(text, notes, decisions)
        if header:  # the header row was found below title lines: it is the header, whatever the sniffer thinks

            def parse(content: str) -> pa.Table:
                utf8.write_text(content, encoding="utf-8", newline="")
                return duckdb.read_csv(str(utf8), sample_size=-1, ignore_errors=False, header=True).to_arrow_table()

        try:
            table = parse(text)
        except duckdb.Error as e:
            # `\r\r\n` is what a CRLF file becomes after one more text-mode newline translation (Windows tools do
            # this), and DuckDB's sniffer fails on it for a file without data rows. It is repaired only in a file
            # with no quote character, where every such sequence is a record separator. With quotes it could be
            # inside a value, so the file is refused rather than imported with altered data.
            msg = str(e).splitlines()[0].replace(str(utf8), path.name)
            if not isinstance(e, DATA_ERRORS):  # not about the file: never reported as an unreadable CSV
                raise ReadError(
                    f"the file could not be read because of an internal error, not a fault in the file ({msg}); "
                    "import it again"
                ) from e
            if "\r\r" not in text:
                raise ReadError(f"not a readable CSV: {msg}") from e
            if '"' in text:
                raise ReadError(
                    "not a readable CSV: it has doubled carriage returns (`\\r\\r\\n` line endings) and quoted "
                    "values, so they cannot be told from data; save it again with ordinary line endings"
                ) from e
            try:
                table = parse(re.sub(r"\r{2,}\n", "\r\n", text))
            except duckdb.Error:
                raise ReadError(f"not a readable CSV: {msg}") from e
        table = _total_row(table, text, parse, notes, decisions)
        table = _keep_offsets(table, utf8, notes)
        table = _settle_dates(table, utf8, path, notes, decisions)
    if table.num_columns == 0:
        raise ReadError("the file is empty")
    if table.num_columns == 1 and re.search(r"[,;\t|]", table.schema.names[0]):
        # The sniffer gave up (for example rows with different numbers of fields) and read each line as one value.
        raise ReadError("could not detect the delimiter; check that every row has the same number of fields")
    table = _drop_empty_generated_columns(table)
    table = _fix_thousands(table)
    table = _empty_quoted_cells(table, notes)
    names = _clean_names(table.schema.names)
    return table.rename_columns(names), notes


def _empty_quoted_cells(table: pa.Table, notes: list[str]) -> pa.Table:
    """A cell that is exactly `""` is an empty quoted value, which standard CSV reads as no value. DuckDB's sniffer
    finds no quote character in a file where only a few cells are quoted (a one-column file whose nulls were
    written as `""`), and then keeps the two quote characters as text. Those cells become null, and it is noted."""
    for i, field in enumerate(table.schema):
        if not pa.types.is_string(field.type):
            continue
        col = table.column(i)
        hits = pc.sum(pc.equal(col, '""').fill_null(False)).as_py() or 0
        if hits:
            table = table.set_column(i, field.name, pc.if_else(pc.equal(col, '""'), pa.scalar(None, pa.string()), col))
            notes.append(
                f'column {field.name}: {hits} cells were exactly "" (an empty quoted value) and were read as null'
            )
    return table


def _keep_offsets(table: pa.Table, utf8: Path, notes: list[str]) -> pa.Table:
    """DuckDB reads `2017-09-10 09:50:00+03` as an instant and converts it to UTC, so the wall clock of the file is
    lost. A column whose values carry an offset other than UTC keeps its text exactly instead."""
    cols = [f.name for f in table.schema if pa.types.is_timestamp(f.type) and f.type.tz]
    if not cols:
        return table
    raw = _duck_csv(utf8, sample_size=-1, dtype=dict.fromkeys(cols, "VARCHAR"))
    for name in cols:
        values = [v for v in raw.column(name).to_pylist() if v not in (None, "")]
        if all(ZERO_OFFSET.search(v) for v in values):
            continue  # every value is UTC: the instant is the wall clock
        table = table.set_column(table.schema.get_field_index(name), name, raw.column(name))
        example = next(v for v in values if not ZERO_OFFSET.search(v))
        notes.append(
            f"column {name}: the values carry a UTC offset (for example {example!r}), "
            "which an Iceberg timestamp cannot keep; stored as text, exactly as in the file"
        )
    return table


# ------------------------------------------------------------------ title lines above the table

LOOK_LINES = 30  # the first lines looked at for title lines and the header
DATE_TEXT = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}([ T].*)?$")


def _typed(v: str) -> bool:
    """A cell that a header never is: a number, number-like text or a date."""
    return _number(v) is not None or bool(DATE_TEXT.match(v.strip()))


def _cells(line: str, sep: str) -> list[str] | None:
    try:
        rows = list(csv.reader([line.rstrip("\r\n")], delimiter=sep))
    except csv.Error:
        return None
    return rows[0] if len(rows) == 1 else []


def _title_lines(text: str, notes: list[str], decisions) -> tuple[str, bool]:
    """A report saved from a spreadsheet often has title lines above its table (`Stock count - 31 Oct 2026,,,`).
    A later row is taken as the header only when every line above it is clearly not data (empty, or a single filled
    cell, or at most a quarter of the cells filled), it is all distinct text, and the rows below it have its width
    and, in at least one column, values a header never has (numbers or dates). The skipped lines are quoted in a
    note. When the rows below are text only, so that the first line could be the header as well, the file asks.
    A file whose first line is its header is read as before. Returns the text from the header on, and whether a
    header was found this way."""
    lines = text.splitlines(keepends=True)[:LOOK_LINES]
    if len(lines) < 3 or any('"' in line and line.count('"') % 2 for line in lines):  # a value over several lines
        return text, False
    best = None
    for sep in ",;\t|":
        rows = [_cells(line, sep) for line in lines]
        if any(r is None for r in rows):
            continue
        widths = [len(r) for r in rows if any(c.strip() for c in r)]
        width = max(set(widths), key=widths.count) if widths else 0
        if width >= 2 and widths.count(width) * 5 >= len(widths) * 4 and (best is None or width > best[1]):
            best = sep, width, rows
    if best is None:
        return text, False
    sep, width, rows = best

    def filled(r: list[str]) -> int:
        return sum(1 for c in r if c.strip())

    top = 0
    while top < len(rows) and (filled(rows[top]) <= 1 or filled(rows[top]) * 4 <= width):
        top += 1
    if top == 0 or top >= len(rows) - 1 or not any(filled(r) for r in rows[:top]):
        return text, False  # no title line (only empty lines are left to the reader, as before)
    head = rows[top]
    names = [c.strip() for c in head]
    if len(head) != width or not all(names) or len(set(names)) != len(names) or any(_typed(n) for n in names):
        return text, False
    below = [r for r in rows[top + 1 :] if filled(r)]
    if not below or any(len(r) != width for r in below):
        return text, False
    data = below[:-1] if TOTAL_LABEL.match(next((c.strip() for c in below[-1] if c.strip()), "")) else below
    proof = [
        names[i]
        for i in range(width)
        if any(r[i].strip() for r in data) and all(_typed(r[i]) for r in data if r[i].strip())
    ]
    skipped = [", ".join(c.strip() for c in r if c.strip()) for r in rows[:top]]
    shown = "; ".join(repr(t) for t in skipped if t)
    if not proof:
        answer = decisions.answers.get(("header", ""))
        if answer is None:
            if not decisions.ask:
                return text, False
            raise NeedsAnswer(
                {
                    "kind": "header",
                    "column": None,
                    "text": f"The file starts with {top} lines that look like a title ({shown}), then a row that "
                    f"could be the header (line {top + 1}: {', '.join(names[:6])}). The rows below are text only, so "
                    "nothing shows which row is the header. Which is it?",
                    "examples": [line.rstrip("\r\n") for line in lines[: top + 2]],
                    "choices": [
                        {"id": "below", "label": f"line {top + 1} is the header: leave out the lines above it"},
                        {"id": "first", "label": "line 1 is the header: read the file as it is"},
                    ],
                    "recommended": None,
                    "why": "the rows below have no numbers or dates that a header never has",
                }
            )
        if answer != "below":
            return text, False
        why = "as you answered"
    else:
        why = f"the rows below it fit its {width} columns and hold numbers or dates in {', '.join(proof[:3])}"
    notes.append(f"the header is line {top + 1} ({why}); the {top} lines above it were left out: {shown}")
    return "".join(text.splitlines(keepends=True)[top:]), True


# ------------------------------------------------------------------ a Total row at the end of a report

TOTAL_LABEL = re.compile(r"^(grand )?totals?:?$|^sum$", re.IGNORECASE)
NUMBER_TEXT = re.compile(r"^(\()?(-)?[$€£]?(-)?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?(\))?$")


def _number(v) -> decimal.Decimal | None:
    """A number, or number-like text (`$1,234.50`, `($45.00)`), only to check a total; None otherwise."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float | decimal.Decimal):
        return decimal.Decimal(str(v))
    if not isinstance(v, str):
        return None
    m = NUMBER_TEXT.match(v.strip())
    if not m or bool(m.group(1)) != bool(m.group(7)):
        return None
    n = decimal.Decimal(m.group(4).replace(",", "") + (m.group(6) or ""))
    return -n if (m.group(1) or m.group(2) or m.group(3)) else n


def _total_check(table: pa.Table) -> tuple[str, str, list[str]] | None:
    """For a last row labelled as a total: (its label column, 'match' or 'mismatch' or 'unchecked', a description of
    what was compared). None when the last row is not labelled as a total: its first filled cell is not `Total` (or
    `Totals`, `Grand total`, `Sum`), or another filled cell is not a number (a row with a name or an e-mail is data)."""
    if table.num_rows < 3:  # a total of one row proves nothing
        return None
    last = table.slice(table.num_rows - 1).to_pylist()[0]
    filled = [(c, v) for c, v in last.items() if v is not None and v != ""]
    if not filled or not isinstance(filled[0][1], str) or not TOTAL_LABEL.match(filled[0][1].strip()):
        return None
    label = filled[0][0]
    cells = {c: _number(v) for c, v in filled[1:]}
    if any(n is None for n in cells.values()):
        return None
    if not cells:
        return label, "unchecked", ["the row has no numbers to check"]
    above = table.slice(0, table.num_rows - 1)
    seen: list[str] = []
    for c, total in cells.items():
        values = [_number(v) if v not in (None, "") else decimal.Decimal(0) for v in above.column(c).to_pylist()]
        if any(v is None for v in values):
            return label, "unchecked", [f"{c} holds values that are not numbers"]
        got = sum(values, decimal.Decimal(0))
        if abs(got - total) >= decimal.Decimal("0.005"):
            return label, "mismatch", [f"{c}: {last[c]} in the row, {got} in the rows above"]
        seen.append(f"{c} {last[c]}")
    return label, "match", seen


def _total_row(table: pa.Table, text: str, parse: Callable[[str], pa.Table], notes: list[str], decisions) -> pa.Table:
    """A report's last row labelled `Total` is not data. It is left out when its numbers equal the sums of the rows
    above (and a note says so); when they do not, or cannot be checked, the file asks. The file is read again
    without the row, so a column the label made text (a date column) gets its type."""
    found = _total_check(table)
    if found is None:
        return table
    label, verdict, what = found
    word = str(table.column(label)[table.num_rows - 1])
    if verdict == "match":
        shown = ", ".join(what[:3]) + (f" and {len(what) - 3} more" if len(what) > 3 else "")
        why = f"its numbers equal the sums of the rows above ({shown})"
    else:
        answer = decisions.answers.get(("total_row", label))
        if answer == "keep":
            notes.append(f"the last row, labelled {word}, was kept as data, as you answered")
            return table
        if answer != "drop":
            if not decisions.ask:
                return table
            line = text.rstrip("\r\n").rsplit("\n", 1)[-1].strip()
            raise NeedsAnswer(
                {
                    "kind": "total_row",
                    "column": label,
                    "text": f"The last row is labelled {word}, but "
                    + (
                        f"its numbers do not equal the sums of the rows above ({what[0]})"
                        if verdict == "mismatch"
                        else f"it cannot be checked ({what[0]})"
                    )
                    + ". Is it a total to leave out, or a row of data?",
                    "examples": [line],
                    "choices": [
                        {"id": "drop", "label": "a total: leave it out"},
                        {"id": "keep", "label": "data: keep it"},
                    ],
                    "recommended": "keep",
                    "why": "a row is only left out without asking when its numbers prove it is a total",
                }
            )
        why = "as you answered"
    lines = text.rstrip("\r\n").rsplit("\n", 1)
    shorter = None
    if len(lines) == 2:
        try:
            shorter = parse(lines[0] + "\n")
        except duckdb.Error:
            shorter = None
    if shorter is None or shorter.num_rows != table.num_rows - 1 or shorter.schema.names != table.schema.names:
        shorter = table.slice(0, table.num_rows - 1)  # the row spans lines: leave it out of what was read
    notes.append(f"the last row, labelled {word}, was left out: it is a total, not data; {why}")
    return shorter


# ------------------------------------------------------------------ dates: day first or month first

# `08/01/2026`, `8.1.26`, `08-01-2026 14:05`: day and month in an order the text does not say. Year-first dates
# (`2026-08-01`, `2026/08/01`) are not matched: they are read year, month, day.
SLASH_DATE = re.compile(
    r"^\s*(\d{1,2})([/.\-])(\d{1,2})\2(\d{4}|\d{2})((?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?)\s*$"
)
DAY_FIRST, MONTH_FIRST, AS_TEXT = "day_first", "month_first", "text"
MONTHS = "January February March April May June July August September October November December".split()


def _date_order(values: list[str]) -> tuple[str | None, str | None, str | None]:
    """(order the values prove, a value that proves it, the separator) for a column of day/month dates, or
    (None, None, sep) when every value can be read both ways. ('', None, None) when the column is not such a
    column, or mixes both orders (then it is not a date column at all)."""
    seps, day_first, month_first = set(), None, None
    for v in values:
        m = SLASH_DATE.match(v)
        if not m:
            return "", None, None
        a, b = int(m.group(1)), int(m.group(3))
        seps.add(m.group(2))
        if a > 12 and day_first is None:
            day_first = v
        if b > 12 and month_first is None:
            month_first = v
    if len(seps) != 1 or (day_first and month_first):
        return "", None, None
    sep = seps.pop()
    if day_first:
        return DAY_FIRST, day_first, sep
    if month_first:
        return MONTH_FIRST, month_first, sep
    return None, None, sep


def _parse_date(v: str, order: str):
    m = SLASH_DATE.match(v)
    a, b, y, rest = int(m.group(1)), int(m.group(3)), m.group(4), m.group(5).strip()
    day, month = (a, b) if order == DAY_FIRST else (b, a)
    year = int(y) if len(y) == 4 else 2000 + int(y) if int(y) < 70 else 1900 + int(y)
    if not rest:
        return date(year, month, day)
    parts = [float(x) for x in rest.lstrip("T ").split(":")]
    sec = parts[2] if len(parts) > 2 else 0.0
    return datetime(year, month, day, int(parts[0]), int(parts[1]), int(sec), round((sec - int(sec)) * 1e6))


def _reading(v: str, order: str) -> str:
    try:
        d = _parse_date(v, order)
    except ValueError:
        return "not a date"
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def _span_days(values: list[str], order: str) -> int | None:
    try:
        days = [_parse_date(v, order) for v in values]
    except ValueError:
        return None
    days = [d.date() if isinstance(d, datetime) else d for d in days]
    return (max(days) - min(days)).days


def _slash_columns(table: pa.Table, utf8: Path) -> tuple[dict, set[str], pa.Table]:
    """The day/month date columns of a file: {column: (order, proof, separator, values)} (see `_date_order`),
    which of them DuckDB typed as dates, and the file with those columns read as text. A text column whose every
    value is such a date is included: DuckDB uses one date format per file, so a month-first column next to a
    day-first one stays text, and it is evidence too."""
    typed = {
        f.name for f in table.schema if pa.types.is_date(f.type) or (pa.types.is_timestamp(f.type) and not f.type.tz)
    }
    text = [f.name for f in table.schema if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]
    if not typed and not text:
        return {}, set(), table
    raw = _duck_csv(utf8, sample_size=-1, dtype=dict.fromkeys(typed, "VARCHAR")) if typed else table
    found = {}
    for c in [f.name for f in table.schema if f.name in typed or f.name in text]:
        values = [v for v in raw.column(c).to_pylist() if v not in (None, "")]
        if not values:
            continue
        order, proof, sep = _date_order(values)
        if order != "":
            found[c] = (order, proof, sep, values)
    return found, typed & set(found), raw


def raw_date_columns(path: Path) -> dict[str, tuple[str | None, str | None, str | None]]:
    """For each day/month date column of a CSV file: what order its values prove (see `_date_order`). Used to look
    at the other files of a repeated export."""
    try:
        text = _decode(path.read_bytes())
    except OSError:
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        utf8 = Path(tmp) / "data.csv"
        utf8.write_text(text, encoding="utf-8", newline="")
        try:
            found, _, _ = _slash_columns(_duck_csv(utf8, sample_size=-1), utf8)
        except duckdb.Error:
            return {}
    return {c: f[:3] for c, f in found.items()}


def _date_question(column: str, values: list[str], sep: str, conflict: list[tuple[str, str, str]] | None) -> dict:
    example = values[0]
    spans = {o: _span_days(values, o) for o in (DAY_FIRST, MONTH_FIRST)}
    if conflict:
        text = (
            f"Column {column}: the evidence disagrees on whether dates are day first or month first ("
            + "; ".join(f"{where} shows {'day' if o == DAY_FIRST else 'month'} first: {v}" for where, o, v in conflict)
            + ")."
        )
        recommended, why = conflict[0][1], f"{conflict[0][0]} shows it"
    else:
        text = (
            f"Column {column}: every date can be read day first or month first, so {example} is "
            f"{_reading(example, DAY_FIRST)} or {_reading(example, MONTH_FIRST)}. Which is it?"
        )
        d, m = spans[DAY_FIRST], spans[MONTH_FIRST]
        if d is not None and m is not None and d != m:
            recommended = DAY_FIRST if d < m else MONTH_FIRST
            short, long_ = sorted((d, m))
            why = f"read that way, the dates span {short} days instead of {long_}; not proof"
        else:
            recommended, why = AS_TEXT, "nothing in the file tells the two readings apart"
    return {
        "kind": "date_order",
        "column": column,
        "text": text,
        "examples": values[:3],
        "choices": [
            {"id": DAY_FIRST, "label": f"day first: {example} is {_reading(example, DAY_FIRST)}"},
            {"id": MONTH_FIRST, "label": f"month first: {example} is {_reading(example, MONTH_FIRST)}"},
            {"id": AS_TEXT, "label": "keep the column as text"},
        ],
        "recommended": recommended,
        "why": why,
    }


def _settle_dates(table: pa.Table, utf8: Path, path: Path, notes: list[str], decisions: Decisions) -> pa.Table:
    """DuckDB picks day first or month first for a column like `08/01/2026` even when every value can be read both
    ways. Such a column is read the way something proves: the user's earlier answer, the other files of the same
    export, or another date column of this file. Without proof, or when the proofs disagree, it asks (NeedsAnswer).
    A column whose own values prove the order (a day over 12) is always read that way, whatever other columns, other
    files or an earlier answer say; only an export answered `text` keeps it as text. `decisions.used` records, per
    column, the order used and what it was based on."""
    every, typed, raw = _slash_columns(table, utf8)
    if not typed:
        return table
    found = {c: every[c] for c in typed}
    sibling_cache: list | None = None

    def siblings():
        nonlocal sibling_cache
        if sibling_cache is None:
            sibling_cache = [(p.name, raw_date_columns(p)) for p in decisions.siblings()]
        return sibling_cache

    for c, (own, proof, sep, values) in found.items():
        answer = decisions.answers.get(("date_order", c))
        proofs: list[tuple[str, str, str]] = []
        if answer == AS_TEXT:  # the user's choice for the export holds, also when this file proves an order
            decided, basis = AS_TEXT, {"basis": "answer"}
        elif own:  # a column's own values decide it; other columns and files are evidence only without that
            decided, basis = own, {"basis": "own", "shown": proof}
        elif answer in (DAY_FIRST, MONTH_FIRST):
            decided, basis = answer, {"basis": "answer"}
        else:
            sib = [(name, f[c][0], f[c][1]) for name, f in siblings() if c in f and f[c][0]]
            others = [(f"column {o}", f[0], f[1]) for o, f in every.items() if o != c and f[0] and f[2] == sep]
            proofs = sib or others
            orders = {o for _, o, _ in proofs}
            if len(orders) == 1:
                decided = orders.pop()
                basis = {"basis": "file" if sib else "column", "from": proofs[0][0], "shown": proofs[0][2]}
            elif not decisions.ask:
                continue  # reading column names only: leave it as DuckDB read it
            else:
                raise NeedsAnswer(_date_question(c, values, sep, proofs if len(orders) > 1 else None))
        decisions.used[c] = {"order": decided, **basis}
        i = table.schema.get_field_index(c)
        if decided == AS_TEXT:
            table = table.set_column(i, c, raw.column(c))
            notes.append(
                f"column {c}: kept as text, as you chose for this export"
                + (
                    f", although this file's dates show {'day' if own == DAY_FIRST else 'month'} first ({proof})"
                    if own
                    else " (day first or month first was not known)"
                )
            )
            continue
        column = raw.column(c).to_pylist()
        parsed = [None if v in (None, "") else _parse_date(v, decided) for v in column]
        kind = table.schema.field(c).type
        table = table.set_column(i, pa.field(c, kind), pa.array(parsed, kind))
        if not own:
            how = "as you answered" if basis["basis"] == "answer" else f"as {basis['from']} shows ({basis['shown']})"
            notes.append(
                f"column {c}: every date could be read day first or month first ({values[0]}); read "
                f"{'day' if decided == DAY_FIRST else 'month'} first, {how}"
            )
    return table


def _drop_empty_generated_columns(table: pa.Table) -> pa.Table:
    """Exports often end every row with a delimiter. DuckDB calls that column `columnN`; drop it if it is empty."""
    keep = []
    for i, name in enumerate(table.schema.names):
        col = table.column(i)
        if GENERATED.match(name) and col.null_count == len(col):
            continue
        keep.append(i)
    return table.select(keep) if len(keep) != table.num_columns else table


def _fix_thousands(table: pa.Table) -> pa.Table:
    """'1,234.50' arrives as text because of the comma. Make it a number when every value looks like one."""
    for i, field in enumerate(table.schema):
        if not pa.types.is_string(field.type):
            continue
        values = [v for v in table.column(i).to_pylist() if v not in (None, "")]
        if values and all(THOUSANDS.match(v) for v in values):
            cleaned = [None if v in (None, "") else v.replace(",", "") for v in table.column(i).to_pylist()]
            numbers = pa.array(cleaned, pa.string()).cast(pa.float64())
            table = table.set_column(i, field.name, numbers)
    return table


def _without_null_type(t: pa.DataType) -> pa.DataType:
    """Iceberg has no type for a column that holds nothing: pandas writes `null` for a column with no values at all
    (and for every column of an empty table). It becomes a nullable string, the one type any later value fits."""
    if pa.types.is_null(t):
        return pa.string()
    if pa.types.is_list(t) or pa.types.is_large_list(t):
        return pa.list_(t.value_field.with_type(_without_null_type(t.value_type)))
    if pa.types.is_struct(t):
        return pa.struct([f.with_type(_without_null_type(f.type)) for f in t])
    if pa.types.is_map(t):
        return pa.map_(_without_null_type(t.key_type), _without_null_type(t.item_type))
    return t


def read_parquet(path: Path) -> pa.Table:
    return read_parquet_notes(path)[0]


def read_parquet_notes(path: Path) -> tuple[pa.Table, list[str]]:
    """The Parquet file as an Arrow table, and what had to change to make it importable (shown to the user)."""
    try:
        table = pq.read_table(path)
    except Exception as e:  # pyarrow raises several types for corrupt files
        raise ReadError(f"not a readable Parquet file: {e}") from e
    fields = []
    notes = []
    for f in table.schema:  # Iceberg v2 has microsecond timestamps at most
        if pa.types.is_timestamp(f.type) and f.type.unit == "ns":
            f = f.with_type(pa.timestamp("us", tz=f.type.tz))
        elif pa.types.is_unsigned_integer(f.type):
            f = f.with_type(pa.int64())
        elif (fixed := _without_null_type(f.type)) != f.type:
            why = "the file has no rows" if table.num_rows == 0 else "every value is null"
            notes.append(
                f"column {f.name}: the file gives it no type ({why}); stored as a nullable string. "
                "Later data of another type needs --type or a new table"
            )
            f = f.with_type(fixed)
        fields.append(f)
    return table.cast(pa.schema(fields)), notes


def read_file(path: Path, fmt: str) -> pa.Table:
    return read_file_notes(path, fmt)[0]


def read_file_notes(path: Path, fmt: str, decisions: Decisions | None = None) -> tuple[pa.Table, list[str]]:
    """The file as an Arrow table, and notes on what was changed to make it importable."""
    if fmt == "csv":
        return read_csv_notes(path, decisions=decisions)
    if fmt == "parquet":
        return read_parquet_notes(path)
    raise ReadError(f"unsupported format {fmt!r}")


# Column types a user may choose. They are the Iceberg primitives the catalog writes.
TYPE_NAMES = ("string", "long", "double", "boolean", "date", "timestamp")
_SQL_TYPE = {
    "string": "VARCHAR",
    "long": "BIGINT",
    "double": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
}


def type_name(t: pa.DataType) -> str:
    """The user-facing name of an Arrow type."""
    if pa.types.is_integer(t):
        return "long"
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return "double"
    if pa.types.is_boolean(t):
        return "boolean"
    if pa.types.is_date(t):
        return "date"
    if pa.types.is_timestamp(t):
        return "timestamp"
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "string"
    return str(t)


def apply_types(table: pa.Table, overrides: dict[str, str]) -> pa.Table:
    """Cast the named columns. A value that cannot be converted fails the whole import with the column named, so a
    wrong choice is seen, not silently turned into nulls."""
    if not overrides:
        return table
    unknown = [c for c in overrides if c not in table.schema.names]
    if unknown:
        raise ReadError(f"no such column: {', '.join(unknown)}")
    bad = [f"{c}: {t}" for c, t in overrides.items() if t not in TYPE_NAMES]
    if bad:
        raise ReadError(f"unknown type ({', '.join(bad)}); choose one of {', '.join(TYPE_NAMES)}")
    con = duckdb.connect()
    con.register("_t", table)
    parts = []
    for name in table.schema.names:
        q = '"' + name.replace('"', '""') + '"'
        want = overrides.get(name)
        if want is None or type_name(table.schema.field(name).type) == want:
            parts.append(q)
        elif want == "double" and pa.types.is_string(table.schema.field(name).type):
            parts.append(f"CAST(replace({q}, ',', '') AS DOUBLE) AS {q}")  # '1,234.50'
        else:
            parts.append(f"CAST({q} AS {_SQL_TYPE[want]}) AS {q}")
    try:
        return con.sql(f"SELECT {', '.join(parts)} FROM _t").to_arrow_table()
    except duckdb.Error as e:
        raise ReadError(f"cannot convert to the chosen type: {str(e).splitlines()[0]}") from e
    finally:
        con.close()
