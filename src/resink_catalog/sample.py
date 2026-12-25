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


# The sample's state is one row of catalog.db's `meta` table, so a backup holds it. Its folder is kept relative to
# the app's data folder: after a restore into another place the sample finds its files there (and writes them
# again from the package when the backup did not hold them).
KEY = "sample"


def _read(cat: Catalog) -> dict | None:
    with closing(cat._conn()) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (KEY,)).fetchone()
    try:
        return json.loads(row["value"]) if row else None
    except ValueError:
        return None


def _write(cat: Catalog, st: dict) -> None:
    with closing(cat._conn()) as conn, conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (KEY, json.dumps(st)),
        )


def _clear(cat: Catalog) -> None:
    with closing(cat._conn()) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (KEY,))


def _folder(cat: Catalog, st: dict) -> Path | None:
    """The sample's folder in this data folder; None when the stored name would lead outside `<home>/sample`."""
    base = folder_of(cat.home).resolve()
    folder = (cat.home / st["folder"]).resolve()
    return folder if base in folder.parents else None


def tables(cat: Catalog) -> set[str]:
    """The tables the sample made (for their `about`)."""
    st = _read(cat)
    return {t["name"] for t in st["tables"]} if st else set()


def _uuid(cat: Catalog, name: str) -> str | None:
    try:
        return str(cat.iceberg.load_table(split_name(name)).metadata.table_uuid)
    except (NoSuchTableError, NoSuchNamespaceError):
        return None


def _settle(cat: Catalog, st: dict) -> None:
    """After a restore into another place: the sample's files are written again when missing, and its folder entry
    and files in Folders point to this data folder. Only the sample's own rows are changed."""
    folder = _folder(cat, st)
    if folder is None:
        return
    data = resources.files("resink_catalog") / "sample_data"
    folder.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        if not (folder / name).exists():
            source = NEXT if name == "orders.csv" and st.get("next_loaded") else name
            (folder / name).write_bytes((data / source).read_bytes())
    with closing(cat._conn()) as conn, conn:
        root = conn.execute("SELECT id, path FROM data_roots WHERE id = ?", (st["root_id"],)).fetchone()
        if root is None or root["path"] == str(folder):
            return
        old = root["path"]
        conn.execute("UPDATE data_roots SET path = ? WHERE id = ?", (str(folder), root["id"]))
        for r in conn.execute("SELECT id, path FROM data_sources WHERE root_id = ?", (root["id"],)).fetchall():
            name = r["path"][len(old) :].lstrip("/\\") if r["path"].startswith(old) else Path(r["path"]).name
            conn.execute("UPDATE data_sources SET path = ? WHERE id = ?", (str(folder / name), r["id"]))


def settle(cat: Catalog) -> None:
    """`_settle` when there is a sample; run when the catalog opens. A file that cannot be written now is written
    the next time (opening the catalog never fails for the sample)."""
    st = _read(cat)
    if st is not None:
        try:
            _settle(cat, st)
        except OSError:
            pass


def state(cat: Catalog) -> dict:
    """`present` false, or the sample's data set folder (`namespace`, its `name` as shown), the `tables` it made,
    `next_loaded` and the source ids of its files."""
    st = _read(cat)
    if st is None:
        return {"present": False}
    _settle(cat, st)
    with closing(cat._conn()) as conn:
        rows = conn.execute("SELECT id, path FROM data_sources WHERE root_id = ?", (st["root_id"],)).fetchall()
    folder = _folder(cat, st)
    return {
        "present": True,
        "namespace": st["namespace"],
        "name": st["name"],
        "folder": str(folder) if folder else "",
        "tables": [t["name"] for t in st["tables"]],
        "next_loaded": bool(st.get("next_loaded")),
        "sources": {Path(r["path"]).name: r["id"] for r in rows},
    }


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
    if _read(cat) is not None:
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
    root = found[0]["root_id"]
    cat.import_folder(folder)
    names = [f"{ns}.{Path(name).stem}" for name in FILES]
    # each table with its Iceberg id: Remove the sample removes only these tables, not one made later by that name
    made = [{"name": t, "uuid": _uuid(cat, t)} for t in names]
    rel = folder.resolve().relative_to(cat.home.resolve()).as_posix()
    _write(cat, {"namespace": ns, "name": title, "folder": rel, "root_id": root, "tables": made, "next_loaded": False})
    return state(cat)


def load_next(cat: Catalog) -> ImportResult:
    """The shop exports its orders again: the same 3 orders and 1 new one. They replace the 3 rows of orders."""
    s = state(cat)
    if not s["present"] or not s["folder"]:
        raise LookupError("there is no sample; choose Try with sample orders first")
    data = resources.files("resink_catalog") / "sample_data"
    (Path(s["folder"]) / "orders.csv").write_bytes((data / NEXT).read_bytes())
    result = cat.import_source(s["sources"]["orders.csv"])
    st = _read(cat) or {}
    _write(cat, {**st, "next_loaded": True})
    return result


def remove(cat: Catalog) -> dict[str, Any]:
    """Remove what the sample made: its 2 data sets with their versions, its files and its folder entry. A table is
    removed only when it is still the one the sample made (the same Iceberg id): one the person renamed it to, or
    made later under its name, stays (`kept`), and so does a data set the person put into the sample's folder. The
    person's saved queries stay. Files are deleted only inside `<home>/sample`."""
    st = _read(cat)
    if st is None:
        return {"removed": [], "kept": []}
    removed = []
    for t in st["tables"]:
        if t.get("uuid") and _uuid(cat, t["name"]) == t["uuid"]:
            cat.iceberg.purge_table(split_name(t["name"]))
            removed.append(t["name"])
    with closing(cat._conn()) as conn, conn:
        conn.execute("DELETE FROM data_sources WHERE root_id = ?", (st["root_id"],))
        conn.execute("DELETE FROM data_roots WHERE id = ?", (st["root_id"],))
    ns = st["namespace"]
    try:
        kept = sorted(".".join(t) for t in cat.iceberg.list_tables((ns,)))
    except NoSuchNamespaceError:
        kept = []
    if not kept:
        try:
            cat.iceberg.drop_namespace((ns,))
        except NoSuchNamespaceError:
            pass
    folder = _folder(cat, st)
    if folder is not None:
        shutil.rmtree(folder, ignore_errors=True)
    _clear(cat)
    return {"removed": removed, "kept": kept, "name": st["name"]}
