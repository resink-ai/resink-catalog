"""The sample: two small files that come with the app (2 customers, 3 orders) and the shop's next export (the same 3
orders and 1 new one), to try the app without one's own data. "Try with sample orders" copies them into a folder of
their own inside the app's data folder and imports them into a data set folder of their own (`sample_orders`, shown
as "Sample orders"); "Load the next export" replaces the orders with the next export; "Remove the sample" removes
what the sample made, and only that. It needs no network and never touches the person's own files or data sets.
Backup, the command line and AI tools see the sample as any other data; its tables say that they are sample data."""

from __future__ import annotations

import json
import shutil
from contextlib import closing
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError

from .store import split_name

if TYPE_CHECKING:
    from .catalog import Catalog, ImportResult

BASE = "sample_orders"
TITLE = "Sample orders"
FILES = ("customers.csv", "orders.csv")
NEXT = "orders_next.csv"  # becomes orders.csv when the next export is loaded
ABOUT = "Sample data that comes with the app (Try with sample orders), not the person's own data."


def folder_of(home: Path) -> Path:
    """Where the sample's files are kept: inside the app's data folder, the one place in it that is read as data."""
    return home / "sample"


def _state_file(home: Path) -> Path:
    return folder_of(home) / "sample.json"


def _read(home: Path) -> dict | None:
    try:
        return json.loads(_state_file(home).read_text())
    except (OSError, ValueError):
        return None


def _write(home: Path, state: dict) -> None:
    _state_file(home).write_text(json.dumps(state, indent=1))


def tables(home: Path) -> set[str]:
    """The tables the sample made (for their `about`)."""
    s = _read(home)
    return set(s["tables"]) if s else set()


def state(cat: Catalog) -> dict:
    """`present` false, or the sample's data set folder (`namespace`, its `name` as shown), the `tables` it made,
    `next_loaded` and the source ids of its files."""
    s = _read(cat.home)
    if s is None:
        return {"present": False}
    with closing(cat._conn()) as conn:
        rows = conn.execute(
            "SELECT s.id, s.path, s.target_table FROM data_sources s JOIN data_roots r ON s.root_id = r.id "
            "WHERE r.path = ?",
            (s["folder"],),
        ).fetchall()
    return {"present": True, **s, "sources": {Path(r["path"]).name: r["id"] for r in rows}}


def _taken(cat: Catalog, ns: str) -> bool:
    """A data set folder of the person's own with this name, or a file that imports into it."""
    if (ns,) in cat.iceberg.list_namespaces():
        return True
    with closing(cat._conn()) as conn:
        return (
            conn.execute(
                "SELECT 1 FROM data_sources WHERE target_table LIKE ? ESCAPE '\\' LIMIT 1",
                (ns.replace("_", "\\_") + ".%",),
            ).fetchone()
            is not None
        )


def add(cat: Catalog) -> dict:
    """Make the sample: its files, its data set folder and its 2 data sets. A folder `sample_orders` of the person's
    own is not touched: the sample takes another name (`sample_orders_2`, "Sample orders 2") and says it."""
    if _read(cat.home) is not None:
        return state(cat)
    ns, title, n = BASE, TITLE, 1
    while _taken(cat, ns):
        n += 1
        ns, title = f"{BASE}_{n}", f"{TITLE} {n}"
    folder = folder_of(cat.home) / ns
    folder.mkdir(parents=True, exist_ok=True)
    data = resources.files("resink_catalog") / "sample_data"
    for name in FILES:
        (folder / name).write_bytes((data / name).read_bytes())
    found = cat.add_folder(folder)
    for s in found:  # the data set folder is the sample's own, whatever the folder rule would choose
        want = f"{ns}.{Path(s['path']).stem}"
        if s["target_table"] != want:
            cat.set_table(s["id"], want)
    st = {
        "namespace": ns,
        "name": title,
        "folder": str(folder.resolve()),
        "tables": [f"{ns}.{Path(name).stem}" for name in FILES],
        "next_loaded": False,
    }
    _write(cat.home, st)
    cat.import_folder(folder)
    return state(cat)


def load_next(cat: Catalog) -> ImportResult:
    """The shop exports its orders again: the same 3 orders and 1 new one. They replace the 3 rows of orders."""
    s = state(cat)
    if not s["present"]:
        raise LookupError("there is no sample; choose Try with sample orders first")
    data = resources.files("resink_catalog") / "sample_data"
    (Path(s["folder"]) / "orders.csv").write_bytes((data / NEXT).read_bytes())
    result = cat.import_source(s["sources"]["orders.csv"])
    st = _read(cat.home) or {}
    _write(cat.home, {**st, "next_loaded": True})
    return result


def remove(cat: Catalog) -> dict[str, Any]:
    """Remove what the sample made: its 2 data sets with their versions, its files and its folder entry. A data set
    the person put into the sample's data set folder stays (`kept`), and so do the person's saved queries."""
    s = _read(cat.home)
    if s is None:
        return {"removed": [], "kept": []}
    removed = []
    for name in s["tables"]:
        try:
            cat.iceberg.purge_table(split_name(name))
            removed.append(name)
        except NoSuchTableError:
            pass
    with closing(cat._conn()) as conn, conn:
        root = conn.execute("SELECT id FROM data_roots WHERE path = ?", (s["folder"],)).fetchone()
        if root is not None:
            conn.execute("DELETE FROM data_sources WHERE root_id = ?", (root["id"],))
            conn.execute("DELETE FROM data_roots WHERE id = ?", (root["id"],))
    ns = s["namespace"]
    try:
        kept = [".".join(t) for t in cat.iceberg.list_tables((ns,))]
    except NoSuchNamespaceError:
        kept = []
    if not kept:
        try:
            cat.iceberg.drop_namespace((ns,))
        except NoSuchNamespaceError:
            pass
    shutil.rmtree(s["folder"], ignore_errors=True)
    _state_file(cat.home).unlink(missing_ok=True)
    return {"removed": removed, "kept": kept, "name": s["name"]}
