"""Excel workbooks for the tests, written part by part with the standard library, so a test can build exactly the
case it needs (a hidden sheet, an Excel Table, a formula without a saved result, a broken file). No real data.

    book = Book()
    book.sheet("Sales", rows([["region", "amount"], ["East", 5]]))
    book.write(tmp_path / "sales.xlsx")
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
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


BUILTIN = {"General": 0, "0": 1, "0.00": 2, "#,##0": 3, "#,##0.00": 4, "0%": 9, "0.00%": 10, "mm-dd-yy": 14}
BUILTIN |= {"h:mm": 20, "h:mm:ss": 21, "m/d/yy h:mm": 22, "[h]:mm:ss": 46, "@": 49}
FORMATS = ["General"]  # the number format of each cell style, in order: every book has them all
EPOCH = datetime(1899, 12, 30)


def style(fmt: str) -> int:
    """The style id of a number format (added the first time it is used)."""
    if fmt not in FORMATS:
        FORMATS.append(fmt)
    return FORMATS.index(fmt)


@dataclass
class F:
    """A value with a number format, like F(12.5, '"$"#,##0.00') or F(date(2026, 10, 31), "d mmm yyyy")."""

    value: object
    fmt: str


class E(str):
    """An error value, like E("#N/A")."""


def serial(v) -> float:
    """Excel's number for a date, a time of day or a duration (1900 date system)."""
    if isinstance(v, timedelta):
        return v / timedelta(days=1)
    if isinstance(v, time):
        return (v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6) / 86400
    if not isinstance(v, datetime):
        v = datetime(v.year, v.month, v.day)
    return (v - EPOCH) / timedelta(days=1)


def cell(ref: str, v) -> str:
    """One `<c>`: a number, an inline text, a boolean, an error (E), a value with a format (F), or (for a tuple)
    raw inner XML with a type, like ("str", "<f>..</f><v/>")."""
    s = ""
    if isinstance(v, F):
        s, v = f' s="{style(v.fmt)}"', v.value
    if v is None:
        return f'<c r="{ref}"{s}/>' if s else ""
    if isinstance(v, tuple):
        t, inner = v
        return f'<c r="{ref}"{f" t={quoteattr(t)}" if t else ""}{s}>{inner}</c>'
    if isinstance(v, E):
        return f'<c r="{ref}" t="e"{s}><v>{escape(v)}</v></c>'
    if isinstance(v, bool):
        return f'<c r="{ref}" t="b"{s}><v>{int(v)}</v></c>'
    if isinstance(v, (date, time, timedelta)):
        v = serial(v)
    if isinstance(v, (int, float)):
        return f'<c r="{ref}"{s}><v>{v!r}</v></c>'
    return f'<c r="{ref}" t="inlineStr"{s}><is><t>{escape(str(v))}</t></is></c>'


def styles() -> str:
    custom = {f: 164 + i for i, f in enumerate(f for f in FORMATS if f not in BUILTIN)}
    ids = [BUILTIN.get(f, custom.get(f)) for f in FORMATS]
    fmts = "".join(f"<numFmt numFmtId={quoteattr(str(n))} formatCode={quoteattr(f)}/>" for f, n in custom.items())
    xfs = "".join(
        f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' for n in ids
    )
    return (
        f'<styleSheet xmlns="{MAIN}"><numFmts count="{len(custom)}">{fmts}</numFmts>'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/>'
        '</fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(ids)}">{xfs}</cellXfs></styleSheet>'
    )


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
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>',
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
        k = len(self.sheets) + 1
        rels.append(f'<Relationship Id="rId{k}" Type="{REL}/styles" Target="styles.xml"/>')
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
        files["xl/styles.xml"] = styles()
        sml = "application/vnd.openxmlformats-officedocument.spreadsheetml"
        kinds = {"worksheets/": "worksheet", "chartsheets/": "chartsheet", "sharedStrings": "sharedStrings"}
        kinds |= {"styles": "styles", "tables/": "table"}
        over = "".join(
            f'<Override PartName="/{n}" ContentType="{sml}.{k}+xml"/>'
            for n in files
            for pre, k in kinds.items()
            if n.startswith("xl/" + pre) and n.endswith(".xml")
        )
        files["[Content_Types].xml"] = files["[Content_Types].xml"].replace("</Types>", over + "</Types>")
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
