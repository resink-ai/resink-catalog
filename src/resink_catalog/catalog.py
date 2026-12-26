"""The Local Catalog as a library: tables, sources, import and queries. The CLI, the HTTP API and scripts use this."""

from __future__ import annotations

import datetime as dt
import decimal
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import warnings
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from dataclasses import field as dc_field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
from pyiceberg.exceptions import NamespaceAlreadyExistsError, NoSuchNamespaceError, NoSuchTableError
from pyiceberg.expressions import And, EqualTo, In, NotEqualTo, NotIn

from . import columns as cm
from . import first_lines
from . import repeats as rp
from .home import default_home, ensure_home, init_db
from .lock import CatalogLock
from .query import cancel_query, column_types, json_value, query_arrow, run_query
from .readers import (
    DETAILS,
    INTO_NEW,
    PACKAGE_SUFFIXES,
    XLSX_SUFFIXES,
    Decisions,
    NeedsAnswer,
    ReadError,
    added_columns,
    apply_types,
    detect_format,
    file_hash,
    free_name,
    local_field,
    moment_field,
    read_file_notes,
    skip_reason,
    type_name,
)
from .restore_journal import recover as recover_interrupted_restore
from .sample import ABOUT as SAMPLE_ABOUT
from .sample import folder_of
from .sample import settle as settle_sample
from .sample import tables as sample_tables
from .schema_rules import push_under_new_name
from .sqlite_reader import list_objects, read_table
from .store import DEFAULT_NAMESPACE, open_iceberg, slug, split_name
from .versions import one_write, versions

log = logging.getLogger(__name__)

FILES_PROPERTY = "resink.files"  # a snapshot property: the file (or sheet) whose import made this version, as JSON
SOURCE_COLUMN = "_source_file"  # present in tables built from several export files of one source
SOURCE_FIELDS = (
    *"id root_id path member format content_hash target_table mode last_import status error rows".split(),
    "column_types",
    "question",
    "date_basis",
    "repeats",
)
DATE_PARTS = re.compile(r"(\d{4}[-_]?\d{2}[-_]?\d{2}|\d{8}|\d{4}[-_]\d{2}|\d+)")


# Sources `import` takes up. A waiting source is tried again: another file of its export may now settle its question.
PENDING = ("proposed", "changed", "error", "waiting")
NOT_COMPLETE_FILES = 3  # files named in `not_complete`; the others are counted in `more` (a small AI tool result)

SOURCES_OF_TEXT = ("user", "ai")  # who wrote a tag or note
MAX_TAG, MAX_TAGS_PER_CALL, MAX_NOTE = 64, 20, 5000
# Cumulative limits, so a looping or injected assistant cannot fill the disk or the reader's context. The AI's
# limits are lower than the user's, so it can never use up the room the user needs.
LIMITS = {
    "ai": {"tags_per_table": 30, "notes_per_table": 100, "notes_total": 5000},
    "user": {"tags_per_table": 100, "notes_per_table": 1000, "notes_total": 50000},
}
NOTES_PAGE = 50


class ImportErrorForUser(Exception):
    """Raised for problems the user can act on (unknown folder, nothing proposed)."""


@dataclass
class ImportResult:
    source_id: int
    path: str
    table: str
    outcome: str  # created | updated | unchanged | kept | error | skipped | waiting
    rows: int | None = None
    error: str | None = None
    notes: list[str] = dc_field(default_factory=list)  # what was changed to make the file importable
    question: dict | None = None  # outcome 'waiting': what the user must answer (see readers.NeedsAnswer)
    member: str = ""  # the sheet of a workbook, or the table of a SQLite file ("" for a CSV or Parquet file)

    def as_dict(self) -> dict:
        return asdict(self)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _group_key(path: Path) -> str:
    """'sales_2026-10-01.csv' and 'sales_2026-10-02.csv' share the key 'sales_#', and so do 'sales Aug 2026.csv' and
    'sales Sep 2026.csv' ('sales #'), 'may_orders.csv' and 'june_orders.csv' ('#_orders'): a month's name counts as a
    whole word only ('mark.csv' and 'marketing.csv' are no months). Files of one key are an export only when there
    are at least two and their columns match (`_plan`); a single file keeps its own name."""
    return _sheet_key(path.stem)


def _sheet_key(member: str) -> str:
    """'Aug 2026', 'Sep 2026', '2026-10', 'Aug', 'Okt', '8月' and 'Q3' share the key '#': sheets of a workbook named by
    their period, with or without its year."""
    key = rp.NAMED_PERIOD.sub("#", rp.base_stem(member).lower())
    return DATE_PARTS.sub("#", rp.PERIOD_WORD.sub("#", key))


def _source_name(s) -> str:
    """What a file of an export is called in its table's `_source_file`: the file's name, or `book.xlsx#Aug 2026`
    for a sheet of a workbook (its sheets of one name pattern are an export of their own)."""
    name = Path(s["path"]).name
    return f"{name}#{s['member']}" if s["member"] else name


def _file_scope(path: str, member: str, digest: str) -> str:
    """Where an answer about one file's content holds: that file, as it is now."""
    return f"file:{path}::{member}@{digest}"


def _scope(path: str, member: str = "") -> str:
    """Where an answer holds: the file's folder and name pattern (and table, for a database file), so the answer
    about 'orders_2026-10.csv' also holds for 'orders_2026-11.csv' next to it."""
    p = Path(path)
    if member and p.suffix.lower() in XLSX_SUFFIXES:  # a sheet: the sheets of its name pattern, in the workbooks
        return f"{p.parent / (_group_key(p) + p.suffix.lower())}::{_sheet_key(member)}"  # of the folder's pattern
    return str(p.parent / (_group_key(p) + p.suffix.lower())) + (f"::{member}" if member else "")


class Catalog:
    def __init__(self, home: Path | str | None = None, lock: bool = True):
        self._closed = False
        self._lock = None
        self._iceberg = None
        self.home = ensure_home(Path(home) if home else default_home())
        try:
            # shared with every other open catalog; `restore` needs it exclusive and so refuses while any is open
            self._lock = CatalogLock(self.home) if lock else None
            if lock:  # before anything opens catalog.db: finish or undo a restore that was killed half-way
                recover_interrupted_restore(self.home)
            self.db_path = init_db(self.home)
            self._iceberg = open_iceberg(self.home)
            self.migrated = self._migrate_default_namespace()
            settle_sample(self)  # after a restore into another place: the sample's rows point here from the start
        except BaseException:
            self.close()  # never leave a pooled connection or the lock behind
            raise

    @property
    def iceberg(self):
        if self._closed:
            raise ImportErrorForUser("this catalog is closed")
        return self._iceberg

    def close(self) -> None:
        """Close the Iceberg catalog's pooled SQLite connections first, then release the directory lock. Afterwards
        every operation raises: a closed catalog must not touch files a restore may be about to move. Idempotent."""
        if self._closed:
            return
        self._closed = True
        try:
            if self._iceberg is not None:
                engine = getattr(self._iceberg, "engine", None)
                if engine is not None:
                    engine.dispose()
                self._iceberg = None
        finally:
            if self._lock is not None:
                self._lock.release()

    def __enter__(self) -> Catalog:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _migrate_default_namespace(self) -> list[str]:
        """Catalogs made before the rename have their tables in `default`: move them to `main` (nothing is released
        yet, but a developer's catalog should keep working). Returns the moved table names; logs what it did."""
        old, new = "default", DEFAULT_NAMESPACE
        if (old,) not in self.iceberg.list_namespaces() or (new,) in self.iceberg.list_namespaces():
            return []
        self._ensure_namespace(new)
        moved = []
        for _, name in self.iceberg.list_tables(old):
            self.iceberg.rename_table((old, name), (new, name))  # the catalog row moves; data files stay in place
            moved.append(f"{new}.{name}")
        if not self.iceberg.list_tables(old):
            self.iceberg.drop_namespace(old)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            for m in moved:
                o = f"{old}.{m.split('.', 1)[1]}"
                conn.execute("UPDATE data_sources SET target_table = ? WHERE target_table = ?", (m, o))
                conn.execute("UPDATE tags SET table_name = ? WHERE table_name = ?", (m, o))
                conn.execute("UPDATE notes SET target = ? WHERE target = ?", (m, o))
                conn.execute(
                    "UPDATE notes SET target = ? || substr(target, ?) WHERE target LIKE ?", (m, len(o) + 1, o + ".%")
                )
        log.info("moved %d table(s) from namespace %r to %r: %s", len(moved), old, new, ", ".join(moved))
        return moved

    # ------------------------------------------------------------------ tables

    def _ensure_namespace(self, ns: str) -> None:
        try:
            self.iceberg.create_namespace(ns)
        except NamespaceAlreadyExistsError:
            pass

    def list_tables(self) -> list[dict]:
        stale = self.superseded()
        unit_notes = self._unit_notes()
        made_by_sample = sample_tables(self)  # they say so in `about`, also to an AI tool
        missing: dict[str, list[dict]] = defaultdict(list)  # files whose rows are not in the data set
        for f in self._missing_files():
            missing[f["table"].lower()].append(f)
        tags: dict[str, list[dict]] = defaultdict(list)
        for t in self.list_tags():
            tags[t["table"]].append({"id": t["id"], "tag": t["tag"], "source": t["source"]})
        out = []
        for ns in self.iceberg.list_namespaces():
            for ident in self.iceberg.list_tables(ns):
                t = self.iceberg.load_table(ident)
                snap = t.current_snapshot()
                out.append(
                    {
                        "name": ".".join(ident),
                        "columns": [f.name for f in t.schema().fields],
                        # what the import found a column's amounts are in: {"Total": "$"} (the numbers are plain)
                        "units": self._column_units(t, unit_notes.get(".".join(ident).lower(), [])),
                        "snapshots": len(versions(t)),
                        **({"about": SAMPLE_ABOUT} if ".".join(ident) in made_by_sample else {}),
                        "current_snapshot_id": snap.snapshot_id if snap else None,
                        "rows": int(snap.summary["total-records"]) if snap and snap.summary else 0,
                        "tags": tags.get(".".join(ident), []),
                        "superseded": stale.get(".".join(ident)),
                    }
                )
                if gap := _not_complete(missing.get(".".join(ident).lower(), [])):
                    out[-1]["not_complete"] = gap
        return sorted(out, key=lambda d: d["name"])

    def explore(self) -> dict:
        """What the web UI's tree needs in one call: namespaces with their tables, each table's columns and types, tags,
        and the start of its notes (so the tree can search by table, column, tag or note without a call per table)."""
        tags: dict[str, list[str]] = defaultdict(list)
        for t in self.list_tags():
            tags[t["table"]].append(t["tag"])
        stale = self.superseded()
        notes: dict[str, list[str]] = defaultdict(list)
        for n in self._all_notes():
            notes[".".join(n["target"].split(".")[:2])].append(n["body"][:300])
        spaces = []
        for ns in sorted(self.iceberg.list_namespaces()):
            tables = []
            for ident in sorted(self.iceberg.list_tables(ns)):
                t = self.iceberg.load_table(ident)
                snap = t.current_snapshot()
                name = ".".join(ident)
                tables.append(
                    {
                        "name": name,
                        "table": ident[-1],
                        "rows": int(snap.summary["total-records"]) if snap and snap.summary else 0,
                        "columns": [
                            {"name": f.name, "type": str(f.field_type), "about": _about(f.doc)}
                            for f in t.schema().fields
                        ],
                        "tags": tags.get(name, []),
                        "notes": notes.get(name, [])[:5],
                        "superseded": stale.get(name),
                    }
                )
            spaces.append({"name": ".".join(ns), "tables": tables})
        return {"namespaces": spaces}

    def _unit_notes(self) -> dict[str, list[tuple[str, str, dict[str, str]]]]:
        """Per table, each file's name (as in `_source_file`), last import and the units its last import's notes name
        ({column in lower case: unit}). Skipped and forgotten files are left out."""
        out: dict[str, list[tuple[str, str, dict[str, str]]]] = defaultdict(list)
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT target_table, path, member, last_import, last_notes FROM data_sources "
                "WHERE last_import IS NOT NULL AND status NOT IN ('skipped', 'forgotten')"
            ).fetchall()
        for table, path, member, at, notes in rows:
            units = {}
            for note in json.loads(notes) if notes else []:
                m = UNIT_NOTE.match(note)
                if m:
                    pct = "fraction (0.25 means 25%)" if m.group("pct") else None
                    units[m.group("col").lower()] = m.group("cell") or m.group("csv") or pct
            out[str(table).lower()].append((_source_name({"path": path, "member": member}), at, units))
        return out

    def _column_units(self, t, sources: list[tuple[str, str, dict[str, str]]]) -> dict[str, str]:
        """The unit of each column whose import found one, counted over the files whose rows are in the table now and
        that fill this column: "$" when every one of them gave "$"; otherwise what is known ("$ in 2 of 3 files; not
        stated in the others", "$ in 2 files, € in 1"), never a guess."""
        noted = {c for _, _, units in sources for c in units}
        columns = [f.name for f in t.schema().fields if f.name.lower() in noted]
        if not columns:
            return {}
        latest = {}  # a file's name -> its units, from its last import (two folders may hold a file of one name)
        for name, _at, units in sorted(sources, key=lambda s: s[1]):
            latest[name] = units
        names = [f.name for f in t.schema().fields]
        snap = t.current_snapshot()
        if SOURCE_COLUMN in names and snap is not None:
            key = (t.metadata_location, tuple(columns))
            cache = self.__dict__.setdefault("_filled_by_file", {})
            if key not in cache:
                if len(cache) > 256:  # one entry per table version read: keep it small
                    cache.clear()
                data = t.scan(selected_fields=(SOURCE_COLUMN, *columns)).to_arrow()
                cache[key] = {
                    c: set(pc.unique(pc.filter(data.column(SOURCE_COLUMN), pc.is_valid(data.column(c)))).to_pylist())
                    for c in columns
                }
            files_of = cache[key]
        else:  # one file at a time: the table holds the last imported file's rows
            last = max(sources, key=lambda s: s[1])[0]
            files_of = {c: {last} for c in columns}
        out = {}
        for c in columns:
            files = sorted(f for f in files_of[c] if f is not None)
            if not files:
                continue
            given = [latest.get(f, {}).get(c.lower()) for f in files]
            text = _unit_text(given)
            if text:
                out[c] = text
        return out

    def _first_line_columns(self, table: str, columns: list[str]) -> dict[str, str]:
        """The columns the last import of every file of this table found filled only on the first line of each
        group, with the key: {'Created at': 'Name'}. Files whose notes name such columns must agree (a file of
        one-line orders names none, and proves nothing either way)."""
        with closing(self._conn()) as conn:
            kept = [
                json.loads(r[0])
                for r in conn.execute(
                    "SELECT last_notes FROM data_sources WHERE target_table = ? AND last_notes IS NOT NULL "
                    "AND status NOT IN ('skipped', 'forgotten')",
                    (table,),
                )
            ]
        per_file = [{k: v for n in notes for k, v in first_lines.read_note(n, columns).items()} for notes in kept]
        per_file = [f for f in per_file if f]
        if not per_file:
            return {}
        return {c: k for c, k in per_file[0].items() if all(f.get(c) == k for f in per_file[1:])}

    def _all_notes(self) -> list[dict]:
        with closing(self._conn()) as conn:
            return [dict(r) for r in conn.execute("SELECT target, body FROM notes ORDER BY id")]

    def details(self, name: str) -> dict:
        """Where a table lives and what it is made of: size on disk, data files, location, the files it was imported
        from, when it was created and last imported, its format and its namespace."""
        ns, tbl = split_name(name)
        t = self.iceberg.load_table((ns, tbl))
        files = [task.file for task in t.scan().plan_files()]
        snaps = t.metadata.snapshots
        with closing(self._conn()) as conn:
            sources = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, path, member, format, status, last_import, root_id, last_notes FROM data_sources "
                    "WHERE target_table = ? AND status NOT IN ('skipped', 'forgotten') ORDER BY path, member",
                    (f"{ns}.{tbl}",),
                )
            ]
        imports = [x["last_import"] for x in sources if x["last_import"]]
        last_notes = [
            {
                "source_id": x["id"],
                "file": Path(x["path"]).name + (f" ({x['member']})" if x["member"] else ""),
                "at": x["last_import"],
                "notes": json.loads(x["last_notes"]),
            }
            for x in sources
            if x["last_notes"] is not None
        ]
        for x in sources:
            del x["last_notes"]
        kinds = ", ".join(sorted({f.file_format.name for f in files})) or "no data files"
        return {
            "namespace": ns,
            "table": tbl,
            "size_bytes": sum(f.file_size_in_bytes for f in files),
            "data_files": len(files),
            "location": t.location(),
            "metadata_location": t.metadata_location,
            "format": f"Iceberg v{t.metadata.format_version}, {kinds}",
            "created_ms": snaps[0].timestamp_ms if snaps else t.metadata.last_updated_ms,
            "last_updated_ms": t.metadata.last_updated_ms,
            "last_import": max(imports) if imports else None,
            "sources": sources,
            "superseded": self.superseded().get(f"{ns}.{tbl}"),
            "last_import_notes": last_notes,  # each file's last import that wrote it: [{source_id, file, at, notes}]
        }

    def push_blockers(self, name: str) -> list[str]:
        """Reasons push protocol v0 would refuse this table (empty list: it can be pushed)."""
        t = self.iceberg.load_table(split_name(name))
        blockers = []
        if not t.spec().is_unpartitioned():
            blockers.append("partitioned")
        tasks = list(t.scan().plan_files())
        if any(task.delete_files for task in tasks):
            blockers.append("delete files")  # written by merge-on-read engines such as DuckDB DELETE and UPDATE
        if any(task.file.file_format.name != "PARQUET" for task in tasks):
            blockers.append("non-Parquet data files")
        if t.metadata.format_version not in (1, 2):
            blockers.append(f"format version {t.metadata.format_version}")
        local = ".".join(split_name(name))
        for ws, cloud, since in self._left_behind(local):
            blockers.append(
                f"kept on this computer only since {since}: its copy in the cloud, {cloud} (workspace {ws}), is no "
                f"longer updated; {push_under_new_name(local)}"
            )
        blockers += self._pushed_conflicts(t, local)
        return blockers

    def _pushed_conflicts(self, t, name: str) -> list[str]:
        """A change since the version the cloud has that the cloud refuses (a first send is the current version only,
        so it is never refused for this)."""
        from .schema_rules import last_refused

        history, snap = [], t.current_snapshot()
        while snap is not None:
            history.append(snap)
            snap = t.snapshot_by_id(snap.parent_snapshot_id) if snap.parent_snapshot_id is not None else None
        history.reverse()
        ids = [s.snapshot_id for s in history]
        out = []
        for _, cloud, last in self._cloud_copies(name):
            if last in ids and (refused := last_refused(t, history[ids.index(last) :])):
                out.append(
                    f"since it was last sent to the cloud as {cloud}, {refused[1]}, which the cloud refuses; "
                    + push_under_new_name(name)
                )
        return sorted(set(out))

    # -------------------------------------------------------------- tags and notes (design section 5)

    def _canonical(self, name: str) -> str:
        """'t' -> 'main.t'; raises when the table does not exist, so annotations never point at nothing."""
        ns, tbl = split_name(name)
        try:
            self.iceberg.load_table((ns, tbl))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise ImportErrorForUser(f"no such table: {ns}.{tbl}") from None
        return f"{ns}.{tbl}"

    def _target(self, target: str) -> str:
        """A note is about a table ('shop.orders') or one of its columns ('shop.orders.amount')."""
        parts = target.split(".")
        if len(parts) >= 3:
            table, column = ".".join(parts[:2]), ".".join(parts[2:])
        elif len(parts) == 2 and not self._exists(target):
            raise ImportErrorForUser(f"no such table: {target}")
        else:
            table, column = target, None
        canonical = self._canonical(table)
        if column is not None:
            names = [f.name for f in self.iceberg.load_table(split_name(canonical)).schema().fields]
            if column not in names:
                raise ImportErrorForUser(f"table {canonical} has no column {column!r}")
            return f"{canonical}.{column}"
        return canonical

    def add_tags(self, table: str, tags: list[str], source: str = "user") -> list[dict]:
        """Add tags to a table (existing ones are kept; a tag keeps the source that first wrote it)."""
        if source not in SOURCES_OF_TEXT:
            raise ValueError("source must be 'user' or 'ai'")
        cleaned = list(dict.fromkeys(t.strip().lower() for t in tags if t and t.strip()))
        if not cleaned or len(cleaned) > MAX_TAGS_PER_CALL:
            raise ImportErrorForUser(f"give between 1 and {MAX_TAGS_PER_CALL} tags")
        if any(len(t) > MAX_TAG or any(c in t for c in "\n\r\t") for t in cleaned):
            raise ImportErrorForUser(f"a tag is at most {MAX_TAG} characters on one line")
        name = self._canonical(table)
        with closing(self._conn()) as conn, conn:
            have = {r[0] for r in conn.execute("SELECT tag FROM tags WHERE table_name = ?", (name,))}
            by_author = conn.execute(
                "SELECT COUNT(*) FROM tags WHERE table_name = ? AND source = ?", (name, source)
            ).fetchone()[0]
            if by_author + len([t for t in cleaned if t not in have]) > LIMITS[source]["tags_per_table"]:
                limit = LIMITS[source]["tags_per_table"]
                raise ImportErrorForUser(f"{name} already has {by_author} tags from {source}; the limit is {limit}")
            for tag in cleaned:
                conn.execute(
                    "INSERT OR IGNORE INTO tags (table_name, tag, source, created_at) VALUES (?, ?, ?, ?)",
                    (name, tag, source, _now()),
                )
        return self.list_tags(name)

    def list_tags(self, table: str | None = None) -> list[dict]:
        with closing(self._conn()) as conn:
            q = 'SELECT id, table_name AS "table", tag, source, created_at FROM tags'
            args: tuple = ()
            if table is not None:
                q += " WHERE table_name = ?"
                args = (self._canonical(table),)
            return [dict(r) for r in conn.execute(q + " ORDER BY table_name, tag", args)]

    def remove_tag(self, tag_id: int) -> bool:
        """Delete by id: a tag may contain any character, including '/', which cannot travel in a URL path."""
        with closing(self._conn()) as conn, conn:
            return conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,)).rowcount > 0

    def write_note(self, target: str, body: str, author: str = "user") -> dict:
        """Add a note (Markdown) about a table or one column. Notes are kept, never overwritten."""
        if author not in SOURCES_OF_TEXT:
            raise ValueError("author must be 'user' or 'ai'")
        body = body.strip()
        if not body or len(body) > MAX_NOTE:
            raise ImportErrorForUser(f"a note has between 1 and {MAX_NOTE} characters")
        where = self._target(target)
        table = ".".join(where.split(".")[:2])
        limits = LIMITS[author]
        with closing(self._conn()) as conn, conn:
            in_table = conn.execute(
                "SELECT COUNT(*) FROM notes WHERE author = ? AND (target = ? OR substr(target, 1, ?) = ?)",
                (author, table, len(table) + 1, table + "."),
            ).fetchone()[0]
            total = conn.execute("SELECT COUNT(*) FROM notes WHERE author = ?", (author,)).fetchone()[0]
            if in_table >= limits["notes_per_table"] or total >= limits["notes_total"]:
                raise ImportErrorForUser(
                    f"too many notes from {author}: {in_table} on {table} (limit {limits['notes_per_table']}), "
                    f"{total} in all (limit {limits['notes_total']}). Delete old ones first."
                )
            cur = conn.execute(
                "INSERT INTO notes (target, body, author, created_at) VALUES (?, ?, ?, ?)",
                (where, body, author, _now()),
            )
        return self.get_note(cur.lastrowid)

    def get_note(self, note_id: int) -> dict:
        with closing(self._conn()) as conn:
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            raise ImportErrorForUser(f"no such note: {note_id}")
        return dict(row)

    def list_notes(self, table: str | None = None, after: int = 0, limit: int = NOTES_PAGE) -> list[dict]:
        """Notes about a table and its columns, oldest first, one page at a time: pass the last id seen as `after`."""
        limit = max(1, min(limit, 200))
        with closing(self._conn()) as conn:
            if table is None:
                rows = conn.execute("SELECT * FROM notes WHERE id > ? ORDER BY id LIMIT ?", (after, limit))
            else:
                name = self._canonical(table)
                rows = conn.execute(  # a literal prefix, not LIKE: '_' and '%' in table names are ordinary characters
                    "SELECT * FROM notes WHERE id > ? AND (target = ? OR substr(target, 1, ?) = ?) ORDER BY id LIMIT ?",
                    (after, name, len(name) + 1, name + ".", limit),
                )
            return [dict(r) for r in rows]

    def count_notes(self, table: str) -> int:
        name = self._canonical(table)
        with closing(self._conn()) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM notes WHERE target = ? OR substr(target, 1, ?) = ?",
                (name, len(name) + 1, name + "."),
            ).fetchone()[0]

    def delete_note(self, note_id: int) -> bool:
        with closing(self._conn()) as conn, conn:
            return conn.execute("DELETE FROM notes WHERE id = ?", (note_id,)).rowcount > 0

    def table_info(self, name: str, notes_after: int = 0, notes_limit: int = NOTES_PAGE) -> dict:
        ns, tbl = split_name(name)
        t = self.iceberg.load_table((ns, tbl))
        blockers = self.push_blockers(name)
        units = self._column_units(t, self._unit_notes().get(f"{ns}.{tbl}".lower(), []))
        firsts = self._first_line_columns(f"{ns}.{tbl}", [f.name for f in t.schema().fields])
        return {
            "tags": [{"id": t["id"], "tag": t["tag"], "source": t["source"]} for t in self.list_tags(f"{ns}.{tbl}")],
            "notes": (page := self.list_notes(f"{ns}.{tbl}", notes_after, notes_limit)),
            "notes_total": self.count_notes(f"{ns}.{tbl}"),
            "notes_next": page[-1]["id"] if len(page) == max(1, min(notes_limit, 200)) else None,
            "push_ready": not blockers,
            "push_blockers": blockers,
            "name": f"{ns}.{tbl}",
            "schema": [
                {
                    "name": f.name,
                    "type": str(f.field_type),
                    "required": f.required,
                    "about": _about(f.doc),
                    **({"unit": units[f.name]} if f.name in units else {}),
                    # filled only on the first line of each `Name` (the other lines of that Name leave it empty)
                    **({"only_on_first_line_of": firsts[f.name]} if f.name in firsts else {}),
                }
                for f in t.schema().fields
            ],
            # one per write: the step inside a replacement is not listed; each with the file(s) it came from
            "snapshots": versions(t, _version_files),
            **({"about": SAMPLE_ABOUT} if f"{ns}.{tbl}" in sample_tables(self) else {}),
            # files whose rows are not in it (they wait, failed, changed or are new): above its rows and profile
            **({"not_complete": gap} if (gap := self.not_complete([f"{ns}.{tbl}"])) else {}),
            "location": t.location(),
            "details": self.details(f"{ns}.{tbl}"),
        }

    def _write(
        self, name: str, data: pa.Table, mode: str, source_file: str | None = None, files: list[str] | None = None
    ) -> tuple[bool, int]:
        """Write an Arrow table. Returns (created, rows). `source_file` replaces only that file's rows; `files` names
        the file(s) the new version comes from (describe shows them with the version)."""
        props = {FILES_PROPERTY: json.dumps(files)} if files else {}
        ns, tbl = split_name(name)
        self._ensure_namespace(ns)
        created = False
        try:
            table = self.iceberg.load_table((ns, tbl))
        except NoSuchTableError:
            table = self.iceberg.create_table((ns, tbl), schema=data.schema)
            created = True
        if not created:
            _union(table, data.schema)
            table = self.iceberg.load_table((ns, tbl))
            data = _align(data, table)
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Delete operation did not match any records")
            one = {**one_write(), **props}  # a replacement is two snapshots: one version
            if source_file is not None:
                table.overwrite(data, overwrite_filter=EqualTo(SOURCE_COLUMN, source_file), snapshot_properties=one)
            elif mode == "append":
                table.append(data, snapshot_properties=one)
            else:
                table.overwrite(data, snapshot_properties=one)
        return created, data.num_rows

    def write_table(self, name: str, data: Any, mode: str = "overwrite") -> None:
        """Write a DataFrame (pandas) or Arrow table as an Iceberg table. `mode` is 'overwrite' or 'append'."""
        if mode not in ("overwrite", "append"):
            raise ValueError("mode must be 'overwrite' or 'append'")
        arrow = data if isinstance(data, pa.Table) else pa.Table.from_pandas(data, preserve_index=False)
        self._write(name, arrow, mode)

    def read_table(self, name: str):
        """The current snapshot as a pandas DataFrame."""
        return self.iceberg.load_table(split_name(name)).scan().to_pandas()

    def query(self, sql: str, limit: int | None = None, namespace: str | None = None):
        """Read-only SQL over all tables as a pandas DataFrame. Tables are 'namespace.table', or just 'table'
        in `namespace` (without one: in `main`, or the only table of that name)."""
        return query_arrow(self.iceberg, sql, limit, namespace).to_pandas()

    def query_json(
        self,
        sql: str,
        limit: int = 1000,
        namespace: str | None = None,
        query_id: str | None = None,
        as_of: dict[str, int] | None = None,
        timeout: float | None = None,
        memory_limit: str | None = None,
        with_empty: bool = False,
    ) -> dict:
        """`as_of` maps 'namespace.table' to a snapshot id: the query then reads that table as it was then.
        `timeout` and `memory_limit` bound a query from an AI tool (see query.py). `with_empty` adds
        `empty_tables`, the data sets read that have no rows at all."""
        out = run_query(
            self.iceberg,
            sql,
            limit=limit,
            namespace=namespace,
            query_id=query_id,
            as_of=as_of,
            timeout=timeout,
            memory_limit=memory_limit,
            with_empty=with_empty,
            with_read=True,
        )
        missing = self.not_complete(out.pop("read_tables"))
        return {**out, "not_complete": missing} if missing else out

    def not_complete(self, tables: list[str]) -> dict | None:
        """The files whose rows are missing from these data sets as they are now: a file waits for an answer, could
        not be imported, has changed since its import, or is not imported yet. A file left aside on purpose, one
        answered "keep the data set as it is", one that is gone, or one that wants another file's name, does not
        count. None when nothing is missing; otherwise a sentence for the page and for an AI tool, and at most
        `NOT_COMPLETE_FILES` of the files (`more`: how many others)."""
        read = {t.lower() for t in tables}
        return _not_complete([f for f in self._missing_files() if f["table"].lower() in read]) if read else None

    def _missing_files(self) -> list[dict]:
        """Each file whose current content is not in its data set, with the reason (see `not_complete`)."""
        from .insight import content_digest, modified_since_import

        found = []
        for s in self.sources():
            if not s["target_table"]:
                continue
            reason = None
            if s["status"] == "waiting":
                reason = "waits for your answer"
            elif s["status"] == "error":
                back = s["content_hash"] and content_digest(s["path"]) == s["content_hash"]
                reason = None if back else "could not be imported"
            elif s["status"] == "changed" or modified_since_import(s):
                reason = "has changed since it was imported"
            elif s["status"] == "proposed":
                reason = "is not imported yet"
            if reason:
                name = Path(s["path"]).name + (f" (sheet {s['member']})" if s["member"] else "")
                found.append({"source_id": s["id"], "file": name, "table": s["target_table"], "reason": reason})
        return found

    def query_csv(
        self,
        sql: str,
        namespace: str | None = None,
        query_id: str | None = None,
        limit: int = 1_000_000,
        as_of: dict[str, int] | None = None,
    ):
        """The whole result (up to `limit` rows) as CSV text, for download."""
        import pyarrow.csv as pacsv

        table = query_arrow(
            self.iceberg, sql, limit, namespace, query_id, {k.lower(): v for k, v in (as_of or {}).items()}
        )
        sink = io.BytesIO()
        pacsv.write_csv(table, sink)
        return sink.getvalue(), table.num_rows

    @staticmethod
    def cancel_query(query_id: str) -> bool:
        return cancel_query(query_id)

    # ----------------------------------------------------------------- sources

    def _conn(self) -> sqlite3.Connection:
        if self._closed:
            raise ImportErrorForUser("this catalog is closed")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def sources(self, status: str | None = None) -> list[dict]:
        with closing(self._conn()) as conn:
            q = f"SELECT {', '.join(SOURCE_FIELDS)} FROM data_sources"
            rows = conn.execute(
                q + (" WHERE status = ?" if status else "") + " ORDER BY path",
                (status,) if status else (),
            )
            out = [_source_dict(r) for r in rows]
            unchecked = {
                r["scope"]: r["kind"]
                for r in conn.execute(
                    "SELECT scope, kind FROM answers WHERE (kind = 'key' AND answer = 'none') OR "
                    "(kind = 'repeat' AND answer = 'accounts')"
                )
            }
            remembered: dict[str, list[str]] = defaultdict(list)
            for r in conn.execute(
                "SELECT scope, column_name, answer FROM answers WHERE kind IN ('rename', 'rename_proven') "
                "ORDER BY column_name"
            ):
                remembered[r["scope"]].append(
                    f"{r['column_name']} is {r['answer']}"
                    if r["answer"]
                    else f"{r['column_name']} is a column of its own"
                )
        for d in out:
            d["columns_remembered"] = remembered.get(_scope(d["path"], d["member"]), [])
            kind = unchecked.get(_scope(d["path"], d["member"]))
            d["repeats_unchecked"] = (
                None
                if kind is None
                else "you answered that the files are different accounts"
                if kind == "repeat"
                else "you answered that no column identifies a record"
            )
        return out

    def roots(self) -> list[dict]:
        """Added folders with the number of sources in each status."""
        with closing(self._conn()) as conn:
            roots = [dict(r) for r in conn.execute("SELECT id, path, name, last_scan FROM data_roots ORDER BY path")]
            for r in roots:
                counts = conn.execute(
                    "SELECT status, COUNT(*) AS n FROM data_sources WHERE root_id = ? GROUP BY status", (r["id"],)
                )
                r["counts"] = {c["status"]: c["n"] for c in counts}
        return roots

    def source(self, source_id: int) -> dict:
        with closing(self._conn()) as conn:
            row = conn.execute(
                f"SELECT {', '.join(SOURCE_FIELDS)} FROM data_sources WHERE id = ?", (source_id,)
            ).fetchone()
        if row is None:
            raise ImportErrorForUser(f"unknown source {source_id}")
        return _source_dict(row)

    def preview(self, source_id: int, limit: int = 20, column_types: dict[str, str] | None = None) -> dict:
        """What importing this source would produce: inferred types, the user's overrides and sample rows, and
        `into`: whether it makes a new data set, replaces its rows or adds to them. `column_types` (not saved)
        shows the file with other types than the saved ones: only an import saves them."""
        src = self.source(source_id)
        out: dict[str, Any] = {"source": src, "columns": [], "rows": [], "error": None, "notes": []}
        out["question"] = None
        out["into"] = self.into(src)
        try:
            try:
                inferred, out["notes"] = self._read_source(src)
            except NeedsAnswer as e:  # show the question, and the data as read before it is answered
                out["question"] = e.question
                inferred, out["notes"] = self._read_source(src, ask=False)
        except (ReadError, OSError) as e:
            out["error"] = str(e)
            return out
        overrides = (src["column_types"] or {}) if column_types is None else self._valid_types(column_types)
        out["columns"] = [
            {"name": f.name, "inferred": type_name(f.type), "type": overrides.get(f.name, type_name(f.type))}
            for f in inferred.schema
        ]
        out["total_rows"] = inferred.num_rows
        try:
            shown = apply_types(inferred, overrides)
        except ReadError as e:
            out["error"] = str(e)  # the override does not fit the data; show the data as inferred
            shown = inferred
        out["rows"] = json.loads(json.dumps(shown.slice(0, limit).to_pylist(), default=str))
        return out

    @staticmethod
    def _valid_types(column_types: dict[str, str]) -> dict[str, str]:
        from .readers import TYPE_NAMES

        bad = {c: t for c, t in column_types.items() if t not in TYPE_NAMES}
        if bad:
            raise ImportErrorForUser(f"unknown type {bad}; choose one of {', '.join(TYPE_NAMES)}")
        return column_types

    def into(self, src) -> dict:
        """What an import of the source does to its data set: `exists` false makes it new; else `mode` overwrite
        replaces its `rows`, append adds to them."""
        out = {"table": src["target_table"], "mode": src["mode"], "exists": False, "rows": 0}
        try:
            table = self.iceberg.load_table(split_name(src["target_table"]))
        except NoSuchTableError:
            return out
        snap = table.current_snapshot()
        out["exists"] = True
        out["rows"] = int(snap.summary["total-records"]) if snap and snap.summary else 0
        return out

    def replacements(self, source_ids: list[int] | None = None, root: Path | str | None = None) -> list[dict]:
        """The imports among these sources (or the files `import_folder(root)` would import) that replace rows of
        a data set: each with `source_id`, `path`, `member`, `table` and the `rows` it replaces. The page shows
        them first, with Replace and Cancel; a new data set or an added month needs no extra click."""
        if root is not None:
            path = str(Path(root).expanduser().resolve())
            with closing(self._conn()) as conn:
                r = conn.execute("SELECT id FROM data_roots WHERE path = ?", (path,)).fetchone()
            todo = [s for s in self.sources() if r is not None and s["root_id"] == r["id"] and s["status"] in PENDING]
        else:
            todo = [self.source(i) for i in source_ids or []]
        return self._replacing(todo)

    def _replacing(self, todo: list[dict]) -> list[dict]:
        out, hashes = [], {}
        for s in todo:
            into = self.into(s)
            if not (into["exists"] and into["mode"] != "append" and into["rows"] > 0):
                continue
            p = Path(s["path"])
            if s.get("content_hash") and p.is_file():  # the same content again replaces nothing: no extra click
                if s["path"] not in hashes:
                    hashes[s["path"]] = file_hash(p)
                if hashes[s["path"]] == s["content_hash"]:
                    continue
            out.append(
                {"source_id": s["id"], "path": s["path"], "member": s["member"], "table": into["table"]}
                | {"rows": into["rows"]}
            )
        return out

    def file_replacements(self, path: Path | str) -> list[dict]:
        """`replacements` for one file chosen or dropped on the page, which is imported at once (`import_file`,
        `import_database`, `import_workbook`): the data sets it would replace rows of. A new file whose data set
        does not exist yet, or a file with the same content as at its last import, replaces nothing."""
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            return []
        with closing(self._conn()) as conn:
            known = [
                _source_dict(r)
                for r in conn.execute(
                    "SELECT * FROM data_sources WHERE path = ? AND status NOT IN ('skipped')", (str(p),)
                )
            ]
        todo = list(known)
        fmt = detect_format(p)
        if not known and fmt in ("csv", "parquet"):
            todo = [{"id": 0, "path": str(p), "member": "", "mode": "overwrite", "content_hash": None}]
            todo[0]["target_table"] = f"{DEFAULT_NAMESPACE}.{slug(p.stem)}"
        elif fmt == "sqlite":
            members = {s["member"] for s in known}
            try:
                objects = [o for o in list_objects(p) if o.kind == "table" and o.name not in members]
            except ReadError:
                objects = []
            ns = slug(p.stem, "imported")
            todo += [
                {"id": 0, "path": str(p), "member": o.name, "mode": "overwrite", "content_hash": None}
                | {"target_table": f"{ns}.{slug(o.name)}"}
                for o in objects
            ]
        return self._replacing(todo)

    def set_types(self, source_id: int, column_types: dict[str, str]) -> dict:
        """Save the user's column type choices for a source; they are used by every import of it."""
        column_types = self._valid_types(column_types)
        self.source(source_id)
        with closing(self._conn()) as conn, conn:
            conn.execute(
                "UPDATE data_sources SET column_types = ? WHERE id = ?",
                (json.dumps(column_types) if column_types else None, source_id),
            )
        return self.source(source_id)

    def sample(self, name: str, limit: int = 20) -> dict:
        t = self.iceberg.load_table(split_name(name))
        data = t.scan(limit=limit).to_arrow()
        return {
            "columns": data.column_names,
            "types": column_types(data.schema),
            "rows": json.loads(
                json.dumps([[json_value(v) for v in r.values()] for r in data.to_pylist()], default=str)
            ),
        }

    def add_folder(self, folder: Path | str) -> list[dict]:
        """Propose: find data files, group exports of the same source, choose target tables. Imports nothing."""
        return self.add_folder_report(folder)["sources"]

    def add_folder_report(self, folder: Path | str) -> dict:
        """`add_folder`, plus the files that are not data files at all (a README, an image), counted by extension.
        Every other file that is not imported is a source with the status `skipped` and the reason in `error`."""
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            raise ImportErrorForUser(f"not a folder: {root}")
        # the app's data folder is never read as data, except the sample's own files (sample.py)
        inside = folder_of(self.home).resolve()
        units, ignored = _discover(root, None if inside in root.parents else self.home.resolve())
        mine = {(str(u.path), u.member) for u in units}
        with closing(self._conn()) as conn:  # tables other files already import into: a new file may not take them
            taken = {
                r["target_table"]: r["path"]
                for r in conn.execute("SELECT path, member, target_table FROM data_sources WHERE status != 'skipped'")
                if (r["path"], r["member"]) not in mine
            }
        plans = _plan(units, root, taken, self._folder_namespaces(root))
        with closing(self._conn()) as conn, conn:
            conn.execute(
                "INSERT INTO data_roots (path, name, last_scan) VALUES (?, ?, ?) "
                "ON CONFLICT(path) DO UPDATE SET last_scan = excluded.last_scan",
                (str(root), root.name, _now()),
            )
            root_id = conn.execute("SELECT id FROM data_roots WHERE path = ?", (str(root),)).fetchone()[0]
            for (path, member), plan in plans.items():
                conn.execute(
                    "INSERT INTO data_sources (root_id, path, member, format, target_table, mode, status, error) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(path, member) DO UPDATE SET format = excluded.format, "
                    "target_table = excluded.target_table, status = excluded.status, error = excluded.error "
                    "WHERE data_sources.status = 'skipped'",  # a file that was skipped may be readable now
                    (
                        root_id,
                        str(path),
                        member,
                        plan["format"],
                        plan["table"],
                        plan["mode"],
                        plan["status"],
                        plan["error"],
                    ),
                )
                conn.execute(  # a file imported alone before is the folder's now: listed once, under the folder
                    "UPDATE data_sources SET root_id = ? WHERE path = ? AND member = ? AND root_id IS NULL",
                    (root_id, str(path), member),
                )
        self._join_questions()
        return {"sources": [s for s in self.sources() if s["root_id"] == root_id], "ignored": ignored}

    def _folder_namespaces(self, root: Path) -> dict[Path, str]:
        """The namespace the CSV and Parquet files already tracked in each database folder of `root` import into,
        where they all agree. A new file in such a folder goes there too, so a folder is not split in two namespaces
        (this is what makes a catalog made by an older version, whose folders were named differently, stay in one
        piece). A folder whose files are in several namespaces has none: the usual naming rule applies."""
        found: dict[Path, set[str]] = defaultdict(set)
        with closing(self._conn()) as conn:
            for r in conn.execute(
                "SELECT path, target_table FROM data_sources WHERE format NOT IN ('sqlite', 'xlsx') "
                "AND status NOT IN ('skipped') AND target_table != ''"
            ):
                try:
                    parts = Path(r["path"]).relative_to(root).parts
                except ValueError:
                    continue
                found[root / parts[0] if len(parts) > 1 else root].add(r["target_table"].split(".", 1)[0])
        return {d: next(iter(n)) for d, n in found.items() if len(n) == 1}

    def register_file(self, path: Path | str, table: str | None = None) -> int:
        """Make a single file a source (status `proposed`) without importing it. Returns the source id."""
        p = Path(path).expanduser().resolve()
        fmt = detect_format(p)
        if fmt == "sqlite":
            raise ImportErrorForUser(
                f"{p.name} is a SQLite database: it has one table per table, so import it as a whole "
                "(resink-catalog import FILE)"
            )
        if fmt == "xlsx":
            raise ImportErrorForUser(
                f"{p.name} is an Excel workbook: it has one table per sheet, so import it as a whole "
                "(resink-catalog import FILE)"
            )
        if not p.is_file() or fmt is None:
            raise ImportErrorForUser(f"not a CSV, Parquet or SQLite file: {p}")
        with closing(self._conn()) as conn, conn:
            row = conn.execute("SELECT id, target_table FROM data_sources WHERE path = ?", (str(p),)).fetchone()
            if row is None:
                target = table or f"{DEFAULT_NAMESPACE}.{slug(p.stem)}"
                cur = conn.execute(
                    "INSERT INTO data_sources (path, format, target_table, mode, status) "
                    "VALUES (?, ?, ?, 'overwrite', 'proposed')",
                    (str(p), fmt, target),
                )
                source_id = cur.lastrowid
            else:
                source_id = row["id"]
                if table and table != row["target_table"]:
                    conn.execute("UPDATE data_sources SET target_table = ? WHERE id = ?", (table, source_id))
                conn.execute(
                    "UPDATE data_sources SET status = 'proposed' WHERE id = ? AND status = 'forgotten'", (source_id,)
                )
        return source_id

    def import_file(
        self, path: Path | str, table: str | None = None, column_types: dict[str, str] | None = None
    ) -> ImportResult:
        """Import one file now. Without `table` it goes to main.<file name>. `column_types` overrides the
        inferred types (and is remembered for later imports of the same file)."""
        source_id = self.register_file(path, table)
        if column_types is not None:
            self.set_types(source_id, column_types)
        return self.import_source(source_id)

    def import_database(self, path: Path | str, namespace: str | None = None) -> list[ImportResult]:
        """Import a SQLite database file: one namespace (named after the file, or `namespace`) and one table per
        table. Views and virtual tables are not imported and are listed in the result as `skipped`, with the reason."""
        p = Path(path).expanduser().resolve()
        if detect_format(p) != "sqlite":
            raise ImportErrorForUser(f"not a SQLite database: {p}")
        try:
            objects = list_objects(p)
        except ReadError as e:
            raise ImportErrorForUser(str(e)) from None
        ns = slug(namespace, "imported") if namespace else slug(p.stem, "imported")
        results: list[ImportResult] = []
        for o in objects:
            target = f"{ns}.{slug(o.name)}"
            if o.kind != "table":
                results.append(ImportResult(0, str(p), target, "skipped", None, _view_reason(o), [], member=o.name))
                continue
            with closing(self._conn()) as conn, conn:
                row = conn.execute(
                    "SELECT id FROM data_sources WHERE path = ? AND member = ?", (str(p), o.name)
                ).fetchone()
                other = conn.execute(
                    "SELECT path, member FROM data_sources WHERE target_table = ? AND NOT (path = ? AND member = ?) "
                    "AND status != 'skipped'",
                    (target, str(p), o.name),
                ).fetchone()
                if row is None and other is not None:
                    results.append(
                        ImportResult(
                            0,
                            str(p),
                            target,
                            "error",
                            None,
                            f"the table name {target} is already the table of {other['path']}"
                            + (f" ({other['member']})" if other["member"] else "")
                            + ": import the database into another namespace",
                            [],
                            member=o.name,
                        )
                    )
                    continue
                if row is None:
                    cur = conn.execute(
                        "INSERT INTO data_sources (path, member, format, target_table, mode, status) "
                        "VALUES (?, ?, 'sqlite', ?, 'overwrite', 'proposed')",
                        (str(p), o.name, target),
                    )
                    sid = cur.lastrowid
                else:
                    sid = row["id"]
                    conn.execute(
                        "UPDATE data_sources SET status = 'proposed' WHERE id = ? AND status = 'forgotten'", (sid,)
                    )
                    current = self.source(sid)
                    if current["target_table"] != target:
                        if current["status"] == "imported":
                            results.append(
                                ImportResult(
                                    sid,
                                    str(p),
                                    target,
                                    "error",
                                    None,
                                    f"already imported as {current['target_table']}: a table cannot move to "
                                    f"another namespace here",
                                    [],
                                    member=o.name,
                                )
                            )
                            continue
                        conn.execute("UPDATE data_sources SET target_table = ? WHERE id = ?", (target, sid))
            results.append(self.import_source(sid))
        return results

    def import_workbook(self, path: Path | str) -> list[ImportResult]:
        """Import one Excel workbook, all of its sheets, as adding a folder with only this file would: the same table
        names, the sheets it does not import listed as `skipped` with the reason, and the same questions. One result
        per sheet. Its neighbours in the folder are not taken in; but the files of its name pattern the catalog
        already tracks are planned with it, so the next month of an export goes into the export's table (and the
        same tables are chosen as when its folder is added, before or after). A file of the export that has a table of
        its own is asked whether it joins, and its waiting result comes last."""
        p = Path(path).expanduser().resolve()
        if not p.is_file() or detect_format(p) != "xlsx":
            raise ImportErrorForUser(f"not an Excel workbook: {p}")
        units = _workbook_units(p)
        pattern = (p.parent, _group_key(p))
        with closing(self._conn()) as conn:
            roots = [(Path(r["path"]), r["id"]) for r in conn.execute("SELECT id, path FROM data_roots")]
            tracked = conn.execute(
                "SELECT DISTINCT path, format FROM data_sources WHERE path != ? "
                "AND format IN ('csv', 'parquet', 'xlsx') AND status NOT IN ('skipped', 'forgotten', 'missing')",
                (str(p),),
            ).fetchall()
        if "#" in pattern[1]:  # files of an export: the ones already tracked decide where this one goes
            for r in tracked:
                q = Path(r["path"])
                if (q.parent, _group_key(q)) != pattern or not q.is_file():
                    continue
                if r["format"] == "xlsx":
                    units += [u for u in _workbook_units(q) if u.skip is None]
                else:
                    units.append(_Unit(q, "", r["format"]))
        around = [(r, i) for r, i in roots if r == p.parent or r in p.parents]
        root, root_id = max(around, key=lambda x: len(x[0].parts)) if around else (p.parent, None)
        mine = {(str(u.path), u.member) for u in units}
        with closing(self._conn()) as conn:
            taken = {
                r["target_table"]: r["path"]
                for r in conn.execute("SELECT path, member, target_table FROM data_sources WHERE status != 'skipped'")
                if (r["path"], r["member"]) not in mine
            }
        plans = {k: v for k, v in _plan(units, root, taken, self._folder_namespaces(root)).items() if k[0] == p}
        with closing(self._conn()) as conn, conn:
            for (_, member), plan in plans.items():
                conn.execute(
                    "INSERT INTO data_sources (root_id, path, member, format, target_table, mode, status, error) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(path, member) DO UPDATE SET format = excluded.format, "
                    "target_table = excluded.target_table, status = excluded.status, error = excluded.error "
                    "WHERE data_sources.status = 'skipped'",  # as add-folder: a source it already has stays as it is
                    (
                        root_id,
                        str(p),
                        member,
                        plan["format"],
                        plan["table"],
                        plan["mode"],
                        plan["status"],
                        plan["error"],
                    ),
                )
                conn.execute(
                    "UPDATE data_sources SET status = 'proposed' WHERE path = ? AND member = ? "
                    "AND status = 'forgotten'",
                    (str(p), member),
                )
        self._join_questions()
        ids = {s["member"]: s["id"] for s in self.sources() if s["path"] == str(p)}
        todo = [ids[u.member] for u in units if u.path == p and u.member in ids]  # in the workbook's order
        asked = {s["id"] for s in self.sources("waiting")}
        results = [self.import_source(i) for i in todo]
        # the export's table exists now: a month that went to a table of its own before is asked whether it joins
        self._join_questions()
        joins = [s["id"] for s in self.sources("waiting") if s["id"] not in asked and s["id"] not in todo]
        return results + [self.import_source(i) for i in joins]

    def import_folder(self, folder: Path | str) -> list[ImportResult]:
        """Apply the proposal for a folder: import every source of the root that is proposed or changed."""
        root = Path(folder).expanduser().resolve()
        with closing(self._conn()) as conn:
            r = conn.execute("SELECT id FROM data_roots WHERE path = ?", (str(root),)).fetchone()
        if r is None:
            raise ImportErrorForUser(f"{root} was not added yet; run `resink-catalog add-folder {root}` first")
        todo = [s for s in self.sources() if s["root_id"] == r["id"] and s["status"] in PENDING]
        return [self.import_source(s["id"]) for s in todo]

    def _read_source(self, src, ask: bool = True, decisions: Decisions | None = None) -> tuple[pa.Table, list[str]]:
        if src["format"] == "sqlite":
            return read_table(Path(src["path"]), src["member"])
        if src["format"] == "xlsx":
            from .xlsx_read import read_sheet_notes

            return read_sheet_notes(Path(src["path"]), src["member"], decisions or self._decisions(src, ask))
        return read_file_notes(Path(src["path"]), src["format"], decisions or self._decisions(src, ask))

    def _decisions(self, src, ask: bool = True) -> Decisions:
        """The user's answers for the source (its export's, and this file's own), and the other files of its
        export, to settle a doubt."""
        scope = _scope(src["path"], src["member"])
        scopes = [scope]
        try:
            scopes.append(_file_scope(src["path"], src["member"], file_hash(Path(src["path"]))))
        except OSError:
            pass
        with closing(self._conn()) as conn:
            answers = {
                (r["kind"], r["column_name"]): r["answer"]
                for r in conn.execute(
                    f"SELECT kind, column_name, answer FROM answers WHERE scope IN ({', '.join('?' * len(scopes))}) "
                    "ORDER BY scope LIKE 'file:%'",
                    scopes,
                )
            }
            paths = [
                r["path"]
                for r in conn.execute(
                    "SELECT path, member FROM data_sources WHERE id != ? AND format = ? AND member = ''",
                    (src["id"], src["format"]),
                )
                if _scope(r["path"]) == scope
            ]

        def siblings() -> list[Path]:
            return [Path(p) for p in sorted(paths, reverse=True) if Path(p).is_file()]

        text_columns: dict = {}  # a column that is text in the table stays text (its type cannot change)
        table_types: dict = {}
        target = src["target_table"]
        if target and self._exists(target):
            try:
                schema = self.iceberg.load_table(split_name(target)).schema().as_arrow()
                table_types = {f.name: f.type for f in schema}
                text = [f.name for f in schema if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]
                # a column without any value is text only by default: it is no proof that the column is text, and it
                # takes the type of the first values (`_retype_empty`), unless the table was pushed
                empty = self._empty_columns(target, [c for c in text if c != SOURCE_COLUMN])
                pushed = self._pushed(target)
                text_columns = {
                    c: (
                        f"{target} (which has no value in it yet, but was sent to the cloud, and the cloud would "
                        "refuse a type change)"
                        if c in empty
                        else target
                    )
                    for c in text
                    if c not in empty or pushed
                }
            except Exception:  # an unreadable table is reported by the import itself
                pass
        return Decisions(
            answers=answers, siblings=siblings, ask=ask, text_columns=text_columns, table_types=table_types
        )

    def questions(self) -> list[dict]:
        """Every source waiting for an answer, with its question."""
        return self.sources("waiting")

    def _store_answer(self, scope: str, kind: str, column: str, choice: str, source_id: int) -> None:
        with closing(self._conn()) as conn, conn:
            conn.execute(
                "INSERT INTO answers (scope, kind, column_name, answer, source_id, created) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(scope, kind, column_name) DO UPDATE SET answer = excluded.answer, "
                "source_id = excluded.source_id, created = excluded.created",
                (scope, kind, column, choice, source_id, _now()),
            )

    def _scope_sources(self, src) -> list[dict]:
        scope = _scope(src["path"], src["member"])
        return [s for s in self.sources() if s["id"] != src["id"] and _scope(s["path"], s["member"]) == scope]

    def answer(self, source_id: int, choice: str, column: str | None = None) -> list[ImportResult]:
        """Answer a waiting source's question, or change the date order answered earlier for an imported one.

        A date order or a decimal mark holds for the file and the other files of its export: every file of the export
        waiting on it, or read with the earlier answer, is read (again) with this one. An answer about a Total row
        holds for that file, as it is now, only."""
        src = self.source(source_id)
        q = src["question"]
        if choice == "recheck" and not (src["status"] == "waiting" and q):
            return self._recheck(src)
        if choice == "recheck_columns":
            return self._recheck_columns(src)
        if src["status"] != "waiting" or not q:
            return self._change_date_answer(src, choice, column)
        ids = [c["id"] for c in q["choices"]]
        if choice not in ids:
            raise ImportErrorForUser(f"choose one of {', '.join(ids)}")
        if q["kind"] == "columns" and choice in ("rename", "different", "own_table"):
            return self._answer_columns(src, q, choice)
        if q["kind"] == "join":
            return self._answer_join(src, q, choice)
        if q["kind"] == "type_change":
            return self._answer_type(src, q, choice)
        if choice in q.get("for_export", []):  # "keep both", "no key": may hold for the export's later files
            self._store_answer(_scope(src["path"], src["member"]), q["kind"], q.get("column") or "", choice, source_id)
            return [self.import_source(source_id)]
        if q.get("records") is not None:  # holds for these records of this file only
            choice = json.dumps({"choice": choice, "records": q["records"]})
        if q["kind"] not in ("date_order", "decimal_mark"):  # about this file's content only
            digest = file_hash(Path(src["path"]))
            self._store_answer(
                _file_scope(src["path"], src["member"], digest), q["kind"], q.get("column") or "", choice, source_id
            )
            return [self.import_source(source_id)]
        self._store_answer(_scope(src["path"], src["member"]), q["kind"], q.get("column") or "", choice, source_id)
        same = [s["id"] for s in self._scope_sources(src) if s["status"] == "waiting"]
        return [self.import_source(i) for i in [source_id, *same]]

    def _recheck(self, src) -> list[ImportResult]:
        """Undo an answer that switched off the check for repeats for an export ("no key", "different accounts"):
        every file of the export is read again and its repeats checked."""
        scope = _scope(src["path"], src["member"])
        with closing(self._conn()) as conn, conn:
            gone = conn.execute(
                "DELETE FROM answers WHERE scope = ? AND ((kind = 'key' AND answer = 'none') OR "
                "(kind = 'repeat' AND answer = 'accounts'))",
                (scope,),
            ).rowcount
        if not gone:
            raise ImportErrorForUser(f"repeats are checked for the export of {_label(src)}; there is nothing to undo")
        why = "read again: repeats are checked again for this export, as you asked"
        group = sorted(
            (
                s
                for s in self.sources()
                if s["target_table"] == src["target_table"] and s["status"] in ("imported", "changed", "waiting")
            ),
            key=lambda s: s["path"],
        )
        return [self.import_source(s["id"], again=why) for s in group]

    def _change_date_answer(self, src, choice: str, column: str | None) -> list[ImportResult]:
        answered = {c: u for c, u in (src["date_basis"] or {}).items() if u.get("basis") == "answer"}
        if not answered:
            raise ImportErrorForUser(
                f"{_label(src)} is not waiting for an answer, and no date order of it was answered"
            )
        if column is None and len(answered) > 1:
            raise ImportErrorForUser(f"name the column: one of {', '.join(answered)}")
        column = column or next(iter(answered))
        if column not in answered:
            raise ImportErrorForUser(f"no date order was answered for column {column} of {_label(src)}")
        if choice not in ("day_first", "month_first"):
            raise ImportErrorForUser(
                "choose day_first or month_first; a column cannot change between text and dates in a table that "
                f"exists; to choose differently, {INTO_NEW}"
            )
        if answered[column]["order"] == "text":
            raise ImportErrorForUser(
                f"column {column} is kept as text; a column cannot change between text and dates in a table that "
                f"exists; to choose differently, {INTO_NEW}"
            )
        for s in self._scope_sources(src):  # the data outranks an answer
            u = (s["date_basis"] or {}).get(column) or {}
            if u.get("basis") == "own" and u.get("order") != choice:
                raise ImportErrorForUser(f"{_source_name(s)} shows {u['order'].replace('_', ' ')} ({u['shown']})")
        self._store_answer(_scope(src["path"], src["member"]), "date_order", column, choice, src["id"])
        why = f"column {column}: the date order answered for this export changed to {choice.replace('_', ' ')}"
        todo = [src] + [
            s
            for s in self._scope_sources(src)
            if s["status"] == "waiting" or ((s["date_basis"] or {}).get(column) or {}).get("basis") == "answer"
        ]
        return [self.import_source(s["id"], again=why if s["status"] != "waiting" else None) for s in todo]

    def _after_import(self, src, used: dict) -> list[str]:
        """A file whose own dates prove an order settles that order for its export: an earlier answer that says
        otherwise is dropped, and every other file of the export read in the other order (from that answer, another
        file or another column) is read again. Returns notes for the user."""
        notes = []
        scope = _scope(src["path"], src["member"])
        for c, u in used.items():
            if u.get("basis") != "own":
                continue
            order = u["order"]
            with closing(self._conn()) as conn, conn:
                gone = conn.execute(
                    "DELETE FROM answers WHERE scope = ? AND kind = 'date_order' AND column_name = ? AND answer != ? "
                    "AND answer != 'text'",
                    (scope, c, order),
                ).rowcount
            if gone:
                notes.append(
                    f"column {c}: your earlier answer for this export is replaced: this file shows "
                    f"{order.replace('_', ' ')} ({u['shown']})"
                )
            for s in self._scope_sources(src):
                b = (s["date_basis"] or {}).get(c) or {}
                stale = b and b.get("basis") != "own" and b.get("order") not in (order, "text")
                if s["status"] == "waiting" or (stale and s["status"] in ("imported", "changed", "error")):
                    why = f"column {c}: read again, because {_source_name(src)} shows "
                    why += f"{order.replace('_', ' ')} ({u['shown']})"
                    r = self.import_source(s["id"], again=None if s["status"] == "waiting" else why)
                    if stale:
                        notes.append(
                            f"{_source_name(s)} was read again with column {c} {order.replace('_', ' ')}: {r.outcome}"
                        )
        return notes

    def _clash_words(self, src) -> str:
        """Why a source whose data set name another file has is not imported, and the way out."""
        with closing(self._conn()) as conn:
            other = conn.execute(
                "SELECT path, member FROM data_sources WHERE target_table = ? AND id != ? "
                "ORDER BY status = 'imported' DESC, id LIMIT 1",
                (src["target_table"], src["id"]),
            ).fetchone()
        name = Path(src["path"]).name + (f" (sheet {src['member']})" if src["member"] else "")
        holder = f"the rows of {other['path']}" if other else "the rows of another file"
        return (
            f"{name} is not imported: its data set would be {src['target_table']}, which holds {holder}. "
            "Add its folder in Folders and choose another name for it there."
        )

    def import_source(self, source_id: int, again: str | None = None) -> ImportResult:
        """Import one source. `again` reads it again although its content did not change, and says why in a note
        (an order its dates were read in turned out wrong)."""
        with closing(self._conn()) as conn:
            src = conn.execute("SELECT * FROM data_sources WHERE id = ?", (source_id,)).fetchone()
        if src is None:
            raise ImportErrorForUser(f"unknown source {source_id}")
        if src["status"] == "skipped":
            return ImportResult(
                source_id, src["path"], src["target_table"], "skipped", None, src["error"], [], member=src["member"]
            )
        if src["status"] == "clash":  # another file has the name: never imported over its rows (a workbook chosen)
            return ImportResult(
                source_id,
                src["path"],
                src["target_table"],
                "error",
                None,
                self._clash_words(src),
                [],
                member=src["member"],
            )
        question = json.loads(src["question"]) if src["question"] else None
        if src["status"] == "waiting" and question and question.get("kind") == "join":  # its table stays as it is
            return ImportResult(
                source_id,
                src["path"],
                src["target_table"],
                "waiting",
                None,
                question["text"],
                [],
                question,
                src["member"],
            )
        path = Path(src["path"])
        target = src["target_table"]
        try:
            digest = file_hash(path)
        except OSError as e:
            return self._finish(src, "error", error=f"cannot read file: {e}", status="missing")
        if not again and src["status"] == "imported" and src["content_hash"] == digest and self._exists(target):
            return ImportResult(source_id, src["path"], target, "unchanged", src["rows"], member=src["member"])
        back = src["status"] in ("error", "missing") and src["content_hash"] == digest
        if not again and back and self._exists(target):
            # a file that failed (or went away) and is back to the content its data set holds: no new version, the
            # earlier error is over ("Already up to date")
            return self._finish(src, "unchanged", rows=src["rows"])
        table_digest = None
        decisions = self._decisions(src)
        try:
            try:
                read, notes = self._read_source(src, decisions=decisions)
                if again:
                    notes = [again, *notes]
            except NeedsAnswer as e:  # the file waits; the files around it still import
                return self._finish(src, "waiting", error=str(e), status="waiting", question=e.question)
            read, moments = _split_added(read)  # the import's own columns are left out of matching files
            data = apply_types(read, json.loads(src["column_types"] or "{}"))
            if src["format"] == "xlsx" and src["mode"] == "overwrite" and not self._exists(target):
                try:  # a new sheet may be an old one renamed: it then goes on in the old sheet's table
                    renamed = self._renamed_sheet(src, data, decisions)
                except NeedsAnswer as e:
                    return self._finish(src, "waiting", error=str(e), status="waiting", question=e.question)
                if renamed is not None:
                    with closing(self._conn()) as conn:
                        src = conn.execute("SELECT * FROM data_sources WHERE id = ?", (source_id,)).fetchone()
                    target = src["target_table"]
                    notes = [renamed, *notes]
            before = list(data.schema.names)
            try:
                data, column_notes = self._columns(src, data, decisions)
                keep, lost_notes = self._lost_columns(src, data, decisions)
            except NeedsAnswer as e:  # the file waits; the table keeps its content, the other files still import
                return self._finish(src, "waiting", error=str(e), status="waiting", question=e.question)
            if keep:  # answered: the data set stays as it is, for this content of the file
                return self._finish(src, "kept", rows=src["rows"], digest=digest, status="imported", notes=lost_notes)
            column_notes = [*column_notes, *lost_notes]
            try:
                data, retype_notes = self._change_types(src, data)
            except NeedsAnswer as e:  # the file waits; the table keeps its content, the other files still import
                return self._finish(src, "waiting", error=str(e), status="waiting", question=e.question)
            notes = [*notes, *column_notes, *retype_notes]
            data, time_notes, fills = self._times(src, data, dict(zip(before, data.schema.names, strict=True)), moments)
            notes = [*notes, *time_notes]
            if found := first_lines.first_line_columns(data):  # only a note: no value is filled in or changed
                notes = [*notes, first_lines.note(*found)]
            if self._exists(target):
                data = _empty_as_table(data, self.iceberg.load_table(split_name(target)).schema().as_arrow())
            if src["format"] in ("sqlite", "xlsx"):
                # the file changed, but perhaps not this table (or sheet): then there is nothing new to write
                table_digest = _table_digest(data)
                if src["table_digest"] == table_digest and self._exists(target):
                    return self._finish(src, "unchanged", rows=data.num_rows, digest=digest, status="imported")
            source_file = None
            if src["mode"] == "append":
                source_file = _source_name(src)
                data = data.append_column(SOURCE_COLUMN, pa.array([source_file] * data.num_rows, pa.string()))
            try:
                plan = self._repeats(src, data, decisions)
            except NeedsAnswer as e:  # the file waits; the table keeps its content, the other files still import
                return self._finish(src, "waiting", error=str(e), status="waiting", question=e.question)
            if fills:
                self._fill_local(target, fills)
            if plan is None:
                created, rows = self._write(target, data, src["mode"], source_file, [_source_name(src)])
            else:
                created, rows = False, self._write_plan(target, plan)
                notes = [*notes, *plan.notes]
        except ReadError as e:
            return self._finish(src, "error", error=str(e))
        except Exception as e:  # a schema clash or Iceberg refusal: report it on the source, keep going
            kept = f" {target} is kept as it was." if self._exists(target) else ""
            return self._finish(
                src,
                "error",
                error=f"{_source_name(src)} could not be imported.{kept}{DETAILS}{type(e).__name__}: {e}",
            )
        result = self._finish(
            src,
            "created" if created else "updated",
            rows=rows,
            digest=digest,
            notes=notes,
            table_digest=table_digest,
            date_basis=decisions.used,
        )
        result.notes += self._after_import(src, decisions.used)
        self._keep_notes(src["id"], result.notes)
        return result

    # -------------------------------------------------------------- files of an export whose columns differ

    def _columns(self, src, data: pa.Table, decisions: Decisions) -> tuple[pa.Table, list[str]]:
        """A file of an export whose columns differ from its table's: names that differ in case or spaces are the same
        column; new columns are added; missing ones are left empty (asked when it is the key or the date column
        days are compared by); a column gone and another new is a rename when the shared records prove it,
        otherwise the file asks. See `columns` for the rules. Returns the file with the table's names, and notes."""
        target, name = src["target_table"], _source_name(src)
        if src["format"] == "sqlite":
            return data, []
        if src["mode"] != "append" or not self._exists(target):
            return data, self._outside_export(src, data)
        table = self.iceberg.load_table(split_name(target))
        tschema = table.schema().as_arrow()
        ours = added_columns(tschema)  # the import's own columns (a moment beside a time) are not the file's
        tcols = [f.name for f in tschema if f.name != SOURCE_COLUMN and f.name not in ours]
        if set(data.schema.names) == set(tcols):
            return data, []
        notes: list[str] = []
        same = cm.same_names(tcols, data.schema.names)
        if same:
            data = data.rename_columns([same.get(c, c) for c in data.schema.names])
            notes += [
                f"column {f!r} of {name} is the table's column {t!r} (the same name apart from case or spaces)"
                for f, t in same.items()
            ]
        fcols = list(data.schema.names)
        new = [c for c in fcols if c not in tcols]
        gone = [c for c in tcols if c not in fcols]
        if not new and not gone:
            return data, notes
        rows = None

        def table_rows() -> list[dict]:
            nonlocal rows
            if rows is None:
                rows = table.scan(row_filter=NotEqualTo(SOURCE_COLUMN, name)).to_arrow().drop_columns(list(ours))
                rows = rows.to_pylist()
            return rows

        mine = data.to_pylist()
        others = table_rows()
        newest = max((r[SOURCE_COLUMN] for r in others if r.get(SOURCE_COLUMN)), default=None)
        sample = [{c: v for c, v in r.items() if c != SOURCE_COLUMN} for r in others if r.get(SOURCE_COLUMN) == newest]
        tkey, _ = rp.key_columns(sample, {})
        fkey, _ = rp.key_columns([dict(r) for r in mine], {})
        day = None if (tkey or fkey) else _day_column(tschema)
        fday = None if (tkey or fkey) else _day_column(data.schema)
        compared = (tkey is not None and tkey == fkey) or (day is not None and day == fday)

        by_day: list = []

        def grouped() -> list:  # the rows of the table and of the file by day, once
            if not by_day:
                by_day.extend([cm.ByDay(others, day), cm.ByDay(mine, day)])
            return by_day

        def evidence(old: str, nw: str) -> cm.Evidence:
            if not compared or not _same_type(tschema.field(old).type, data.schema.field(nw).type):
                return cm.Evidence()
            if tkey is not None:
                return cm.compare_by_key(others, mine, tkey, old, nw)
            return cm.compare_by_day(grouped()[0], grouped()[1], day, old, nw)

        mapping: dict[str, str] = {}  # file column -> table column
        why: dict[str, str] = {}
        contradicted: list[str] = []
        unit = "day" if day else "record"
        for nw in list(new):  # remembered for the export: proven or answered earlier
            here = decisions.answers.get(("rename_here", nw))
            if here and here in gone and here not in fcols:
                # answered by a person for this file, after seeing the question: it holds for this file, also where
                # shared records differ (a status that changed); the rules for repeated records then decide
                ev = evidence(here, nw)
                mapping[nw], why[nw] = here, "as you answered for this file"
                if ev.disagree:
                    differ = f"1 shared {unit} differs" if ev.disagree == 1 else f"{ev.disagree} shared {unit}s differ"
                    why[nw] += f"; {differ}, for example {ev.example}"
                continue
            old = decisions.answers.get(("rename", nw))
            said = "as answered for this export"
            if old is None:
                old, said = decisions.answers.get(("rename_proven", nw)), "proven earlier for this export"
            if old and old in fcols:  # the file has both names: not that rename
                contradicted.append(f"{name} has both {old} and {nw}")
                continue
            if old is None or (old and old not in gone):
                continue
            if old == "":  # answered: a column of its own
                why[nw] = "added"
                continue
            ev = evidence(old, nw)
            if ev.disagree:
                contradicted.append(f"{nw} is not {old} on every shared {unit} (for example {ev.example})")
                continue
            mapping[nw], why[nw] = old, said
        free_gone = [g for g in gone if g not in mapping.values()]
        free_new = [n for n in new if n not in mapping and n not in why]
        pair_evidence = {(g, n): evidence(g, n) for g in free_gone for n in free_new}
        proven = cm.one_to_one(pair_evidence)
        if proven and day is not None:  # rows without a key: the whole days must agree with the mapping applied
            cols = [c for c in tcols if c in fcols or c in proven.values()]
            if not cm.whole_days_equal(*grouped(), day, {**mapping, **proven}, cols):
                proven = {}
        for nw, old in proven.items():
            ev = evidence(old, nw)
            mapping[nw], why[nw] = (
                old,
                f"proven: {ev.shared} shared {'days' if day else 'records'} hold the same values",
            )
            self._store_answer(_scope(src["path"], src["member"]), "rename_proven", nw, old, src["id"])
        free_gone = [g for g in gone if g not in mapping.values()]
        free_new = [n for n in new if n not in mapping and n not in why]
        if contradicted or (free_gone and free_new):
            raise NeedsAnswer(
                _columns_question(
                    name,
                    target,
                    free_gone,
                    free_new,
                    tschema,
                    data.schema,
                    tcols,
                    fcols,
                    contradicted,
                    {p: ev.example for p, ev in pair_evidence.items() if ev.disagree},
                )
            )
        key_gone = [c for c in free_gone if c in (tkey, day)]
        if key_gone and decisions.answers.get(("columns", "")) != "empty":
            raise NeedsAnswer(_missing_key_question(name, target, key_gone, free_gone))
        if mapping:
            data = data.rename_columns([mapping.get(c, c) for c in fcols])
            notes += [f"column {n} of {name} is stored as {o} ({why[n]})" for n, o in mapping.items()]
        added = [n for n in new if n not in mapping]
        if added:
            notes.append(
                f"{'column' if len(added) == 1 else 'columns'} {', '.join(added)} of {name} "
                f"{'is' if len(added) == 1 else 'are'} new: added to {target}; the rows of its other files have "
                f"{'it' if len(added) == 1 else 'them'} empty"
            )
        if free_gone:
            notes.append(
                f"{'column' if len(free_gone) == 1 else 'columns'} {', '.join(free_gone)} of {target} "
                f"{'is' if len(free_gone) == 1 else 'are'} not in {name}: its rows have "
                f"{'it' if len(free_gone) == 1 else 'them'} empty"
            )
        return data, notes

    def _lost_columns(self, src, data: pa.Table, decisions: Decisions) -> tuple[bool, list[str]]:
        """A file that replaces its table (not a file of an export, which is appended) and no longer has a column the
        table holds values in: the file waits, and the table stays as it is until the answer, which holds for this
        content of the file only. `keep` leaves the table as it is; `empty` imports the file with the column empty.
        Returns (keep, notes)."""
        target, name = src["target_table"], _source_name(src)
        if src["mode"] == "append" or not self._exists(target):
            return False, []
        schema = self.iceberg.load_table(split_name(target)).schema().as_arrow()
        ours = added_columns(schema)
        have = {c.casefold().strip() for c in data.schema.names}
        gone = [
            f.name
            for f in schema
            if f.name != SOURCE_COLUMN and f.name not in ours and f.name.casefold().strip() not in have
        ]
        gone = [c for c in gone if c not in self._empty_columns(target, gone)]  # an empty column loses nothing
        if not gone:
            return False, []
        answer = decisions.answers.get(("lost_columns", ""))
        cols = ", ".join(gone)
        if answer == "keep":
            return True, [f"{target} is kept as it was, as you answered: {name} no longer has {_column_words(gone)}"]
        if answer == "empty":
            words = _column_words(gone)
            verb = "is" if len(gone) == 1 else "are"
            return False, [
                f"{words[0].upper()}{words[1:]} of {target} {verb} not in {name}: empty for its rows, as you answered"
            ]
        raise NeedsAnswer(
            {
                "kind": "lost_columns",
                "column": None,
                "text": f"{name} no longer has {_column_words(gone)}, which {target} has.",
                "examples": [f"not in {name}: {cols}"],
                "choices": [
                    {"id": "keep", "label": "Keep the data set as it is"},
                    {"id": "empty", "label": f"Import it; {cols} will be empty for these rows"},
                ],
                "recommended": None,
                "why": f"importing it replaces the rows of {target}, and the values of {cols} would be gone from "
                "its current version (earlier versions keep them)",
            }
        )

    def _empty_columns(self, target: str, names: list[str]) -> set[str]:
        """The columns of a table that have no value in any row."""
        if not names:
            return set()
        rows = self.iceberg.load_table(split_name(target)).scan(selected_fields=tuple(names)).to_arrow()
        return {n for n in names if rows.column(n).null_count == rows.num_rows}

    def _pushed(self, target: str) -> bool:
        """Whether the table has a cloud copy that is still updated (one left as it was, by "keep this table on this
        computer only", is not)."""
        return bool(self._cloud_copies(target))

    def _cloud_copies(self, name: str) -> list[tuple[str, str, int]]:
        """(workspace, cloud name, last pushed snapshot) of each cloud copy of a table that is still updated."""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT p.workspace_id, p.target, p.last_pushed_snapshot_id FROM push_state p WHERE p.table_name = ? "
                "AND p.last_pushed_snapshot_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM local_only l WHERE "
                "l.table_name = p.table_name AND l.workspace_id = p.workspace_id AND l.target = p.target)",
                (name,),
            ).fetchall()
        return [tuple(r) for r in rows]

    def local_only(self, name: str, workspace: str | None = None, target: str | None = None) -> str | None:
        """Since when a cloud copy of a table is left as it was, the table kept on this computer only (answered for
        one of its files), or None. Without `workspace` and `target`: any copy of the table."""
        sql, args = "SELECT min(since) AS since FROM local_only WHERE table_name = ?", [name]
        if workspace is not None and target is not None:
            sql, args = sql + " AND workspace_id = ? AND target = ?", [name, workspace, target]
        with closing(self._conn()) as conn:
            return conn.execute(sql, args).fetchone()["since"]

    def _left_behind(self, name: str) -> list[tuple[str, str, str]]:
        """(workspace, cloud name, since) of each cloud copy of a table that is no longer updated."""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT workspace_id, target, since FROM local_only WHERE table_name = ? ORDER BY 2, 1", (name,)
            ).fetchall()
        return [tuple(r) for r in rows]

    def _change_types(self, src, data: pa.Table) -> tuple[pa.Table, list[str]]:
        """A column of the table takes another type when every value already in it stays exactly the same: an empty
        column takes the type of the first values (`Cancelled at` of an export whose first file had no cancelled
        order), whole numbers become decimals (an August with whole amounts, a September with cents), a decimal gets
        more digits after the point or in all. So the order files are imported in does not change the table. Only a
        larger precision changes the type in place; any other change replaces the column (its values converted
        exactly, in its place), which the cloud refuses after a push: a pushed table gets a larger precision only, and
        a file that needs more waits (`_type_question`). Returns the file with the table's types, and notes."""
        target, name = src["target_table"], _source_name(src)
        if not self._exists(target):
            return data, []
        table = self.iceberg.load_table(split_name(target))
        schema = table.schema().as_arrow()
        ours = added_columns(schema)
        differ = [
            f
            for f in data.schema
            if f.name in schema.names
            and f.name != SOURCE_COLUMN
            and f.name not in ours
            and data.column(f.name).null_count < data.num_rows
            and not _same_arrow_type(f.type, schema.field(f.name).type)
        ]
        if not differ:
            return data, []
        rows = table.scan(selected_fields=tuple(f.name for f in differ)).to_arrow()
        pushed = self._pushed(target)
        notes, needs, approx = [], [], []
        for f in differ:
            old = schema.field(f.name).type
            # a column that is empty now but held values once keeps its type: only one that never had a value
            # takes the type of the first values (a later file cannot change it by accident)
            empty = rows.column(f.name).null_count == rows.num_rows and not _ever_valued(table, f.name)
            new = f.type if empty else _exact_type(old, f.type, rows.column(f.name), data.column(f.name))
            if new is None and pa.types.is_decimal(old) and pa.types.is_floating(f.type):
                approx.append((f.name, old))  # never rounded into the decimal column: the file waits
                continue
            if new is None and _is_text(f.type) and not _is_text(old):
                raise ReadError(_misfit(src, f.name, data.column(f.name), old, target))
            if new is None:
                continue  # no type keeps every value: as before (text stays text, with a note)
            i = data.schema.get_field_index(f.name)
            if _same_arrow_type(new, old):  # the file's values fit the table's type
                data = data.set_column(i, pa.field(f.name, old, metadata=f.metadata), _cast_exact(data.column(i), old))
                continue
            in_place = _wider_precision(old, new)
            if pushed and not in_place:
                if empty and (pa.types.is_string(old) or pa.types.is_large_string(old)):
                    data = data.set_column(i, pa.field(f.name, pa.string()), data.column(i).cast(pa.string()))
                    notes.append(
                        f"column {f.name}: kept as text, as it is in the table {target}, which has no value in it yet "
                        f"but was sent to the cloud, and the cloud would refuse a type change; its values are "
                        f"{type_name(f.type)} values"
                    )
                    continue
                needs.append((f.name, old, new))
                continue
            if in_place:
                with table.update_schema() as update:
                    update.update_column(f.name, field_type=_iceberg_type(new))
            else:
                self._replace_column(target, f.name, new, convert=not empty)
            table = self.iceberg.load_table(split_name(target))
            data = data.set_column(i, pa.field(f.name, new, metadata=f.metadata), _cast_exact(data.column(i), new))
            notes.append(
                f"column {f.name} of {target} had no value in any row, so it takes the type of the values in {name} "
                f"({type_name(f.type)}) instead of {type_name(old)}"
                if empty
                else f"column {f.name} of {target} is now {_type_text(new)} instead of {_type_text(old)}, for the "
                f"values of {name}; every value already in it is exactly the same"
            )
        if approx:
            raise NeedsAnswer(_approximate_question(name, target, approx, data))
        if needs:
            raise NeedsAnswer(_type_question(name, target, needs))
        return data, notes

    def _replace_column(self, target: str, col: str, new: pa.DataType, convert: bool) -> None:
        """Replace a column by one of type `new` in its place; with `convert`, its values are written again, exactly
        converted (`_exact_type` checked that they fit). The schema change and the rows are one Iceberg commit (one
        transaction), so a reader, or a catalog stopped half way, sees the old table or the new one, never the column
        without its values."""
        table = self.iceberg.load_table(split_name(target))
        rows = table.scan().to_arrow() if convert else None
        names = table.schema().as_arrow().names
        doc = table.schema().find_field(col).doc
        before = names[names.index(col) - 1] if names.index(col) else None
        with table.transaction() as tx:
            with tx.update_schema() as update:
                update.delete_column(col)
            with tx.update_schema() as update:
                update.add_column(col, _iceberg_type(new), doc=doc)
                if before is None:
                    update.move_first(col)
                else:
                    update.move_after(col, before)
            if rows is not None and rows.num_rows:
                rows = rows.set_column(
                    rows.schema.get_field_index(col), pa.field(col, new), _cast_exact(rows.column(col), new)
                )
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message="Delete operation did not match any records")
                    tx.overwrite(_align(rows, tx.table_metadata), snapshot_properties=one_write("types"))

    def _answer_type(self, src, q: dict, choice: str) -> list[ImportResult]:
        """ "Keep this table on this computer only": the cloud copy stays as it was at the last push, push refuses the
        table from now on, and its types may change again. "A table of its own": as for columns."""
        if choice == "own_table":
            return self._answer_columns(src, q, "own_table")
        target = src["target_table"]
        with closing(self._conn()) as conn, conn:
            conn.executemany(
                "INSERT OR IGNORE INTO local_only (table_name, workspace_id, target, since) VALUES (?, ?, ?, ?)",
                [(target, ws, cloud, _now()) for ws, cloud, _ in self._cloud_copies(target)],
            )
        return [self.import_source(src["id"])]

    def _times(self, src, data: pa.Table, renamed: dict, moments: dict) -> tuple[pa.Table, list[str], dict]:
        """Put back the moment columns the reader added (`Created at (UTC)` beside `Created at`), named as the table
        has them; a renamed column's moment follows the table's name. A table made earlier with a moment column
        (from times in UTC) keeps the moment in it and gets the clock as written in `<column> (local)`; times in UTC
        going into a table with both columns fill both, with a note that they are not the shop's time."""
        target, name = src["target_table"], _source_name(src)
        tschema = self.iceberg.load_table(split_name(target)).schema().as_arrow() if self._exists(target) else None
        tfield = {f.name: f for f in tschema} if tschema is not None else {}
        theirs = {col: added for added, col in added_columns(tschema).items()} if tschema is not None else {}
        taken = set(data.schema.names) | set(tfield)
        notes: list[str] = []
        fills: dict[str, str] = {}  # a `(local)` column added to the table: {it: its moment column}
        for raw, (field, utc) in moments.items():
            col = renamed.get(raw, raw)
            if col not in data.schema.names:
                continue
            i = data.schema.get_field_index(col)
            tw = tfield.get(col)
            if tw is not None and pa.types.is_timestamp(tw.type) and tw.type.tz and col not in added_columns(tschema):
                local = theirs.get(col) or free_name(f"{col} (local)", taken)
                taken.add(local)
                walls = data.column(i)
                data = data.set_column(i, pa.field(col, utc.type), utc)
                data = data.add_column(i + 1, local_field(local, col), walls)
                notes.append(
                    f"column {col} of {target} holds the exact moment (its earlier files had times in UTC), so it "
                    f"keeps it for {name} too; the clock as written in {name}, which gives the shop's day, is in "
                    + (
                        f"the column {local}"
                        if col in theirs
                        else f"the added column {local}, where the rows of the earlier files have their clock in UTC"
                    )
                )
                if col not in theirs:
                    fills[local] = col
                continue
            if tw is not None and (pa.types.is_string(tw.type) or pa.types.is_large_string(tw.type)):
                text = _with_offsets(data.column(i), utc)
                data = data.set_column(i, pa.field(col, pa.string()), text)
                notes.append(
                    f"column {col}: kept as text, as it is in the table {target}, although its values are times "
                    f"with a UTC offset (for example {text[0].as_py()!r}); to store the times, {INTO_NEW}"
                )
                continue
            moment = theirs.get(col) or free_name(f"{col} (UTC)", taken)
            taken.add(moment)
            data = data.add_column(i + 1, moment_field(moment, col), utc)
            if moment != field.name:
                notes.append(f"the added column {field.name} of {name} is stored as {moment}, beside {col}")
        done = {renamed.get(r, r) for r in moments}
        for col, added in theirs.items():  # files without offsets going into a table with both columns
            if col in done or col not in data.schema.names or added in data.schema.names:
                continue
            i = data.schema.get_field_index(col)
            f = data.schema.field(col)
            if not pa.types.is_timestamp(f.type):
                continue
            mine_is_moment = bool(tfield[col].type.tz)  # the table: a moment and its local clock, or the reverse
            if f.type.tz:  # times in UTC (`Z`): the clock as written is the UTC clock
                moment = data.column(i).cast(pa.timestamp("us", tz="UTC"))
                clock = data.column(i).cast(pa.timestamp("us"))
                first, second = (moment, clock) if mine_is_moment else (clock, moment)
                data = data.set_column(i, pa.field(col, first.type), first)
                make = local_field if mine_is_moment else moment_field
                data = data.add_column(i + 1, make(added, col), second)
                notes.append(
                    f"column {col} of {name}: these times are in UTC, not in the shop's time (they end in Z); "
                    f"{col} and {added} both hold them"
                )
            else:
                notes.append(
                    f"column {col} of {name}: its times carry no UTC offset, so their exact moment is unknown and "
                    f"{added} is empty for its rows"
                )
        return data, notes, fills

    def _fill_local(self, target: str, fills: dict[str, str]) -> None:
        """Add `(local)` columns to a table whose time columns hold moments, with the rows it has given their clock
        in UTC (their files had times in UTC): grouping by the new column then leaves none of them out."""
        table = self.iceberg.load_table(split_name(target))
        with table.update_schema() as update:
            update.union_by_name(pa.schema([local_field(local, col) for local, col in fills.items()]))
        table = self.iceberg.load_table(split_name(target))
        rows = table.scan().to_arrow()
        if not rows.num_rows:
            return
        schema = table.schema().as_arrow()
        for local, col in fills.items():
            i = rows.schema.get_field_index(local)
            rows = rows.set_column(i, schema.field(local), rows.column(col).cast(pa.timestamp("us")))
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Delete operation did not match any records")
            table.overwrite(rows, snapshot_properties=one_write())

    def _answer_columns(self, src, q: dict, choice: str) -> list[ImportResult]:
        """A rename or "different columns" holds for the export (its later files are read the same way); "a table of
        its own" moves this file out of the export."""
        scope = _scope(src["path"], src["member"])
        if choice == "rename":
            here = _file_scope(src["path"], src["member"], file_hash(Path(src["path"])))
            for old, new in q["pairs"]:
                self._store_answer(scope, "rename", new, old, src["id"])
                self._store_answer(here, "rename_here", new, old, src["id"])  # holds for this file as it is
        elif choice == "different":
            for new in q["new"]:
                self._store_answer(scope, "rename", new, "", src["id"])
        else:
            ns = split_name(src["target_table"])[0]
            own = f"{ns}.{slug(src['member'] or Path(src['path']).stem)}"
            self._store_answer(scope, "own_table", _source_name(src), own, src["id"])
            with closing(self._conn()) as conn, conn:
                conn.execute(
                    "UPDATE data_sources SET target_table = ?, mode = 'overwrite' WHERE id = ?", (own, src["id"])
                )
        return [self.import_source(src["id"])]

    def _recheck_columns(self, src) -> list[ImportResult]:
        """Forget the renames and added columns remembered for an export: every file of the export is read again,
        and a rename is proven again or asked."""
        scope = _scope(src["path"], src["member"])
        with closing(self._conn()) as conn, conn:
            gone = conn.execute(
                "DELETE FROM answers WHERE scope = ? AND kind IN ('rename', 'rename_proven')", (scope,)
            ).rowcount
            for s in self._scope_sources(src) + [src]:  # and what was answered for each file of the export
                prefix = f"file:{s['path']}::{s['member']}@"
                conn.execute(
                    "DELETE FROM answers WHERE kind = 'rename_here' AND substr(scope, 1, ?) = ?",
                    (len(prefix), prefix),
                )
        if not gone:
            raise ImportErrorForUser(f"no renamed or added column is remembered for the export of {_label(src)}")
        why = "read again: its columns are matched with the table's again, as you asked"
        group = sorted(
            (
                s
                for s in self.sources()
                if s["target_table"] == src["target_table"] and s["status"] in ("imported", "changed", "waiting")
            ),
            key=lambda s: s["path"],
        )
        return [self.import_source(s["id"], again=why) for s in group]

    def superseded(self) -> dict[str, str]:
        """{table: what to say} for tables that no longer receive files: their files now go to an export's table."""
        with closing(self._conn()) as conn:
            return {
                r["table_name"]: f"no longer updated since {r['since'][:10]}; its files now go to {r['goes_to']}"
                for r in conn.execute("SELECT table_name, since, goes_to FROM superseded")
            }

    def _join_questions(self) -> None:
        """Tables of their own made for files of an export (by an older version, for a renamed column, or for the
        first month of an export): one question per export, on its first such file, whether they join the export's
        table. Never merged or dropped without an answer."""
        sources = [
            s
            for s in self.sources()
            if (s["format"] in ("csv", "parquet") and not s["member"]) or (s["format"] == "xlsx" and s["member"])
        ]
        done = set(self.superseded())
        by_scope: dict[str, list[dict]] = defaultdict(list)
        for s in sources:
            by_scope[_scope(s["path"], s["member"])].append(s)
        with closing(self._conn()) as conn:
            separate = {
                r["scope"]
                for r in conn.execute("SELECT scope FROM answers WHERE kind = 'join' AND answer = 'separate'")
            }
            own = {
                (r["scope"], r["column_name"])
                for r in conn.execute("SELECT scope, column_name FROM answers WHERE kind = 'own_table'")
            }
        for scope, group in by_scope.items():
            exports = [s["target_table"] for s in group if s["mode"] == "append"]
            if (
                scope in separate
                or not exports
                or any(s["status"] == "waiting" and (s["question"] or {}).get("kind") == "join" for s in group)
            ):
                continue
            export = max(set(exports), key=exports.count)
            if not self._exists(export):
                continue
            cols = [
                f.name for f in self.iceberg.load_table(split_name(export)).schema().fields if f.name != SOURCE_COLUMN
            ]
            apart = []
            for s in group:
                t = s["target_table"]
                if (
                    s["mode"] == "append"
                    or s["status"] != "imported"
                    or t == export
                    or t in done
                    or (scope, _source_name(s)) in own
                    or not self._exists(t)
                ):
                    continue
                theirs = [f.name for f in self.iceberg.load_table(split_name(t)).schema().fields]
                if cm.joins(cols, theirs):
                    apart.append(s)
            if not apart:
                continue
            apart.sort(key=lambda s: s["path"])
            shown = "; ".join(f"{_source_name(s)} in {s['target_table']}" for s in apart)
            question = {
                "kind": "join",
                "column": None,
                "text": _join_text(apart, [s for s in group if s["target_table"] == export], export),
                "examples": [shown],
                "choices": [
                    {
                        "id": "join",
                        "label": f"join {export}: the files are read into it; the old tables stay until you drop them, "
                        "marked as no longer updated",
                    },
                    {"id": "separate", "label": "keep them as separate tables, as they are"},
                ],
                "recommended": None,
                "why": "saved queries, notes or shares may point at the separate tables",
                "sources": [s["id"] for s in apart],
                "export": export,
            }
            with closing(self._conn()) as conn, conn:
                conn.execute(
                    "UPDATE data_sources SET status = 'waiting', question = ?, error = ? WHERE id = ?",
                    (json.dumps(question), question["text"], apart[0]["id"]),
                )

    def _answer_join(self, src, q: dict, choice: str) -> list[ImportResult]:
        if choice not in ("join", "separate"):
            raise ImportErrorForUser("choose one of join, separate")
        scope = _scope(src["path"], src["member"])
        if choice == "separate":
            self._store_answer(scope, "join", "", "separate", src["id"])
            with closing(self._conn()) as conn, conn:
                conn.execute(
                    "UPDATE data_sources SET status = 'imported', question = NULL, error = NULL WHERE id = ?",
                    (src["id"],),
                )
            return [
                ImportResult(
                    src["id"], src["path"], src["target_table"], "unchanged", src["rows"], member=src["member"]
                )
            ]
        export = q["export"]
        moved = [self.source(i) for i in q["sources"]]
        with closing(self._conn()) as conn, conn:
            for s in moved:
                conn.execute(
                    "INSERT OR IGNORE INTO superseded (table_name, since, goes_to) VALUES (?, ?, ?)",
                    (s["target_table"], _now(), export),
                )
                conn.execute(
                    "UPDATE data_sources SET target_table = ?, mode = 'append', status = 'changed', question = NULL, "
                    "error = NULL, table_digest = NULL WHERE id = ?",  # a sheet is read into its new table, too
                    (export, s["id"]),
                )
        why = f"read into {export}, as you answered; its old table is no longer updated"
        return [self.import_source(s["id"], again=why) for s in sorted(moved, key=lambda s: s["path"])]

    def _outside_export(self, src, data: pa.Table) -> list[str]:
        """A file of an export's name pattern that went to a table of its own because it has too little in common
        with the export: say so, never silently."""
        if src["format"] not in ("csv", "parquet", "xlsx"):
            return []
        scope = _scope(src["path"], src["member"])
        sources = self.sources()
        p = Path(src["path"])
        pattern = (p.parent, _group_key(p))
        # a workbook with one sheet of data is compared with the CSV exports of its name pattern too
        one_sheet = src["format"] == "xlsx" and not any(
            s["path"] == src["path"] and s["id"] != src["id"] and s["status"] not in ("skipped", "forgotten")
            for s in sources
        )
        export = {
            s["target_table"]
            for s in sources
            if s["id"] != src["id"]
            and s["mode"] == "append"
            and s["target_table"] != src["target_table"]
            and (
                _scope(s["path"], s["member"]) == scope
                or (one_sheet and (Path(s["path"]).parent, _group_key(Path(s["path"]))) == pattern)
            )
        }
        notes = []
        for t in sorted(export):
            if not self._exists(t):
                continue
            cols = [f.name for f in self.iceberg.load_table(split_name(t)).schema().fields if f.name != SOURCE_COLUMN]
            have, total = cm.shared_share(cols, data.schema.names)
            if not cm.joins(cols, data.schema.names):
                notes.append(
                    f"not added to the export {t}: {_source_name(src)} has only {have} of its {total} columns, "
                    f"so it went to a table of its own"
                )
        return notes

    # -------------------------------------------------------------- records repeated across the files of an export

    def _repeats(self, src, data: pa.Table, decisions: Decisions) -> _Plan | None:
        """How a file of a repeated export goes into its table when its records are also in the export's other
        files: None to append it as always (nothing shared), else a plan. Raises NeedsAnswer when nothing proves
        what to do. See `repeats` for the rules."""
        target, name = src["target_table"], _source_name(src)
        if src["mode"] != "append" or not self._exists(target):
            return None
        sibs = [
            s
            for s in self.sources()
            if s["target_table"] == target and s["id"] != src["id"] and s["status"] not in ("skipped", "forgotten")
        ]
        if not sibs:
            return None
        mine_repeats = _repeat_state(src)
        table = self.iceberg.load_table(split_name(target))
        cols = [c for c in data.schema.names]
        aligned = _align(data, table)
        ours = set(added_columns(aligned.schema))
        mine = [{c: r[c] for c in cols} for r in aligned.to_pylist()]
        others = [
            {c: r.get(c) for c in cols}
            for r in table.scan(row_filter=NotEqualTo(SOURCE_COLUMN, name)).to_arrow().to_pylist()
        ]
        if mine_repeats.get("replaced_by") and any(_source_name(s) == mine_repeats["replaced_by"] for s in sibs):
            return _Plan(
                key=None,
                file=name,
                keep=aligned.slice(0, 0),
                notes=[f"not imported: {mine_repeats['replaced_by']} replaces this file, as you answered"],
                states={},
            )
        unconfirmed = self._unconfirmed(target)
        if unconfirmed and decisions.answers.get(("first_change", "")) == "keep":
            return None
        ignore = {SOURCE_COLUMN, *ours}  # the import's own columns follow the file's: not compared

        # a copy saved beside its original: `orders_2026-10_corrected.csv`, `orders (1).csv`. Whichever of the two
        # arrives second asks; identical copies are kept once, from the original.
        plan = None
        stem = Path(name).stem
        if rp.has_suffix(name):
            pair = [
                s for s in sibs if not rp.has_suffix(_source_name(s)) and Path(s["path"]).stem == rp.base_stem(stem)
            ]
        else:
            pair = [
                s
                for s in sibs
                if rp.has_suffix(_source_name(s))
                and rp.base_stem(Path(s["path"]).stem) == stem
                and not _repeat_state(s).get("same_as")
            ]
        if pair:
            other = pair[0]
            oname = _source_name(other)
            copy, original = (name, oname) if rp.has_suffix(name) else (oname, name)
            theirs = [r for r in others if r[SOURCE_COLUMN] == oname]
            if rp.multiset(mine, ignore) == rp.multiset(theirs, ignore):
                if copy == name:  # the original's rows stay
                    plan = _Plan(
                        key=None,
                        file=name,
                        keep=aligned.slice(0, 0),
                        notes=[f"{name} has the same rows as {oname}: they are kept once, from {oname}"],
                        states={src["id"]: {**mine_repeats, "same_as": oname}},
                        removes=data.num_rows,
                    )
                else:  # the copy came first: its rows give way to the original's
                    plan = _Plan(
                        key=None,
                        file=name,
                        keep=aligned,
                        notes=[f"{oname} has the same rows as {name}: they are kept once, from {name}"],
                        states={other["id"]: {**_repeat_state(other), "same_as": name}},
                        delete_all=[oname],
                        removes=len(theirs),
                    )
            else:
                answer = decisions.answers.get(("correction", oname))
                if answer is None:
                    raise NeedsAnswer(_correction_question(name, copy, original, mine, theirs, ignore))
                if answer == "replace" and copy == name:
                    plan = _Plan(
                        key=None,
                        file=name,
                        keep=aligned,
                        notes=[f"{name} replaces {oname}, as you answered: the rows of {oname} were removed"],
                        states={other["id"]: {**_repeat_state(other), "replaced_by": name}},
                        delete_all=[oname],
                        removes=len(theirs),
                    )
                elif answer == "replace":
                    plan = _Plan(
                        key=None,
                        file=name,
                        keep=aligned.slice(0, 0),
                        notes=[f"not imported: {oname} replaces this file, as you answered"],
                        states={src["id"]: {**mine_repeats, "replaced_by": oname}},
                        removes=data.num_rows,
                    )
        if plan is None:
            plan = self._keyed_plan(src, name, sibs, aligned, mine, others, decisions, ignore)
        if plan is None:
            return None
        if plan.removes and unconfirmed:
            if decisions.answers.get(("first_change", "")) != "remove":
                raise NeedsAnswer(_first_change_question(target, plan))
            with closing(self._conn()) as conn, conn:
                conn.execute("DELETE FROM repeats_unconfirmed WHERE table_name = ?", (target,))
        return plan

    def _keyed_plan(self, src, name, sibs, aligned, mine, others, decisions, ignore) -> _Plan | None:
        other_values: dict[str, set] = defaultdict(set)
        for r in others:
            for c, v in r.items():
                if v is not None:
                    other_values[c].add(v)
        plain = [{c: v for c, v in r.items() if c not in ignore} for r in mine]
        key, suggested = rp.key_columns(plain, other_values)
        if key is None and suggested:
            answer = decisions.answers.get(("key", suggested))
            if answer is None:
                raise NeedsAnswer(_key_question(name, suggested, plain, other_values[suggested]))
            if answer == "none":
                return _unchecked(name, aligned, f"you answered that {suggested} does not identify a record")
            key = suggested
        by_day = False
        if key is None and not suggested:  # no key (bank rows): the unit is a day both files cover
            key, by_day = _day_column(aligned.schema), True
        if key is None:
            return None
        is_int = pa.types.is_integer(aligned.schema.field(key).type)

        def nat(k: str):  # a record key (kept as text in the catalog) as the column's value
            return dt.date.fromisoformat(k) if by_day else int(k) if is_int else k

        mine_rec = rp.records(mine, key)
        table_rec: dict = defaultdict(dict)  # key -> {file: rows in the table}
        rows_of: dict[str, list] = defaultdict(list)
        for r in others:
            table_rec[str(r[key])].setdefault(r[SOURCE_COLUMN], []).append(r)
            rows_of[r[SOURCE_COLUMN]].append(r)
        years = rp.name_years({name: mine, **rows_of})  # files named by a month alone: the year of their dates
        states = {s["id"]: _repeat_state(s) for s in sibs}
        states[src["id"]] = _repeat_state(src)
        by_name = {_source_name(s): s for s in sibs}
        left_out_of = {
            k: [_source_name(s) for s in sibs if str(k) in states[s["id"]]["left_out"]]
            for k in {k for s in sibs for k in states[s["id"]]["left_out"]}
        }
        released = [  # records this file's earlier content won, and no longer holds
            k
            for k, files in left_out_of.items()
            if all(states[by_name[f]["id"]]["left_out"][k] == name for f in files) and k not in mine_rec
        ]
        shared = [k for k in mine_rec if k in table_rec or k in left_out_of]
        covers: dict[str, tuple] = {}  # by day: the first and last day of each file
        if by_day:
            mine_rec.pop("None", None)
            days_of: dict[str, set] = defaultdict(set)
            for k, files in table_rec.items():
                for f in files:
                    days_of[f].add(k)
            for k, files in left_out_of.items():
                for f in files:
                    days_of[f].add(k)
            days_of.pop(name, None)
            covers = {f: (min(ds), max(ds)) for f, ds in days_of.items() if ds and f in by_name and ds != {"None"}}
            shared = []
            if mine_rec:
                first, last = min(mine_rec), max(mine_rec)
                for lo, hi in covers.values():
                    a, b = max(first, lo), min(last, hi)
                    day = dt.date.fromisoformat(a) if a <= b else None
                    while day is not None and day.isoformat() <= b:
                        shared.append(day.isoformat())
                        day += dt.timedelta(days=1)
                shared = sorted(set(shared))
        if not shared and not released:
            return None
        if by_day and decisions.answers.get(("repeat", key)) == "accounts":
            return _unchecked(name, aligned, "you answered that the files are different accounts")
        read_cache: dict[str, dict | None] = {}

        def copy_in_file(fname: str, k):
            if fname not in read_cache:
                read_cache[fname] = self._records_of(by_name[fname], key, aligned.schema)
            rows = read_cache[fname]
            return None if rows is None else rows.get(k)

        winners, why_of, conflicts, lost = {}, {}, [], []
        equal_days = 0  # by day: overlapping days with rows that are the same in every file
        for k in [*shared, *released]:
            copies: dict[str, list] = {}
            if k in mine_rec:
                copies[name] = mine_rec[k]
            for f, rows in table_rec.get(k, {}).items():
                copies[f] = rows
            for f in left_out_of.get(k, []):
                if f not in copies and f in by_name:
                    found = copy_in_file(f, k)
                    if found:
                        copies[f] = found
            if by_day:  # a file covering the day with no rows on it holds an empty copy: that is a difference too
                if mine_rec and min(mine_rec) <= k <= max(mine_rec):
                    copies.setdefault(name, mine_rec.get(k, []))
                for f, (lo, hi) in covers.items():
                    if lo <= k <= hi:
                        copies.setdefault(f, [])
                if not any(copies.values()):
                    continue
            if not copies:
                lost.append(k)
                continue
            if len(copies) == 1:
                winners[k], why_of[k] = next(iter(copies)), "the only copy left"
                continue
            winner, why = rp.choose(copies, ignore, years)
            if winner is None and by_day:
                last_day = {name: max(mine_rec, default=None)} | {f: c[1] for f, c in covers.items()}
                if (newer := _halfway(k, copies, last_day, years)) is not None:
                    winner, why = newer, HALFWAY
            if (
                by_day
                and winner is not None
                and why == "identical copies"
                and sum(bool(v) for v in copies.values()) > 1
            ):
                equal_days += 1
            if winner is None:
                conflicts.append((k, copies, why))
            else:
                winners[k], why_of[k] = winner, why
        both: list = []  # conflicting records the user said are different: every copy stays
        if conflicts:
            answer = _record_answer(decisions.answers.get(("repeat", key)))
            settled = self._kept_both(name, key, mine_rec, table_rec, states, by_name)
            for k, _copies, _why in conflicts:
                if k in settled and k not in answer["records"]:
                    answer["records"].append(k)
                    answer["choice"] = answer["choice"] or "both"
            open_ = [c for c in conflicts if c[0] not in answer["records"]]
            if open_:  # an answer holds only for the records it was asked about
                raise NeedsAnswer(_repeat_question(name, key, open_, by_day, accounts=by_day and not equal_days))
            for k, copies, _why in conflicts:
                if answer["choice"] == "both" or k in settled:
                    both.append(k)
                    states[src["id"]]["left_out"].pop(k, None)
                    states[src["id"]].setdefault("both", [])
                    if k not in states[src["id"]]["both"]:
                        states[src["id"]]["both"].append(k)
                    continue
                holder = next(iter(table_rec.get(k, {})), None)
                winners[k] = name if answer["choice"] == "mine" else (holder or next(f for f in copies if f != name))
                why_of[k] = "as you answered"
        if lost:
            answer = decisions.answers.get(("lost", key))
            if answer is None:
                raise NeedsAnswer(_lost_question(name, key, lost))
        plan = _Plan(key=key, file=name, keep=aligned, notes=[], states=states)
        leave: set = set()
        for k, winner in winners.items():
            holders = set(table_rec.get(k, {}))
            for h in holders - {winner}:
                plan.delete.setdefault(h, []).append(nat(k))
                plan.removes += len(table_rec[k][h])
            if winner != name and winner not in holders:
                plan.restore += copy_in_file(winner, k) or []
            if winner != name and k in mine_rec:
                leave.add(k)
                plan.removes += len(mine_rec[k])
            for f in {name, *holders, *left_out_of.get(k, [])}:
                sid = src["id"] if f == name else by_name[f]["id"] if f in by_name else None
                if sid is None:
                    continue
                if f == winner:
                    states[sid]["left_out"].pop(k, None)
                else:
                    states[sid]["left_out"][k] = winner
        if lost and decisions.answers.get(("lost", key)) == "keep":
            plan.keep_old = [nat(k) for k in lost]
        if leave:
            keys = pa.array([nat(k) for k in leave])
            mask = pc.invert(pc.is_in(aligned.column(key), value_set=keys.cast(aligned.schema.field(key).type)))
            plan.keep = aligned.filter(mask)
        by_reason: dict = defaultdict(list)
        for k, w in winners.items():
            if (w != name and k in mine_rec) or any(h != w for h in table_rec.get(k, {})) or k in released:
                by_reason[(w, why_of[k])].append(k)
        for (w, why), ks in sorted(by_reason.items(), key=lambda x: str(x[0])):
            shown = ", ".join(str(k) for k in sorted(ks, key=str)[:4]) + (
                f" and {len(ks) - 4} more" if len(ks) > 4 else ""
            )
            unit = ("day" if len(ks) == 1 else "days") if by_day else ("record" if len(ks) == 1 else "records")
            plan.notes.append(
                f"{len(ks)} {unit} ({key} {shown}) "
                "in more than one file of this export: kept once, "
                f"the copy in {w} ({why})"
            )
        if both:
            shown = ", ".join(str(k) for k in sorted(both)[:4]) + (
                f" and {len(both) - 4} more" if len(both) > 4 else ""
            )
            unit = ("day" if len(both) == 1 else "days") if by_day else ("record" if len(both) == 1 else "records")
            plan.notes.append(
                f"{len(both)} {unit} ({key} {shown}) "
                f"{'differs from its' if len(both) == 1 else 'differ from their'} copies in other files of this "
                "export: every copy is kept, as you answered"
            )
        if lost:
            plan.notes.append(
                f"{_records(len(lost))} ({key} {', '.join(str(k) for k in lost[:4])}) "
                f"{'is' if len(lost) == 1 else 'are'} no longer in {name}, and the other copies are in files that "
                "are gone: " + ("kept as they were, as you answered" if plan.keep_old else "removed, as you answered")
            )
        if not plan.delete and not plan.restore and not leave and not lost and not plan.notes and not both:
            return None
        return plan

    def _kept_both(self, name, key, mine_rec, table_rec, states, by_name) -> set:
        """Records another file's answer said are different from their copies ("keep both"), whose copy in this
        file did not change: that answer still holds for them."""
        marked = {k for f, s in by_name.items() for k in states[s["id"]].get("both", [])}
        if not marked:
            return set()
        table = self.iceberg.load_table(split_name(by_name[next(iter(by_name))]["target_table"]))
        old = (
            rp.records(
                [
                    {c: r.get(c) for c in mine_rec[next(iter(mine_rec))][0]}
                    for r in table.scan(row_filter=EqualTo(SOURCE_COLUMN, name)).to_arrow().to_pylist()
                ],
                key,
            )
            if mine_rec
            else {}
        )
        ignore = {SOURCE_COLUMN, *added_columns(table.schema().as_arrow())}
        return {
            k
            for k in marked
            if k in mine_rec and k in old and rp.same_record(old[k], mine_rec[k], ignore) == "identical"
        }

    def _records_of(self, s, key: str, schema: pa.Schema) -> dict | None:
        """A file's records by key, read from the file; None when it cannot be read (a missing file)."""
        try:
            read, _ = self._read_source(s, ask=False)
            data = apply_types(read, s["column_types"] or {})
        except (ReadError, OSError):
            return None
        data = data.append_column(SOURCE_COLUMN, pa.array([_source_name(s)] * data.num_rows, pa.string()))
        if key not in data.schema.names:
            return None
        aligned = _align(data, _SchemaOnly(schema))
        return rp.records(aligned.to_pylist(), key)

    def _unconfirmed(self, table: str) -> bool:
        with closing(self._conn()) as conn:
            return (
                conn.execute("SELECT 1 FROM repeats_unconfirmed WHERE table_name = ?", (table,)).fetchone() is not None
            )

    def _write_plan(self, name: str, plan: _Plan) -> int:
        """Write a file's rows and the changes to the other files' rows, in one commit, copy-on-write (no delete
        files, so push keeps accepting the table)."""
        table = self.iceberg.load_table(split_name(name))
        _union(table, plan.keep.schema)
        table = self.iceberg.load_table(split_name(name))
        target = table.schema().as_arrow()
        keep = _align(plan.keep, table)
        mine = EqualTo(SOURCE_COLUMN, plan.file)
        props = {FILES_PROPERTY: json.dumps([plan.file])}
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Delete operation did not match any records")
            one = {**one_write(), **props}
            with table.transaction() as tx:
                for f in plan.delete_all:
                    tx.delete(EqualTo(SOURCE_COLUMN, f), snapshot_properties=one)
                for f, keys in plan.delete.items():
                    tx.delete(And(EqualTo(SOURCE_COLUMN, f), In(plan.key, keys)), snapshot_properties=one)
                if plan.keep_old:
                    mine = And(mine, NotIn(plan.key, plan.keep_old))
                tx.delete(mine, snapshot_properties=one)
                if keep.num_rows:
                    tx.append(keep, snapshot_properties=one)
                if plan.restore:
                    tx.append(pa.Table.from_pylist(plan.restore, schema=target), snapshot_properties=one)
        with closing(self._conn()) as conn, conn:
            for sid, state in plan.states.items():
                conn.execute("UPDATE data_sources SET repeats = ? WHERE id = ?", (json.dumps(state), sid))
        return keep.num_rows

    def _exists(self, name: str) -> bool:
        try:
            self.iceberg.load_table(split_name(name))
            return True
        except NoSuchTableError:
            return False

    def _finish(
        self,
        src,
        outcome,
        rows=None,
        error=None,
        digest=None,
        status=None,
        notes=None,
        table_digest=None,
        question=None,
        date_basis=None,
    ) -> ImportResult:
        wrote = outcome in ("created", "updated")
        ok = wrote or outcome == "unchanged"
        with closing(self._conn()) as conn, conn:
            conn.execute(
                "UPDATE data_sources SET status = ?, error = ?, rows = COALESCE(?, rows), "
                "content_hash = COALESCE(?, content_hash), last_import = COALESCE(?, last_import), "
                "table_digest = COALESCE(?, table_digest), question = ?, "
                "date_basis = CASE WHEN ? THEN ? ELSE date_basis END WHERE id = ?",
                (
                    status or ("imported" if ok else "error"),
                    error,
                    rows,
                    digest,
                    _now() if wrote else None,
                    table_digest,
                    json.dumps(question) if question else None,
                    wrote,
                    json.dumps(date_basis) if date_basis else None,
                    src["id"],
                ),
            )
        return ImportResult(
            src["id"], src["path"], src["target_table"], outcome, rows, error, notes or [], question, src["member"]
        )

    def _keep_notes(self, source_id: int, notes: list[str]) -> None:
        """The notes of a file's last import that wrote it, kept with the source (returned by `details`)."""
        with closing(self._conn()) as conn, conn:
            conn.execute("UPDATE data_sources SET last_notes = ? WHERE id = ?", (json.dumps(notes), source_id))

    def scan(self, apply: bool = False, dropped: str | None = None) -> dict:
        """Re-check every source and every added folder. Marks changed and missing files, and proposes new ones.
        With apply=True the changed sources are re-imported. A source whose table was dropped is listed under
        `dropped`; `dropped="reimport"` imports it again, `dropped="forget"` stops tracking it."""
        if dropped not in (None, "reimport", "forget"):
            raise ImportErrorForUser("dropped must be 'reimport' or 'forget'")
        report: dict[str, list] = {
            "changed": [],
            "missing": [],
            "unchanged": [],
            "new": [],
            "dropped": [],
            "imported": [],
            "forgotten": [],
            "waiting": [],  # files that wait for an answer: {"source", "id", "question"}
            "folders_not_here": [],  # added folders this computer does not have (a restore from another computer)
        }
        with closing(self._conn()) as conn:
            roots = [r["path"] for r in conn.execute("SELECT path FROM data_roots")]
        known = {(s["path"], s["member"]) for s in self.sources()}
        for root in roots:
            if not Path(root).is_dir():  # its files are marked missing below; the data sets stay as they are
                report["folders_not_here"].append(root)
                continue
            for s in self.add_folder(root):
                if (s["path"], s["member"]) not in known:
                    report["new"].append(_label(s))
        inside: dict[str, set[str] | None] = {}  # the tables each database file holds now
        for s in self.sources():
            if s["status"] == "imported" and not self._exists(s["target_table"]):
                # dropped behind our back (the Python API, or a client of the Iceberg REST catalog that did not tell us)
                self._table_dropped(s["target_table"])
                s["status"] = "dropped"
            if s["status"] == "dropped":
                report["dropped"].append(_label(s) + f" -> {s['target_table']}")
                if dropped == "reimport":
                    report["imported"].append(self.import_source(s["id"]).as_dict())
                elif dropped == "forget":
                    self.forget_source(s["id"])
                    report["forgotten"].append(_label(s))
                continue
            if s["status"] == "waiting":
                report.setdefault("_waiting", []).append(s)
                continue
            if s["status"] == "error" and s["content_hash"] and self._back_as_imported(s):
                # a file that failed, now back to the content its data set holds: nothing to fix, no new version
                self._set_status(s["id"], "imported")
                report["unchanged"].append(_label(s))
                continue
            if s["status"] not in ("imported", "changed"):
                continue
            path = Path(s["path"])
            if not path.exists():
                self._set_status(s["id"], "missing")
                report["missing"].append(_label(s))
                continue
            if s["format"] == "sqlite":
                if s["path"] not in inside:
                    try:
                        inside[s["path"]] = {o.name for o in list_objects(path) if o.kind == "table"}
                    except ReadError:
                        inside[s["path"]] = None  # unreadable now: the hash below says it changed
                if inside[s["path"]] is not None and s["member"] not in inside[s["path"]]:
                    self._set_status(s["id"], "missing", "the table is no longer in the database file")
                    report["missing"].append(_label(s))
                    continue
            if s["format"] == "xlsx":
                if s["path"] not in inside:
                    inside[s["path"]] = _sheet_names(path)
                if inside[s["path"]] is not None and s["member"] not in inside[s["path"]]:
                    self._set_status(s["id"], "missing", "the sheet is no longer in the workbook")
                    report["missing"].append(_label(s))
                    continue
            if file_hash(path) != s["content_hash"]:
                self._set_status(s["id"], "changed")
                report["changed"].append(_label(s))
                report.setdefault("_ids", []).append((s["id"], _label(s)))
            else:
                report["unchanged"].append(_label(s))
        ids = report.pop("_ids", [])
        waiting = report.pop("_waiting", [])
        if apply:  # another file of the export may settle a waiting file's question now
            ids += [(w["id"], _label(w)) for w in waiting]
            waiting = []
            for sid, label in ids:
                result = self.import_source(sid)
                if result.outcome == "waiting":
                    if label in report["changed"]:
                        report["changed"].remove(label)
                    waiting.append(self.source(sid))
                elif result.outcome == "unchanged":
                    # the file changed but this table did not (a SQLite file holds many): no new snapshot, so it is
                    # not counted as changed or imported
                    report["changed"].remove(label)
                    report["unchanged"].append(label)
                else:
                    report["imported"].append(result.as_dict())
        report["waiting"] = [{"source": _label(w), "id": w["id"], "question": w["question"]} for w in waiting]
        return report

    def set_table(self, source_id: int, table: str) -> dict:
        """Choose the table a source imports into (the way out of a name clash). Not for a source already imported:
        its table is renamed instead."""
        src = self.source(source_id)
        if src["status"] == "imported":
            raise ImportErrorForUser(f"{_source_name(src)} is already imported into {src['target_table']}")
        try:
            ns, name = split_name(table.strip())
        except ValueError as e:
            raise ImportErrorForUser(str(e)) from None
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ns) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ImportErrorForUser(
                f"{table!r} is not a table name: use letters, digits and underscores, as namespace.table"
            )
        target = f"{ns}.{name}"
        with closing(self._conn()) as conn, conn:
            other = conn.execute(
                "SELECT path FROM data_sources WHERE target_table = ? AND id != ? AND mode != 'append'",
                (target, source_id),
            ).fetchone()
            if other:
                raise ImportErrorForUser(f"{target} is already the table of {other['path']}: choose another name")
            conn.execute(
                "UPDATE data_sources SET target_table = ?, mode = 'overwrite', "
                "status = CASE WHEN status = 'clash' THEN 'proposed' ELSE status END, "
                "error = CASE WHEN status = 'clash' THEN NULL ELSE error END WHERE id = ?",
                (target, source_id),
            )
            # the others of the clash may have it to themselves now
            conn.execute(
                "UPDATE data_sources SET status = 'proposed', error = NULL WHERE status = 'clash' AND "
                "(SELECT COUNT(*) FROM data_sources o WHERE o.target_table = data_sources.target_table) = 1"
            )
        return self.source(source_id)

    # ------------------------------------------------------------ rename, drop and forget

    def _valid_name(self, table: str) -> tuple[str, str]:
        try:
            ns, name = split_name(table.strip())
        except ValueError as e:
            raise ImportErrorForUser(str(e)) from None
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ns) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ImportErrorForUser(
                f"{table!r} is not a table name: use letters, digits and underscores, as namespace.table"
            )
        return ns, name

    def rename_table(self, old: str, new: str) -> dict:
        """Rename a table. The files it was imported from follow: importing them again updates the renamed table,
        and tags, notes and push state stay with it."""
        o, n = split_name(old), self._valid_name(new)
        if not self._exists(".".join(o)):
            raise ImportErrorForUser(f"no such table: {'.'.join(o)}")
        if o == n:
            raise ImportErrorForUser(f"{'.'.join(o)} already has that name")
        if self._exists(".".join(n)):
            raise ImportErrorForUser(f"a table named {'.'.join(n)} exists already")
        with closing(self._conn()) as conn:
            other = conn.execute(
                "SELECT path, member FROM data_sources WHERE target_table = ? AND status != 'skipped'", (".".join(n),)
            ).fetchone()
        if other:
            raise ImportErrorForUser(
                f"{'.'.join(n)} is the table a file would be imported into ({other['path']}): "
                "forget that file or choose another name"
            )
        self._ensure_namespace(n[0])
        self.iceberg.rename_table(o, n)
        followed = self._table_renamed(".".join(o), ".".join(n))
        return {"renamed": ".".join(o), "to": ".".join(n), "sources": followed}

    def _table_renamed(self, old: str, new: str) -> int:
        """The state that points at a table follows it to its new name. Returns how many sources followed."""
        with closing(self._conn()) as conn, conn:
            moved = conn.execute("UPDATE data_sources SET target_table = ? WHERE target_table = ?", (new, old)).rowcount
            conn.execute("UPDATE tags SET table_name = ? WHERE table_name = ?", (new, old))
            for row in conn.execute(
                "SELECT id, target FROM notes WHERE target = ? OR target LIKE ?", (old, old + ".%")
            ).fetchall():
                if row["target"] == old or row["target"].startswith(old + "."):
                    conn.execute(
                        "UPDATE notes SET target = ? WHERE id = ?", (new + row["target"][len(old) :], row["id"])
                    )
            conn.execute("UPDATE push_state SET table_name = ? WHERE table_name = ?", (new, old))
            conn.execute("UPDATE push_chain SET table_name = ? WHERE table_name = ?", (new, old))
            conn.execute("UPDATE repeats_unconfirmed SET table_name = ? WHERE table_name = ?", (new, old))
        return moved

    def drop_table(self, name: str) -> dict:
        """Drop a table and delete its data. The sources it was imported from stay, marked `dropped`: scan offers to
        import them again or to forget them. Tags and notes are kept for when the table comes back."""
        ident = split_name(name)
        full = ".".join(ident)
        try:
            self.iceberg.load_table(ident)
        except NoSuchTableError:
            raise ImportErrorForUser(f"no such table: {full}") from None
        self.iceberg.purge_table(ident)
        return {"dropped": full, "sources": self._table_dropped(full)}

    def _table_dropped(self, name: str) -> int:
        """Sources of a dropped table show it as dropped. Returns how many."""
        with closing(self._conn()) as conn, conn:
            conn.execute("DELETE FROM repeats_unconfirmed WHERE table_name = ?", (name,))  # imported again: new
            conn.execute("UPDATE data_sources SET repeats = NULL WHERE target_table = ?", (name,))
            return conn.execute(
                "UPDATE data_sources SET status = 'dropped', table_digest = NULL, rows = NULL, "
                "error = 'the table was dropped; import this file again, or forget it' "
                "WHERE target_table = ? AND status NOT IN ('skipped', 'forgotten')",
                (name,),
            ).rowcount

    def forget(self, what: str) -> dict:
        """`forget_source` for the sources whose table is `what` ('namespace.table') or whose file is `what`."""
        path = str(Path(what).expanduser().resolve())
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT id, path, member FROM data_sources WHERE (target_table = ? OR path = ?) "
                "AND status NOT IN ('skipped', 'forgotten') ORDER BY path, member",
                (what if "." in what else ".".join(split_name(what)), path),
            ).fetchall()
        if not rows:
            raise ImportErrorForUser(f"no tracked file is imported into, or is named, {what}")
        for r in rows:
            self.forget_source(r["id"])
        return {"forgotten": [_label(dict(r)) for r in rows]}

    def _renamed_sheet(self, src, data: pa.Table, decisions: Decisions) -> str | None:
        """A sheet new in a workbook, while a sheet of it with the same columns is gone: the old sheet renamed, when
        its rows prove it. Then the new sheet takes over the old one's table, and the old source is forgotten;
        returns the note. Without proof, the sheet waits: the old sheet renamed, or a new sheet with a table of its
        own. None otherwise.

        Shared rows prove that two columns are the same, not that two sheets are: a rename is proven only when at
        least half of the rows of the smaller sheet are in both, and at least MIN_SHARED different ones. A row that
        tells nothing apart is no proof: one that a third sheet of the workbook holds too (a Shipping line on every
        branch's sheet), or an empty one. When two gone sheets are proven, it asks. The note says how many rows of
        the old sheet are not in the new one: they are no longer in the table, only in its earlier snapshot."""

        def names(schema: pa.Schema) -> list[str]:  # the sheet's own columns, not those the import adds
            added = added_columns(schema)
            return sorted(n for n in schema.names if n not in added and n != SOURCE_COLUMN)

        own = names(data.schema)

        def rows(t: pa.Table) -> Counter:
            return Counter(
                r
                for r in (tuple(x[c] for c in own) for x in t.select(own).to_pylist())
                if any(v not in (None, "") for v in r)
            )

        gone, third = [], set()
        for s in self.sources():
            if s["path"] != src["path"] or s["format"] != "xlsx" or s["id"] == src["id"]:
                continue
            if not self._exists(s["target_table"]):
                continue
            if s["status"] == "missing" and s["mode"] == "overwrite":
                old = self.iceberg.load_table(split_name(s["target_table"])).scan().to_arrow()
                if names(old.schema) == own:
                    gone.append((s, old))
            elif s["status"] == "imported" and s["target_table"] != src["target_table"]:
                other = self.iceberg.load_table(split_name(s["target_table"])).scan().to_arrow()
                if names(other.schema) == own:
                    third |= set(rows(other))
        if not gone:
            return None
        mine = rows(data)
        facts, proven = {}, []
        for s, old in gone:
            theirs = rows(old)
            telling = {r: n for r, n in (mine & theirs).items() if r not in third}
            shared = sum(telling.values())
            smaller = min(sum(mine.values()), sum(theirs.values()))
            lost = sum((theirs - mine).values())
            facts[s["member"]] = (shared, len(telling), smaller, lost, sum(theirs.values()))
            if len(telling) >= cm.MIN_SHARED and 2 * shared >= smaller:
                proven.append(s)
        choice, why = None, ""
        if len(proven) == 1:
            (s,) = proven
            shared, _, smaller, _, _ = facts[s["member"]]
            choice, why = s["member"], f"{shared} of the {smaller} rows of the smaller sheet are the same"
        else:
            asked = proven if len(proven) > 1 else [s for s, _ in gone]
            for s in asked:
                if decisions.answers.get(("sheet_renamed", s["member"])) == "same":
                    choice, why = s["member"], "as you answered"
            if choice is None:
                left = [s for s in asked if decisions.answers.get(("sheet_renamed", s["member"])) != "new"]
                if not left or not decisions.ask:
                    return None
                s = left[0]
                shared, distinct, smaller, lost, total = facts[s["member"]]
                if len(proven) > 1:
                    reason = (
                        f"the rows of {len(proven)} gone sheets ({', '.join(p['member'] for p in proven)}) are in it, "
                        "so its rows do not show which one it is"
                    )
                    why_q = "more than one gone sheet shares its rows"
                else:
                    reason = (
                        f"{shared} of the {smaller} rows of the smaller sheet are the same ({distinct} different), "
                        f"fewer than half, or fewer than {cm.MIN_SHARED} different ones, not counting rows another "
                        "sheet of the workbook holds too, so nothing shows whether it was renamed"
                    )
                    why_q = "the sheets share their columns, but not enough rows to tell"
                raise NeedsAnswer(
                    {
                        "kind": "sheet_renamed",
                        "column": s["member"],
                        "text": f"Sheet {src['member']} is new in {Path(src['path']).name}, and sheet {s['member']}, "
                        f"with the same columns, is gone: {reason}. Is {src['member']} the sheet {s['member']}, "
                        f"renamed? If it is, {lost} of the {total} rows of {s['member']} are not in "
                        f"{src['member']} and leave the table (its earlier snapshot keeps them).",
                        "examples": [s["member"], src["member"]],
                        "choices": [
                            {"id": "same", "label": f"renamed: it goes on in {s['target_table']}"},
                            {"id": "new", "label": f"a new sheet: a table of its own, {src['target_table']}"},
                        ],
                        "recommended": None,
                        "why": why_q,
                    }
                )
        s = next(s for s, _ in gone if s["member"] == choice)
        _, _, _, lost, total = facts[choice]
        with closing(self._conn()) as conn, conn:
            conn.execute("UPDATE data_sources SET target_table = ? WHERE id = ?", (s["target_table"], src["id"]))
            conn.execute(
                "UPDATE data_sources SET status = 'forgotten', error = ? WHERE id = ?",
                (f"the sheet is now called {src['member']}", s["id"]),
            )
        kept = (
            f"; {lost} of the {total} rows of {choice} are not in {src['member']}: they are no longer in the table, "
            "only in its earlier snapshot"
            if lost
            else f"; every row of {choice} is in {src['member']}"
        )
        return (
            f"sheet {choice} is now called {src['member']} ({why}): it goes on in its table {s['target_table']}{kept}"
        )

    def forget_source(self, source_id: int) -> dict:
        """Stop tracking a file. The row stays, as `forgotten`, so adding the folder again does not propose it again;
        importing the file by name brings it back. A table already imported from it is not touched."""
        src = self.source(source_id)
        with closing(self._conn()) as conn, conn:
            conn.execute("UPDATE data_sources SET status = 'forgotten', error = NULL WHERE id = ?", (source_id,))
        return self.source(source_id) | {"was": src["status"]}

    def _back_as_imported(self, s) -> bool:
        """The file holds again the content of its last import, and that import's data set is still there."""
        try:
            return file_hash(Path(s["path"])) == s["content_hash"] and self._exists(s["target_table"])
        except OSError:
            return False

    def _set_status(self, source_id: int, status: str, error: str | None = None) -> None:
        with closing(self._conn()) as conn, conn:
            conn.execute("UPDATE data_sources SET status = ?, error = ? WHERE id = ?", (status, error, source_id))


class _SchemaOnly:
    """What `_align` needs of a table: its schema."""

    def __init__(self, schema: pa.Schema):
        self._schema = schema

    def schema(self):
        return self

    def as_arrow(self) -> pa.Schema:
        return self._schema


@dataclass
class _Plan:
    """How one file of a repeated export is written: its rows to keep, the other files' rows to remove (by record
    key, or all of a replaced file) and to bring back (a copy that wins again), and the new repeat state per source."""

    key: str | None
    file: str
    keep: pa.Table
    notes: list[str]
    states: dict
    delete: dict = dc_field(default_factory=dict)
    delete_all: list = dc_field(default_factory=list)
    restore: list = dc_field(default_factory=list)
    keep_old: list = dc_field(default_factory=list)
    removes: int = 0  # rows that are not in the table any more, or not added, because they are repeats


def _repeat_state(s) -> dict:
    state = dict(s["repeats"] or {}) if not isinstance(s["repeats"], str) else json.loads(s["repeats"])
    state.setdefault("left_out", {})
    state.setdefault("replaced_by", None)
    return state


def _record_answer(raw: str | None) -> dict:
    """A stored answer about conflicting records: the choice and the records it was given for."""
    if not raw or not raw.startswith("{"):
        return {"choice": None, "records": []}
    return json.loads(raw)


def _unchecked(name: str, aligned: pa.Table, why: str) -> _Plan:
    """A file of an export whose repeats are not checked, because of an answer: appended, with a note."""
    return _Plan(
        key=None,
        file=name,
        keep=aligned,
        notes=[
            f"repeats are not checked for this export: {why}. To check them again: resink-catalog answer "
            f'"{name}" recheck'
        ],
        states={},
    )


def _show(rows: list[dict], limit: int = 3) -> list[str]:
    return [
        ", ".join(f"{c}={v}" for c, v in r.items() if c != SOURCE_COLUMN and v not in (None, ""))[:300]
        for r in rows[:limit]
    ]


def _correction_question(name: str, copy: str, original: str, mine, theirs, ignore) -> dict:
    other = original if name == copy else copy
    a, b = rp.multiset(mine, ignore), rp.multiset(theirs, ignore)
    only_mine = sum(a[k] - b.get(k, 0) for k in a if a[k] > b.get(k, 0))
    only_theirs = sum(b[k] - a.get(k, 0) for k in b if b[k] > a.get(k, 0))
    return {
        "kind": "correction",
        "column": other,
        "text": f"{copy} looks like a copy of {original}, but they differ ({only_mine} rows only in {name}, "
        f"{only_theirs} only in {other}). Does {copy} replace {original}?",
        "examples": [f"{name}: {len(mine)} rows", f"{other}: {len(theirs)} rows"],
        "choices": [
            {"id": "replace", "label": f"{copy} replaces {original}: keep only the rows of {copy}"},
            {"id": "both", "label": "they are different files: keep both"},
        ],
        "recommended": None,
        "why": "a copy can be older than the original, and keeping both counts the rows they share twice",
    }


def _first_change_question(table: str, plan: _Plan) -> dict:
    return {
        "kind": "first_change",
        "column": None,
        "text": f"{table} was built before repeated records were recognised. Importing {plan.file} would remove "
        f"{plan.removes} repeated rows from it (queries on it may count differently). Remove the repeats?",
        "examples": plan.notes[:2],
        "choices": [
            {"id": "remove", "label": "remove the repeats, from now on"},
            {"id": "keep", "label": "keep every row, as before"},
        ],
        "recommended": "remove",
        "why": "the repeats are proven to be the same records",
        "for_export": ["keep"],
    }


def _key_question(name: str, col: str, rows, shared: set) -> dict:
    both = [v for v in dict.fromkeys(r[col] for r in rows) if v in shared][:3]
    return {
        "kind": "key",
        "column": col,
        "text": f"{name} has values of {col} that the export's other files have too ({', '.join(map(str, both))}). "
        f"Does {col} identify a record (then each record is kept once), or not?",
        "examples": [str(v) for v in both],
        "choices": [
            {"id": "key", "label": f"{col} identifies a record: keep each record once"},
            {"id": "none", "label": "no: keep every row"},
        ],
        "recommended": None,
        "why": "the column's name does not say it is an id, and keeping every row counts a repeated record twice",
        "for_export": ["none"],
    }


def _same_type(a: pa.DataType, b: pa.DataType) -> bool:
    return type_name(a) == type_name(b)


def _columns_question(name, target, gone, new, tschema, fschema, tcols, fcols, contradicted, differ=None) -> dict:
    types = {("old", g): type_name(tschema.field(g).type) for g in gone} | {
        ("new", n): type_name(fschema.field(n).type) for n in new
    }
    positions = {("old", g): tcols.index(g) for g in gone} | {("new", n): fcols.index(n) for n in new}
    pairs = cm.hinted_pairs(gone, new, types, positions)
    differ = differ or {}
    lines = [
        f"{n} is {g} renamed ({', '.join(why)})"
        + (f"; but they differ on a shared record: {differ[(g, n)]}" if (g, n) in differ else "")
        for g, n, why in pairs
    ]
    text = (
        f"{name} has columns that {target} does not have ({', '.join(new)})"
        + (f", and lacks some it has ({', '.join(gone)}). " if gone else ". ")
        + (f"A remembered rename does not hold here: {'; '.join(contradicted)}. " if contradicted else "")
        + "Nothing in the records it shares with the table proves a rename. Which is it?"
    )
    choices = []
    if pairs:
        choices.append({"id": "rename", "label": "renamed: " + "; ".join(f"{n} is {g}" for g, n, _ in pairs)})
    choices += [
        {
            "id": "different",
            "label": f"different columns: add {', '.join(new)} to the table"
            + (f", and leave {', '.join(gone)} empty in this file's rows" if gone else ""),
        },
        {"id": "own_table", "label": f"a table of its own: do not add {name} to {target}"},
    ]
    return {
        "kind": "columns",
        "column": None,
        "text": text,
        "examples": lines[:3] or [f"{name}: {', '.join(fcols)}"],
        "choices": choices,
        "recommended": None,
        "why": "the same type, a similar name or the same position are hints, not proof; a rename is proven only "
        "by shared records with equal values",
        "pairs": [[g, n] for g, n, _ in pairs],
        "new": list(new),
    }


def _column_words(cols: list[str]) -> str:
    """`the column amount_usd`, `the columns a, b`."""
    return f"the column {cols[0]}" if len(cols) == 1 else f"the columns {', '.join(cols)}"


def _missing_key_question(name, target, key_gone, gone) -> dict:
    return {
        "kind": "columns",
        "column": None,
        "text": f"{name} lacks {', '.join(key_gone)}, which {target} uses to tell its records or days apart, so "
        "repeats cannot be checked for this file. Import it with those columns empty?",
        "examples": [f"not in {name}: {', '.join(gone)}"],
        "choices": [
            {"id": "empty", "label": "import it, with those columns empty"},
            {"id": "own_table", "label": f"a table of its own: do not add {name} to {target}"},
        ],
        "recommended": None,
        "why": "without the column the file's rows cannot be compared with the table's",
    }


def _day_column(schema: pa.Schema) -> str | None:
    """The date column that tells which days a file covers (a bank statement's booking date)."""
    dates = [f.name for f in schema if pa.types.is_date(f.type)]
    named = [c for c in dates if re.search(r"book|date|day", c, re.IGNORECASE)]
    return (named or dates or [None])[0]


HALFWAY = "an older file ends on this day, and all its rows of the day are in this later one"


def _halfway(day: str, copies: dict, last_day: dict, years: dict | None = None) -> str | None:
    """The newer file, when an older one was exported partway through a day: the day is the older file's last, the
    file names state periods that show which file is newer, the older file has rows on that day, and every one of
    them (with its count) is in the newer file. So the newer copy is kept and no row is lost. Otherwise None."""
    periods = {f: rp.period(f, (years or {}).get(f)) for f in copies}
    if not all(periods.values()):
        return None
    newest = max(copies, key=lambda f: periods[f])
    newer = rp.multiset(copies[newest], {SOURCE_COLUMN})
    for f, rows in copies.items():
        if f == newest:
            continue
        if periods[f] >= periods[newest] or last_day.get(f) != day or not rows:
            return None
        if any(n > newer.get(r, 0) for r, n in rp.multiset(rows, {SOURCE_COLUMN}).items()):
            return None
    return newest


def _repeat_question(name: str, key: str, conflicts, by_day: bool = False, accounts: bool = False) -> dict:
    k, copies, why = conflicts[0]
    examples = [f"{f}: " + (" | ".join(_show(rows)) or "no rows") for f, rows in sorted(copies.items())][:3]
    n = len(conflicts)
    what = (
        (
            f"1 day that {name} and other files of this export both cover has"
            if n == 1
            else f"{n} days that {name} and other files of this export both cover have"
        )
        + " different rows"
        if by_day
        else (f"1 record of {name} is" if n == 1 else f"{n} records of {name} are")
        + " also in other files of this export, and the copies differ"
    )
    if why != "the copies differ":  # say why only when it adds something
        what += f" ({why})"
    choices = [
        {"id": "mine", "label": f"the rows in {name}" if by_day else f"the copy in {name}"},
        {"id": "theirs", "label": "the copy already in the table"},
        {
            "id": "both",
            "label": "keep the rows of every file, for these days only"
            if by_day
            else "they are different records: keep both",
        },
    ]
    return {
        "kind": "repeat",
        "column": key,
        "text": f"{what}; " + ("" if n == 1 else "first: ") + f"{key} {k}. Which copy is right?",
        "examples": examples,
        "choices": choices,
        "recommended": None,
        "why": "nothing shows which copy is right, and keeping both counts a record twice when the copies are "
        "versions of it",
        "records": [str(c[0]) for c in conflicts],
    } | (
        {
            "choices": [
                *choices,
                {"id": "accounts", "label": "these are different accounts: keep every row, from now on"},
            ],
            "for_export": ["accounts"],
        }
        if accounts
        else {}
    )


def _records(n: int) -> str:
    return "1 record" if n == 1 else f"{n} records"


def _lost_question(name: str, key: str, lost: list) -> dict:
    shown = ", ".join(str(k) for k in lost[:4])
    return {
        "kind": "lost",
        "column": key,
        "text": f"{_records(len(lost))} ({key} {shown}) {'is' if len(lost) == 1 else 'are'} no longer in {name}. "
        "Their other copies are in files that "
        "are gone, so they would disappear from the table. Remove them?",
        "examples": [str(k) for k in lost[:3]],
        "choices": [
            {"id": "remove", "label": "remove them"},
            {"id": "keep", "label": "keep them as they are in the table"},
        ],
        "recommended": "keep",
        "why": "they cannot be read again",
    }


# The import's notes that say a column's unit: one currency from the cell format (Excel), a currency sign removed
# from the text (CSV), or percentages stored as fractions (Excel).
UNIT_NOTE = re.compile(
    r"column (?P<col>.+?): (?:amounts in (?P<cell>[^,]+?), from the cell format$"
    r"|read as numbers \((?:[^)]*; )?the currency (?P<csv>\S+) removed[;)]"
    r"|(?P<pct>percentages), stored as fractions)"
)


def _unit_text(given: list[str | None]) -> str | None:
    """What the files say a column's unit is, one entry per file (None: not stated): "$" when all agree,
    "$ in 2 of 3 files; not stated in the others", or "$ in 2 files, € in 1" when they name different units."""
    stated = Counter(u for u in given if u)
    if not stated:
        return None
    missing = len(given) - sum(stated.values())
    if len(stated) == 1:
        [(unit, n)] = stated.items()
        return unit if not missing else f"{unit} in {n} of {len(given)} files; not stated in the others"
    parts = [
        f"{u} in {n} file{'s' if n > 1 else ''}" if i == 0 else f"{u} in {n}"
        for i, (u, n) in enumerate(stated.most_common())
    ]
    return ", ".join(parts) + (f"; not stated in {missing}" if missing else "")


def _version_files(snapshot) -> dict:
    """The file(s) whose import wrote this version, when the import recorded them (older versions have none)."""
    props = snapshot.summary.additional_properties if snapshot.summary else {}
    try:
        files = json.loads(props[FILES_PROPERTY])
    except (KeyError, ValueError):
        return {}
    return {"files": files} if isinstance(files, list) else {}


def _not_complete(found: list[dict]) -> dict | None:
    """`not_complete` of these missing files: one sentence, the first files, how many more."""
    if not found:
        return None
    first, more = found[0], len(found) - 1
    sentence = f"Not complete: {first['file']} {first['reason']}, so its rows are not in {first['table']}"
    sentence += f", and {more} more." if more else "."
    shown = found[:NOT_COMPLETE_FILES]
    return {"sentence": sentence, "files": shown, "more": len(found) - len(shown)}


def _source_dict(row) -> dict:
    d = dict(row)
    d["column_types"] = json.loads(d["column_types"]) if d.get("column_types") else {}
    for k in ("question", "date_basis", "repeats"):
        if k in d:
            d[k] = json.loads(d[k]) if d[k] else None
    return d


def _about(doc: str | None) -> str | None:
    """A column's description in plain words, without the marker that tells the import its own columns."""
    return (
        re.sub(r"\s*Added by the import, from the column: .*$", " (added by the import)", doc, flags=re.DOTALL)
        if doc
        else None
    )


def _union(table, schema: pa.Schema) -> None:
    """Add the columns the table does not have yet; a column the import added goes beside its column, as in a table
    made from the file."""
    have = table.schema().as_arrow().names
    with table.update_schema() as update:
        update.union_by_name(schema)
        for added, col in added_columns(schema).items():
            if added not in have and col in schema.names:
                update.move_after(added, col)


def _same_arrow_type(a: pa.DataType, b: pa.DataType) -> bool:
    """The same type for the table (a time zone's name aside: every moment is stored in UTC)."""
    if pa.types.is_timestamp(a) and pa.types.is_timestamp(b):
        return bool(a.tz) == bool(b.tz)
    if pa.types.is_string(a) or pa.types.is_large_string(a):
        return pa.types.is_string(b) or pa.types.is_large_string(b)
    return a == b


MAX_PRECISION = 38  # Iceberg's largest decimal


def _digits(col) -> tuple[int, int]:
    """The most digits before and after the point among a column's values (integers or decimals)."""
    whole = frac = 0
    for v in col.to_pylist():
        if v is None:
            continue
        sign, digits, exp = decimal.Decimal(v).as_tuple()
        frac = max(frac, -exp if exp < 0 else 0)
        whole = max(whole, len(digits) + exp if exp < 0 else len(digits) + exp)
    return whole, frac


def _exact_type(old: pa.DataType, new: pa.DataType, have, coming) -> pa.DataType | None:
    """The type that keeps every value of the table (`have`) and of the file (`coming`) exactly, when the table's
    type must change for the file: integers and decimals become a decimal with enough digits before and after the
    point (at most 38 in all). A date column becomes a timestamp when times come (each date is exactly its midnight),
    and dates go into a timestamp column as their midnight, so the order the files come in does not matter. None when
    no such type exists (text and numbers, times of day and dates)."""
    if _plain_timestamp(old) and pa.types.is_date(new):
        return old
    if pa.types.is_date(old) and _plain_timestamp(new):
        return new
    numeric = (pa.types.is_integer, pa.types.is_decimal)
    if not any(k(old) for k in numeric) or not any(k(new) for k in numeric):
        return None
    if pa.types.is_integer(old) and pa.types.is_integer(new):
        return old if old.bit_width >= new.bit_width else new
    w1, f1 = _digits(have)
    w2, f2 = _digits(coming)
    scale = max(f1, f2, old.scale if pa.types.is_decimal(old) else 0, new.scale if pa.types.is_decimal(new) else 0)
    whole = max(w1, w2)
    same_scale = pa.types.is_decimal(old) and old.scale == scale
    precision = max(whole + scale, 18 if scale else 0, old.precision if same_scale else 0)
    if precision > MAX_PRECISION:
        return None
    if pa.types.is_decimal(old) and scale == old.scale and precision <= old.precision:
        return old
    return pa.decimal128(precision, scale)


def _ever_valued(table, col: str) -> bool:
    """Whether a column of a table held a value in any version: a data file of any snapshot counts more values than
    nulls for it (Iceberg keeps both counts per file)."""
    fid = table.schema().find_field(col).field_id
    if not any(s.summary and int(s.summary.get("added-data-files", 0) or 0) for s in table.snapshots()):
        return False  # only files without rows so far (Iceberg cannot list data files that are not there)
    files = table.inspect.all_data_files()
    for values, nulls in zip(
        files.column("value_counts").to_pylist(), files.column("null_value_counts").to_pylist(), strict=True
    ):
        v, n = dict(values or []), dict(nulls or [])
        if v.get(fid, 0) > n.get(fid, 0):
            return True
    return False


def _is_text(t: pa.DataType) -> bool:
    return pa.types.is_string(t) or pa.types.is_large_string(t)


TYPE_AS_WORDS = (
    (pa.types.is_decimal, "an amount"),
    (pa.types.is_integer, "a whole number"),
    (pa.types.is_floating, "a number"),
    (pa.types.is_date, "a date"),
    (pa.types.is_timestamp, "a date and time"),
    (pa.types.is_boolean, "yes or no"),
)


def _fits(value: str, t: pa.DataType) -> bool:
    try:
        cast = pa.array([value.strip()]).cast(t)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError, ValueError):
        return False
    return cast.null_count == 0


def _misfit(src, col: str, values, t: pa.DataType, target: str) -> str:
    """The plain sentence for a file whose column holds a value the data set's type cannot take: the first such
    value and where it is (the line of a CSV file, otherwise its row among the data)."""
    name = _source_name(src)
    what = next((w for test, w in TYPE_AS_WORDS if test(t)), type_name(t))
    for i, v in enumerate(values.to_pylist()):
        if v is not None and not _fits(v, t):
            where = _csv_line(Path(src["path"]), col, v) if src["format"] == "csv" else None
            at = f"line {where}" if where else f"row {i + 1} of its data"
            return (
                f'{name}, {at}: "{v}" is not {what} ({col}). {target} is kept as it was. '
                "Correct the file and import again."
            )
    return f"{name}: column {col} does not fit {target}, which is kept as it was. Correct the file and import again."


def _csv_line(path: Path, col: str, value: str) -> int | None:
    """The line of a CSV file where the column `col` holds `value` first (None when it cannot be told)."""
    import csv

    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except (OSError, csv.Error):
        dialect = csv.excel
    reader = csv.reader(text.splitlines(), dialect)
    idx = None
    for row in reader:
        cells = [c.strip() for c in row]
        if idx is None:
            if col in cells:
                idx = cells.index(col)
            continue
        if idx < len(cells) and cells[idx] == value.strip():
            return reader.line_num
    return None


def _plain_timestamp(t: pa.DataType) -> bool:
    return pa.types.is_timestamp(t) and t.tz is None


def _cast_exact(col, t: pa.DataType):
    """`col` as type `t`, every value exactly (Arrow refuses integers to a decimal whose precision is below 19 plus
    the scale, whatever the values; these were checked to fit, and a value that does not fit raises here)."""
    if pa.types.is_decimal(t) and pa.types.is_integer(col.type):
        return pa.array([None if v is None else decimal.Decimal(v) for v in col.to_pylist()], t)
    return col.cast(t)


def _wider_precision(old: pa.DataType, new: pa.DataType) -> bool:
    """A change Iceberg makes in place and the cloud accepts: a larger precision, the same scale (or int to long)."""
    if pa.types.is_decimal(old) and pa.types.is_decimal(new):
        return old.scale == new.scale and new.precision >= old.precision
    return pa.types.is_integer(old) and pa.types.is_integer(new) and new.bit_width >= old.bit_width


def _iceberg_type(t: pa.DataType):
    from pyiceberg.io.pyarrow import pyarrow_to_schema

    return pyarrow_to_schema(pa.schema([pa.field("x", t, metadata={b"PARQUET:field_id": b"1"})])).fields[0].field_type


def _type_text(t: pa.DataType) -> str:
    return f"decimal({t.precision},{t.scale})" if pa.types.is_decimal(t) else type_name(t)


def _type_question(name: str, target: str, needs: list) -> dict:
    what = "; ".join(f"column {c} as {_type_text(n)} instead of {_type_text(o)}" for c, o, n in needs)
    return {
        "kind": "type_change",
        "column": needs[0][0],
        "text": f"{name} needs {what}, to keep every value exactly. {target} was sent to the cloud, which refuses "
        "that change (only more digits in all, with the same digits after the point, are accepted). Which is it?",
        "examples": [f"{c}: {_type_text(o)} in {target}, {_type_text(n)} needed" for c, o, n in needs][:3],
        "choices": [
            {"id": "own_table", "label": f"a table of its own: do not add {name} to {target}"},
            {
                "id": "local_only",
                "label": f"keep {target} on this computer only from now on: its copy in the cloud stays as it was "
                "when last sent and is no longer updated, and sending it again is refused. To send it later, send it "
                "under a new name: a new copy in the cloud",
            },
        ],
        "recommended": None,
        "why": "values are never rounded, and a change the cloud refuses would only fail the next time it is sent",
    }


def _approximate_question(name: str, target: str, approx: list, data: pa.Table) -> dict:
    """A file whose column could only be read as an approximate number (a double: more than 38 digits, or a number
    the reader could not take as written) for a column that holds exact amounts in the table. Its values are never
    rounded into the table, so the file waits; its own table keeps them as they were read."""
    what = "; ".join(f"column {c} is {_type_text(t)} in {target}" for c, t in approx)
    examples = []
    for c, _ in approx[:3]:
        v = next((x for x in data.column(c).to_pylist() if x is not None), None)
        examples.append(f"{c}: {v!r} in {name}")
    return {
        "kind": "type_change",
        "column": approx[0][0],
        "text": f"{what}, where every amount is exact, but {name} has values that no decimal of at most 38 digits, "
        "with the table's digits after the point, holds exactly, so they were read as approximate numbers. They are "
        "never rounded into the table. Which is it?",
        "examples": examples,
        "choices": [
            {
                "id": "own_table",
                "label": f"a table of its own: do not add {name} to {target}; there the column is an approximate "
                "number (a double), as read",
            },
        ],
        "recommended": None,
        "why": "an approximate number in an exact column would change its values, and the app never rounds amounts",
    }


def _empty_as_table(data: pa.Table, schema: pa.Schema) -> pa.Table:
    """A column with no value in this file (read as text) takes the table's type: there is nothing to convert, and
    the table's type cannot change (`Cancelled at` of a month without a cancelled order)."""
    for i, f in enumerate(data.schema):
        if f.name in schema.names and data.num_rows and data.column(i).null_count == data.num_rows:
            t = schema.field(f.name)
            if t.type != f.type:
                data = data.set_column(
                    i, pa.field(f.name, t.type, metadata=f.metadata), pa.nulls(data.num_rows, t.type)
                )
    return data


def _split_added(read: pa.Table) -> tuple[pa.Table, dict]:
    """The file without the columns its reading added, and {column: (added field, values)}."""
    added = added_columns(read.schema)
    moments = {col: (read.schema.field(name), read.column(name)) for name, col in added.items()}
    return read.drop_columns(list(added)), moments


def _with_offsets(walls: pa.ChunkedArray, utc: pa.ChunkedArray) -> pa.Array:
    """`2026-10-01 23:30:00-04:00`: the clock as written and its offset, as text."""
    out = []
    for w, u in zip(walls.to_pylist(), utc.to_pylist(), strict=True):
        if w is None:
            out.append(None)
            continue
        minutes = int((w - u.replace(tzinfo=None)).total_seconds() // 60)
        sign = "-" if minutes < 0 else "+"
        out.append(f"{w.isoformat(sep=' ')}{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}")
    return pa.array(out, pa.string())


def _align(data: pa.Table, table) -> pa.Table:
    """Cast incoming columns to the existing table's types and add missing columns as nulls. Columns the table does
    not have yet (new in this file) are kept at the end: the write adds them."""
    target = table.schema().as_arrow()
    columns, fields = [], list(target)
    for field in target:
        if field.name in data.schema.names:
            columns.append(data.column(field.name).cast(field.type))
        else:
            columns.append(pa.nulls(data.num_rows, field.type))
    for f in data.schema:
        if f.name not in target.names:
            columns.append(data.column(f.name))
            fields.append(f.with_nullable(True))
    return pa.table(columns, schema=pa.schema(fields))


def database_namespace(root: Path, file: Path) -> str:
    """One namespace per database: a file in a subfolder of the added folder belongs to the database named like that
    subfolder, a file directly in the folder to the database named like the folder. A SQLite file is a database
    itself, named after the file (`sqlite_namespace`)."""
    parts = file.relative_to(root).parts
    return slug(parts[0] if len(parts) > 1 else root.name, "imported")


def _database_dir(root: Path, file: Path) -> Path:
    parts = file.relative_to(root).parts
    return root / parts[0] if len(parts) > 1 else root


def sqlite_namespace(file: Path) -> str:
    return slug(file.stem, "imported")


@dataclass
class _Unit:
    """Something add-folder found: a CSV or Parquet file, one table of a SQLite file, or a file it skips."""

    path: Path
    member: str = ""
    format: str = ""
    skip: str | None = None  # why it is not imported


def _workbook_units(p: Path) -> list[_Unit]:
    """The sheets of a workbook, as units: one per sheet, or one per Excel Table on a sheet with several. A sheet
    that holds one Excel Table and nothing else of substance stays the sheet: the data set keeps its identity when
    someone presses Format as Table. Sheets that are not imported say why."""
    from .xlsx_scan import scan, sheet_members

    try:
        book = scan(p)
    except ReadError as e:
        return [_Unit(p, "", "xlsx", str(e))]
    units = [_Unit(p, member, "xlsx", skip) for member, skip in sheet_members(book)]
    return units or [_Unit(p, "", "xlsx", "the workbook has no sheets")]


def _sheet_names(p: Path) -> set[str] | None:
    """The members of a workbook now (None when it cannot be read: its hash then says it changed)."""
    from .xlsx_scan import scan, sheet_members

    try:
        return {m for m, _ in sheet_members(scan(p))}
    except ReadError:
        return None


def _view_reason(o) -> str:
    what = "a virtual table" if o.kind == "virtual" else "a view"
    sql = " ".join((o.sql or "").split())
    return f"{what}: the catalog has tables, not views, so it is not imported" + (
        f". Its definition: {sql[:300]}{'…' if len(sql) > 300 else ''}" if sql else ""
    )


def _files(root: Path) -> list[Path]:
    """The files under `root`, hidden ones left out. A document a Mac stores as a folder (`Book.numbers/`) is one
    file: it is listed, and nothing inside it is."""
    out: list[Path] = []
    for folder, dirs, names in os.walk(root):
        here = Path(folder)
        for d in [d for d in dirs if Path(d).suffix.lower() in PACKAGE_SUFFIXES]:
            dirs.remove(d)
            out.append(here / d)
        out.extend(p for p in (here / n for n in names) if p.is_file())
    return sorted(p for p in out if not p.name.startswith("."))


def _discover(root: Path, home: Path | None = None) -> tuple[list[_Unit], dict[str, int]]:
    """The units add-folder works on, and a count of the files that are not data files at all, by extension. The
    catalog's own data directory (`home`) is never read as data: its files are the catalog."""
    units: list[_Unit] = []
    ignored: dict[str, int] = defaultdict(int)
    for p in _files(root):
        if home is not None and home in p.parents:
            ignored["(the catalog's own data)"] += 1
            continue
        fmt = None if p.is_dir() else detect_format(p)
        if fmt in ("csv", "parquet"):
            units.append(_Unit(p, "", fmt))
        elif fmt == "sqlite":
            try:
                objects = list_objects(p)
            except ReadError as e:
                units.append(_Unit(p, "", "sqlite", f"{e}"))
                continue
            for o in objects:
                units.append(_Unit(p, o.name, "sqlite", None if o.kind == "table" else _view_reason(o)))
            if not objects:
                units.append(_Unit(p, "", "sqlite", "the database has no tables"))
        elif fmt == "xlsx":
            units.extend(_workbook_units(p))
        elif p.name.startswith("~$") and p.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
            ignored["(Excel lock files: the workbook is open in Excel)"] += 1
        elif (reason := skip_reason(p)) is not None:
            units.append(_Unit(p, "", p.suffix.lower().lstrip(".") or "file", reason))
        else:
            ignored[p.suffix.lower() or "(no extension)"] += 1
    return units, dict(ignored)


def _plan(
    units: list[_Unit], root: Path, taken: dict[str, str] | None = None, folders: dict[Path, str] | None = None
) -> dict[tuple[Path, str], dict]:
    """Choose target tables, in one namespace per database (`database_namespace`, `sqlite_namespace`). CSV or Parquet
    files whose names differ only by digits or dates and whose columns match are exports of one source: they share
    one table and are appended one file at a time. Two unrelated sources that want the same table name are never
    renamed behind the user's back: all of them get the status `clash`, say who else wants the name, and wait for the
    user to choose a table name. Skipped units keep their reason."""
    from .readers import csv_columns  # local import keeps `import resink_catalog` light

    plans: dict[tuple[Path, str], dict] = {}
    files = [u.path for u in units if u.format in ("csv", "parquet") and u.skip is None]
    sheets = [u for u in units if u.format == "xlsx" and u.skip is None]
    heads: dict[Path, list[str] | None] = {}
    # a workbook with one sheet of data, named like the CSV files of an export, may be a month of that export
    csv_keys = {(f.parent, _group_key(f)) for f in files}
    one_sheet = _one_sheet(sheets)
    book_of = {p: m for p, m in one_sheet.items() if (p.parent, _group_key(p)) in csv_keys}
    if book_of:
        from .xlsx_read import sheet_columns

        for p, m in book_of.items():
            heads[p] = sheet_columns(p, [m])[m]
        files += list(book_of)
    for f in files:
        if f in book_of:
            continue
        try:
            if detect_format(f) == "csv":
                heads[f] = csv_columns(f)
            else:
                import pyarrow.parquet as pq

                heads[f] = pq.read_schema(f).names
        except Exception:
            heads[f] = None  # reported when imported
    by_name: dict[tuple, list[Path]] = defaultdict(list)
    for f in files:
        by_name[(f.parent, _group_key(f))].append(f)
    groups: dict[tuple, list[Path]] = {}
    for (parent, key), members in by_name.items():
        for i, (cols, cluster) in enumerate(_clusters(members, heads)):
            groups[(parent, key, i, cols)] = cluster
    # members, table, mode, status, error, member name
    wanted: list[tuple[list[tuple[Path, str]], str, str, str, str | None]] = []
    joined: set[Path] = set()  # workbooks that went into a CSV export
    for (_, key, _i, cols), members in list(groups.items()):
        books = [f for f in members if f in book_of]
        if books and (len(books) == len(members) or "#" not in key):  # no CSV file joins them: they are sheets
            members = [f for f in members if f not in book_of]
            if not members:
                continue
        else:
            joined.update(books)
        ns = (folders or {}).get(_database_dir(root, members[0])) or database_namespace(root, members[0])
        if not cols:
            for f in members:
                wanted.append(
                    (
                        [(f, "")],
                        f"{ns}.{slug(f.stem)}",
                        "overwrite",
                        "error",
                        "file could not be read; fix it and run scan",
                    )
                )
        elif len(members) > 1 and "#" in key:
            wanted.append(
                (
                    [(m, book_of.get(m, "")) for m in members],
                    f"{ns}.{slug(key.replace('#', ''))}",
                    "append",
                    "proposed",
                    None,
                )
            )
        else:
            for f in members:
                wanted.append(([(f, "")], f"{ns}.{slug(f.stem)}", "overwrite", "proposed", None))
    for u in units:
        if u.format == "sqlite" and u.skip is None:
            wanted.append(
                ([(u.path, u.member)], f"{sqlite_namespace(u.path)}.{slug(u.member)}", "overwrite", "proposed", None)
            )
    wanted.extend(_book_exports([u for u in sheets if u.path not in joined]))
    by_table: dict[str, list[list[tuple[Path, str]]]] = defaultdict(list)
    for members, table, *_ in wanted:
        by_table[table].append(members)
    for members, table, mode, status, error in wanted:
        rivals = [m[0][0] for m in by_table[table] if m is not members]
        owner = (taken or {}).get(table)
        if owner == str(members[0][0]) and len(members) == 1 and members[0][1] and mode == "overwrite":
            # the workbook's table is another sheet's of it (a sheet renamed, or a second one added): this sheet is
            # proposed under its own name, and the import decides whether it goes on in that table (`_renamed_sheet`)
            path, member = members[0]
            table = f"{sqlite_namespace(path)}.{slug(member)}"
            rivals, owner = [m[0][0] for m in by_table[table] if m is not members], (taken or {}).get(table)
        if rivals or owner:
            others = [str(r) for r in rivals] + ([owner] if owner else [])
            status = "clash"
            error = (
                f"the table name {table} is wanted by more than one file ({'; '.join(others)}). "
                f"Choose a table name for this file: resink-catalog import <file> --table {table}_<name>, "
                "or set the table name in the Folders view"
            )
        for path, member in members:
            fmt = detect_format(path)
            plans[(path, member)] = {"format": fmt, "table": table, "mode": mode, "status": status, "error": error}
    for u in units:
        if u.skip is not None:
            if u.format in ("sqlite", "xlsx") and u.member:
                table = f"{sqlite_namespace(u.path)}.{slug(u.member)}"
            else:
                table = ""
            plans[(u.path, u.member)] = {
                "format": u.format,
                "table": table,
                "mode": "overwrite",
                "status": "skipped",
                "error": u.skip,
            }
    return plans


def _one_sheet(units: list[_Unit]) -> dict[Path, str]:
    """{workbook: its sheet} for the workbooks with one sheet of data (the others may be covers, hidden, empty)."""
    members: dict[Path, list[str]] = defaultdict(list)
    for u in units:
        members[u.path].append(u.member)
    return {p: ms[0] for p, ms in members.items() if len(ms) == 1}


def _book_exports(units: list[_Unit]) -> list[tuple]:
    """The sheets of the workbooks as sources. Workbooks in one folder whose names differ only by a period
    (`sales_2026-08.xlsx`, `sales_2026-09.xlsx`) are an export, as CSV files are: their sheets match by name, or by
    period when a sheet is named by its month (`Aug 2026` in one, `Sep 2026` in the next), then by columns
    (`_clusters`), and each matching sheet is appended to one table. The table of a workbook with one sheet of data
    is named after the file (`sales.sales`), not after the sheet; with several, after the sheet (`sales.orders`).
    Other workbooks: `_sheet_exports`, one at a time."""
    from .xlsx_read import sheet_columns

    books: dict[Path, list[str]] = defaultdict(list)
    for u in units:
        books[u.path].append(u.member)
    by_pattern: dict[tuple, list[Path]] = defaultdict(list)
    for p in books:
        by_pattern[(p.parent, _group_key(p))].append(p)
    out: list[tuple] = []
    for (_parent, key), paths in by_pattern.items():
        if len(paths) < 2 or "#" not in key:
            for p in paths:
                out.extend(_sheet_exports(p, books[p]))
            continue
        ns = slug(key.replace("#", " "), sqlite_namespace(paths[0]))
        one = all(len(books[p]) == 1 for p in paths)
        by_sheet: dict[str, list[tuple[Path, str]]] = defaultdict(list)
        for p in sorted(paths):
            for m in books[p]:
                by_sheet["" if one else _sheet_key(m)].append((p, m))
        for skey, items in by_sheet.items():
            heads: dict[tuple[Path, str], list[str] | None] = {}
            for p in sorted({p for p, _ in items}):
                cols = sheet_columns(p, [m for q, m in items if q == p])
                heads.update({(p, m): c for m, c in cols.items()})
            for cols, cluster in _clusters(items, heads):
                if not cols or len(cluster) < 2:
                    for p, m in cluster:
                        name = slug(p.stem) if len(books[p]) == 1 else slug(m)
                        out.append(([(p, m)], f"{sqlite_namespace(p)}.{name}", "overwrite", "proposed", None))
                else:
                    table = ns if one or "#" in skey else slug(cluster[0][1])
                    out.append((cluster, f"{ns}.{table}", "append", "proposed", None))
    return out


def _named_by_period(member: str) -> bool:
    """A sheet named by a period (`Aug 2026`, `2026-10`, `Oct`, `Q3`), not merely with digits (`Sheet1`)."""
    stem = rp.base_stem(member)
    return bool(rp.NAMED_PERIOD.search(stem) or rp.PERIOD.search(stem) or rp.PERIOD_WORD.search(stem))


def _sheet_exports(path: Path, members: list[str]) -> list[tuple]:
    """The sheets of one workbook as sources: one table each, named after the sheet, or after the workbook when it
    has one sheet of data (`sales_2026.sales_2026`, not `sheet1`); a lone sheet named by its period (`Oct`) is the
    first sheet of an export, appended to the table the export's sheets will share. Sheets whose names differ only
    by a period (`Aug 2026`, `Sep 2026`) and whose columns match share one table, by the rule for the files of an
    export (`_clusters`), and each sheet is appended to it."""
    from .xlsx_read import sheet_columns

    ns = sqlite_namespace(path)
    if len(members) == 1:
        (m,) = members
        if _named_by_period(m):  # `Oct`: the first sheet of an export, so the next month's sheet goes on in its table
            rest = _sheet_key(m).replace("#", " ").strip()
            return [([(path, m)], f"{ns}.{slug(rest) if rest else slug(path.stem)}", "append", "proposed", None)]
        return [([(path, m)], f"{ns}.{slug(path.stem)}", "overwrite", "proposed", None)]
    out: list[tuple] = []
    by_key: dict[str, list[str]] = defaultdict(list)
    for m in members:
        by_key[_sheet_key(m)].append(m)
    for key, group in by_key.items():
        if len(group) < 2 or "#" not in key:
            out.extend(([(path, m)], f"{ns}.{slug(m)}", "overwrite", "proposed", None) for m in group)
            continue
        heads = sheet_columns(path, group)
        for cols, cluster in _clusters(group, heads):
            if not cols or len(cluster) < 2:
                out.extend(([(path, m)], f"{ns}.{slug(m)}", "overwrite", "proposed", None) for m in cluster)
            else:
                rest = key.replace("#", " ").strip()  # sheets named by their period alone: the workbook's name
                table = slug(rest) if rest else slug(path.stem)
                out.append(([(path, m) for m in cluster], f"{ns}.{table}", "append", "proposed", None))
    return out


def _clusters(members: list, heads: dict) -> list[tuple[tuple, list]]:
    """Files of one name pattern, as exports: the columns most files have (the oldest file's on a tie) are the
    export's, and every file with at least half of them joins it, also when some of its columns differ (they are
    matched when it is imported). The others form exports of their own the same way. An unreadable file is alone."""
    out = [((), [f]) for f in members if not heads[f]]
    left = sorted(f for f in members if heads[f])
    while left:
        counts: dict[tuple, int] = defaultdict(int)
        for f in left:
            counts[tuple(heads[f])] += 1
        ref = max(counts, key=lambda c: counts[c])  # ties: the first, i.e. the oldest name
        cluster = [f for f in left if cm.joins(list(ref), heads[f])]
        out.append((ref, cluster))
        left = [f for f in left if f not in cluster]
    return out


def _join_text(apart: list[dict], export_files: list[dict], export: str) -> str:
    """The join question in plain words: 'sales_2026-08.xlsx is a data set of its own, and sales_2026-09.xlsx looks
    like its next month. Put them together in one data set?'"""
    names = [_source_name(s) for s in apart]
    files = sorted(_source_name(s) for s in export_files)
    first = names[0]
    mine = rp.period(first)
    later = sorted((p, f) for f in files if (p := rp.period(f)) is not None and mine is not None and p > mine)
    other = later[0][1] if later else files[0]
    if len(names) == 1:
        what = f"{first} is a data set of its own"
        like = (
            "looks like its next month" if later and later[0][0][:2] == _next_month(mine) else "looks like more of it"
        )
    else:
        what = f"{', '.join(names[:-1])} and {names[-1]} are data sets of their own"
        like = "looks like more of them"
    return f"{what}, and {other} {like}. Put them together in one data set ({export})?"


def _next_month(p: tuple | None) -> tuple | None:
    if p is None:
        return None
    y, m = p[0], p[1]
    return (y + 1, 1) if m == 12 else (y, m + 1)


def _label(s: dict) -> str:
    return s["path"] if not s.get("member") else f"{s['path']} ({s['member']})"


def _table_digest(table: pa.Table) -> str:
    """A digest of a table's data and schema, to tell whether a changed file changed this table."""
    h = hashlib.sha256()

    class Sink(io.RawIOBase):
        def writable(self) -> bool:
            return True

        def write(self, b) -> int:
            h.update(bytes(b))
            return len(b)

    sink = pa.PythonFile(Sink(), mode="w")
    with pa.ipc.new_stream(sink, table.schema) as w:
        w.write_table(table)
    return h.hexdigest()
