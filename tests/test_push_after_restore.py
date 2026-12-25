"""A restored catalog can be older than what was already pushed: the next push must not overwrite newer cloud data."""

import pytest
from push_helpers import make_pusher, rows

from resink_catalog import Catalog
from resink_catalog.backup import backup, restore
from resink_catalog.cloud.http import CloudError

T = "shop.orders"


def test_a_push_after_restoring_an_older_state_never_overwrites_newer_cloud_data(cloud, device, home, tmp_path):
    cat = Catalog(home)
    cat.write_table(T, rows(100))
    make_pusher(cat, device, cloud).push(T)
    backup(home, tmp_path / "bk")  # the cloud and the backup agree here
    cat.write_table(T, rows(50, 100), mode="append")
    make_pusher(cat, device, cloud).push(T)  # the cloud now has a newer snapshot than the backup
    newer = [s[0] for s in cloud.table_view("ws_main", "shop", "orders")["snapshots"]]
    cat.close()
    restore(tmp_path / "bk", home, replace=True)
    cat = Catalog(home)
    cat.write_table(T, rows(10, 500), mode="append")  # new work on the older state
    with pytest.raises(CloudError) as e:
        make_pusher(cat, device, cloud).push(T)
    assert e.value.code == "history_diverged"
    assert "older backup was restored" in e.value.problem["detail"] and "Nothing was sent" in e.value.problem["detail"]
    assert [s[0] for s in cloud.table_view("ws_main", "shop", "orders")["snapshots"]] == newer  # cloud unchanged
    cat.close()


def test_after_a_restore_on_another_computer_the_cloud_is_never_overwritten_either(cloud, device, home, tmp_path):
    """Ticket E07: the state "already sent to the cloud" comes along; the restored copy is older than the cloud, and
    the same refusal holds."""
    cat = Catalog(home)
    cat.write_table(T, rows(100))
    make_pusher(cat, device, cloud).push(T)
    backup(home, tmp_path / "bk")
    cat.write_table(T, rows(50, 100), mode="append")
    make_pusher(cat, device, cloud).push(T)
    newer = [s[0] for s in cloud.table_view("ws_main", "shop", "orders")["snapshots"]]
    cat.close()
    elsewhere = tmp_path / "another computer" / "Resink Catalog"
    restore(tmp_path / "bk", elsewhere)
    cat = Catalog(elsewhere)
    cat.write_table(T, rows(10, 500), mode="append")
    with pytest.raises(CloudError) as e:
        make_pusher(cat, device, cloud).push(T)
    assert e.value.code == "history_diverged"
    assert [s[0] for s in cloud.table_view("ws_main", "shop", "orders")["snapshots"]] == newer
    cat.close()
