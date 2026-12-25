"""Runs inside the clean environment where the built wheel is installed: reads a catalog through the public Python
API only (`Catalog.list_tables`, `table_info`, `sources`, `query_json`) and prints JSON.

    probe.py HOME SPEC.json   ->  {"tables": {...}, "sources": [...], "queries": {...}}

SPEC: {"dump": true, "queries": {"name": "SELECT ..."}}. A query that fails is recorded with its error message, which
is what a user would see.
"""

import json
import sys

from resink_catalog import Catalog


def main() -> None:
    home, spec_path = sys.argv[1], sys.argv[2]
    spec = json.load(open(spec_path))
    out = {"tables": {}, "queries": {}, "sources": []}
    cat = Catalog(home)
    try:
        for t in cat.list_tables():
            name = t["name"] if "name" in t else f"{t['namespace']}.{t['table']}"
            info = cat.table_info(name)
            entry = {"schema": [[f["name"], f["type"]] for f in info["schema"]]}
            if spec.get("dump"):
                res = cat.query_json(f"SELECT * FROM {name}", limit=1_000_000)
                entry["columns"] = res["columns"]
                entry["rows"] = res["rows"]
                entry["types"] = res.get("types")  # a decimal comes as text; its type says it is one
            out["tables"][name] = entry
        out["sources"] = [
            {k: s.get(k) for k in ("path", "member", "target_table", "mode", "status", "error", "rows")}
            for s in cat.sources()
        ]
        for qname, sql in spec.get("queries", {}).items():
            try:
                res = cat.query_json(sql, limit=100_000)
                out["queries"][qname] = {
                    "ok": True,
                    "columns": res["columns"],
                    "types": res.get("types"),
                    "rows": res["rows"],
                }
            except Exception as e:  # what the user sees
                out["queries"][qname] = {"ok": False, "error": f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"}
    finally:
        cat.close()
    json.dump(out, sys.stdout, default=str)


if __name__ == "__main__":
    main()
