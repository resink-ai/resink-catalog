"""The review before sending, in the command line: what, where, how big, the use of the limits; nothing is sent
before Send, and what the review knows will be refused turns Send off."""

import re

import pytest
from fake_cloud import problem
from push_helpers import Sleeps, make_pusher, rows

from resink_catalog.cli import main
from resink_catalog.cloud.review import review
from resink_catalog.cloud.words import limits_line, of, size, size_like

T = "shop.orders"


@pytest.fixture
def cli(cloud, device, catalog, monkeypatch, invited, home):
    monkeypatch.setattr("resink_catalog.cli.CLOUD_TRANSPORT", cloud.transport())
    monkeypatch.setattr("resink_catalog.cloud.signin._open_store", lambda: device.store)

    def run(*argv):
        catalog.close()
        return main(["push", *argv, "--home", str(home)])

    return run


def nothing_sent(cloud):
    return cloud.calls("POST", r"/pushes$") == [] and cloud.patch_bytes == 0


def test_sizes_are_decimal_and_compare_like_with_like():
    assert [size(n) for n in (1, 800, 12_000_000, 1_200_000_000, 5 * 10**9)] == [
        "1 byte",
        "800 bytes",
        "12 MB",
        "1.2 GB",
        "5 GB",
    ]
    assert size_like(900_000_000, 10**9) == "0.9 GB" and size(None) == "not known"
    assert of(0, 10**9) == "0 of 1 GB" and of(1_200_000_000, 5 * 10**9) == "1.2 of 5 GB"
    assert of(3_000_000, 5 * 10**9) == "3 MB of 5 GB"
    assert limits_line(12 * 10**6, None) == "This uses 12 MB. Storage: not known. Sent today: not known."
    full = {
        "storage": {"limit_bytes": 5 * 10**9, "used_bytes": 1_200_000_000},
        "daily_push": {"limit_bytes": 10**9, "received_today_bytes": 0},
    }
    assert limits_line(12 * 10**6, full) == "This uses 12 MB. Storage: 1.2 of 5 GB used. Sent today: 0 of 1 GB."


def test_the_review_says_what_where_how_big_and_the_limits_and_sends_nothing(cloud, device, catalog):
    catalog.write_table(T, rows(300))
    cloud.storage_used_before = 1_200_000_000
    rev = review(make_pusher(catalog, device, cloud), [T], where="cli")
    (item,) = rev.items
    assert item.state == "send" and item.rows == 300 and item.size_bytes > 0 and item.cloud_name == "shop__orders"
    lines = rev.lines()
    assert lines[0] == "Check what will be sent. Nothing is sent before you say yes."
    assert rev.lines(asks=False)[0] == "Check what will be sent."  # --yes: the command line does not ask
    assert rev.as_dict()["words"]["first"] == "Check what will be sent. Nothing is sent before you press Send."
    assert re.match(
        r"shop\.orders · version of \d+ \w{3} \d{4}, \d\d:\d\d · 300 rows · [\d.]+ KB · in the cloud as shop__orders$",
        lines[2],
    )
    assert "A copy goes to the cloud. Later changes are not sent unless you send again." in lines
    assert "To: organisation North Tea, workspace Main." in lines
    assert f"This uses {size(item.size_bytes)}. Storage: 1.2 of 5 GB used. Sent today: 0 of 1 GB." in lines
    assert lines[-2:] == [
        "Free during the preview.",
        "This is a preview. It can be offline at times. Do not send confidential data.",
    ]
    assert rev.can_send and nothing_sent(cloud)


def test_an_older_service_without_figures_says_not_known_never_0(cloud, device, catalog):
    catalog.write_table(T, rows(30))
    cloud.limits_path = False
    rev = review(make_pusher(catalog, device, cloud), [T], where="cli")
    text = "\n".join(rev.lines())
    assert "To: organisation not known, workspace Main." in text
    assert "Storage: not known. Sent today: not known." in text
    assert not re.search(r"\b0 (bytes|KB|MB|GB)", text) and rev.can_send


def test_a_figure_the_service_does_not_measure_is_not_known(cloud, device, catalog, monkeypatch):
    catalog.write_table(T, rows(30))
    real = cloud.limits

    def unmeasured(req):
        r = real(req)
        import json

        body = json.loads(r.content)
        body["storage"]["used_bytes"] = body["storage"]["free_bytes"] = None
        return type(r)(200, json=body)

    monkeypatch.setattr(cloud, "limits", unmeasured)
    rev = review(make_pusher(catalog, device, cloud), [T], where="cli")
    assert "Storage: 5 GB, use not known." in rev.limits_line() and rev.can_send


def test_the_same_version_says_so_and_there_is_nothing_to_send(cloud, device, catalog, cli, capsys):
    catalog.write_table(T, rows(30))
    make_pusher(catalog, device, cloud).push(T)
    sessions = len(cloud.sessions)
    assert cli(T) == 0
    assert "· Already in the cloud: nothing to send." in capsys.readouterr().out
    assert len(cloud.sessions) == sessions


@pytest.mark.parametrize(
    "setup, said",
    [
        (
            dict(storage_limit=5 * 10**9, storage_used_before=5 * 10**9 - 100),
            r"Not sent: this would go over the storage limit \(5 GB, 5 GB used; this adds [\d.]+ KB\)\. "
            r"To free space, write to contact@resink\.ai\.",
        ),
        (
            dict(daily_limit=10**9, received_today=10**9 - 100),
            r"Not sent: this would go over today's sending limit \(1 GB, 1 GB sent today\)\. "
            r"Try again after 2\d Dec 2026, \d\d:\d\d\.",
        ),
        (
            dict(daily_limit=1000),
            r"Not sent: this data set is larger than the daily limit of 1 KB, so it cannot be sent in the preview\.",
        ),
    ],
)
def test_what_the_review_knows_will_be_refused_is_said_there_and_send_is_off(cloud, catalog, cli, capsys, setup, said):
    catalog.write_table(T, rows(300))
    for k, v in setup.items():
        setattr(cloud, k, v)
    assert cli(T, "--yes") == 1  # even with --yes: nothing is tried
    out = capsys.readouterr().out
    assert re.search(said, out), out
    assert "Free during the preview." in out and nothing_sent(cloud)


def test_main_x_and_default_x_in_one_review_the_second_is_refused_there(cloud, device, catalog):
    catalog.write_table("main.x", rows(20))
    catalog.write_table("default.x", rows(20, 20))
    rev = review(make_pusher(catalog, device, cloud), ["main.x", "default.x"], where="app")
    a, b = rev.items
    assert a.state == "send" and b.state == "refused"
    assert b.reason == "main.x already uses the name x in the cloud. Choose another name for default.x."
    assert b.suggest == "x_2" and b.size_bytes > 0  # a name the cloud takes as it is, and the size is known
    assert not rev.can_send and nothing_sent(cloud)  # Send is off until every data set has a free name
    rev = review(make_pusher(catalog, device, cloud), ["main.x", "default.x"], targets={"default.x": "x_2"})
    a, b = rev.items
    assert b.state == "send" and b.cloud_name == "x_2" and rev.can_send and nothing_sent(cloud)


@pytest.mark.parametrize("name", ["x-2", "x 2", "2x", "a.b.c", ""])
def test_a_name_the_cloud_does_not_take_is_said_before_sending(cloud, device, catalog, name):
    catalog.write_table("main.x", rows(20))
    rev = review(make_pusher(catalog, device, cloud), ["main.x"], targets={"main.x": name})
    (item,) = rev.items
    assert item.state == "refused" and item.code == "bad_name" and "cannot be a name in the cloud" in item.reason
    assert not rev.can_send and nothing_sent(cloud)


def test_without_a_terminal_and_without_yes_nothing_is_sent_and_it_ends_with_an_error(cloud, catalog, cli, capsys):
    catalog.write_table(T, rows(30))
    assert cli(T) == 1
    assert "Not sent: run again with --yes to send without asking." in capsys.readouterr().err
    assert nothing_sent(cloud)


def test_sent_with_a_receipt(cloud, catalog, cli, capsys):
    catalog.write_table(T, rows(30))
    assert cli(T, "--yes") == 0
    out = capsys.readouterr().out
    assert "Sent shop.orders to workspace Main, organisation North Tea." in out
    assert "  Name in the cloud: shop__orders" in out
    assert re.search(r"  Version here: .+\. Saved in the cloud: 25 Dec 2026, \d\d:\d\d\.", out)
    assert re.search(r"  Rows: 30\. Size: [\d.]+ KB\.", out)
    assert "  Query: SELECT * FROM shop__orders LIMIT 100" in out
    assert "  Query page: https://cloud.test/query" in out
    assert out.rstrip().endswith("Sent.")


def test_partly_sent_names_which_and_ends_with_an_error(cloud, catalog, cli, capsys):
    catalog.write_table("shop.orders", rows(30))
    catalog.write_table("shop.items", rows(30))
    cloud.faults.append(("POST", r"/pushes$", problem(403, "forbidden", "Forbidden", "role", reason="role")))
    assert cli("shop.orders", "shop.items", "--yes") == 1
    out = capsys.readouterr().out
    assert (
        "Not sent: your role in this organisation may not send data. Ask an owner of the organisation for that right."
        in out
    )
    assert out.rstrip().endswith("Partly sent: 1 of 2 data sets. Sent: shop.items. Not sent: shop.orders.")
    assert "Sent shop.items to workspace Main" in out


def test_a_daily_limit_at_send_ends_at_once_and_is_never_retried(cloud, device, catalog):
    catalog.write_table(T, rows(30))
    cloud.daily_limit, cloud.received_today = 10**9, 0
    refuse = problem(
        429,
        "daily_limit",
        "Daily limit",
        "reached",
        limit_bytes=10**9,
        received_today_bytes=10**9 - 10,
        retry_after=3600,
    )
    cloud.faults.append(("POST", r"/pushes$", refuse))
    sleeps = Sleeps()
    pusher = make_pusher(catalog, device, cloud, sleeps=sleeps)
    rev = review(pusher, [T])
    from resink_catalog.cloud.http import CloudError
    from resink_catalog.cloud.words import refused

    with pytest.raises(CloudError) as e:
        pusher.send(rev.items[0].plan)
    assert len(cloud.calls("POST", r"/pushes$")) == 1 and sleeps == []
    assert refused(e.value).startswith(
        "Not sent: this would go over today's sending limit (1 GB, 1 GB sent today). Try again after "
    )
    assert cloud.patch_bytes == 0


def test_no_price_payment_or_engine_words_in_the_command_line(cli, capsys):
    with pytest.raises(SystemExit):
        main(["push", "--help"])
    with pytest.raises(SystemExit):
        main(["--help"])
    text = capsys.readouterr().out
    text = re.sub(r"resink-catalog push|\bpush\b(?= \{|,| *\n)|\{[^}]*\}", "", text)  # the command's own name
    assert not re.search(r"price|cost|pay|credit|billing|snapshot", text, re.I), text


def test_short_of_disk_space_is_not_sent_at_once_and_never_retried(cloud, device, catalog):
    catalog.write_table(T, rows(30))
    cloud.disk_full = True
    sleeps = Sleeps()
    pusher = make_pusher(catalog, device, cloud, sleeps=sleeps)
    rev = review(pusher, [T])
    from resink_catalog.cloud.http import CloudError
    from resink_catalog.cloud.words import refused

    with pytest.raises(CloudError) as e:
        pusher.send(rev.items[0].plan)
    assert len(cloud.calls("POST", r"/pushes$")) == 1 and sleeps == []  # no outage retry
    assert refused(e.value) == (
        "Not sent: the cloud is short of disk space right now, so a new upload cannot start. Nothing changed in the "
        "cloud, and the data set is safe here. Send again in an hour."
    )
    assert cloud.patch_bytes == 0 and not cloud.tables  # no table byte arrived


def test_maintenance_is_waited_out_and_the_data_set_is_sent(cloud, device, catalog):
    catalog.write_table(T, rows(30))
    cloud.maintenance = 2  # the first two writes meet the nightly backup
    sleeps = Sleeps()
    rep = make_pusher(catalog, device, cloud, sleeps=sleeps).push(T)
    assert rep.snapshots == 1 and sleeps[:2] == [60, 60]


def test_the_storage_refusal_at_send_shows_the_services_sentence_and_offers_no_action(cloud, device, catalog):
    catalog.write_table(T, rows(30))
    pusher = make_pusher(catalog, device, cloud)
    rev = review(pusher, [T])
    cloud.storage_limit = 5 * 10**9
    cloud.storage_used_before = 5 * 10**9 - 10  # full by the time Send is pressed
    from resink_catalog.cloud.http import CloudError
    from resink_catalog.cloud.words import refused

    with pytest.raises(CloudError) as e:
        pusher.send(rev.items[0].plan)
    assert refused(e.value) == "Not sent. Your workspace is full (5 GB). To free space, write to contact@resink.ai."
    assert cloud.patch_bytes == 0 and not cloud.tables


def test_access_ended_by_the_operator_says_so_and_where_to_ask(cloud, device, catalog):
    catalog.write_table(T, rows(30))
    cloud.faults.append(("POST", r"/pushes$", problem(403, "forbidden", "Forbidden", "", reason="blocked")))
    pusher = make_pusher(catalog, device, cloud)
    rev = review(pusher, [T])
    from resink_catalog.cloud.http import CloudError
    from resink_catalog.cloud.words import refused

    with pytest.raises(CloudError) as e:
        pusher.send(rev.items[0].plan)
    assert refused(e.value) == (
        "Not sent. Your access to the preview has been ended. Your organisation and its data are kept. To ask about "
        "it, write to contact@resink.ai."
    )
    assert cloud.patch_bytes == 0 and not cloud.tables


def _orders_with_a_changed_file(catalog, tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    head = "order_id,customer_id,amount_usd\n"
    (root / "orders_2026-07.csv").write_text(head + "0,1,1.00\n")
    (root / "orders_2026-08.csv").write_text(head + "1,1,1.00\n")
    catalog.add_folder(root)
    catalog.import_folder(root)
    (root / "orders_2026-08.csv").write_text(head + "1,1,1.00\n2,1,2.00\n")  # changed since its import
    return "Not complete: orders_2026-08.csv has changed since it was imported, so its rows are not in shop.orders."


def test_a_data_set_missing_a_files_rows_says_not_complete_in_the_review_and_can_still_be_sent(
    cloud, device, catalog, tmp_path
):
    said = _orders_with_a_changed_file(catalog, tmp_path)
    rev = review(make_pusher(catalog, device, cloud), [T], where="cli")
    (item,) = rev.items
    assert item.state == "send" and item.not_complete["sentence"] == said
    lines = rev.lines()
    assert said in lines and lines.index(said) < lines.index("Free during the preview.")  # above Send
    assert rev.as_dict()["words"]["not_complete"] == [said] and rev.can_send  # it does not stop Send
    assert nothing_sent(cloud)


def test_the_not_complete_line_is_never_part_of_what_the_cloud_receives(cloud, device, catalog, tmp_path):
    _orders_with_a_changed_file(catalog, tmp_path)
    import httpx2

    from resink_catalog.cloud.push import Pusher

    inner, bodies = cloud.transport(), []

    def handle(req):
        bodies.append(req.url.query + req.content)
        return inner.handle_request(req)

    t = Sleeps()
    pusher = Pusher(
        catalog, device, transport=httpx2.MockTransport(handle), out=lambda s: None, sleep=t.append, clock=t.clock
    )
    rev = review(pusher, [T])
    rep = pusher.send(rev.items[0].plan)
    assert rep.snapshots == 1 and len(bodies) > 3
    sent = b"".join(bodies) + b"".join(b for ws in cloud.blobs.values() for b in ws.values())
    assert b"Not complete" not in sent and b"not_complete" not in sent and b"orders_2026-08.csv has changed" not in sent
