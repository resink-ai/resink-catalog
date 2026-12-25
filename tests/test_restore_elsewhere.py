"""A backup made at A restores into B: another folder, user name or drive, also from macOS or Linux to Windows and back
(ticket E07). The locations Iceberg records are rewritten in the staged copy; the backup and the original are only
read."""

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath

import pandas as pd
import pytest

from resink_catalog import Catalog
from resink_catalog import backup as backup_mod
from resink_catalog.backup import MANIFEST, BackupError, backup, restore, verify_backup
from resink_catalog.relocate import Move, RelocateError, plan_move, read_avro, relocate, write_avro
from resink_catalog.store import warehouse_location


@pytest.fixture
def tmp_path(tmp_path):
    """On Windows, pytest's own folder (…\\pytest-of-<user>\\pytest-0\\<test name>) already uses about 100 of the
    259 characters a path may have, and these tests nest a user name, an accented folder and a data folder in it:
    the long-path refusal (tested on its own below) would stop them. A short folder in the temp folder instead."""
    if os.name != "nt":
        yield tmp_path
        return
    import tempfile

    short = Path(tempfile.mkdtemp(prefix="e07-"))
    yield short
    shutil.rmtree(short, ignore_errors=True)


APP_TABLES = ["data_roots", "data_sources", "answers", "notes", "tags", "saved_queries", "superseded", "push_state"]


def digest(folder: Path) -> dict[str, str]:
    """Every file under `folder` and its checksum."""
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def app_rows(home: Path) -> dict[str, list]:
    with closing(sqlite3.connect(home / "catalog.db")) as db:
        return {t: sorted(map(repr, db.execute(f"SELECT * FROM {t}"))) for t in APP_TABLES}


def every_version(cat: Catalog) -> dict[str, list]:
    """Each table's rows at each of its snapshots, as a query reads them."""
    out = {}
    for t in cat.list_tables():
        name = t["name"] if isinstance(t, dict) else t
        snaps = [s["snapshot_id"] for s in cat.table_info(name)["snapshots"]]
        out[name] = [sorted(map(repr, cat.query_json(f"select * from {name}", as_of={name: s})["rows"])) for s in snaps]
    return out


def stats(home: Path) -> list:
    """What the manifests and the snapshot summaries say, without the locations: must not change in a move."""
    out = []
    for p in sorted((home / "warehouse").rglob("*.avro")):
        f = read_avro(p.read_bytes())
        out.append((p.name, f.codec, {k: v for k, v in f.meta.items()}))
        for block in f.blocks:
            for rec in block:
                rec = json.loads(
                    json.dumps(rec, default=lambda v: getattr(v, "v", None) if hasattr(v, "v") else v.hex())
                )
                for k in ("manifest_path", "manifest_length"):
                    rec.pop(k, None)
                if isinstance(rec.get("data_file"), dict):
                    rec["data_file"].pop("file_path", None)
                out.append(rec)
    for p in sorted((home / "warehouse").rglob("*.metadata.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        out.append([(s["snapshot-id"], s.get("summary")) for s in doc.get("snapshots", [])])
    return out


@pytest.fixture
def shop_at_a(tmp_path):
    """A catalog in a folder with spaces and accents, two snapshots, text with accents, imported files with their
    history, answers, notes, tags and a saved query."""
    home = tmp_path / "User Ann" / "Données à moi" / "Resink Catalog"
    exports = tmp_path / "User Ann" / "exports"
    exports.mkdir(parents=True)
    (exports / "orders_2026-10.csv").write_text("id,customer,total\n1,Åsa,10.50\n2,Bo,4.25\n", encoding="utf-8")
    (exports / "stock.csv").write_text("sku,on_hand\n00412,3\n00418,7\n", encoding="utf-8")
    cat = Catalog(home)
    cat.add_folder(exports)
    cat.import_folder(exports)
    cat.write_table("shop.dishes", pd.DataFrame({"name": ["Crème brûlée", "Ærøskøbing"], "price": [4.5, 6.25]}))
    cat.write_table("shop.dishes", pd.DataFrame({"name": ["Zoë's tart"], "price": [3.0]}), mode="append")
    cat.write_note("shop.dishes", "Prices with VAT, checked in November", author="user")
    cat.add_tags("shop.dishes", ["menu"], source="user")
    cat.close()
    with closing(sqlite3.connect(home / "catalog.db")) as db, db:
        db.execute(
            "INSERT INTO saved_queries (name, sql, namespace, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("Desserts", "select * from shop.dishes", "", "2026-12-01T10:00:00", "2026-12-01T10:00:00"),
        )
        db.execute(
            "INSERT INTO answers (scope, kind, column_name, answer, source_id, created) VALUES (?, ?, ?, ?, ?, ?)",
            ("shop.dishes", "date_order", "", "day_first", None, "2026-12-01T10:00:00"),
        )
    return home


def test_a_backup_restores_into_another_folder_with_everything_the_same_and_the_original_untouched(shop_at_a, tmp_path):
    a = shop_at_a
    cat = Catalog(a)
    versions, tables = every_version(cat), cat.list_tables()
    cat.close()
    rows, numbers = app_rows(a), stats(a)
    bk = tmp_path / "backup of A"
    backup(a, bk)
    a_files, bk_files = digest(a), digest(bk)

    b = tmp_path / "User Bo" / "another drive" / "Resink Catalog"
    restore(bk, b)

    cat = Catalog(b)
    assert cat.list_tables() == tables
    assert every_version(cat) == versions  # current and earlier versions read the same
    assert cat.query_json("select sum(price) from shop.dishes")["rows"] == [[13.75]]
    cat.close()
    assert app_rows(b) == rows  # saved queries, notes, tags, answers, folders and the import history
    assert stats(b) == numbers  # statistics, sequence numbers, summaries and the compression are the same
    assert digest(a) == a_files and digest(bk) == bk_files  # the original and the backup were only read
    verify_backup(bk)
    leftover = [p for p in (b / "warehouse").rglob("*") if p.is_file() and str(a) in p.read_bytes().decode("latin-1")]
    assert not leftover
    with closing(sqlite3.connect(b / "catalog.db")) as db:
        assert all(
            loc.startswith(warehouse_location(b.resolve() / "warehouse"))  # resolved: the long name on Windows
            for (loc,) in db.execute("SELECT metadata_location FROM iceberg_tables")
        )
    cat = Catalog(a)  # A still works as it was
    assert every_version(cat) == versions
    cat.close()


def test_a_restore_into_the_same_place_copies_the_files_byte_for_byte(shop_at_a, tmp_path):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    restore(bk, shop_at_a, replace=True)
    restored = digest(shop_at_a / "warehouse")
    assert {k: v for k, v in digest(bk / "warehouse").items()} == restored


def other_warehouse(home: str) -> str:
    """How a catalog at `home` on its own kind of computer writes its warehouse (store.warehouse_location there)."""
    if home.startswith("/"):
        return PurePosixPath(home, "warehouse").as_uri()
    return str(PureWindowsPath(home, "warehouse"))


def pretend_made_at(bk: Path, other_home: str, made_at: Path) -> None:
    """Rewrite a backup as if it had been made by a catalog at `other_home` (another kind of computer), with its
    checksums: the same code that moves a restore."""
    relocate(bk, Move(warehouse_location(made_at / "warehouse"), other_warehouse(other_home)))
    m = json.loads((bk / MANIFEST).read_text())
    m["home"] = other_home
    (bk / MANIFEST).write_text(json.dumps(m))
    refresh_checksums(bk)


@pytest.mark.parametrize(
    "made_on",
    [r"C:\Users\Ann Ström\AppData\Roaming\Resink Catalog", "/Users/ann/Library/Application Support/Resink Catalog"],
    ids=["made-on-windows", "made-on-a-mac"],
)
def test_a_backup_from_another_kind_of_computer_restores_here(shop_at_a, tmp_path, made_on):
    if (os.name == "nt") == made_on.startswith("C:"):
        pytest.skip("the same kind of computer as this one: the other test covers it")
    cat = Catalog(shop_at_a)
    versions = every_version(cat)
    cat.close()
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    pretend_made_at(bk, made_on, shop_at_a)
    with closing(sqlite3.connect(bk / "catalog.db")) as db:
        recorded = [r[0] for r in db.execute("SELECT metadata_location FROM iceberg_tables")]
    assert recorded and all(loc.startswith(other_warehouse(made_on)) for loc in recorded)
    b = tmp_path / "here"
    restore(bk, b)
    cat = Catalog(b)
    assert every_version(cat) == versions
    cat.close()


def test_locations_move_between_windows_and_posix_whatever_the_case_and_separators():
    win = Move(r"C:\Users\Ann\AppData\Roaming\Resink Catalog\warehouse", "/home/bo/my data/warehouse")
    assert win.swap(
        r"C:\Users\Ann\AppData\Roaming\Resink Catalog\warehouse/shop/orders/metadata/00001-a.metadata.json"
    ) == ("/home/bo/my data/warehouse/shop/orders/metadata/00001-a.metadata.json")
    assert win.swap("c:/users/ann/appdata/roaming/resink catalog/warehouse/shop/orders/data/x.parquet") == (
        "/home/bo/my data/warehouse/shop/orders/data/x.parquet"
    )
    mac = Move(
        "file:///Users/ann/Library/Application%20Support/Resink%20Catalog/warehouse", r"D:\Data\Resink\warehouse"
    )
    assert mac.swap(
        "file:///Users/ann/Library/Application%20Support/Resink%20Catalog/warehouse/shop/t/data/x.parquet"
    ) == (r"D:\Data\Resink\warehouse/shop/t/data/x.parquet")
    with pytest.raises(RelocateError, match="outside its own data folder"):
        mac.swap("file:///Users/ann/elsewhere/x.parquet")
    with pytest.raises(RelocateError, match="outside its own data folder"):
        mac.swap("file:///Users/ann/Library/Application%20Support/Resink%20Catalog/warehouse-old/x.parquet")
    assert win.contains_old(r"copied from C:\USERS\ANN\AppData\Roaming\Resink Catalog\warehouse/x")
    if os.name == "nt":  # the same place on Windows in another case: no move, a byte-for-byte copy
        assert (
            plan_move(
                r"C:\Users\Ann\Resink", Path(r"c:\users\ann\resink"), [r"C:\Users\Ann\Resink\warehouse/a/b/m.json"]
            )
            is None
        )
    else:
        move = plan_move(
            "/x/y", Path("/x/z"), ["file:///x/y/warehouse/a/b/metadata/m.json", "/x/y/warehouse/c/d/m.json"]
        )
        assert move.swap("file:///x/y/warehouse/a/b/metadata/m.json") == "file:///x/z/warehouse/a/b/metadata/m.json"
        assert move.swap("/x/y/warehouse/c/d/m.json") == "file:///x/z/warehouse/c/d/m.json"  # both forms in one catalog
    with pytest.raises(RelocateError, match="not in the data folder it records"):  # two other warehouses
        plan_move(
            "/x/y",
            Path("/x/z"),
            ["file:///other/warehouse/a/b/metadata/m.json", "file:///third/warehouse/c/d/metadata/m.json"],
        )
    with pytest.raises(RelocateError, match="not in the data folder it records"):  # not in a warehouse folder
        plan_move("/x/y", Path("/x/z"), ["file:///x/y/elsewhere/a/b/metadata/m.json"])


def test_tables_that_name_their_folder_by_a_windows_short_name_are_moved_too():
    """Windows may hand a program `C:\\Users\\RUNNER~1` for `C:\\Users\\runneradmin`; the tables then record the short
    name and the backup the long one. Another name of one folder: the tables still move."""
    move = plan_move(
        r"C:\Users\runneradmin\R",
        Path("/x/z"),
        [r"C:\Users\RUNNER~1\R\warehouse/a/b/metadata/m.json", r"C:\Users\RUNNER~1\R\warehouse/c/d/metadata/n.json"],
    )
    assert move is not None
    assert move.swap(r"C:\Users\RUNNER~1\R\warehouse/a/b/data/f.parquet") == move.new + "/a/b/data/f.parquet"


def test_table_properties_that_name_the_old_folder_are_moved_and_any_other_mention_stops_the_restore(
    shop_at_a, tmp_path
):
    cat = Catalog(shop_at_a)
    old = warehouse_location(shop_at_a / "warehouse")
    t = cat.iceberg.load_table(("shop", "dishes"))
    with t.transaction() as tx:
        tx.set_properties({"write.data.path": f"{old}/shop/dishes/data"})
    cat.close()
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    b = tmp_path / "b"
    restore(bk, b)
    cat = Catalog(b)
    assert cat.iceberg.load_table(("shop", "dishes")).properties["write.data.path"] == (
        warehouse_location(b.resolve() / "warehouse") + "/shop/dishes/data"
    )
    cat.close()

    cat = Catalog(shop_at_a)
    t = cat.iceberg.load_table(("shop", "dishes"))
    with t.transaction() as tx:
        tx.set_properties({"comment": f"copied from {old}/shop/dishes"})
    cat.close()
    bk2 = tmp_path / "bk2"
    backup(shop_at_a, bk2)
    c = tmp_path / "c"
    with pytest.raises(BackupError, match="names the old data folder"):
        restore(bk2, c)
    assert not (c / "catalog.db").exists() and not list(c.glob(".restore-*"))


def refresh_checksums(bk: Path) -> None:
    m = json.loads((bk / MANIFEST).read_text())
    m["catalog_db_sha256"] = hashlib.sha256((bk / "catalog.db").read_bytes()).hexdigest()
    for e in m["files"]:
        data = (bk / e["path"]).read_bytes()
        e["sha256"], e["size"] = hashlib.sha256(data).hexdigest(), len(data)
    (bk / MANIFEST).write_text(json.dumps(m))


def test_a_backup_with_delete_files_is_not_restored_elsewhere(shop_at_a, tmp_path):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    manifest = next(
        p for p in (bk / "warehouse").rglob("*.avro") if read_avro(p.read_bytes()).record_name == "manifest_entry"
    )
    f = read_avro(manifest.read_bytes())
    f.meta["content"] = b"deletes"
    manifest.write_bytes(write_avro(f))
    refresh_checksums(bk)
    with pytest.raises(BackupError, match="delete files"):
        restore(bk, tmp_path / "b")
    assert not (tmp_path / "b" / "catalog.db").exists()


def test_the_check_after_the_swap_puts_the_old_state_back_when_the_data_does_not_read_the_same(
    shop_at_a, tmp_path, monkeypatch
):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    b = tmp_path / "b"
    other = Catalog(b)
    other.write_table("mine.kept", pd.DataFrame({"x": [1, 2]}))
    other.close()
    before = digest(b)
    real = backup_mod.table_counts
    monkeypatch.setattr(backup_mod, "table_counts", lambda ice: {**real(ice), "shop.extra": [(1, 1)]})
    with pytest.raises(BackupError, match="earlier state is back"):
        restore(bk, b, replace=True)
    assert {k: v for k, v in digest(b).items() if not k.startswith(".restore-")} == before
    cat = Catalog(b)
    assert cat.query_json("select count(*) from mine.kept")["rows"] == [[2]]
    cat.close()


def test_a_restore_elsewhere_killed_in_the_swap_leaves_the_old_state(shop_at_a, tmp_path, monkeypatch):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    b = tmp_path / "b"
    other = Catalog(b)
    other.write_table("mine.kept", pd.DataFrame({"x": [1, 2]}))
    other.close()
    calls = []
    real = backup_mod._rename

    def fail_on_the_third(a, z):
        calls.append(a)
        if len(calls) == 3:
            raise OSError("the power went")
        real(a, z)

    monkeypatch.setattr(backup_mod, "_rename", fail_on_the_third)
    with pytest.raises(OSError):
        restore(bk, b, replace=True)
    cat = Catalog(b)
    assert [t["name"] if isinstance(t, dict) else t for t in cat.list_tables()] == ["mine.kept"]
    cat.close()


def test_paths_that_differ_only_in_case_are_one_file_and_refused(shop_at_a, tmp_path):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    m = json.loads((bk / MANIFEST).read_text())
    first = m["files"][0]
    twin = dict(first, path=first["path"].upper().replace("WAREHOUSE/", "warehouse/", 1))
    (bk / twin["path"]).parent.mkdir(parents=True, exist_ok=True)
    if not (bk / twin["path"]).exists():
        shutil.copy2(bk / first["path"], bk / twin["path"])
    m["files"].append(twin)
    (bk / MANIFEST).write_text(json.dumps(m))
    with pytest.raises(BackupError, match="listed twice"):
        verify_backup(bk)


def test_a_path_too_long_for_windows_is_refused_with_a_sentence_before_anything_is_written(shop_at_a, tmp_path):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    m = verify_backup(bk)
    deep = tmp_path.joinpath(*[f"a-rather-long-folder-name-{i:02d}" for i in range(9)])
    with pytest.raises(BackupError, match="too deep for Windows"):
        backup_mod._check_room(bk, deep, m, ".restore-stage-xxxxxxxx", windows=True)
    backup_mod._check_room(bk, tmp_path / "short", m, ".restore-stage-xxxxxxxx", windows=True)


def test_too_little_free_space_is_said_before_staging(shop_at_a, tmp_path, monkeypatch):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    monkeypatch.setattr(backup_mod.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 10, 1))
    with pytest.raises(BackupError, match=r"needs about \d+ MB and 0 MB are free"):
        restore(bk, tmp_path / "b")
    assert not list((tmp_path / "b").glob(".restore-*"))


def test_sign_in_and_the_access_token_are_not_in_a_backup(shop_at_a, tmp_path):
    (shop_at_a / "token").write_text("local-access-token-123\n")
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    assert sorted(p.name for p in bk.iterdir()) == ["catalog.db", MANIFEST, "warehouse"]
    blob = b"".join(p.read_bytes() for p in bk.rglob("*") if p.is_file())
    assert b"local-access-token-123" not in blob


def test_files_whose_folder_is_not_on_the_new_computer_show_as_missing_and_nothing_is_deleted(shop_at_a, tmp_path):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    b = tmp_path / "b"
    restore(bk, b)
    cat = Catalog(b)
    before = every_version(cat)
    folder = Path(cat.roots()[0]["path"])
    shutil.rmtree(folder)  # the exports are not on the new computer
    report = cat.scan()
    assert report["missing"] and report["folders_not_here"] == [str(folder)]
    assert {s["status"] for s in cat.sources() if s["status"] != "skipped"} == {"missing"}
    assert every_version(cat) == before  # every data set and every version is still there
    cat.close()


def test_old_backups_restore_elsewhere_too(shop_at_a, tmp_path):
    """A backup of format 1 as earlier versions wrote it: the manifest has nothing new."""
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    m = json.loads((bk / MANIFEST).read_text())
    assert set(m) == {"format", "schema_version", "created_at", "home", "catalog_db_sha256", "files"}
    restore(bk, tmp_path / "b")
    cat = Catalog(tmp_path / "b")
    assert cat.query_json("select count(*) from shop.dishes")["rows"] == [[3]]
    cat.close()


def test_the_windows_form_of_a_home_is_recognised(tmp_path):
    w = PureWindowsPath(r"C:\Users\Ann\Resink")
    assert plan_move(str(w), tmp_path, [str(w / "warehouse") + "/shop/t/metadata/m.json"]) is not None


def test_a_catalog_in_a_folder_with_a_space_or_an_accent_keeps_its_tables_inside_it(tmp_path):
    """PyIceberg does not percent-decode a `file:` URI: with one, the tables went into a sibling `Donn%C3%A9es%20...`."""
    home = tmp_path / "Données à moi" / "Resink Catalog"
    cat = Catalog(home)
    cat.write_table("shop.t", pd.DataFrame({"a": [1, 2]}))
    assert cat.query_json("select count(*) from shop.t")["rows"] == [[2]]
    cat.close()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Données à moi"]
    assert list((home / "warehouse" / "shop" / "t" / "data").glob("*.parquet"))


def test_a_data_folder_under_a_user_name_with_a_space_and_an_accent_works_from_import_to_restore(tmp_path):
    """On Windows the default data folder is in the user's folder (C:\\Users\\Jané Doe), elsewhere too: import, query, a
    second version, backup, restore into another place, query. Runs on every system; nothing lands outside."""
    home = tmp_path / "Jané Doe" / "Resink Catalog"
    exports = tmp_path / "Jané Doe" / "exports"
    exports.mkdir(parents=True)
    orders = exports / "orders.csv"
    orders.write_text("id,customer,amount\n1,Åsa,1.00\n2,Zoë,2.00\n3,Ignacio,3.00\n", encoding="utf-8")
    cat = Catalog(home)
    cat.add_folder(exports)
    cat.import_folder(exports)
    total = "select count(*), sum(amount) from exports.orders"
    assert cat.query_json(total)["rows"] == [[3, "6.00"]]
    with open(orders, "a", encoding="utf-8") as f:
        f.write("4,Jané,4.00\n")
    cat.scan(apply=True)
    assert cat.query_json(total)["rows"] == [[4, "10.00"]]
    first = cat.table_info("exports.orders")["snapshots"][0]["snapshot_id"]
    assert cat.query_json(total, as_of={"exports.orders": first})["rows"] == [[3, "6.00"]]
    cat.close()
    backup(home, tmp_path / "bk")
    b = tmp_path / "Other Jané Doe" / "Données" / "Resink Catalog"
    restore(tmp_path / "bk", b)
    cat = Catalog(b)
    assert cat.query_json(total)["rows"] == [[4, "10.00"]]
    assert cat.query_json(total, as_of={"exports.orders": first})["rows"] == [[3, "6.00"]]
    cat.close()
    assert not [p for p in tmp_path.rglob("*") if "%" in p.name]  # no sibling `Jan%C3%A9%20Doe`


@pytest.mark.skipif(os.name == "nt", reason="Windows always had a plain path: no such folder was ever made there")
def test_a_catalog_whose_tables_an_earlier_version_put_next_to_it_says_so_and_makes_no_backup(tmp_path, monkeypatch):
    from resink_catalog import store

    home = tmp_path / "Jané Doe" / "Resink Catalog"
    monkeypatch.setattr(store, "warehouse_location", lambda w, windows=None: w.as_uri())  # what earlier versions did
    cat = Catalog(home)
    cat.write_table("a.orders", pd.DataFrame({"amount": [1.0, 2.0, 3.0]}))
    cat.close()
    monkeypatch.undo()
    assert (tmp_path / "Jan%C3%A9%20Doe").is_dir()
    with pytest.raises(
        BackupError, match=r"tables are in the folder 'Jan%C3%A9%20Doe' next to it .* nothing was changed"
    ):
        backup(home, tmp_path / "bk")
    assert not (tmp_path / "bk").exists()


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows; the short-name test covers it there")
def test_a_catalog_opened_by_another_name_of_its_folder_restores_in_place_and_elsewhere(tmp_path):
    """The tables record the folder as the catalog was opened (a link here, a short name on Windows); the backup
    records it resolved. Both are one folder."""
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    home = tmp_path / "link" / "Resink Catalog"
    cat = Catalog(home)
    cat.write_table("shop.t", pd.DataFrame({"a": [1, 2]}))
    cat.write_table("shop.t", pd.DataFrame({"a": [3]}), mode="append")
    versions = every_version(cat)
    cat.close()
    backup(home, tmp_path / "bk")
    restore(tmp_path / "bk", home, replace=True)
    restore(tmp_path / "bk", tmp_path / "b")
    for h in (home, tmp_path / "b"):
        cat = Catalog(h)
        assert every_version(cat) == versions
        cat.close()


def test_a_file_another_program_holds_open_during_the_swap_gives_a_sentence_and_the_old_state(
    shop_at_a, tmp_path, monkeypatch
):
    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    b = tmp_path / "b"
    Catalog(b).close()
    before = digest(b)
    real, calls = backup_mod._rename, []

    def held(a, dst):
        calls.append(a)
        if len(calls) == 2:
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")
        real(a, dst)

    monkeypatch.setattr(backup_mod, "_rename", held)
    with pytest.raises(BackupError, match=r"another program has a file in it open .*the earlier state is back"):
        restore(bk, b, replace=True)
    monkeypatch.undo()
    assert digest(b) == before


@pytest.mark.skipif(os.name != "nt", reason="the sharing violation is Windows' own")
def test_on_windows_a_move_waits_for_a_file_held_open_for_a_moment(tmp_path):
    import threading
    import time

    from resink_catalog.restore_journal import durable_rename

    src = tmp_path / "stage"
    src.mkdir()
    f = open(src / "x.avro", "wb")  # noqa: SIM115 - held open on purpose, as a virus scanner would
    threading.Thread(target=lambda: (time.sleep(0.5), f.close()), daemon=True).start()
    durable_rename(src, tmp_path / "warehouse")
    assert (tmp_path / "warehouse" / "x.avro").is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows' Restart Manager")
def test_on_windows_the_program_that_holds_a_file_is_named(tmp_path):
    from resink_catalog.restore_journal import holders

    f = tmp_path / "catalog.db"
    f.write_bytes(b"x")
    with open(f, "rb"):
        assert os.getpid() in [pid for _name, pid in holders([f])]
    assert holders([f]) == []


def test_a_closed_catalog_left_in_a_reference_cycle_does_not_block_the_swap(shop_at_a, tmp_path):
    """The installed app on Windows had engines of earlier, closed catalogs alive in reference cycles, each with a
    pooled connection to catalog.db: Windows does not move an open file. The restore collects them first."""
    import gc
    import weakref

    bk = tmp_path / "bk"
    backup(shop_at_a, bk)
    b = tmp_path / "b"
    Catalog(b).close()

    class Holder:
        pass

    h = Holder()
    h.me, h.con = h, sqlite3.connect(b / "catalog.db")  # a cycle: only the garbage collector frees it
    h.con.execute("SELECT count(*) FROM sqlite_master").fetchone()
    gone = weakref.ref(h)
    del h
    was = gc.isenabled()
    gc.disable()
    try:
        restore(bk, b, replace=True)
    finally:
        if was:
            gc.enable()
    assert gone() is None
    cat = Catalog(b)
    assert cat.query_json("select sum(price) from shop.dishes")["rows"] == [[13.75]]
    cat.close()
