"""The shop's own Excel workbooks (the Excel stage of the shop test), made from the ledger with `workbook.py`.

What a shop keeps in Excel, with what Excel files hold that CSV files do not:
- `orders_2026-10.xlsx`: October's orders as of 31 October noon (the same orders as the stage 1 CSV export): a merged
  title over the header, real date-times, Postcode as a number shown `00000`, money formats, a hidden column, and a
  Total row of `SUM` formulas with their saved results.
- `sales_2026.xlsx`: a cover sheet, one sheet of daily sales per month (`Aug 2026`, `Sep 2026`, `Oct 2026`), the
  product list as an Excel Table, a hidden sheet of lists, and a Targets sheet with two blocks side by side.
- `stock.xlsx` and `stock_1904.xlsx` (the same, in the 1904 date system of old Mac workbooks): a category merged down
  its rows, codes shown `00000`, a margin in percent, a restock time `[h]:mm` above 24 hours, a 16-digit supplier
  account typed as a number, `#N/A` in a text column, `#REF!` in a number column, `=0.1+0.2`, and a date.
- `daily_2026.xlsx`: daily sales on sheets named by the month alone (`Aug`, `Sep`, `Oct`), each with a Total row
  of `SUM` formulas, and a notes sheet: the year is only in the workbook's name.
- `monthly/`: a workbook per month (`orders_2026-08.xlsx` to `-10`), one sheet of orders each, with a Total row; the
  September export runs to 3 October, so those orders are in two workbooks, and October's sheet is named otherwise.
- `named/`: `sales_Aug.xlsx`, `sales_Sep.xlsx`, `sales_Oct.xlsx` (the month alone in the file's name, the year only in
  the dates), and `sales_marketing.xlsx` with the same columns, which names no month.
- `refused/`: files no import may read as data: a truncated copy, a workbook part with a DOCTYPE, an encrypted file
  (an OLE container), Excel's `~$` lock file, and a sheet whose formula has no saved result next to a good sheet.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .ledger import STOCK_COUNT_AT, Ledger, local, stock_at
from .workbook import Err, F, Formula, Sheet, col, write_book

MONEY = "#,##0.00"
ORDERS_FROM, ORDERS_UNTIL = datetime(2026, 10, 1), datetime(2026, 10, 31, 12)  # shop-local, as the CSV export
SALES_MONTHS = [("Aug 2026", 2026, 8), ("Sep 2026", 2026, 9), ("Oct 2026", 2026, 10)]
TEA_SUPPLIER = "Teehaus Müller GmbH"
RESTOCK = {TEA_SUPPLIER: timedelta(hours=27, minutes=30), "Céramique Dupré SARL": timedelta(hours=50)}
ACCOUNT = {TEA_SUPPLIER: 4000123412341234.0, "Céramique Dupré SARL": 4000567856785678.0}  # typed as numbers
WEIGHT_KG = {"00412": "0.1+0.2"}  # a formula, the rest are typed in
WEIGHT = {"Tea": 0.1, "Teaware": 0.8}
NOT_AVAILABLE_SKU = "02210"  # its Supplier cell holds #N/A
BROKEN_REF_SKU = "05012"  # its Reorder level cell holds #REF!
COUNTED = date(2026, 10, 31)


def _utc(naive_local: datetime) -> datetime:
    return local(naive_local).astimezone(timezone.utc)


def october_orders(ledger: Ledger) -> list:
    start, end = _utc(ORDERS_FROM), _utc(ORDERS_UNTIL)
    return [o for o in ledger.orders if start <= o.created < end]


def orders_book(ledger: Ledger, path: Path) -> None:
    orders = october_orders(ledger)
    header = ["Order", "Created", "Email", "Postcode", "Subtotal", "Shipping", "Tax", "Total", "Packed by"]
    rows: list[list] = [["Fernhill Tea Co. - orders, October 2026"], header]
    for i, o in enumerate(orders):
        rows.append(
            [
                o.name,
                F(o.created_local.replace(tzinfo=None), "yyyy-mm-dd hh:mm"),
                o.customer.email,
                F(int(o.customer.zip), "00000"),
                F(o.subtotal, MONEY),
                F(o.shipping, MONEY),
                F(o.tax, MONEY),
                F(o.total, MONEY),
                "Sam" if i % 3 else "Robin",
            ]
        )
    last = len(rows)
    total = ["Total", None, None, None]
    for c, attr in zip("EFGH", ("subtotal", "shipping", "tax", "total"), strict=True):
        total.append(Formula(f"SUM({c}3:{c}{last})", sum((getattr(o, attr) for o in orders), Decimal(0)), MONEY))
    rows.append(total)
    write_book(path, [Sheet("Orders", rows, merges=[f"A1:{col(len(header))}1"], hidden_cols=[len(header)])])


def daily_sales(ledger: Ledger, year: int, month: int) -> list[tuple[date, int, Decimal]]:
    """(day, orders created that shop-local day, their Total) for every day of the month, days without orders too."""
    by = defaultdict(lambda: [0, Decimal("0.00")])
    for o in ledger.orders:
        d = o.created_local.date()
        if (d.year, d.month) == (year, month):
            by[d][0] += 1
            by[d][1] += o.total
    days, d = [], date(year, month, 1)
    while d.month == month:
        days.append((d, *by[d]))
        d += timedelta(days=1)
    return days


def sales_book(ledger: Ledger, path: Path) -> None:
    sheets = [Sheet("Cover", [["Fernhill Tea Co."], ["Daily sales 2026"], [], ["Prepared by the shop, 1 November"]])]
    for name, year, month in SALES_MONTHS:
        rows: list[list] = [["Date", "Orders", "Total"]]
        rows += [[F(d, "yyyy-mm-dd"), n, F(t, MONEY)] for d, n, t in daily_sales(ledger, year, month)]
        sheets.append(Sheet(name, rows))
    products = [["SKU", "Product", "Price"]] + [[p.sku, p.name, F(p.price, MONEY)] for p in ledger.products]
    sheets.append(Sheet("Products", products, tables=[("Products", f"A1:C{len(products)}")]))
    sheets.append(Sheet("Lists", [["Supplier"], *[[s] for s in sorted({p.supplier for p in ledger.products})]]))
    sheets[-1].state = "hidden"
    targets = [
        ["Month", "Target", None, "Channel", "Share"],
        ["2026-08", F(Decimal("3000.00"), MONEY), None, "Shop", F(0.85, "0%")],
        ["2026-09", F(Decimal("3200.00"), MONEY), None, "Wholesale", F(0.15, "0%")],
        ["2026-10", F(Decimal("3500.00"), MONEY)],
    ]
    sheets.append(Sheet("Targets", targets))
    write_book(path, sheets)


def stock_rows(ledger: Ledger) -> tuple[list[list], list[str]]:
    level = stock_at(ledger, STOCK_COUNT_AT)
    header = [
        "Category",
        "SKU",
        "Product",
        "On hand",
        "Reorder level",
        "Unit cost",
        "Margin",
        "Restock time",
        "Supplier",
        "Supplier account",
        "Weight kg",
        "Counted",
    ]
    rows: list[list] = [header]
    merges, first = [], {}
    for p in ledger.products:
        cat = "Tea" if p.supplier == TEA_SUPPLIER else "Teaware"
        r = len(rows) + 1
        if cat not in first:
            first[cat] = r
        rows.append(
            [
                cat if first[cat] == r else None,
                F(int(p.sku), "00000"),
                p.name,
                level[p.sku],
                Err("#REF!") if p.sku == BROKEN_REF_SKU else p.reorder_level,
                F(p.unit_cost, "0.00"),
                F(float((p.price - p.unit_cost) / p.price), "0%"),
                RESTOCK[p.supplier],
                Err("#N/A") if p.sku == NOT_AVAILABLE_SKU else p.supplier,
                F(ACCOUNT[p.supplier], "0"),
                Formula(f"={WEIGHT_KG[p.sku]}", 0.1 + 0.2, "0.0") if p.sku in WEIGHT_KG else F(WEIGHT[cat], "0.0"),
                COUNTED,
            ]
        )
    starts = sorted(first.values()) + [len(rows) + 1]
    merges = [f"A{a}:A{b - 1}" for a, b in zip(starts, starts[1:], strict=False) if b - 1 > a]
    return rows, merges


def stock_book(ledger: Ledger, path: Path, date1904: bool = False) -> None:
    rows, merges = stock_rows(ledger)
    write_book(path, [Sheet("Stock", rows, merges=merges)], date1904=date1904)


OLE = bytes.fromhex("D0CF11E0A1B11AE1")


def refused(ledger: Ledger, folder: Path, stock: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    data = stock.read_bytes()
    out = []
    (t := folder / "stock_truncated.xlsx").write_bytes(data[: len(data) // 2])
    out.append(t)
    write_book(d := folder / "stock_doctype.xlsx", [Sheet("Stock", stock_rows(ledger)[0])], doctype=True)
    out.append(d)
    # an encrypted workbook is an OLE container (EncryptionInfo and EncryptedPackage), whatever its name says
    (e := folder / "stock_encrypted.xlsx").write_bytes(
        OLE + b"\0" * 504 + "EncryptionInfo EncryptedPackage".encode("utf-16-le").ljust(3584, b"\0")
    )
    out.append(e)
    # Excel's lock file of an open workbook: 165 bytes, the user's name, nothing else
    (k := folder / "~$stock.xlsx").write_bytes(bytes([5]) + b"Robin".ljust(53, b" ") + b"\0" * 111)
    out.append(k)
    prices = [["SKU", "Price", "Price with tax"]] + [
        [p.sku, F(p.price, MONEY), Formula(f"B{i + 2}*1.08", None, MONEY)] for i, p in enumerate(ledger.products)
    ]
    suppliers = [["Supplier"], *[[s] for s in sorted({p.supplier for p in ledger.products})]]
    write_book(n := folder / "prices_not_calculated.xlsx", [Sheet("Prices", prices), Sheet("Suppliers", suppliers)])
    out.append(n)
    return out


MONTHLY = {  # a workbook per month, as the shop saves its order exports: the windows of the CSV exports
    "orders_2026-08.xlsx": ("orders_export_2026-08.csv", "Orders"),
    "orders_2026-09.xlsx": ("orders_export_2026-09.csv", "Orders"),  # 1-3 October again, as the CSV export has
    "orders_2026-10.xlsx": ("orders_export_2026-10.csv", "Orders Oct"),  # the sheet named otherwise this month
}
MONTH_SHEETS = [("Aug", 8), ("Sep", 9), ("Oct", 10)]  # sheets named by the month alone; the year is in the name


def monthly_books(ledger: Ledger, folder: Path) -> list[Path]:
    """`monthly/`: one workbook per month, one sheet of orders each, with a Total row of SUM formulas."""
    from .exports import ORDER_EXPORTS

    out = []
    for name, (export, sheet) in MONTHLY.items():
        spec = ORDER_EXPORTS[export]
        start, end = _utc(spec["start"]), _utc(spec["end"])
        orders = [o for o in ledger.orders if start <= o.created < end]
        rows: list[list] = [["Order", "Created", "Email", "Subtotal", "Shipping", "Tax", "Total"]]
        for o in orders:
            rows.append(
                [
                    o.name,
                    F(o.created_local.replace(tzinfo=None), "yyyy-mm-dd hh:mm"),
                    o.customer.email,
                    *(F(getattr(o, a), MONEY) for a in ("subtotal", "shipping", "tax", "total")),
                ]
            )
        last = len(rows)
        total: list = ["Total", None, None]
        for c, a in zip("DEFG", ("subtotal", "shipping", "tax", "total"), strict=True):
            total.append(Formula(f"SUM({c}2:{c}{last})", sum((getattr(o, a) for o in orders), Decimal(0)), MONEY))
        rows.append(total)
        write_book(folder / name, [Sheet(sheet, rows)])
        out.append(folder / name)
    return out


def month_sheets_book(ledger: Ledger, path: Path) -> None:
    """`daily_2026.xlsx`: daily sales on sheets named Aug, Sep and Oct, each with a Total row, and a notes sheet."""
    sheets = [Sheet("Notes", [["Daily sales"], ["The year is in the file name"]])]
    for name, month in MONTH_SHEETS:
        days = daily_sales(ledger, 2026, month)
        rows: list[list] = [["Day", "Orders", "Total"]]
        rows += [[F(d, "yyyy-mm-dd"), n, F(t, MONEY)] for d, n, t in days]
        last = len(rows)
        rows.append(
            [
                "Total",
                Formula(f"SUM(B2:B{last})", sum(n for _, n, _ in days)),
                Formula(f"SUM(C2:C{last})", sum((t for _, _, t in days), Decimal(0)), MONEY),
            ]
        )
        sheets.append(Sheet(name, rows))
    write_book(path, sheets)


def named_books(ledger: Ledger, folder: Path) -> list[Path]:
    """`named/`: a workbook per month named by the month alone (`sales_Aug.xlsx`; the year only in the dates), and
    `sales_marketing.xlsx` beside them, with the same columns: no month, a table of its own."""
    out = []
    for name, month in MONTH_SHEETS:
        rows: list[list] = [["Day", "Orders", "Total"]]
        rows += [[F(d, "yyyy-mm-dd"), n, F(t, MONEY)] for d, n, t in daily_sales(ledger, 2026, month)]
        write_book(folder / f"sales_{name}.xlsx", [Sheet("Sales", rows)])
        out.append(folder / f"sales_{name}.xlsx")
    spend = [["Day", "Orders", "Total"], [F(date(2026, 9, 1), "yyyy-mm-dd"), 0, F(Decimal("120.00"), MONEY)]]
    write_book(folder / "sales_marketing.xlsx", [Sheet("Sales", spend)])
    return [*out, folder / "sales_marketing.xlsx"]


def write_excel(ledger: Ledger, out: Path) -> list[Path]:
    """Write the shop's workbooks to `out` (the `excel` folder). Returns the files written."""
    out.mkdir(parents=True, exist_ok=True)
    orders_book(ledger, out / "orders_2026-10.xlsx")
    sales_book(ledger, out / "sales_2026.xlsx")
    stock_book(ledger, out / "stock.xlsx")
    stock_book(ledger, out / "stock_1904.xlsx", date1904=True)
    month_sheets_book(ledger, out / "daily_2026.xlsx")
    files = [out / n for n in ("orders_2026-10.xlsx", "sales_2026.xlsx", "stock.xlsx", "stock_1904.xlsx")]
    files += [out / "daily_2026.xlsx", *monthly_books(ledger, out / "monthly"), *named_books(ledger, out / "named")]
    return files + refused(ledger, out / "refused", out / "stock.xlsx")
