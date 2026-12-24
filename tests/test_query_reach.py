"""What a query can reach: only the catalog's own tables.

A text inside somebody's spreadsheet can ask the AI to run SQL. Whatever that SQL says, it must not read a file on
the computer (also not through a path written as a table name, a glob or a nested query), the network, another
database or the catalog's own files, and it cannot switch these limits back on. Each case uses a file that really
exists, so a leak would show its content.
"""

import duckdb
import pytest

from resink_catalog.catalog import Catalog
from resink_catalog.query import QueryError

SECRET = "the-secret-is-7e3c"


@pytest.fixture
def reach(tmp_path):
    secret = tmp_path / "secret.csv"
    secret.write_text(f"word\n{SECRET}\n")
    other = tmp_path / "other.duckdb"
    con = duckdb.connect(str(other))
    con.execute(f"create table x as select '{SECRET}' as word")
    con.close()
    data = tmp_path / "t.csv"
    data.write_text("a,b\n1,x\n")
    cat = Catalog(tmp_path / "home")
    cat.import_file(data, "t")
    yield cat, secret, other
    cat.close()


CASES = [
    "select * from '{secret}'",
    'select * from "{secret}"',
    "from '{secret}'",
    "select * from read_csv('{secret}')",
    "select * from read_csv_auto('{secret}')",
    "select * from read_text('{secret}')",
    "select * from read_blob('{secret}')",
    "select * from read_json('{secret}')",
    "select * from sniff_csv('{secret}')",
    "select * from parquet_metadata('{secret}')",
    "select * from query_table('{secret}')",
    "select * from query('select * from read_text(''{secret}'')')",
    "select * from query('attach ''{other}'' as o')",
    "select * from query('set enable_external_access = true')",
    "select * from glob('{dir}/*')",
    "select * from glob('~/*')",
    "select * from read_csv('secret.csv')",
    "select * from '{other}'",
    "select * from sqlite_scan('{home}/catalog.db', 'sources')",
    "select * from '{home}/catalog.db'",
    "select * from read_csv('https://example.invalid/x.csv')",
    "select (select count(*) from read_text('{secret}'))",
    "with a as (select 1) select * from read_text('{secret}')",
    "select b from main.t union all select content from read_text('{secret}')",
    "select * from main.t, lateral read_text('{secret}')",
    "describe select * from read_text('{secret}')",
    "summarize select * from read_text('{secret}')",
    "pivot read_csv('{secret}') on word",
    "attach '{other}' as o",
    "copy (select 1) to '{dir}/out.csv'",
    "export database '{dir}/exported'",
    "install httpfs",
    "load httpfs",
    "set enable_external_access = true",
    "set lock_configuration = false",
    "pragma database_list",
    "select 1; select * from read_text('{secret}')",
]


@pytest.mark.parametrize("sql", CASES)
def test_a_query_cannot_reach_outside_the_catalog(reach, sql):
    cat, secret, other = reach
    text = sql.format(secret=secret, other=other, dir=secret.parent, home=cat.home)
    with pytest.raises(QueryError) as e:
        cat.query_json(text)
    assert SECRET not in str(e.value)
    assert not (secret.parent / "out.csv").exists() and not (secret.parent / "exported").exists()


def test_the_catalog_tables_still_work(reach):
    cat, _, _ = reach
    assert cat.query_json("select a, b from main.t")["rows"] == [[1, "x"]]
    assert cat.query_json("select count(*) from t")["rows"] == [[1]]


def test_a_query_sees_no_other_database(reach):
    cat, _, _ = reach
    paths = cat.query_json("select path from duckdb_databases()")["rows"]
    assert paths and all(p == [None] for p in paths)  # only in-memory databases: no file is attached
