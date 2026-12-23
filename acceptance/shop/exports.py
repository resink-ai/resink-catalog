"""Render the ledger as the files a shop owner would download. Each function documents the trouble it puts in.

Two stages:
- stage 1, as the owner has it on 1 November 2026 08:00: orders for August, September (exported with an overlap
  into October) and October (exported at noon on 31 October, so it misses that afternoon), Stripe and bank for
  August to October, the stock list (Excel, and the CSV saved from it), the customer list, a daily sales report;
- stage 2, on 2 December 2026: the October orders file replaced in place by a corrected export, and the November
  files for orders, Stripe and bank added (the bank renamed a column, the order export started to carry ZIP+4 codes).
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .ledger import BY_SKU, STOCK_COUNT_AT, Ledger, Order, local, shop_tz, stock_at
from .xlsx import Bold, Money, write_xlsx

PROVINCES = {
    "MA": "Massachusetts", "RI": "Rhode Island", "CT": "Connecticut", "NJ": "New Jersey", "VT": "Vermont",
    "ME": "Maine", "NY": "New York", "PA": "Pennsylvania", "MD": "Maryland",
}  # fmt: skip

STAGE1_AT = local(datetime(2026, 11, 1, 8, 0)).astimezone(timezone.utc)
STAGE2_AT = local(datetime(2026, 12, 2, 10, 0)).astimezone(timezone.utc)


def utc(naive_local: datetime) -> datetime:
    return local(naive_local).astimezone(timezone.utc)


# What each order export holds: orders created in [start, end) local time, with their state as of `as_of`.
ORDER_EXPORTS = {
    "orders_export_2026-08.csv": dict(start=datetime(2026, 8, 1), end=datetime(2026, 9, 1),
                                      as_of=utc(datetime(2026, 9, 2, 10, 0)), stage=1),
    # "last 30 days" taken on 3 October: September plus 1-3 October, which the October file has again
    "orders_export_2026-09.csv": dict(start=datetime(2026, 9, 1), end=datetime(2026, 10, 3, 16, 0),
                                      as_of=utc(datetime(2026, 10, 3, 16, 0)), stage=1),
    # exported at noon on 31 October: that afternoon's orders and later refunds are missing
    "orders_export_2026-10.csv": dict(start=datetime(2026, 10, 1), end=datetime(2026, 10, 31, 12, 0),
                                      as_of=utc(datetime(2026, 10, 31, 12, 0)), stage=1),
    # the corrected October export (same file name, replaces the one above in stage 2)
    "orders_export_2026-10.csv#corrected": dict(start=datetime(2026, 10, 1), end=datetime(2026, 11, 1),
                                                as_of=utc(datetime(2026, 11, 3, 10, 0)), stage=2),
    "orders_export_2026-11.csv": dict(start=datetime(2026, 11, 1), end=datetime(2026, 12, 1),
                                      as_of=utc(datetime(2026, 12, 2, 10, 0)), stage=2),
}  # fmt: skip

ORDER_COLUMNS = [
    "Name", "Email", "Financial Status", "Paid at", "Fulfillment Status", "Fulfilled at", "Accepts Marketing",
    "Currency", "Subtotal", "Shipping", "Taxes", "Total", "Discount Code", "Discount Amount", "Shipping Method",
    "Created at", "Lineitem quantity", "Lineitem name", "Lineitem price", "Lineitem compare at price", "Lineitem sku",
    "Lineitem requires shipping", "Lineitem taxable", "Lineitem fulfillment status", "Billing Name", "Billing Street",
    "Billing Address1", "Billing Address2", "Billing Company", "Billing City", "Billing Zip", "Billing Province",
    "Billing Country", "Billing Phone", "Shipping Name", "Shipping Street", "Shipping Address1", "Shipping Address2",
    "Shipping Company", "Shipping City", "Shipping Zip", "Shipping Province", "Shipping Country", "Shipping Phone",
    "Notes", "Note Attributes", "Cancelled at", "Payment Method", "Payment Reference", "Refunded Amount", "Vendor",
    "Outstanding Balance", "Employee", "Location", "Device ID", "Id", "Tags", "Risk Level", "Source",
    "Lineitem discount", "Tax 1 Name", "Tax 1 Value", "Tax 2 Name", "Tax 2 Value", "Tax 3 Name", "Tax 3 Value",
    "Tax 4 Name", "Tax 4 Value", "Tax 5 Name", "Tax 5 Value", "Phone", "Receipt Number", "Duties",
    "Billing Province Name", "Shipping Province Name", "Payment ID", "Payment Terms Name", "Next Payment Due At",
    "Payment References",
]  # fmt: skip

STRIPE_COLUMNS = [
    "automatic_payout_id", "automatic_payout_effective_at", "balance_transaction_id", "created_utc",
    "available_on_utc", "currency", "gross", "fee", "net", "reporting_category", "source_id", "description",
    "customer_facing_amount", "customer_facing_currency", "customer_email", "charge_id",
]  # fmt: skip

CUSTOMER_COLUMNS = [
    "Customer ID", "First Name", "Last Name", "Email", "Accepts Email Marketing", "Default Address Company",
    "Default Address Address1", "Default Address Address2", "Default Address City", "Default Address Province Code",
    "Default Address Country Code", "Default Address Zip", "Default Address Phone", "Phone", "Accepts SMS Marketing",
    "Total Spent", "Total Orders", "Note", "Tax Exempt", "Tags",
]  # fmt: skip

SALES_COLUMNS = ["Day", "Orders", "Gross sales", "Discounts", "Returns", "Net sales", "Shipping", "Taxes",
                 "Total sales"]  # fmt: skip


def shop_time(t: datetime) -> str:
    """Shopify's export format: `2026-08-03 14:22:05 -0400`, shop local time with its offset."""
    lt = t.astimezone(shop_tz(t))
    return lt.strftime("%Y-%m-%d %H:%M:%S %z")


def uses_zip4(o: Order) -> bool:
    """From November the checkout keeps ZIP+4 when the customer types it (about half of them do)."""
    return o.created_local.date() >= date(2026, 11, 1) and int(o.customer.customer_id[-1]) % 2 == 0


def order_zip(o: Order) -> str:
    return f"{o.customer.zip}-{o.customer.zip4}" if uses_zip4(o) else o.customer.zip


def orders_in(ledger: Ledger, spec: dict) -> list[Order]:
    s, e = local(spec["start"]).astimezone(timezone.utc), local(spec["end"]).astimezone(timezone.utc)
    return [o for o in ledger.orders if s <= o.created < e and o.created <= spec["as_of"]]


def order_rows(ledger: Ledger, spec: dict) -> list[dict]:
    """One row per line item, newest order first; order-level fields only on an order's first row (as Shopify does)."""
    as_of = spec["as_of"]
    out = []
    for o in sorted(orders_in(ledger, spec), key=lambda o: -o.number):
        refunded = o.refunded(as_of)
        cancelled = o.cancelled_at is not None and o.cancelled_at <= as_of
        fulfilled_at = o.created + timedelta(hours=20)
        fulfilled = not cancelled and fulfilled_at <= as_of
        c = o.customer
        zip_ = order_zip(o)
        for i, ln in enumerate(o.lines):
            p = BY_SKU[ln.sku]
            row = dict.fromkeys(ORDER_COLUMNS, "")
            row.update({
                "Name": o.name, "Email": c.email,
                "Lineitem quantity": str(ln.qty), "Lineitem name": p.name, "Lineitem price": f"{ln.price}",
                "Lineitem sku": ln.sku, "Lineitem requires shipping": "true", "Lineitem taxable": "true",
                "Lineitem fulfillment status": "fulfilled" if fulfilled else "pending",
                "Vendor": "Fernhill Tea Co." if p.supplier.startswith("Teehaus") else "Dupré Ceramics",
                "Lineitem discount": "0.00",
            })  # fmt: skip
            if i == 0:
                row.update({
                    "Financial Status": o.financial_status(as_of), "Paid at": shop_time(o.created),
                    "Fulfillment Status": "fulfilled" if fulfilled else "unfulfilled",
                    "Fulfilled at": shop_time(fulfilled_at) if fulfilled else "",
                    "Accepts Marketing": "yes" if c.accepts_email else "no", "Currency": "USD",
                    "Subtotal": f"{o.subtotal}", "Shipping": f"{o.shipping}", "Taxes": f"{o.tax}",
                    "Total": f"{o.total}", "Discount Code": o.discount_code, "Discount Amount": f"{o.discount}",
                    "Shipping Method": "Free Shipping" if o.shipping == 0 else "Standard Shipping",
                    "Created at": shop_time(o.created),
                    "Billing Name": c.name, "Billing Street": f"{c.address1} {c.address2}".strip(),
                    "Billing Address1": c.address1, "Billing Address2": c.address2, "Billing City": c.city,
                    "Billing Zip": zip_, "Billing Province": c.province, "Billing Country": "US",
                    "Billing Phone": c.phone,
                    "Shipping Name": c.name, "Shipping Street": f"{c.address1} {c.address2}".strip(),
                    "Shipping Address1": c.address1, "Shipping Address2": c.address2, "Shipping City": c.city,
                    "Shipping Zip": zip_, "Shipping Province": c.province, "Shipping Country": "US",
                    "Shipping Phone": c.phone,
                    "Cancelled at": shop_time(o.cancelled_at) if cancelled else "",
                    "Payment Method": "Stripe", "Payment Reference": f"c{o.order_id}.1",
                    "Refunded Amount": f"{refunded}", "Outstanding Balance": "0.00", "Id": o.order_id,
                    "Risk Level": "Low", "Source": "web", "Tax 1 Name": "Sales Tax 8%", "Tax 1 Value": f"{o.tax}",
                    "Phone": c.phone, "Billing Province Name": PROVINCES[c.province],
                    "Shipping Province Name": PROVINCES[c.province], "Payment ID": f"c{o.order_id}.1",
                    "Payment References": " + ".join([o.charge_id] + [r.refund_id for r in o.refunds
                                                                       if r.at <= as_of]),
                })  # fmt: skip
            out.append(row)
    return out


def _csv(rows: list[list[str]], delimiter=",", lineterminator="\n") -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator=lineterminator, quoting=csv.QUOTE_MINIMAL)
    w.writerows(rows)
    return buf.getvalue()


def write_orders(ledger: Ledger, path: Path, spec: dict) -> None:
    rows = order_rows(ledger, spec)
    path.write_text(_csv([ORDER_COLUMNS] + [[r[c] for c in ORDER_COLUMNS] for r in rows]), encoding="utf-8")


def stripe_rows(ledger: Ledger, month: str) -> list[list[str]]:
    """Itemized payout reconciliation for the payouts that arrived in `month` (UTC dates), oldest first."""
    out = []
    for p in ledger.payouts:
        if p.on.strftime("%Y-%m") != month:
            continue
        for t in p.txns:
            out.append([
                p.payout_id, f"{p.on} 00:00:00", t.txn_id, t.created.strftime("%Y-%m-%d %H:%M:%S"),
                f"{t.available_on} 00:00:00", "usd", f"{t.gross}", f"{t.fee}", f"{t.net}", t.category, t.source_id,
                t.description, f"{t.gross}", "usd", t.customer_email, t.charge_id,
            ])  # fmt: skip
    return out


def write_stripe(ledger: Ledger, path: Path, month: str) -> None:
    path.write_text(_csv([STRIPE_COLUMNS] + stripe_rows(ledger, month)), encoding="utf-8")


def euro_number(x: Decimal) -> str:
    """`-1.234,50`: decimal comma, dot for thousands, as the bank's export uses."""
    s = f"{abs(x):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if x < 0 else "") + s


def bank_rows(ledger: Ledger, month: str):
    return [r for r in ledger.bank if r.booked.strftime("%Y-%m") == month]


def write_bank(ledger: Ledger, path: Path, month: str) -> None:
    """Windows-1252, semicolons, decimal comma, day-first dates, four title lines above the header. From November
    the bank calls the payee column `Counterparty`."""
    y, m = map(int, month.split("-"))
    first = date(y, m, 1)
    last = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    payee = "Counterparty" if month >= "2026-11" else "Payee"
    rows = bank_rows(ledger, month)
    opening = rows[0].balance - rows[0].amount
    lines = [
        "Account statement",
        "Fernhill Tea Co. – business current account 000123456789",
        f"Period {first:%d/%m/%Y} - {last:%d/%m/%Y}, opening balance {euro_number(opening)} USD",
        "",
    ]
    text = "\r\n".join(lines) + "\r\n"
    table = [["Booking date", "Value date", payee, "Description", "Amount", "Balance"]]
    for r in rows:
        table.append(
            [
                f"{r.booked:%d/%m/%Y}",
                f"{r.booked:%d/%m/%Y}",
                r.payee,
                r.description,
                euro_number(r.amount),
                euro_number(r.balance),
            ]
        )
    text += _csv(table, delimiter=";", lineterminator="\r\n")
    path.write_bytes(text.encode("cp1252"))


def customer_rows(ledger: Ledger, as_of: datetime) -> list[list[str]]:
    out = []
    for c in sorted(ledger.customers, key=lambda c: c.customer_id):
        mine = [o for o in ledger.orders if o.customer is c and o.created <= as_of]
        spent = sum((o.total - o.refunded(as_of) for o in mine), Decimal("0.00"))
        out.append([
            c.customer_id, c.first, c.last, c.email, "yes" if c.accepts_email else "no", "", c.address1, c.address2,
            c.city, c.province, "US", c.zip, c.phone, c.phone, "yes" if c.accepts_sms else "no", f"{spent}",
            str(len(mine)), "", "no", c.tags,
        ])  # fmt: skip
    return out


def write_customers(ledger: Ledger, path: Path, as_of: datetime) -> None:
    path.write_text(_csv([CUSTOMER_COLUMNS] + customer_rows(ledger, as_of)), encoding="utf-8")


def dollars(x: Decimal) -> str:
    """`$1,234.50`, and `($45.00)` for a negative amount."""
    s = f"${abs(x):,.2f}"
    return f"({s})" if x < 0 else s


def sales_days(ledger: Ledger, first: date, last: date, as_of: datetime) -> list[dict]:
    """Shopify-style 'Sales over time' by shop-local day: sales on the order's day, returns on the refund's day."""
    days = {}
    d = first
    while d <= last:
        days[d] = dict(orders=0, gross=Decimal("0.00"), discounts=Decimal("0.00"), returns=Decimal("0.00"),
                       shipping=Decimal("0.00"), taxes=Decimal("0.00"))  # fmt: skip
        d += timedelta(days=1)
    for o in ledger.orders:
        if o.created > as_of:
            continue
        d = o.created_local.date()
        if d in days:
            x = days[d]
            x["orders"] += 1
            x["gross"] += o.gross
            x["discounts"] += o.discount
            x["shipping"] += o.shipping
            x["taxes"] += o.tax
        for r in o.refunds:
            if r.at > as_of:
                continue
            rd = r.at.astimezone(shop_tz(r.at)).date()
            if rd in days:
                x = days[rd]
                x["returns"] += r.merchandise
                x["shipping"] -= r.shipping
                x["taxes"] -= r.tax
    out = []
    for d, x in days.items():
        net = x["gross"] - x["discounts"] - x["returns"]
        out.append(
            dict(
                day=d,
                orders=x["orders"],
                gross=x["gross"],
                discounts=-x["discounts"],
                returns=-x["returns"],
                net=net,
                shipping=x["shipping"],
                taxes=x["taxes"],
                total=net + x["shipping"] + x["taxes"],
            )
        )
    return out


def write_sales(ledger: Ledger, path: Path, first: date, last: date, as_of: datetime) -> None:
    """Three title lines, US month-first dates, `$1,234.50` amounts, `($45.00)` negatives and a Total row."""
    days = sales_days(ledger, first, last, as_of)
    keys = ["gross", "discounts", "returns", "net", "shipping", "taxes", "total"]
    rows = [["Sales over time"], [f"{first:%b} {first.day}, {first.year} - {last:%b} {last.day}, {last.year}"], []]
    rows.append(SALES_COLUMNS)
    for x in days:
        rows.append([f"{x['day']:%m/%d/%Y}", str(x["orders"])] + [dollars(x[k]) for k in keys])
    rows.append(
        ["Total", str(sum(x["orders"] for x in days))]
        + [dollars(sum((x[k] for x in days), Decimal("0.00"))) for k in keys]
    )
    path.write_text(_csv(rows), encoding="utf-8")


def stock_rows(ledger: Ledger) -> list[dict]:
    level = stock_at(ledger, STOCK_COUNT_AT)
    return [
        dict(
            sku=p.sku,
            name=p.name,
            supplier=p.supplier,
            on_hand=level[p.sku],
            reorder=p.reorder_level,
            cost=p.unit_cost,
            value=p.unit_cost * level[p.sku],
        )
        for p in ledger.products
    ]


def write_stock(ledger: Ledger, xlsx: Path, csv_path: Path) -> None:
    """The stock list: an Excel workbook with three sheets (Stock, Suppliers, Deliveries), and `stock_list.csv`,
    which is what Excel's "CSV UTF-8" writes for the Stock sheet: BOM, the title lines padded with commas, codes as
    shown (leading zeros kept, they are text cells), money as displayed (`$1,234.50`), the Total row."""
    rows = stock_rows(ledger)
    head = ["SKU", "Product", "Supplier", "On hand", "Reorder level", "Unit cost", "Stock value"]
    total = sum((r["value"] for r in rows), Decimal("0.00"))
    stock = [
        [Bold("Stock count – 31 Oct 2026")],
        ["Counted by: R. Ashdown, after closing"],
        [],
        [Bold(h) for h in head],
    ]
    for r in rows:
        stock.append(
            [r["sku"], r["name"], r["supplier"], r["on_hand"], r["reorder"], Money(r["cost"]), Money(r["value"])]
        )
    stock.append([Bold("Total"), "", "", sum(r["on_hand"] for r in rows), "", "", Money(total)])
    suppliers = [
        [Bold("Supplier"), Bold("Contact"), Bold("Lead time (days)")],
        ["Teehaus Müller GmbH", "orders@teehaus-mueller.example.com", 4],
        ["Céramique Dupré SARL", "commandes@dupre-ceramique.example.com", 4],
    ]
    deliveries = [[Bold("Ordered"), Bold("Delivered"), Bold("SKU"), Bold("Quantity")]]
    for dl in ledger.deliveries:
        if dl.delivered <= STOCK_COUNT_AT.date():
            deliveries.append([dl.ordered, dl.delivered, dl.sku, dl.qty])
    write_xlsx(xlsx, {"Stock": stock, "Suppliers": suppliers, "Deliveries": deliveries})
    width = len(head)
    table = [
        ["Stock count – 31 Oct 2026"] + [""] * (width - 1),
        ["Counted by: R. Ashdown, after closing"] + [""] * (width - 1),
        [""] * width,
        head,
    ]
    for r in rows:
        table.append(
            [
                r["sku"],
                r["name"],
                r["supplier"],
                str(r["on_hand"]),
                str(r["reorder"]),
                dollars(r["cost"]),
                dollars(r["value"]),
            ]
        )
    table.append(["Total", "", "", str(sum(r["on_hand"] for r in rows)), "", "", dollars(total)])
    csv_path.write_bytes(b"\xef\xbb\xbf" + _csv(table, lineterminator="\r\n").encode("utf-8"))


SALES_FILE = "sales_over_time_2026-08-01_2026-10-31.csv"


def write_stage(ledger: Ledger, out: Path, stage: int) -> list[Path]:
    """Write the export folder as it is at `stage` (1 or 2). Returns the files written."""
    shop, stripe, bank, stock = (out / d for d in ("shopify", "stripe", "bank", "stock"))
    for d in (shop, stripe, bank, stock):
        d.mkdir(parents=True, exist_ok=True)
    written = []
    for name, spec in ORDER_EXPORTS.items():
        file = name.split("#")[0]
        if spec["stage"] == 1 and stage == 2 and f"{file}#corrected" in ORDER_EXPORTS:
            continue  # replaced by the corrected file
        if spec["stage"] <= stage:
            write_orders(ledger, shop / file, spec)
            written.append(shop / file)
    months = ["2026-08", "2026-09", "2026-10"] + (["2026-11"] if stage == 2 else [])
    for m in months:
        write_stripe(ledger, stripe / f"payout_reconciliation_{m}.csv", m)
        write_bank(ledger, bank / f"bank_statement_{m}.csv", m)
        written += [stripe / f"payout_reconciliation_{m}.csv", bank / f"bank_statement_{m}.csv"]
    write_customers(ledger, shop / "customers_export.csv", STAGE1_AT)
    write_sales(ledger, shop / SALES_FILE, date(2026, 8, 1), date(2026, 10, 31), STAGE1_AT)
    write_stock(ledger, stock / "stock_list.xlsx", stock / "stock_list.csv")
    written += [shop / "customers_export.csv", shop / SALES_FILE, stock / "stock_list.xlsx", stock / "stock_list.csv"]
    return written
