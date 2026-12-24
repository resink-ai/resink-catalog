"""A deterministic .xlsx writer for the shop's Excel stage (standard library only), with what `xlsx.py` leaves out:
number formats, merged cells, hidden columns and sheets, formulas with (or without) a saved result, errors, the 1904
date system and Excel Tables. Every zip entry has a fixed timestamp, so the same input gives the same bytes.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

FIXED = (2026, 10, 31, 23, 59, 0)
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "application/vnd.openxmlformats-officedocument.spreadsheetml"


@dataclass(frozen=True)
class F:
    """A value shown with a number format (`0.00`, `00000`, `0%`, `[h]:mm`, `yyyy-mm-dd`)."""

    value: object
    fmt: str


@dataclass(frozen=True)
class Formula:
    """A formula and the result Excel saved with it (None: no saved result, as a program that never ran it writes)."""

    expr: str
    cached: object
    fmt: str = "General"


@dataclass(frozen=True)
class Err:
    """An Excel error value (`#N/A`, `#REF!`)."""

    code: str


@dataclass
class Sheet:
    name: str
    rows: list[list]
    merges: list[str] = field(default_factory=list)
    hidden_cols: list[int] = field(default_factory=list)  # 1-based column numbers
    state: str | None = None  # "hidden"
    tables: list[tuple[str, str]] = field(default_factory=list)  # (name, ref), the header is the first row of ref


def col(i: int) -> str:
    """Column letters of a 1-based column number."""
    s = ""
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


class _Styles:
    def __init__(self) -> None:
        self.codes: list[str] = []  # custom number formats, ids 164 and up

    def of(self, fmt: str) -> int:
        """The cellXfs index of a number format (0: General)."""
        if fmt == "General":
            return 0
        if fmt not in self.codes:
            self.codes.append(fmt)
        return self.codes.index(fmt) + 1

    def xml(self) -> str:
        fmts = "".join(f'<numFmt numFmtId="{164 + i}" formatCode={quoteattr(c)}/>' for i, c in enumerate(self.codes))
        xfs = '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' + "".join(
            f'<xf numFmtId="{164 + i}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            for i in range(len(self.codes))
        )
        return (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<styleSheet xmlns="{MAIN}">'
            + (f'<numFmts count="{len(self.codes)}">{fmts}</numFmts>' if self.codes else "")
            + '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            f'<cellXfs count="{len(self.codes) + 1}">{xfs}</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
        )


def serial(v, date1904: bool) -> Decimal:
    """Excel's day number of a date, a date and time, or a duration."""
    if isinstance(v, timedelta):
        return Decimal(v.days) + Decimal(v.seconds) / 86400
    base = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    at = v if isinstance(v, datetime) else datetime(v.year, v.month, v.day)
    d = at - base
    return Decimal(d.days) + Decimal(d.seconds) / 86400


def _number(v) -> str:
    if isinstance(v, Decimal):
        return format(v.normalize(), "f") if v == v.to_integral_value() else format(v, "f")
    return repr(v) if isinstance(v, float) else str(v)


def _cell(ref: str, v, styles: _Styles, date1904: bool) -> str:
    fmt = "General"
    if isinstance(v, F):
        v, fmt = v.value, v.fmt
    if v is None or v == "":
        return ""
    if isinstance(v, Formula):
        s = styles.of(v.fmt)
        attr = f' s="{s}"' if s else ""
        f = f"<f>{escape(v.expr.lstrip('='))}</f>"
        if v.cached is None:
            return f'<c r="{ref}"{attr}>{f}</c>'
        if isinstance(v.cached, Err):
            return f'<c r="{ref}"{attr} t="e">{f}<v>{escape(v.cached.code)}</v></c>'
        if isinstance(v.cached, str):
            return f'<c r="{ref}"{attr} t="str">{f}<v>{escape(v.cached)}</v></c>'
        return f'<c r="{ref}"{attr}>{f}<v>{_number(v.cached)}</v></c>'
    if isinstance(v, Err):
        return f'<c r="{ref}" t="e"><v>{escape(v.code)}</v></c>'
    if isinstance(v, (date, datetime, timedelta)):
        if fmt == "General":
            fmt = "[h]:mm" if isinstance(v, timedelta) else "yyyy-mm-dd"
        return f'<c r="{ref}" s="{styles.of(fmt)}"><v>{_number(serial(v, date1904))}</v></c>'
    if isinstance(v, bool):
        return f'<c r="{ref}" t="b"><v>{int(v)}</v></c>'
    if isinstance(v, (int, float, Decimal)):
        s = styles.of(fmt)
        return f'<c r="{ref}"{f" s={chr(34)}{s}{chr(34)}" if s else ""}><v>{_number(v)}</v></c>'
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>'


def _sheet_xml(sheet: Sheet, styles: _Styles, date1904: bool, table_ids: list[int]) -> str:
    rows = []
    for r, row in enumerate(sheet.rows, start=1):
        cells = "".join(_cell(f"{col(c)}{r}", v, styles, date1904) for c, v in enumerate(row, start=1))
        if cells:
            rows.append(f'<row r="{r}">{cells}</row>')
    cols = "".join(f'<col min="{c}" max="{c}" width="0" hidden="1" customWidth="1"/>' for c in sheet.hidden_cols)
    merges = "".join(f'<mergeCell ref="{m}"/>' for m in sheet.merges)
    parts = "".join(f'<tablePart r:id="rId{i + 1}"/>' for i in range(len(table_ids)))
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
        + (f"<cols>{cols}</cols>" if cols else "")
        + f"<sheetData>{''.join(rows)}</sheetData>"
        + (f'<mergeCells count="{len(sheet.merges)}">{merges}</mergeCells>' if merges else "")
        + (f'<tableParts count="{len(table_ids)}">{parts}</tableParts>' if parts else "")
        + "</worksheet>"
    )


def _table_xml(tid: int, name: str, ref: str, header: list[str]) -> str:
    columns = "".join(f'<tableColumn id="{i + 1}" name={quoteattr(str(h))}/>' for i, h in enumerate(header))
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<table xmlns="{MAIN}" id="{tid}" name="{name}" displayName="{name}" ref="{ref}">'
        f'<autoFilter ref="{ref}"/><tableColumns count="{len(header)}">{columns}</tableColumns>'
        '<tableStyleInfo name="TableStyleMedium2" showRowStripes="1"/></table>'
    )


def write_book(path: Path, sheets: list[Sheet], date1904: bool = False, doctype: bool = False) -> None:
    """Write the workbook. `doctype` puts a DOCTYPE in the workbook part: XML an Excel file never contains."""
    styles = _Styles()
    files: dict[str, str] = {}
    overrides = [("/xl/workbook.xml", f"{CT}.sheet.main+xml"), ("/xl/styles.xml", f"{CT}.styles+xml")]
    tid = 0
    for i, sh in enumerate(sheets, start=1):
        ids = []
        for name, ref in sh.tables:
            tid += 1
            ids.append(tid)
            first_row = int("".join(ch for ch in ref.split(":")[0] if ch.isdigit()))
            files[f"xl/tables/table{tid}.xml"] = _table_xml(tid, name, ref, [str(v) for v in sh.rows[first_row - 1]])
            overrides.append((f"/xl/tables/table{tid}.xml", f"{CT}.table+xml"))
        files[f"xl/worksheets/sheet{i}.xml"] = _sheet_xml(sh, styles, date1904, ids)
        overrides.append((f"/xl/worksheets/sheet{i}.xml", f"{CT}.worksheet+xml"))
        if ids:
            files[f"xl/worksheets/_rels/sheet{i}.xml.rels"] = (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{PKG}">'
                + "".join(
                    f'<Relationship Id="rId{k + 1}" Type="{REL}/table" Target="../tables/table{t}.xml"/>'
                    for k, t in enumerate(ids)
                )
                + "</Relationships>"
            )
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    if doctype:
        head += '<!DOCTYPE workbook [<!ENTITY shop "Fernhill">]>\n'
    files["xl/workbook.xml"] = (
        head
        + f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">'
        + ('<workbookPr date1904="1"/>' if date1904 else "")
        + "<sheets>"
        + "".join(
            f'<sheet name={quoteattr(sh.name)} sheetId="{i}"'
            + (f' state="{sh.state}"' if sh.state else "")
            + f' r:id="rId{i}"/>'
            for i, sh in enumerate(sheets, start=1)
        )
        + "</sheets></workbook>"
    )
    files["xl/_rels/workbook.xml.rels"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{PKG}">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="{REL}/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="{REL}/styles" Target="styles.xml"/></Relationships>'
    )
    files["xl/styles.xml"] = styles.xml()
    files["_rels/.rels"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{PKG}">'
        f'<Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    )
    files["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Override PartName="{p}" ContentType="{t}"/>' for p, t in overrides)
        + "</Types>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ["[Content_Types].xml", "_rels/.rels", *sorted(n for n in files if n.startswith("xl/"))]:
            info = zipfile.ZipInfo(name, FIXED)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, files[name].encode("utf-8"))
