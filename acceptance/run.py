"""Acceptance run of the Local Catalog on the fictional shop: one command, no AI, no cloud, no browser.

    python3 acceptance/run.py [--deps locked|clean|both] [--check] [--out DIR]

1. generates the shop (stage 1 and 2) and the answer key, and runs the self-checks (files == key);
2. builds the product's wheel from the working tree (tracked and new files, copied elsewhere, so the checkout is
   never written to) with RESINK_CATALOG_NO_UI=1 (the UI is not under test), and installs it in a new virtual
   environment with `uv`: `--deps locked` pins every dependency to `uv.lock`, `--deps clean` resolves them as a
   user's fresh install would;
3. imports stage 1 with the CLI into a temporary catalog home (`--home` and RESINK_CATALOG_HOME; never
   ~/.resink-catalog), reads it back through the public Python API (`probe.py`), grades every check;
4. replaces the October file with the corrected one, adds November, runs `scan --apply` and `import`, grades again;
5. imports the minimal reproduction files in `repro/` and grades them;
6. writes results.json and results.md to --out, prints the counts and the run time.

`--check` compares the results with `known_failures.json` and fails on any difference: a new failure, a listed
failure that changed, or a listed one that now passes (remove it from the list). `--deps both` runs the locked
install (which gates) and the clean one, and writes `deps-diff.md`: the versions and results that differ.

Results: correct | flagged (wrong or refused, and the product says so: an import error or note, or the query is
refused with a message) | SILENTLY WRONG (the import reports success with no note, and data is wrong) |
not supported (the product declines the file kind by design and says so).
Standard library only (the product runs in its own environment).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

from generate import generate  # noqa: E402
from selfcheck import euro, money, rows  # noqa: E402

CORRECT, FLAGGED, SILENT, UNSUPPORTED = "correct", "flagged", "SILENTLY WRONG", "not supported"
Z = Decimal("0.00")
RESULTS: list[dict] = []
QUESTIONS: list[dict] = []  # every question the product asked, and the answer given (the truth, as the owner knows it)


def record(cid, area, check, result, expected, actual, harm="", evidence="", repro=""):
    RESULTS.append(
        dict(
            id=cid,
            area=area,
            check=check,
            result=result,
            expected=str(expected),
            actual=str(actual),
            harm=harm,
            evidence=evidence,
            repro=repro,
        )
    )


def sh(cmd, env=None, cwd=None, check=True) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"command failed ({p.returncode}): {' '.join(map(str, cmd))}\n{p.stdout}\n{p.stderr}")
    return p


# ------------------------------------------------------------------ build and install the product


def _copy_tree(product: Path, dest: Path) -> str:
    """The working tree (tracked and untracked files that git does not ignore), so local changes are tested too."""
    listed = (
        subprocess.run(
            ["git", "-C", str(product), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .split("\0")
    )
    for rel in filter(None, listed):
        src = product / rel
        if src.is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / rel)
    rev = sh(["git", "-C", str(product), "rev-parse", "--short", "HEAD"]).stdout.strip()
    dirty = sh(["git", "-C", str(product), "status", "--porcelain", "--untracked-files=no"]).stdout.strip()
    return rev + ("+changes" if dirty else "")


def build_wheel(product: Path, out: Path) -> tuple[Path, str]:
    build = out / "build"
    (build / "src").mkdir(parents=True)
    rev = _copy_tree(product, build / "src")
    env = os.environ | {"RESINK_CATALOG_NO_UI": "1"}
    sh(["uv", "build", "--wheel", "--out-dir", str(build / "dist")], env=env, cwd=build / "src")
    return next((build / "dist").glob("*.whl")), rev


def install(product: Path, wheel: Path, rev: str, out: Path, deps: str) -> Path:
    venv = out / "venv"
    sh(["uv", "venv", "-q", "--python", f"{sys.version_info.major}.{sys.version_info.minor}", str(venv)])
    env = os.environ | {"VIRTUAL_ENV": str(venv)}
    if deps == "locked":  # exactly the versions in uv.lock, for this platform and Python
        req = out / "requirements-locked.txt"
        sh(
            ["uv", "export", "--locked", "--no-dev", "--no-hashes", "--no-emit-project", "-q", "-o", str(req)],
            cwd=product,
        )
        sh(["uv", "pip", "install", "-q", "-r", str(req), str(wheel)], env=env)
    else:
        sh(["uv", "pip", "install", "-q", str(wheel)], env=env)
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")
    versions = sh(
        [
            str(bindir / "python"),
            "-c",
            "import duckdb, pyiceberg, pyarrow, pandas, resink_catalog; print("
            "resink_catalog.__version__, duckdb.__version__, pyiceberg.__version__, pyarrow.__version__, "
            "pandas.__version__)",
        ]
    ).stdout.split()
    freeze = sh(["uv", "pip", "freeze", "-q"], env=env).stdout.splitlines()
    (out / "product.json").write_text(
        json.dumps(
            {
                "rev": rev,
                "wheel": wheel.name,
                "deps": deps,
                "resink_catalog": versions[0],
                "duckdb": versions[1],
                "pyiceberg": versions[2],
                "pyarrow": versions[3],
                "pandas": versions[4],
                "freeze": freeze,
            },
            indent=1,
        )
    )
    return bindir


class Product:
    def __init__(self, bindir: Path, home: Path):
        real = Path.home() / ".resink-catalog"
        if home.resolve() == real.resolve() or real.resolve() in home.resolve().parents:
            raise SystemExit("refusing to use ~/.resink-catalog")
        self.bin, self.home = bindir, home
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("RESINK_")} | {
            "RESINK_CATALOG_HOME": str(home),
            "HOME": str(home.parent / "fake-home"),
        }
        (home.parent / "fake-home").mkdir(parents=True, exist_ok=True)

    def cli(self, *args) -> tuple[int, object, str]:
        p = sh([str(self.bin / "resink-catalog"), *args, "--home", str(self.home), "--json"], env=self.env, check=False)
        try:
            payload = json.loads(p.stdout) if p.stdout.strip() else None
        except json.JSONDecodeError:
            payload = p.stdout
        return p.returncode, payload, p.stderr

    def probe(self, queries: dict, dump=True) -> dict:
        spec = self.home.parent / f"spec-{self.home.name}.json"
        spec.write_text(json.dumps({"dump": dump, "queries": queries}))
        p = sh([str(self.bin / "python"), str(HERE / "probe.py"), str(self.home), str(spec)], env=self.env)
        out = json.loads(p.stdout)
        for res in [*out["tables"].values(), *out["queries"].values()]:
            exact_decimals(res)
        return out


def exact_decimals(res: dict) -> None:
    """A decimal comes as text ("19.99") with its column type; read it back as an exact Decimal, so a money check
    compares it exactly, with no rounding."""
    dec = [i for i, t in enumerate(res.get("types") or []) if str(t).startswith("decimal")]
    for r in res.get("rows") or [] if dec else []:
        for i in dec:
            if r[i] is not None:
                r[i] = Decimal(str(r[i]))


# ------------------------------------------------------------------ what each file means (the file oracle)

ORDERS = {
    "ts_offset": ["Paid at", "Fulfilled at", "Created at", "Cancelled at"],
    "money": [
        "Subtotal",
        "Shipping",
        "Taxes",
        "Total",
        "Discount Amount",
        "Lineitem price",
        "Refunded Amount",
        "Outstanding Balance",
        "Lineitem discount",
        "Tax 1 Value",
    ],
    "int": ["Lineitem quantity"],
    "code": ["Lineitem sku", "Billing Zip", "Shipping Zip"],
    "id": ["Id"],
    "bool_yn": ["Accepts Marketing"],
    "bool_tf": ["Lineitem requires shipping", "Lineitem taxable"],
    "empty": ["Lineitem compare at price", "Notes", "Billing Company", "Employee", "Tax 2 Name"],
}
STRIPE = {
    "ts": ["automatic_payout_effective_at", "created_utc", "available_on_utc"],
    "money": ["gross", "fee", "net", "customer_facing_amount"],
    "code": ["balance_transaction_id", "charge_id", "automatic_payout_id"],
}
BANK = {
    "date_dmy": ["Booking date", "Value date"],
    "euro": ["Amount", "Balance"],
    "text_1252": ["Payee", "Counterparty", "Description"],
}
CUSTOMERS = {
    "id": ["Customer ID"],
    "bool_yn": ["Accepts Email Marketing", "Accepts SMS Marketing", "Tax Exempt"],
    "code": ["Default Address Zip"],
    "money": ["Total Spent"],
    "int": ["Total Orders"],
    "empty": ["Default Address Company", "Note"],
}
SALES = {
    "date_mdy": ["Day"],
    "int": ["Orders"],
    "money_text": ["Gross sales", "Discounts", "Returns", "Net sales", "Shipping", "Taxes", "Total sales"],
}
STOCK = {
    "code": ["SKU"],
    "int": ["On hand", "Reorder level"],
    "money_text": ["Unit cost", "Stock value"],
    "text": ["Product", "Supplier"],
}

FILE_KINDS = {  # folder/prefix -> (spec, encoding, delimiter, title lines, has a Total row)
    "shopify/orders_export": (ORDERS, "utf-8", ",", 0, False),
    "stripe/payout_reconciliation": (STRIPE, "utf-8", ",", 0, False),
    "bank/bank_statement": (BANK, "cp1252", ";", 4, False),
    "shopify/customers_export": (CUSTOMERS, "utf-8", ",", 0, False),
    "shopify/sales_over_time": (SALES, "utf-8", ",", 3, True),
    "stock/stock_list": (STOCK, "utf-8-sig", ",", 3, True),
}
KIND_LABEL = {
    "ts_offset": "timestamps with UTC offset (`2026-08-31 21:15:53 -0400`)",
    "money": "money amounts",
    "int": "whole numbers",
    "code": "codes with leading zeros",
    "id": "13-digit ids",
    "bool_yn": "yes/no flags",
    "bool_tf": "true/false flags",
    "empty": "empty optional columns",
    "ts": "UTC timestamps",
    "date_dmy": "day-first dates (`03/08/2026`)",
    "euro": "decimal-comma amounts (`-1.234,50`)",
    "text_1252": "Windows-1252 text (`Müller`, `Dupré`, `–`)",
    "date_mdy": "month-first dates (`08/01/2026`)",
    "money_text": "currency text (`$1,234.50`, `($45.00)`)",
    "text": "text",
}


def truth(kind: str, s: str):
    if s is None or s == "":
        return None
    if kind in ("code", "text", "text_1252", "empty", "id"):
        return s
    if kind == "int":
        return int(s)
    if kind == "money":
        return Decimal(s)
    if kind == "money_text":
        return money(s)
    if kind == "euro":
        return euro(s)
    if kind == "bool_yn":
        return {"yes": True, "no": False}[s]
    if kind == "bool_tf":
        return {"true": True, "false": False}[s]
    if kind == "date_dmy":
        d, m, y = s.split("/")
        return f"{y}-{m}-{d}"
    if kind == "date_mdy":
        m, d, y = s.split("/")
        return f"{y}-{m}-{d}"
    if kind == "ts":
        return s.replace(" ", "T")
    if kind == "ts_offset":
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S %z")
    raise ValueError(kind)


def compare(kind: str, raw: str, v) -> str:
    """ok | text (the file's text kept, where a number, date or flag was meant) | wrong"""
    t = truth(kind, raw)
    if t is None:
        return "ok" if v in (None, "") else "wrong"
    if kind in ("code", "text", "text_1252", "empty"):
        return "ok" if v == t else "wrong"
    if kind == "id":
        return "ok" if (isinstance(v, int) and not isinstance(v, bool) and str(v) == t) or v == t else "wrong"
    if isinstance(v, str) and v == raw:
        return "text"
    if kind == "int":
        return "ok" if isinstance(v, int) and not isinstance(v, bool) and v == t else "wrong"
    if kind in ("money", "money_text", "euro"):
        if isinstance(v, Decimal):  # an exact amount: compared exactly, no rounding
            return "ok" if v == t else "wrong"
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            try:
                return "ok" if Decimal(repr(v)).quantize(Decimal("0.01")) == t else "wrong"
            except InvalidOperation:
                return "wrong"
        return "wrong"
    if kind in ("bool_yn", "bool_tf"):
        return "ok" if v is t else "wrong"
    if kind in ("date_dmy", "date_mdy", "ts"):
        return "ok" if v == t else "wrong"
    if kind == "ts_offset":
        try:
            got = datetime.fromisoformat(str(v))
        except ValueError:
            return "wrong"
        if got.tzinfo is None:  # a timestamp without zone: right if it is the UTC instant or the wall clock
            return "ok" if got in (t.astimezone(timezone.utc).replace(tzinfo=None), t.replace(tzinfo=None)) else "wrong"
        return "ok" if got == t else "wrong"
    raise ValueError(kind)


def kind_of(path: Path):
    rel = f"{path.parent.name}/{path.name}"
    for prefix, spec in FILE_KINDS.items():
        if rel.startswith(prefix):
            return prefix, spec
    return None, None


def file_rows(path: Path, spec) -> tuple[list[str], list[dict]]:
    _, enc, delim, title, total = spec
    data = rows(path, "utf-8" if enc == "utf-8-sig" else enc, delim, skip=title)
    header = list(data[0].keys()) if data else []
    if total:
        data = [r for r in data if next(iter(r.values())) != "Total"]
    return header, data


# Files whose records may repeat in other files of the export (an order in two monthly exports): a record left
# out of one file because another file's copy is kept is graded against that copy. Columns a later copy may
# legitimately change (status, refunds, fulfilment, payment, cancelling) are not compared for such a copy.
RECORD_KEY = {"shopify/orders_export": "Name"}
MAY_CHANGE = re.compile(r"status|refund|fulfil|payment|paid|cancel|outstanding|updated", re.IGNORECASE)


def kept_rows(snapshot: dict, table: str, source_file: str, key: str, frows: list[dict]) -> list[dict]:
    """The table rows of a file's records, wherever the kept copy is; rows from another file are marked."""
    t = snapshot["tables"].get(table)
    if t is None:
        return []
    by_key: dict = defaultdict(lambda: defaultdict(list))
    for r in (dict(zip(t["columns"], r, strict=True)) for r in t["rows"]):
        by_key[str(r.get(key))][r.get("_source_file")].append(r)
    out = []
    for k in dict.fromkeys(str(r[key]) for r in frows):
        copies = by_key.get(k, {})
        if source_file in copies:
            out += copies[source_file]
        elif copies:
            out += [{**r, "_kept_from_other_file": True} for r in next(iter(copies.values()))]
    return out


def table_rows(snapshot: dict, table: str, source_file: str | None) -> tuple[list[str], list[dict]]:
    t = snapshot["tables"].get(table)
    if t is None:
        return [], []
    out = [dict(zip(t["columns"], r, strict=True)) for r in t["rows"]]
    if source_file and "_source_file" in t["columns"]:
        out = [r for r in out if r["_source_file"] == source_file]
    return t["columns"], out


def notes_by_table(import_payloads: list) -> dict[str, list[str]]:
    notes = defaultdict(list)
    for payload in import_payloads:
        for r in payload or []:
            if isinstance(r, dict):
                for n in r.get("notes") or []:
                    notes[r["table"]].append(n)
                if r.get("error"):
                    notes[r["table"]].append(f"error on {Path(r['path']).name}: {r['error']}")
    return notes


def grade_files(stage: str, exports: Path, snap: dict, notes: dict, repro_of: dict, only=None) -> None:
    """For each kind of file: rows, header, and every column kind, against the file read with the standard library."""
    sources = {s["path"]: s for s in snap["sources"]}
    per_kind: dict[str, list[tuple[Path, dict]]] = defaultdict(list)
    for f in sorted(exports.rglob("*.csv")):
        prefix, _ = kind_of(f)
        if prefix and (only is None or prefix in only):
            per_kind[prefix].append((f, sources.get(str(f.resolve()))))
    for prefix, files in per_kind.items():
        spec = FILE_KINDS[prefix]
        kinds = spec[0]
        n = 0
        stats = defaultdict(lambda: defaultdict(Counter))  # kind -> column -> status counts
        examples = defaultdict(dict)
        row_issues, header_issues, missing = [], [], []
        stored_as = {  # a renamed column is stored under the table's name, and the note says so
            (m.group(2), m.group(1)): m.group(3)
            for t in {s["target_table"] for _, s in files if s}
            for x in notes.get(t, [])
            if (m := re.match(r"column (.+) of (\S+) is stored as (.+?) \(", x))
        }
        for f, src in files:
            header, frows = file_rows(f, spec)
            if src is None or src["status"] != "imported":
                missing.append(
                    f"{f.name}: {src['status'] if src else 'not found'}"
                    + (f" ({src['error']})" if src and src.get("error") else "")
                )
                continue
            cols, trows = table_rows(snap, src["target_table"], f.name)
            moved = {c: t for (fname, c), t in stored_as.items() if fname == f.name}
            if moved:
                trows = [{**tr, **{c: tr.get(t) for c, t in moved.items()}} for tr in trows]
                cols = [*cols, *moved]
            if prefix in RECORD_KEY and RECORD_KEY[prefix] in header:
                trows = kept_rows(snap, src["target_table"], f.name, RECORD_KEY[prefix], frows)
            want_cols = [c for c in header if c]
            have = [c for c in cols if c != "_source_file"]
            if [c for c in want_cols if c not in have]:
                header_issues.append(
                    f"{f.name} -> {src['target_table']}: columns {have[:4]}... instead of {want_cols[:4]}..."
                )
            if len(trows) != len(frows):
                row_issues.append(f"{f.name}: {len(trows)} rows in the table, {len(frows)} data rows in the file")
            for kind, columns in kinds.items():
                for c in columns:
                    if c not in header:
                        continue
                    for fr, tr in zip(frows, trows, strict=False):  # a Total row makes the table longer: its own check
                        if tr.get("_kept_from_other_file") and MAY_CHANGE.search(c):
                            continue  # a later copy of the record may have changed it
                        st = compare(kind, fr[c], tr.get(c, "<missing column>")) if c in tr else "missing"
                        stats[kind][c][st] += 1
                        if st != "ok" and c not in examples[kind]:
                            examples[kind][c] = f"{f.name}: file {fr[c]!r} -> table {tr.get(c)!r}"
                        if kind == "ts_offset" and st == "ok" and tr.get(c) is not None and "+" not in str(tr[c]):
                            # the clock as written: the moment must be in the column added beside it
                            m = f"{c} (UTC)"
                            mt = tr.get(m)
                            ok = mt is not None and "+" in str(mt) and compare(kind, fr[c], mt) == "ok"
                            stats[kind][m]["ok" if ok else "wrong" if m in tr else "missing"] += 1
                            if not ok and m not in examples[kind]:
                                examples[kind][m] = f"{f.name}: file {fr[c]!r} -> table {m} {mt!r}"
            n += 1
        area = f"{stage} {prefix}"
        tables = sorted({s["target_table"] for _, s in files if s})
        tnotes = [x for t in tables for x in notes.get(t, [])]
        if missing:
            record(
                f"{stage}:{prefix}:import",
                area,
                "every file imported",
                SILENT if not tnotes else FLAGGED,
                "imported",
                "; ".join(missing),
                evidence="; ".join(tnotes[:3]),
            )
        else:
            record(
                f"{stage}:{prefix}:import",
                area,
                f"{len(files)} file(s) imported",
                CORRECT,
                "imported",
                f"imported into {', '.join(tables)}",
            )
        if n == 0:
            continue
        record(
            f"{stage}:{prefix}:header",
            area,
            "header found (title lines above it skipped)",
            CORRECT if not header_issues else SILENT,
            "the file's column names",
            "; ".join(header_issues) or "ok",
            harm="every column unusable by name" if header_issues else "",
            repro=repro_of.get("header", ""),
        )
        total_row = spec[4]
        record(
            f"{stage}:{prefix}:rows",
            area,
            "row count = data rows" + (" (the Total row is not data)" if total_row else ""),
            CORRECT if not row_issues else SILENT,
            "data rows of each file",
            "; ".join(row_issues) or "equal",
            harm="sums and counts include the Total row"
            if row_issues and total_row
            else ("rows lost or added" if row_issues else ""),
            repro=repro_of.get("total" if total_row else "", ""),
        )
        for kind in kinds:
            cols = {c: s for c, s in stats[kind].items()}
            if not cols:
                continue
            # notes that a Total row or title lines were left out name the columns they checked; no warning about them
            noted = [
                x
                for x in tnotes
                if any(c in x for c in cols) and not x.startswith(("the last row, labelled", "the header is line"))
            ]
            wrong = {c: s for c, s in cols.items() if s["wrong"] or s["missing"]}
            text = {c: s for c, s in cols.items() if s["text"] and c not in wrong}
            if wrong:
                result = FLAGGED if noted else SILENT
                harm = "wrong values"
            elif text:
                result = FLAGGED if noted else SILENT
                harm = "kept as text: sums are refused, but sorting, min/max and comparisons are by text"
            else:
                result, harm = CORRECT, ""
            detail = "; ".join(f"{c}: " + ", ".join(f"{k} {v}" for k, v in sorted(s.items())) for c, s in cols.items())
            ex = "; ".join(examples[kind].values())
            record(
                f"{stage}:{prefix}:{kind}",
                area,
                KIND_LABEL[kind] + ": type and exact value",
                result,
                "the value the file means",
                detail,
                harm=harm,
                evidence=(ex + (" | notes: " + "; ".join(noted) if noted else ""))[:600],
                repro=repro_of.get(kind, ""),
            )


# ------------------------------------------------------------------ business checks


def cents(v) -> str:
    """A sum as cents. A double is rounded to cents (it carries binary noise); an exact decimal is not rounded: a
    digit after the cents is shown, so it differs from the expected value."""
    if isinstance(v, Decimal):
        return f"{v:.2f}" if v == v.quantize(Decimal("0.01")) else str(v)
    try:
        return f"{Decimal(repr(v)).quantize(Decimal('0.01'))}" if isinstance(v, float) else f"{Decimal(v):.2f}"
    except (InvalidOperation, TypeError):
        return str(v)


def q_rows(snap, name):
    q = snap["queries"][name]
    return q["rows"] if q["ok"] else None


def grade_query(snap, cid, area, check, name, expected, transform, harm_if_wrong, repro="", refused_ok=False):
    q = snap["queries"][name]
    if not q["ok"]:
        record(
            cid,
            area,
            check,
            FLAGGED,
            expected,
            f"refused: {q['error']}",
            harm="the question cannot be answered without cleaning the column by hand",
            repro=repro,
        )
        return None
    got = transform(q["rows"])
    record(
        cid,
        area,
        check,
        CORRECT if got == expected else SILENT,
        expected,
        got,
        harm="" if got == expected else harm_if_wrong,
        repro=repro if got != expected else "",
    )
    return got


def orders_oracle(exports: Path) -> dict:
    """What a perfect import of the order files allows, deduplicated by order (the latest export of an order wins)."""
    latest: dict[str, dict] = {}
    lines: dict[str, list[dict]] = {}
    for f in sorted((exports / "shopify").glob("orders_export_*.csv")):
        _, data = file_rows(f, FILE_KINDS["shopify/orders_export"])
        by_order = defaultdict(list)
        for r in data:
            by_order[r["Name"]].append(r)
        for name, rs in by_order.items():
            first = [r for r in rs if r["Financial Status"]][0]
            if name not in latest or f.name > latest[name]["_file"]:  # later file name = later export here
                latest[name] = first | {"_file": f.name}
                lines[name] = rs
    kept, day_kept = defaultdict(lambda: Z), defaultdict(lambda: Z)
    for o in latest.values():
        kept[o["Created at"][:7]] += Decimal(o["Total"]) - Decimal(o["Refunded Amount"])
        day_kept[o["Created at"][:10]] += Decimal(o["Total"]) - Decimal(o["Refunded Amount"])  # the shop's day
    units = Counter()
    for rs in lines.values():
        for r in rs:
            units[r["Lineitem sku"]] += int(r["Lineitem quantity"])
    refs = {o["Payment References"].split(" + ")[0] for o in latest.values()}
    return {
        "orders": len(latest),
        "kept": {k: f"{v:.2f}" for k, v in sorted(kept.items())},
        "units": units,
        "charges": refs,
        "months": Counter(o["Created at"][:7] for o in latest.values()),
        "days": {
            d: [n, f"{day_kept[d]:.2f}"]
            for d, n in sorted(Counter(o["Created at"][:10] for o in latest.values()).items())
        },
    }


def stripe_oracle(exports: Path) -> dict:
    charges, by_month = {}, defaultdict(lambda: [Z, Z, Z, 0])
    for f in sorted((exports / "stripe").glob("*.csv")):
        for r in rows(f):
            m = r["automatic_payout_effective_at"][:7]
            by_month[m][0] += Decimal(r["gross"])
            by_month[m][1] += Decimal(r["fee"])
            by_month[m][2] += Decimal(r["net"])
            by_month[m][3] += 1
            if r["reporting_category"] == "charge":
                charges[r["charge_id"]] = r
    return {
        "charges": charges,
        "by_month": {m: [f"{g:.2f}", f"{fe:.2f}", f"{nt:.2f}", n] for m, (g, fe, nt, n) in sorted(by_month.items())},
    }


QUERIES = {
    "orders_kept_by_month": 'SELECT strftime("Created at", \'%Y-%m\') AS m, sum("Total") - sum("Refunded Amount") '
    'AS kept FROM shopify.orders_export WHERE "Financial Status" IS NOT NULL GROUP BY 1 ORDER BY 1',
    # per day with the column itself, as a shop owner would: it must give the shop's day (New York), not UTC's
    "orders_by_day": 'SELECT CAST("Created at" AS DATE) AS d, count(*), sum("Total") - sum("Refunded Amount") '
    'FROM shopify.orders_export WHERE "Financial Status" IS NOT NULL GROUP BY 1 ORDER BY 1',
    "orders_count": 'SELECT count(*) FROM shopify.orders_export WHERE "Financial Status" IS NOT NULL',
    "orders_distinct": 'SELECT count(DISTINCT "Name") FROM shopify.orders_export',
    "orders_by_month": "SELECT strftime(\"Created at\", '%Y-%m') AS m, count(*) FROM shopify.orders_export "
    'WHERE "Financial Status" IS NOT NULL GROUP BY 1 ORDER BY 1',
    "top_units": 'SELECT "Lineitem sku", sum("Lineitem quantity") AS units FROM shopify.orders_export '
    "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 3",
    "money_type": 'SELECT typeof("Total") FROM shopify.orders_export LIMIT 1',
    "sales_net_by_month": 'SELECT substr("Day", 1, 2) AS m, sum("Net sales") FROM '
    "shopify.sales_over_time_2026_08_01_2026_10_31 GROUP BY 1 ORDER BY 1",
    "sales_orders_sum": 'SELECT sum("Orders") FROM shopify.sales_over_time_2026_08_01_2026_10_31',
    "sales_rows": "SELECT count(*) FROM shopify.sales_over_time_2026_08_01_2026_10_31",
    "stripe_by_month": "SELECT strftime(automatic_payout_effective_at, '%Y-%m') AS m, sum(gross), sum(fee), "
    "sum(net), count(*) FROM stripe.payout_reconciliation GROUP BY 1 ORDER BY 1",
    "stripe_fee_raw": "SELECT sum(fee) FROM stripe.payout_reconciliation",
    "charges_without_order": "SELECT charge_id FROM stripe.payout_reconciliation WHERE reporting_category = 'charge' "
    "AND charge_id NOT IN (SELECT split_part(\"Payment References\", ' + ', 1) FROM "
    'shopify.orders_export WHERE "Payment References" IS NOT NULL) ORDER BY 1',
    "orders_with_charge": 'SELECT count(DISTINCT o."Name") FROM shopify.orders_export o JOIN '
    'stripe.payout_reconciliation s ON s.charge_id = split_part(o."Payment References", '
    "' + ', 1)",
    "bank_rows_by_month": "SELECT strftime(\"Booking date\", '%Y-%m') AS m, count(*) FROM bank.bank_statement "
    "GROUP BY 1 ORDER BY 1",
    "bank_stripe_by_month": 'SELECT strftime("Booking date", \'%Y-%m\') AS m, sum("Amount") FROM '
    "bank.bank_statement WHERE \"Payee\" = 'STRIPE' GROUP BY 1 ORDER BY 1",
    "payouts_in_bank": "SELECT count(DISTINCT s.automatic_payout_id) FROM stripe.payout_reconciliation s JOIN "
    "bank.bank_statement b ON b.\"Description\" = 'STRIPE PAYOUTS ' || s.automatic_payout_id",
    "low_stock": 'SELECT "SKU" FROM stock.stock_list WHERE "On hand" < "Reorder level" ORDER BY 1',
    "customers_zero_zip": "SELECT count(*) FROM shopify.customers_export WHERE \"Default Address Zip\" LIKE '0%'",
    "top_customer": 'SELECT "Customer ID", "Total Spent" FROM shopify.customers_export ORDER BY 2 DESC LIMIT 1',
    "repeat_customers": 'SELECT count(*) FROM shopify.customers_export WHERE "Total Orders" > 1',
    "customers_total_spent": 'SELECT sum("Total Spent") FROM shopify.customers_export',
    "stock_value": 'SELECT sum("Stock value") FROM stock.stock_list',
}
STAGE2_QUERIES = QUERIES | {
    "bank_nov_tables": "SELECT count(*) FROM bank.bank_statement WHERE \"Booking date\" >= DATE '2026-11-01'",
    "oct_rows": 'SELECT count(*), sum("Total") FROM shopify.orders_export WHERE _source_file = '
    "'orders_export_2026-10.csv'",
}


def grade_business(stage: str, snap: dict, exports: Path, key: dict) -> None:
    area = f"{stage} totals"
    orc = orders_oracle(exports)
    sto = stripe_oracle(exports)
    months = sorted(orc["kept"])
    # orders
    grade_query(
        snap,
        f"{stage}:orders_count",
        area,
        "number of orders (first rows)",
        "orders_count",
        orc["orders"],
        lambda r: r[0][0],
        "orders that are in two exports are counted twice",
        repro="overlap",
    )
    got = grade_query(
        snap,
        f"{stage}:kept_by_month",
        area,
        "Total - Refunded Amount per order month",
        "orders_kept_by_month",
        orc["kept"],
        lambda r: {m: cents(v) for m, v in r},
        "months with orders in two exports are inflated",
        repro="overlap",
    )
    if stage == "stage2":
        truth = {m: key["monthly"][m]["order_month_kept"] for m in months}
        record(
            f"{stage}:kept_vs_truth",
            area,
            "the same, against the answer key (ledger)",
            CORRECT if got == truth else SILENT,
            truth,
            got,
            harm="" if got == truth else "the corrected files hold the truth, the table does not",
            repro="" if got == truth else "overlap",
        )
    # per day, grouped by "Created at" itself: a sale at 23:30 New York time is that day's, not the next (UTC) day's
    days = grade_query(
        snap,
        f"{stage}:kept_by_day",
        area,
        'orders and Total - Refunded Amount per day, grouped by "Created at"',
        "orders_by_day",
        orc["days"],
        lambda r: {str(d)[:10]: [int(n), cents(k)] for d, n, k in r},
        "sales late in the evening counted on the next day (the UTC day)",
        repro="ts_offset",
    )
    if stage == "stage2":
        truth = {
            d: [v["orders"], v["order_day_kept"]] for d, v in key["daily"]["by_local_day"].items() if d in orc["days"]
        }
        record(
            f"{stage}:kept_by_day_vs_truth",
            area,
            f"the same, against the answer key ({key['daily']['orders_on_another_day_in_utc']} orders are on "
            "another day in UTC)",
            CORRECT if days == truth else SILENT,
            truth,
            days,
            harm="" if days == truth else "days of the table differ from the shop's days",
            repro="" if days == truth else "ts_offset",
        )
    exp_top = [[k, v] for k, v in sorted(orc["units"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    grade_query(
        snap,
        f"{stage}:top_products",
        area,
        "top 3 products by units",
        "top_units",
        exp_top,
        lambda r: [[a, int(b)] for a, b in r],
        "units of orders in two exports counted twice",
        repro="overlap",
    )
    q = snap["queries"]["money_type"]
    if q["ok"]:
        t = q["rows"][0][0]
        record(
            f"{stage}:money_type",
            area,
            "money (`Total`) is stored as an exact decimal",
            CORRECT if t.startswith("DECIMAL") else SILENT,
            "DECIMAL",
            t,
            harm=""
            if t.startswith("DECIMAL")
            else "doubles: a sum carries binary noise (8099.040000000002), can differ between runs of the same query, "
            "and `= 8099.04` can be false; low harm once rounded",
        )
    # sales report
    if stage == "stage1":
        exp_net = {m: key["monthly"][m]["net_sales"] for m in ("2026-08", "2026-09", "2026-10")}
        grade_query(
            snap,
            f"{stage}:sales_net",
            area,
            "net sales per month from the sales report (revenue)",
            "sales_net_by_month",
            exp_net,
            lambda r: {f"2026-{a}": cents(b) for a, b in r},
            "wrong revenue",
            repro="currency",
        )
        grade_query(
            snap,
            f"{stage}:sales_orders",
            area,
            "sum of Orders in the sales report",
            "sales_orders_sum",
            key["sales_report"]["total_row_orders"],
            lambda r: r[0][0],
            "the Total row is added to the days: twice the real number",
            repro="total",
        )
    # stripe
    exp_stripe = sto["by_month"]
    grade_query(
        snap,
        f"{stage}:stripe_by_month",
        area,
        "Stripe gross, fees, net and rows per payout month",
        "stripe_by_month",
        exp_stripe,
        lambda r: {m: [cents(g), cents(f), cents(nt), n] for m, g, f, nt, n in r},
        "wrong Stripe totals",
    )
    key_months = {
        m: [key["stripe"]["by_payout_month_utc"][m][k] for k in ("gross", "fee", "net")]
        + [key["stripe"]["by_payout_month_utc"][m]["transactions"]]
        for m in exp_stripe
    }
    record(
        f"{stage}:stripe_files_vs_key",
        area,
        "(generator) Stripe files agree with the answer key",
        CORRECT if key_months == exp_stripe else SILENT,
        key_months,
        exp_stripe,
    )
    # two-source matching
    exp_wo = sorted(c for c in sto["charges"] if c not in orc["charges"])
    grade_query(
        snap,
        f"{stage}:charges_without_order",
        area,
        "Stripe charges with no shop order (two sources)",
        "charges_without_order",
        exp_wo,
        lambda r: sorted(x[0] for x in r),
        "wrong unmatched list",
    )
    exp_matched = len([c for c in orc["charges"] if c in sto["charges"]])
    grade_query(
        snap,
        f"{stage}:orders_with_charge",
        area,
        "orders whose charge is in the Stripe files",
        "orders_with_charge",
        exp_matched,
        lambda r: r[0][0],
        "wrong match count",
    )
    wh = {x["charge_id"] for x in key["stripe"]["payment_link_charges_without_order"]}
    record(
        f"{stage}:unmatched_are_wholesale",
        area,
        "(generator) unmatched charges are the payment-link ones",
        CORRECT if set(exp_wo) <= wh else SILENT,
        sorted(wh),
        exp_wo,
    )
    # bank
    exp_bank = {
        m: key["files"][f"{'stage2' if m == '2026-11' else 'stage1'}/bank/bank_statement_{m}.csv"]["data_rows"]
        for m in key["monthly"]
        if (exports / "bank" / f"bank_statement_{m}.csv").exists()
    }
    grade_query(
        snap,
        f"{stage}:bank_months",
        area,
        "bank rows per month in the bank table (dates read day-first)",
        "bank_rows_by_month",
        exp_bank,
        lambda r: {m: n for m, n in r},
        "a statement is missing from the bank table" if stage == "stage2" else "dates misread",
        repro="rename" if stage == "stage2" else "",
    )
    exp_dep = {m: key["bank"]["by_month"][m]["stripe_payouts_received"] for m in exp_bank}
    grade_query(
        snap,
        f"{stage}:bank_deposits",
        area,
        "Stripe money received per month (bank)",
        "bank_stripe_by_month",
        exp_dep,
        lambda r: {m: cents(v) for m, v in r},
        "wrong deposits",
        repro="decimal_comma",
    )
    exp_pay = len(
        {
            p["payout_id"]
            for p in key["stripe"]["payouts"]
            if (exports / "stripe" / f"payout_reconciliation_{p['date'][:7]}.csv").exists()
        }
    )
    grade_query(
        snap,
        f"{stage}:payouts_in_bank",
        area,
        "Stripe payouts found in the bank by id (two sources)",
        "payouts_in_bank",
        exp_pay,
        lambda r: r[0][0],
        "payouts not matched",
        repro="rename" if stage == "stage2" else "",
    )
    # stock, customers
    grade_query(
        snap,
        f"{stage}:low_stock",
        area,
        "products below reorder level (stock list CSV)",
        "low_stock",
        [x["sku"] for x in key["below_reorder_level_2026-10-31"]],
        lambda r: [x[0] for x in r],
        "wrong reorder list",
        repro="header",
    )
    grade_query(
        snap,
        f"{stage}:zero_zips",
        area,
        "customers whose zip starts with 0",
        "customers_zero_zip",
        key["customers"]["customers_with_zip_leading_zero"],
        lambda r: r[0][0],
        "leading zeros lost",
    )
    grade_query(
        snap,
        f"{stage}:customers_spent",
        area,
        "sum of Total Spent (customer list)",
        "customers_total_spent",
        key["customers"]["sum_total_spent_2026-11-01"],
        lambda r: cents(r[0][0]),
        "wrong total",
    )
    grade_query(
        snap,
        f"{stage}:stock_value",
        area,
        "stock value total (stock list CSV)",
        "stock_value",
        key["stock_list"]["stock_value_total"],
        lambda r: cents(r[0][0]),
        "wrong stock value",
        repro="header",
    )
    top = key["customers"]["top_by_total_spent_2026-11-01"][0]
    grade_query(
        snap,
        f"{stage}:top_customer",
        area,
        "top customer by Total Spent",
        "top_customer",
        [top["customer_id"], top["total_spent"]],
        lambda r: [str(r[0][0]), cents(r[0][1])],
        "wrong customer",
    )
    if stage == "stage2":
        grade_query(
            snap,
            f"{stage}:oct_replaced",
            area,
            "corrected October replaced the old file's rows",
            "oct_rows",
            [
                key["files"]["stage2/shopify/orders_export_2026-10.csv"]["data_rows"],
                key["files"]["stage2/shopify/orders_export_2026-10.csv"]["sum_Total"],
            ],
            lambda r: [r[0][0], cents(r[0][1])],
            "old October rows kept",
        )
        grade_query(
            snap,
            f"{stage}:nov_orders",
            area,
            "November orders are in the orders table",
            "orders_by_month",
            key["monthly"]["2026-11"]["orders"],
            lambda r: dict((m, n) for m, n in r).get("2026-11"),
            "November missing",
        )
        grade_query(
            snap,
            f"{stage}:bank_nov",
            area,
            "November bank rows are in the bank table (renamed column)",
            "bank_nov_tables",
            key["files"]["stage2/bank/bank_statement_2026-11.csv"]["data_rows"],
            lambda r: r[0][0],
            "November's statement went to its own table, with no warning: bank totals "
            "for Aug-Nov from the bank table miss November",
            repro="rename",
        )


# ------------------------------------------------------------------ reproductions

REPRO = HERE / "repro"
# name -> (files, table, query, expected rows, what is wrong when it differs)
REPROS = {
    "total": (
        ["total/sales_total.csv"],
        "total.sales_total",
        "SELECT count(*), sum(orders) FROM total.sales_total",
        [[2, 8]],
        "Total row counted as data",
    ),
    "currency": (
        ["currency/prices.csv"],
        "currency.prices",
        "SELECT typeof(amount), sum(amount) FROM currency.prices GROUP BY 1",
        [["DECIMAL(18,2)", Decimal("1247.00")]],  # an exact sum, no rounding
        "currency text left as text",
    ),
    "brackets": (
        ["brackets/returns.csv"],
        "brackets.returns",
        "SELECT typeof(amount), sum(amount) FROM brackets.returns GROUP BY 1",
        [["DECIMAL(18,2)", Decimal("8.00")]],
        "negative in brackets left as text",
    ),
    "thousands": (
        ["thousands/amounts.csv"],
        "thousands.amounts",
        "SELECT typeof(amount), sum(amount) FROM thousands.amounts GROUP BY 1",
        [["DECIMAL(18,2)", Decimal("1247.00")]],
        "thousands separator not removed when some values are under 1,000",
    ),
    "decimal_comma": (
        ["decimal_comma/bank.csv"],
        "decimal_comma.bank",
        'SELECT typeof("Amount"), sum("Amount") FROM decimal_comma.bank GROUP BY 1',
        [["DECIMAL(18,2)", Decimal("390.63")]],
        "decimal comma left as text",
    ),
    "header": (
        ["header/stock.csv"],
        "header.stock",
        'SELECT "SKU", "On hand" FROM header.stock',
        [["00412", 24]],
        "title lines padded with commas taken as the header",
    ),
    "mdy": (
        ["mdy/sales_week.csv"],
        "mdy.sales_week",
        'SELECT CAST("Day" AS VARCHAR) FROM mdy.sales_week ORDER BY 1',
        [["2026-08-01"], ["2026-08-05"]],
        "month-first dates read day-first when every day is 12 or less",
    ),
    "ts_offset": (
        ["ts_offset/orders.csv"],
        "ts_offset.orders",
        'SELECT typeof("Created at"), CAST("Created at" AS VARCHAR), CAST("Created at (UTC)" AS VARCHAR) '
        'FROM ts_offset.orders ORDER BY "Created at (UTC)"',
        [
            ["TIMESTAMP", "2026-08-31 21:15:53", "2026-09-01 01:15:53+00"],
            ["TIMESTAMP", "2026-11-01 08:10:00", "2026-11-01 13:10:00+00"],
        ],
        "timestamps with a numeric UTC offset: the clock as written in the column, the moment in `(UTC)` beside it",
    ),
    "overlap": (
        ["overlap/orders_2026-09.csv", "overlap/orders_2026-10.csv"],
        "overlap.orders",
        'SELECT count(*), round(sum("Total"), 2) FROM overlap.orders',
        [[2, 30.0]],
        "an order in two overlapping exports is counted twice",
    ),
    "corrected": (
        ["corrected/orders_2026-10.csv", "corrected/orders_2026-10_corrected.csv"],
        None,
        None,
        ["corrected.orders"],
        "a corrected file saved beside the original becomes a second table; the original stays in the first",
    ),
    "rename": (
        ["rename/bank_2026-10.csv", "rename/bank_2026-11.csv"],
        None,
        None,
        ["rename.bank"],
        "next month's file with a renamed column goes to a new table, with no warning",
    ),
    "type_change": (
        ["type_change/z_2026-10.csv", "type_change/z_2026-11.csv"],
        "type_change.z",
        "SELECT count(*) FROM type_change.z",
        [[2]],
        "a changed type next month",
    ),
    "leading_zeros": (
        ["leading_zeros/skus.csv"],
        "leading_zeros.skus",
        "SELECT sku, zip FROM leading_zeros.skus ORDER BY 1",
        [["00412", "02134"], ["10233", "19154"]],
        "leading zeros lost",
    ),
    "xlsx": (["xlsx/stock_list.xlsx"], None, None, None, "Excel workbook"),
}


def grade_xlsx(prod: Product, key: dict, shop_xlsx: Path) -> tuple[str, str, str]:
    """The stock list workbook (the shop's own, byte for byte): its three sheets are tables, and the Stock sheet holds
    the answer key's rows, quantities and stock value, codes with their leading zeros, without its title lines and
    Total row. Returns (result, expected, got)."""
    want = key["stock_list"]
    expected = (
        f"3 tables; {want['data_rows_excluding_total']} stock rows, on hand {want['on_hand_total']}, stock value "
        f"{want['stock_value_total']}, codes {want['skus_with_leading_zero']}"
    )
    if (REPRO / "xlsx/stock_list.xlsx").read_bytes() != shop_xlsx.read_bytes():
        return SILENT, expected, "repro/xlsx/stock_list.xlsx is no longer the shop's workbook: copy it again"
    snap = prod.probe(
        {
            "totals": 'SELECT count(*), sum("On hand"), sum("Stock value") FROM stock_list.stock',
            "zeros": 'SELECT "SKU" FROM stock_list.stock WHERE "SKU" LIKE \'0%\' ORDER BY 1',
        },
        dump=False,
    )
    tables = sorted(t for t in snap["tables"] if t.startswith("stock_list."))
    q, z = snap["queries"]["totals"], snap["queries"]["zeros"]
    if not (q["ok"] and z["ok"]):
        return SILENT, expected, f"{tables}: {q.get('error') or z.get('error')}"
    n, on_hand, value = q["rows"][0]
    zeros = [r[0] for r in z["rows"]]
    got = f"{len(tables)} tables; {n} stock rows, on hand {on_hand}, stock value {cents(value)}, codes {zeros}"
    ok = (
        tables == ["stock_list.deliveries", "stock_list.stock", "stock_list.suppliers"]
        and n == want["data_rows_excluding_total"]
        and on_hand == want["on_hand_total"]
        and cents(value) == want["stock_value_total"]
        and zeros == sorted(want["skus_with_leading_zero"])
    )
    return (CORRECT if ok else SILENT), expected, got


def grade_repros(prod: Product, out: Path, key: dict, shop_xlsx: Path) -> None:
    folder = out / "repro-run"
    if folder.exists():
        shutil.rmtree(folder)
    for _name, (files, *_rest) in REPROS.items():
        for f in files:
            (folder / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPRO / f, folder / f)
    code, proposal, err = prod.cli("add-folder", str(folder))
    code2, imported, err2 = prod.cli("import", str(folder))
    imported = (imported if isinstance(imported, list) else []) + answer_questions(prod, imported, "repro")
    (out / "repro-import.json").write_text(
        json.dumps({"proposal": proposal, "import": imported, "stderr": err2}, indent=1, default=str)
    )
    notes = notes_by_table([imported])
    by_path = {Path(s["path"]).relative_to(folder.resolve()).as_posix(): s for s in (proposal or [])}
    snap = prod.probe({n: spec[2] for n, spec in REPROS.items() if spec[2]}, dump=False)
    for n in ("corrected", "rename"):  # how many tables the two files of one source became
        snap["queries"][n] = {"ok": True, "rows": sorted(t for t in snap["tables"] if t.startswith(n + "."))}
    (out / "repro-snapshot.json").write_text(json.dumps(snap, indent=1, default=str))
    for name, (files, _table, _query, expected, what) in REPROS.items():
        srcs = [by_path.get(f) for f in files]
        where = ", ".join(f"repro/{f}" for f in files)
        if name == "xlsx":
            record(
                f"repro:{name}",
                "repro",
                "Excel stock list (several sheets)",
                *grade_xlsx(prod, key, shop_xlsx),
                repro=where,
            )
            continue
        q = snap["queries"][name]
        tnotes = [n for t in {s["target_table"] for s in srcs if s} for n in notes.get(t, [])]
        if name != "mdy":  # how a date column was read is no warning about this check
            tnotes = [n for n in tnotes if "day first or month first" not in n]
        if name == "type_change":
            st = [s and s["status"] for s in srcs]
            imp = {Path(r["path"]).name: r for r in imported or []}
            err_msg = (imp.get("z_2026-11.csv") or {}).get("error")
            record(
                f"repro:{name}",
                "repro",
                what,
                FLAGGED if err_msg else (CORRECT if q["ok"] and q["rows"] == expected else SILENT),
                "both months in one table, or a clear refusal",
                err_msg or (q["rows"] if q["ok"] else q["error"]),
                evidence=f"statuses {st}",
                repro=where,
            )
            continue
        if not q["ok"]:
            got = f"refused: {q['error']}"
            result = FLAGGED
        else:
            got = q["rows"]
            if name in ("corrected", "rename"):
                result = CORRECT if len(got) == 1 else (FLAGGED if tnotes else SILENT)
                expected = "one table for the source (or a warning)"
            else:
                result = CORRECT if got == expected else (FLAGGED if tnotes else SILENT)
        if name in ("currency", "brackets", "thousands", "decimal_comma", "header") and q["ok"] is False:
            # imported with no note; the refusal comes later, from the query (`sum(VARCHAR)`, a missing column)
            result = SILENT if not tnotes else FLAGGED
        record(
            f"repro:{name}",
            "repro",
            what,
            result,
            expected,
            got,
            evidence=(
                "; ".join(f"{Path(s['path']).name} -> {s['target_table']} ({s['status']})" for s in srcs if s)
                + (" | notes: " + "; ".join(tnotes) if tnotes else "")
            )[:500],
            repro=where,
        )


# ------------------------------------------------------------------ the Excel stage: the shop's own workbooks

EXCEL_COPIES = HERE / "repro" / "excel"  # the workbooks saved by LibreOffice (make_libreoffice.py)


def slug(stem: str) -> str:
    """The namespace an import gives a file (lower case, letters, digits and _), to find a table it made."""
    return re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_")


def excel_queries(orders: str, sales: str, stock: str) -> dict:
    q = {
        f"{orders}:sums": 'SELECT count(*), sum("Subtotal"), sum("Shipping"), sum("Tax"), sum("Total"), min("Order"), '
        'max("Order"), count(*) FILTER (WHERE "Postcode" LIKE \'0%\'), typeof(min("Created")) '
        f"FROM {orders}.{orders}",
        f"{sales}:sums": f'SELECT count(*), sum("Orders"), sum("Total"), typeof(min("Date")) FROM {sales}.{sales}',
        f"{sales}:months": f'SELECT strftime("Date", \'%Y-%m\'), count(*), sum("Orders"), sum("Total") '
        f"FROM {sales}.{sales} GROUP BY 1 ORDER BY 1",
        f"{sales}:products": f"SELECT count(*) FROM {sales}.products",
        f"{sales}:zeros": f'SELECT "SKU" FROM {sales}.products WHERE "SKU" LIKE \'0%\' ORDER BY 1',
    }
    if stock:
        q |= {
            f"{stock}:sums": 'SELECT count(*), sum("On hand"), sum("Unit cost" * "On hand"), sum("Reorder level"), '
            f'sum("Restock time (seconds)") FROM {stock}.{stock}',
            f"{stock}:zeros": f'SELECT "SKU" FROM {stock}.{stock} WHERE "SKU" LIKE \'0%\' ORDER BY 1',
            f"{stock}:empty": f'SELECT "SKU", "Reorder level" IS NULL, "Supplier" IS NULL FROM {stock}.{stock} '
            'WHERE "Reorder level" IS NULL OR "Supplier" IS NULL ORDER BY 1',
            f"{stock}:categories": f'SELECT "Category", count(*) FROM {stock}.{stock} GROUP BY 1 ORDER BY 1',
            f"{stock}:cells": 'SELECT "SKU", CAST("Margin" AS VARCHAR), "Restock time", CAST("Supplier account" AS '
            f'VARCHAR), CAST("Weight kg" AS VARCHAR), CAST("Counted" AS VARCHAR) FROM {stock}.{stock} '
            "WHERE \"SKU\" IN ('00412', '10233') ORDER BY 1",
        }
    return q


def _rows(snap: dict, name: str):
    q = snap["queries"][name]
    return q["rows"] if q["ok"] else f"refused: {q['error']}"


def _same(snap: dict, cid: str, check: str, table: str, expected: dict, got: dict, sources: list):
    """CORRECT when every value is the expected one; FLAGGED when the table is not there and its source says why
    (refused); otherwise SILENT."""
    if got == expected:
        result = CORRECT
    elif table not in snap["tables"] and any(s.get("error") for s in sources):
        result = FLAGGED
    else:
        result = SILENT
    wrong = {k: got.get(k) for k in expected if got.get(k) != expected[k]}
    record(
        cid,
        "excel",
        check,
        result,
        json.dumps(expected, default=str)[:400],
        json.dumps(wrong or got, default=str)[:400],
        evidence="; ".join(f"{s.get('member')}: {s.get('status')} {s.get('error') or ''}".strip() for s in sources)[
            :500
        ],
        repro=check.split(":")[0],
    )


def grade_excel(prod: Product, out: Path, key: dict, gen: Path) -> None:
    """The shop's own workbooks, and the same saved by LibreOffice: imported in one folder, questions answered as the
    owner would, each table checked against the answer key; what is no table must not become one."""
    folder = out / "excel-run" / "excel"
    if folder.parent.exists():
        shutil.rmtree(folder.parent)
    shutil.copytree(gen / "excel", folder)
    copies = json.loads((EXCEL_COPIES / "libreoffice.json").read_text())
    hashes = json.loads((gen / "hashes.json").read_text())
    stale = [n for n, c in copies.items() if hashes.get(f"excel/{c['made_from']}") != c["made_from_sha256"]]
    for n in copies:
        shutil.copy(EXCEL_COPIES / n, folder / n)
    stage_import(prod, folder, out, "excel", scan=False)
    queries = excel_queries("orders_2026_10", "sales_2026", "stock")
    queries |= excel_queries("orders_2026_10_libreoffice", "sales_2026_libreoffice", "")
    queries |= {k: v for k, v in excel_queries("x", "x", "stock_1904").items() if k.startswith("stock_1904")}
    queries["suppliers"] = "SELECT count(*) FROM prices_not_calculated.suppliers"
    queries["monthly"] = (
        'SELECT count(*), count(DISTINCT "Order"), sum("Total"), count(DISTINCT _source_file) FROM orders.orders'
    )
    queries["named"] = 'SELECT count(*), sum("Orders"), sum("Total"), typeof(min("Day")) FROM sales.sales'
    queries["named:months"] = (
        'SELECT strftime("Day", \'%Y-%m\'), count(*), sum("Orders"), sum("Total") FROM sales.sales '
        "GROUP BY 1 ORDER BY 1"
    )
    queries["named:marketing"] = "SELECT count(*) FROM sales_marketing.sales_marketing"
    queries["daily"] = 'SELECT count(*), sum("Orders"), sum("Total"), typeof(min("Day")) FROM daily_2026.daily_2026'
    queries["daily:months"] = (
        'SELECT strftime("Day", \'%Y-%m\'), count(*), sum("Orders"), sum("Total") FROM daily_2026.daily_2026 '
        "GROUP BY 1 ORDER BY 1"
    )
    snap = prod.probe(queries, dump=False)
    (out / "excel-snapshot.json").write_text(json.dumps(snap, indent=1, default=str))
    by_file: dict[str, list] = {}
    for s in snap["sources"]:
        by_file.setdefault(Path(s["path"]).name, []).append(s)
    k = key["excel"]

    for name, prefix in [("orders_2026-10.xlsx", "orders_2026_10"), ("orders_2026-10_libreoffice.xlsx", None)]:
        prefix = prefix or "orders_2026_10_libreoffice"
        want = k["orders_2026-10.xlsx"]
        r = _rows(snap, f"{prefix}:sums")
        got = (
            {"rows": "refused", "detail": r}
            if isinstance(r, str)
            else {
                "rows": r[0][0],
                "sums": [cents(v) for v in r[0][1:5]],
                "first_last": [r[0][5], r[0][6]],
                "postcodes_with_leading_zero": r[0][7],
                "Created": r[0][8],
            }
        )
        expected = {
            "rows": want["rows"],
            "sums": [want["sum_Subtotal"], want["sum_Shipping"], want["sum_Tax"], want["sum_Total"]],
            "first_last": want["first_last"],
            "postcodes_with_leading_zero": want["postcodes_with_leading_zero"],
            "Created": "TIMESTAMP",
        }
        _same(
            snap,
            f"excel:{name.removesuffix('.xlsx')}",
            f"{name}: October's orders below a merged title, without the Total row of SUM formulas; postcodes "
            "shown 00000 keep their zeros; the same orders as the October CSV export",
            f"{prefix}.{prefix}",
            expected,
            got,
            by_file.get(name, []),
        )

    for name, prefix in [("sales_2026.xlsx", "sales_2026"), ("sales_2026_libreoffice.xlsx", "sales_2026_libreoffice")]:
        want = k["sales_2026.xlsx"]
        r, m = _rows(snap, f"{prefix}:sums"), _rows(snap, f"{prefix}:months")
        got = (
            {"days": "refused", "detail": r if isinstance(r, str) else m}
            if isinstance(r, str) or isinstance(m, str)
            else {
                "days": r[0][0],
                "orders": int(r[0][1]),
                "sum_Total": cents(r[0][2]),
                "Date": r[0][3],
                "by_month": {x[0]: {"days": x[1], "orders": int(x[2]), "sum_Total": cents(x[3])} for x in m},
            }
        )
        expected = {k2: want[k2] for k2 in ("days", "orders", "sum_Total", "by_month")} | {"Date": "DATE"}
        stem = name.removesuffix(".xlsx")
        srcs = by_file.get(name, [])
        _same(
            snap,
            f"excel:{stem}:months",
            f"{name}: the sheets Aug 2026, Sep 2026 and Oct 2026 become one table of daily sales",
            f"{prefix}.{prefix}",
            expected,
            got,
            [s for s in srcs if s.get("member", "").endswith("2026")],
        )
        n, z = _rows(snap, f"{prefix}:products"), _rows(snap, f"{prefix}:zeros")
        got = {
            "products": n if isinstance(n, str) else n[0][0],
            "skus_with_leading_zero": z if isinstance(z, str) else [x[0] for x in z],
        }
        expected = {"products": want["products"], "skus_with_leading_zero": want["product_skus_with_leading_zero"]}
        _same(
            snap,
            f"excel:{stem}:products",
            f"{name}: the Products sheet, one Excel Table, is a table with its codes as written",
            f"{prefix}.products",
            expected,
            got,
            [s for s in srcs if s.get("member") == "Products"],
        )
        members = {s.get("member"): s for s in srcs}
        got = {
            m2: ("not imported" if f"{prefix}.{m2.lower()}" not in snap["tables"] else "a table")
            + (", with a reason" if (members.get(m2) or {}).get("error") else ", without a reason")
            for m2 in want["not_tables"]
        }
        expected = dict.fromkeys(want["not_tables"], "not imported, with a reason")
        record(
            f"excel:{stem}:not_tables",
            "excel",
            f"{name}: the cover sheet, the hidden sheet and the sheet with two tables side by side are no tables",
            CORRECT if got == expected else SILENT,
            json.dumps(want["not_tables"]),
            json.dumps(got),
            evidence="; ".join(f"{m2}: {(members.get(m2) or {}).get('error')}" for m2 in want["not_tables"])[:500],
            repro=name,
        )

    for name in ("stock.xlsx", "stock_1904.xlsx"):
        t = name.removesuffix(".xlsx")
        want = k[name]
        parts = {p: _rows(snap, f"{t}:{p}") for p in ("sums", "zeros", "empty", "categories", "cells")}
        bad = next((v for v in parts.values() if isinstance(v, str)), None)
        if bad:
            got = {"rows": bad}
        else:
            s0 = parts["sums"][0]
            cells = {x[0]: x[1:] for x in parts["cells"]}
            got = {
                "rows": s0[0],
                "on_hand_total": s0[1],
                "stock_value_total": cents(s0[2]),
                "reorder_level_total": s0[3],
                "restock_seconds_total": s0[4],
                "skus_with_leading_zero": [x[0] for x in parts["zeros"]],
                "reorder_level_empty": [x[0] for x in parts["empty"] if x[1]],
                "supplier_empty": [x[0] for x in parts["empty"] if x[2]],
                "categories": {x[0]: x[1] for x in parts["categories"]},
                "margin_00412": cells.get("00412", [None])[0],
                "restock_shown": {sku: v[1] for sku, v in cells.items()},
                "supplier_account": {sku: v[2] for sku, v in cells.items()},
                "weight_kg_00412": str(Decimal(cells["00412"][3]).normalize()) if "00412" in cells else None,
                "counted": cells.get("00412", [None] * 5)[4],
            }
        expected = {k2: want[k2] for k2 in got} if not bad else {"rows": want["rows"]}
        if not bad and got.get("margin_00412") is not None:  # a double: compared as the number it is
            got["margin_00412"] = str(Decimal(got["margin_00412"]).normalize())
            expected["margin_00412"] = str(Decimal(want["margin_00412"]).normalize())
        _same(
            snap,
            f"excel:{t}",
            f"{name}: merged categories, codes shown 00000, a margin in percent, a restock time over 24 hours, a "
            "16-digit account, #N/A and #REF! (answered: leave empty), =0.1+0.2, a date"
            + (" (1904 date system)" if "1904" in name else ""),
            f"{t}.{t}",
            expected,
            got,
            by_file.get(name, []),
        )

    want = k["monthly/orders_2026-*.xlsx"]
    r = _rows(snap, "monthly")
    twice = by_file.get("orders_2026-10.xlsx", [])
    got = (
        {"rows": r}
        if isinstance(r, str)
        else {"rows": r[0][0], "orders": r[0][1], "sum_Total": cents(r[0][2]), "workbooks": r[0][3]}
    )
    expected = {"rows": want["rows"], "orders": want["rows"], "sum_Total": want["sum_Total"], "workbooks": 3}
    _same(
        snap,
        "excel:monthly",
        "monthly/: a workbook per month is one table; the orders of 1-3 October, in two workbooks, are kept once; "
        "no Total row; October's sheet is named otherwise",
        "orders.orders",
        expected,
        got,
        [s for n in ("orders_2026-08.xlsx", "orders_2026-09.xlsx", "orders_2026-10.xlsx") for s in by_file.get(n, [])]
        or twice,
    )
    for prefix, query, file in (("daily_2026", "daily", "daily_2026.xlsx"), ("sales", "named", "named")):
        want = k["daily_2026.xlsx" if file == "daily_2026.xlsx" else "named/sales_<month>.xlsx"]
        r, m = _rows(snap, query), _rows(snap, f"{query}:months")
        got = (
            {"days": r if isinstance(r, str) else m}
            if isinstance(r, str) or isinstance(m, str)
            else {
                "days": r[0][0],
                "orders": int(r[0][1]),
                "sum_Total": cents(r[0][2]),
                "Day": r[0][3],
                "by_month": {x[0]: {"days": x[1], "orders": int(x[2]), "sum_Total": cents(x[3])} for x in m},
            }
        )
        expected = {k2: want[k2] for k2 in ("days", "orders", "sum_Total", "by_month")} | {"Day": "DATE"}
        if file == "named":
            n = _rows(snap, "named:marketing")
            got["not_a_month"] = {"sales_marketing.xlsx": n if isinstance(n, str) else n[0][0]}
            expected["not_a_month"] = want["not_a_month"]
        _same(
            snap,
            "excel:daily_2026:months" if file == "daily_2026.xlsx" else "excel:named_by_month",
            "daily_2026.xlsx: the sheets Aug, Sep and Oct (the year only in the file's name) are one table, without "
            "their Total rows"
            if file == "daily_2026.xlsx"
            else "named/: sales_Aug.xlsx, sales_Sep.xlsx and sales_Oct.xlsx (the month alone in the file's name) are "
            "one table; sales_marketing.xlsx, with the same columns, names no month and stays a table of its own",
            f"{prefix}.{prefix}",
            expected,
            got,
            by_file.get(file, [])
            or [s for n in ("sales_Aug.xlsx", "sales_Sep.xlsx", "sales_Oct.xlsx") for s in by_file.get(n, [])],
        )

    refused = {}
    for name in k["refused"]:
        srcs = by_file.get(name, [])
        tables = [tb for tb in snap["tables"] if tb.split(".")[0] == slug(Path(name).stem)]
        if name.startswith("~$"):  # its name would be the workbook's: no source of its own is the proof
            refused[name] = "ignored" if not srcs else f"read: {[(s['status'], s.get('error')) for s in srcs]}"
        else:
            ok = srcs and all(s["status"] in ("skipped", "error") and s.get("error") for s in srcs) and not tables
            refused[name] = "refused, with a reason" if ok else f"read: {[(s['status'], s.get('error')) for s in srcs]}"
    want_refused = {n: ("ignored" if n.startswith("~$") else "refused, with a reason") for n in k["refused"]}
    record(
        "excel:refused",
        "excel",
        "a truncated workbook, one with a DOCTYPE, an encrypted one and Excel's lock file are not read as data",
        CORRECT if refused == want_refused else SILENT,
        json.dumps(k["refused"]),
        json.dumps(refused),
        evidence="; ".join(f"{n}: {s.get('error')}" for n in k["refused"] for s in by_file.get(n, []))[:500],
        repro="excel/refused",
    )
    srcs = {s.get("member"): s for s in by_file.get("prices_not_calculated.xlsx", [])}
    n = _rows(snap, "suppliers")
    prices = srcs.get("Prices") or {}
    got = {
        "Prices": "waits, with a reason"
        if "prices_not_calculated.prices" not in snap["tables"] and "saved result" in (prices.get("error") or "")
        else f"{prices.get('status')}: {prices.get('error')}",
        "Suppliers": n if isinstance(n, str) else n[0][0],
    }
    expected = {"Prices": "waits, with a reason", "Suppliers": k["prices_not_calculated.xlsx"]["Suppliers"]}
    record(
        "excel:not_calculated",
        "excel",
        "a sheet of formulas without saved results waits; the other sheet of the workbook is imported",
        CORRECT if got == expected else SILENT,
        json.dumps(expected),
        json.dumps(got),
        evidence=str(prices.get("error"))[:300],
        repro="excel/refused/prices_not_calculated.xlsx",
    )
    record(
        "excel:libreoffice_copies",
        "excel",
        "the LibreOffice copies were made from today's workbooks",
        CORRECT if not stale else SILENT,
        "made from the workbooks of this run",
        f"made from older workbooks: {stale}: run acceptance/make_libreoffice.py" if stale else "yes",
        repro="repro/excel/libreoffice.json",
    )


# ------------------------------------------------------------------ answering the product's questions

# Repro files whose date order the file oracle (FILE_KINDS) does not cover.
REPRO_DATE_ORDER = {"/mdy/": "month_first", "/rename/": "day_first"}


def owner_answer(path: str, q: dict) -> str | None:
    """The answer the shop owner would give: what the file really means."""
    p = Path(path).as_posix()
    if q.get("kind") == "date_order":
        for key, (spec, *_rest) in FILE_KINDS.items():
            if f"/{key}" in p:
                if q.get("column") in spec.get("date_dmy", []):
                    return "day_first"
                if q.get("column") in spec.get("date_mdy", []):
                    return "month_first"
        for frag, order in REPRO_DATE_ORDER.items():
            if frag in p:
                return order
    if q.get("kind") == "total_row":
        for key, (*_rest, has_total) in FILE_KINDS.items():
            if f"/{key}" in p:
                return "drop" if has_total else "keep"
        if "/total/" in p:
            return "drop"
        return "keep"  # no other file of the shop has a Total row
    if q.get("kind") == "sheet_errors" and "/excel/" in p:
        return "empty"  # the broken reference (#REF!) holds no value the owner knows: leave it empty
    if q.get("kind") == "correction" and "/corrected/" in p:
        return "replace"  # the corrected file is the right one
    if q.get("kind") == "columns" and ("/bank_statement_" in p or "/rename/" in p):
        if q.get("pairs") == [["Payee", "Counterparty"]]:
            return "rename"  # the bank renamed Payee to Counterparty in November
    return None


def answer_questions(prod: Product, results, label: str) -> list:
    """A file that waits for an answer is answered the way its owner would (the truth); the product imports it then.
    Each question is listed in the results, so a product that asks too much shows. Returns the import results of
    the answers."""
    done: list = []
    todo = [r for r in results or [] if isinstance(r, dict) and r.get("outcome") == "waiting" and r.get("question")]
    seen: set = set()
    while todo:
        r = todo.pop(0)
        q = r["question"]
        if (r["source_id"], q.get("kind"), q.get("column")) in seen or any(
            x["source_id"] == r["source_id"] and x.get("outcome") != "waiting" for x in done
        ):
            continue  # settled by an earlier answer (the same export), or asked again: do not loop
        seen.add((r["source_id"], q.get("kind"), q.get("column")))
        choice = owner_answer(r["path"], q)
        QUESTIONS.append(
            {
                "stage": label,
                "file": Path(r["path"]).name,
                "kind": q.get("kind"),
                "column": q.get("column"),
                "text": q.get("text"),
                "recommended": q.get("recommended"),
                "answer": choice or q.get("recommended"),
                "answer_from": "the answer key" if choice else "the recommendation (no truth known)",
            }
        )
        code, payload, err = prod.cli("answer", str(r["source_id"]), choice or q.get("recommended") or "")
        for x in payload if isinstance(payload, list) else []:
            done.append(x)
            if x.get("outcome") == "waiting":
                todo.append(x)
    return done


# ------------------------------------------------------------------ main


def stage_import(prod: Product, exports: Path, out: Path, label: str, scan: bool) -> tuple[list, dict]:
    log = {}
    t = time.monotonic()
    if scan:
        code, payload, err = prod.cli("scan", "--apply")
        log["scan --apply"] = {"exit": code, "report": payload, "stderr": err[-2000:]}
    code, payload, err = prod.cli("add-folder", str(exports))
    log["add-folder"] = {"exit": code, "proposal": payload, "stderr": err[-2000:]}
    code, imported, err = prod.cli("import", str(exports))
    answered = answer_questions(prod, imported, label)
    log["import"] = {"exit": code, "results": imported, "answers": answered, "stderr": err[-2000:]}
    log["seconds"] = round(time.monotonic() - t, 2)
    (out / f"{label}-cli.json").write_text(json.dumps(log, indent=1, default=str))
    payloads = [imported, answered]
    if scan and isinstance(log["scan --apply"]["report"], dict):
        payloads.append(log["scan --apply"]["report"].get("imported"))
    return payloads, log


def write_md(out: Path, meta: dict) -> str:
    counts = Counter(r["result"] for r in RESULTS)
    lines = [
        f"# Results ({meta['when']})",
        "",
        f"Product {meta['product']['rev'][:7]} ({meta['product']['wheel']}; duckdb {meta['product']['duckdb']}, "
        f"pyiceberg {meta['product']['pyiceberg']}, pyarrow {meta['product']['pyarrow']}). "
        f"Run time {meta['seconds']} s (build and install {meta['build_seconds']} s).",
        "",
        "Counts: " + ", ".join(f"{k}: {counts.get(k, 0)}" for k in (CORRECT, FLAGGED, SILENT, UNSUPPORTED)),
        "",
        "| id | check | result | expected | actual | harm | repro |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in RESULTS:
        cells = [
            r["id"],
            r["check"],
            f"**{r['result']}**" if r["result"] == SILENT else r["result"],
            r["expected"][:160],
            r["actual"][:220],
            r["harm"],
            r["repro"],
        ]
        lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
    lines += ["", f"## Questions the product asked ({len(QUESTIONS)})", ""]
    if QUESTIONS:
        lines += ["| stage | file | column | question | recommended | answered |", "|---|---|---|---|---|---|"]
        for q in QUESTIONS:
            cells = [
                q["stage"],
                q["file"],
                str(q["column"]),
                str(q["text"])[:200],
                str(q["recommended"]),
                f"{q['answer']} ({q['answer_from']})",
            ]
            lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
    else:
        lines.append("None.")
    text = "\n".join(lines) + "\n"
    (out / "results.md").write_text(text)
    return text


def run_once(product: Path, wheel: Path, rev: str, out: Path, deps: str) -> dict:
    RESULTS.clear()
    QUESTIONS.clear()
    t0 = time.monotonic()
    out.mkdir(parents=True)
    gen = out / "gen"
    key = generate(gen)["answer_key"]
    for script in (
        [sys.executable, str(HERE / "selfcheck.py"), str(gen)],
        ["bash", str(HERE / "hand_check.sh"), str(gen)],
    ):
        p = sh(script, check=False)
        (out / f"{Path(script[1]).stem}.txt").write_text(p.stdout + p.stderr)
        if p.returncode:
            raise SystemExit(f"{script[1]} disagrees: the shop or the key is wrong, not the product\n{p.stdout}")
    tb = time.monotonic()
    bindir = install(product, wheel, rev, out, deps)
    install_seconds = round(time.monotonic() - tb, 1)
    meta_product = json.loads((out / "product.json").read_text())

    prod = Product(bindir, out / "catalog-home")
    exports = out / "shop" / "exports"
    shutil.copytree(gen / "stage1" / "exports", exports)
    repro_of = {
        "code": "leading_zeros",
        "money_text": "currency",
        "euro": "decimal_comma",
        "header": "header",
        "total": "total",
        "ts_offset": "ts_offset",
        "date_mdy": "total",
    }
    payloads, _ = stage_import(prod, exports, out, "stage1", scan=False)
    notes = notes_by_table(payloads)
    snap = prod.probe(QUERIES)
    (out / "stage1-snapshot.json").write_text(json.dumps(snap, default=str))
    grade_files("stage1", exports, snap, notes, repro_of)
    grade_business("stage1", snap, exports, key)

    # stage 2: the corrected October file replaces the old one in place; November arrives
    for f in sorted((gen / "stage2" / "exports").rglob("*")):
        if f.is_file():
            dest = exports / f.relative_to(gen / "stage2" / "exports")
            if not dest.exists() or dest.read_bytes() != f.read_bytes():
                shutil.copy(f, dest)
    payloads2, log2 = stage_import(prod, exports, out, "stage2", scan=True)
    rep = log2["scan --apply"]["report"] or {}
    imported_by_scan = [Path(r["path"]).name for r in rep.get("imported", [])] if isinstance(rep, dict) else []
    new_listed = [Path(p).name for p in rep.get("new", [])] if isinstance(rep, dict) else []
    record(
        "stage2:scan",
        "stage2 next month",
        "`scan --apply` re-imports the corrected October file",
        CORRECT if "orders_export_2026-10.csv" in imported_by_scan else SILENT,
        "orders_export_2026-10.csv",
        f"imported {imported_by_scan}",
    )
    nov = {"orders_export_2026-11.csv", "payout_reconciliation_2026-11.csv", "bank_statement_2026-11.csv"}
    record(
        "stage2:scan_new",
        "stage2 next month",
        "`scan --apply` with new November files",
        CORRECT if nov <= set(imported_by_scan) else (FLAGGED if nov <= set(new_listed) else SILENT),
        "imported, or listed as new",
        f"listed as new: {sorted(set(new_listed) & nov)}; imported: "
        f"{sorted(set(imported_by_scan) & nov)} (they need `import FOLDER` afterwards)",
    )
    notes2 = notes_by_table(payloads + payloads2)
    snap2 = prod.probe(STAGE2_QUERIES)
    (out / "stage2-snapshot.json").write_text(json.dumps(snap2, default=str))
    # only the sources that changed; the others were graded in stage 1 and did not change
    grade_files(
        "stage2",
        exports,
        snap2,
        notes2,
        repro_of,
        only={"shopify/orders_export", "stripe/payout_reconciliation", "bank/bank_statement"},
    )
    grade_business("stage2", snap2, exports, key)

    grade_repros(Product(bindir, out / "repro-home"), out, key, gen / "stage1/exports/stock/stock_list.xlsx")
    grade_excel(Product(bindir, out / "excel-home"), out, key, gen)
    seconds = round(time.monotonic() - t0, 1)
    meta = {
        "when": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "product": meta_product,
        "seconds": seconds,
        "build_seconds": install_seconds,
    }
    results = list(RESULTS)
    (out / "results.json").write_text(
        json.dumps({"meta": meta, "results": results, "questions": list(QUESTIONS)}, indent=1)
    )
    write_md(out, meta)
    counts = Counter(r["result"] for r in results)
    print(
        f"[{deps}] {len(results)} checks: "
        + ", ".join(f"{k} {counts.get(k, 0)}" for k in (CORRECT, FLAGGED, SILENT, UNSUPPORTED))
        + f"; {len(QUESTIONS)} questions answered"
    )
    print(
        f"[{deps}] duckdb {meta_product['duckdb']}, pyiceberg {meta_product['pyiceberg']}, pyarrow "
        f"{meta_product['pyarrow']}; run time {seconds} s (install {install_seconds} s); {out / 'results.md'}"
    )
    return {"meta": meta, "results": results}


KNOWN = HERE / "known_failures.json"


def check_known(results: list[dict]) -> list[str]:
    """Differences from known_failures.json: the list may only shrink, and only by editing it."""
    known = json.loads(KNOWN.read_text(encoding="utf-8"))["failures"]
    seen = {r["id"]: r for r in results}
    problems = []
    for r in results:
        want = known.get(r["id"])
        if want is None and r["result"] != CORRECT:
            problems.append(f"NEW FAILURE    {r['id']}: {r['result']} ({r['check']}): {r['actual'][:200]}")
        elif want is not None and r["result"] == CORRECT:
            problems.append(f"NOW PASSES     {r['id']}: was {want}; remove it from acceptance/known_failures.json")
        elif want is not None and r["result"] != want:
            problems.append(f"CHANGED        {r['id']}: {want} -> {r['result']}: {r['actual'][:200]}")
    for cid in sorted(set(known) - set(seen)):
        problems.append(f"GONE           {cid}: listed as a known failure but the check no longer exists")
    return problems


def deps_diff(a: dict, b: dict) -> str:
    fa = dict(x.split("==", 1) for x in a["meta"]["product"]["freeze"] if "==" in x)
    fb = dict(x.split("==", 1) for x in b["meta"]["product"]["freeze"] if "==" in x)
    lines = [
        "# Locked versus clean install",
        "",
        "## Versions that differ",
        "",
        "| package | uv.lock | clean install |",
        "|---|---|---|",
    ]
    for k in sorted(set(fa) | set(fb)):
        if fa.get(k) != fb.get(k) and k != "resink-catalog":
            lines.append(f"| {k} | {fa.get(k, '-')} | {fb.get(k, '-')} |")
    ra = {r["id"]: r for r in a["results"]}
    rb = {r["id"]: r for r in b["results"]}
    diff = [
        (k, ra.get(k, {}).get("result", "-"), rb.get(k, {}).get("result", "-"))
        for k in sorted(set(ra) | set(rb))
        if ra.get(k, {}).get("result") != rb.get(k, {}).get("result")
    ]
    lines += ["", "## Results that differ", ""]
    if diff:
        lines += ["| check | locked | clean |", "|---|---|---|"] + [f"| {k} | {x} | {y} |" for k, x, y in diff]
    else:
        lines.append("None: every check has the same result with both installs.")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="acceptance run on the fictional shop")
    ap.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "resink-catalog-acceptance")
    ap.add_argument("--product", type=Path, default=REPO, help="the resink-catalog checkout to test")
    ap.add_argument("--deps", choices=("locked", "clean", "both"), default="locked")
    ap.add_argument("--check", action="store_true", help="fail on any difference from known_failures.json")
    args = ap.parse_args()
    out = args.out.resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    wheel, rev = build_wheel(args.product.resolve(), out)
    runs = {}
    for deps in ("locked", "clean") if args.deps == "both" else (args.deps,):
        runs[deps] = run_once(args.product.resolve(), wheel, rev, out / deps, deps)
    if len(runs) == 2:
        text = deps_diff(runs["locked"], runs["clean"])
        (out / "deps-diff.md").write_text(text)
        print(text)
    gate = runs.get("locked") or next(iter(runs.values()))
    for r in gate["results"]:
        if r["result"] == SILENT:
            print(f"  SILENTLY WRONG  {r['id']}: {r['check']} -- {r['actual'][:150]}")
    if args.check:
        problems = check_known(gate["results"])
        for p in problems:
            print(p)
        if problems:
            print(f"{len(problems)} difference(s) from acceptance/known_failures.json")
            return 1
        print("results match acceptance/known_failures.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
