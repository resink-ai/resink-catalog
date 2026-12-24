"""Generate the shop's export folders (stage 1 and stage 2), its own Excel workbooks (`excel/`), the answer key and a
flat dump of the ledger.

    python3 acceptance/generate.py OUT_DIR

Standard library only, fixed seed: the same command always writes the same bytes (`--check` compares with the
committed answer key and file hashes).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from shop.answer_key import build_key  # noqa: E402
from shop.excel import write_excel  # noqa: E402
from shop.exports import write_stage  # noqa: E402
from shop.ledger import build  # noqa: E402


def ledger_dump(ledger) -> list[dict]:
    """One JSON object per order, refund, Stripe transaction, payout and bank row: what the hand checks read."""
    out = []
    for o in ledger.orders:
        out.append(
            {
                "kind": "order",
                "name": o.name,
                "created_local": o.created_local.isoformat(),
                "month": o.month,
                "customer": o.customer.email,
                "discount_code": o.discount_code,
                "lines": [{"sku": ln.sku, "qty": ln.qty, "price": str(ln.price)} for ln in o.lines],
                "gross": str(o.gross),
                "discount": str(o.discount),
                "subtotal": str(o.subtotal),
                "shipping": str(o.shipping),
                "tax": str(o.tax),
                "total": str(o.total),
                "charge_id": o.charge_id,
                "cancelled": o.cancelled_at is not None,
            }
        )
        for r in o.refunds:
            out.append(
                {
                    "kind": "refund",
                    "order": o.name,
                    "at_utc": r.at.isoformat(),
                    "full": r.full,
                    "merchandise": str(r.merchandise),
                    "tax": str(r.tax),
                    "shipping": str(r.shipping),
                    "amount": str(r.amount),
                    "refund_id": r.refund_id,
                }
            )
    for t in ledger.stripe:
        out.append(
            {
                "kind": "stripe",
                "txn": t.txn_id,
                "created_utc": t.created.isoformat(),
                "category": t.category,
                "gross": str(t.gross),
                "fee": str(t.fee),
                "net": str(t.net),
                "order": t.order_name,
                "payout": t.payout_id,
            }
        )
    for p in ledger.payouts:
        out.append({"kind": "payout", "payout": p.payout_id, "date": str(p.on), "amount": str(p.amount)})
    for b in ledger.bank:
        out.append(
            {
                "kind": "bank",
                "booked": str(b.booked),
                "payee": b.payee,
                "amount": str(b.amount),
                "payout": b.payout_id,
                "balance": str(b.balance),
            }
        )
    return out


def generate(out: Path) -> dict:
    ledger = build()
    if out.exists():
        shutil.rmtree(out)
    hashes = {}
    for stage in (1, 2):
        root = out / f"stage{stage}" / "exports"
        for f in write_stage(ledger, root, stage):
            hashes[str(f.relative_to(out))] = hashlib.sha256(f.read_bytes()).hexdigest()
    for f in write_excel(ledger, out / "excel"):
        hashes[f.relative_to(out).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    key = build_key(ledger)
    (out / "answer_key.json").write_text(json.dumps(key, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    with (out / "ledger.jsonl").open("w", encoding="utf-8") as f:
        for rec in ledger_dump(ledger):
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    (out / "hashes.json").write_text(json.dumps(hashes, indent=1, sort_keys=True) + "\n")
    return {"answer_key": key, "hashes": hashes}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", type=Path)
    ap.add_argument("--check", action="store_true", help="fail unless the output equals the committed copies")
    args = ap.parse_args()
    res = generate(args.out)
    print(f"wrote {len(res['hashes'])} files, answer_key.json and ledger.jsonl to {args.out}")
    if args.check:
        committed = HERE / "answer_key.json"
        same_key = committed.read_text(encoding="utf-8") == (args.out / "answer_key.json").read_text(encoding="utf-8")
        same_files = json.loads((HERE / "hashes.json").read_text()) == res["hashes"]
        print(f"answer key {'unchanged' if same_key else 'DIFFERS'}; files {'unchanged' if same_files else 'DIFFER'}")
        return 0 if same_key and same_files else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
