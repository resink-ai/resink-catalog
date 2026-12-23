"""The one true ledger of the fictional shop "Fernhill Tea Co." (August to November 2026).

Every exported file and the answer key are derived from the objects built here, so the files agree with each other
by construction. Standard library only; one fixed seed; money is `Decimal` with two places, rounded half up.

Shop facts (all invented):
- sells tea and teaware online in USD, shop time zone America/New_York (EDT -04:00 until 2026-11-01 02:00, then EST);
- tax 8% on merchandise after discounts, rounded half up per order; shipping 5.00 under 50.00 of merchandise, else
  free; shipping is not taxed;
- the discount code WELCOME10 takes 10% off the merchandise of a customer's first order (some first orders only);
- payments go through Stripe: one charge per order at order time, fee 2.9% + 0.30 rounded half up; a refund is a
  negative Stripe transaction with no fee returned;
- Stripe pays out every Monday (UTC) everything that became available (two days after the charge, UTC dates);
- the bank receives each payout the same day; rent, the Shopify plan and supplier invoices are paid from it.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

SEED = 20260808  # chosen so that three products end October below their reorder level and no stock goes negative
CENT = Decimal("0.01")
TAX_RATE = Decimal("0.08")
DISCOUNT_RATE = Decimal("0.10")
FREE_SHIPPING_FROM = Decimal("50.00")
SHIPPING_FEE = Decimal("5.00")
STRIPE_PCT = Decimal("0.029")
STRIPE_FIXED = Decimal("0.30")

START = date(2026, 8, 1)
END = date(2026, 11, 30)  # November is "next month"
STOCK_COUNT_AT = datetime(2026, 10, 31, 23, 59)  # local time of the stock list snapshot
DST_END_UTC = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)  # 02:00 EDT

EDT = timezone(timedelta(hours=-4))
EST = timezone(timedelta(hours=-5))


def money(x) -> Decimal:
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def shop_tz(utc: datetime):
    return EDT if utc < DST_END_UTC else EST


def local(naive_local: datetime) -> datetime:
    """A naive shop-local wall clock as an aware datetime (no wall clock in this data falls in the DST overlap)."""
    guess = naive_local.replace(tzinfo=EDT)
    return naive_local.replace(tzinfo=shop_tz(guess.astimezone(timezone.utc)))


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price: Decimal
    unit_cost: Decimal
    reorder_level: int
    initial_stock: int
    supplier: str
    weight: int  # how often it sells, relative


PRODUCTS = [
    Product("00412", "Sencha Green Tea 100g", Decimal("12.50"), Decimal("4.10"), 20, 60, "Teehaus Müller GmbH", 9),
    Product("00418", "Jasmine Pearls 50g", Decimal("16.00"), Decimal("5.80"), 15, 40, "Teehaus Müller GmbH", 6),
    Product("00733", "Earl Grey Blue Flower 100g", Decimal("11.00"), Decimal("3.60"), 20, 55, "Teehaus Müller GmbH", 8),
    Product("01095", "Assam Breakfast 250g", Decimal("14.50"), Decimal("4.90"), 15, 45, "Teehaus Müller GmbH", 7),
    Product("02210", "Rooibos Vanilla 100g", Decimal("9.50"), Decimal("3.20"), 12, 40, "Teehaus Müller GmbH", 5),
    Product("03307", "Chamomile Calm 50g", Decimal("8.00"), Decimal("2.40"), 12, 35, "Teehaus Müller GmbH", 4),
    Product("04450", "Oolong Iron Goddess 50g", Decimal("18.50"), Decimal("7.30"), 10, 25, "Teehaus Müller GmbH", 3),
    Product("05012", "Matcha Ceremonial 30g", Decimal("24.00"), Decimal("10.50"), 10, 30, "Teehaus Müller GmbH", 5),
    Product("08800", "Tea Sampler Box", Decimal("29.00"), Decimal("11.00"), 8, 20, "Teehaus Müller GmbH", 3),
    Product("10233", "Gooseneck Kettle 1L", Decimal("64.00"), Decimal("31.00"), 5, 14, "Céramique Dupré SARL", 2),
    Product("10240", "Glass Teapot 600ml", Decimal("32.00"), Decimal("13.50"), 6, 18, "Céramique Dupré SARL", 3),
    Product("11005", "Cast Iron Tetsubin 0.8L", Decimal("89.00"), Decimal("42.00"), 3, 8, "Céramique Dupré SARL", 1),
    Product("20017", "Bamboo Tea Scoop", Decimal("6.50"), Decimal("1.40"), 15, 40, "Céramique Dupré SARL", 4),
    Product("20018", "Paper Tea Filters x100", Decimal("4.50"), Decimal("0.90"), 20, 50, "Céramique Dupré SARL", 5),
]
BY_SKU = {p.sku: p for p in PRODUCTS}

FIRST = "Avery Blake Casey Devon Emery Finley Gray Harper Indra Jules Kai Lane Morgan Noor Oakley Parker Quinn Reese Sage Tatum Uma Vale Wren Yael Zion Ari Bo Cleo Dara Eli".split()  # noqa: E501
LAST = "Ashdown Brightwater Coldridge Dunmore Elmsworth Farrow Glenhaven Hollins Ivers Jessop Kettering Lowell Marchetti Northam Oduya Pellham Quarry Rowntree Stellan Thorne".split()  # noqa: E501
# (city, province code, zip prefix): New England and New Jersey zip codes start with 0, which is the point
PLACES = [
    ("Boston", "MA", "021"),
    ("Cambridge", "MA", "021"),
    ("Worcester", "MA", "016"),
    ("Providence", "RI", "029"),
    ("Hartford", "CT", "061"),
    ("Newark", "NJ", "071"),
    ("Princeton", "NJ", "085"),
    ("Burlington", "VT", "054"),
    ("Portland", "ME", "041"),
    ("Albany", "NY", "122"),
    ("Philadelphia", "PA", "191"),
    ("Baltimore", "MD", "212"),
]
STREETS = "Maple Cedar Harbor Mill Orchard Willow Station Chapel Bridge Meadow".split()


@dataclass
class Customer:
    customer_id: str  # 13 digits, like Shopify
    first: str
    last: str
    email: str
    city: str
    province: str
    zip: str
    zip4: str  # the ZIP+4 extension the checkout started to keep in November
    address1: str
    address2: str
    phone: str
    accepts_email: bool
    accepts_sms: bool
    tags: str
    weight: float

    @property
    def name(self) -> str:
        return f"{self.first} {self.last}"


@dataclass
class Line:
    sku: str
    qty: int
    price: Decimal  # unit price

    @property
    def gross(self) -> Decimal:
        return money(self.price * self.qty)


@dataclass
class Refund:
    refund_id: str  # Stripe re_...
    at: datetime  # aware, UTC
    lines: list[int]  # indexes of refunded lines; all of them for a full refund
    full: bool
    merchandise: Decimal  # merchandise value after discount
    tax: Decimal
    shipping: Decimal
    restock: bool

    @property
    def amount(self) -> Decimal:
        return self.merchandise + self.tax + self.shipping


@dataclass
class Order:
    number: int  # 1001 -> name "#1001"
    order_id: str  # 13 digits
    created: datetime  # aware, UTC
    customer: Customer
    lines: list[Line]
    discount_code: str
    charge_id: str
    cancelled_at: datetime | None = None
    refunds: list[Refund] = field(default_factory=list)

    @property
    def name(self) -> str:
        return f"#{self.number}"

    @property
    def created_local(self) -> datetime:
        return self.created.astimezone(shop_tz(self.created))

    @property
    def month(self) -> str:
        return self.created_local.strftime("%Y-%m")

    @property
    def gross(self) -> Decimal:
        return sum((ln.gross for ln in self.lines), Decimal("0.00"))

    @property
    def discount(self) -> Decimal:
        return money(self.gross * DISCOUNT_RATE) if self.discount_code else Decimal("0.00")

    @property
    def subtotal(self) -> Decimal:  # merchandise after discounts (Shopify's Subtotal)
        return self.gross - self.discount

    @property
    def shipping(self) -> Decimal:
        return Decimal("0.00") if self.subtotal >= FREE_SHIPPING_FROM else SHIPPING_FEE

    @property
    def tax(self) -> Decimal:
        return money(self.subtotal * TAX_RATE)

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.shipping + self.tax

    def line_net(self, i: int) -> Decimal:
        g = self.lines[i].gross
        return money(g * (1 - DISCOUNT_RATE)) if self.discount_code else g

    def refunded(self, as_of: datetime | None = None) -> Decimal:
        return sum((r.amount for r in self.refunds if as_of is None or r.at <= as_of), Decimal("0.00"))

    def financial_status(self, as_of: datetime | None = None) -> str:
        r = self.refunded(as_of)
        if r == 0:
            return "paid"
        return "refunded" if r == self.total else "partially_refunded"


@dataclass
class StripeTxn:
    txn_id: str  # txn_...
    created: datetime  # UTC
    category: str  # charge | refund
    source_id: str  # ch_... or re_...
    charge_id: str
    gross: Decimal
    fee: Decimal
    description: str
    customer_email: str
    order_name: str | None  # the shop order it belongs to; None for payment-link (wholesale) charges
    payout_id: str | None = None
    payout_date: date | None = None

    @property
    def net(self) -> Decimal:
        return self.gross - self.fee

    @property
    def available_on(self) -> date:
        return self.created.date() + timedelta(days=2)


@dataclass
class Payout:
    payout_id: str
    on: date  # UTC date; also the bank booking date
    txns: list[StripeTxn]

    @property
    def amount(self) -> Decimal:
        return sum((t.net for t in self.txns), Decimal("0.00"))


@dataclass
class BankRow:
    booked: date
    payee: str
    description: str
    amount: Decimal
    payout_id: str | None = None
    balance: Decimal = Decimal("0.00")


@dataclass
class Delivery:
    sku: str
    qty: int
    ordered: date
    delivered: date


@dataclass
class Ledger:
    products: list[Product]
    customers: list[Customer]
    orders: list[Order]
    stripe: list[StripeTxn]
    payouts: list[Payout]
    bank: list[BankRow]
    deliveries: list[Delivery]
    wholesale: list[StripeTxn]
    opening_balance: Decimal


class _Ids:
    ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.seen: set[str] = set()

    def make(self, prefix: str, n: int = 24) -> str:
        while True:
            v = prefix + "".join(self.rng.choice(self.ALPHABET) for _ in range(n))
            if v not in self.seen:
                self.seen.add(v)
                return v

    def digits(self, first: str, n: int = 13) -> str:
        while True:
            v = first + "".join(self.rng.choice("0123456789") for _ in range(n - len(first)))
            if v not in self.seen:
                self.seen.add(v)
                return v


def _customers(rng: random.Random, ids: _Ids) -> list[Customer]:
    out = []
    used = set()
    for i in range(64):
        while True:
            first, last = rng.choice(FIRST), rng.choice(LAST)
            if (first, last) not in used:
                used.add((first, last))
                break
        city, prov, prefix = PLACES[i % len(PLACES)] if i < 24 else rng.choice(PLACES)
        z = prefix + f"{rng.randrange(0, 100):02d}"
        out.append(
            Customer(
                customer_id=ids.digits("7"),
                first=first,
                last=last,
                email=f"{first.lower()}.{last.lower()}@example.com",
                city=city,
                province=prov,
                zip=z,
                zip4=f"{rng.randrange(1, 10000):04d}",
                address1=f"{rng.randrange(1, 400)} {rng.choice(STREETS)} Street",
                address2=f"Apt {rng.randrange(1, 30)}" if rng.random() < 0.2 else "",
                phone=f"+1 555 01{rng.randrange(0, 100):02d} {rng.randrange(1000, 10000)}",
                accepts_email=rng.random() < 0.6,
                accepts_sms=rng.random() < 0.2,
                tags=rng.choice(["", "", "", "newsletter", "vip", "wholesale-lead"]),
                weight=rng.choice([0.5, 1, 1, 1, 2, 4]),
            )
        )
    return out


def _export_time_for(month: str) -> datetime:
    """When the order export that is the final word on a month's orders was taken (UTC). Refunds are made before it,
    so the latest export of each month holds the truth for that month."""
    return {
        "2026-08": local(datetime(2026, 9, 2, 10, 0)),
        "2026-09": local(datetime(2026, 10, 3, 16, 0)),
        "2026-10": local(datetime(2026, 11, 3, 10, 0)),  # the corrected October export
        "2026-11": local(datetime(2026, 12, 2, 10, 0)),
    }[month].astimezone(timezone.utc)


def build(seed: int = SEED) -> Ledger:
    rng = random.Random(seed)
    ids = _Ids(rng)
    customers = _customers(rng, ids)
    weights = [c.weight for c in customers]
    ordered_before: set[str] = set()
    orders: list[Order] = []
    number = 1001
    day = START
    while day <= END:
        n = rng.choice([0, 1, 1, 2, 2, 2, 3, 3, 4])
        if day.weekday() >= 5:
            n += 1
        times = sorted(rng.randrange(7 * 60, 23 * 60 + 30) for _ in range(n))
        if day == date(2026, 8, 31):
            times.append(21 * 60 + 15)  # 21:15 EDT = 01:15 UTC on 1 September: a month boundary in UTC
        if day == date(2026, 10, 31):
            times += [14 * 60 + 5, 19 * 60 + 40]  # after the 12:00 export of October: only the corrected file has them
        for t in sorted(times):
            created = local(datetime(day.year, day.month, day.day, t // 60, t % 60, rng.randrange(60)))
            cust = rng.choices(customers, weights)[0]
            k = rng.choices([1, 2, 3], [5, 3, 1])[0]
            skus = rng.choices(PRODUCTS, [p.weight for p in PRODUCTS], k=k)
            seen, lines = set(), []
            for p in skus:
                if p.sku in seen:
                    continue
                seen.add(p.sku)
                lines.append(Line(p.sku, rng.choices([1, 2, 3], [7, 2, 1])[0], p.price))
            first_order = cust.email not in ordered_before
            ordered_before.add(cust.email)
            code = "WELCOME10" if first_order and rng.random() < 0.35 else ""
            orders.append(
                Order(
                    number=number,
                    order_id=ids.digits("6"),
                    created=created.astimezone(timezone.utc),
                    customer=cust,
                    lines=lines,
                    discount_code=code,
                    charge_id=ids.make("ch_3Q", 21),
                )
            )
            number += 1
        day += timedelta(days=1)

    # refunds and cancellations, before the final export of the order's month
    for o in orders:
        roll = rng.random()
        if roll >= 0.09:
            continue
        deadline = _export_time_for(o.month) - timedelta(hours=2)
        at = min(o.created + timedelta(days=rng.randrange(1, 7), hours=rng.randrange(0, 9)), deadline)
        if at <= o.created:
            at = o.created + timedelta(hours=1)
        if roll < 0.02:  # cancelled and refunded in full
            o.cancelled_at = at
            o.refunds.append(
                Refund(ids.make("re_3Q", 21), at, list(range(len(o.lines))), True, o.subtotal, o.tax, o.shipping, True)
            )
        elif roll < 0.05 or len(o.lines) == 1:  # returned in full
            o.refunds.append(
                Refund(
                    ids.make("re_3Q", 21),
                    at,
                    list(range(len(o.lines))),
                    True,
                    o.subtotal,
                    o.tax,
                    o.shipping,
                    rng.random() < 0.5,
                )
            )
        else:  # one line refunded (damaged in transit: not restocked)
            i = rng.randrange(len(o.lines))
            net = o.line_net(i)
            o.refunds.append(
                Refund(ids.make("re_3Q", 21), at, [i], False, net, money(net * TAX_RATE), Decimal("0.00"), False)
            )

    # Two partial refunds, so that `partially_refunded` and a refund after a discount are in the data:
    # - an October order with several lines, one line refunded on 1 November: only the corrected October file has it;
    # - the first discounted order with several lines, one line (damaged in transit) refunded four days later.
    late = next(
        o for o in orders if o.created_local.date() >= date(2026, 10, 27) and len(o.lines) > 1 and not o.refunds
    )
    disc = next(o for o in orders if o.discount_code and len(o.lines) > 1 and not o.refunds)
    for o, at, i in (
        (late, datetime(2026, 11, 1, 15, 30, tzinfo=timezone.utc), 0),
        (disc, disc.created + timedelta(days=4), 1),
    ):
        net = o.line_net(i)
        o.refunds.append(
            Refund(ids.make("re_3Q", 21), at, [i], False, net, money(net * TAX_RATE), Decimal("0.00"), False)
        )

    # Stripe: charges, refunds and payment-link charges that belong to no shop order
    stripe: list[StripeTxn] = []
    for o in orders:
        stripe.append(
            StripeTxn(
                ids.make("txn_3Q", 21),
                o.created,
                "charge",
                o.charge_id,
                o.charge_id,
                o.total,
                money(o.total * STRIPE_PCT + STRIPE_FIXED),
                f"Shopify order {o.name}",
                o.customer.email,
                o.name,
            )
        )
        for r in o.refunds:
            stripe.append(
                StripeTxn(
                    ids.make("txn_3Q", 21),
                    r.at,
                    "refund",
                    r.refund_id,
                    o.charge_id,
                    -r.amount,
                    Decimal("0.00"),
                    f"Refund for Shopify order {o.name}",
                    o.customer.email,
                    o.name,
                )
            )
    wholesale = []
    for when, amount, who, inv in [
        (datetime(2026, 8, 14, 15, 2, 11), "480.00", "Riverside Café LLC", "W-1041"),
        (datetime(2026, 9, 9, 13, 40, 52), "1,236.40", "Northgate Coffee Bar", "W-1042"),
        (datetime(2026, 10, 6, 16, 18, 3), "312.75", "Riverside Café LLC", "W-1043"),
        (datetime(2026, 10, 30, 21, 55, 30), "958.20", "Lakeside Bakehouse", "W-1044"),
        (datetime(2026, 11, 17, 14, 9, 45), "640.00", "Northgate Coffee Bar", "W-1045"),
    ]:
        amt = Decimal(amount.replace(",", ""))
        ch = ids.make("ch_3Q", 21)
        t = StripeTxn(
            ids.make("txn_3Q", 21),
            when.replace(tzinfo=timezone.utc),
            "charge",
            ch,
            ch,
            amt,
            money(amt * STRIPE_PCT + STRIPE_FIXED),
            f"Payment link: wholesale invoice {inv} ({who})",
            f"accounts.{inv.lower()}@example.com",
            None,
        )
        stripe.append(t)
        wholesale.append(t)
    stripe.sort(key=lambda t: (t.created, t.txn_id))

    # weekly payouts on Mondays (UTC dates), of everything available by then
    payouts: list[Payout] = []
    d = START
    while d.weekday() != 0:
        d += timedelta(days=1)
    last_payout_day = date(2026, 11, 30)
    while d <= last_payout_day:
        due = [t for t in stripe if t.payout_id is None and t.available_on <= d]
        if due:
            p = Payout(ids.make("po_1Q", 22), d, due)
            for t in due:
                t.payout_id, t.payout_date = p.payout_id, d
            payouts.append(p)
        d += timedelta(days=7)

    # stock: deliveries on Mondays when an item is below 1.5 x its reorder level; none 12 Oct - 1 Nov
    deliveries: list[Delivery] = []
    events: list[tuple[datetime, str, int]] = []  # (local naive time, sku, change)
    for o in orders:
        t = o.created_local.replace(tzinfo=None)
        for ln in o.lines:
            events.append((t, ln.sku, -ln.qty))
        for r in o.refunds:
            if r.restock:
                rt = r.at.astimezone(shop_tz(r.at)).replace(tzinfo=None)
                for i in r.lines:
                    events.append((rt, o.lines[i].sku, o.lines[i].qty))
    stock = {p.sku: p.initial_stock for p in PRODUCTS}
    d = START
    while d <= END:
        if d.weekday() == 0 and not date(2026, 10, 12) <= d <= date(2026, 11, 1):  # the supplier paused
            cut = datetime(d.year, d.month, d.day)
            level = dict(stock)
            for t, sku, ch in events:
                if t < cut:
                    level[sku] += ch
            for dl in deliveries:
                if datetime(dl.delivered.year, dl.delivered.month, dl.delivered.day, 9) < cut:
                    level[dl.sku] += dl.qty
            for p in PRODUCTS:
                pending = any(x.sku == p.sku and x.delivered >= d for x in deliveries)
                if level[p.sku] < p.reorder_level * 3 // 2 and not pending:
                    deliveries.append(Delivery(p.sku, p.reorder_level * 2, d, d + timedelta(days=4)))
        d += timedelta(days=1)
    for dl in deliveries:
        events.append((datetime(dl.delivered.year, dl.delivered.month, dl.delivered.day, 9), dl.sku, dl.qty))
    events.sort()
    for t, sku, ch in events:
        stock[sku] += ch
        if stock[sku] < 0:
            raise AssertionError(f"stock of {sku} below zero at {t}: raise its initial stock")

    # bank
    rows: list[BankRow] = []
    for p in payouts:
        rows.append(BankRow(p.on, "STRIPE", f"STRIPE PAYOUTS {p.payout_id}", p.amount, p.payout_id))
    for m in (8, 9, 10, 11):
        rows.append(
            BankRow(
                date(2026, m, 1),
                "Harbour Lane Properties",
                f"Rent {date(2026, m, 1):%B} storage unit",
                Decimal("-850.00"),
            )
        )
        rows.append(
            BankRow(date(2026, m, 4), "Shopify", f"Shopify Basic plan {date(2026, m, 1):%b %Y}", Decimal("-39.00"))
        )
    by_supplier_week: dict[tuple[str, date], Decimal] = {}
    for dl in deliveries:
        k = (BY_SKU[dl.sku].supplier, dl.delivered)
        by_supplier_week[k] = by_supplier_week.get(k, Decimal("0.00")) + BY_SKU[dl.sku].unit_cost * dl.qty
    for (supplier, when), amt in sorted(by_supplier_week.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        inv = f"INV-{when:%m%d}-{'TM' if 'Müller' in supplier else 'CD'}"
        rows.append(BankRow(when + timedelta(days=1), supplier, f"Invoice {inv} – teas and teaware", -money(amt)))
    rows.sort(key=lambda r: (r.booked, r.amount < 0, r.description))
    bal = Decimal("4215.30")
    opening = bal
    for r in rows:
        bal += r.amount
        r.balance = bal
    return Ledger(PRODUCTS, customers, orders, stripe, payouts, rows, deliveries, wholesale, opening)


def stock_at(ledger: Ledger, at_local: datetime) -> dict[str, int]:
    """Units on hand per SKU at a shop-local wall clock."""
    level = {p.sku: p.initial_stock for p in ledger.products}
    for o in ledger.orders:
        if o.created_local.replace(tzinfo=None) <= at_local:
            for ln in o.lines:
                level[ln.sku] -= ln.qty
        for r in o.refunds:
            if r.restock and r.at.astimezone(shop_tz(r.at)).replace(tzinfo=None) <= at_local:
                for i in r.lines:
                    level[o.lines[i].sku] += o.lines[i].qty
    for dl in ledger.deliveries:
        if datetime(dl.delivered.year, dl.delivered.month, dl.delivered.day, 9) <= at_local:
            level[dl.sku] += dl.qty
    return level
