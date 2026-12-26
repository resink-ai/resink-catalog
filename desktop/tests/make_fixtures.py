"""Small test files: data/orders.csv (CSV) and data/events.parquet (Parquet), one folder -> namespace `data`; a/: the
A files, 3 orders and 6.00 in all; and
shop/: the fictional shop of the acceptance tests (acceptance/generate.py) with its answer key, for the owner's path."""

import csv
import random
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

out = Path(sys.argv[1]) / "data"
out.mkdir(parents=True, exist_ok=True)
rnd = random.Random(7)
with open(out / "orders.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["order_id", "customer", "amount", "day"])
    for i in range(1, 1001):
        w.writerow([i, f"c{rnd.randint(1, 50):03d}", f"{rnd.uniform(1, 500):.2f}", f"2026-11-{rnd.randint(1, 30):02d}"])
n = 5000
pq.write_table(
    pa.table(
        {
            "event_id": pa.array(range(n), pa.int64()),
            "kind": [rnd.choice(["view", "click", "buy"]) for _ in range(n)],
            "value": pa.array([rnd.random() for _ in range(n)], pa.float64()),
        }
    ),
    out / "events.parquet",
)
# a/: three orders of 6.00 together, with names that must never reach a log (the backup and the offline checks)
a = Path(sys.argv[1]) / "a"
a.mkdir(parents=True, exist_ok=True)
(a / "orders.csv").write_text(
    "order_id,customer,amount\n1,Åsa Lindqvist,1.00\n2,Zoë Marchetti,2.00\n3,Ignacio Fernández,3.00\n", encoding="utf-8"
)
print(f"fixtures in {out}")
generate = Path(__file__).resolve().parents[2] / "acceptance" / "generate.py"
subprocess.run([sys.executable, str(generate), str(Path(sys.argv[1]) / "shop")], check=True)
