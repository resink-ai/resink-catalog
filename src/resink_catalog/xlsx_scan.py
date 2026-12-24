"""The pre-scan of an Excel workbook (.xlsx, .xlsm), on the standard library only, before any cell is read.

It refuses what must not be read (a password, a file still being saved, a file built to fill the disk, XML an
Excel file never holds) with one plain sentence each, and finds what the cell reader does not give: the sheets with
their kind and state, the 1904 date system, macros, links to other workbooks, Excel Tables, pivot tables, merged
cells, hidden rows and columns, formulas without a saved result, and how many rows and filled cells each sheet has
(to check the cell reader against). Nothing in the file is run or followed.
"""

from __future__ import annotations

import functools
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers import expat

from .readers import ReadError

MAX_PART = 200 * 1024 * 1024  # bytes unpacked, per part of the zip
MAX_TOTAL = 1024 * 1024 * 1024  # bytes unpacked, for the whole file
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ENCRYPTED = "EncryptionInfo".encode("utf-16-le")
CHUNK = 1 << 16

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
STRICT = "http://purl.oclc.org/ooxml/"  # the namespaces of a "Strict Open XML Spreadsheet"
KINDS = {
    "worksheet": "worksheet",
    "chartsheet": "chartsheet",
    "dialogsheet": "dialogsheet",
    "xlMacrosheet": "macrosheet",
}
REF = re.compile(r"^\$?([A-Z]{1,3})\$?(\d+)$")


@dataclass
class TableScan:
    """An Excel Table (Format as Table): its name and range, like `A3:F40`."""

    name: str
    ref: str


@dataclass
class SheetScan:
    name: str
    kind: str  # worksheet, chartsheet, dialogsheet or macrosheet
    state: str  # visible, hidden or veryHidden
    part: str | None = None
    rows: int = 0  # rows with at least one filled cell
    cells: int = 0  # filled cells
    dimension: str | None = None  # the size the sheet says it has: not trusted, only reported
    merged: list[str] = field(default_factory=list)
    hidden_rows: list[int] = field(default_factory=list)
    hidden_cols: list[tuple[int, int]] = field(default_factory=list)
    no_result: list[str] = field(default_factory=list)  # formula cells without a saved result
    tables: list[TableScan] = field(default_factory=list)
    pivot: bool = False
    missing: bool = False  # listed in the workbook, but its part is not in the file
    outside_tables: int = 0  # filled cells outside its Excel Tables, other than title lines above them
    text_only: bool = True  # every filled cell holds text
    widest_row: int = 0  # the most filled cells in one row
    first_cells: list[tuple[int, int]] = field(default_factory=list)  # (row, column) of the first filled cells


@dataclass
class WorkbookScan:
    sheets: list[SheetScan]
    date1904: bool = False
    macros: bool = False
    links: list[str] = field(default_factory=list)  # other workbooks its formulas refer to


def column_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def column_letters(n: int) -> str:
    """Column letters of a column number from 1 (28 is AB)."""
    out = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def cell_at(ref: str) -> tuple[int, int] | None:
    """(row, column) of a cell reference like `B7`, both from 1."""
    m = REF.match(ref.strip())
    return (int(m.group(2)), column_index(m.group(1))) if m else None


def range_of(ref: str) -> tuple[int, int, int, int] | None:
    """(first row, first column, last row, last column) of `A3:F40` (or of a single cell)."""
    a, _, b = ref.partition(":")
    first, last = cell_at(a), cell_at(b or a)
    if first is None or last is None:
        return None
    return first[0], first[1], last[0], last[1]


def scan(path: Path) -> WorkbookScan:
    """Check and survey a workbook. Raises ReadError with one plain sentence when it must not be read."""
    name = path.name
    try:
        with path.open("rb") as f:
            head = f.read(len(OLE_MAGIC))
            if head == OLE_MAGIC:
                rest = head + f.read(1 << 20)
                if ENCRYPTED in rest:
                    raise ReadError(
                        f"{name} is protected by a password: open it in Excel, remove the password (File > Info > "
                        "Protect Workbook), save it and import it again"
                    )
                raise ReadError(
                    f"{name} is an Excel 97-2003 workbook with an .xlsx name: open it in Excel, save it as an Excel "
                    "Workbook (.xlsx) and import it again"
                )
    except OSError as e:
        raise ReadError(f"cannot read file: {e}") from e
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise ReadError(_incomplete(name)) from e
    with z:
        try:
            return _scan(z, name)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, KeyError, OSError) as e:
            raise ReadError(_incomplete(name)) from e


def _incomplete(name: str) -> str:
    return (
        f"{name} is not a complete Excel file (it may still be being saved or copied): import it again when it is saved"
    )


class _Reader:
    """Reads parts of the zip within the size limits, and refuses XML that declares a document type (an Excel part
    never does; that is how entity attacks start)."""

    def __init__(self, z: zipfile.ZipFile, name: str):
        self.z, self.name, self.total = z, name, 0
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_TOTAL or any(i.file_size > MAX_PART for i in infos):
            raise ReadError(self._too_big())
        self.names = {i.filename for i in infos}

    def _too_big(self) -> str:
        return (
            f"{self.name} unpacks to more than {MAX_TOTAL // 2**30} GB, or one of its parts to more than "
            f"{MAX_PART // 2**20} MB (it is built to fill the disk, or is far larger than a spreadsheet): it was not "
            "read"
        )

    def parse(self, part: str, start=None, end=None, text=None) -> None:
        p = expat.ParserCreate(namespace_separator=" ")
        p.buffer_text = True

        def refuse(*_):
            raise ReadError(f"{self.name} contains XML that an Excel file never contains: it was not read")

        p.StartDoctypeDeclHandler = refuse
        p.EntityDeclHandler = refuse
        if start:
            p.StartElementHandler = start
        if end:
            p.EndElementHandler = end
        if text:
            p.CharacterDataHandler = text
        size = 0
        try:
            with self.z.open(part) as f:
                while chunk := f.read(CHUNK):
                    size += len(chunk)
                    self.total += len(chunk)
                    if size > MAX_PART or self.total > MAX_TOTAL:  # the directory can understate the sizes
                        raise ReadError(self._too_big())
                    p.Parse(chunk, False)
                p.Parse(b"", True)
        except expat.ExpatError as e:
            raise ReadError(_incomplete(self.name)) from e

    def elements(self, part: str) -> list[tuple[str, dict]]:
        """Every element of a small part, as (local name, attributes with local names)."""
        out: list[tuple[str, dict]] = []
        self.parse(part, start=lambda tag, attrs: out.append((_local(tag), _attrs(attrs))))
        return out

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """{relationship id: (type, target part)} of a part."""
        d, base = posixpath.split(part)
        rel = posixpath.join(d, "_rels", base + ".rels")
        if rel not in self.names:
            return {}
        out = {}
        for tag, a in self.elements(rel):
            if tag == "Relationship":
                target = a.get("Target", "")
                if a.get("TargetMode") == "External":
                    full = target
                else:
                    full = posixpath.normpath(
                        target.lstrip("/") if target.startswith("/") else posixpath.join(d, target)
                    )
                out[a.get("Id", "")] = (a.get("Type", "").rsplit("/", 1)[-1], full)
        return out


@functools.cache  # a sheet has few kinds of tags, and millions of them
def _local(tag: str) -> str:
    return tag.rsplit(" ", 1)[-1]


def _attrs(attrs: dict) -> dict:
    return {
        (k if " " not in k else ("r:" + k.rsplit(" ", 1)[1] if k.startswith(REL) else k.rsplit(" ", 1)[1])): v
        for k, v in attrs.items()
    }


def _scan(z: zipfile.ZipFile, name: str) -> WorkbookScan:
    r = _Reader(z, name)
    for part in sorted(r.names):  # every XML part is checked, also those no reader here looks at
        if part.endswith((".xml", ".rels", ".vml")) and not part.startswith("xl/worksheets/"):
            r.parse(part)
    book = next((p for p in ("xl/workbook.xml",) if p in r.names), None)
    if book is None:
        main = (
            [
                a.get("Target", "")
                for t, a in r.elements("_rels/.rels")
                if t == "Relationship" and a.get("Type", "").endswith("/officeDocument")
            ]
            if "_rels/.rels" in r.names
            else []
        )
        book = main[0].lstrip("/") if main else None
    if book is None or book not in r.names:
        raise ReadError(f"{name} has no workbook in it: it is not an Excel workbook")
    root: list[str] = []
    r.parse(book, start=lambda tag, attrs: root.append(tag) if not root else None)
    if root and root[0].startswith(STRICT):
        raise ReadError(
            f"{name} is saved as a Strict Open XML Spreadsheet, which this version does not read: open it in Excel "
            "and save it as an Excel Workbook (.xlsx) (File > Save As), then import it again"
        )
    rels = r.rels(book)
    out = WorkbookScan(sheets=[], macros=any(p.lower().endswith("vbaproject.bin") for p in r.names))
    for tag, a in r.elements(book):
        if tag == "workbookPr":
            out.date1904 = a.get("date1904", "0").lower() in ("1", "true")
        elif tag == "sheet":
            kind, part = rels.get(a.get("r:id", ""), ("", None))
            out.sheets.append(
                SheetScan(a.get("name", ""), KINDS.get(kind, kind or "worksheet"), a.get("state", "visible"), part)
            )
    for kind, part in rels.values():
        if kind == "externalLink" and part in r.names:
            for _, (k, target) in r.rels(part).items():
                if k in ("externalLinkPath", "xlExternalLinkPath/xlPathMissing"):
                    out.links.append(target)
    strings = next((part for kind, part in rels.values() if kind == "sharedStrings" and part in r.names), None)
    empty = _empty_strings(r, strings) if strings else set()
    for s in out.sheets:
        if s.kind == "worksheet" and s.part in r.names:
            _scan_sheet(r, s, empty)
        elif s.kind == "worksheet":
            s.missing = True
    return out


def _empty_strings(r: _Reader, part: str) -> set[int]:
    """The positions of the shared strings that are empty: a cell that refers to one is not filled."""
    out: set[int] = set()
    at = [-1, False, False]  # position of the current <si>, whether it has text, whether in a <t>

    def start(tag, _):
        t = _local(tag)
        if t == "si":
            at[0], at[1] = at[0] + 1, False
        elif t == "t":
            at[2] = True

    def text(data):
        if data and at[2]:
            at[1] = True

    def end(tag):
        t = _local(tag)
        if t == "t":
            at[2] = False
        elif t == "si" and not at[1]:
            out.add(at[0])

    r.parse(part, start=start, end=end, text=text)
    return out


def _scan_sheet(r: _Reader, s: SheetScan, empty_strings: set[int]) -> None:
    for kind, part in r.rels(s.part).values():
        if kind == "table" and part in r.names:
            for tag, a in r.elements(part):
                if tag == "table":
                    s.tables.append(TableScan(a.get("displayName") or a.get("name", ""), a.get("ref", "")))
        elif kind == "pivotTable":
            s.pivot = True
    areas = [x for x in (range_of(t.ref) for t in s.tables) if x]
    first_table_row = min((a[0] for a in areas), default=None)
    outside: dict[int, int] = {}  # row -> filled cells outside the tables
    state = {
        "row": 0,
        "row_filled": 0,
        "cell": None,
        "value": False,
        "formula": False,
        "text": [],
        "in_v": False,
        "in_t": False,
        "t": "",
    }
    seen_rows = [0]

    def start(tag, attrs):
        t = _local(tag)
        if t == "row":
            state["row"] = int(attrs.get("r", seen_rows[0] + 1))
            seen_rows[0] = state["row"]
            state["row_filled"] = 0
            if attrs.get("hidden") in ("1", "true"):
                s.hidden_rows.append(state["row"])
        elif t == "c":
            state.update(cell=attrs.get("r"), value=False, formula=False, text=[], t=attrs.get("t", "n"))
        elif t == "f":
            state["formula"] = True
        elif t == "v":
            state["in_v"], state["value"] = True, True  # a <v>, even empty (`=IF(A2="","",A2)`), is a saved result
        elif t == "is":
            state["value"] = True
        elif t == "t":
            state["in_t"] = True
        elif t == "mergeCell":
            s.merged.append(attrs.get("ref", ""))
        elif t == "dimension":
            s.dimension = attrs.get("ref")
        elif t == "col" and attrs.get("hidden") in ("1", "true"):
            s.hidden_cols.append((int(attrs.get("min", 0)), int(attrs.get("max", 0))))

    def text(data):
        if state["in_v"] or state["in_t"]:
            state["text"].append(data)

    def end(tag):
        t = _local(tag)
        if t == "v":
            state["in_v"] = False
        elif t == "t":
            state["in_t"] = False
        elif t == "c":
            ref = state["cell"]
            if state["formula"] and not state["value"]:
                s.no_result.append(ref or "?")
            written = "".join(state["text"])
            filled = state["value"] and written != ""
            if filled and state["t"] == "s" and written.strip().isdigit():
                filled = int(written) not in empty_strings
            if filled:
                s.cells += 1
                state["row_filled"] += 1
                s.widest_row = max(s.widest_row, state["row_filled"])
                if state["t"] not in ("s", "inlineStr", "str"):
                    s.text_only = False
                if len(s.first_cells) <= COVER_CELLS:
                    at = cell_at(ref) if ref else None
                    s.first_cells.append(at[:2] if at else (state["row"], 0))
                if areas:
                    at = cell_at(ref) if ref else None
                    if at is None or not any(a[0] <= at[0] <= a[2] and a[1] <= at[1] <= a[3] for a in areas):
                        outside[state["row"]] = outside.get(state["row"], 0) + 1
        elif t == "row" and state["row_filled"]:
            s.rows += 1

    r.parse(s.part, start=start, end=end, text=text)
    # title lines above the tables (one filled cell in a row) are not of substance
    s.outside_tables = sum(
        n for row, n in outside.items() if not (first_table_row is not None and row < first_table_row and n <= 1)
    )


COVER_CELLS = 200  # a cover or notes sheet has fewer cells than this


def cover(s: SheetScan) -> bool:
    """A cover or notes sheet: text only, in at most 2 cells or one cell per row (a cell may be merged across
    columns), so no row of data. One column of text in a run of rows without a gap is a list, not a cover."""
    if not s.text_only or s.cells > COVER_CELLS or s.tables:
        return False
    if s.cells <= 2:
        return True
    if s.widest_row > 1:
        return False
    rows = sorted(r for r, _ in s.first_cells)
    one_column = len({c for _, c in s.first_cells}) == 1
    return not (one_column and rows[-1] - rows[0] == len(rows) - 1)


def sheet_members(book: WorkbookScan) -> list[tuple[str, str | None]]:
    """(member, why it is not imported, or None) for each source of a workbook. A member is a sheet's name, or
    `Sheet/Table` for each Excel Table of a sheet with several (Excel allows no `/` in a sheet name)."""
    out: list[tuple[str, str | None]] = []
    for s in book.sheets:
        if s.kind == "chartsheet":
            out.append((s.name, "a chart sheet: it holds a chart, not data"))
        elif s.kind != "worksheet":
            out.append((s.name, f"a {s.kind}: it holds macros or dialogs, not data"))
        elif s.state != "visible":
            out.append((s.name, "hidden in Excel: to import it, unhide it in Excel (right-click a sheet tab > Unhide)"))
        elif s.missing:
            out.append(
                (
                    s.name,
                    "listed in the workbook, but its cells are not in the file (the file is damaged): open it in "
                    "Excel or LibreOffice, save it, and import it again",
                )
            )
        elif s.pivot:
            out.append(
                (
                    s.name,
                    "a pivot table, made from other cells: import the sheet it is made from, or copy the pivot "
                    "table's values to a plain sheet",
                )
            )
        elif s.cells == 0:
            out.append((s.name, "the sheet is empty"))
        elif cover(s):
            out.append(
                (
                    s.name,
                    f"no table: {s.cells} {'cell' if s.cells == 1 else 'cells'} of text and no rows of data (a "
                    "cover or notes sheet)",
                )
            )
        elif len(s.tables) == 1 and s.outside_tables == 0:
            out.append((s.name, None))  # one Excel Table and nothing else of substance: the sheet is the source
        elif s.tables:
            out.extend((f"{s.name}/{t.name}", None) for t in s.tables)
            if s.outside_tables:
                out.append(
                    (
                        s.name,
                        f"{s.outside_tables} filled cells outside its Excel Tables: to import them, make them a "
                        "table of their own (Home > Format as Table)",
                    )
                )
        else:
            out.append((s.name, None))
    return out
