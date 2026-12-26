"""Read a SQLite database file: its tables become Arrow tables, one per table, with the types the database declares.

SQLite's typing is loose: a column declared INTEGER may hold text, and a DATE is whatever text was stored. So the
declared type is the starting point and the stored values decide: a column keeps its declared type when every value
fits it, and otherwise becomes a type that holds all of its values exactly (a string at worst). Each such change is
reported as a note, with a value that shows why, so nothing is converted silently. The file is opened read-only.

| declared (or SQLite affinity)            | stored as                                                                |
| INTEGER, INT, BIGINT, BOOLEAN, ...       | long; double if some values are real; string if some are not numbers     |
| REAL, FLOAT, DOUBLE                      | double; string if some values are text                                   |
| NUMERIC, DECIMAL(p,s)                    | decimal(p,s) when declared and every value fits; else long or double     |
| TEXT, VARCHAR, CHAR, CLOB, JSON, ...     | string                                                                   |
| DATE, DATETIME, TIMESTAMP, TIME          | string: SQLite keeps them as text, and SQL written for it (substr, LIKE, |
|                                          | text comparison) keeps working; convert a column with a type override    |
| BLOB                                     | binary                                                                   |
| no declared type                         | by value: long, double, string or binary                                 |

A BOOLEAN is the integers 0 and 1 in SQLite, so it is a long here. Dates and times are text in SQLite and stay text:
turning them into Iceberg dates would change what `substr(d, 1, 4)` or `d LIKE '2020%'` mean, so that is the user's
choice (a column type override), not an import default.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa

from .readers import DETAILS, ReadError

CHUNK = 50_000
SPECIAL_FLOATS = ("inf", "+inf", "-inf", "infinity", "+infinity", "-infinity", "nan", "+nan", "-nan")
_SPECIAL_SQL = "(" + ", ".join(f"'{w}'" for w in SPECIAL_FLOATS) + ")"


@dataclass
class DbObject:
    name: str
    kind: str  # table | view | virtual
    sql: str | None


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class _Decoder:
    """SQLite text as UTF-8; bytes that are not valid UTF-8 are replaced and counted, so it can be reported."""

    def __init__(self) -> None:
        self.bad = 0

    def __call__(self, raw: bytes) -> str:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            self.bad += 1
            return raw.decode("utf-8", "replace")


def _connect(path: Path) -> tuple[sqlite3.Connection, _Decoder]:
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise ReadError(f"cannot open the SQLite database: {e}") from e
    decoder = _Decoder()
    con.text_factory = decoder
    return con, decoder


def list_objects(path: Path) -> list[DbObject]:
    """The tables and views of a database file (SQLite's own `sqlite_*` tables are left out)."""
    try:
        con, _ = _connect(path)
        with closing(con):
            rows = con.execute(
                "SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view') "
                "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
            ).fetchall()
    except sqlite3.Error as e:
        raise ReadError(f"{path.name} could not be read as a SQLite database.{DETAILS}{e}") from e
    return [
        DbObject(
            name,
            "virtual" if kind == "table" and (sql or "").lstrip().upper().startswith("CREATE VIRTUAL") else kind,
            sql,
        )
        for kind, name, sql in rows
    ]


def affinity(declared: str) -> str:
    """SQLite's column affinity rules (https://sqlite.org/datatype3.html, section 3.1)."""
    d = declared.upper()
    if "INT" in d:
        return "integer"
    if any(x in d for x in ("CHAR", "CLOB", "TEXT")):
        return "text"
    if "BLOB" in d or d.strip() == "":
        return "blob"
    if any(x in d for x in ("REAL", "FLOA", "DOUB")):
        return "real"
    return "numeric"


def _kind(declared: str) -> str:
    """What the declared type says about the values, beyond its affinity."""
    d = re.sub(r"\(.*\)", "", declared.upper()).strip()
    if d in ("DATE", "DATETIME", "TIME") or d.startswith("TIMESTAMP"):
        return "datetext"  # text in SQLite, and text here
    if d.startswith("BOOL"):
        return "integer"  # the integers 0 and 1
    if d in ("DECIMAL", "DEC", "NUMERIC") and re.search(r"\(\s*\d+\s*,\s*\d+\s*\)", declared):
        return "decimal"
    if d in ("BLOB", "BINARY", "VARBINARY") or d.startswith("BLOB"):
        return "binary"
    return affinity(declared)


@dataclass
class Plan:
    """How one column is stored: the Arrow type, how its values are converted, and a note when this is not the
    declared type's usual mapping."""

    name: str
    declared: str
    type: pa.DataType
    how: str  # long | double | string | text-of-any | date | timestamp | time | boolean | decimal | binary
    note: str | None = None
    empty_null: bool = False  # the empty strings stored in a numeric column are read as null


def _counts(con: sqlite3.Connection, table: str, cols: list[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """Per column, in one pass over the table: how many values of each SQLite storage class."""
    exprs: list[str] = []
    keys: list[tuple[str, str]] = []

    def add(col: str, key: str, expr: str) -> None:
        exprs.append(f"COALESCE(SUM({expr}), 0)")
        keys.append((col, key))

    for name, _ in cols:
        c = _q(name)
        for klass in ("integer", "real", "text", "blob", "null"):
            add(name, klass, f"typeof({c}) = '{klass}'")
    if not exprs:
        return {}
    out: dict[str, dict[str, int]] = {name: {} for name, _ in cols}
    # SQLite allows 2000 result columns; wider tables are counted in slices
    for i in range(0, len(exprs), 1500):
        row = con.execute(f"SELECT {', '.join(exprs[i : i + 1500])} FROM {_q(table)}").fetchone()
        for (col, key), n in zip(keys[i : i + 1500], row, strict=True):
            out[col][key] = int(n)
    return out


def _example(con: sqlite3.Connection, table: str, col: str, where: str) -> str:
    row = con.execute(f"SELECT {_q(col)} FROM {_q(table)} WHERE {where} LIMIT 1").fetchone()
    return "" if row is None else f" (for example {row[0]!r})"


def _decimal_fits(con: sqlite3.Connection, table: str, col: str, p: int, s: int) -> bool:
    for (v,) in con.execute(f"SELECT {_q(col)} FROM {_q(table)} WHERE typeof({_q(col)}) IN ('real', 'integer')"):
        try:
            d = Decimal(repr(v))
        except InvalidOperation:
            return False
        sign, digits, exp = d.as_tuple()
        if not isinstance(exp, int) or -exp > s or len(digits) + max(exp, 0) > p:
            return False
        if len(digits) + (exp if exp > 0 else 0) - max(-exp, 0) > p - s:  # digits left of the point
            return False
    return True


def plan_column(con: sqlite3.Connection, table: str, name: str, declared: str, c: dict[str, int]) -> Plan:
    nonnull = sum(c.get(k, 0) for k in ("integer", "real", "text", "blob"))
    ints, reals, texts, blobs = c.get("integer", 0), c.get("real", 0), c.get("text", 0), c.get("blob", 0)
    kind = _kind(declared)
    shown = declared or "(none)"
    col = _q(name)
    empties = specials = 0
    if texts and ints + reals and kind in ("integer", "real", "numeric", "decimal"):
        empties = con.execute(
            f"SELECT COUNT(*) FROM {_q(table)} WHERE typeof({col}) = 'text' AND {col} = ''"
        ).fetchone()[0]
        specials = con.execute(
            f"SELECT COUNT(*) FROM {_q(table)} WHERE typeof({col}) = 'text' AND lower({col}) IN {_SPECIAL_SQL}"
        ).fetchone()[0]
    if (empties or specials) and empties + specials == texts:
        # numbers, '' and the text SQLite keeps for infinity and not-a-number: '' is "no value" (null), and the
        # special words are the floats they spell, so the column is numbers
        base = plan_column(con, table, name, declared, {**c, "text": 0, "null": c.get("null", 0) + empties})
        if base.how in ("long", "double", "decimal"):
            notes = []
            if empties:
                notes.append(
                    f"column {name}: declared {shown}; {empties} empty-string values ('') were read as null, "
                    "so the numbers stay numbers"
                )
            if specials:
                example = con.execute(
                    f"SELECT {col} FROM {_q(table)} WHERE typeof({col}) = 'text' AND lower({col}) IN {_SPECIAL_SQL} "
                    "LIMIT 1"
                ).fetchone()[0]
                notes.append(
                    f"column {name}: declared {shown}; {specials} text values spell infinity or not-a-number "
                    f"(for example {example!r}) and were read as those floats; stored as double"
                )
                return Plan(name, declared, pa.float64(), "double", "\n".join(notes), empty_null=True)
            return Plan(base.name, declared, base.type, base.how, notes[0], empty_null=True)

    def as_text(why: str) -> Plan:
        return Plan(
            name, declared, pa.string(), "text-of-any", f"column {name}: declared {shown}, {why}; stored as string"
        )

    if nonnull == 0:  # an empty table or an all-null column: the declared type alone
        if kind == "decimal":
            p, s = _precision(declared)
            return (
                Plan(name, declared, pa.decimal128(p, s), "decimal")
                if p <= 38
                else Plan(name, declared, pa.float64(), "double")
            )
        simple = {
            "integer": (pa.int64(), "long"),
            "real": (pa.float64(), "double"),
            "numeric": (pa.float64(), "double"),
            "text": (pa.string(), "string"),
            "datetext": (pa.string(), "string"),
            "binary": (pa.binary(), "binary"),
        }
        if kind == "blob":  # no declared type and no values
            return Plan(
                name,
                declared,
                pa.string(),
                "string",
                f"column {name}: no declared type and no values; stored as string",
            )
        t, how = simple[kind]
        return Plan(name, declared, t, how)

    if kind == "decimal":
        p, s = _precision(declared)
        if ints + reals == nonnull and p <= 38 and _decimal_fits(con, table, name, p, s):
            return Plan(name, declared, pa.decimal128(p, s), "decimal")
        kind = "numeric"
    if kind == "binary":
        if blobs == nonnull:
            return Plan(name, declared, pa.binary(), "binary")
        return as_text(f"{nonnull - blobs} of {nonnull} values are not binary")

    # by what is stored: SQLite's declared type is only a hint about it
    if kind == "datetext":
        if texts == nonnull:
            return Plan(name, declared, pa.string(), "string")
        example = _example(con, table, name, f"typeof({col}) != 'text' AND {col} IS NOT NULL")
        return as_text(f"{nonnull - texts} of {nonnull} values are not text{example}")
    if ints == nonnull and kind in ("integer", "numeric", "blob"):
        return Plan(
            name,
            declared,
            pa.int64(),
            "long",
            f"column {name}: no declared type; every value is an integer, stored as long" if kind == "blob" else None,
        )
    if ints + reals == nonnull and kind in ("integer", "real", "numeric", "blob"):
        note = None
        if kind == "integer":
            note = f"column {name}: declared {shown}, but {reals} values are not whole numbers; stored as double"
        elif kind == "blob":
            note = f"column {name}: no declared type; the values are numbers, stored as double"
        return Plan(name, declared, pa.float64(), "double", note)
    if texts == nonnull and kind in ("text", "numeric", "blob", "integer", "real"):
        note = None
        if kind in ("integer", "real"):
            example = _example(con, table, name, f"typeof({col}) = 'text'")
            note = f"column {name}: declared {shown}, but every value is text{example}; stored as string"
        elif kind == "blob":
            note = f"column {name}: no declared type; every value is text, stored as string"
        return Plan(name, declared, pa.string(), "string", note)
    if blobs == nonnull and kind in ("blob", "text"):
        note = f"column {name}: every value is binary, stored as binary" if kind == "text" else None
        return Plan(name, declared, pa.binary(), "binary", note)
    parts = [f"{n} {k}" for k, n in (("integer", ints), ("real", reals), ("text", texts), ("blob", blobs)) if n]
    where = f"typeof({col}) = 'text'" if texts and (ints or reals) else f"typeof({col}) = 'blob'" if blobs else "0"
    return as_text(f"it holds mixed values ({', '.join(parts)} values){_example(con, table, name, where)}")


def _precision(declared: str) -> tuple[int, int]:
    m = re.search(r"\(\s*(\d+)\s*,\s*(\d+)\s*\)", declared)
    return (int(m.group(1)), int(m.group(2))) if m else (38, 0)


def _type_text(t: pa.DataType) -> str:
    return {"int64": "long", "double": "double", "string": "string"}.get(str(t), str(t))


def _convert(plan: Plan, values: list):
    h = plan.how
    if plan.empty_null:
        values = [None if v == "" else v for v in values]
    if h == "double":
        return pa.array([None if v is None else float(v) for v in values], pa.float64())
    if h in ("long", "string", "binary"):
        return pa.array(values, plan.type)
    if h == "text-of-any":
        return pa.array(
            [
                None
                if v is None
                else v
                if isinstance(v, str)
                else repr(v)
                if isinstance(v, float)
                else v.decode("utf-8", "replace")
                if isinstance(v, bytes)
                else str(v)
                for v in values
            ],
            pa.string(),
        )
    if h == "decimal":
        return pa.array([None if v is None else Decimal(repr(v)) for v in values], plan.type)
    raise ValueError(h)


def read_table(path: Path, name: str) -> tuple[pa.Table, list[str]]:
    """One table of the database as an Arrow table, plus notes on every column that is not stored as declared."""
    try:
        con, decoder = _connect(path)
        with closing(con):
            return _read(con, decoder, name)
    except sqlite3.Error as e:
        raise ReadError(f"cannot read table {name} of the SQLite database: {e}") from e


def _read(con: sqlite3.Connection, decoder: _Decoder, table: str) -> tuple[pa.Table, list[str]]:
    info = con.execute(f"PRAGMA table_xinfo({_q(table)})").fetchall()
    if not info:
        raise ReadError(f"the SQLite database has no table named {table}")
    declared = {r[1]: r[2] or "" for r in info}
    cur = con.execute(f"SELECT * FROM {_q(table)} LIMIT 0")
    names = [d[0] for d in cur.description]
    cols = [(n, declared.get(n, "")) for n in names]
    counts = _counts(con, table, cols)
    plans = [plan_column(con, table, n, d, counts.get(n, {})) for n, d in cols]
    chunks = []
    try:
        cur = con.execute(f"SELECT * FROM {_q(table)}")
        while rows := cur.fetchmany(CHUNK):
            columns = list(zip(*rows, strict=True))
            chunks.append(
                pa.table([_convert(p, list(col)) for p, col in zip(plans, columns, strict=True)], names=names)
            )
    except (ValueError, OverflowError, TypeError, ArithmeticError) as e:
        raise ReadError(f"cannot convert a value in table {table}: {e}") from e
    schema = pa.schema([pa.field(p.name, p.type) for p in plans])
    table_out = pa.concat_tables(chunks) if chunks else schema.empty_table()
    notes = [p.note for p in plans if p.note]
    if decoder.bad:
        notes.append(f"{decoder.bad} text values were not valid UTF-8; the invalid bytes were replaced with U+FFFD")
    return table_out, notes
