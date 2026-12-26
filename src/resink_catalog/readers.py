"""Turn a data file into an Arrow table. CSV goes through DuckDB's sniffer; Parquet is read directly."""

from __future__ import annotations

import codecs
import csv
import decimal
import hashlib
import io
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

CSV_SUFFIXES = {".csv", ".tsv", ".txt"}
PARQUET_SUFFIXES = {".parquet"}
SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".db3"}
XLSX_SUFFIXES = {".xlsx", ".xlsm"}  # .xlsm: its macros are never run
SQLITE_MAGIC = b"SQLite format 3\x00"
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
    text_columns: dict = dc_field(default_factory=dict)  # {column: table} text columns of the table it goes into
    table_types: dict = dc_field(default_factory=dict)  # {column: Arrow type} of the table it goes into


def is_sqlite_file(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(16) == SQLITE_MAGIC
    except OSError:
        return False


# an error's plain sentence comes first; the reader's own words, for a support question, after DETAILS
DETAILS = "\nDetails: "
INTO_NEW = "import the file into a new data set (resink-catalog import FILE --table NAMESPACE.NAME)"


def detect_format(path: Path) -> str | None:
    """csv, parquet, sqlite or xlsx (by suffix; a `.db` file must also carry the SQLite header), else None."""
    suffix = path.suffix.lower()
    if suffix in CSV_SUFFIXES:
        return "csv"
    if suffix in PARQUET_SUFFIXES:
        return "parquet"
    if suffix in SQLITE_SUFFIXES and is_sqlite_file(path):
        return "sqlite"
    if suffix in XLSX_SUFFIXES and not path.name.startswith("~$"):  # `~$book.xlsx`: Excel's lock file
        return "xlsx"
    return None


# A document that a Mac may store as a folder (a package): one file to the user, never scanned inside.
PACKAGE_SUFFIXES = (".numbers",)

# What a user may expect add-folder to import but it does not (yet): reported as skipped, with the reason.
SKIP_REASONS = {
    ".xls": "an Excel 97-2003 workbook: open it in Excel and save it as an Excel Workbook (.xlsx)",
    ".xlsb": "a binary Excel workbook: open it in Excel and save it as an Excel Workbook (.xlsx)",
    ".ods": "an OpenDocument spreadsheet: save it as an Excel Workbook (.xlsx), or each sheet as CSV",
    ".numbers": "a Numbers spreadsheet: in Numbers, choose File > Export To > Excel (.xlsx)",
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
            return _own_names(read_csv_notes(path, _raw=raw, decisions=Decisions(ask=False))[0].schema)
        except ReadError:
            pass
    return _own_names(read_csv_notes(path, decisions=Decisions(ask=False))[0].schema)


# DuckDB errors that are about the file's content; any other (a busy connection, memory) is not the file's fault
DATA_ERRORS = (
    duckdb.InvalidInputException,
    duckdb.ConversionException,
    duckdb.ParserException,
    duckdb.OutOfRangeException,
    duckdb.InvalidTypeException,
    duckdb.TypeMismatchException,
)


class Written:
    """The values of a file as written, read a second time: the checks for dates, times with an offset and exact
    amounts need them, whatever the file's format. `columns(names, **options)` gives the table with those columns as
    text (the others as read); `everything(header)` gives every column as text. For a CSV file both read the file
    again (`of_csv`); for a sheet they come from its cells."""

    def __init__(self, columns: Callable[..., pa.Table], everything: Callable[..., pa.Table]):
        self.columns, self.everything = columns, everything

    @classmethod
    def of_csv(cls, utf8: Path, text: frozenset[str] = frozenset()) -> Written:
        """`text`: the columns that are text whatever they look like (a sheet's codes): read as text every time."""
        return cls(
            lambda names, **options: _duck_csv(
                utf8, sample_size=-1, dtype=dict.fromkeys([*names, *text], "VARCHAR"), **options
            ),
            lambda header: _duck_csv(utf8, sample_size=-1, all_varchar=True, header=header),
        )


def _duck_csv(path: Path, **options) -> pa.Table:
    """Read a CSV with a connection of its own: DuckDB's module-level functions share one default connection, and
    two reads at the same time (two requests of the web UI) would fail with "connection is busy".

    No line is a comment: the sniffer may take `#` for a comment sign when many lines start with it, and then drops
    each of those lines without a word. Shopify's order names (`#1001`) start every row of an orders export."""
    options.setdefault("comment", "")
    con = duckdb.connect()
    try:
        return con.read_csv(str(path), **options).to_arrow_table()
    finally:
        con.close()


def _own_names(schema: pa.Schema) -> list[str]:
    """The file's columns, without those the import adds (a `(UTC)` moment column): files are matched by these."""
    added = added_columns(schema)
    return [n for n in schema.names if n not in added]


# A date and time with a UTC offset: ISO (`2026-10-01T23:30:00-04:00`, `...Z`) and Shopify's `2026-08-31 21:15:53 -0400`
OFFSET_TIME = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?\s?(Z|[+-]\d{2}(?::?\d{2})?)$"
)
PLAIN_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
MOMENT_DOC = (
    "the exact moment, in UTC, of the time in {col}; {col} keeps the clock as written in the file (the shop's own "
    "time, which gives its day). Added by the import, from the column: {col}"
)
LOCAL_DOC = (
    "the clock as written in the file for {col}, which holds the exact moment; this column gives the shop's own "
    "day. Added by the import, from the column: {col}"
)
ADDED_FROM = re.compile(r"Added by the import, from the column: (.*)$", re.DOTALL)


def added_from(field: pa.Field) -> str | None:
    """The column an added column was made from (`Created at` for `Created at (UTC)`), or None for a file's own."""
    doc = (field.metadata or {}).get(b"doc")
    m = ADDED_FROM.search(doc.decode("utf-8", "replace")) if doc else None
    return m.group(1) if m else None


def added_columns(schema: pa.Schema) -> dict[str, str]:
    """{added column: the column it was made from}."""
    return {f.name: src for f in schema if (src := added_from(f)) is not None}


def free_name(base: str, taken) -> str:
    """`Created at (UTC)`, or, when that name is taken, `Created at (UTC, added)`, then `... (UTC, added 2)`."""
    if base not in taken:
        return base
    stem = base[:-1] if base.endswith(")") else base + " ("
    n = 1
    while (name := f"{stem}, added{'' if n == 1 else f' {n}'})") in taken:
        n += 1
    return name


def moment_field(name: str, col: str) -> pa.Field:
    return pa.field(name, pa.timestamp("us", tz="UTC"), metadata={b"doc": MOMENT_DOC.format(col=col).encode()})


def local_field(name: str, col: str) -> pa.Field:
    return pa.field(name, pa.timestamp("us"), metadata={b"doc": LOCAL_DOC.format(col=col).encode()})


def read_csv(path: Path, _raw: bytes | None = None, decisions: Decisions | None = None) -> pa.Table:
    return read_csv_notes(path, _raw, decisions)[0]


def read_csv_notes(
    path: Path, _raw: bytes | None = None, decisions: Decisions | None = None
) -> tuple[pa.Table, list[str]]:
    """The CSV as an Arrow table, and notes on what was changed to make it importable. Raises NeedsAnswer when the
    file cannot be read without a guess (see `Decisions`)."""
    decisions = decisions or Decisions()
    try:
        text = _decode(path.read_bytes() if _raw is None else _raw)
    except OSError as e:
        raise ReadError(f"cannot read file: {e}") from e
    if not text.strip():
        raise ReadError("the file is empty")
    return read_text_notes(text, path, decisions)


@dataclass
class SheetFacts:
    """What a sheet knows that its text does not. Its title rows are already left out (`header`: whether the
    text's first row is the header for certain), and it counts rows, not lines (a cell can hold a line break).

    text_columns: columns to read as text whatever they look like (a code shown as `00042`, a duration shown as
    `27:30`), by position. rows: the sheet row of each record of the text, in order (empty rows are not records).
    hidden: the sheet rows Excel hides (by a filter). render: the text without some sheet rows."""

    text_columns: set[int] = dc_field(default_factory=set)
    rows: list[int] = dc_field(default_factory=list)
    hidden: set[int] = dc_field(default_factory=set)
    render: Callable[[set[int]], str] | None = None
    header: bool = False


def _lines(text: str) -> list[str]:
    """The lines of a CSV text, split only where a CSV line ends (`\n`, `\r\n`, `\r`), not at the other breaks
    `str.splitlines` knows (U+2028, a form feed), which can be inside a value."""
    return list(io.StringIO(text, newline=""))


def _records(lines: list[str]) -> list[tuple[int, int]] | None:
    """(first line, line after the last) of each record of a CSV text, empty lines left out as DuckDB leaves them
    out: a quoted value can hold line breaks, so rows are counted, not lines. None when it cannot be parsed."""
    out, start = [], 0
    reader = csv.reader(lines)
    try:
        for row in reader:
            if row:
                out.append((start, reader.line_num))
            start = reader.line_num
    except csv.Error:
        return None
    return out


def read_text_notes(
    text: str, path: Path, decisions: Decisions, sheet: SheetFacts | None = None
) -> tuple[pa.Table, list[str]]:
    """The checks of `read_csv_notes` on CSV text: a CSV file's, or a sheet's cells written as text (`xlsx_read`).
    `path` names the file in notes and finds the other files of its export."""
    notes: list[str] = []
    is_sheet = sheet is not None
    sheet = sheet or SheetFacts()
    with tempfile.TemporaryDirectory() as tmp:
        utf8 = Path(tmp) / "data.csv"  # DuckDB reads UTF-8 only without extensions; transcode once
        options: dict = {}

        wide: set[str] = set()  # columns of numbers no Arrow number holds (more than 38 digits)

        def parse(content: str) -> pa.Table:
            utf8.write_text(content, encoding="utf-8", newline="")
            t = _duck_csv(utf8, sample_size=-1, ignore_errors=False, **options)
            odd = {i for i, f in enumerate(t.schema) if isinstance(f.type, pa.BaseExtensionType)}  # DuckDB's bignum
            wide.update(t.schema.names[i] for i in odd)
            as_text = sheet.text_columns | odd
            if not as_text:
                return t
            generated = t.schema.names == [f"column{i}" for i in range(t.num_columns)]
            texts = _duck_csv(utf8, sample_size=-1, all_varchar=True, header=not generated)
            if texts.num_rows != t.num_rows:
                raise ReadError("the text columns could not be read as text: import it again")
            for i in sorted(as_text):
                if i < t.num_columns:
                    t = t.set_column(i, pa.field(t.schema.names[i], pa.string()), texts.column(i))
            return t

        if is_sheet:  # its title rows were found on its cells (`xlsx_read`)
            header = sheet.header
        else:
            text, header = _title_lines(text, notes, decisions)
        if header:  # the header row was found below title lines: it is the header, whatever the sniffer thinks
            options["header"] = True

        try:
            table = parse(text)
        except duckdb.Error as e:
            # `\r\r\n` is what a CRLF file becomes after one more text-mode newline translation (Windows tools do
            # this), and DuckDB's sniffer fails on it for a file without data rows. It is repaired only in a file
            # with no quote character, where every such sequence is a record separator. With quotes it could be
            # inside a value, so the file is refused rather than imported with altered data.
            msg = str(e).splitlines()[0].replace(str(utf8), path.name)
            what = "a table" if is_sheet else "a CSV file"
            if not isinstance(e, DATA_ERRORS):  # not about the file: never reported as an unreadable CSV
                raise ReadError(
                    f"the file could not be read because of an internal error, not a fault in the file ({msg}); "
                    "import it again"
                ) from e
            if "\r\r" not in text:
                raise ReadError(f"{path.name} could not be read as {what}.{DETAILS}{msg}") from e
            if '"' in text:
                raise ReadError(
                    f"{path.name} could not be read as {what}: it has doubled carriage returns "
                    "(`\\r\\r\\n` line endings) and quoted values, so they cannot be told from data; save it again "
                    "with ordinary line endings"
                ) from e
            try:
                table = parse(re.sub(r"\r{2,}\n", "\r\n", text))
            except duckdb.Error:
                raise ReadError(f"{path.name} could not be read as {what}.{DETAILS}{msg}") from e

        def without_last() -> pa.Table | None:
            """The file read again without its last line (None when that cannot be done)."""
            lines = text.rstrip("\r\n").rsplit("\n", 1)
            if len(lines) != 2:
                return None
            try:
                return parse(lines[0] + "\n")
            except duckdb.Error:
                return None

        generated = table.schema.names == [f"column{i}" for i in range(table.num_columns)]
        lines = [] if is_sheet else _lines(text)  # a sheet knows its rows (`SheetFacts.rows`)
        skip = 0 if generated and not header else 1  # the header record
        records = None if is_sheet else _records(lines)
        if records is not None:
            records = records[skip:]
            if len(records) != table.num_rows:
                records = None  # the rows cannot be told apart in the text
        sheet_rows = sheet.rows[skip:] if len(sheet.rows) - skip == table.num_rows else None

        def without(rows: list[int]) -> pa.Table | None:
            """The file read again without these rows (None when that cannot be done)."""
            if sheet_rows is not None and sheet.render is not None:
                content = sheet.render({sheet_rows[r] for r in rows})
            elif records is not None:
                gone = {i for r in rows for i in range(*records[r])}
                content = "".join(line for i, line in enumerate(lines) if i not in gone)
            else:
                return None
            try:
                return parse(content)
            except duckdb.Error:
                return None

        hidden = [r in sheet.hidden for r in sheet_rows] if sheet_rows is not None and sheet.hidden else None
        for c in sorted(wide):
            notes.append(f"column {c}: numbers of more than 38 digits, which no number type holds: kept as text")
        rows_read = table.num_rows
        table, removed = _subtotal_rows(table, hidden, without, notes, decisions)
        if removed or is_sheet:  # the Total row is read again without the subtotal rows as well
            without_last = lambda: without([*removed, rows_read - 1])  # noqa: E731
        last_line = text.rstrip("\r\n").rsplit("\n", 1)[-1].strip()
        table = _total_row(table, last_line, without_last, notes, decisions)
        forced = {table.schema.names[i] for i in sheet.text_columns if i < table.num_columns} | wide
        written = Written.of_csv(utf8, frozenset(forced))
        table, moments = _offset_times(table, written, bool(header), notes, decisions)
        table = _settle_dates(table, written, path, notes, decisions)
        numeric = [f.name for f in table.schema if pa.types.is_floating(f.type) or pa.types.is_integer(f.type)]
        texts, reread = None, ""
        if numeric or any(pa.types.is_string(f.type) for f in table.schema):
            # the values as written, read with the header the table was read with (DuckDB names the columns of a
            # file without one column0, column1, ...), so both reads have the same rows
            has_header = bool(header) or table.schema.names != [f"column{i}" for i in range(table.num_columns)]
            texts = written.everything(header=has_header)
            if texts.num_rows != table.num_rows or texts.schema.names != table.schema.names:
                reread = (
                    f"the file read as text gave {texts.num_rows} rows and {texts.num_columns} columns instead of "
                    f"{table.num_rows} and {table.num_columns}, so its values as written are not known"
                )
                texts = None
    if table.num_columns == 0:
        raise ReadError("the file is empty")
    if table.num_columns == 1 and re.search(r"[,;\t|]", table.schema.names[0]):
        # The sniffer gave up (for example rows with different numbers of fields) and read each line as one value.
        raise ReadError("could not detect the delimiter; check that every row has the same number of fields")
    table = _drop_empty_generated_columns(table)
    table = _whole_doubles(table, texts, notes)
    exact: dict[str, list] = {}
    table = _numbers(table, path, notes, decisions, exact)
    table = _decimals(table, texts, exact, path, notes, decisions, reread)
    table = _empty_quoted_cells(table, notes)
    names = _clean_names(table.schema.names)
    renamed = dict(zip(table.schema.names, names, strict=True))
    return _add_moments(table.rename_columns(names), moments, renamed, notes), notes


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


def _offset(text: str) -> timedelta:
    if text == "Z":
        return timedelta(0)
    sign = -1 if text[0] == "-" else 1
    digits = text[1:].replace(":", "")
    return sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:4] or 0))


def _offset_text(d: timedelta) -> str:
    minutes = int(d.total_seconds() // 60)
    return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _one_zone(offsets: set[timedelta]) -> bool:
    """One place's offsets: a single one, or two an hour apart (summer and winter time)."""
    return len(offsets) == 1 or (len(offsets) == 2 and abs(max(offsets) - min(offsets)) == timedelta(hours=1))


def _offset_times(
    table: pa.Table, written: Written, header: bool, notes: list[str], decisions: Decisions
) -> tuple[pa.Table, dict[str, pa.Array]]:
    """Times with a UTC offset (`2026-10-01T23:30:00-04:00`, Shopify's `2026-08-31 21:15:53 -0400`). The moment must
    never change silently and the shop's own day must stay visible, so such a column keeps the clock as written in
    the file (a timestamp: grouping by it gives the shop's days), and the moment goes into a column added beside it,
    `<column> (UTC)`, returned here to be added after the names are cleaned. `+00:00` is an offset like any other
    (a London shop gets the same two columns in January and in July); only a column where every value ends in `Z`
    is one moment column, as DuckDB reads it. A column where only some values have an offset is kept as text: the
    moment of the others is unknown. Returns the table and {column: its moments}."""
    zoned = [f.name for f in table.schema if pa.types.is_timestamp(f.type) and f.type.tz]
    text = [f.name for f in table.schema if pa.types.is_string(f.type)]
    if not zoned and not text:
        return table, {}
    raw = None
    if zoned:
        options = {"header": True} if header else {}
        raw = written.columns(zoned, **options)
        if raw.num_rows != table.num_rows:
            raw = None
    moments: dict[str, pa.Array] = {}
    for name in [*zoned, *text]:
        column = raw.column(name) if name in zoned and raw is not None else table.column(name)
        if name in zoned and raw is None:
            continue  # cannot happen: the same file read twice; the column stays as DuckDB read it
        values = column.to_pylist()
        filled = [v.strip() for v in values if v not in (None, "") and v.strip()]
        found = [OFFSET_TIME.match(v) for v in filled]
        hits = sum(1 for m in found if m)
        if not hits:
            continue
        index = table.schema.get_field_index(name)
        if hits < len(filled):
            if name in zoned:
                table = table.set_column(index, name, column)
            if all(m or PLAIN_TIME.match(v) for v, m in zip(filled, found, strict=True)):
                with_offset = next(v for v, m in zip(filled, found, strict=True) if m)
                without = next(v for v, m in zip(filled, found, strict=True) if not m)
                notes.append(
                    f"column {name}: {hits} of {len(filled)} times carry a UTC offset and the others do not (for "
                    f"example {with_offset!r} and {without!r}), so the moment of those is unknown; stored as text, "
                    "exactly as in the file"
                )
            continue
        if name in decisions.text_columns:
            if name in zoned:
                table = table.set_column(index, name, column)
            notes.append(
                f"column {name}: kept as text, as it is in the table {decisions.text_columns[name]}, although its "
                f"values are times with a UTC offset (for example {filled[0]!r}); to store the times, drop the "
                "table and import again"
            )
            continue
        bad = next((v for v, m in zip(filled, found, strict=True) if _moment(m) is None), None)
        if bad is not None:  # `2026-02-30`, second 60, offset +99:00: not a time, whatever its form
            if name in zoned:
                table = table.set_column(index, name, column)
            notes.append(
                f"column {name}: kept as text: {bad!r} looks like a time with a UTC offset but is not a real one "
                "(no such date, time or offset), so no value of the column is converted"
            )
            continue
        if all(m.group(8) == "Z" for m in found):
            if name in text:  # DuckDB did not read them as times: read them here, as one moment column
                table = table.set_column(index, name, _moments(values)[1])
            continue
        walls, utc = _moments(values)
        table = table.set_column(index, name, walls)
        moments[name] = utc
        offsets = {_offset(m.group(8)) for m in found}
        listed = " and ".join(_offset_text(o) for o in sorted(offsets)[:4]) + (", ..." if len(offsets) > 4 else "")
        note = (
            f"column {name}: the times carry a UTC offset ({listed}); {name} keeps the clock as written in the file, "
            f"which gives the shop's day, and the added column {name} (UTC) holds the exact moment"
        )
        if not _one_zone(offsets):
            note += "; times from more than one time zone; each day is the day where the sale was written down"
        notes.append(note)
    return table, moments


MAX_OFFSET = timedelta(hours=14)  # the largest offset in use (Kiribati); -12:00 the smallest


def _moment(m: re.Match) -> tuple[datetime, datetime] | None:
    """The clock as written and the moment in UTC of a value matching OFFSET_TIME; None if it is no real time."""
    y, mo, d, h, mi, sec, frac, off = m.groups()
    if off != "Z" and len(off.replace(":", "")) == 5 and int(off.replace(":", "")[3:]) >= 60:
        return None
    offset = _offset(off)
    if not -timedelta(hours=12) <= offset <= MAX_OFFSET:
        return None
    try:
        wall = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0), int((frac or "0").ljust(6, "0")))
        return wall, (wall - offset).replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        return None


def _moments(values: list) -> tuple[pa.Array, pa.Array]:
    """The clock as written and the moment in UTC of each value (every filled one is a real time, see `_moment`)."""
    walls, utc = [], []
    for v in values:
        m = OFFSET_TIME.match(v.strip()) if v not in (None, "") and v.strip() else None
        both = _moment(m) if m else None
        walls.append(both[0] if both else None)
        utc.append(both[1] if both else None)
    return pa.array(walls, pa.timestamp("us")), pa.array(utc, pa.timestamp("us", tz="UTC"))


def _add_moments(table: pa.Table, moments: dict[str, pa.Array], renamed: dict[str, str], notes: list[str]) -> pa.Table:
    """Each moment column right after its column, named `<column> (UTC)` (another free name if the file has that)."""
    for raw_name, utc in moments.items():
        col = renamed.get(raw_name, raw_name)
        if col not in table.schema.names:
            continue
        name = free_name(f"{col} (UTC)", table.schema.names)
        if name != f"{col} (UTC)":
            notes.append(f"column {col}: the file already has a column {col} (UTC), so the exact moment is in {name}")
        table = table.add_column(table.schema.get_field_index(col) + 1, moment_field(name, col), utc)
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
    lines = _lines(text)[:LOOK_LINES]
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
    _, width, rows = best
    top = _header_row(rows, width, [line.rstrip("\r\n") for line in lines], notes, decisions)
    if not top:
        return text, False
    return "".join(_lines(text)[top:]), True


def grid_header(rows: list[list[str]], notes: list[str], decisions, first: int, word: str = "row") -> int:
    """`_title_lines` on a grid of cells as written (a sheet's first rows): the index of the header row below title
    rows, or 0. A cell's line break is part of its value, never a new row."""
    rows = [r if any(c.strip() for c in r) else [] for r in rows[:LOOK_LINES]]
    if len(rows) < 3:
        return 0
    widths = [sum(1 for _ in r) for r in rows if r]
    width = max(set(widths), key=widths.count) if widths else 0
    if width < 2 or widths.count(width) * 5 < len(widths) * 4:
        return 0
    shown = [", ".join(" ".join(c.split()) for c in r) for r in rows]
    return _header_row(rows, width, shown, notes, decisions, first, word)


def _header_row(
    rows: list[list[str]],
    width: int,
    shown_lines: list[str],
    notes: list[str],
    decisions,
    first: int = 1,
    word: str = "line",
) -> int:
    """The core of `_title_lines`, on rows of cells as written (a CSV file's lines, or a sheet's rows): the index of
    the header row below title lines, or 0 when the first row is the header. `shown_lines` are the rows as written,
    for the question."""

    def filled(r: list[str]) -> int:
        return sum(1 for c in r if c.strip())

    top = 0
    while top < len(rows) and (filled(rows[top]) <= 1 or filled(rows[top]) * 4 <= width):
        top += 1
    if top == 0 or top >= len(rows) - 1 or not any(filled(r) for r in rows[:top]):
        return 0  # no title line (only empty lines are left to the reader, as before)
    head = rows[top]
    names = [c.strip() for c in head]
    if len(head) != width or not all(names) or len(set(names)) != len(names) or any(_typed(n) for n in names):
        return 0
    below = [r for r in rows[top + 1 :] if filled(r)]
    if not below or any(len(r) != width for r in below):
        return 0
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
                return 0
            raise NeedsAnswer(
                {
                    "kind": "header",
                    "column": None,
                    "text": f"The {'sheet' if word == 'row' else 'file'} starts with {top} {word}s that look like a "
                    f"title ({shown}), then a row that could be the header ({word} {top + first}: "
                    f"{', '.join(names[:6])}). The rows below are text only, so "
                    "nothing shows which row is the header. Which is it?",
                    "examples": shown_lines[: top + 2],
                    "choices": [
                        {"id": "below", "label": f"{word} {top + first} is the header: leave out the {word}s above it"},
                        {"id": "first", "label": f"{word} {first} is the header: read the file as it is"},
                    ],
                    "recommended": None,
                    "why": "the rows below have no numbers or dates that a header never has",
                }
            )
        if answer != "below":
            return 0
        why = "as you answered"
    else:
        why = f"the rows below it fit its {width} columns and hold numbers or dates in {', '.join(proof[:3])}"
    notes.append(f"the header is {word} {top + first} ({why}); the {top} {word}s above it were left out: {shown}")
    return top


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


def _total_row(
    table: pa.Table, last_line: str, without_last: Callable[[], pa.Table | None], notes: list[str], decisions
) -> pa.Table:
    """A report's last row labelled `Total` is not data. It is left out when its numbers equal the sums of the rows
    above (and a note says so); when they do not, or cannot be checked, the file asks. The file is read again
    without the row (`without_last`), so a column the label made text (a date column) gets its type. `last_line`
    is the row as written, shown in the question."""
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
                    "examples": [last_line],
                    "choices": [
                        {"id": "drop", "label": "a total: leave it out"},
                        {"id": "keep", "label": "data: keep it"},
                    ],
                    "recommended": "keep",
                    "why": "a row is only left out without asking when its numbers prove it is a total",
                }
            )
        why = "as you answered"
    shorter = without_last()
    if shorter is None or shorter.num_rows != table.num_rows - 1 or shorter.schema.names != table.schema.names:
        shorter = table.slice(0, table.num_rows - 1)  # the row spans lines: leave it out of what was read
    notes.append(f"the last row, labelled {word}, was left out: it is a total, not data; {why}")
    return shorter


# ------------------------------------------------------------------ subtotal rows between groups

# `Subtotal East`, `Total for March`, `East total`: a row that adds up the group of rows above it. A plain `Total`
# is the report's last row (`_total_row`).
SUBTOTAL_LABEL = re.compile(
    r"^(sub-?\s?totals?\b.*|totals?\s+(for|of|in)\s+\S.*|totals?\s+[^\d\s:].*|.*\S\s+(sub-?\s?)?totals?:?)$",
    re.IGNORECASE,
)
SUM_SLACK = decimal.Decimal("1e-12")  # what adding doubles can differ by, relative; an amount differs by 0.0001 or more


def _same_sum(got: decimal.Decimal, total: decimal.Decimal) -> bool:
    return abs(got - total) <= max(abs(total), decimal.Decimal(1)) * SUM_SLACK


def _subtotal_rows(
    table: pa.Table,
    hidden: list[bool] | None,
    without: Callable[[list[int]], pa.Table | None],
    notes: list[str],
    decisions,
) -> tuple[pa.Table, list[int]]:
    """Rows labelled as subtotals between groups (`Subtotal East`, `Total for March`) are not data. They are left out
    when each one's numbers equal the sums of its group (the rows since the previous subtotal), or, for a sheet,
    the sums of the group's rows that are shown (Excel's SUBTOTAL leaves out rows hidden by a filter); a note says
    so. When one does not, or cannot be checked, the file asks. A row with text other than its label is data.
    Returns the table and the positions of the rows left out (`without` reads the file again without them, so a
    column the labels made text gets its type)."""
    if table.num_rows < 3:
        return table, []
    labels = [f.name for f in table.schema if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]
    maybe: set[int] = set()
    for c in labels:
        hit = pc.fill_null(pc.match_substring_regex(table.column(c), "(?i)total"), False)
        maybe.update(pc.indices_nonzero(hit).to_pylist())
    found: list[tuple[int, str, dict]] = []  # (row, label column, {column: number})
    for r in sorted(maybe):
        row = table.slice(r, 1).to_pylist()[0]
        filled = [(c, v) for c, v in row.items() if v is not None and v != ""]
        if not filled or not isinstance(filled[0][1], str):
            continue
        label = filled[0][1].strip()
        if not SUBTOTAL_LABEL.match(label) or TOTAL_LABEL.match(label):
            continue
        cells = {c: _number(v) for c, v in filled[1:]}
        if not cells or any(n is None for n in cells.values()):
            continue  # no numbers, or other text: data
        found.append((r, filled[0][0], cells))
    if not found:
        return table, []
    columns = {c for _, _, cells in found for c in cells}
    values = {c: table.column(c).to_pylist() for c in columns}
    proofs, doubts, shown_only = [], [], 0
    start = 0
    for r, label_col, cells in found:
        group = range(start, r)
        start = r + 1
        word = table.column(label_col)[r].as_py().strip()
        if not group:
            doubts.append(f"{word} has no rows above it")
            continue

        got = _group_sums(values, cells, group)
        if got is None:
            doubts.append(f"the rows above {word} hold values that are not numbers")
        elif all(_same_sum(got[c], t) for c, t in cells.items()):
            proofs.append(f"{word}: " + ", ".join(f"{c} {values[c][r]}" for c in list(cells)[:2]))
        elif hidden is not None and any(hidden[i] for i in group):
            seen = _group_sums(values, cells, [i for i in group if not hidden[i]])
            if seen is not None and all(_same_sum(seen[c], t) for c, t in cells.items()):
                proofs.append(f"{word}: " + ", ".join(f"{c} {values[c][r]}" for c in list(cells)[:2]))
                shown_only += 1
            else:
                c = next(iter(cells))
                doubts.append(f"{word}: {c} {values[c][r]} in the row, {got[c]} in the rows of its group")
        else:
            c = next(c for c, t in cells.items() if not _same_sum(got[c], t))
            doubts.append(f"{word}: {c} {values[c][r]} in the row, {got[c]} in the rows of its group")
    rows = [r for r, _, _ in found]
    words = [table.column(lc)[r].as_py().strip() for r, lc, _ in found]
    shown = ", ".join(words[:3]) + (f" and {len(words) - 3} more" if len(words) > 3 else "")
    if doubts:
        label_col = found[0][1]
        answer = decisions.answers.get(("subtotal_rows", label_col))
        if answer == "keep":
            notes.append(
                f"{_subtotals(len(rows))} ({shown}) {'was' if len(rows) == 1 else 'were'} kept as data, as you answered"
            )
            return table, []
        if answer != "drop":
            if not decisions.ask:
                return table, []
            raise NeedsAnswer(
                {
                    "kind": "subtotal_rows",
                    "column": label_col,
                    "text": (
                        f"{_rows(len(rows))} between the others "
                        + ("is labelled as a subtotal" if len(rows) == 1 else "are labelled as subtotals")
                        + f" ({shown}), but {doubts[0]}. "
                        + (
                            "Is it a subtotal to leave out, or a row of data?"
                            if len(rows) == 1
                            else "Are they subtotals to leave out, or rows of data?"
                        )
                    ),
                    "examples": words[:5],
                    "choices": [
                        {"id": "drop", "label": "subtotals: leave them out"},
                        {"id": "keep", "label": "data: keep them"},
                    ],
                    "recommended": None,
                    "why": "a row is only left out without asking when its numbers prove it is a subtotal; "
                    "nothing here shows which it is",
                }
            )
        why = "as you answered"
    else:
        why = "each one's numbers equal the sums of the rows of its group above it (" + "; ".join(proofs[:2]) + ")"
        if shown_only:
            why += (
                f"; {shown_only} of them add up only the rows shown in Excel, as Excel's SUBTOTAL does when rows are "
                "hidden by a filter"
            )
    shorter = without(rows)
    if shorter is None or shorter.num_rows != table.num_rows - len(rows) or shorter.schema.names != table.schema.names:
        keep = [i for i in range(table.num_rows) if i not in set(rows)]
        shorter = table.take(pa.array(keep, pa.int64()))
    notes.append(
        f"{_subtotals(len(rows))} ({shown}) {'was' if len(rows) == 1 else 'were'} left out: "
        f"{'it is' if len(rows) == 1 else 'they are'} not data; {why}"
    )
    return shorter, rows


def _group_sums(values: dict, cells: dict, rows) -> dict | None:
    """{column: the sum of these rows} for the columns of `cells`; None when a value is not a number."""
    out = {}
    for c in cells:
        nums = [_number(values[c][i]) if values[c][i] not in (None, "") else decimal.Decimal(0) for i in rows]
        if any(n is None for n in nums):
            return None
        out[c] = sum(nums, decimal.Decimal(0))
    return out


def _subtotals(n: int) -> str:
    return "1 row labelled as a subtotal" if n == 1 else f"{n} rows labelled as subtotals"


def _rows(n: int) -> str:
    return "1 row" if n == 1 else f"{n} rows"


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


def _slash_columns(table: pa.Table, written: Written) -> tuple[dict, set[str], pa.Table]:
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
    raw = written.columns(sorted(typed)) if typed else table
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
            found, _, _ = _slash_columns(_duck_csv(utf8, sample_size=-1), Written.of_csv(utf8))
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


def _settle_dates(table: pa.Table, written: Written, path: Path, notes: list[str], decisions: Decisions) -> pa.Table:
    """DuckDB picks day first or month first for a column like `08/01/2026` even when every value can be read both
    ways. Such a column is read the way something proves: the user's earlier answer, the other files of the same
    export, or another date column of this file. Without proof, or when the proofs disagree, it asks (NeedsAnswer).
    A column whose own values prove the order (a day over 12) is always read that way, whatever other columns, other
    files or an earlier answer say; only an export answered `text` keeps it as text. `decisions.used` records, per
    column, the order used and what it was based on."""
    every, typed, raw = _slash_columns(table, written)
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


# ------------------------------------------------------------------ numbers written for people

CURRENCY = r"US\$|[$€£¥]|USD|EUR|GBP|CHF|CAD|AUD|NZD|JPY|SEK|NOK|DKK|PLN|CZK"
PEOPLE_NUMBER = re.compile(
    rf"^(?P<open>\()?\s*(?P<sign>[-+−])?\s*(?P<cur>{CURRENCY})?\s*(?P<sign2>[-+−])?\s*"
    rf"(?P<body>\d(?:[\d.,' \u00a0\u202f]*\d)?)\s*(?P<cur2>{CURRENCY})?\s*(?P<trail>-)?\s*(?P<close>\))?$"
)
GROUPS = (",", ".", "'", " ", "\u00a0", "\u202f")
IDENTIFIER_NAME = re.compile(
    r"(^|[ _-])(id|code|sku|ean|upc|gtin|isbn|iban|bic|zip|postcode|postal|plz|phone|tel|telephone|mobile|fax|ref|"
    r"reference)([ _-]|$)|(^|[ _-])(number|no\.?|nr|#)$",
    re.IGNORECASE,
)
DECIMAL_MARKS = {"point": ".", "comma": ","}


@dataclass
class _Amount:
    text: str
    readings: dict  # decimal mark -> (thousands separator or "", Decimal)
    currency: str | None
    negative_style: str | None  # "brackets", "sign" or None
    formatted: bool  # something DuckDB does not read: a currency, brackets, a separator, a trailing minus


def _readings(body: str) -> dict:
    out = {}
    for mark in (".", ","):
        whole, frac = body, ""
        if mark in body and body.rfind(mark) == max(body.rfind(c) for c in (".", ",", "'", " ", "\u00a0", "\u202f")):
            whole, frac = body[: body.rfind(mark)], body[body.rfind(mark) + 1 :]
            if not frac.isdigit():
                continue
        seps = {c for c in whole if not c.isdigit()}
        if not seps:
            group = ""
        elif (
            len(seps) == 1
            and (g := next(iter(seps))) != mark
            and re.fullmatch(rf"\d{{1,3}}({re.escape(g)}\d{{3}})+", whole)
        ):
            group = g
        else:
            continue
        out[mark] = (group, decimal.Decimal(whole.replace(group, "") + ("." + frac if frac else "")))
    return out


def _amount(v: str) -> _Amount | None:
    m = PEOPLE_NUMBER.match(v.strip())
    if not m or bool(m.group("open")) != bool(m.group("close")):
        return None
    if m.group("cur") and m.group("cur2"):
        return None
    signs = [x for x in (m.group("sign"), m.group("sign2"), m.group("trail")) if x]
    if len(signs) > 1 or (signs and m.group("open")):
        return None
    readings = _readings(m.group("body"))
    if not readings:
        return None
    negative = bool(m.group("open")) or any(x in ("-", "−") for x in signs)
    if negative:
        readings = {k: (g, -n) for k, (g, n) in readings.items()}
    body = m.group("body")
    return _Amount(
        text=v.strip(),
        readings=readings,
        currency=m.group("cur") or m.group("cur2"),
        negative_style="brackets" if m.group("open") else "sign" if negative else None,
        formatted=bool(
            m.group("cur")
            or m.group("cur2")
            or m.group("open")
            or m.group("trail")
            or re.search(r"[,' \u00a0\u202f]", body)
            or "−" in signs
        ),
    )


def _identifier(name: str, values: list[str]) -> bool:
    """Codes are never numbers: an id-like column name, a leading zero (`00412`), a phone number (`+44 20 ...`)."""
    if IDENTIFIER_NAME.search(name):
        return True
    for v in values:
        digits = re.match(r"^[(\s$€£¥A-Z]*([-+−]?)\s*(\d+)", v.strip())
        if v.strip().startswith("+") and sum(c.isdigit() for c in v) >= 7:
            return True
        if (
            digits
            and len(digits.group(2)) > 1
            and digits.group(2).startswith("0")
            and not re.match(r"^0[.,]\d", v.strip().lstrip("($€£¥-−+ "))
        ):
            return True
    return False


def _marks(amounts: list[_Amount]) -> set[str]:
    """The decimal marks every value can be read with, one thousands separator for the whole column."""
    marks = set.intersection(*(set(a.readings) for a in amounts))
    return {mark for mark in marks if len({a.readings[mark][0] for a in amounts if a.readings[mark][0]}) <= 1}


def _column_marks(table: pa.Table) -> dict[str, set[str]]:
    """For each text column whose every value is a number written for people: the decimal marks it can be read with."""
    out = {}
    for f in table.schema:
        if not pa.types.is_string(f.type):
            continue
        values = [v for v in table.column(f.name).to_pylist() if v not in (None, "")]
        amounts = [_amount(v) for v in values]
        if values and all(amounts) and any(a.formatted for a in amounts) and not _identifier(f.name, values):
            out[f.name] = _marks(amounts)
    return out


def raw_number_marks(path: Path) -> dict[str, set[str]]:
    """The decimal marks of the number columns of another file of the export, to settle `1,234` in this one."""
    try:
        text = _decode(path.read_bytes())
    except OSError:
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        utf8 = Path(tmp) / "data.csv"
        utf8.write_text(text, encoding="utf-8", newline="")
        try:
            return _column_marks(_duck_csv(utf8, sample_size=-1, all_varchar=True))
        except duckdb.Error:
            return {}


def _mark_question(name: str, values: list[str]) -> dict:
    v = next((x for x in values if re.search(r"\d[.,]\d{3}(?!\d)", x)), values[0])
    point, comma = (_amount(v).readings.get(m) for m in (".", ","))
    say = lambda r: "not a number" if r is None else f"{r[1]:,}".replace(",", " ")  # noqa: E731
    return {
        "kind": "decimal_mark",
        "column": name,
        "text": f"Column {name}: every value can be read with a decimal point or a decimal comma, so {v} is "
        f"{say(point)} or {say(comma)}. Which is it?",
        "examples": values[:3],
        "choices": [
            {"id": "point", "label": f"decimal point: {v} is {say(point)}"},
            {"id": "comma", "label": f"decimal comma: {v} is {say(comma)}"},
            {"id": "text", "label": "keep the column as text"},
        ],
        "recommended": None,
        "why": "nothing in the file or the other files of its export shows which; the computer's language settings "
        "are not proof",
    }


def _numbers(
    table: pa.Table, path: Path, notes: list[str], decisions: Decisions, exact: dict | None = None
) -> pa.Table:
    """Text columns of numbers written for people: currency signs (`$1,234.50`, `12,00 €`), brackets or a trailing
    minus for negatives, thousands separators, a decimal comma. A column is converted only when every filled value
    fits one format; a column that holds several formats or currencies stays text, with a note. `1,234` and `1.234`
    can be read two ways: the column's own values decide, then the other files of the export, then the file's other
    number columns; otherwise the file asks. Codes (an id-like name, leading zeros, phone numbers) are never
    converted, and neither is a column that is text in the table the file goes into."""
    marks_of = _column_marks(table)
    sibling_marks: list | None = None
    for f in table.schema:
        if not pa.types.is_string(f.type):
            continue
        name = f.name
        values = [v for v in table.column(name).to_pylist() if v not in (None, "")]
        if not values or _identifier(name, values):
            continue
        amounts = [_amount(v) for v in values]
        parsed = [a for a in amounts if a]
        if not any(a.formatted for a in parsed):
            continue
        if len(parsed) < len(values):
            if len(parsed) * 2 >= len(values):
                odd = next(v for v, a in zip(values, amounts, strict=True) if a is None)
                notes.append(f"column {name}: kept as text: most values are numbers, but not all ({odd!r})")
            continue
        if name in decisions.text_columns:
            notes.append(
                f"column {name}: kept as text, as it is in the table {decisions.text_columns[name]}, although its "
                f"values are numbers (for example {values[0]!r}); to store numbers, {INTO_NEW}"
            )
            continue
        currencies = sorted({a.currency for a in parsed if a.currency})
        if len(currencies) > 1:
            example = next(a.text for a in parsed if a.currency == currencies[1])
            notes.append(
                f"column {name}: kept as text: it holds amounts in more than one currency ({', '.join(currencies)}; "
                f"for example {example!r}), which are not one number"
            )
            continue
        marks = marks_of.get(name, set())
        if not marks:
            styles = {tuple(sorted((m, g) for m, (g, _) in a.readings.items())): a.text for a in parsed}
            a, b = list(styles.values())[:2]
            notes.append(f"column {name}: kept as text: its values are written in more than one format ({a!r}, {b!r})")
            continue
        why = None
        if len(marks) == 2:
            answer = decisions.answers.get(("decimal_mark", name))
            if answer == "text":
                notes.append(f"column {name}: kept as text, as you answered")
                continue
            if answer in DECIMAL_MARKS:
                marks, why = {DECIMAL_MARKS[answer]}, "as you answered"
            else:
                if sibling_marks is None:
                    sibling_marks = [(p.name, raw_number_marks(p)) for p in decisions.siblings() if p != path]
                seen = {m for _, ms in sibling_marks if len(ms.get(name, set())) == 1 for m in ms[name]}
                if len(seen) == 1:
                    source = next(n for n, ms in sibling_marks if ms.get(name) == seen)
                    marks, why = seen, f"as {source} of the same export shows"
                else:
                    others = {m for c, ms in marks_of.items() if c != name and len(ms) == 1 for m in ms}
                    if len(others) == 1 and not seen:
                        marks, why = others, "as the file's other number columns show"
                    elif not decisions.ask:
                        continue
                    else:
                        raise NeedsAnswer(_mark_question(name, values))
        mark = next(iter(marks))
        numbers = [a.readings[mark][1] for a in parsed]
        group = next((a.readings[mark][0] for a in parsed if a.readings[mark][0]), "")
        it = iter(numbers)  # a double here; `_decimals` makes exact decimals of amounts
        exact_values = [None if v in (None, "") else next(it) for v in table.column(name).to_pylist()]
        if exact is not None:
            exact[name] = exact_values
        out = [None if v is None else float(v) for v in exact_values]
        col = pa.array(out, pa.float64())
        table = table.set_column(table.schema.get_field_index(name), name, col)
        how = [f"decimal {'point' if mark == '.' else 'comma'}"]
        if group:
            how.append(
                "thousands separator " + {" ": "space", "\u00a0": "space", "\u202f": "space"}.get(group, repr(group))
            )
        if currencies:
            how.append(f"the currency {currencies[0]} removed")
        if any(a.negative_style == "brackets" for a in parsed):
            how.append("brackets read as minus")
        if why:
            how.append(why)
        example = next((a.text for a in parsed if a.formatted), values[0])
        notes.append(f"column {name}: read as numbers ({'; '.join(how)}), for example {example!r}")
    return table


DECIMAL_DIGITS = 4  # at most this many digits after the point: amounts (money, rates); more: measurements, doubles
PLAIN_NUMBER = re.compile(r"[-+]?(\d+(\.\d*)?|\.\d+)")  # 12, 12.50, .99, 5.
ANY_NUMBER = re.compile(r"[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?")  # also 1E-3
_fractions_cache: dict = {}


def _fraction_digits(d: decimal.Decimal) -> int:
    exp = d.as_tuple().exponent
    return -exp if isinstance(exp, int) and exp < 0 else 0


def _whole_digits(d: decimal.Decimal) -> int:
    t = d.as_tuple()
    return max(len(t.digits) + t.exponent, 1) if isinstance(t.exponent, int) else 1


def _exact_numbers(values: list, exponent: bool = False) -> list | None:
    """The values of a column as Decimals, exactly as written (`12.5`, `7.25`, `10`, `.99`, `5.`); None when one is
    not a plain number (`inf`, or an exponent such as `1E-3`, unless `exponent`: then it is the exact value)."""
    pattern = ANY_NUMBER if exponent else PLAIN_NUMBER
    out = []
    for v in values:
        if v in (None, ""):
            out.append(None)
        elif pattern.fullmatch(v.strip()):
            out.append(decimal.Decimal(v.strip()))
        else:
            return None
    return out


def raw_fractions(path: Path) -> dict[str, int]:
    """For each number column of another file of the export: the most digits after the decimal point, to give the
    export's files one scale (or, with more than DECIMAL_DIGITS, to read the column as before in every file)."""
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key in _fractions_cache:
        return _fractions_cache[key]
    out: dict[str, int] = {}
    try:
        text = _decode(path.read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            utf8 = Path(tmp) / "data.csv"
            utf8.write_text(text, encoding="utf-8", newline="")
            raw = _duck_csv(utf8, sample_size=-1, all_varchar=True)
    except (OSError, ReadError, duckdb.Error):
        return {}
    for f in raw.schema:
        values = [v for v in raw.column(f.name).to_pylist() if v not in (None, "")]
        numbers = _exact_numbers(values)
        if numbers is None:
            amounts = [_amount(v) for v in values]
            if not values or not all(amounts) or any(set(a.readings) != {"."} for a in amounts if a):
                continue
            numbers = [a.readings["."][1] for a in amounts]
        if numbers and not _identifier(f.name, values):
            out[f.name] = max(_fraction_digits(n) for n in numbers)
    _fractions_cache[key] = out
    return out


WHOLE = re.compile(r"^[+-]?\d+$")


def _whole_doubles(table: pa.Table, texts: pa.Table | None, notes: list[str]) -> pa.Table:
    """A column of whole numbers larger than a 64-bit integer holds. DuckDB 2 reads it as a 128-bit integer
    (38 digits) or as a number type of its own beyond that (`parse` keeps those as text). DuckDB 1.5, which
    Python 3.10 gets, reads it as a double and loses digits, without a word. Such a column is read again from its
    values as written, so every version gives the same: decimal(38,0), or text beyond 38 digits."""
    if texts is None:
        return table
    for f in table.schema:
        if not pa.types.is_floating(f.type) or f.name not in texts.schema.names:
            continue
        written = [v.strip() if v is not None else None for v in texts.column(f.name).to_pylist()]
        filled = [v for v in written if v]
        if not filled or not all(WHOLE.match(v) for v in filled):
            continue
        at = table.schema.get_field_index(f.name)
        if any(len(v.lstrip("+-")) > 38 for v in filled):
            notes.append(f"column {f.name}: numbers of more than 38 digits, which no number type holds: kept as text")
            table = table.set_column(at, pa.field(f.name, pa.string()), pa.array(written, pa.string()))
        else:
            numbers = [decimal.Decimal(v) if v else None for v in written]
            table = table.set_column(
                at, pa.field(f.name, pa.decimal128(38, 0)), pa.array(numbers, pa.decimal128(38, 0))
            )
    return table


def _decimals(
    table: pa.Table,
    texts: pa.Table | None,
    exact: dict,
    path: Path,
    notes: list[str],
    decisions: Decisions,
    reread: str = "",
) -> pa.Table:
    """Amounts become exact decimals: a number column where at least one value has a fraction, none more than
    DECIMAL_DIGITS digits after the point and none an exponent (`12.5`, `10`, `7.25`; `$1,234.50` after `_numbers`).
    The scale is the most digits after the point in the file and in the other files of its export, at least 2; the
    precision 18, or more when the values need it (at most 38). Whole numbers stay whole, unless the export's other
    files have fractions in that column; when one of them has more than DECIMAL_DIGITS, the column is read as before
    in every file, so the order of import does not matter. A column that is a decimal in the table takes any digits,
    exactly; one that is a double there stays a double, with a note."""
    siblings: dict | None = None

    def sibling_digits(name: str) -> int:
        nonlocal siblings
        if siblings is None:
            siblings = {}
            for p in decisions.siblings():
                if p != path:
                    for c, n in raw_fractions(p).items():
                        siblings[c] = max(siblings.get(c, 0), n)
        return siblings.get(name, 0)

    for f in table.schema:
        name = f.name
        is_float, is_int = pa.types.is_floating(f.type), pa.types.is_integer(f.type)
        if not (is_float or is_int):
            continue
        before = decisions.table_types.get(name)
        into_decimal = before is not None and pa.types.is_decimal(before)
        if name in exact:
            numbers = exact[name]
        elif texts is not None and name in texts.schema.names:
            # into a decimal column, `1E-3` is read as the exact 0.001: the column is exact already
            numbers = _exact_numbers(texts.column(name).to_pylist(), exponent=into_decimal)
        else:
            if is_float and reread:
                notes.append(f"column {name}: stored as an approximate number (a double), not exactly: {reread}")
            continue
        if numbers is None or all(n is None for n in numbers):
            continue
        filled = [n for n in numbers if n is not None]
        if is_int and _identifier(name, [str(n) for n in filled]):
            continue
        most = max(_fraction_digits(n) for n in filled)
        if before is not None and pa.types.is_floating(before):
            if most:
                notes.append(
                    f"column {name}: stored as an approximate number, as it is in the table it goes into, which an "
                    f"earlier version made; to store exact amounts, {INTO_NEW}"
                )
            continue
        if into_decimal:
            scale = max(before.scale, most)
        else:
            others = sibling_digits(name)
            if most > DECIMAL_DIGITS or others > DECIMAL_DIGITS:
                continue  # an approximate number in this file or another of the export: the export reads as before
            if not most and not others:
                continue  # whole numbers in the whole export: they stay whole
            scale = max(2, most, others)
        precision = max(18, max(_whole_digits(n) for n in filled) + scale)
        if before is not None and pa.types.is_decimal(before) and before.scale == scale:
            precision = max(precision, before.precision)
        if precision > 38:
            continue
        t = pa.decimal128(precision, scale)
        table = table.set_column(table.schema.get_field_index(name), name, pa.array(numbers, t))
        notes.append(f"column {name}: exact amounts, stored as decimal({precision},{scale})")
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
        raise ReadError(f"{path.name} could not be read as a Parquet file.{DETAILS}{e}") from e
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
    if pa.types.is_decimal(t):
        return f"decimal({t.precision},{t.scale})"
    if pa.types.is_floating(t):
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
