"""The PyIceberg SQL catalog on catalog.db, with data under <home>/warehouse/."""

from __future__ import annotations

import os
import re
from pathlib import Path

from pyiceberg.catalog import Catalog as IcebergCatalog
from pyiceberg.catalog.sql import SqlCatalog

DEFAULT_NAMESPACE = "main"  # DuckDB's own default schema; "default" is an SQL keyword and cannot be written bare


def warehouse_location(warehouse: Path, *, windows: bool | None = None) -> str:
    """The warehouse as PyIceberg wants it. A `file:///C:/x` URI is read back as the path `/C:/x` (WinError 123), but
    PyIceberg takes a plain drive path (`C:\\x`) as a local file, so Windows gets that; elsewhere a `file://` URI.
    PyIceberg does not percent-decode a `file:` URI: a folder whose name a URI must encode (a space, an accent) would
    have its tables written into a sibling folder named `My%20Data`. Such a folder gets the plain path instead."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return str(warehouse)
    uri = warehouse.as_uri()
    return uri if uri == "file://" + warehouse.as_posix() else str(warehouse)


def open_iceberg(home: Path) -> IcebergCatalog:
    warehouse = home / "warehouse"
    warehouse.mkdir(parents=True, exist_ok=True)
    return SqlCatalog(
        "local",
        uri=f"sqlite:///{home / 'catalog.db'}",
        warehouse=warehouse_location(warehouse),
    )


def split_name(name: str) -> tuple[str, str]:
    """'sales.monthly' -> ('sales', 'monthly'); 'monthly' -> ('main', 'monthly')."""
    parts = name.split(".")
    if len(parts) == 1:
        return DEFAULT_NAMESPACE, parts[0]
    if len(parts) == 2 and all(parts):
        return parts[0], parts[1]
    raise ValueError(f"table name must be 'table' or 'namespace.table', got {name!r}")


def slug(text: str, fallback: str = "table") -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if not s:
        return fallback
    return s if not s[0].isdigit() else f"t_{s}"
