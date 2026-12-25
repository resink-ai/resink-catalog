"""Data directory: where catalog.db and the access token live."""

from __future__ import annotations

import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

HOME_ENV = "RESINK_CATALOG_HOME"
SCHEMA_VERSION = 12


# Our own tables (design section 5). Iceberg metadata lives in PyIceberg's SQL catalog tables in the same file.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS data_roots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    last_scan TEXT
);
CREATE TABLE IF NOT EXISTS data_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root_id INTEGER REFERENCES data_roots(id),
    path TEXT NOT NULL,
    member TEXT NOT NULL DEFAULT '',  -- a table of a SQLite database file ('' for a CSV or Parquet file)
    format TEXT NOT NULL,
    content_hash TEXT,
    target_table TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'overwrite',
    last_import TEXT,
    status TEXT NOT NULL,
    error TEXT,
    rows INTEGER,
    column_types TEXT,
    table_digest TEXT,  -- a SQLite table's data, to tell a changed file from a changed table
    question TEXT,  -- JSON: what the user must answer before this source imports (status 'waiting')
    date_basis TEXT,  -- JSON: per date column, the order it was read in and what that was based on
    repeats TEXT,  -- JSON: {"left_out": {record key: the file whose copy is kept}, "replaced_by": file name}
    UNIQUE (path, member)
);
-- The user's answers to questions about a file. `scope` is the file's folder and name pattern, so an answer also
-- holds for the later files of the same repeated export.
CREATE TABLE IF NOT EXISTS answers (
    scope TEXT NOT NULL,
    kind TEXT NOT NULL,
    column_name TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL,
    source_id INTEGER,
    created TEXT NOT NULL,
    PRIMARY KEY (scope, kind, column_name)
);
-- Tables of repeated exports that existed before repeats were recognised: the first change that would remove
-- repeated rows from one asks first.
CREATE TABLE IF NOT EXISTS superseded (  -- a table whose files now go to an export's table (schema version 10)
    table_name TEXT PRIMARY KEY,
    since TEXT NOT NULL,
    goes_to TEXT NOT NULL
);
-- a cloud copy of a table that is no longer updated: the table is kept on this computer only, as answered (schema
-- version 11); a push under a new name makes a new copy, which is updated as usual
CREATE TABLE IF NOT EXISTS local_only (
    table_name TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    target TEXT NOT NULL,
    since TEXT NOT NULL,
    PRIMARY KEY (table_name, workspace_id, target)
);
CREATE TABLE IF NOT EXISTS repeats_unconfirmed (
    table_name TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    tag TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('user', 'ai')),
    created_at TEXT NOT NULL,
    UNIQUE (table_name, tag)
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL CHECK (author IN ('user', 'ai')),
    created_at TEXT NOT NULL
);
-- push client (L5a): a cache for display only; the cloud's table-state is the truth. Never holds credentials.
CREATE TABLE IF NOT EXISTS push_state (
    table_name TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    target TEXT NOT NULL,
    cloud_table_id TEXT,
    last_pushed_snapshot_id INTEGER,
    pushed_at TEXT NOT NULL,
    PRIMARY KEY (table_name, workspace_id, target)
);
-- queries the user saved in the UI (also read by MCP); the SQL is data, never run by the catalog by itself
CREATE TABLE IF NOT EXISTS saved_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    sql TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- push client: the last ended session of the idempotency chain for the body being pushed (push.py)
CREATE TABLE IF NOT EXISTS push_chain (
    table_name TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    target TEXT NOT NULL,
    body_digest TEXT NOT NULL,
    previous TEXT NOT NULL,
    PRIMARY KEY (table_name, workspace_id, target)
);
"""


def _rebuild_data_sources(conn: sqlite3.Connection) -> None:
    """Add `member` and `table_digest`, and make (path, member) the key instead of `path` alone. SQLite cannot drop
    a UNIQUE constraint, so the table is rebuilt; every row and id is kept."""
    conn.execute("ALTER TABLE data_sources RENAME TO data_sources_v5")
    conn.execute(
        """CREATE TABLE data_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            root_id INTEGER REFERENCES data_roots(id),
            path TEXT NOT NULL,
            member TEXT NOT NULL DEFAULT '',
            format TEXT NOT NULL,
            content_hash TEXT,
            target_table TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'overwrite',
            last_import TEXT,
            status TEXT NOT NULL,
            error TEXT,
            rows INTEGER,
            column_types TEXT,
            table_digest TEXT,
            UNIQUE (path, member)
        )"""
    )
    conn.execute(
        "INSERT INTO data_sources (id, root_id, path, format, content_hash, target_table, mode, last_import, status, "
        "error, rows, column_types) SELECT id, root_id, path, format, content_hash, target_table, mode, last_import, "
        "status, error, rows, column_types FROM data_sources_v5"
    )
    conn.execute("DROP TABLE data_sources_v5")


def default_home() -> Path:
    env = os.environ.get(HOME_ENV)
    return Path(env).expanduser() if env else Path.home() / ".resink-catalog"


def ensure_home(home: Path) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            home.chmod(0o700)
        except PermissionError:
            # A directory that is not ours (a Docker bind mount owned by the host user) cannot be chmod-ed. That is
            # fine when nobody else can enter it; otherwise refuse, since the token and catalog live here.
            if home.stat().st_mode & 0o077:
                raise PermissionError(
                    f"{home} is not owned by this user and is accessible to others; run `chmod 700 {home}` as its owner"
                ) from None
    return home


def load_or_create_token(home: Path) -> str:
    """Return the access token, generating it on first start (file mode 0600)."""
    path = home / "token"
    if path.exists():
        token = path.read_text().strip()
        if token:
            return token
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def init_db(home: Path) -> Path:
    """Create catalog.db with a version table. Later milestones add their own tables."""
    db_path = home / "catalog.db"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.executescript(SCHEMA_SQL)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(data_sources)")}
        if "column_types" not in columns:  # a catalog created by L1 (schema version 2)
            conn.execute("ALTER TABLE data_sources ADD COLUMN column_types TEXT")
            columns.add("column_types")
        if "member" not in columns:  # before SQLite databases: a source was a file, and `path` was unique by itself
            _rebuild_data_sources(conn)
            columns = {r[1] for r in conn.execute("PRAGMA table_info(data_sources)")}
        if "question" not in columns:  # before schema version 8: a source never waited for an answer
            conn.execute("ALTER TABLE data_sources ADD COLUMN question TEXT")
        if "date_basis" not in columns:
            conn.execute("ALTER TABLE data_sources ADD COLUMN date_basis TEXT")
        if "last_notes" not in columns:  # before schema version 12: the notes of an import were not kept
            conn.execute("ALTER TABLE data_sources ADD COLUMN last_notes TEXT")
        if "repeats" not in columns:  # before schema version 9: tables of repeated exports kept every row
            conn.execute("ALTER TABLE data_sources ADD COLUMN repeats TEXT")
            conn.execute(
                "INSERT OR IGNORE INTO repeats_unconfirmed (table_name) SELECT DISTINCT target_table FROM data_sources "
                "WHERE mode = 'append' AND last_import IS NOT NULL"
            )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
    return db_path
