"""Restore into another place: rewrite the locations a backup's Iceberg files record (design section 5, ticket E07).

Iceberg records absolute locations (the format requires them, so other Iceberg tools can read the tables): the table
metadata names its location, its earlier metadata files and the manifest list of each snapshot; a manifest list names
its manifests; a manifest names its data files. A backup made at A therefore points into A's data folder. Restoring
into B rewrites those locations in the staged copy (never in the backup, never in place): one prefix, A's warehouse
as A wrote it, is replaced by B's warehouse as B writes it (`store.warehouse_location`). Everything else stays: the
Avro files are decoded and encoded again with their own embedded schema, codec and header metadata, so statistics,
sequence numbers, partitions and the snapshot summaries are the same values; file names stay; the on-disk format is
the one Iceberg defines.

A's warehouse is recognised in the forms this app writes: a `file://` URI on macOS and Linux (percent-encoded) and a
plain drive path on Windows (`C:\\...`, compared without regard to case and to `\\` or `/`), also a `file:///C:/...`
URI. A location that does not start with it, the old prefix anywhere else in a metadata file after the rewrite, and
delete files (a position delete file would name data files inside its Parquet; this app writes none) stop the restore
with a sentence, before anything in the catalog's folder has changed.

The staged copy names its final place, which is not there yet: `StagedIO` (a PyIceberg FileIO) reads the final
locations from the staging folder, so the staged catalog is opened and checked exactly as it will be read later.
"""

from __future__ import annotations

import gzip
import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import unquote

from pyiceberg.avro.codecs import KNOWN_CODECS
from pyiceberg.io.pyarrow import PyArrowFileIO

from .store import warehouse_location


class RelocateError(Exception):
    """The backup cannot be restored into another place; the message says why."""


# ---------------------------------------------------------------------------------------------------- the prefixes

_DRIVE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")  # C:\ or C:/ or \\server
_SAFE_REST = re.compile(r"[A-Za-z0-9._~=+/-]*")  # what this app writes after the warehouse: names, ids, `data/`


def _is_windows_home(home: str) -> bool:
    return bool(_DRIVE.match(home))


def old_forms(home: str) -> list[str]:
    """The ways the catalog at `home` (a path as recorded in a backup) may have written its warehouse: on Windows a
    drive path (and a `file:///C:/` URI), elsewhere a `file://` URI (percent-encoded, as earlier versions wrote it
    for every folder) or a plain path (what `store.warehouse_location` writes for a folder whose name a URI would
    have to encode)."""
    if _is_windows_home(home):
        w = PureWindowsPath(home, "warehouse")
        return [str(w), w.as_uri()]
    p = PurePosixPath(home, "warehouse")
    return [p.as_uri(), str(p)]


def _norm_windows(s: str) -> str:
    return s.replace("\\", "/").lower()


@dataclass(frozen=True)
class Move:
    """Rewrite locations from `old` (one form of the old warehouse, as recorded) to `new` (as this computer writes
    its warehouse). PyIceberg reads a location as it is written (a `file:` URI is not percent-decoded), so what
    follows the warehouse is kept as it is."""

    old: str
    new: str

    @property
    def _old_windows_path(self) -> bool:
        return bool(_DRIVE.match(self.old))

    @property
    def _old_windows(self) -> bool:
        """A Windows place (a drive path or a `file:///C:/` URI): compared without regard to case or separators."""
        return self._old_windows_path or bool(re.match(r"^file:///[A-Za-z]:", self.old))

    def rest(self, location: str) -> str | None:
        """What follows the old warehouse in `location` (from its first `/`); None if it is not under it."""
        if self._old_windows:
            head, old = _norm_windows(location[: len(self.old)]), _norm_windows(self.old)
        else:
            head, old = location[: len(self.old)], self.old
        if head != old or location[len(self.old) : len(self.old) + 1] not in ("/", "\\"):
            return None
        return location[len(self.old) :].replace("\\", "/")

    def swap(self, location: str) -> str:
        rest = self.rest(location)
        if rest is None:
            raise RelocateError(
                f"the backup names a file outside its own data folder ({location}); it cannot be restored elsewhere"
            )
        if not _SAFE_REST.fullmatch(rest):
            raise RelocateError(f"the backup names a file this app does not write ({location})")
        return self.new + rest

    def contains_old(self, text: str) -> bool:
        """Whether the old warehouse occurs anywhere in `text` (after a rewrite: something was missed)."""
        forms = {self.old, unquote(self.old)}
        if self._old_windows:
            low = _norm_windows(text)
            return any(_norm_windows(f) in low for f in forms)
        return any(f in text for f in forms)


@dataclass(frozen=True)
class Moves:
    """Several forms of one old warehouse, all to the same new one (a catalog may hold tables written in both)."""

    moves: tuple[Move, ...]

    @property
    def new(self) -> str:
        return self.moves[0].new

    def rest(self, location: str) -> str | None:
        return next((r for m in self.moves if (r := m.rest(location)) is not None), None)

    def swap(self, location: str) -> str:
        for m in self.moves:
            if m.rest(location) is not None:
                return m.swap(location)
        return self.moves[0].swap(location)  # raises: not under the old warehouse

    def contains_old(self, text: str) -> bool:
        return any(m.contains_old(text) for m in self.moves)


def same_place(old_home: str, new_home: Path) -> bool:
    """Whether the backup's home is `new_home` (on Windows without regard to case or separators)."""
    if _is_windows_home(old_home):
        return _norm_windows(old_home).rstrip("/") == _norm_windows(str(new_home)).rstrip("/")
    return PurePosixPath(old_home) == PurePosixPath(new_home.as_posix())


def _warehouse_of(location: str) -> str | None:
    """The warehouse a table metadata location names, as written: what comes before `<ns>/<table>/metadata/<file>`,
    if that is a folder named `warehouse`."""
    parts = re.split(r"[\\/]", location)
    if len(parts) < 6 or parts[-2] != "metadata" or parts[-5].lower() != "warehouse":
        return None
    return location[: len(location) - sum(len(p) + 1 for p in parts[-4:])]


def recorded_forms(old_home: str, metadata_locations: list[str]) -> list[str]:
    """`old_forms(old_home)`, and the warehouse the tables themselves name when it is another name of the same
    folder: on Windows a short name (`C:\\Users\\RUNNER~1` for `C:\\Users\\runneradmin`), anywhere a link. Taken
    only when every such table names the one warehouse."""
    forms = old_forms(old_home)
    known = Moves(tuple(Move(f, "") for f in forms))
    others: dict[str, str] = {}
    for loc in metadata_locations:
        if known.rest(loc) is not None:
            continue
        w = _warehouse_of(loc)
        if w is None:
            return forms
        others.setdefault(_norm_windows(w) if _is_windows_home(w) else w, w)
    return forms + list(others.values()) if len(others) == 1 else forms


def plan_move(old_home: str, new_home: Path, metadata_locations: list[str]) -> Moves | None:
    """The move from the backup's home to `new_home`, or None for the same place (the files are then copied byte for
    byte). Refuses when a table is not in the backup's home in any form."""
    if same_place(old_home, new_home) or not metadata_locations:
        return None
    new = warehouse_location(new_home / "warehouse")
    moves = Moves(tuple(Move(form, new) for form in recorded_forms(old_home, metadata_locations)))
    for loc in metadata_locations:
        if moves.rest(loc) is None:
            raise RelocateError(
                f"the tables in this backup are not in the data folder it records ({old_home}); it cannot be restored "
                "here"
            )
    return moves


# ---------------------------------------------------------------------------------------------- Avro, generically


class _U:
    """A decoded union value with its branch, so it is encoded again in the same branch."""

    __slots__ = ("i", "v")

    def __init__(self, i: int, v: Any) -> None:
        self.i, self.v = i, v


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.b, self.p = data, 0

    def read(self, n: int) -> bytes:
        if self.p + n > len(self.b):
            raise RelocateError("an Avro file in the backup is cut short")
        out = self.b[self.p : self.p + n]
        self.p += n
        return out

    def long(self) -> int:
        shift = result = 0
        while True:
            byte = self.read(1)[0]
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return (result >> 1) ^ -(result & 1)
            shift += 7


def _long(n: int) -> bytes:
    n = (n << 1) ^ (n >> 63)
    out = bytearray()
    while n & ~0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


class _Schema:
    """An Avro schema with its named types resolved (Iceberg's manifests use names such as `r2` and `k117_v118`)."""

    def __init__(self, schema: Any) -> None:
        self.named: dict[str, Any] = {}
        self.root = self._register(schema, None)

    def _register(self, s: Any, ns: str | None) -> Any:
        if isinstance(s, list):
            return [self._register(x, ns) for x in s]
        if isinstance(s, dict):
            t = s.get("type")
            if t in ("record", "error", "enum", "fixed"):
                name = s["name"]
                space = s.get("namespace", ns)
                full = name if "." in name or not space else f"{space}.{name}"
                self.named[full] = s
                self.named.setdefault(name.rsplit(".", 1)[-1], s)
                if t in ("record", "error"):
                    inner = full.rsplit(".", 1)[0] if "." in full else space
                    for f in s["fields"]:
                        f["type"] = self._register(f["type"], inner)
                return s
            if t == "array":
                s["items"] = self._register(s["items"], ns)
            elif t == "map":
                s["values"] = self._register(s["values"], ns)
            elif isinstance(t, (dict, list)):
                s["type"] = self._register(t, ns)
            return s
        return s

    def resolve(self, s: Any) -> Any:
        if isinstance(s, str) and s not in _PRIMITIVES:
            if s not in self.named:
                raise RelocateError(f"an Avro file in the backup uses an unknown type {s!r}")
            return self.named[s]
        if isinstance(s, dict) and isinstance(s.get("type"), str) and s["type"] in _PRIMITIVES:
            return s["type"]
        return s

    def read(self, s: Any, r: _Reader) -> Any:
        s = self.resolve(s)
        if isinstance(s, list):
            i = r.long()
            return _U(i, self.read(s[i], r))
        if isinstance(s, str):
            return _READ[s](r)
        t = s["type"]
        if t in ("record", "error"):
            return {f["name"]: self.read(f["type"], r) for f in s["fields"]}
        if t == "enum":
            return r.long()
        if t == "fixed":
            return r.read(s["size"])
        if t in ("array", "map"):
            out: list | dict = [] if t == "array" else {}
            while True:
                n = r.long()
                if n == 0:
                    return out
                if n < 0:
                    n = -n
                    r.long()  # the block's size in bytes
                for _ in range(n):
                    if t == "array":
                        out.append(self.read(s["items"], r))  # type: ignore[union-attr]
                    else:
                        k = _READ["string"](r)
                        out[k] = self.read(s["values"], r)  # type: ignore[index]
        if isinstance(t, (dict, list)):
            return self.read(t, r)
        raise RelocateError(f"an Avro file in the backup uses an unknown type {t!r}")

    def write(self, s: Any, v: Any, out: bytearray) -> None:
        s = self.resolve(s)
        if isinstance(s, list):
            out += _long(v.i)
            self.write(s[v.i], v.v, out)
            return
        if isinstance(s, str):
            _WRITE[s](v, out)
            return
        t = s["type"]
        if t in ("record", "error"):
            for f in s["fields"]:
                self.write(f["type"], v[f["name"]], out)
        elif t == "enum":
            out += _long(v)
        elif t == "fixed":
            out += v
        elif t == "array":
            if v:
                out += _long(len(v))
                for x in v:
                    self.write(s["items"], x, out)
            out += _long(0)
        elif t == "map":
            if v:
                out += _long(len(v))
                for k, x in v.items():
                    _WRITE["string"](k, out)
                    self.write(s["values"], x, out)
            out += _long(0)
        elif isinstance(t, (dict, list)):
            self.write(t, v, out)
        else:
            raise RelocateError(f"an Avro file in the backup uses an unknown type {t!r}")


def _read_bytes(r: _Reader) -> bytes:
    return r.read(r.long())


def _write_bytes(v: bytes, out: bytearray) -> None:
    out += _long(len(v))
    out += v


_READ: dict[str, Callable[[_Reader], Any]] = {
    "null": lambda r: None,
    "boolean": lambda r: r.read(1) != b"\x00",
    "int": lambda r: r.long(),
    "long": lambda r: r.long(),
    "float": lambda r: r.read(4),  # kept as their bytes: written back exactly
    "double": lambda r: r.read(8),
    "bytes": _read_bytes,
    "string": lambda r: _read_bytes(r).decode("utf-8"),
}
_WRITE: dict[str, Callable[[Any, bytearray], None]] = {
    "null": lambda v, out: None,
    "boolean": lambda v, out: out.extend(b"\x01" if v else b"\x00"),
    "int": lambda v, out: out.extend(_long(v)),
    "long": lambda v, out: out.extend(_long(v)),
    "float": lambda v, out: out.extend(v),
    "double": lambda v, out: out.extend(v),
    "bytes": _write_bytes,
    "string": lambda v, out: _write_bytes(v.encode("utf-8"), out),
}
_PRIMITIVES = set(_READ)
_MAGIC = b"Obj\x01"


@dataclass
class AvroFile:
    meta: dict[str, bytes]
    sync: bytes
    blocks: list[list[Any]]  # the records, block by block (written back in the same blocks)
    schema: _Schema

    @property
    def codec(self) -> str:
        return self.meta.get("avro.codec", b"null").decode()

    @property
    def record_name(self) -> str:
        root = self.schema.resolve(self.schema.root)
        return root.get("name", "") if isinstance(root, dict) else ""


def read_avro(data: bytes) -> AvroFile:
    r = _Reader(data)
    if r.read(4) != _MAGIC:
        raise RelocateError("a file in the backup is not an Avro file")
    meta: dict[str, bytes] = {}
    while True:
        n = r.long()
        if n == 0:
            break
        if n < 0:
            n = -n
            r.long()
        for _ in range(n):
            k = _read_bytes(r).decode("utf-8")
            meta[k] = _read_bytes(r)
    sync = r.read(16)
    schema = _Schema(json.loads(meta["avro.schema"]))
    codec_name = meta.get("avro.codec", b"null").decode()
    codec = None if codec_name == "null" else KNOWN_CODECS.get(codec_name)
    if codec_name != "null" and codec is None:
        raise RelocateError(f"an Avro file in the backup uses the codec {codec_name!r}, which this app cannot read")
    blocks = []
    while r.p < len(data):
        count, size = r.long(), r.long()
        raw = r.read(size)
        if codec is not None:
            raw = codec.decompress(raw)
        br = _Reader(raw)
        blocks.append([schema.read(schema.root, br) for _ in range(count)])
        if r.read(16) != sync:
            raise RelocateError("an Avro file in the backup is damaged (a block marker does not match)")
    return AvroFile(meta, sync, blocks, schema)


def write_avro(f: AvroFile) -> bytes:
    out = bytearray(_MAGIC)
    if f.meta:
        out += _long(len(f.meta))
        for k, v in f.meta.items():
            _write_bytes(k.encode("utf-8"), out)
            _write_bytes(v, out)
    out += _long(0)
    out += f.sync
    codec = None if f.codec == "null" else KNOWN_CODECS[f.codec]
    for block in f.blocks:
        raw = bytearray()
        for rec in block:
            f.schema.write(f.schema.root, rec, raw)
        data = bytes(raw)
        if codec is not None:
            data, _ = codec.compress(data)
        out += _long(len(block))
        out += _long(len(data))
        out += data
        out += f.sync
    return bytes(out)


# ------------------------------------------------------------------------------------------------ the rewrite


def _walk(v: Any, fn: Callable[[str], str]) -> Any:
    """Every string in a decoded value (JSON or Avro), through `fn`; the structure stays."""
    if isinstance(v, str):
        return fn(v)
    if isinstance(v, _U):
        return _U(v.i, _walk(v.v, fn))
    if isinstance(v, dict):
        return {k: _walk(x, fn) for k, x in v.items()}
    if isinstance(v, list):
        return [_walk(x, fn) for x in v]
    return v


def _plain(v: Any) -> Any:
    return _plain(v.v) if isinstance(v, _U) else v


def _location_swapper(move: Move | Moves, where: str) -> Callable[[str], str]:
    def fn(s: str) -> str:
        if move.rest(s) is not None:
            return move.swap(s)
        if move.contains_old(s):
            raise RelocateError(f"{where} names the old data folder in a way this app cannot move ({s[:200]})")
        return s

    return fn


def _rewrite_json(path: Path, move: Move | Moves) -> None:
    raw = path.read_bytes()
    zipped = path.name.endswith(".gz.metadata.json")
    doc = json.loads(gzip.decompress(raw) if zipped else raw)
    doc = _walk(doc, _location_swapper(move, f"the table file {path.name}"))
    text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    path.write_bytes(gzip.compress(text) if zipped else text)


def _rewrite_avro(path: Path, move: Move | Moves, sizes: dict[str, int] | None) -> None:
    """A manifest (`sizes` None) or a manifest list (`sizes`: the new size of each manifest, by its new location)."""
    f = read_avro(path.read_bytes())
    fn = _location_swapper(move, f"the table file {path.name}")
    for k, v in f.meta.items():
        if k != "avro.schema" and move.contains_old(v.decode("utf-8", "replace")):
            raise RelocateError(f"the table file {path.name} names the old data folder in its header")
    if f.meta.get("content", b"data") != b"data":
        raise RelocateError(
            f"{path.name} holds delete files, which this app never writes; this backup cannot be restored elsewhere"
        )
    for block in f.blocks:
        for i, rec in enumerate(block):
            rec = _walk(rec, fn)
            if sizes is not None:
                where = _plain(rec.get("manifest_path"))
                if where not in sizes:
                    raise RelocateError(f"{path.name} names a manifest the backup does not have ({where})")
                rec["manifest_length"] = sizes[where]
            else:
                data_file = _plain(rec.get("data_file"))
                if isinstance(data_file, dict) and _plain(data_file.get("content", 0)) not in (0, None):
                    raise RelocateError(
                        f"{path.name} lists delete files, which this app never writes; this backup cannot be restored "
                        "elsewhere"
                    )
            block[i] = rec
    path.write_bytes(write_avro(f))


def relocate(stage: Path, move: Move | Moves) -> None:
    """Rewrite every location in the staged copy at `stage` (catalog.db and warehouse/) from `move.old` to
    `move.new`. Only the staged copy is written."""
    warehouse = stage / "warehouse"
    avro = sorted(warehouse.rglob("*.avro"))
    lists, manifests = [], []
    for p in avro:
        f = read_avro(p.read_bytes())
        (lists if f.record_name == "manifest_file" else manifests).append(p)

    def final(p: Path) -> str:
        return move.new + "/" + p.relative_to(warehouse).as_posix()

    for p in manifests:
        _rewrite_avro(p, move, None)
    sizes = {final(p): p.stat().st_size for p in manifests}
    for p in lists:
        _rewrite_avro(p, move, sizes)
    for p in sorted(warehouse.rglob("*.metadata.json")):
        _rewrite_json(p, move)
    with closing(sqlite3.connect(stage / "catalog.db")) as db, db:
        rows = db.execute("SELECT rowid, metadata_location, previous_metadata_location FROM iceberg_tables").fetchall()
        for rowid, cur, prev in rows:
            db.execute(
                "UPDATE iceberg_tables SET metadata_location = ?, previous_metadata_location = ? WHERE rowid = ?",
                (move.swap(cur), move.swap(prev) if prev else prev, rowid),
            )
        props = db.execute("SELECT rowid, property_value FROM iceberg_namespace_properties").fetchall()
        for rowid, value in props:
            if value and move.rest(value) is not None:
                db.execute(
                    "UPDATE iceberg_namespace_properties SET property_value = ? WHERE rowid = ?",
                    (move.swap(value), rowid),
                )
            elif value and move.contains_old(value):
                raise RelocateError("a namespace of the backup names the old data folder in a way this app cannot move")
    leftover = find_old(stage, move)
    if leftover:
        raise RelocateError(f"after moving, {leftover} still names the old data folder; nothing was changed")


def find_old(stage: Path, move: Move | Moves) -> str | None:
    """The first table file of the staged copy that still names the old data folder, or None. Notes, saved queries
    and the names of the person's own files (in catalog.db) are not table files and are not looked at."""
    found: list[str] = []

    def look(s: str) -> str:
        if move.contains_old(s):
            found.append(s)
        return s

    for p in sorted((stage / "warehouse").rglob("*")):
        if p.name.endswith(".metadata.json"):
            raw = p.read_bytes()
            _walk(json.loads(gzip.decompress(raw) if p.name.endswith(".gz.metadata.json") else raw), look)
        elif p.suffix == ".avro":
            f = read_avro(p.read_bytes())
            _walk(f.blocks, look)
            for v in f.meta.values():
                look(v.decode("utf-8", "replace"))
        if found:
            return p.name
    with closing(sqlite3.connect(stage / "catalog.db")) as db:
        for (value,) in db.execute(
            "SELECT metadata_location FROM iceberg_tables UNION ALL "
            "SELECT previous_metadata_location FROM iceberg_tables UNION ALL "
            "SELECT property_value FROM iceberg_namespace_properties"
        ):
            if value and move.contains_old(value):
                return "catalog.db"
    return None


# ------------------------------------------------------------------------------------------- reading the stage

STAGE_FROM = "resink.stage.from"
STAGE_TO = "resink.stage.to"


class StagedIO(PyArrowFileIO):
    """Reads (and writes) the final locations from the staging folder: `resink.stage.from` (the final warehouse, as
    the tables name it) is read as `resink.stage.to` (the staging warehouse)."""

    def __init__(self, properties: dict[str, str] | None = None) -> None:
        super().__init__(properties or {})
        self._from = self.properties[STAGE_FROM]
        self._to = self.properties[STAGE_TO]
        self._move = Move(self._from, self._to)

    def _map(self, location: str) -> str:
        rest = self._move.rest(location)
        if rest is None:
            return location
        return self._to + rest

    def new_input(self, location: str):  # type: ignore[override]
        return super().new_input(self._map(location))

    def new_output(self, location: str):  # type: ignore[override]
        return super().new_output(self._map(location))

    def delete(self, location):  # type: ignore[override]
        return super().delete(self._map(location) if isinstance(location, str) else location)


def staged_properties(stage: Path, home: Path) -> dict[str, str]:
    return {
        "py-io-impl": f"{__name__}.StagedIO",
        STAGE_FROM: warehouse_location(home / "warehouse"),
        STAGE_TO: warehouse_location(stage / "warehouse"),
    }


def table_counts(iceberg: Any) -> dict[str, list[tuple[int, int]]]:
    """For every table, every snapshot and its rows. Each data file is opened through the table's FileIO and its
    Parquet footer must have the rows its manifest says, so a location that does not lead to its file stops here."""
    import pyarrow.parquet as pq

    out: dict[str, list[tuple[int, int]]] = {}
    seen: dict[str, int] = {}
    for namespace in iceberg.list_namespaces():
        for ident in iceberg.list_tables(namespace):
            table = iceberg.load_table(ident)
            counts = []
            for snap in table.metadata.snapshots:
                rows = 0
                for task in table.scan(snapshot_id=snap.snapshot_id).plan_files():
                    path = task.file.file_path
                    if path not in seen:
                        with table.io.new_input(path).open() as f:
                            seen[path] = pq.read_metadata(f).num_rows
                    if seen[path] != task.file.record_count:
                        raise RelocateError(f"{Path(path).name} does not have the rows its table says")
                    rows += task.file.record_count
                counts.append((snap.snapshot_id, rows))
            out[".".join(ident)] = counts
    return out


def staged_counts(stage: Path, home: Path) -> dict[str, list[tuple[int, int]]]:
    """`table_counts` of the staged copy, read as it will be once it is in `home`."""
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog(
        "local",
        uri=f"sqlite:///{stage / 'catalog.db'}",
        warehouse=warehouse_location(home / "warehouse"),
        **staged_properties(stage, home),
    )
    try:
        return table_counts(cat)
    finally:
        cat.engine.dispose()
