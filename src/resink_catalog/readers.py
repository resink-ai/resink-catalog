"""Turn a data file into an Arrow table. CSV goes through DuckDB's sniffer; Parquet is read directly."""

from __future__ import annotations

import codecs
import hashlib
import re
import tempfile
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
            return read_csv(path, _raw=raw).schema.names
        except ReadError:
            pass
    return read_csv(path).schema.names


ZERO_OFFSET = re.compile(r"(\+00(:?00)?|Z)\s*$")


def read_csv(path: Path, _raw: bytes | None = None) -> pa.Table:
    return read_csv_notes(path, _raw)[0]


def read_csv_notes(path: Path, _raw: bytes | None = None) -> tuple[pa.Table, list[str]]:
    """The CSV as an Arrow table, and notes on what was changed to make it importable."""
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
            return duckdb.read_csv(str(utf8), sample_size=-1, ignore_errors=False).to_arrow_table()

        try:
            table = parse(text)
        except duckdb.Error as e:
            # `\r\r\n` is what a CRLF file becomes after one more text-mode newline translation (Windows tools do
            # this), and DuckDB's sniffer fails on it for a file without data rows. It is repaired only in a file
            # with no quote character, where every such sequence is a record separator. With quotes it could be
            # inside a value, so the file is refused rather than imported with altered data.
            msg = str(e).splitlines()[0].replace(str(utf8), path.name)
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
        table = _keep_offsets(table, utf8, notes)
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
    raw = duckdb.read_csv(str(utf8), sample_size=-1, dtype=dict.fromkeys(cols, "VARCHAR")).to_arrow_table()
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


def read_file_notes(path: Path, fmt: str) -> tuple[pa.Table, list[str]]:
    """The file as an Arrow table, and notes on what was changed to make it importable."""
    if fmt == "csv":
        return read_csv_notes(path)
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
