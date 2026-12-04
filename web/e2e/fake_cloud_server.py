"""A local fake of Resink cloud (accounts + push receiver) for the Playwright run: `fake_cloud_server.py URLFILE`.
It is the same fake the Python tests use (tests/fake_cloud.py); nothing leaves the machine."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from fake_cloud import FakeCloud  # noqa: E402

cloud = FakeCloud()
server, url = cloud.serve()
Path(sys.argv[1]).write_text(url)
print("fake cloud at", url, flush=True)
while True:
    time.sleep(3600)
