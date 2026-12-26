"""Push and Parquet from the packaged engine, against the repository's fake cloud on 127.0.0.1 (no network).

The cloud is off until an invitation is added, so the first step is `invitation https://...` (an https address is
required; the environment's addresses below win, so the fake cloud on 127.0.0.1 is the one used). The engine signs in
itself (`login --no-browser`; this script plays the browser), so on macOS and Windows the
tokens go to the Keychain or the Credential Manager through the packaged `keyring`, as for a user. Then it imports
a Parquet and a CSV file, pushes the Parquet table, checks what the fake cloud received, and signs out.

  uv run python desktop/tests/push_check.py --engine PATH --fixtures DIR [--out results.json]

Run from the repository root with the dev dependencies (`uv sync`): it uses tests/fake_cloud.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from fake_cloud import ACCOUNTS, FakeCloud, browser  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True)
    ap.add_argument("--fixtures", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()
    cloud = FakeCloud()
    server, url = cloud.serve()
    scratch = Path(tempfile.mkdtemp(prefix="push-check-"))
    home = scratch / "home"
    env = dict(
        os.environ,
        PYTHONUNBUFFERED="1",  # the sign-in address must arrive while `login` waits
        RESINK_CATALOG_HOME=str(home),
        RESINK_ACCOUNTS_URL=url,
        RESINK_PUSH_URL=url,
        RESINK_CATALOG_CREDENTIALS_DIR=str(scratch / "cred"),  # Linux's file store; macOS and Windows use the OS
    )
    steps, ok = [], False

    def run(*a, timeout=180):
        r = subprocess.run([args.engine, *a], env=env, capture_output=True, text=True, timeout=timeout)
        steps.append(f"{' '.join(a[:2])}: exit {r.returncode}")
        if r.returncode != 0:
            steps.append((r.stderr or r.stdout)[-600:])
        return r

    try:
        assert run("invitation", "https://cloud.test").returncode == 0  # without one, login is refused
        p = subprocess.Popen(
            [args.engine, "login", "--no-browser"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )  # the sign-in address comes on stderr (stdout is for command output)
        auth = None
        t = time.time()
        while time.time() - t < 60 and auth is None:
            line = p.stderr.readline()
            if not line:
                break
            m = re.search(r"(http://127\.0\.0\.1:\d+/v1/device/authorize\?\S+)", line)
            if m:
                auth = m.group(1)
        assert auth, "the engine printed no sign-in address"
        browser(cloud)(auth.replace(url, ACCOUNTS))  # the fake routes by its own host names
        out, err = p.communicate(timeout=60)
        steps.append(f"login: exit {p.returncode}")
        assert p.returncode == 0, (err or out)[-600:]
        data = Path(args.fixtures) / "data"
        assert run("import", str(data / "events.parquet"), "--table", "data.events").returncode == 0
        assert run("import", str(data / "orders.csv"), "--table", "data.orders").returncode == 0
        r = run("push", "data.events", "--yes")
        assert r.returncode == 0
        t_cloud = cloud.table("ws_main", ["data"], "events")
        files = sum(len(b) for b in cloud.blobs.get("ws_main", {}).values())
        steps.append(f"the fake cloud has data.events: {t_cloud is not None}, {files} bytes of Parquet received")
        ok = t_cloud is not None and files > 0
        lo = run("logout")
        ok = ok and lo.returncode == 0
    except Exception as e:
        steps.append(f"FAILED: {type(e).__name__}: {e}")
    finally:
        server.shutdown()
        shutil.rmtree(scratch, ignore_errors=True)
    result = {"check": "push and Parquet from the packaged engine (fake cloud)", "ok": ok, "steps": steps}
    print(json.dumps(result, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
