"""The pre-scan of Excel workbooks: what is refused before any cell is read, and what it finds (sheets and their kind,
Excel Tables, merged cells, hidden rows, formulas without a saved result, the counts the cell reader is checked
against). Every workbook here is built by the test; none holds real data."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from xlsx_book import Book, rows

from resink_catalog import xlsx_scan
from resink_catalog.catalog import ImportErrorForUser
from resink_catalog.cli import main
from resink_catalog.readers import ReadError, detect_format, skip_reason
from resink_catalog.xlsx_scan import scan, sheet_members


def members(path: Path) -> dict[str, str | None]:
    return dict(sheet_members(scan(path)))


def test_sheets_their_kind_and_state_and_why_some_are_not_sources(tmp_path):
    book = (
        Book()
        .sheet("Sales", rows([["region", "amount"], ["East", 5], ["West", 7]]))
        .sheet("Old", rows([["a"], [1]]), state="hidden")
        .sheet("Secret", rows([["a"], [1]]), state="veryHidden")
        .sheet("Chart", "", kind="chartsheet")
        .sheet("Macro", "<sheetData/>", kind="macrosheet")
        .sheet("Pivot", rows([["region", "sum"], ["East", 5]]), pivot=True)
        .sheet("Empty")
    )
    m = members(book.write(tmp_path / "b.xlsx"))
    assert list(m) == ["Sales", "Old", "Secret", "Chart", "Macro", "Pivot", "Empty"]
    assert m["Sales"] is None
    assert "hidden in Excel" in m["Old"] and "Unhide" in m["Old"] and "hidden in Excel" in m["Secret"]
    assert m["Chart"].startswith("a chart sheet")
    assert m["Macro"].startswith("a macrosheet")
    assert m["Pivot"].startswith("a pivot table")
    assert m["Empty"] == "the sheet is empty"


def test_counts_rows_and_filled_cells_and_does_not_trust_the_stored_size(tmp_path):
    body = rows([["region", "amount"], ["East", 5], [None, None], ["West", ""], ["North", 2.5]])
    book = Book().sheet("S", body, dimension="A1:B2")  # written wrong, as some programs do
    (s,) = scan(book.write(tmp_path / "b.xlsx")).sheets
    assert (s.rows, s.cells) == (4, 7)  # the empty row and the empty text are not filled
    assert s.dimension == "A1:B2"  # reported, not used


def test_a_cell_that_refers_to_an_empty_shared_string_is_not_filled(tmp_path):
    book = Book()
    book.strings = ["name", ""]
    book.sheet("S", '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row></sheetData>')
    (s,) = scan(book.write(tmp_path / "b.xlsx")).sheets
    assert (s.rows, s.cells) == (1, 1)


def test_a_formula_returning_empty_text_has_a_saved_result_and_one_without_stops_only_its_sheet(tmp_path):
    empty_text = ("str", '<f>IF(A2="","",A2)</f><v></v>')
    no_v = ("", "<f>SUM(A1:A2)</f>")
    book = (
        Book()
        .sheet("Fine", rows([["a", "b"], [1, empty_text], [2, ("str", "<f>A3</f><v>2</v>")]]))
        .sheet("Unsaved", rows([["a", "b"], [1, no_v]]))
    )
    path = book.write(tmp_path / "b.xlsx")
    fine, unsaved = scan(path).sheets
    assert fine.no_result == [] and (fine.rows, fine.cells) == (3, 5)
    assert unsaved.no_result == ["B2"]
    assert members(path)["Fine"] is None  # the workbook is not refused


def test_merged_cells_hidden_rows_and_columns_and_the_1904_date_system(tmp_path):
    body = (
        rows([["region", "amount"], ["East", 1], [None, 2], ["West", 3]], hidden={3})
        + '<mergeCells count="1"><mergeCell ref="A2:A3"/></mergeCells>'
    )
    body = '<cols><col min="3" max="4" hidden="1"/></cols>' + body
    book = Book(date1904=True).sheet("S", body)
    b = scan(book.write(tmp_path / "b.xlsx"))
    (s,) = b.sheets
    assert b.date1904 is True
    assert s.merged == ["A2:A3"] and s.hidden_rows == [3] and s.hidden_cols == [(3, 4)]


def test_one_excel_table_alone_keeps_the_sheet_as_the_source(tmp_path):
    data = [["Stock list"], [], ["sku", "qty"], ["A1", 3], ["B2", 4]]
    plain = Book().sheet("Stock", rows(data))
    table = Book().sheet("Stock", rows(data), tables=[("StockTable", "A3:B5")])
    assert list(members(plain.write(tmp_path / "plain.xlsx"))) == ["Stock"]
    # the same sheet after Format as Table: the same source, so the data set keeps its identity
    assert members(table.write(tmp_path / "table.xlsx")) == {"Stock": None}
    (s,) = scan(tmp_path / "table.xlsx").sheets
    assert [t.name for t in s.tables] == ["StockTable"] and s.outside_tables == 0  # a title line is not substance


def test_several_excel_tables_on_a_sheet_are_one_source_each_and_cells_outside_wait(tmp_path):
    data = [["sku", "qty", None, "city", "n"], ["A1", 3, None, "Oslo", 1], ["B2", 4, None, "Rome", 2]]
    tables = [("Stock", "A1:B3"), ("Cities", "D1:E3")]
    alone = Book().sheet("S", rows(data), tables=tables)
    assert members(alone.write(tmp_path / "a.xlsx")) == {"S/Stock": None, "S/Cities": None}
    extra = Book().sheet("S", rows([*data, [], ["note", "checked"]]), tables=tables)
    m = members(extra.write(tmp_path / "b.xlsx"))
    assert m["S/Stock"] == m["S/Cities"] is None
    assert m["S"].startswith("2 filled cells outside its Excel Tables")


def test_macros_and_links_to_other_workbooks_are_found_and_nothing_is_followed(tmp_path):
    book = Book().sheet("S", rows([["a"], [1]]))
    book.links = ["file:///C:/elsewhere/prices.xlsx"]
    book.extra["xl/vbaProject.bin"] = b"\x00" * 16
    b = scan(book.write(tmp_path / "b.xlsm"))
    assert b.macros is True and b.links == ["file:///C:/elsewhere/prices.xlsx"]


def test_a_password_protected_file_is_refused_with_how_to_remove_the_password(tmp_path):
    f = tmp_path / "locked.xlsx"
    f.write_bytes(xlsx_scan.OLE_MAGIC + b"\x00" * 100 + xlsx_scan.ENCRYPTED + b"\x00" * 100)
    with pytest.raises(ReadError, match="protected by a password: open it in Excel, remove the password"):
        scan(f)
    g = tmp_path / "old.xlsx"
    g.write_bytes(xlsx_scan.OLE_MAGIC + b"\x00" * 200)
    with pytest.raises(ReadError, match="an Excel 97-2003 workbook with an .xlsx name"):
        scan(g)


def test_a_file_still_being_saved_is_refused(tmp_path):
    whole = Book().sheet("S", rows([["a"], [1]])).write(tmp_path / "whole.xlsx").read_bytes()
    f = tmp_path / "half.xlsx"
    f.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(ReadError, match="is not a complete Excel file .*import it again when it is saved"):
        scan(f)
    (tmp_path / "zero.xlsx").write_bytes(b"")
    with pytest.raises(ReadError, match="not a complete Excel file"):
        scan(tmp_path / "zero.xlsx")


def test_a_file_built_to_fill_the_disk_is_refused_before_it_is_unpacked(tmp_path, monkeypatch):
    monkeypatch.setattr(xlsx_scan, "MAX_PART", 1 << 20)
    book = Book().sheet("S", rows([["a"], [1]]))
    book.extra["xl/media/fill.xml"] = b"<a>" + b"x" * (2 << 20) + b"</a>"  # packs to a few kB
    path = book.write(tmp_path / "bomb.xlsx")
    assert path.stat().st_size < 50_000
    with pytest.raises(ReadError, match="unpacks to more than"):
        scan(path)


def test_a_part_whose_directory_understates_its_size_is_stopped_while_unpacking(tmp_path, monkeypatch):
    book = Book().sheet("S", rows([["a"], [1]]))
    book.extra["xl/media/fill.xml"] = b"<a>" + b"x" * (2 << 20) + b"</a>"
    with zipfile.ZipFile(book.write(tmp_path / "b.xlsx")) as z:
        reader = xlsx_scan._Reader(z, "b.xlsx")  # the directory passed (as a crafted one would)
        monkeypatch.setattr(xlsx_scan, "MAX_PART", 1 << 20)
        with pytest.raises(ReadError, match="unpacks to more than"):
            reader.parse("xl/media/fill.xml")


@pytest.mark.parametrize(
    "xml",
    [
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY e "x">]><a>&e;</a>',
        b'<?xml version="1.0"?><!DOCTYPE a SYSTEM "http://example.com/a.dtd"><a/>',
    ],
)
def test_xml_with_a_document_type_is_refused_also_in_parts_no_reader_looks_at(tmp_path, xml):
    book = Book().sheet("S", rows([["a"], [1]]))
    book.extra["docProps/custom.xml"] = xml
    with pytest.raises(ReadError, match="contains XML that an Excel file never contains"):
        scan(book.write(tmp_path / "b.xlsx"))


def test_a_zip_without_a_workbook_is_refused(tmp_path):
    f = tmp_path / "notes.xlsx"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", "<document/>")
    with pytest.raises(ReadError, match="has no workbook in it"):
        scan(f)


def test_suffixes_lock_files_and_the_old_formats():
    assert detect_format(Path("a.xlsx")) == "xlsx" and detect_format(Path("B.XLSM")) == "xlsx"
    assert detect_format(Path("~$a.xlsx")) is None
    assert "Excel 97-2003" in skip_reason(Path("a.xls"))
    assert "binary Excel workbook" in skip_reason(Path("a.xlsb"))
    assert "OpenDocument" in skip_reason(Path("a.ods"))


def test_add_folder_proposes_each_sheet_says_why_some_are_left_out_and_ignores_lock_files(tmp_path, catalog):
    root = tmp_path / "data"
    Book().sheet("Sales", rows([["a"], [1]])).sheet("Old", rows([["a"], [1]]), state="hidden").write(
        root / "Shop Book.xlsx"
    )
    (root / "~$Shop Book.xlsx").write_bytes(b"\x00" * 165)
    (root / "plain.csv").write_text("a,b\n1,2\n")
    report = catalog.add_folder_report(root)
    by = {(Path(s["path"]).name, s["member"]): s for s in report["sources"]}
    assert set(by) == {("Shop Book.xlsx", "Sales"), ("Shop Book.xlsx", "Old"), ("plain.csv", "")}
    assert by[("Shop Book.xlsx", "Sales")]["status"] == "proposed"
    assert by[("Shop Book.xlsx", "Old")]["status"] == "skipped"
    assert by[("Shop Book.xlsx", "Sales")]["target_table"] == "shop_book.shop_book"
    assert "hidden in Excel" in by[("Shop Book.xlsx", "Old")]["error"]
    assert report["ignored"] == {"(Excel lock files: the workbook is open in Excel)": 1}
    assert sorted(r.table for r in catalog.import_folder(root)) == ["data.plain", "shop_book.shop_book"]


def test_a_broken_workbook_in_a_folder_is_one_skipped_source_with_the_reason(tmp_path, catalog):
    root = tmp_path / "data"
    root.mkdir()
    (root / "half.xlsx").write_bytes(b"PK\x03\x04broken")
    (s,) = catalog.add_folder_report(root)["sources"]
    assert (s["member"], s["status"]) == ("", "skipped") and "not a complete Excel file" in s["error"]


def test_one_workbook_is_imported_as_a_whole_not_as_one_file(tmp_path, catalog, capsys):
    path = Book().sheet("S", rows([["a"], [1]])).write(tmp_path / "b.xlsx")
    with pytest.raises(ImportErrorForUser, match="is an Excel workbook: it has one table per sheet, so import it as a"):
        catalog.import_file(path)  # one result per sheet: import_workbook (tests/test_one_workbook.py)
    assert main(["import", str(path), "--home", str(tmp_path / "h")]) == 0
    assert "b.xlsx: 1 sheet imported" in capsys.readouterr().out


def test_a_strict_open_xml_workbook_is_refused_with_what_to_do(tmp_path):
    book = Book().sheet("S", rows([["a"], [1]]))
    parts = book.parts()
    for name in ("xl/workbook.xml", "xl/worksheets/sheet1.xml"):
        parts[name] = (
            parts[name]
            .replace(
                "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                "http://purl.oclc.org/ooxml/spreadsheetml/main",
            )
            .replace(
                "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
                "http://purl.oclc.org/ooxml/officeDocument/relationships",
            )
        )
    f = tmp_path / "strict.xlsx"
    with zipfile.ZipFile(f, "w") as z:
        for name, body in parts.items():
            z.writestr(name, body)
    with pytest.raises(ReadError, match="Strict Open XML Spreadsheet.*save it as an Excel Workbook"):
        scan(f)


def test_a_sheet_whose_part_is_missing_is_not_called_empty(tmp_path):
    parts = Book().sheet("A", rows([["a"], [1]])).sheet("B", rows([["b"], [2]])).parts()
    del parts["xl/worksheets/sheet2.xml"]
    f = tmp_path / "damaged.xlsx"
    with zipfile.ZipFile(f, "w") as z:
        for name, body in parts.items():
            z.writestr(name, body)
    m = members(f)
    assert m["A"] is None
    assert m["B"].startswith("listed in the workbook, but its cells are not in the file (the file is damaged)")
