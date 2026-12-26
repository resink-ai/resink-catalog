"""One import is one version: the step inside a replacement is not listed and cannot be chosen. All data is made up."""

from __future__ import annotations

import pyarrow as pa

from resink_catalog import Catalog
from resink_catalog.versions import steps, versions


def test_a_replacement_written_before_the_mark_is_one_version_too(catalog: Catalog):
    catalog.write_table("shop.orders", pa.table({"id": [1, 2, 3]}))
    t = catalog.iceberg.load_table(("shop", "orders"))
    t.overwrite(pa.table({"id": [1, 2, 3, 4]}))  # as an earlier version of the app wrote it: no mark
    t = catalog.iceberg.load_table(("shop", "orders"))
    assert len(t.metadata.snapshots) == 3
    assert [(v["operation"], v["deleted_records"], v["total_records"]) for v in versions(t)] == [
        ("append", 0, 3),
        ("overwrite", 3, 4),
    ]
    assert len(steps(t)) == 1


def test_appends_stay_versions_of_their_own(catalog: Catalog):
    catalog.write_table("shop.sales", pa.table({"id": [1]}))
    catalog.write_table("shop.sales", pa.table({"id": [2]}), mode="append")
    catalog.write_table("shop.sales", pa.table({"id": [3]}), mode="append")
    t = catalog.iceberg.load_table(("shop", "sales"))
    assert [v["total_records"] for v in versions(t)] == [1, 2, 3] and not steps(t)
    assert catalog.list_tables()[0]["snapshots"] == 3


def test_a_month_replaced_inside_an_export_is_one_version(tmp_path, catalog: Catalog):
    root = tmp_path / "exports"
    root.mkdir()
    (root / "sales_2026-09.csv").write_text("day,amount\n2026-09-01,1.00\n")
    (root / "sales_2026-10.csv").write_text("day,amount\n2026-10-01,2.00\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    (root / "sales_2026-10.csv").write_text("day,amount\n2026-10-01,2.00\n2026-10-02,5.00\n")
    oct_ = next(s["id"] for s in catalog.sources() if s["path"].endswith("2026-10.csv"))
    assert catalog.import_source(oct_).outcome == "updated"
    table = next(s["target_table"] for s in catalog.sources() if s["id"] == oct_)
    last = catalog.table_info(table)["snapshots"][-1]
    assert (last["operation"], last["deleted_records"], last["added_records"], last["total_records"]) == (
        "overwrite",
        1,
        2,
        3,
    )
