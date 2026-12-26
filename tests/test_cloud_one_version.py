"""Send to cloud sends one version of a data set, whole: never its history, never a later version by itself."""

import io

import httpx2
import pyarrow.parquet as pq
from push_helpers import make_pusher, rows

from resink_catalog.cloud.push import Pusher, push_state

T = "shop.orders"


def cloud_rows(cloud, ws="ws_main", ns="shop", name="orders") -> int:
    view = cloud.table_view(ws, ns, name)
    return sum(pq.read_table(io.BytesIO(cloud.blobs[ws][fid])).num_rows for fid in view["live"])


def version(catalog):
    return catalog.iceberg.load_table(("shop", "orders")).current_snapshot()


def test_a_write_to_the_data_set_while_sending_does_not_change_what_is_sent(cloud, device, catalog):
    catalog.write_table(T, rows(300))
    sent = version(catalog)
    inner = cloud.transport()
    wrote = []

    def writes_on_first_upload(req):
        if req.method == "PATCH" and not wrote:
            catalog.write_table(T, rows(50, 300), mode="append")  # the person keeps working meanwhile
            catalog.write_table(T, rows(7, 900))  # and even replaces every row
            wrote.append(True)
        return inner.handle_request(req)

    rep = Pusher(catalog, device, transport=httpx2.MockTransport(writes_on_first_upload), out=lambda s: None).push(T)
    assert wrote and version(catalog).snapshot_id != sent.snapshot_id
    assert rep.version_id == sent.snapshot_id and rep.rows == 300
    view = cloud.table_view("ws_main", "shop", "orders")
    assert [s[0] for s in view["snapshots"]] == [sent.snapshot_id]
    assert cloud_rows(cloud) == 300
    assert push_state(catalog, T)[0]["last_pushed_snapshot_id"] == sent.snapshot_id


def test_the_same_version_again_sends_no_data_and_opens_no_session(cloud, device, catalog):
    catalog.write_table(T, rows(300))
    make_pusher(catalog, device, cloud).push(T)
    sessions, sent = len(cloud.sessions), cloud.patch_bytes
    rep = make_pusher(catalog, device, cloud).push(T)
    assert rep.snapshots == 0 and rep.bytes_uploaded == 0
    assert len(cloud.sessions) == sessions and cloud.patch_bytes == sent
    assert len(cloud.calls("POST", "/pushes$")) == 1


def test_the_version_reviewed_is_sent_even_when_a_later_one_exists(cloud, device, catalog):
    catalog.write_table(T, rows(100))
    reviewed = version(catalog)
    catalog.write_table(T, rows(100, 100), mode="append")
    rep = make_pusher(catalog, device, cloud).push(T, version=reviewed.snapshot_id)
    assert rep.version_id == reviewed.snapshot_id and rep.rows == 100 and cloud_rows(cloud) == 100
    assert [s[0] for s in cloud.table_view("ws_main", "shop", "orders")["snapshots"]] == [reviewed.snapshot_id]


def test_sending_again_later_sends_the_new_current_version_and_only_its_new_files(cloud, device, catalog):
    catalog.write_table(T, rows(300))
    make_pusher(catalog, device, cloud).push(T)
    first = cloud.patch_bytes
    for i in range(3):  # three later versions here: the cloud gets only the last
        catalog.write_table(T, rows(10, 300 + 10 * i), mode="append")
    rep = make_pusher(catalog, device, cloud).push(T)
    assert rep.snapshots == 1 and rep.rows == 330 and cloud_rows(cloud) == 330
    assert rep.files_uploaded == 3 and cloud.patch_bytes - first == rep.bytes_uploaded  # the first file is not resent
    cloud_versions = [s[0] for s in cloud.table_view("ws_main", "shop", "orders")["snapshots"]]
    assert cloud_versions[-1] == version(catalog).snapshot_id and len(cloud_versions) == 2


def test_the_version_sent_is_the_one_the_versions_tab_shows_also_after_a_replacement(cloud, device, catalog):
    """A replacement is two snapshots (old rows deleted, new rows added) and one version: the one sent is that
    version, the last snapshot of the write, never the step between."""
    from resink_catalog.versions import steps, versions

    catalog.write_table(T, rows(300))
    catalog.write_table(T, rows(120))  # replaced
    t = catalog.iceberg.load_table(("shop", "orders"))
    shown = versions(t)[-1]
    assert len(t.metadata.snapshots) > len(versions(t))  # the replacement has a step inside it
    rep = make_pusher(catalog, device, cloud).push(T)
    assert rep.version_id == shown["snapshot_id"] and rep.version_ms == shown["timestamp_ms"]
    assert rep.version_id not in steps(t) and rep.rows == 120 and cloud_rows(cloud) == 120
