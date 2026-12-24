"""Save the shop's workbooks once with LibreOffice, as a shop without Excel would: the Excel stage reads these copies
too, and their answers must equal the originals'. LibreOffice is not on the test machines, so the copies are made
here and committed, with the hash of the workbook each was made from (`repro/excel/libreoffice.json`).

    python3 acceptance/make_libreoffice.py

Run it again when the shop's workbooks change (the Excel stage says so). It uses a profile of its own in a
temporary folder, and LibreOffice writes no user name into the copies (the script checks).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from shop.excel import write_excel  # noqa: E402
from shop.ledger import build  # noqa: E402

BOOKS = ["sales_2026.xlsx", "orders_2026-10.xlsx"]
OUT = HERE / "repro" / "excel"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    made = {}
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "excel"
        write_excel(build(), src)
        version = subprocess.run(["soffice", "--version"], capture_output=True, text=True, check=True).stdout.strip()
        for name in BOOKS:
            subprocess.run(
                [
                    "soffice",
                    f"-env:UserInstallation={(Path(tmp) / 'profile').as_uri()}",
                    "--headless",
                    "--convert-to",
                    "xlsx:Calc MS Excel 2007 XML",
                    "--outdir",
                    str(Path(tmp) / "out"),
                    str(src / name),
                ],
                capture_output=True,
                check=True,
                timeout=300,
            )
            copy = OUT / name.replace(".xlsx", "_libreoffice.xlsx")
            copy.write_bytes((Path(tmp) / "out" / name).read_bytes())
            with zipfile.ZipFile(copy) as z:
                core = z.read("docProps/core.xml").decode()
            if "<dc:creator></dc:creator>" not in core or "<cp:lastModifiedBy></cp:lastModifiedBy>" not in core:
                copy.unlink()
                raise SystemExit(f"{copy.name}: LibreOffice wrote a user name into the file; not kept")
            made[copy.name] = {
                "made_from": name,
                "made_from_sha256": sha(src / name),
                "sha256": sha(copy),
                "made_with": " ".join(version.split()[:2]),
            }
    (OUT / "libreoffice.json").write_text(json.dumps(made, indent=1, sort_keys=True) + "\n")
    print(f"wrote {', '.join(made)} to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
