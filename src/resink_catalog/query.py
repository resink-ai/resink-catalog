"""Read-only SQL over the catalog's tables, run by DuckDB over Arrow data read through PyIceberg.

DuckDB's own `iceberg` extension is not used here: it has to be downloaded at first use, and the local catalog
must work offline (D10). The tables a query mentions are loaded into a throw-away in-memory DuckDB; file access
from SQL is switched off, so a query can only see catalog tables.
"""

from __future__ import annotations

import json
import re
import threading
import time
from decimal import Decimal
from typing import Any

import duckdb
import pyarrow as pa
from fastapi.encoders import jsonable_encoder
from pyiceberg.catalog import Catalog as IcebergCatalog

from .store import DEFAULT_NAMESPACE

DEFAULT_LIMIT = 1000


class QueryError(Exception):
    """The query was refused or failed; the message is shown to the user. `position`, when known, is where in the SQL
    the person sent the problem is (a 0-based character offset), so the editor can point at it."""

    def __init__(self, message: str, position: int | None = None):
        super().__init__(message)
        self.position = position


_NAMED = re.compile(r'"([^"]+)"|\'([^\']+)\'|with name (\S+) does not exist')
_NAME_KEYS = ("column_names", "function_name", "table_name", "schema_name")


def place(sent: str, ran: str, error: str) -> int | None:
    """Where in `sent` (what the person wrote) the error is. `ran` is the part of it that was parsed (after a leading
    `USE ns;`). A syntax error has DuckDB's own position; an unknown column, table or function is found by its name
    among the parsed query's parts, which keep where they were written. None when it cannot be said."""
    text = ran.strip().rstrip(";")
    base = len(sent) - len(ran) + (len(ran) - len(ran.lstrip()))
    con = duckdb.connect()
    try:
        ast = json.loads(con.execute("SELECT json_serialize_sql(?)", [text]).fetchall()[0][0])
    except duckdb.Error:
        return None
    finally:
        con.close()
    if ast.get("error"):
        try:
            at = int(ast.get("position"))
        except (TypeError, ValueError):
            return None
        return base + at if 0 <= at <= len(text) else None
    first = error.splitlines()[0] if error else ""
    names = {next(g for g in m.groups() if g).lower() for m in _NAMED.finditer(first)}
    names |= {n.rpartition(".")[2] for n in names}
    if not names:
        return None
    found: list[int] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            at = node.get("query_location")
            if isinstance(at, int) and 0 <= at < len(text):
                for key in _NAME_KEYS:
                    v = node.get(key)
                    v = v[-1] if isinstance(v, list) and v else v
                    if isinstance(v, str) and v and v.lower() in names:
                        found.append(at)
                        break
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(ast.get("statements"))
    return base + min(found) if found else None


def timeout_text(seconds: float) -> str:
    return (
        f"The query was stopped after {seconds:g} seconds, the limit for questions from AI tools. "
        "Ask for fewer rows or columns, or filter the data first."
    )


def memory_text(limit: str) -> str:
    return (
        f"The query needed more than {limit} of memory, the limit for questions from AI tools, and was stopped. "
        "Ask for fewer rows or columns, or add them up first."
    )


def check_read_only(con: duckdb.DuckDBPyConnection, sql: str) -> None:
    try:
        statements = con.extract_statements(sql)
    except duckdb.Error as e:
        raise QueryError(f"cannot parse SQL: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise QueryError("exactly one statement is allowed")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise QueryError("only read-only SELECT statements are allowed")


COMMENTS = re.compile(r"\A(?:\s+|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*", re.DOTALL)
USE_STATEMENT = re.compile(r'^\s*use\s+("(?:[^"]|"")+"|[A-Za-z_][\w$]*)\s*;', re.IGNORECASE)
RESOLVED_SCHEMA = "_resolved"  # unqualified names that were resolved to a table; the query's search path


def _split_use(sql: str, namespace: str | None) -> tuple[str, str | None]:
    """`USE ns; SELECT ...` chooses the default namespace for this query, like the `namespace` argument."""
    lead = COMMENTS.match(sql).end()  # comments (and blank space) before USE are ignored
    m = USE_STATEMENT.match(sql[lead:])
    if not m:
        return sql, namespace
    sql = sql[lead:]
    name = m.group(1)
    if name.startswith('"'):
        name = name[1:-1].replace('""', '"')
    return sql[m.end() :], name


def _table_refs(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[list[tuple[str, str]], set[str]]:
    """The tables the SELECT names as (schema, name), schema empty when unqualified, and the names of its CTEs."""
    try:
        ast = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql.strip().rstrip(";")]).fetchall()[0][0])
    except duckdb.Error as e:
        raise QueryError(f"cannot parse SQL: {str(e).splitlines()[0]}") from e
    if ast.get("error"):
        raise QueryError(f"cannot parse SQL: {ast.get('error_message', 'syntax error')}")
    refs: list[tuple[str, str]] = []

    def walk(node: Any, visible: frozenset[str]) -> None:
        """`visible` are the CTE names in scope at this node: a name written without a schema that is one of them is
        the CTE, not a table; the same name in a part of the query where no such CTE is in scope is a real table."""
        if isinstance(node, dict):
            inner = node
            if isinstance(node.get("cte_map"), dict):
                scope = visible
                for entry in node["cte_map"].get("map", []):
                    name = str(entry["key"]).lower()
                    # a CTE sees the ones before it, and itself only when it is recursive
                    recursive = "RECURSIVE_CTE" in json.dumps(entry["value"])
                    walk(entry["value"], scope | {name} if recursive else scope)
                    scope = scope | {name}
                visible = scope
                inner = {k: v for k, v in node.items() if k != "cte_map"}
            if inner.get("type") == "BASE_TABLE":
                schema, name = inner.get("schema_name") or "", inner["table_name"]
                if schema or name.lower() not in visible:
                    refs.append((schema, name))
            for v in inner.values():
                walk(v, visible)
        elif isinstance(node, list):
            for v in node:
                walk(v, visible)

    walk(ast, frozenset())
    return refs, set()


def _catalog_tables(catalog: IcebergCatalog) -> list[tuple[str, str]]:
    return [tuple(ident) for ns in catalog.list_namespaces() for ident in catalog.list_tables(ns)]


def _resolve(
    catalog: IcebergCatalog, refs: list[tuple[str, str]], ctes: set[str], namespace: str | None
) -> tuple[list[tuple[str, str]], dict[str, tuple[str, str]]]:
    """Which catalog tables a query needs, and which table each unqualified name means.

    An unqualified name is looked up in the default namespace when one is given. Without one it means the table of
    that name in `main` (where single imported files go) or, failing that, the only table of that name in the
    catalog; several tables of that name are ambiguous and the query is refused with the choices listed."""
    tables = _catalog_tables(catalog)
    known = {(ns.lower(), name.lower()): (ns, name) for ns, name in tables}
    spaces = {ns.lower(): ns for ns, _ in tables} | {ns[0].lower(): ns[0] for ns in catalog.list_namespaces()}
    default = None
    if namespace:
        default = spaces.get(namespace.lower())
        if default is None:
            raise QueryError(
                f"unknown namespace {namespace!r}; the namespaces are: {', '.join(sorted(spaces.values()))}"
            )
    needed: dict[tuple[str, str], None] = {}
    unqualified: dict[str, tuple[str, str]] = {}
    for schema, name in refs:
        if schema:
            hit = known.get((schema.lower(), name.lower()))
            if hit:
                needed[hit] = None
            continue
        if name.lower() in ctes or name.lower() in unqualified:
            continue
        if default is not None:
            hit = known.get((default.lower(), name.lower()))
        else:
            hit = known.get((DEFAULT_NAMESPACE, name.lower()))
            if hit is None:
                same = [t for t in tables if t[1].lower() == name.lower()]
                if len(same) > 1:
                    options = ", ".join(f"{ns}.{n}" for ns, n in sorted(same))
                    raise QueryError(
                        f"the table name {name!r} is ambiguous: it exists in {options}. "
                        "Write namespace.table, or choose a default namespace (the namespace argument, or `USE ns;`)"
                    )
                hit = same[0] if same else None
        if hit:
            unqualified[name.lower()] = hit
            needed[hit] = None
    return list(needed), unqualified


def _explain(catalog: IcebergCatalog, error: str, namespace: str | None) -> str:
    """The first line of a DuckDB catalog error, with what a user needs to fix a name."""
    m = re.search(r'Table with name "?([^"\s]+)"? does not exist', error)
    if m:
        name = m.group(1)
        tables = _catalog_tables(catalog)
        prefix, dot, bare = name.rpartition(".")
        spaces = sorted({ns for ns, _ in tables})
        if dot and prefix.lower() not in {x.lower() for x in spaces}:
            return f"namespace {prefix!r} not found; the namespaces with tables are: {', '.join(spaces) or '(none)'}"
        name = bare or name
        elsewhere = sorted(f"{ns}.{n}" for ns, n in tables if n.lower() == name.lower())
        where = f" in the namespace {namespace!r}" if namespace else ""
        hint = f" It exists as {', '.join(elsewhere)}: write it with its namespace." if elsewhere else ""
        return (
            f"table {name!r} not found{where}.{hint} Tables are written namespace.table, or choose a default namespace."
        )
    m = re.search(r'Schema with name "?([^"\s]+)"? does not exist', error)
    if m:
        spaces = sorted({ns for ns, _ in _catalog_tables(catalog)})
        return f"namespace {m.group(1)!r} not found; the namespaces with tables are: {', '.join(spaces) or '(none)'}"
    return error


_running: dict[str, duckdb.DuckDBPyConnection] = {}
_cancelled: set[str] = set()
_registry = threading.Lock()


REINTERRUPT_SECONDS = 0.05
REINTERRUPT_FOR = 30.0


def cancel_query(query_id: str) -> bool:
    """Stop a running query (DuckDB interrupts it); a query that has not started yet is refused when it does.
    Returns whether there was something to stop.

    DuckDB forgets an interrupt that arrives while no statement runs. A cancel that lands just before the query's
    statement starts would then be lost, and the person who pressed Cancel would wait for the whole query. So the
    interrupt is repeated until the query has ended (it unregisters itself), for at most 30 seconds."""
    with _registry:
        con = _running.get(query_id)
        _cancelled.add(query_id)
        if len(_cancelled) > 1000:  # ids of queries that never came: keep the set small
            _cancelled.clear()
            _cancelled.add(query_id)
    if con is None:
        return False
    _interrupt(con)

    def again() -> None:
        deadline = time.monotonic() + REINTERRUPT_FOR
        while time.monotonic() < deadline:
            time.sleep(REINTERRUPT_SECONDS)
            with _registry:
                if _running.get(query_id) is not con:
                    return  # the query has ended
            _interrupt(con)

    threading.Thread(target=again, daemon=True, name=f"cancel-{query_id}").start()
    return True


def _interrupt(con: duckdb.DuckDBPyConnection) -> None:
    try:
        con.interrupt()
    except duckdb.Error:
        pass


def query_arrow(
    catalog: IcebergCatalog,
    sql: str,
    limit: int | None = None,
    namespace: str | None = None,
    query_id: str | None = None,
    as_of: dict[str, int] | None = None,
    timeout: float | None = None,
    memory_limit: str | None = None,
) -> pa.Table:
    """Run a read-only query; `limit` (if given) is pushed into the SQL. `namespace` is the default namespace for
    names written without one (a leading `USE ns;` does the same). `timeout` (seconds) and `memory_limit` (DuckDB's
    words, "2GB") bound a query from an AI tool: past them it is interrupted and refused with a plain sentence."""
    sent = sql
    sql, namespace = _split_use(sql, namespace)
    # No file, network or extension access, whatever the SQL says: external access off, extensions neither
    # auto-installed nor auto-loaded, and the settings locked so a statement cannot switch them back on.
    con = duckdb.connect(
        config={
            "enable_external_access": False,
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            **({"memory_limit": memory_limit, "threads": 4} if memory_limit else {}),
        }
    )
    timed_out = threading.Event()
    timer = None
    if timeout:

        def stop() -> None:
            timed_out.set()
            try:
                con.interrupt()  # stops DuckDB's work, also in the middle of a long scan or join
            except duckdb.Error:
                pass

        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()

    def stop_if_cancelled() -> None:
        """A cancel can land at any step, also while tables are being read (nothing runs on the connection then, so
        `interrupt` does nothing): every step asks, and the query stops at the next one."""
        if timed_out.is_set():
            raise QueryError(timeout_text(timeout))
        if query_id:
            with _registry:
                if query_id in _cancelled:
                    raise QueryError("query cancelled")

    con.execute(f'CREATE SCHEMA "{RESOLVED_SCHEMA}"')
    con.execute(f"SET search_path = '{RESOLVED_SCHEMA},main'")
    # Moments show in UTC whatever this computer's time zone is (a `(UTC)` column must read as its name says); the
    # shop's own times are in plain timestamp columns, which no time zone changes.
    con.execute("SET TimeZone = 'UTC'")
    con.execute("SET lock_configuration = true")
    # Registered only now: from here on a cancel may interrupt any statement on this connection, and every one of them
    # is inside the try below, which then ends the query as "query cancelled".
    if query_id:
        with _registry:
            if query_id in _cancelled:
                _cancelled.discard(query_id)
                con.close()
                raise QueryError("query cancelled")
            _running[query_id] = con
    try:
        check_read_only(con, sql)
        refs, ctes = _table_refs(con, sql)
        needed, unqualified = _resolve(catalog, refs, ctes, namespace)
        stop_if_cancelled()
        for i, ident in enumerate(needed):  # only the tables the query names are read
            stop_if_cancelled()
            ns, name = ident
            snapshot = (as_of or {}).get(f"{ns}.{name}".lower())
            tbl = catalog.load_table(ident)
            if snapshot is not None and tbl.snapshot_by_id(int(snapshot)) is None:
                raise QueryError(f"{ns}.{name} has no snapshot {snapshot}")
            con.register(
                f"_src{i}", (tbl.scan(snapshot_id=int(snapshot)) if snapshot is not None else tbl.scan()).to_arrow()
            )
            con.execute(f'CREATE SCHEMA IF NOT EXISTS "{ns}"')
            con.execute(f'CREATE VIEW "{ns}"."{name}" AS SELECT * FROM _src{i}')
        stop_if_cancelled()  # the last table may have loaded while the cancel arrived
        for plain, ident in unqualified.items():
            con.execute(f'CREATE VIEW "{RESOLVED_SCHEMA}"."{plain}" AS SELECT * FROM "{ident[0]}"."{ident[1]}"')
        text = sql.strip().rstrip(";")
        if limit is not None:
            text = f"SELECT * FROM ({text}) AS _q LIMIT {int(limit)}"
        try:
            stop_if_cancelled()
            result = con.sql(text).to_arrow_table()
            stop_if_cancelled()  # a cancel that landed between the last check and the start is still reported
            return result
        except duckdb.InterruptException as e:
            raise QueryError(timeout_text(timeout) if timed_out.is_set() else "query cancelled") from e
        except duckdb.OutOfMemoryException as e:
            raise QueryError(memory_text(memory_limit) if memory_limit else str(e).splitlines()[0]) from e
        except duckdb.Error as e:
            raise QueryError(_explain(catalog, str(e).splitlines()[0], namespace), place(sent, sql, str(e))) from e
    except QueryError as e:
        # A cancel can interrupt any statement while the query is registered (#70): whatever it broke, the person
        # pressed Cancel.
        if query_id and query_id in _cancelled:
            raise QueryError("query cancelled") from e
        if e.position is None and not timed_out.is_set() and str(e) != "query cancelled":
            e.position = place(sent, sql, str(e))  # a refusal before the run: a parse error, or a name not found
        raise
    except Exception as e:
        # registering a table, creating a view, parsing: if the person pressed Cancel, that is what happened
        if query_id and query_id in _cancelled:
            raise QueryError("query cancelled") from e
        raise
    finally:
        if timer is not None:
            timer.cancel()
        if query_id:
            with _registry:
                _running.pop(query_id, None)
                _cancelled.discard(query_id)
        con.close()


def json_value(v: Any) -> Any:
    """A decimal as text (`19.99`), exactly; a whole one (a sum of whole numbers is a DuckDB HUGEINT, a decimal with
    no digits after the point) as an integer."""
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else str(v)
    return v


def column_types(schema: pa.Schema) -> list[str]:
    """The type of each result column, named as in the table schema (`long`, `double`, `decimal(18,2)`, `string`,
    `timestamp`, `timestamptz`, ...): a decimal comes as text, and the type says it is a number."""
    out = []
    for f in schema:
        t = f.type
        if pa.types.is_decimal(t):
            out.append(f"decimal({t.precision},{t.scale})")
        elif pa.types.is_integer(t):
            out.append("long" if t.bit_width == 64 else "int")
        elif pa.types.is_floating(t):
            out.append("double" if t.bit_width == 64 else "float")
        elif pa.types.is_string(t) or pa.types.is_large_string(t):
            out.append("string")
        elif pa.types.is_boolean(t):
            out.append("boolean")
        elif pa.types.is_date(t):
            out.append("date")
        elif pa.types.is_timestamp(t):
            out.append("timestamptz" if t.tz else "timestamp")
        else:
            out.append(str(t))
    return out


def run_query(
    catalog: IcebergCatalog,
    sql: str,
    limit: int = DEFAULT_LIMIT,
    namespace: str | None = None,
    query_id: str | None = None,
    as_of: dict[str, int] | None = None,
    timeout: float | None = None,
    memory_limit: str | None = None,
) -> dict[str, Any]:
    """JSON-friendly result for the HTTP API: at most `limit` rows, `truncated` says if there were more."""
    as_of = {k.lower(): v for k, v in (as_of or {}).items()}
    table = query_arrow(catalog, sql, limit + 1, namespace, query_id, as_of, timeout, memory_limit)
    rows = table.to_pylist()
    return {
        "columns": table.column_names,
        "types": column_types(table.schema),
        # decimals as text ("19.99"): a JSON number would be a double, and exact amounts would not stay exact
        "rows": jsonable_encoder([[json_value(v) for v in r.values()] for r in rows[:limit]]),
        "truncated": len(rows) > limit,
    }
