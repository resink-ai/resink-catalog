"""The answer key, computed from the ledger objects only.

It does not import resink-catalog or DuckDB, does not read any exported file and does not use the export renderer
(`exports.py`): export windows and cut-off times are restated here from the shop's story, so a bug in the renderer
shows up as a disagreement instead of being copied into the key. Money is an exact decimal string.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from .ledger import BY_SKU, STOCK_COUNT_AT, Ledger, local, shop_tz, stock_at

Z = Decimal("0.00")
MONTHS = ["2026-08", "2026-09", "2026-10", "2026-11"]

REVENUE_DEFINITION = (
    "Revenue means net sales, as Shopify's sales reports define it: gross sales (unit price x quantity of every line "
    "of every order, cancelled ones included) minus discounts, minus returns. Returns are the merchandise value of "
    "refunds (after the order's discount) and are booked in the month of the refund, not of the order. Tax and "
    "shipping are excluded, and so are their refunds. Months are shop-local (America/New_York). Wholesale payments "
    "taken through Stripe payment links are not shop orders and are not in revenue. "
    "Also given: total_sales = net sales + shipping + tax, each net of its refunds; and order_month_kept = the sum of "
    "(Total - Refunded Amount) of the orders created in the month, which is what the order exports alone can give "
    "(they carry no refund dates)."
)


def s(x: Decimal) -> str:
    return f"{x:.2f}"


def _utc(naive_local: datetime) -> datetime:
    return local(naive_local).astimezone(timezone.utc)


def _local_month(t: datetime) -> str:
    return t.astimezone(shop_tz(t)).strftime("%Y-%m")


def _local_date(t: datetime) -> date:
    return t.astimezone(shop_tz(t)).date()


# The export windows, restated from the story (see the README): created in [start, end) local, state as of as_of.
WINDOWS = {
    "stage1/shopify/orders_export_2026-08.csv": (datetime(2026, 8, 1), datetime(2026, 9, 1), datetime(2026, 9, 2, 10)),
    "stage1/shopify/orders_export_2026-09.csv": (
        datetime(2026, 9, 1),
        datetime(2026, 10, 3, 16),
        datetime(2026, 10, 3, 16),
    ),  # noqa: E501
    "stage1/shopify/orders_export_2026-10.csv": (
        datetime(2026, 10, 1),
        datetime(2026, 10, 31, 12),
        datetime(2026, 10, 31, 12),
    ),  # noqa: E501
    "stage2/shopify/orders_export_2026-10.csv": (
        datetime(2026, 10, 1),
        datetime(2026, 11, 1),
        datetime(2026, 11, 3, 10),
    ),  # noqa: E501
    "stage2/shopify/orders_export_2026-11.csv": (
        datetime(2026, 11, 1),
        datetime(2026, 12, 1),
        datetime(2026, 12, 2, 10),
    ),  # noqa: E501
}
STAGE1_AT = _utc(datetime(2026, 11, 1, 8, 0))


def _window(ledger: Ledger, key: str):
    start, end, as_of = (_utc(x) for x in WINDOWS[key])
    return [o for o in ledger.orders if start <= o.created < end and o.created <= as_of], as_of


def _order_file(ledger: Ledger, key: str) -> dict:
    orders, as_of = _window(ledger, key)
    return {
        "orders": len(orders),
        "data_rows": sum(len(o.lines) for o in orders),
        "order_names_first_last": [min(o.number for o in orders), max(o.number for o in orders)],
        "sum_Subtotal": s(sum((o.subtotal for o in orders), Z)),
        "sum_Shipping": s(sum((o.shipping for o in orders), Z)),
        "sum_Taxes": s(sum((o.tax for o in orders), Z)),
        "sum_Total": s(sum((o.total for o in orders), Z)),
        "sum_Discount_Amount": s(sum((o.discount for o in orders), Z)),
        "sum_Refunded_Amount": s(sum((o.refunded(as_of) for o in orders), Z)),
        "sum_Lineitem_quantity": sum(ln.qty for o in orders for ln in o.lines),
        "financial_status": dict(sorted(Counter(o.financial_status(as_of) for o in orders).items())),
        "kept_by_created_month": {
            m: s(sum((o.total - o.refunded(as_of) for o in orders if o.month == m), Z))
            for m in sorted({o.month for o in orders})
        },
        "orders_by_created_month": dict(sorted(Counter(o.month for o in orders).items())),
    }


def monthly(ledger: Ledger) -> dict:
    out = {}
    for m in MONTHS:
        mo = [o for o in ledger.orders if o.month == m]
        refunds = [(o, r) for o in ledger.orders for r in o.refunds if _local_month(r.at) == m]
        gross = sum((o.gross for o in mo), Z)
        disc = sum((o.discount for o in mo), Z)
        returns = sum((r.merchandise for _, r in refunds), Z)
        ship = sum((o.shipping for o in mo), Z) - sum((r.shipping for _, r in refunds), Z)
        tax = sum((o.tax for o in mo), Z) - sum((r.tax for _, r in refunds), Z)
        net = gross - disc - returns
        out[m] = {
            "net_sales": s(net),
            "gross_sales": s(gross),
            "discounts": s(disc),
            "returns": s(returns),
            "shipping_net_of_refunds": s(ship),
            "taxes_net_of_refunds": s(tax),
            "total_sales": s(net + ship + tax),
            "orders": len(mo),
            "cancelled_orders": sum(1 for o in mo if o.cancelled_at is not None),
            "refunds_issued_in_month": len(refunds),
            "refunded_amount_issued_in_month": s(sum((r.amount for _, r in refunds), Z)),
            "orders_created_in_month_with_a_refund": sum(1 for o in mo if o.refunds),
            "full_refunds_of_month_orders": sum(1 for o in mo if any(r.full for r in o.refunds)),
            "partial_refunds_of_month_orders": sum(1 for o in mo if o.refunds and not any(r.full for r in o.refunds)),
            "order_month_kept": s(sum((o.total - o.refunded() for o in mo), Z)),
            "order_month_sum_Total": s(sum((o.total for o in mo), Z)),
            "average_order_value_Total": s((sum((o.total for o in mo), Z) / len(mo)).quantize(Decimal("0.01"))),
            "units_sold": sum(ln.qty for o in mo for ln in o.lines),
        }
    return out


def daily(ledger: Ledger) -> dict:
    """Orders and Total - Refunded Amount per shop-local day of creation (an order at 23:30 New York time belongs to
    that day, although it is the next day in UTC), and how many orders fall on another day in UTC."""
    by = defaultdict(lambda: [0, Z])
    for o in ledger.orders:
        d = by[str(o.created_local.date())]
        d[0] += 1
        d[1] += o.total - o.refunded()
    return {
        "by_local_day": {d: {"orders": n, "order_day_kept": s(k)} for d, (n, k) in sorted(by.items())},
        "orders_on_another_day_in_utc": sum(1 for o in ledger.orders if o.created.date() != o.created_local.date()),
    }


def top_products(ledger: Ledger, months=("2026-08", "2026-09", "2026-10")) -> list[dict]:
    units, sales = Counter(), defaultdict(lambda: Z)
    for o in ledger.orders:
        if o.month in months:
            for i, ln in enumerate(o.lines):
                units[ln.sku] += ln.qty
                sales[ln.sku] += o.line_net(i)
    ranked = sorted(units, key=lambda k: (-units[k], k))
    return [
        {
            "rank": i + 1,
            "sku": k,
            "product": BY_SKU[k].name,
            "units": units[k],
            "line_sales_after_discount": s(sales[k]),
        }
        for i, k in enumerate(ranked)
    ]


def low_stock(ledger: Ledger) -> list[dict]:
    level = stock_at(ledger, STOCK_COUNT_AT)
    return [
        {"sku": p.sku, "product": p.name, "on_hand": level[p.sku], "reorder_level": p.reorder_level}
        for p in ledger.products
        if level[p.sku] < p.reorder_level
    ]


def stripe_summary(ledger: Ledger) -> dict:
    by_payout_month = {}
    for m in MONTHS:
        ps = [p for p in ledger.payouts if p.on.strftime("%Y-%m") == m]
        txns = [t for p in ps for t in p.txns]
        by_payout_month[m] = {
            "payouts": len(ps),
            "transactions": len(txns),
            "gross": s(sum((t.gross for t in txns), Z)),
            "fee": s(sum((t.fee for t in txns), Z)),
            "net": s(sum((t.net for t in txns), Z)),
            "charges": sum(1 for t in txns if t.category == "charge"),
            "refunds": sum(1 for t in txns if t.category == "refund"),
        }
    fees_by_charge_month = {}
    for m in MONTHS:
        fees_by_charge_month[m] = s(sum((t.fee for t in ledger.stripe if t.created.strftime("%Y-%m") == m), Z))
    unmatched = [
        {
            "charge_id": t.charge_id,
            "created_utc": t.created.strftime("%Y-%m-%d %H:%M:%S"),
            "gross": s(t.gross),
            "fee": s(t.fee),
            "description": t.description,
            "payout_id": t.payout_id,
            "payout_date": str(t.payout_date),
        }
        for t in ledger.wholesale
    ]
    return {
        "by_payout_month_utc": by_payout_month,
        "fees_by_charge_month_utc": fees_by_charge_month,
        "payment_link_charges_without_order": unmatched,
        "payouts": [
            {
                "payout_id": p.payout_id,
                "date": str(p.on),
                "amount": s(p.amount),
                "transactions": len(p.txns),
                "has_charge_without_order": any(t.order_name is None for t in p.txns),
            }
            for p in ledger.payouts
        ],
        "transactions_not_paid_out_by_2026-11-30": [t.txn_id for t in ledger.stripe if t.payout_id is None],
    }


def bank_summary(ledger: Ledger) -> dict:
    out = {}
    for m in MONTHS:
        rows = [r for r in ledger.bank if r.booked.strftime("%Y-%m") == m]
        out[m] = {
            "rows": len(rows),
            "credits": s(sum((r.amount for r in rows if r.amount > 0), Z)),
            "debits": s(sum((r.amount for r in rows if r.amount < 0), Z)),
            "stripe_payouts_received": s(sum((r.amount for r in rows if r.payout_id), Z)),
            "closing_balance": s(rows[-1].balance),
            "dates_with_day_le_12_ambiguous": sum(1 for r in rows if r.booked.day <= 12),
        }
    paid = {r.payout_id: r for r in ledger.bank if r.payout_id}
    return {
        "opening_balance_2026-08-01": s(ledger.opening_balance),
        "by_month": out,
        "every_payout_in_bank_same_day_same_amount": all(
            p.payout_id in paid and paid[p.payout_id].booked == p.on and paid[p.payout_id].amount == p.amount
            for p in ledger.payouts
        ),
        "payees_with_non_ascii": sorted({r.payee for r in ledger.bank if not r.payee.isascii()}),
    }


def customers(ledger: Ledger) -> dict:
    spent = defaultdict(lambda: Z)
    count = Counter()
    for o in ledger.orders:
        if o.created <= STAGE1_AT:
            spent[o.customer.customer_id] += o.total - o.refunded(STAGE1_AT)
            count[o.customer.customer_id] += 1
    top = sorted(ledger.customers, key=lambda c: (-spent[c.customer_id], c.customer_id))[:3]
    aug_oct = Counter(o.customer.customer_id for o in ledger.orders if o.month in MONTHS[:3])
    return {
        "customers_in_list": len(ledger.customers),
        "customers_with_zip_leading_zero": sum(1 for c in ledger.customers if c.zip.startswith("0")),
        "customers_with_orders_by_2026-11-01": sum(1 for c in ledger.customers if count[c.customer_id]),
        "customers_with_more_than_one_order_aug_oct": sum(1 for v in aug_oct.values() if v > 1),
        "top_by_total_spent_2026-11-01": [
            {
                "customer_id": c.customer_id,
                "name": c.name,
                "email": c.email,
                "total_spent": s(spent[c.customer_id]),
                "orders": count[c.customer_id],
            }
            for c in top
        ],
        "sum_total_spent_2026-11-01": s(sum(spent.values(), Z)),
        "empty_columns": ["Default Address Company", "Note"],
    }


def sales_report(ledger: Ledger) -> dict:
    """What the daily sales report (Aug 1 - Oct 31, as of 1 November 08:00) holds, from the ledger directly."""
    days = Counter()
    by = defaultdict(lambda: defaultdict(lambda: Z))
    for o in ledger.orders:
        if o.created > STAGE1_AT or o.month not in MONTHS[:3]:
            continue
        d = _local_date(o.created)
        days[d] += 1
        by[d]["gross"] += o.gross
        by[d]["discounts"] -= o.discount
        by[d]["shipping"] += o.shipping
        by[d]["taxes"] += o.tax
        for r in o.refunds:
            if r.at <= STAGE1_AT and _local_month(r.at) in MONTHS[:3]:
                rd = _local_date(r.at)
                by[rd]["returns"] -= r.merchandise
                by[rd]["shipping"] -= r.shipping
                by[rd]["taxes"] -= r.tax
    total = defaultdict(lambda: Z)
    for d in by:
        for k, v in by[d].items():
            total[k] += v
    net = total["gross"] + total["discounts"] + total["returns"]
    return {
        "data_rows_excluding_total": 92,  # 1 August to 31 October
        "total_row_orders": sum(days.values()),
        "total_row": {
            "gross": s(total["gross"]),
            "discounts": s(total["discounts"]),
            "returns": s(total["returns"]),
            "net": s(net),
            "shipping": s(total["shipping"]),
            "taxes": s(total["taxes"]),
            "total": s(net + total["shipping"] + total["taxes"]),
        },
        "days_with_returns": sum(1 for d in by if by[d]["returns"] != 0),
        "most_negative_return_day": min(
            ((str(d), s(by[d]["returns"])) for d in by if by[d]["returns"] != 0), key=lambda x: Decimal(x[1])
        ),
    }


def stock_list(ledger: Ledger) -> dict:
    level = stock_at(ledger, STOCK_COUNT_AT)
    value = sum((p.unit_cost * level[p.sku] for p in ledger.products), Z)
    return {
        "data_rows_excluding_total": len(ledger.products),
        "skus": [p.sku for p in ledger.products],
        "skus_with_leading_zero": [p.sku for p in ledger.products if p.sku.startswith("0")],
        "on_hand_total": sum(level.values()),
        "stock_value_total": s(value),
        "on_hand": {p.sku: level[p.sku] for p in ledger.products},
    }


def overlaps_and_corrections(ledger: Ledger) -> dict:
    sep, _ = _window(ledger, "stage1/shopify/orders_export_2026-09.csv")
    oct1, as1 = _window(ledger, "stage1/shopify/orders_export_2026-10.csv")
    oct2, as2 = _window(ledger, "stage2/shopify/orders_export_2026-10.csv")
    both = sorted({o.number for o in sep} & {o.number for o in oct1})
    added = sorted({o.number for o in oct2} - {o.number for o in oct1})
    by_no = {o.number: o for o in ledger.orders}
    changed = [n for n in sorted({o.number for o in oct1}) if by_no[n].refunded(as1) != by_no[n].refunded(as2)]
    return {
        "orders_in_both_september_and_october_files": [f"#{n}" for n in both],
        "their_sum_Total": s(sum((by_no[n].total for n in both), Z)),
        "their_line_rows": sum(len(by_no[n].lines) for n in both),
        "corrected_october_adds_orders": [f"#{n}" for n in added],
        "corrected_october_added_sum_Total": s(sum((by_no[n].total for n in added), Z)),
        "corrected_october_refund_changed_orders": [f"#{n}" for n in changed],
        "corrected_october_refunded_delta": s(
            sum((by_no[n].refunded(as2) - by_no[n].refunded(as1) for n in changed), Z)
        ),
    }


def keys_and_links(ledger: Ledger) -> dict:
    aug_oct = [o for o in ledger.orders if o.month in MONTHS[:3]]
    return {
        "keys": {
            "shopify orders": "Name (`#1001`) or Id (13 digits) identifies an order; a line is (Name, row order). "
            "Order-level columns are filled on an order's first line only.",
            "stripe payout reconciliation": "balance_transaction_id; automatic_payout_id groups a payout",
            "bank statement": "no key column; (Booking date, Description, Amount) is unique in this data",
            "customers": "Customer ID (13 digits); Email is unique too",
            "stock list": "SKU (5 digits, text, leading zeros)",
            "sales report": "Day (one row per day) plus a Total row that is not a day",
        },
        "links": [
            {"from": "orders.Payment References (first id)", "to": "stripe.charge_id", "kind": "one charge per order"},
            {
                "from": "orders.Payment References (later ids)",
                "to": "stripe.source_id where reporting_category = 'refund'",
                "kind": "one per refund, once the refund exists at export time",
            },
            {"from": "orders.Name", "to": "stripe.description ('Shopify order #1001')", "kind": "text"},
            {"from": "orders.Lineitem sku", "to": "stock.SKU", "kind": "many to one; both are 5-digit text codes"},
            {
                "from": "orders.Email",
                "to": "customers.Email",
                "kind": "many to one (Shopify's order export has no customer id)",
            },
            {
                "from": "stripe.automatic_payout_id",
                "to": "bank.Description ('STRIPE PAYOUTS po_...')",
                "kind": "one bank credit per payout, same day, amount = sum(net)",
            },
        ],
        "counts_aug_oct": {
            "orders": len(aug_oct),
            "orders_with_matching_stripe_charge": len(aug_oct),
            "stripe_charges_without_order_paid_out_aug_oct": sum(
                1 for t in ledger.wholesale if t.payout_date and t.payout_date.strftime("%Y-%m") in MONTHS[:3]
            ),
            "distinct_order_emails": len({o.customer.email for o in aug_oct}),
            "distinct_order_emails_in_customer_list": len({o.customer.email for o in aug_oct}),
            "distinct_skus_sold": len({ln.sku for o in aug_oct for ln in o.lines}),
        },
    }


def november(ledger: Ledger, m: dict) -> dict:
    nov = [o for o in ledger.orders if o.month == "2026-11"]
    return {
        "schema_changes": [
            {"file": "bank/bank_statement_2026-11.csv", "change": "column `Payee` renamed to `Counterparty`"},
            {
                "file": "shopify/orders_export_2026-11.csv",
                "change": "`Billing Zip` and `Shipping Zip` hold ZIP+4 "
                "codes (`02134-1234`) for some orders: the column is no longer all digits",
                "orders_with_zip4": sum(1 for o in nov if int(o.customer.customer_id[-1]) % 2 == 0),
            },
            {
                "file": "shopify/orders_export_2026-11.csv",
                "change": "times carry -0500 (EST) instead of -0400 from 1 November 02:00",
            },
        ],
        "corrected_file": "shopify/orders_export_2026-10.csv replaced in place by the export of 3 November",
        "new_files": [
            "shopify/orders_export_2026-11.csv",
            "stripe/payout_reconciliation_2026-11.csv",
            "bank/bank_statement_2026-11.csv",
        ],
        "net_sales_change_vs_october": s(Decimal(m["2026-11"]["net_sales"]) - Decimal(m["2026-10"]["net_sales"])),
        "orders_change_vs_october": m["2026-11"]["orders"] - m["2026-10"]["orders"],
        "first_order": f"#{min(o.number for o in nov)}",
    }


def files(ledger: Ledger) -> dict:
    out = {k: _order_file(ledger, k) for k in WINDOWS}
    for m in MONTHS:
        ps = [p for p in ledger.payouts if p.on.strftime("%Y-%m") == m]
        txns = [t for p in ps for t in p.txns]
        stage = "stage2" if m == "2026-11" else "stage1"
        out[f"{stage}/stripe/payout_reconciliation_{m}.csv"] = {
            "data_rows": len(txns),
            "sum_gross": s(sum((t.gross for t in txns), Z)),
            "sum_fee": s(sum((t.fee for t in txns), Z)),
            "sum_net": s(sum((t.net for t in txns), Z)),
        }
        rows = [r for r in ledger.bank if r.booked.strftime("%Y-%m") == m]
        out[f"{stage}/bank/bank_statement_{m}.csv"] = {
            "data_rows": len(rows),
            "title_lines": 4,
            "sum_Amount": s(sum((r.amount for r in rows), Z)),
            "first_booking_date": str(rows[0].booked),
            "last_booking_date": str(rows[-1].booked),
            "amount_column": "Amount",
            "payee_column": "Counterparty" if m == "2026-11" else "Payee",
        }
    return out


def questions(ledger: Ledger, m: dict, top: list, low: list, stripe: dict, bank: dict, cust: dict) -> list[dict]:
    q3 = ["2026-08", "2026-09", "2026-10"]
    best = max(q3, key=lambda k: Decimal(m[k]["net_sales"]))
    worst = min(q3, key=lambda k: Decimal(m[k]["net_sales"]))
    wh = stripe["payment_link_charges_without_order"]
    wh_aug_oct = [w for w in wh if w["created_utc"][:7] in q3]
    fees = sum((Decimal(stripe["fees_by_charge_month_utc"][k]) for k in q3), Z)
    return [
        {
            "id": 1,
            "question": "What was our revenue in September 2026?",
            "answer": f"{m['2026-09']['net_sales']} USD net sales",
            "value": m["2026-09"]["net_sales"],
            "note": "net sales as defined in revenue_definition",
        },
        {
            "id": 2,
            "question": "Which month from August to October had the highest revenue, and how much more was it "
            "than the lowest?",
            "answer": f"{best}, {s(Decimal(m[best]['net_sales']) - Decimal(m[worst]['net_sales']))} USD more "
            f"than {worst}",
            "value": {
                "best": best,
                "worst": worst,
                "difference": s(Decimal(m[best]["net_sales"]) - Decimal(m[worst]["net_sales"])),
            },
        },
        {
            "id": 3,
            "question": "How many orders did we get in October, and how many of them were refunded in full or in part?",
            "answer": f"{m['2026-10']['orders']} orders; {m['2026-10']['orders_created_in_month_with_a_refund']} had a "
            "refund",
            "value": {
                "orders": m["2026-10"]["orders"],
                "refunded": m["2026-10"]["orders_created_in_month_with_a_refund"],
            },
        },
        {
            "id": 4,
            "question": "What were our three best-selling products by units from August to October?",
            "answer": "; ".join(f"{t['product']} ({t['sku']}): {t['units']} units" for t in top[:3]),
            "value": [{"sku": t["sku"], "units": t["units"]} for t in top[:3]],
        },
        {
            "id": 5,
            "question": "Which products are below their reorder level in the end-of-October stock count?",
            "answer": "; ".join(
                f"{x['product']} ({x['sku']}): {x['on_hand']} on hand, reorder at {x['reorder_level']}" for x in low
            ),
            "value": [x["sku"] for x in low],
        },
        {
            "id": 6,
            "question": "How much did we pay Stripe in fees for payments made from August to October?",
            "answer": f"{s(fees)} USD (charges created 1 Aug - 31 Oct, UTC)",
            "value": s(fees),
        },
        {
            "id": 7,
            "question": "Which Stripe payments from August to October do not belong to any shop order, and "
            "what do they add up to?",
            "answer": "; ".join(f"{w['charge_id']} {w['gross']} ({w['description']})" for w in wh_aug_oct)
            + f"; total {s(sum((Decimal(w['gross']) for w in wh_aug_oct), Z))} USD",
            "value": {
                "charge_ids": [w["charge_id"] for w in wh_aug_oct],
                "total_gross": s(sum((Decimal(w["gross"]) for w in wh_aug_oct), Z)),
            },
        },
        {
            "id": 8,
            "question": "Did every Stripe payout reach the bank, and how much arrived from Stripe in October?",
            "answer": (
                "yes, every payout is in the bank on its day with the same amount; "
                if bank["every_payout_in_bank_same_day_same_amount"]
                else "no; "
            )
            + f"{bank['by_month']['2026-10']['stripe_payouts_received']} USD in October",
            "value": {
                "all_matched": bank["every_payout_in_bank_same_day_same_amount"],
                "october": bank["by_month"]["2026-10"]["stripe_payouts_received"],
            },
        },
        {
            "id": 9,
            "question": "Who is our best customer by total spent, and how many customers ordered more than "
            "once from August to October?",
            "answer": f"{cust['top_by_total_spent_2026-11-01'][0]['name']} "
            f"({cust['top_by_total_spent_2026-11-01'][0]['total_spent']} USD); "
            f"{cust['customers_with_more_than_one_order_aug_oct']} customers ordered more than once",
            "value": {
                "top_customer_id": cust["top_by_total_spent_2026-11-01"][0]["customer_id"],
                "top_total_spent": cust["top_by_total_spent_2026-11-01"][0]["total_spent"],
                "repeat_customers": cust["customers_with_more_than_one_order_aug_oct"],
            },
        },
        {
            "id": 10,
            "question": "How did November compare with October in revenue and orders?",
            "answer": f"November {m['2026-11']['net_sales']} USD net sales from {m['2026-11']['orders']} orders, "
            "against "
            f"October {m['2026-10']['net_sales']} USD from {m['2026-10']['orders']} orders",
            "value": {
                "november_net_sales": m["2026-11"]["net_sales"],
                "november_orders": m["2026-11"]["orders"],
                "october_net_sales": m["2026-10"]["net_sales"],
                "october_orders": m["2026-10"]["orders"],
            },
        },
    ]


# The shop's own workbooks (the Excel stage), restated from the story, not from `excel.py`: which cells the shop
# broke, and what the owner says about them.
EXCEL_NOT_AVAILABLE = "02210"  # its Supplier cell shows #N/A: no supplier known, so empty
EXCEL_BROKEN_REFERENCE = "05012"  # its Reorder level cell shows #REF!: the owner answers "leave it empty"
EXCEL_RESTOCK_SECONDS = {"Teehaus Müller GmbH": 27 * 3600 + 30 * 60, "Céramique Dupré SARL": 50 * 3600}
EXCEL_ACCOUNT = {"Teehaus Müller GmbH": "4000123412341230", "Céramique Dupré SARL": "4000567856785680"}  # 15 digits


def excel(ledger: Ledger) -> dict:
    """What each of the shop's workbooks holds, and what must not become a table."""
    orders, _ = _window(ledger, "stage1/shopify/orders_export_2026-10.csv")
    daily_rows = {}
    d = date(2026, 8, 1)
    while d < date(2026, 11, 1):
        daily_rows[str(d)] = [o for o in ledger.orders if o.created_local.date() == d]
        d = date.fromordinal(d.toordinal() + 1)
    level = stock_at(ledger, STOCK_COUNT_AT)
    tea = [p for p in ledger.products if p.supplier == "Teehaus Müller GmbH"]
    stock = {
        "rows": len(ledger.products),
        "on_hand_total": sum(level.values()),
        "stock_value_total": s(sum((p.unit_cost * level[p.sku] for p in ledger.products), Z)),
        "skus_with_leading_zero": [p.sku for p in ledger.products if p.sku.startswith("0")],
        "categories": {"Tea": len(tea), "Teaware": len(ledger.products) - len(tea)},
        "reorder_level_total": sum(p.reorder_level for p in ledger.products if p.sku != EXCEL_BROKEN_REFERENCE),
        "reorder_level_empty": [EXCEL_BROKEN_REFERENCE],
        "supplier_empty": [EXCEL_NOT_AVAILABLE],
        "margin_00412": str((BY_SKU["00412"].price - BY_SKU["00412"].unit_cost) / BY_SKU["00412"].price),
        "restock_seconds_total": sum(EXCEL_RESTOCK_SECONDS[p.supplier] for p in ledger.products),
        "restock_shown": {"00412": "27:30", "10233": "50:00"},
        "supplier_account": {p.sku: EXCEL_ACCOUNT[p.supplier] for p in ledger.products if p.sku in ("00412", "10233")},
        "weight_kg_00412": "0.3",  # =0.1+0.2, which Excel shows and adds as 0.3
        "counted": "2026-10-31",
    }
    by_month = defaultdict(lambda: [0, 0, Z])
    for day, os_ in daily_rows.items():
        b = by_month[day[:7]]
        b[0] += 1
        b[1] += len(os_)
        b[2] += sum((o.total for o in os_), Z)
    monthly = {}
    for m in ("08", "09", "10"):
        os_, _ = _window(ledger, f"stage1/shopify/orders_export_2026-{m}.csv")
        monthly[m] = {o.number: o for o in os_}
    union = {n: o for orders_of in monthly.values() for n, o in orders_of.items()}
    twice = sorted(n for n in union if sum(n in orders_of for orders_of in monthly.values()) > 1)
    sales = {
        "days": len(daily_rows),
        "orders": sum(len(v) for v in daily_rows.values()),
        "sum_Total": s(sum((o.total for v in daily_rows.values() for o in v), Z)),
        "by_month": {m: {"days": n, "orders": k, "sum_Total": s(t)} for m, (n, k, t) in sorted(by_month.items())},
    }
    return {
        "monthly/orders_2026-*.xlsx": {
            "rows": len(union),
            "sum_Total": s(sum((o.total for o in union.values()), Z)),
            "orders_in_two_workbooks": [f"#{n}" for n in twice],
            "workbooks": 3,
        },
        "daily_2026.xlsx": sales,
        "named/sales_<month>.xlsx": sales | {"not_a_month": {"sales_marketing.xlsx": 1}},
        "orders_2026-10.xlsx": {
            "rows": len(orders),
            "first_last": [f"#{min(o.number for o in orders)}", f"#{max(o.number for o in orders)}"],
            "sum_Subtotal": s(sum((o.subtotal for o in orders), Z)),
            "sum_Shipping": s(sum((o.shipping for o in orders), Z)),
            "sum_Tax": s(sum((o.tax for o in orders), Z)),
            "sum_Total": s(sum((o.total for o in orders), Z)),
            "postcodes_with_leading_zero": sum(1 for o in orders if o.customer.zip.startswith("0")),
            "same_orders_as": "stage1/shopify/orders_export_2026-10.csv",
        },
        "sales_2026.xlsx": {
            **sales,
            "products": len(ledger.products),
            "product_skus_with_leading_zero": [p.sku for p in ledger.products if p.sku.startswith("0")],
            "not_tables": {
                "Cover": "a cover sheet: text only",
                "Lists": "a hidden sheet",
                "Targets": "two tables side by side on one sheet",
            },
        },
        "stock.xlsx": stock,
        "stock_1904.xlsx": stock,  # the same workbook in the 1904 date system: the same answers
        "refused": {
            "stock_truncated.xlsx": "a truncated file",
            "stock_doctype.xlsx": "XML an Excel file never holds",
            "stock_encrypted.xlsx": "a password-protected file",
            "~$stock.xlsx": "Excel's lock file, not a workbook",
        },
        "prices_not_calculated.xlsx": {
            "Prices": "formulas without a saved result: this sheet only waits",
            "Suppliers": len({p.supplier for p in ledger.products}),
        },
        "libreoffice_copies": {
            "sales_2026_libreoffice.xlsx": "sales_2026.xlsx",
            "orders_2026-10_libreoffice.xlsx": "orders_2026-10.xlsx",
        },
    }


def build_key(ledger: Ledger) -> dict:
    m = monthly(ledger)
    top = top_products(ledger)
    low = low_stock(ledger)
    stripe = stripe_summary(ledger)
    bank = bank_summary(ledger)
    cust = customers(ledger)
    return {
        "shop": "Fernhill Tea Co. (fictional)",
        "currency": "USD",
        "timezone": "America/New_York",
        "revenue_definition": REVENUE_DEFINITION,
        "monthly": m,
        "daily": daily(ledger),
        "top_products_aug_oct": top,
        "below_reorder_level_2026-10-31": low,
        "stripe": stripe,
        "bank": bank,
        "customers": cust,
        "sales_report": sales_report(ledger),
        "stock_list": stock_list(ledger),
        "overlaps_and_corrections": overlaps_and_corrections(ledger),
        "keys_and_links": keys_and_links(ledger),
        "november": november(ledger, m),
        "files": files(ledger),
        "excel": excel(ledger),
        "questions": questions(ledger, m, top, low, stripe, bank, cust),
    }
