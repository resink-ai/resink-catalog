"""A loose limit on the memory a sheet takes while it is read: it must grow by little per row. Each read runs in a
process of its own, so the peak is that read's. Never a limit on time (the machine may be busy)."""

from __future__ import annotations

import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from xlsx_book import Book, F, rows

READ = """
import resource, sys
from pathlib import Path
from resink_catalog.xlsx_read import read_sheet_notes
t, _ = read_sheet_notes(Path(sys.argv[1]), "Orders")
assert t.num_rows == int(sys.argv[2])
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak // 1024 if sys.platform != "darwin" else peak // 2**20)  # KB on Linux, bytes on macOS
"""


def orders(path: Path, n: int) -> Path:
    first = date(2026, 1, 1)
    data = [["Order", "Date", "Price", "Qty", "Total", "Discount", "Customer"]]
    for r in range(n):
        price = (r * 37 % 99900 + 100) / 100
        data.append(
            [
                f"#{1000 + r}",
                F(first + timedelta(days=r % 300), "yyyy-mm-dd"),
                F(price, "0.00"),
                r % 9 + 1,
                F(round(price * (r % 9 + 1), 2), "0.00"),
                F((0, 0.05, 0.1)[r % 3], "0%"),
                f"Customer {r % 5000}",
            ]
        )
    return Book().sheet("Orders", rows(data)).write(path)


def peak_mb(path: Path, n: int) -> int:
    out = subprocess.run([sys.executable, "-c", READ, str(path), str(n)], capture_output=True, text=True, check=True)
    return int(out.stdout.strip())


@pytest.mark.skipif(sys.platform == "win32", reason="the peak memory of a process is read with `resource`")
def test_reading_a_sheet_takes_little_memory_per_row(tmp_path):
    small, large = 1_000, 30_000
    grown = peak_mb(orders(tmp_path / "large.xlsx", large), large) - peak_mb(
        orders(tmp_path / "small.xlsx", small), small
    )
    # 29,000 rows of 7 columns: about 22 MB now; an object per cell, as before, took about 97 MB
    assert grown < 75, f"reading 29,000 more rows took {grown} MB more"
