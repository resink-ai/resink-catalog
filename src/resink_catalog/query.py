"""Read-only SQL over the catalog's tables, run by DuckDB over Arrow data read through PyIceberg.

DuckDB's own `iceberg` extension is not used here: it has to be downloaded at first use, and the local catalog
must work offline (D10). The tables a query mentions are loaded into a throw-away in-memory DuckDB; file access
from SQL is switched off, so a query can only see catalog tables.
"""

from __future__ import annotations

import difflib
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
from .versions import step_words, steps

DEFAULT_LIMIT = 1000


class QueryError(Exception):
    """The query was refused or failed; the message is shown to the user. `position`, when known, is where in the SQL
    the person sent the problem is (a 0-based character offset), so the editor can point at it. `details` is DuckDB's
    own text when the message says the same thing in plain words (shown under "Details", and sent to AI tools)."""

    def __init__(self, message: str, position: int | None = None, details: str | None = None):
        super().__init__(message)
        self.position = position
        self.details = details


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
        raise QueryError(plain_syntax(sql, str(e)), details=str(e).strip()) from e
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
        raise QueryError(plain_syntax(sql, str(e)), details=str(e).strip()) from e
    if ast.get("error"):
        said = f"Parser Error: {ast.get('error_message', 'syntax error')}"
        raise QueryError(plain_syntax(sql, said), details=said)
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


_KEYWORDS = ("SELECT", "FROM", "WHERE", "GROUP", "ORDER", "BY", "HAVING", "LIMIT", "JOIN", "LEFT", "INNER", "ON", "AS")
_ADDS = {"sum", "avg", "mean", "median", "stddev", "stddev_samp", "stddev_pop", "variance", "var_samp", "var_pop"}


def close_name(name: str, choices: list[str]) -> str | None:
    """The one of `choices` that `name` is a likely typo of, or None when none is close (no wild guesses)."""
    by_lower = {c.lower(): c for c in choices}
    hit = difflib.get_close_matches(name.lower(), list(by_lower), n=1, cutoff=0.8)
    return by_lower[hit[0]] if hit else None


def plain_syntax(sql: str, error: str) -> str:
    """A parse error in plain words: where the SQL stops making sense, and a keyword it may have meant."""
    # DuckDB's words differ by version: 2.0 says "unterminated string literal", 1.5 "unterminated quoted string at or
    # near"; 2.0 points at the last word where 1.5 says "at end of input"
    first = error.splitlines()[0]
    if "unterminated string" in first or "unterminated quoted string" in first:
        return "A text in quotes is not closed: add the closing quote (')."
    if "unterminated quoted identifier" in first:
        return 'A name in double quotes is not closed: add the closing quote (").'
    words = re.findall(r"[A-Za-z_]+|\S", sql)
    if "syntax error at end of input" in first:
        last = words[-1] if words else ""
        if last.isalpha() and last.upper() not in _KEYWORDS:
            meant = next((k for k in _KEYWORDS if len(last) <= len(k) and close_name(last, [k])), None)
            if meant:
                return f'The SQL stops too early, after "{last}". Did you mean {meant} instead of "{last}"?'
        return f'The SQL stops too early, after "{last}": something is missing at the end.'
    m = re.search(r'syntax error at or near "(.*)"', first)
    if not m:
        return "The SQL cannot be read: " + re.sub(r"^\w+ Error: ", "", first)
    near = m.group(1)
    at = next((i for i, w in enumerate(words) if w.lower() == near.lower()), None)
    for word in [near] + ([words[at - 1]] if at else []):
        # a misspelt keyword is as long as the keyword or shorter ("frm", "limt"); "orders" is a name, not ORDER
        if word.isalpha() and word.upper() not in _KEYWORDS:
            meant = next((k for k in _KEYWORDS if len(word) <= len(k) and close_name(word, [k])), None)
            if meant:
                return f'The SQL cannot be read at "{near}". Did you mean {meant} instead of "{word}"?'
    return f'The SQL cannot be read at "{near}": a word may be misspelt, missing or extra just before it.'


def _summed_column(sql: str, function: str) -> str | None:
    """The column written inside `function(...)` in the query, when there is exactly one such column."""
    con = duckdb.connect()
    try:
        ast = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchall()[0][0])
    except duckdb.Error:
        return None
    finally:
        con.close()
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("class") == "FUNCTION" and str(node.get("function_name", "")).lower() == function:
                # DuckDB 2 writes the arguments as {"expression": ...}; older builds as plain children
                args = [x.get("expression", x) for x in node.get("arguments") or node.get("children") or []]
                for child in args:
                    if isinstance(child, dict) and child.get("class") == "COLUMN_REF" and child.get("column_names"):
                        found.add(child["column_names"][-1])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(ast.get("statements"))
    return next(iter(found)) if len(found) == 1 else None


def _explain(catalog: IcebergCatalog, error: str, namespace: str | None, sql: str = "") -> str:
    """DuckDB's error in plain words, with what a person (or an AI tool) needs to fix it. The most common mistakes
    (a misspelt column or data set, a syntax error, adding up text) get a sentence; others keep DuckDB's first line."""
    first = error.splitlines()[0]
    m = re.search(r'Referenced column "([^"]+)" not found|does not have a column named "([^"]+)"', first)
    if m:
        name = m.group(1) or m.group(2)
        rest = error.split("Candidate bindings", 1)[1] if "Candidate bindings" in error else ""
        candidates = [c.rpartition(".")[2] for c in re.findall(r'"([^"]+)"', rest)]
        meant = close_name(name, candidates)
        return f'There is no column "{name}" in this query.' + (f' Did you mean "{meant}"?' if meant else "")
    m = re.search(r"No function matches the given name and argument types '(\w+)\(VARCHAR\)'", first)
    if m and m.group(1).lower() in _ADDS:
        fn = m.group(1).lower()
        column = _summed_column(sql, fn) if sql else None
        what = f'"{column}" is a text column' if column else "this is text"
        simple = column and re.fullmatch(r"[a-z_][a-z0-9_]*", column)
        written = column if simple else f'"{column}"' if column else "column"
        # CAST, not TRY_CAST: a value that is not a number stops the query (and is then named) instead of being left
        # out of the sum without a word; 4 decimals, as the import uses, so 1.239 is not rounded
        cast = f"{fn}(CAST({written} AS DECIMAL(18, 4)))"
        does = "adds up numbers" if fn == "sum" else "works on numbers"
        return f"{fn} {does}, and {what}. If it holds numbers, change them first: {cast}."
    m = re.search(
        r"Could not convert string ['\"](.*?)['\"] to (\w+)(?:\([\d, ]+\))?(?: when casting from source column (\S+))?",
        first,
    )
    if m:
        value, to, column = m.group(1), m.group(2).upper(), m.group(3)
        kind = (
            "a number"
            if re.match(r"DECIMAL|DOUBLE|FLOAT|REAL|U?(TINY|SMALL|BIG|HUGE)?INT", to)
            else "a date"
            if to in ("DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIME")
            else "yes or no"
            if to in ("BOOLEAN", "BOOL")
            else to
        )
        where = f' in the column "{column}"' if column else ""
        return (
            f'"{value}"{where} cannot be read as {kind}, so the query stopped rather than leave it out. '
            "Change such values first, or leave those rows out on purpose with WHERE."
        )
    m = re.search(r'Table with name "?([^"\s!]+)"? does not exist', first)
    if m:
        name = m.group(1)
        tables = _catalog_tables(catalog)
        prefix, dot, bare = name.rpartition(".")
        spaces = sorted({ns for ns, _ in tables})
        if dot and prefix.lower() not in {x.lower() for x in spaces}:
            return f"namespace {prefix!r} not found; the namespaces with tables are: {', '.join(spaces) or '(none)'}"
        name = bare or name
        elsewhere = sorted(f"{ns}.{n}" for ns, n in tables if n.lower() == name.lower())
        where = f' in the namespace "{namespace}"' if namespace else ""
        if elsewhere:
            return f'There is no data set "{name}"{where}. It exists as {", ".join(elsewhere)}: write it like that.'
        scope = prefix or namespace
        near = [(ns, n) for ns, n in tables if not scope or ns.lower() == scope.lower()]
        meant = close_name(name, [n for _, n in near])
        if meant:
            # the name alone when it says which data set; with its namespace when several have that name
            alone = scope or sum(1 for _, n in tables if n.lower() == meant.lower()) == 1
            shown = meant if alone else next(f"{ns}.{n}" for ns, n in near if n == meant)
            return f'There is no data set "{name}"{where}. Did you mean "{shown}"?'
        return f'There is no data set "{name}"{where}. Write it as namespace.name, or choose a default namespace.'
    m = re.search(r'Schema with name "?([^"\s]+)"? does not exist', first)
    if m:
        spaces = sorted({ns for ns, _ in _catalog_tables(catalog)})
        return f"namespace {m.group(1)!r} not found; the namespaces with tables are: {', '.join(spaces) or '(none)'}"
    return first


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
        empty: list[str] = []  # the tables the query read that have no rows: "no rows at all", not "no row matches"
        current: list[str] = []  # the tables read as they are now (not an earlier version): files may be missing
        for i, ident in enumerate(needed):  # only the tables the query names are read
            stop_if_cancelled()
            ns, name = ident
            snapshot = (as_of or {}).get(f"{ns}.{name}".lower())
            tbl = catalog.load_table(ident)
            if snapshot is not None and tbl.snapshot_by_id(int(snapshot)) is None:
                raise QueryError(f"{ns}.{name} has no snapshot {snapshot}")
            if snapshot is not None and int(snapshot) in steps(tbl):  # no version, also not for an AI tool
                raise QueryError(step_words(f"{ns}.{name}", snapshot))
            rows = (tbl.scan(snapshot_id=int(snapshot)) if snapshot is not None else tbl.scan()).to_arrow()
            if rows.num_rows == 0:
                empty.append(f"{ns}.{name}")
            if snapshot is None:
                current.append(f"{ns}.{name}")
            con.register(f"_src{i}", rows)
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
            meta = {EMPTY_KEY: json.dumps(empty), READ_KEY: json.dumps(current)}
            return result.replace_schema_metadata({**(result.schema.metadata or {}), **meta})
        except duckdb.InterruptException as e:
            raise QueryError(timeout_text(timeout) if timed_out.is_set() else "query cancelled") from e
        except duckdb.OutOfMemoryException as e:
            raise QueryError(memory_text(memory_limit) if memory_limit else str(e).splitlines()[0]) from e
        except duckdb.Error as e:
            said = str(e).strip()
            plain = _explain(catalog, said, namespace, sql.strip().rstrip(";"))
            at = place(sent, sql, said)
            fn = re.search(r"argument types '(\w+)\(", said.splitlines()[0])
            if at is None and fn:  # a function that does not take this type: point at the function
                at = place(sent, sql, f'"{fn.group(1)}"')
            raise QueryError(plain, at, said if plain != said.splitlines()[0] else None) from e
    except QueryError as e:
        # A cancel can interrupt any statement while the query is registered (#70): whatever it broke, the person
        # pressed Cancel.
        if query_id and query_id in _cancelled:
            raise QueryError("query cancelled") from e
        if e.position is None and not timed_out.is_set() and str(e) != "query cancelled":
            # a refusal before the run: a parse error, or a name not found
            e.position = place(sent, sql, e.details or str(e))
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


EMPTY_KEY = b"resink.empty_tables"
READ_KEY = b"resink.read_tables"  # the data sets a query read as they are now


def read_tables(table) -> list[str]:
    """The data sets a result of `query_arrow` read as they are now (not as an earlier version)."""
    return json.loads((table.schema.metadata or {}).get(READ_KEY, b"[]"))


def run_query(
    catalog: IcebergCatalog,
    sql: str,
    limit: int = DEFAULT_LIMIT,
    namespace: str | None = None,
    query_id: str | None = None,
    as_of: dict[str, int] | None = None,
    timeout: float | None = None,
    memory_limit: str | None = None,
    with_empty: bool = False,
    with_read: bool = False,
) -> dict[str, Any]:
    """JSON-friendly result for the HTTP API: at most `limit` rows, `truncated` says if there were more;
    `with_empty` adds `empty_tables`, `with_read` adds `read_tables` (`read_tables`)."""
    as_of = {k.lower(): v for k, v in (as_of or {}).items()}
    table = query_arrow(catalog, sql, limit + 1, namespace, query_id, as_of, timeout, memory_limit)
    rows = table.to_pylist()
    return {
        "columns": table.column_names,
        "types": column_types(table.schema),
        # decimals as text ("19.99"): a JSON number would be a double, and exact amounts would not stay exact
        "rows": jsonable_encoder([[json_value(v) for v in r.values()] for r in rows[:limit]]),
        "truncated": len(rows) > limit,
        # for the page: the data sets the query read that have no rows at all (no row is then not "no row matches")
        **({"empty_tables": json.loads((table.schema.metadata or {}).get(EMPTY_KEY, b"[]"))} if with_empty else {}),
        **({"read_tables": read_tables(table)} if with_read else {}),
    }
