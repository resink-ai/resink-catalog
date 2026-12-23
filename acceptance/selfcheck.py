"""Check that the generated files and the answer key agree, reading the files with the standard library only.

    python3 acceptance/selfcheck.py GEN_DIR

The answer key is computed from the ledger without the files; this reads the files without the ledger. Any
disagreement is a bug in the generator or the key, never in the product. Exit 1 on a disagreement.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

Z = Decimal("0.00")


def money(text: str) -> Decimal:
    t = text.strip()
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").replace("$", "").replace(",", "")
    v = Decimal(t or "0")
    return -v if neg else v


def euro(text: str) -> Decimal:
    return Decimal(text.replace(".", "").replace(",", "."))


def rows(path: Path, encoding="utf-8", delimiter=",", skip=0) -> list[dict]:
    text = path.read_bytes().decode(encoding).removeprefix("\ufeff")
    lines = text.splitlines(keepends=True)[skip:]
    return list(csv.DictReader(io.StringIO("".join(lines)), delimiter=delimiter))


def main(gen: Path) -> int:
    key = json.loads((gen / "answer_key.json").read_text(encoding="utf-8"))
    bad: list[str] = []
    ok = 0

    def eq(what, got, want):
        nonlocal ok
        if got != want:
            bad.append(f"{what}: file says {got!r}, key says {want!r}")
        else:
            ok += 1

    for name, exp in key["files"].items():
        stage, folder, file = name.split("/")
        path = gen / stage / "exports" / folder / file
        if folder == "shopify":
            data = rows(path)
            first = [r for r in data if r["Financial Status"]]
            eq(f"{name} rows", len(data), exp["data_rows"])
            eq(f"{name} orders", len(first), exp["orders"])
            for col in ("Subtotal", "Shipping", "Taxes", "Total", "Refunded Amount", "Discount Amount"):
                eq(
                    f"{name} sum {col}",
                    str(sum((Decimal(r[col]) for r in first), Z)),
                    exp["sum_" + col.replace(" ", "_")],
                )
            eq(f"{name} units", sum(int(r["Lineitem quantity"]) for r in data), exp["sum_Lineitem_quantity"])
            kept = defaultdict(lambda: Z)
            for r in first:
                kept[r["Created at"][:7]] += Decimal(r["Total"]) - Decimal(r["Refunded Amount"])
            eq(f"{name} kept by month", {k: str(v) for k, v in sorted(kept.items())}, exp["kept_by_created_month"])
        elif folder == "stripe":
            data = rows(path)
            eq(f"{name} rows", len(data), exp["data_rows"])
            for col in ("gross", "fee", "net"):
                eq(f"{name} sum {col}", str(sum((Decimal(r[col]) for r in data), Z)), exp["sum_" + col])
        elif folder == "bank":
            data = rows(path, "cp1252", ";", skip=exp["title_lines"])
            eq(f"{name} rows", len(data), exp["data_rows"])
            eq(f"{name} sum Amount", str(sum((euro(r["Amount"]) for r in data), Z)), exp["sum_Amount"])
            d, m, y = data[0]["Booking date"].split("/")
            eq(f"{name} first date", f"{y}-{m}-{d}", exp["first_booking_date"])
            eq(f"{name} payee column", exp["payee_column"] in data[0], True)

    # the sales report: per-month net sales must equal the key's headline revenue
    sales = rows(gen / "stage1/exports/shopify/sales_over_time_2026-08-01_2026-10-31.csv", skip=3)
    days = [r for r in sales if r["Day"] != "Total"]
    total = [r for r in sales if r["Day"] == "Total"][0]
    eq("sales report data rows", len(days), key["sales_report"]["data_rows_excluding_total"])
    by_month = defaultdict(lambda: Z)
    for r in days:
        mm, _, yyyy = r["Day"].split("/")
        by_month[f"{yyyy}-{mm}"] += money(r["Net sales"])
    for m in ("2026-08", "2026-09", "2026-10"):
        eq(f"net sales {m} from the sales report", str(by_month[m]), key["monthly"][m]["net_sales"])
    eq("sales report Total row net", str(money(total["Net sales"])), key["sales_report"]["total_row"]["net"])
    eq("sales report Total row orders", int(total["Orders"]), key["sales_report"]["total_row_orders"])

    # stock list csv (saved from Excel): below reorder level
    stock = rows(gen / "stage1/exports/stock/stock_list.csv", skip=3)
    items = [r for r in stock if r["SKU"] != "Total"]
    low = [r["SKU"] for r in items if int(r["On hand"]) < int(r["Reorder level"])]
    eq("below reorder", low, [x["sku"] for x in key["below_reorder_level_2026-10-31"]])
    eq(
        "stock value total",
        str(money([r for r in stock if r["SKU"] == "Total"][0]["Stock value"])),
        key["stock_list"]["stock_value_total"],
    )

    # customers
    cust = rows(gen / "stage1/exports/shopify/customers_export.csv")
    eq("customers", len(cust), key["customers"]["customers_in_list"])
    eq(
        "sum Total Spent",
        str(sum((Decimal(r["Total Spent"]) for r in cust), Z)),
        key["customers"]["sum_total_spent_2026-11-01"],
    )
    eq(
        "zip leading zeros",
        sum(1 for r in cust if r["Default Address Zip"].startswith("0")),
        key["customers"]["customers_with_zip_leading_zero"],
    )
    eq(
        "empty columns",
        [c for c in cust[0] if all(r[c] == "" for r in cust) and c in ("Default Address Company", "Note")],
        key["customers"]["empty_columns"],
    )

    # links: each payout id in Stripe is a bank credit of the same amount on the same day
    payouts = defaultdict(lambda: Z)
    dates = {}
    for m in ("2026-08", "2026-09", "2026-10", "2026-11"):
        for r in rows(gen / f"stage2/exports/stripe/payout_reconciliation_{m}.csv"):
            payouts[r["automatic_payout_id"]] += Decimal(r["net"])
            dates[r["automatic_payout_id"]] = r["automatic_payout_effective_at"][:10]
    credits = {}
    for m in ("2026-08", "2026-09", "2026-10", "2026-11"):
        for r in rows(gen / f"stage2/exports/bank/bank_statement_{m}.csv", "cp1252", ";", skip=4):
            if r["Description"].startswith("STRIPE PAYOUTS "):
                d, mo, y = r["Booking date"].split("/")
                credits[r["Description"].split()[-1]] = (f"{y}-{mo}-{d}", euro(r["Amount"]))
    eq(
        "every payout in the bank",
        all(credits.get(p) == (dates[p], v) for p, v in payouts.items()),
        key["bank"]["every_payout_in_bank_same_day_same_amount"],
    )
    eq("payouts", len(payouts), len(key["stripe"]["payouts"]))

    # orders <-> Stripe: every order's first payment reference is a Stripe charge; payment-link charges have none
    charges = {}
    for m in ("2026-08", "2026-09", "2026-10", "2026-11"):
        for r in rows(gen / f"stage2/exports/stripe/payout_reconciliation_{m}.csv"):
            if r["reporting_category"] == "charge":
                charges[r["charge_id"]] = r
    refs = set()
    for f in (
        "orders_export_2026-08.csv",
        "orders_export_2026-09.csv",
        "orders_export_2026-10.csv",
        "orders_export_2026-11.csv",
    ):
        for r in rows(gen / "stage2/exports/shopify" / f):
            if r["Payment References"]:
                refs.add(r["Payment References"].split(" + ")[0])
    no_order = sorted(c for c in charges if c not in refs)
    want = sorted(
        x["charge_id"] for x in key["stripe"]["payment_link_charges_without_order"] if x["payout_date"] <= "2026-11-30"
    )
    eq("charges without an order", no_order, want)

    for b in bad:
        print("DISAGREE", b)
    print(f"selfcheck: {ok} agree, {len(bad)} disagree")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
