"""Excel workbooks for the tests, written part by part with the standard library, so a test can build exactly the
case it needs (a hidden sheet, an Excel Table, a formula without a saved result, a broken file). No real data.

    book = Book()
    book.sheet("Sales", rows([["region", "amount"], ["East", 5]]))
    book.write(tmp_path / "sales.xlsx")
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
FIXED = (2026, 1, 1, 0, 0, 0)


def col(i: int) -> str:
    """Column letters of a column number from 1."""
    s = ""
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def cell(ref: str, v) -> str:
    """One `<c>`: a number, an inline text, or (for a tuple) raw inner XML with a type, like ("str", "<f>..</f><v/>")."""
    if v is None:
        return ""
    if isinstance(v, tuple):
        t, inner = v
        return f'<c r="{ref}"{f" t={quoteattr(t)}" if t else ""}>{inner}</c>'
    if isinstance(v, bool):
        return f'<c r="{ref}" t="b"><v>{int(v)}</v></c>'
    if isinstance(v, (int, float)):
        return f'<c r="{ref}"><v>{v!r}</v></c>'
    return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>'


def rows(values: list[list], start: int = 1, hidden: set[int] = frozenset()) -> str:
    """`<sheetData>` for rows of values, the first at row `start`."""
    out = []
    for n, row in enumerate(values, start):
        cells = "".join(cell(f"{col(i)}{n}", v) for i, v in enumerate(row, 1))
        flag = ' hidden="1"' if n in hidden else ""
        out.append(f'<row r="{n}"{flag}>{cells}</row>')
    return "<sheetData>" + "".join(out) + "</sheetData>"


@dataclass
class Sheet:
    name: str
    body: str = "<sheetData/>"  # what goes inside <worksheet>, after the dimension
    kind: str = "worksheet"  # or chartsheet, dialogsheet, macrosheet
    state: str | None = None  # hidden, veryHidden
    dimension: str | None = None
    tables: list[tuple[str, str]] = field(default_factory=list)  # (name, ref)
    pivot: bool = False


class Book:
    def __init__(self, date1904: bool = False):
        self.sheets: list[Sheet] = []
        self.date1904 = date1904
        self.strings: list[str] | None = None
        self.extra: dict[str, bytes] = {}  # more parts, by name
        self.links: list[str] = []

    def sheet(self, name: str, body: str = "<sheetData/>", **kw) -> Book:
        self.sheets.append(Sheet(name, body, **kw))
        return self

    def parts(self) -> dict[str, str | bytes]:
        files: dict[str, str | bytes] = {
            "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
            "_rels/.rels": f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        }
        rels, entries, n_table = [], [], 0
        folder = {"worksheet": "worksheets", "chartsheet": "chartsheets", "dialogsheet": "dialogsheets"}
        for i, s in enumerate(self.sheets, 1):
            kind = "xlMacrosheet" if s.kind == "macrosheet" else s.kind
            part = f"{folder.get(s.kind, 'macrosheets')}/sheet{i}.xml"
            rels.append(f'<Relationship Id="rId{i}" Type="{REL}/{kind}" Target="{part}"/>')
            state = f" state={quoteattr(s.state)}" if s.state else ""
            entries.append(f'<sheet name={quoteattr(s.name)} sheetId="{i}"{state} r:id="rId{i}"/>')
            root = "worksheet" if s.kind in ("worksheet", "macrosheet", "dialogsheet") else "chartsheet"
            dim = f'<dimension ref="{s.dimension}"/>' if s.dimension else ""
            files[f"xl/{part}"] = f'<{root} xmlns="{MAIN}" xmlns:r="{REL}">{dim}{s.body}</{root}>'
            srels = []
            for name, ref in s.tables:
                n_table += 1
                srels.append(
                    f'<Relationship Id="rT{n_table}" Type="{REL}/table" Target="../tables/table{n_table}.xml"/>'
                )
                files[f"xl/tables/table{n_table}.xml"] = (
                    f'<table xmlns="{MAIN}" id="{n_table}" name={quoteattr(name)} displayName={quoteattr(name)} '
                    f'ref="{ref}"/>'
                )
            if s.pivot:
                srels.append(f'<Relationship Id="rP1" Type="{REL}/pivotTable" Target="../pivotTables/pivot{i}.xml"/>')
                files[f"xl/pivotTables/pivot{i}.xml"] = f'<pivotTableDefinition xmlns="{MAIN}" name="P"/>'
            if srels:
                files[f"xl/{part.rsplit('/', 1)[0]}/_rels/sheet{i}.xml.rels"] = (
                    f'<Relationships xmlns="{PKG}">{"".join(srels)}</Relationships>'
                )
        k = len(self.sheets)
        if self.strings is not None:
            k += 1
            rels.append(f'<Relationship Id="rId{k}" Type="{REL}/sharedStrings" Target="sharedStrings.xml"/>')
            files["xl/sharedStrings.xml"] = (
                f'<sst xmlns="{MAIN}">' + "".join(f"<si><t>{escape(t)}</t></si>" for t in self.strings) + "</sst>"
            )
        for j, target in enumerate(self.links, 1):
            k += 1
            rels.append(
                f'<Relationship Id="rId{k}" Type="{REL}/externalLink" Target="externalLinks/externalLink{j}.xml"/>'
            )
            files[f"xl/externalLinks/externalLink{j}.xml"] = f'<externalLink xmlns="{MAIN}"/>'
            files[f"xl/externalLinks/_rels/externalLink{j}.xml.rels"] = (
                f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/externalLinkPath" '
                f'Target={quoteattr(target)} TargetMode="External"/></Relationships>'
            )
        pr = '<workbookPr date1904="1"/>' if self.date1904 else ""
        files["xl/workbook.xml"] = (
            f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">{pr}<sheets>{"".join(entries)}</sheets></workbook>'
        )
        files["xl/_rels/workbook.xml.rels"] = f'<Relationships xmlns="{PKG}">{"".join(rels)}</Relationships>'
        files.update(self.extra)
        return files

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, body in self.parts().items():
                info = zipfile.ZipInfo(name, FIXED)
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, body.encode() if isinstance(body, str) else body)
        return path
