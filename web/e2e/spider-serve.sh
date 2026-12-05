#!/usr/bin/env bash
# Serves a catalog made from the Spider2 SQLite import (30 databases, 412 tables) with a local fake cloud, for
# `npm run e2e:spider`. The import takes about 3 minutes the first time; the catalog is kept in /tmp/resink-e2e-spider
# and reused (delete that directory to rebuild it). /home/lsj/Data/spider2 is only read.
set -euo pipefail
D=${E2E_SPIDER_DIR:-/tmp/resink-e2e-spider}
SRC=${SPIDER2_DIR:-/home/lsj/Data/spider2}
PORT=${E2E_PORT:-8792}
cd "$(dirname "$0")/.."/..
mkdir -p $D
export RESINK_CATALOG_HOME=$D/home
if [ ! -f $D/home/.ready ]; then
  rm -rf $D/home $D/sqlite && mkdir -p $D/home $D/sqlite
  cp $SRC/*.sqlite $D/sqlite/
  echo e2e-token > $D/home/token
  uv run resink-catalog add-folder $D/sqlite > $D/add.txt
  uv run resink-catalog import $D/sqlite > $D/import.txt || true
  # a table with three snapshots, for the "older versions" steps
  uv run python - <<PY
import pandas as pd
from resink_catalog import Catalog
with Catalog("$D/home") as c:
    c.write_table("e2e.versions", pd.DataFrame({"id": [1, 2, 3], "v": ["a", "b", "c"]}))
    c.write_table("e2e.versions", pd.DataFrame({"id": [4, 5], "v": ["d", "e"]}), mode="append")
    c.write_table("e2e.versions", pd.DataFrame({"id": [6], "v": ["f"]}), mode="append")
PY
  touch $D/home/.ready
fi
# files with paths of more than 100 characters, a file that fails to import, and one changed after its import
if [ ! -f $D/home/.long ]; then
  L=$D/long/lng/$(printf 'a-very-long-directory-name-%.0s' 1 2 3 4)
  mkdir -p $L
  printf 'id,v\n1,a\n2,b\n' > $L/trk.csv
  printf 'id\n1\n' > $D/long/lng/changed.csv
  : > $D/long/bad_$(printf 'x%.0s' $(seq 110)).csv
  uv run resink-catalog add-folder $D/long > /dev/null || true
  uv run resink-catalog import $D/long > /dev/null || true
  touch -d "+2 hours" $D/long/lng/changed.csv
  touch $D/home/.long
fi
rm -rf $D/cred $D/cloud.url
# the fake cloud is new on every run, so what an earlier run pushed to it is forgotten, and so are saved queries
uv run python - <<PY
import sqlite3
con = sqlite3.connect("$D/home/catalog.db")
con.execute("DELETE FROM push_state"); con.execute("DELETE FROM push_chain"); con.execute("DELETE FROM saved_queries")
con.commit()
PY
uv run python web/e2e/fake_cloud_server.py $D/cloud.url > $D/cloud.log 2>&1 &
CLOUD=$!
trap 'kill $CLOUD 2>/dev/null || true' EXIT
for _ in $(seq 100); do [ -s $D/cloud.url ] && break; sleep 0.1; done
export RESINK_ACCOUNTS_URL=$(cat $D/cloud.url) RESINK_PUSH_URL=$(cat $D/cloud.url) RESINK_CATALOG_CREDENTIALS_DIR=$D/cred
uv run resink-catalog serve --port $PORT --no-browser
