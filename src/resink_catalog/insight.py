"""What the web UI's overview, data profile, version comparison and saved queries need."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import pyarrow as pa

from .cloud.invitation import invited_address
from .query import column_types, json_value
from .readers import file_hash
from .store import split_name
from .versions import step_words, steps

if TYPE_CHECKING:
    from .catalog import Catalog

PROFILE_SAMPLE_ROWS = 200_000  # a profile reads at most this many rows of a table
PROFILE_SECONDS = 20  # and runs at most this long
PROFILE_MEMORY = "1GB"
_clock = time.monotonic  # the profile's deadline; tests replace these two to decide when time is up
_Timer = threading.Timer  # interrupts the query that is running when time is up
DIFF_MAX_ROWS = 1_000_000  # a row-level comparison of two snapshots reads at most this many rows of each
DIFF_SAMPLE = 20
NAME_MAX = 120


class InsightError(ValueError):
    """The request cannot be answered; the message is shown to the user."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------------------------------------------ overview


def modified_since_import(s: dict) -> bool:
    """An imported file whose content is no longer what was imported: the table does not reflect it any more. A file
    saved again with the same content is not changed; one saved within the second it was imported is (its time is
    the same to the second, so its content decides). Only a file whose time is not before the import is read; its
    hash is kept for its size and time, so it is read once."""
    if s["status"] != "imported" or not s["last_import"] or not s.get("content_hash"):
        return False
    try:
        st = os.stat(s["path"])
    except OSError:
        return False
    modified = datetime.fromtimestamp(st.st_mtime, timezone.utc).replace(microsecond=0)
    if modified < datetime.fromisoformat(s["last_import"]):
        return False
    digest = content_digest(s["path"], st)
    return digest is not None and digest != s["content_hash"]


def content_digest(path: str, st: os.stat_result | None = None) -> str | None:
    """The file's content hash, kept for its size and time: a file is read once (None: it cannot be read)."""
    try:
        st = st or os.stat(path)
    except OSError:
        return None
    key = (path, st.st_size, st.st_mtime_ns)
    with _hash_lock:
        digest = _hashes.get(key)
    if digest is None:
        try:
            digest = file_hash(Path(path))
        except OSError:
            return None
        with _hash_lock:
            _hashes[key] = digest
    return digest


_hashes: dict[tuple[str, int, int], str] = {}
_hash_lock = threading.Lock()


def annotate_sources(sources: list[dict]) -> list[dict]:
    """Each source with `changed_since_import`, so Folders can mark the file the overview points at."""
    return [{**s, "changed_since_import": modified_since_import(s)} for s in sources]


def overview(cat: Catalog) -> dict:
    """Counts, recent imports and pushes, and the problems to act on, each with where it is fixed."""
    spaces = tables = rows = size = 0
    for ns in cat.iceberg.list_namespaces():
        spaces += 1
        for ident in cat.iceberg.list_tables(ns):
            t = cat.iceberg.load_table(ident)
            snap = t.current_snapshot()
            props = snap.summary.additional_properties if snap and snap.summary else {}
            tables += 1
            rows += int(props.get("total-records", 0))
            size += int(props.get("total-files-size", 0))
    sources = cat.sources()
    recent = sorted((s for s in sources if s["last_import"]), key=lambda s: s["last_import"], reverse=True)[:8]
    from .cloud.push import push_state

    # without an invitation the cloud is off, and the first screen says nothing of it
    pushes = sorted(push_state(cat), key=lambda r: r["pushed_at"], reverse=True)[:8] if invited_address() else []
    problems: list[dict] = []

    def add(kind: str, title: str, items: list[dict], link: str) -> None:
        if items:
            problems.append({"kind": kind, "title": title, "count": len(items), "items": items[:10], "link": link})

    def src(s: dict, why: str | None = None) -> dict:
        return {
            "id": s["id"],
            "path": s["path"],
            "member": s["member"],
            "table": s["target_table"],
            "why": why or s["error"],
        }

    add("clash", "Files that want the same table name", [src(s) for s in sources if s["status"] == "clash"], "/folders")
    add("error", "Files that failed to import", [src(s) for s in sources if s["status"] == "error"], "/folders")
    add(
        "skipped",
        "Files and views that were skipped",
        [src(s) for s in sources if s["status"] == "skipped"],
        "/folders",
    )
    add(
        "dropped",
        "Tables that were dropped (their files stay)",
        [src(s) for s in sources if s["status"] == "dropped"],
        "/folders",
    )
    # Folders this computer does not have (a backup restored from another computer, an unplugged drive): one calm
    # line on Home, not a warning per file. The data sets of their files are complete.
    away = {r["id"] for r in cat.roots() if not Path(r["path"]).is_dir()}
    gone = [s for s in sources if s["status"] == "missing" and s.get("root_id") not in away]
    add("missing", "Files that are gone", [src(s) for s in gone], "/folders")
    stale = []
    for s in sources:
        if s["status"] == "changed":
            stale.append(src(s, "changed since the last scan"))
        elif modified_since_import(s):
            stale.append(src(s, "the file was modified after it was imported"))
    add("changed", "Files changed since the last import", stale, "/folders")
    return {
        "counts": {"namespaces": spaces, "tables": tables, "rows": rows, "size_bytes": size, "sources": len(sources)},
        "recent_imports": [
            {
                "table": s["target_table"],
                "path": s["path"],
                "member": s["member"],
                "rows": s["rows"],
                "at": s["last_import"],
            }
            for s in recent
        ],
        "recent_pushes": [
            {
                "table": r["table_name"],
                "workspace_id": r["workspace_id"],
                "target": r["target"],
                "snapshot_id": r["last_pushed_snapshot_id"],
                "at": r["pushed_at"],
            }
            for r in pushes
        ],
        "problems": problems,
        "folders_not_here": len(away),
    }


# ------------------------------------------------------------------------------------------------------- profile

_SKIP_MINMAX = ("binary", "list", "struct", "map", "fixed")


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def profile(cat: Catalog, name: str, sample_rows: int = PROFILE_SAMPLE_ROWS, seconds: float = PROFILE_SECONDS) -> dict:
    """Per column: null share, distinct count (approximate), min and max, and the top values of text columns. Computed
    on demand with DuckDB over the first `sample_rows` rows, within `seconds`; the answer says what it covered."""
    ns, tbl = split_name(name)
    t = cat.iceberg.load_table((ns, tbl))
    snap = t.current_snapshot()
    total = int(snap.summary["total-records"]) if snap and snap.summary else 0
    sample_rows = max(1, int(sample_rows))
    data: pa.Table = t.scan(limit=sample_rows).to_arrow()
    if data.num_rows > sample_rows:
        data = data.slice(0, sample_rows)
    con = duckdb.connect(config={"enable_external_access": False, "memory_limit": PROFILE_MEMORY, "threads": "2"})
    con.execute("SET TimeZone = 'UTC'")  # moments in UTC, as in queries
    deadline = _clock() + seconds
    # The timer interrupts a running query; an interrupt that lands between two queries is lost, so the deadline is
    # also checked before each column.
    timer = _Timer(seconds, con.interrupt)
    timer.start()
    out = {
        "table": f"{ns}.{tbl}",
        "rows_total": total,
        "rows_profiled": data.num_rows,
        "sampled": data.num_rows < total,
        "sample_limit": sample_rows,
        "seconds_limit": seconds,
        "timed_out": False,
        "columns": [],
    }
    try:
        try:
            con.register("t", data)
        except duckdb.InterruptException:  # time ran out before the first column
            out["timed_out"] = True
            return out
        n = data.num_rows
        for field in data.schema:
            if _clock() >= deadline:
                out["timed_out"] = True
                break
            c = _q(field.name)
            kind = str(field.type)
            entry: dict[str, Any] = {
                "name": field.name,
                "type": kind,
                "nulls": 0,
                "null_share": 0.0,
                "distinct": None,
                "min": None,
                "max": None,
                "top": [],
            }
            try:
                nulls, distinct = con.execute(
                    f"SELECT count(*) - count({c}), approx_count_distinct({c}) FROM t"
                ).fetchone()
                entry.update(nulls=int(nulls), null_share=(nulls / n) if n else 0.0, distinct=int(distinct))
                if not kind.startswith(_SKIP_MINMAX):
                    lo, hi = con.execute(f"SELECT min({c})::VARCHAR, max({c})::VARCHAR FROM t").fetchone()
                    entry.update(min=lo, max=hi)
                if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
                    entry["top"] = [
                        {"value": v, "count": int(k)}
                        for v, k in con.execute(
                            f"SELECT {c}, count(*) k FROM t WHERE {c} IS NOT NULL "
                            f"GROUP BY {c} ORDER BY k DESC, {c} LIMIT 5"
                        ).fetchall()
                    ]
            except duckdb.InterruptException:
                out["timed_out"] = True
                entry["unfinished"] = True
            except duckdb.Error as e:
                entry["error"] = str(e).splitlines()[0]
            out["columns"].append(entry)
            if out["timed_out"]:
                break
    finally:
        timer.cancel()
        con.close()
    return out


# ------------------------------------------------------------------------------------------ snapshots and changes


def _snapshot(t, snapshot_id: int):
    snap = t.snapshot_by_id(int(snapshot_id))
    if snap is None:
        raise InsightError(f"the table has no snapshot {snapshot_id}")
    if snap.snapshot_id in steps(t):  # the step inside a replacement is no version: it cannot be chosen
        raise InsightError(step_words(".".join(t.name()[-2:]), snapshot_id))
    return snap


def sample_at(cat: Catalog, name: str, snapshot_id: int, limit: int = 20) -> dict:
    t = cat.iceberg.load_table(split_name(name))
    _snapshot(t, snapshot_id)
    data = t.scan(snapshot_id=int(snapshot_id), limit=limit).to_arrow()
    return {
        "columns": data.column_names,
        "types": column_types(data.schema),
        "rows": [[json_value(v) for v in r.values()] for r in data.to_pylist()],
        "snapshot_id": int(snapshot_id),
    }


def _schema_changes(t, a, b) -> dict:
    sa = t.schemas().get(a.schema_id) or t.schema()
    sb = t.schemas().get(b.schema_id) or t.schema()
    fa = {f.field_id: f for f in sa.fields}
    fb = {f.field_id: f for f in sb.fields}
    return {
        "added": [{"name": f.name, "type": str(f.field_type)} for i, f in fb.items() if i not in fa],
        "dropped": [{"name": f.name, "type": str(f.field_type)} for i, f in fa.items() if i not in fb],
        "renamed": [{"from": fa[i].name, "to": f.name} for i, f in fb.items() if i in fa and fa[i].name != f.name],
        "retyped": [
            {"name": f.name, "from": str(fa[i].field_type), "to": str(f.field_type)}
            for i, f in fb.items()
            if i in fa and str(fa[i].field_type) != str(f.field_type)
        ],
    }


def diff(cat: Catalog, name: str, a_id: int, b_id: int) -> dict:
    """What changed from snapshot A to snapshot B: the schema, and rows added and deleted (rows in B and not in A, and
    the reverse, counted with multiplicity). Tables over DIFF_MAX_ROWS get the counts the snapshots recorded instead,
    and say so."""
    t = cat.iceberg.load_table(split_name(name))
    a, b = _snapshot(t, a_id), _snapshot(t, b_id)

    def total(s) -> int:
        return int(s.summary["total-records"]) if s.summary else 0

    out: dict[str, Any] = {
        "table": name,
        "from": int(a_id),
        "to": int(b_id),
        "rows_from": total(a),
        "rows_to": total(b),
        "schema": _schema_changes(t, a, b),
        "exact": False,
        "added": None,
        "deleted": None,
        "added_sample": None,
        "deleted_sample": None,
        "columns": None,
        "note": None,
    }
    if max(total(a), total(b)) > DIFF_MAX_ROWS:
        out["note"] = (
            f"The table has more than {DIFF_MAX_ROWS:,} rows, so rows are not compared one by one; "
            "the counts below are the difference in size between the two snapshots."
        )
        out["added"], out["deleted"] = max(0, total(b) - total(a)), max(0, total(a) - total(b))
        return out
    ta = t.scan(snapshot_id=int(a_id)).to_arrow()
    tb = t.scan(snapshot_id=int(b_id)).to_arrow()
    common = [n for n in tb.column_names if n in ta.column_names]
    out["columns"] = common
    out["types"] = column_types(tb.select(common).schema)  # the samples are text; the types say which are numbers
    if set(ta.column_names) != set(tb.column_names):
        out["note"] = "Rows are compared on the columns both snapshots have."
    if not common:
        out["note"] = "The two snapshots share no column name, so rows cannot be compared."
        return out
    con = duckdb.connect(config={"enable_external_access": False, "memory_limit": PROFILE_MEMORY})
    con.execute("SET TimeZone = 'UTC'")  # moments in UTC, as in queries
    try:
        cols = ", ".join(_q(c) for c in common)
        con.register("a_raw", ta.select(common))
        con.register("b_raw", tb.select(common))
        # a column whose type changed is compared as text, so the two sides can be compared at all
        casts = ", ".join(f"{_q(c)}::VARCHAR AS {_q(c)}" for c in common)
        con.execute(f"CREATE VIEW a AS SELECT {casts} FROM a_raw")
        con.execute(f"CREATE VIEW b AS SELECT {casts} FROM b_raw")
        for key, left, right in (("added", "b", "a"), ("deleted", "a", "b")):
            q = f"SELECT {cols} FROM {left} EXCEPT ALL SELECT {cols} FROM {right}"
            out[key] = int(con.execute(f"SELECT count(*) FROM ({q})").fetchone()[0])
            out[f"{key}_sample"] = [list(r) for r in con.execute(f"{q} LIMIT {DIFF_SAMPLE}").fetchall()]
        out["exact"] = True
    finally:
        con.close()
    return out


# ------------------------------------------------------------------------------------------------ saved queries


def _conn(cat: Catalog) -> sqlite3.Connection:
    conn = sqlite3.connect(cat.db_path)
    conn.row_factory = sqlite3.Row
    return conn


def list_saved(cat: Catalog) -> list[dict]:
    with closing(_conn(cat)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM saved_queries ORDER BY lower(name)")]


def get_saved(cat: Catalog, ident: int | str) -> dict:
    with closing(_conn(cat)) as conn:
        row = conn.execute(
            "SELECT * FROM saved_queries WHERE " + ("id = ?" if isinstance(ident, int) else "name = ?"), (ident,)
        ).fetchone()
    if row is None:
        raise InsightError(f"no saved query {ident!r}")
    return dict(row)


def save_query(cat: Catalog, name: str, sql: str, namespace: str = "", overwrite: bool = False) -> dict:
    """Save a query under a name. A name that exists is refused unless `overwrite`, so one is never lost by accident."""
    name, sql = name.strip(), sql.strip()
    if not name or len(name) > NAME_MAX:
        raise InsightError(f"a saved query has a name of 1 to {NAME_MAX} characters")
    if not sql:
        raise InsightError("there is no SQL to save")
    with closing(_conn(cat)) as conn, conn:
        row = conn.execute("SELECT id FROM saved_queries WHERE name = ?", (name,)).fetchone()
        if row and not overwrite:
            raise InsightError(f"a query named {name!r} exists already: choose another name, or replace it")
        if row:
            conn.execute(
                "UPDATE saved_queries SET sql = ?, namespace = ?, updated_at = ? WHERE id = ?",
                (sql, namespace, _now(), row["id"]),
            )
            ident = row["id"]
        else:
            ident = conn.execute(
                "INSERT INTO saved_queries (name, sql, namespace, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (name, sql, namespace, _now(), _now()),
            ).lastrowid
    return get_saved(cat, ident)


def delete_saved(cat: Catalog, ident: int) -> dict:
    with closing(_conn(cat)) as conn, conn:
        if conn.execute("DELETE FROM saved_queries WHERE id = ?", (ident,)).rowcount == 0:
            raise InsightError(f"no saved query {ident}")
    return {"deleted": ident}
